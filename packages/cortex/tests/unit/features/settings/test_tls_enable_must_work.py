# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""HTTPS is reported on only when nginx serves it; otherwise nothing has changed.

It used to answer "enabled" when nginx had refused the configuration, while the
session cookie became HTTPS-only: nobody could sign in any more.
"""

from __future__ import annotations

import asyncio
import ssl
import subprocess
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from chaoscypher_core.app_config import Settings, TLSSettings, get_settings, set_settings
from chaoscypher_core.app_config.manager import ConfigManager
from chaoscypher_core.exceptions import ConfigError, ConflictError, ValidationError
from chaoscypher_core.services.tls.service import generate_self_signed_cert
from chaoscypher_cortex.features.settings import tls_service as tls_module
from chaoscypher_cortex.features.settings.tls_service import TLSService
from chaoscypher_cortex.shared import worker_notify


class Nginx:
    """Stands in for nginx: takes a reload, then serves what the active file names."""

    def __init__(self, active: Path, cert: Path) -> None:
        self.active, self.cert = active, cert
        self.refuses: set[str] = set()
        self.error: Exception | None = None
        self.serves_nothing = False
        self.reloads: list[str] = []
        self._real_run = subprocess.run

    def run(self, command: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        if command[0] != "nginx":
            return self._real_run(command, **options)
        assert command == ["nginx", "-s", "reload"]
        config = self.active.resolve().name
        self.reloads.append(config)
        if self.error is not None:
            raise self.error
        if config in self.refuses:
            raise subprocess.CalledProcessError(1, command, stderr=b"[emerg] cannot load")
        return subprocess.CompletedProcess(command, 0)

    def served(self, _address: tuple[str, int], timeout: float) -> str:
        assert timeout > 0
        if self.serves_nothing or self.active.resolve().name != "https.conf":
            raise ConnectionRefusedError
        return self.cert.read_text(encoding="ascii")


@pytest.fixture
def tls(tmp_path: Path) -> TLSSettings:
    for name in ("http.conf", "https.conf"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    (tmp_path / "active.conf").symlink_to(tmp_path / "http.conf")
    return TLSSettings(
        cert_dir=str(tmp_path / "tls"),
        nginx_active_conf=str(tmp_path / "active.conf"),
        nginx_http_conf=str(tmp_path / "http.conf"),
        nginx_https_conf=str(tmp_path / "https.conf"),
    )


@pytest.fixture
def nginx(tls: TLSSettings, monkeypatch: pytest.MonkeyPatch) -> Nginx:
    fake = Nginx(Path(tls.nginx_active_conf), Path(tls.cert_dir) / tls.cert_filename)
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr(ssl, "get_server_certificate", fake.served)
    monkeypatch.setattr(tls_module, "_validation_seconds", lambda: 0.05, raising=False)
    return fake


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The settings changes the workers were told of; each means a new cookie policy."""
    reasons: list[str] = []

    async def publish(reason: str) -> None:
        reasons.append(reason)

    monkeypatch.setattr(worker_notify, "publish_settings_change", publish)
    monkeypatch.setattr(tls_module, "reload_settings", lambda: None)
    return reasons


@pytest.fixture(scope="module")
def pairs(tmp_path_factory: pytest.TempPathFactory) -> list[tuple[bytes, bytes]]:
    """Two certificates with their keys."""
    made = []
    for number in range(2):
        folder = tmp_path_factory.mktemp(f"pair{number}")
        cert, key = folder / "c", folder / "k"
        generate_self_signed_cert(cert_path=cert, key_path=key)
        made.append((cert.read_bytes(), key.read_bytes()))
    return made


def _files(tls: TLSSettings) -> dict[str, bytes]:
    folder = Path(tls.cert_dir)
    return {p.name: p.read_bytes() for p in folder.iterdir()} if folder.exists() else {}


def _active(tls: TLSSettings) -> str:
    """The file nginx reads at its next reload."""
    return Path(tls.nginx_active_conf).resolve().name


def _mode(tls: TLSSettings) -> int:
    return (Path(tls.cert_dir) / tls.key_filename).stat().st_mode & 0o777


def _remove(path: str) -> None:
    Path(path).unlink()


