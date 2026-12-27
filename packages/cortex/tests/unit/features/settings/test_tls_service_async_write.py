# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Switching TLS must not block the event loop, and must tell the settings and the workers."""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from chaoscypher_cortex.features.settings import tls_service as tls_module
from chaoscypher_cortex.features.settings.tls_service import TLSService
from chaoscypher_cortex.shared import worker_notify


def _make_tls_service(tmp_path: Path) -> TLSService:
    """Build a TLSService using a minimal TLSSettings stub."""
    cert_dir = tmp_path / "certs"
    cert_dir.mkdir()

    tls_settings = MagicMock()
    tls_settings.cert_dir = str(cert_dir)
    tls_settings.cert_filename = "server.crt"
    tls_settings.key_filename = "server.key"
    tls_settings.nginx_active_conf = str(tmp_path / "active.conf")
    tls_settings.nginx_http_conf = str(tmp_path / "http.conf")
    tls_settings.nginx_https_conf = str(tmp_path / "https.conf")

    for name in ("http.conf", "https.conf"):
        (tmp_path / name).touch()
    return TLSService(tls_settings)


@pytest.mark.asyncio
async def test_a_switch_does_all_its_work_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The disk writes, the nginx reload and the wait for HTTPS run in a thread.

    Making any of them synchronous again would stall every other request (the
    2026-05 event-loop-starvation regression this file pins).
    """
    service = _make_tls_service(tmp_path)
    service._tell_workers = AsyncMock()  # type: ignore[method-assign]
    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}

    def record(name: str) -> Any:
        def step(*_args: Any) -> None:
            seen[name] = threading.get_ident()

        return step

    monkeypatch.setattr(service, "_reload_nginx", record("reload"))
    monkeypatch.setattr(service, "_wait_until_served", record("wait"))
    monkeypatch.setattr(tls_module, "reload_settings", record("settings"))
    real_write = tls_module.write_private_key

    def write_key(*args: Any, **kwargs: Any) -> None:
        seen["key"] = threading.get_ident()
        real_write(*args, **kwargs)

    monkeypatch.setattr(tls_module, "write_private_key", write_key)
    monkeypatch.setattr(tls_module, "check_certificate_pair", lambda _cert, _key: None)

    await service.enable_custom(cert_pem=b"-fake-cert-", key_pem=b"-fake-key-")

    assert set(seen) == {"reload", "wait", "key", "settings"}
    assert loop_thread not in seen.values()
    assert (tmp_path / "certs" / "server.crt").read_bytes() == b"-fake-cert-"
    key_path = tmp_path / "certs" / "server.key"
    assert key_path.read_bytes() == b"-fake-key-"
    if sys.platform != "win32":
        # POSIX file modes are unrepresentable on Windows: os.chmod there can
        # only toggle the read-only bit, so the key stats as 0o666 whatever the
        # code does.
        assert key_path.stat().st_mode & 0o777 == 0o600


@pytest.mark.asyncio
async def test_tls_changes_trigger_settings_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """enable_custom and disable must re-resolve settings and notify workers.

    ``cookie_secure`` is auto-detected from the cert files at Settings
    construction, so a TLS flip that does not invalidate the settings cache
    leaves session cookies with a stale Secure flag until restart.
    """
    service = _make_tls_service(tmp_path)
    monkeypatch.setattr(service, "_reload_nginx", lambda: None)
    monkeypatch.setattr(service, "_wait_until_served", lambda: None)
    monkeypatch.setattr(tls_module, "check_certificate_pair", lambda _cert, _key: None)

    reload_calls: list[bool] = []
    monkeypatch.setattr(tls_module, "reload_settings", lambda: reload_calls.append(True))

    published: list[str] = []

    async def fake_publish(reason: str) -> None:
        published.append(reason)

    monkeypatch.setattr(worker_notify, "publish_settings_change", fake_publish)

    await service.enable_custom(cert_pem=b"-fake-cert-", key_pem=b"-fake-key-")
    assert len(reload_calls) == 1
    assert published == ["v1:tls_enabled"]

    await service.disable()
    assert len(reload_calls) == 2
    assert published == ["v1:tls_enabled", "v1:tls_disabled"]
