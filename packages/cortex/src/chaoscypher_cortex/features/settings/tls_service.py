# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""TLS certificate management for the all-in-one container."""

from __future__ import annotations

import asyncio
import os
import ssl
import subprocess
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

import structlog
from cryptography import x509

from chaoscypher_core.app_config import get_settings, reload_settings
from chaoscypher_core.exceptions import ConfigError, ConflictError
from chaoscypher_core.services.tls.service import (
    check_certificate_pair,
    generate_self_signed_cert,
    write_certificate,
    write_private_key,
)


if TYPE_CHECKING:
    from collections.abc import Callable

    from chaoscypher_core.app_config import TLSSettings


logger = structlog.get_logger(__name__)

_HTTPS_ADDRESS: Final = ("127.0.0.1", 443)
"""Where nginx listens inside the container (``nginx-https.conf.j2``), whatever port is published."""

_PROBE_INTERVAL_SECONDS: Final = 0.1

_change_lock = threading.Lock()
"""One switch at a time: a second would take the first one's half-done state for the one to go back to.

Held by the thread that switches: a request that is given up does not stop its thread."""


def _validation_seconds() -> float:
    """How long nginx may take for a reload, and then to answer."""
    return get_settings().timeouts.tls_validation_seconds


def _https_failed(reason: str) -> ConflictError:
    """The error for an HTTPS that was not turned on."""
    return ConflictError(f"HTTPS was not turned on: {reason}. Nothing was changed.")


def _log_not_restored(path: Path, error: OSError) -> None:
    """Log a file that a failed switch left changed."""
    logger.error(
        "tls_restore_failed", path=str(path), error_type=type(error).__name__, error=str(error)
    )


def _put_back(path: Path, content: bytes | None, write: Callable[[Path, bytes], None]) -> list[str]:
    """Give a file its content of before, None for no file; its name if that failed."""
    try:
        if content is None:
            path.unlink(missing_ok=True)
        else:
            write(path, content)
    except OSError as exc:
        _log_not_restored(path, exc)
        return [path.name]
    return []