@pytest.mark.asyncio
async def test_enable_that_works(
    tls: TLSSettings, nginx: Nginx, told: list[str], pairs: list[tuple[bytes, bytes]]
) -> None:
    await TLSService(tls).enable_custom(*pairs[0])
    assert _active(tls) == "https.conf"
    assert _files(tls) == {"server.crt": pairs[0][0], "server.key": pairs[0][1]}
    assert told == ["v1:tls_enabled"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", ["refused", "not installed", "too slow", "no answer", "no https config"]
)
@pytest.mark.parametrize("kind", ["custom", "self-signed"])
async def test_enable_that_fails_changes_nothing(
    tls: TLSSettings,
    nginx: Nginx,
    told: list[str],
    pairs: list[tuple[bytes, bytes]],
    failure: str,
    kind: str,
) -> None:
    if failure == "refused":
        nginx.refuses = {"https.conf"}
    elif failure == "not installed":
        nginx.error = FileNotFoundError("nginx")
    elif failure == "too slow":
        nginx.error = subprocess.TimeoutExpired("nginx", 1)
    elif failure == "no answer":
        nginx.serves_nothing = True
    else:
        _remove(tls.nginx_https_conf)
    service = TLSService(tls)

    enable = service.enable_custom(*pairs[0]) if kind == "custom" else service.enable_self_signed()

    with pytest.raises(ConflictError):
        await enable

    assert not service.is_enabled()
    assert _files(tls) == {}
    assert _active(tls) == "http.conf"
    assert told == []
    if failure in {"refused", "no answer"}:
        assert nginx.reloads[-1] == "http.conf"


@pytest.mark.asyncio
async def test_a_failed_replacement_keeps_the_working_certificate(
    tls: TLSSettings, nginx: Nginx, told: list[str], pairs: list[tuple[bytes, bytes]]
) -> None:
    service = TLSService(tls)
    await service.enable_custom(*pairs[0])
    before = _files(tls)
    nginx.refuses = {"https.conf"}

    with pytest.raises(ConflictError):
        await service.enable_custom(*pairs[1])

    assert _files(tls) == before
    assert _mode(tls) == 0o600
    assert _active(tls) == "https.conf"
    assert told == ["v1:tls_enabled"]


@pytest.mark.asyncio
async def test_a_pair_that_cannot_work_is_refused_before_anything_is_written(
    tls: TLSSettings, nginx: Nginx, told: list[str], pairs: list[tuple[bytes, bytes]]
) -> None:
    (cert, key), (_, other_key) = pairs
    for bad in [(b"no certificate", key), (cert, b"no key"), (cert, other_key), (key, cert)]:
        with pytest.raises(ValidationError):
            await TLSService(tls).enable_custom(*bad)
    assert _files(tls) == {}
    assert nginx.reloads == []


@pytest.mark.asyncio
async def test_disable_that_fails_keeps_https(
    tls: TLSSettings, nginx: Nginx, told: list[str], pairs: list[tuple[bytes, bytes]]
) -> None:
    """The certificates go last: without them nginx could not come back as it was."""
    service = TLSService(tls)
    await service.enable_custom(*pairs[0])
    nginx.refuses = {"http.conf"}

    with pytest.raises(ConflictError):
        await service.disable()

    assert service.is_enabled()
    assert _active(tls) == "https.conf"

    nginx.refuses = set()
    await service.disable()
    assert not service.is_enabled()
    assert told == ["v1:tls_enabled", "v1:tls_disabled"]


@pytest.mark.asyncio
async def test_disable_works_where_there_is_no_nginx(
    tls: TLSSettings, nginx: Nginx, told: list[str], pairs: list[tuple[bytes, bytes]]
) -> None:
    """A leftover pair makes the cookie HTTPS-only, so it must be removable there too."""
    service = TLSService(tls)
    await service.enable_custom(*pairs[0])
    nginx.error = FileNotFoundError("nginx")
    await service.disable()
    assert not service.is_enabled()


