# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""P0 settings-default regression tests.

Covers two items closed in the same commit:

1. ``cookie_secure`` auto-toggle — resolves from TLS cert file presence at
   boot; explicit operator override (settings.yaml / env) always wins.

2. ``strict_schema_drift`` default flip — True so self-hosted operators see
   a clear startup error instead of silent runtime corruption.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from chaoscypher_core.app_config import (
    DERIVED_LOCAL_AUTH_FIELDS,
    LocalAuthSettings,
    Settings,
    TLSSettings,
)
from chaoscypher_core.app_config.manager import ConfigManager


# ============================================================================
# cookie_secure auto-toggle
# ============================================================================


class TestCookieSecureAutoToggle:
    """``local_auth.cookie_secure`` resolves from TLS cert files at boot."""

    def test_no_tls_files_resolves_false(self, tmp_path: Path) -> None:
        """No cert files in cert_dir → cookie_secure=False (plain-HTTP safe)."""
        cert_dir = tmp_path / "tls"
        cert_dir.mkdir()
        # No cert or key files written — cert_dir exists but is empty.

        s = Settings(
            tls=TLSSettings(
                cert_dir=str(cert_dir),
                cert_filename="server.crt",
                key_filename="server.key",
            )
        )
        assert s.local_auth.cookie_secure is False

    def test_tls_files_present_resolves_true(self, tmp_path: Path) -> None:
        """Both cert and key present → cookie_secure=True (HTTPS deployment)."""
        cert_dir = tmp_path / "tls"
        cert_dir.mkdir()
        (cert_dir / "server.crt").write_text("cert", encoding="utf-8")
        (cert_dir / "server.key").write_text("key", encoding="utf-8")

        s = Settings(
            tls=TLSSettings(
                cert_dir=str(cert_dir),
                cert_filename="server.crt",
                key_filename="server.key",
            )
        )
        assert s.local_auth.cookie_secure is True

    def test_only_cert_no_key_resolves_false(self, tmp_path: Path) -> None:
        """Cert present but key absent → cookie_secure=False (incomplete TLS)."""
        cert_dir = tmp_path / "tls"
        cert_dir.mkdir()
        (cert_dir / "server.crt").write_text("cert", encoding="utf-8")
        # server.key intentionally absent.

        s = Settings(
            tls=TLSSettings(
                cert_dir=str(cert_dir),
                cert_filename="server.crt",
                key_filename="server.key",
            )
        )
        assert s.local_auth.cookie_secure is False

    def test_explicit_true_wins_over_missing_tls(self, tmp_path: Path) -> None:
        """Explicit cookie_secure=True overrides missing TLS files."""
        cert_dir = tmp_path / "tls"
        cert_dir.mkdir()
        # No TLS files — auto-detection would return False.

        s = Settings(
            local_auth=LocalAuthSettings(cookie_secure=True),
            tls=TLSSettings(
                cert_dir=str(cert_dir),
                cert_filename="server.crt",
                key_filename="server.key",
            ),
        )
        assert s.local_auth.cookie_secure is True

    def test_explicit_false_wins_over_present_tls(self, tmp_path: Path) -> None:
        """Explicit cookie_secure=False overrides present TLS files.

        Covers the 'TLS-terminating reverse proxy' scenario where certs exist
        on disk but the operator wants to disable the Secure flag for some
        reason (e.g. split-domain routing, debugging).
        """
        cert_dir = tmp_path / "tls"
        cert_dir.mkdir()
        (cert_dir / "server.crt").write_text("cert", encoding="utf-8")
        (cert_dir / "server.key").write_text("key", encoding="utf-8")

        s = Settings(
            local_auth=LocalAuthSettings(cookie_secure=False),
            tls=TLSSettings(
                cert_dir=str(cert_dir),
                cert_filename="server.crt",
                key_filename="server.key",
            ),
        )
        assert s.local_auth.cookie_secure is False

    def test_explicit_override_via_yaml(self, tmp_path: Path) -> None:
        """cookie_secure in settings.yaml wins regardless of TLS file state."""
        cert_dir = tmp_path / "tls"
        cert_dir.mkdir()
        # No TLS files — auto-detect would say False.

        settings_file = tmp_path / "settings.yaml"
        settings_file.write_text(
            "LOCAL_AUTH:\n  cookie_secure: true\n",
            encoding="utf-8",
        )

        s = Settings.load_from_yaml(settings_file)
        # Override from YAML must win even with no certs on disk.
        assert s.local_auth.cookie_secure is True

    def test_cookie_secure_is_bool_not_none_after_construction(self, tmp_path: Path) -> None:
        """The resolved value is always a bool — never the sentinel None."""
        cert_dir = tmp_path / "tls"
        cert_dir.mkdir()

        s = Settings(
            tls=TLSSettings(
                cert_dir=str(cert_dir),
                cert_filename="server.crt",
                key_filename="server.key",
            )
        )
        assert isinstance(s.local_auth.cookie_secure, bool)


