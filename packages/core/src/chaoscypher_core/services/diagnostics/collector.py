# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Diagnostic Collector Service.

Gathers system diagnostics for bug reports and troubleshooting.
Framework-agnostic — used by both Cortex API and CLI.
"""

import contextlib
import gzip
import importlib.metadata
import json
import platform
import re
import zipfile
import zlib
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path  # noqa: TC003 - used at runtime
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.app_config import (
    _DEFAULT_SECRET_KEYS,
    mask_secret_value,
    mask_settings_dict,
)
from chaoscypher_core.services.diagnostics.models import (
    DiagnosticDatabaseStats,
    DiagnosticReport,
    SystemInfo,
)
from chaoscypher_core.utils.secret_patterns import mask_secrets


if TYPE_CHECKING:
    from chaoscypher_core.app_config import Settings


logger = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Table name validation
# ---------------------------------------------------------------------------

_VALID_TABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

# Per-file ceiling on log content pulled into a diagnostics bundle. logrotate
# looks at a file's size once an hour (packages/docker/config/logrotate.conf), so
# a file can grow past its limit in between; mirrors the bounded-read discipline of
# ``LogService._read_file_lines``.
_MAX_LOG_BYTES = 8 * 1024 * 1024

# The same ceiling, on the unpacked text, for a compressed rotation: logrotate
# keeps seven per service, and every one of them is in memory until the ZIP is
# written.
_MAX_ROTATED_LOG_BYTES = 1024 * 1024

# How much of one compressed rotation is unpacked to find that tail: a few
# megabytes of repeated bytes unpack to gigabytes. Past it, the tail read so far.
_MAX_UNPACKED_LOG_BYTES = 512 * 1024 * 1024

# cortex.log -> cortex, cortex.log.1 -> cortex.1, cortex.log.1.gz -> cortex.1
_LOG_FILE_NAME = re.compile(r"(?P<service>.+)\.log(?:\.(?P<rotation>[0-9-]+)(?P<gz>\.gz)?)?")


def _scrub_log_text(data: bytes) -> str:
    """Decode a bounded log window and mask the credentials in it."""
    return mask_secrets(data.decode(errors="replace").removesuffix("\n"))


def bundle_settings(settings: Settings) -> dict[str, Any]:
    """The masked settings dict every diagnostic bundle carries.

    One definition for the web export and ``chaoscypher diagnostics``, so
    the two bundles hold the same configuration. ``export_bundle`` masks it
    again by key name.
    """
    return mask_settings_dict(settings.model_dump())


class DiagnosticCollector:
    """Gathers system diagnostics for bug reports.

    Args:
        db_path: Path to the database file. If None, database stats are skipped.
        log_dir: Path to the log directory. If None, logs are skipped.
    """

    def __init__(
        self,
        db_path: Path | None = None,
        log_dir: Path | None = None,
    ) -> None:
        """Initialize collector with optional paths.

        Args:
            db_path: Path to the SQLite database file.
            log_dir: Path to the directory containing service log files.
        """
        self._db_path = db_path
        self._log_dir = log_dir

    def collect(self, settings: dict[str, Any] | None = None) -> DiagnosticReport:
        """Collect all available diagnostics.

        Args:
            settings: Raw settings dict to sanitize and include.

        Returns:
            Complete diagnostic report.
        """
        return DiagnosticReport(
            timestamp=datetime.now(UTC),
            system=self.collect_system_info(),
            database=self.collect_database_stats(),
            settings=self.sanitize_settings(settings or {}),
            logs=self.collect_logs(),
        )

    def collect_system_info(self) -> SystemInfo:
        """Collect Python version, platform, and installed package versions.

        Returns:
            SystemInfo with version and platform details.
        """
        packages: dict[str, str] = {}
        for dist in importlib.metadata.distributions():
            name = dist.metadata["Name"]
            if name and name.startswith("chaoscypher"):
                packages[name] = dist.metadata["Version"] or "unknown"

        # Include key dependencies
        for pkg in ("pydantic", "structlog", "sqlmodel", "fastapi", "valkey"):
            with contextlib.suppress(importlib.metadata.PackageNotFoundError):
                packages[pkg] = importlib.metadata.version(pkg)

        chaoscypher_version = packages.get("chaoscypher-core", "unknown")

        return SystemInfo(
            chaoscypher_version=chaoscypher_version,
            python_version=platform.python_version(),
            platform=platform.platform(),
            packages=packages,
        )

    def collect_database_stats(self) -> DiagnosticDatabaseStats:
        """Collect database file size and table counts.

        Returns:
            DiagnosticDatabaseStats. Fields are None/empty if db_path is not set.
        """
        if not self._db_path or not self._db_path.exists():
            return DiagnosticDatabaseStats(database_name="unknown")

        file_size = self._db_path.stat().st_size
        db_name = self._db_path.parent.name

        table_counts: dict[str, int] = {}
        try:
            import sqlite3

            # ``contextlib.closing`` guarantees the connection is closed even if
            # the schema query or a COUNT raises — a bare ``conn.close()`` at the
            # end of the try only runs on the success path and leaks otherwise.
            with contextlib.closing(sqlite3.connect(str(self._db_path))) as conn:
                cursor = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
                known_tables = {row[0] for row in cursor.fetchall()}
                for table_name in known_tables:
                    try:
                        # table_name comes from sqlite_master (trusted), but we
                        # validate against the known set for defense-in-depth.
                        # sqlite3 doesn't support parameterized table names, so
                        # we quote the identifier after allowlist validation.
                        safe_name = table_name.replace('"', '""')
                        if not _VALID_TABLE_NAME.fullmatch(safe_name):
                            logger.warning("diagnostics_skipped_unsafe_table_name", name=safe_name)
                            continue
                        row = conn.execute(f'SELECT COUNT(*) FROM "{safe_name}"').fetchone()
                        table_counts[table_name] = row[0] if row else 0
                    except Exception:
                        table_counts[table_name] = -1
        except Exception:
            logger.warning("database_stats_failed", db_path=str(self._db_path))

        return DiagnosticDatabaseStats(
            database_name=db_name,
            file_size_bytes=file_size,
            table_counts=table_counts,
        )

    def collect_logs(self) -> dict[str, str]:
        """Read log files from the log directory.

        Returns:
            Dict mapping service name to log content. Empty if no log_dir.
        """
        if not self._log_dir or not self._log_dir.exists():
            return {}

        logs: dict[str, str] = {}
        for log_file in sorted(self._log_dir.iterdir()):
            name = _LOG_FILE_NAME.fullmatch(log_file.name)
            if name is None or not log_file.is_file():
                continue
            key = ".".join(part for part in (name["service"], name["rotation"]) if part)
            if key in logs:  # cortex.log.1 beside cortex.log.1.gz: a rotation caught halfway
                key += ".gz"
            try:
                logs[key] = (
                    self._read_compressed_log_tail(log_file)
                    if name["gz"]
                    else self._read_log_tail(log_file)
                )
            except OSError, EOFError, zlib.error:  # the last two: a torn .gz
                logger.warning("log_read_failed", file=str(log_file))

        return logs

    @staticmethod
    def _read_log_tail(log_file: Path) -> str:
        """Return the scrubbed tail of *log_file*, bounded by ``_MAX_LOG_BYTES``.

        ``LogService._read_file_lines`` was rewritten away from a whole-file
        read for a reason it states in its own docstring: logrotate rotates
        these files daily with no size ceiling, so a day of structlog output
        is unbounded. This collector still carried the pre-rewrite shape, and
        was strictly worse — it held ``raw``, the list ``splitlines()``
        produces, and the joined scrubbed copy simultaneously, for every log
        file at once, until the ZIP was assembled.

        Reading only the tail also keeps the useful half: a diagnostics
        bundle is collected to explain something that just happened.
        """
        size = log_file.stat().st_size
        with log_file.open("rb") as handle:
            if size > _MAX_LOG_BYTES:
                handle.seek(size - _MAX_LOG_BYTES)
            data = handle.read()

        if size > _MAX_LOG_BYTES:
            # The window starts mid-line, and possibly mid-character. Drop
            # that fragment rather than emit a truncated line (the recovery
            # ``LogService._read_file_lines`` uses).
            data = data.partition(b"\n")[2]

        return _scrub_log_text(data)

    @staticmethod
    def _read_compressed_log_tail(log_file: Path) -> str:
        """Return the scrubbed tail of a gzipped rotation, bounded once unpacked.

        Read as text without unpacking, a rotation reaches the bundle as
        unreadable bytes the scrubber cannot see into. It is unpacked in
        chunks and only the last ``_MAX_ROTATED_LOG_BYTES`` are kept, so a
        large day's file never sits in memory whole; unpacking stops at
        ``_MAX_UNPACKED_LOG_BYTES``.
        """
        tail = b""
        truncated = False
        unpacked = 0
        with gzip.open(log_file, "rb") as handle:
            while unpacked < _MAX_UNPACKED_LOG_BYTES and (
                chunk := handle.read(_MAX_ROTATED_LOG_BYTES)
            ):
                unpacked += len(chunk)
                tail += chunk
                if len(tail) > _MAX_ROTATED_LOG_BYTES:
                    tail = tail[-_MAX_ROTATED_LOG_BYTES:]
                    truncated = True
        if truncated:
            # As in ``_read_log_tail``: the window starts mid-line.
            tail = tail.partition(b"\n")[2]
        return _scrub_log_text(tail)

    def sanitize_settings(
        self,
        settings: dict[str, Any],
        *,
        secret_keys: tuple[str, ...] = _DEFAULT_SECRET_KEYS,
    ) -> dict[str, Any]:
        """Mask secret values in a settings dict.

        Replaces values for keys whose names contain any fragment from
        ``secret_keys`` (case-insensitive) with ``"configured"`` (or
        ``None`` when the field is unset), using the same boolean-style
        masking as ``mask_secret_value``.

        Args:
            settings: Raw settings dict.
            secret_keys: Tuple of key-name fragments to treat as secrets.
                Defaults to ``_DEFAULT_SECRET_KEYS``.

        Returns:
            Deep copy with secrets replaced by ``"configured"`` / ``None``.
        """
        result = deepcopy(settings)
        self._mask_secrets(result, secret_keys=secret_keys)
        return result

    def export_bundle(self, output_path: Path, settings: dict[str, Any] | None = None) -> Path:
        """Export diagnostic report as a ZIP file.

        Args:
            output_path: Where to write the ZIP file.
            settings: Optional settings dict to include.

        Returns:
            Path to the created ZIP file.
        """
        report = self.collect(settings)

        with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "system_info.json",
                json.dumps(report.system.model_dump(), indent=2),
            )
            zf.writestr(
                "settings.json",
                json.dumps(report.settings, indent=2, default=str),
            )
            zf.writestr(
                "database_stats.json",
                json.dumps(report.database.model_dump(), indent=2),
            )

            for name, content in report.logs.items():
                zf.writestr(f"logs/{name}.log", content)

        logger.info("diagnostic_bundle_exported", path=str(output_path))
        return output_path

    def _mask_secrets(
        self,
        d: dict[str, Any],
        *,
        secret_keys: tuple[str, ...] = _DEFAULT_SECRET_KEYS,
    ) -> None:
        """Recursively mask secret values in-place.

        Uses ``mask_secret_value`` to produce a boolean-style
        ``"configured"`` / ``None`` indicator instead of a partial reveal.

        Args:
            d: Dict to mask secrets in (modified in-place).
            secret_keys: Tuple of key-name fragments to treat as secrets.
        """
        for key, value in d.items():
            if isinstance(value, dict):
                self._mask_secrets(value, secret_keys=secret_keys)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        self._mask_secrets(item, secret_keys=secret_keys)
            elif any(kw in key.lower() for kw in secret_keys):
                d[key] = mask_secret_value(value)