class TLSService:
    """Manages TLS certificates and Nginx configuration switching.

    Args:
        tls_settings: TLS path configuration from application settings.

    """

    def __init__(self, tls_settings: TLSSettings) -> None:
        """Initialize with TLS path settings.

        Args:
            tls_settings: TLS path configuration from application settings.

        """
        self._cert_dir = Path(tls_settings.cert_dir)
        self._cert_path = self._cert_dir / tls_settings.cert_filename
        self._key_path = self._cert_dir / tls_settings.key_filename
        self._nginx_active_conf = Path(tls_settings.nginx_active_conf)
        self._nginx_http_conf = Path(tls_settings.nginx_http_conf)
        self._nginx_https_conf = Path(tls_settings.nginx_https_conf)

    def is_enabled(self) -> bool:
        """Check if TLS is currently enabled.

        Returns:
            True if both cert and key files exist.

        """
        return self._cert_path.exists() and self._key_path.exists()

    async def enable_self_signed(self, hostname: str | None = None) -> None:
        """Generate a self-signed certificate and serve HTTPS with it.

        Args:
            hostname: Optional additional hostname for SAN.

        Raises:
            ConflictError: HTTPS does not work here; nothing has changed.
        """

        def write() -> None:
            """Make the pair and store it."""
            generate_self_signed_cert(
                cert_path=self._cert_path, key_path=self._key_path, hostname=hostname
            )

        await self._enable(write)
        logger.info("tls_enabled", mode="self-signed", hostname=hostname)

    async def enable_custom(self, cert_pem: bytes, key_pem: bytes) -> None:
        """Save a certificate and its key and serve HTTPS with them.

        Args:
            cert_pem: PEM-encoded certificate bytes.
            key_pem: PEM-encoded private key bytes.

        Raises:
            ValidationError: The two are no PEM certificate and key that fit together.
            ConflictError: HTTPS does not work here; nothing has changed.
        """
        check_certificate_pair(cert_pem, key_pem)

        def write() -> None:
            """Store the pair the user gave."""
            self._cert_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            write_certificate(self._cert_path, cert_pem)
            write_private_key(self._key_path, key_pem)

        await self._enable(write)
        logger.info("tls_enabled", mode="custom")

    async def disable(self) -> None:
        """Switch back to HTTP and remove the certificate and its key.

        Raises:
            ConflictError: nginx did not take the HTTP configuration; HTTPS stays on.
        """
        await asyncio.to_thread(self._switch, self._disable_or_restore)
        await self._tell_workers("v1:tls_disabled")
        logger.info("tls_disabled")

    async def _enable(self, write: Callable[[], None]) -> None:
        """Run ``write``, which stores the pair, and switch to HTTPS, off the event loop."""
        await asyncio.to_thread(self._switch, lambda: self._enable_or_restore(write))
        await self._tell_workers("v1:tls_enabled")

    @staticmethod
    def _switch(change: Callable[[], None]) -> None:
        """Run one switch alone, and load the settings again however it ends.

        ``cookie_secure`` follows the files of the pair at every load of the settings.
        They are there while nginx is being tried, so a load in that time says HTTPS;
        kept after a failure, it would keep everybody from signing in over HTTP.
        """
        with _change_lock:
            try:
                change()
            finally:
                try:
                    reload_settings()
                except ConfigError as exc:
                    # Somebody's mistake in settings.yaml is not the switch's result.
                    logger.warning("tls_settings_reload_failed", error=str(exc))

    def _enable_or_restore(self, write: Callable[[], None]) -> None:
        """Serve HTTPS with the pair ``write`` stores, or put everything back and raise.

        The session cookie becomes HTTPS-only with the pair on disk, so a pair that
        nginx does not serve would keep everybody from signing in.
        """
        if not self._nginx_https_conf.exists():
            raise _https_failed("this installation has no nginx configuration for it")
        old_cert, old_key, active = (
            self._cert_path.read_bytes() if self._cert_path.exists() else None,
            self._key_path.read_bytes() if self._key_path.exists() else None,
            self._active_config(),
        )
        try:
            write()
            self._activate(self._nginx_https_conf)
            self._reload_nginx()
            self._wait_until_served()
        except Exception as exc:
            logger.warning("tls_enable_failed", error_type=type(exc).__name__, error=str(exc))
            left = [
                *_put_back(self._cert_path, old_cert, write_certificate),
                *_put_back(self._key_path, old_key, write_private_key),
                *self._reactivate(active),
            ]
            if left:
                msg = (
                    f"HTTPS was not turned on, and {' and '.join(left)} could not be put "
                    f"back as before; the log has the reasons"
                )
                raise ConflictError(msg) from exc
            if isinstance(exc, FileNotFoundError):
                raise _https_failed("nginx is not installed here") from exc
            raise

    def _disable_or_restore(self) -> None:
        """Serve HTTP, then remove the pair; without the switch, nothing is removed."""
        if self._nginx_http_conf.exists():
            active = self._active_config()
            try:
                self._activate(self._nginx_http_conf)
                self._reload_nginx()
            except FileNotFoundError:
                logger.info("tls_disabled_without_nginx")
            except ConflictError:
                self._reactivate(active)
                raise
        self._cert_path.unlink(missing_ok=True)
        self._key_path.unlink(missing_ok=True)

    @staticmethod
    async def _tell_workers(reason: str) -> None:
        """Tell the workers to load the settings again after a switch.

        Args:
            reason: A short ``v1:<event>`` tag for the published message.
        """
        from chaoscypher_cortex.shared.worker_notify import publish_settings_change

        await publish_settings_change(reason)

    def _active_config(self) -> Path | None:
        """The configuration nginx was last given, or None."""
        link = self._nginx_active_conf
        return link.readlink() if link.is_symlink() else None

    def _activate(self, config: Path) -> None:
        """Point the active configuration at ``config``; nginx reads it on its next reload."""
        new = self._nginx_active_conf.with_name(f".{self._nginx_active_conf.name}.new")
        new.unlink(missing_ok=True)
        new.symlink_to(config)
        os.replace(new, self._nginx_active_conf)  # noqa: PTH105 - over a link, not through it

    def _reactivate(self, config: Path | None) -> list[str]:
        """Go back to ``config`` after a failed switch; the name of the file if that failed.

        A reload that fails is only logged: nginx then goes on with what it has, or is
        not running at all.
        """
        try:
            if config is None:
                self._nginx_active_conf.unlink(missing_ok=True)
                return []
            self._activate(config)
        except OSError as exc:
            _log_not_restored(self._nginx_active_conf, exc)
            return [self._nginx_active_conf.name]
        try:
            self._reload_nginx()
        except (OSError, ConflictError) as exc:
            logger.warning("nginx_restore_failed", error_type=type(exc).__name__, error=str(exc))
        return []

    @staticmethod
    def _reload_nginx() -> None:
        """Have nginx check and load the active configuration.

        Raises:
            FileNotFoundError: There is no nginx here.
            ConflictError: nginx is not running, refused the configuration or hangs.
        """
        try:
            subprocess.run(
                ["nginx", "-s", "reload"],  # noqa: S607
                check=True,
                capture_output=True,
                timeout=_validation_seconds(),
            )
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or b"").decode(errors="replace").strip()
            logger.warning("nginx_reload_failed", detail=detail)
            msg = "nginx did not accept the new configuration; nothing was changed"
            raise ConflictError(msg, details={"nginx": detail}) from exc
        except subprocess.TimeoutExpired as exc:
            msg = "nginx did not reload in time; nothing was changed"
            raise ConflictError(msg) from exc

    def _wait_until_served(self) -> None:
        """Return once HTTPS answers with the certificate on disk.

        nginx takes the reload first and may still fail after it, on a port it cannot
        open for one; it then goes on as before and tells only its log.
        """
        expected = x509.load_pem_x509_certificates(self._cert_path.read_bytes())[0]
        deadline = time.monotonic() + _validation_seconds()
        while (left := deadline - time.monotonic()) > 0:
            try:
                served = ssl.get_server_certificate(_HTTPS_ADDRESS, timeout=left)
                if x509.load_pem_x509_certificate(served.encode()) == expected:
                    return
            except OSError, ValueError:
                logger.debug("https_not_answering_yet")
            time.sleep(_PROBE_INTERVAL_SECONDS)
        raise _https_failed("nginx does not answer with the new certificate")