def _certificate(start: timedelta, end: timedelta) -> tuple[bytes, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now + start)
        .not_valid_after(now + end)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM), key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("start", "end", "words"), [(-20, -10, "expired on"), (10, 20, "not valid before")]
)
async def test_a_certificate_out_of_its_time_is_refused(
    tls: TLSSettings, nginx: Nginx, told: list[str], start: int, end: int, words: str
) -> None:
    pair = _certificate(timedelta(days=start), timedelta(days=end))
    with pytest.raises(ValidationError, match=words):
        await TLSService(tls).enable_custom(*pair)
    assert _files(tls) == {}


@pytest.mark.asyncio
async def test_a_save_during_a_switch_that_fails_leaves_sign_in_over_http(
    tls: TLSSettings,
    nginx: Nginx,
    pairs: list[tuple[bytes, bytes]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The save loads the settings while the new pair is on disk: an HTTPS-only cookie."""
    monkeypatch.setenv("CHAOSCYPHER_DATA_DIR", str(tmp_path))
    file = tmp_path / "settings.yaml"
    file.write_text(yaml.safe_dump({"tls": tls.model_dump(mode="json")}), encoding="utf-8")
    manager = ConfigManager(settings_path=str(file))
    during: list[bool] = []

    def refuse(_address: tuple[str, int], timeout: float) -> str:
        saved = manager.update_settings({"lexicon": {"timeout": 61}})
        during.append(saved.local_auth.cookie_secure)
        raise ConnectionRefusedError

    monkeypatch.setattr(ssl, "get_server_certificate", refuse)
    try:
        with pytest.raises(ConflictError):
            await TLSService(tls).enable_custom(*pairs[0])
        assert during[0] is True
        assert get_settings().local_auth.cookie_secure is False
        assert get_settings().lexicon.timeout == 61
    finally:
        set_settings(Settings())


@pytest.mark.asyncio
async def test_one_file_that_cannot_be_put_back_does_not_stop_the_others(
    tls: TLSSettings,
    nginx: Nginx,
    told: list[str],
    pairs: list[tuple[bytes, bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = TLSService(tls)
    await service.enable_custom(*pairs[0])
    nginx.refuses = {"https.conf"}
    real = tls_module.write_certificate

    def full(path: Path, data: bytes) -> None:
        if data == pairs[0][0]:
            raise OSError(28, "No space left on device")
        real(path, data)

    monkeypatch.setattr(tls_module, "write_certificate", full)
    with pytest.raises(ConflictError, match=r"server\.crt could not be put back"):
        await service.enable_custom(*pairs[1])
    assert _files(tls)["server.key"] == pairs[0][1]
    assert _active(tls) == "https.conf"


@pytest.mark.asyncio
async def test_a_request_given_up_does_not_let_a_second_switch_in(
    tls: TLSSettings,
    nginx: Nginx,
    told: list[str],
    pairs: list[tuple[bytes, bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = TLSService(tls)
    entered, release = threading.Event(), threading.Event()
    inside: list[int] = []

    def wait() -> None:
        inside.append(1)
        assert len(inside) == 1
        entered.set()
        release.wait(5)
        inside.pop()

    monkeypatch.setattr(service, "_wait_until_served", wait)
    first = asyncio.create_task(service.enable_custom(*pairs[0]))
    await asyncio.to_thread(entered.wait, 5)
    first.cancel()
    second = asyncio.create_task(service.enable_custom(*pairs[1]))
    await asyncio.sleep(0.5)  # a second switch that is let in shows within this time
    assert not second.done()
    assert len(inside) == 1
    release.set()
    await second
    assert _files(tls) == {"server.crt": pairs[1][0], "server.key": pairs[1][1]}


@pytest.mark.asyncio
@pytest.mark.parametrize("works", [True, False])
async def test_a_mistake_in_the_settings_file_does_not_replace_the_result(
    tls: TLSSettings,
    nginx: Nginx,
    told: list[str],
    pairs: list[tuple[bytes, bytes]],
    monkeypatch: pytest.MonkeyPatch,
    works: bool,
) -> None:
    def broken() -> None:
        msg = "line 3"
        raise ConfigError(msg)

    monkeypatch.setattr(tls_module, "reload_settings", broken)
    nginx.serves_nothing = not works
    service = TLSService(tls)
    if works:
        await service.enable_custom(*pairs[0])
    else:
        with pytest.raises(ConflictError, match="HTTPS was not turned on"):
            await service.enable_custom(*pairs[0])
    assert service.is_enabled() is works