class TestDerivedValuesAreNotStored:
    """A settings save keeps following the certificates and the data directory.

    It wrote the resolved ``cookie_secure`` and credential paths into settings.yaml,
    where they read as a choice: turning HTTPS on later never secured the cookie.
    """

    @staticmethod
    def _manager(tmp_path: Path, local_auth: dict[str, object] | None = None) -> ConfigManager:
        path = tmp_path / "settings.yaml"
        content = {
            "tls": {"cert_dir": str(tmp_path / "tls")},
            "paths": {"data_dir": str(tmp_path / "data")},
            **({"local_auth": local_auth} if local_auth else {}),
        }
        path.write_text(yaml.safe_dump(content), encoding="utf-8")
        return ConfigManager(settings_path=str(path))

    @staticmethod
    def _add_certificate(tmp_path: Path) -> None:
        tls = TLSSettings()
        (tmp_path / "tls").mkdir()
        (tmp_path / "tls" / tls.cert_filename).write_text("cert", encoding="utf-8")
        (tmp_path / "tls" / tls.key_filename).write_text("key", encoding="utf-8")

    @pytest.fixture(autouse=True)
    def _no_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in ("CHAOSCYPHER_DATA_DIR", "DATA_DIR"):
            monkeypatch.delenv(name, raising=False)

    def test_https_turned_on_after_a_save_secures_the_cookie(self, tmp_path: Path) -> None:
        manager = self._manager(tmp_path)
        manager.update_settings({"chat": {"max_tool_iterations": 7}})
        # The web page sends every setting back, the resolved ones included.
        whole = manager.get_settings().model_dump(mode="json")
        manager.update_settings({"local_auth": whole["local_auth"]})
        assert manager.get_settings().local_auth.cookie_secure is False

        self._add_certificate(tmp_path)
        assert manager.load_settings().local_auth.cookie_secure is True

    def test_nothing_derived_reaches_the_file(self, tmp_path: Path) -> None:
        self._add_certificate(tmp_path)
        manager = self._manager(tmp_path)
        manager.update_settings({"chat": {"max_tool_iterations": 7}})
        stored = yaml.safe_load(Path(manager.settings_path).read_text(encoding="utf-8"))
        assert not set(DERIVED_LOCAL_AUTH_FIELDS) & set(stored.get("local_auth", {}))
        credentials = manager.get_settings().local_auth.credentials_path
        assert credentials == tmp_path / "data" / "credentials.json"

    @pytest.mark.parametrize("choice", [True, False])
    def test_a_choice_in_the_file_survives_a_save(self, tmp_path: Path, choice: bool) -> None:
        manager = self._manager(tmp_path, {"cookie_secure": choice, "credentials_path": "/x/c"})
        manager.update_settings({"chat": {"max_tool_iterations": 7}})
        reloaded = manager.load_settings().local_auth
        assert reloaded.cookie_secure is choice
        assert str(reloaded.credentials_path) == "/x/c"

    def test_a_path_an_older_save_stored_still_follows_the_data_directory(
        self, tmp_path: Path
    ) -> None:
        stored = str(tmp_path / "data" / "credentials.json")
        manager = self._manager(tmp_path, {"credentials_path": stored})
        manager.update_settings({"paths": {"data_dir": str(tmp_path / "moved")}})
        reloaded = manager.load_settings().local_auth
        assert reloaded.credentials_path == tmp_path / "moved" / "credentials.json"

    def test_a_changed_value_in_an_update_is_a_choice(self, tmp_path: Path) -> None:
        manager = self._manager(tmp_path)
        manager.update_settings({"local_auth": {"cookie_secure": True}})
        assert manager.load_settings().local_auth.cookie_secure is True


# ============================================================================
# strict_schema_drift default
# ============================================================================


class TestStrictSchemaDriftDefault:
    """``database.strict_schema_drift`` defaults to True after the flip."""

    def test_default_is_true(self) -> None:
        """Default must be True so operators see a boot error on drift."""
        from chaoscypher_core.app_config import DatabaseSettings

        assert DatabaseSettings().strict_schema_drift is True

    def test_settings_default_is_true(self) -> None:
        """Settings() exposes strict_schema_drift=True at the top level."""
        s = Settings()
        assert s.database.strict_schema_drift is True

    def test_explicit_false_overrides_default(self) -> None:
        """Operators can opt into lenient drift handling with an explicit False."""
        from chaoscypher_core.app_config import DatabaseSettings

        ds = DatabaseSettings(strict_schema_drift=False)
        assert ds.strict_schema_drift is False

    def test_explicit_false_via_settings(self) -> None:
        """Lenient drift can also be set on the top-level Settings model."""
        from chaoscypher_core.app_config import DatabaseSettings

        s = Settings(database=DatabaseSettings(strict_schema_drift=False))
        assert s.database.strict_schema_drift is False

    def test_explicit_false_via_yaml(self, tmp_path: Path) -> None:
        """DATABASE.strict_schema_drift: false in settings.yaml opts into lenient mode."""
        settings_file = tmp_path / "settings.yaml"
        settings_file.write_text(
            "DATABASE:\n  strict_schema_drift: false\n",
            encoding="utf-8",
        )
        s = Settings.load_from_yaml(settings_file)
        assert s.database.strict_schema_drift is False
