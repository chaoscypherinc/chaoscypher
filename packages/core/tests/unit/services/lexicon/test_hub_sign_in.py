# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The hub sign-in in settings.yaml: kept, sent to its own hub only, and dropped with it."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from structlog.testing import capture_logs

from chaoscypher_core import app_config
from chaoscypher_core.app_config import get_config_manager, get_settings, mask_settings_dict
from chaoscypher_core.exceptions import ConflictError, ExternalServiceError
from chaoscypher_core.services.lexicon import (
    AuthConfig,
    LexiconAnswerError,
    LexiconAuthConfig,
    LexiconClient,
    LexiconClientError,
    LexiconDeviceCodeRequest,
    LexiconDownloadRequest,
    LexiconLoginRequest,
    LexiconPlainHttpError,
    LexiconPollRequest,
    LexiconSearchRequest,
    LexiconService,
    LexiconSignInError,
    LexiconTokenRequest,
    LexiconUploadRequest,
    SettingsLexiconStorage,
)
from chaoscypher_core.services.lexicon.models import expiry_of
from chaoscypher_core.settings import hub_address, same_hub
from chaoscypher_core.testing.checked_answers import CHECKED_TRANSPORT, answering


HUB = "https://hub.example"
OTHER = "https://other.example"
TOKEN = "made-up-access-token"  # gitleaks:allow (made up)
REFRESH = "made-up-refresh-value"  # gitleaks:allow (made up)


DEVICE = {
    "device_code": "d",
    "user_code": "ABCD",
    "verification_uri": f"{HUB}/device",
}


@pytest.fixture
def path(monkeypatch: pytest.MonkeyPatch, data_dir_in_tmp: Path) -> Iterator[Path]:
    """The settings file of a fresh installation whose hub is ``HUB``."""
    monkeypatch.delenv("LEXICON_URL", raising=False)

    def forget() -> None:
        get_config_manager.cache_clear()
        get_settings.cache_clear()
        app_config._settings = None

    file = data_dir_in_tmp / "settings.yaml"
    file.write_text(yaml.safe_dump({"lexicon": {"url": HUB}}), encoding="utf-8")
    forget()
    yield file
    forget()


def _stored(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")).get("lexicon") or {}


def _sign_in(url: str = HUB, **auth: Any) -> None:
    SettingsLexiconStorage().save_credentials(
        url,
        LexiconAuthConfig(**{"token": TOKEN, "refresh_token": REFRESH, "username": "jane", **auth}),
    )


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[httpx.Request]]:
    """Answer every request with one response; the returned list holds the requests."""

    def answer(status: int, **response: Any) -> list[httpx.Request]:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(status, **response)

        monkeypatch.setattr(CHECKED_TRANSPORT, answering(handler))
        return seen

    return answer


class TestKept:
    """A sign-in survives the request, and everybody reads the same one."""

    @pytest.mark.asyncio
    async def test_device_sign_in_is_there_for_the_next_request(
        self, path: Path, hub: Callable[..., Any]
    ) -> None:
        hub(
            200,
            json={
                "access_token": TOKEN,
                "refresh_token": REFRESH,
                "username": "jane",
                "expires_in": 3600,
            },
        )
        answer = await LexiconService(SettingsLexiconStorage()).poll_device_token(
            LexiconPollRequest(device_code="d")
        )
        assert answer.success
        assert answer.lexicon_url == HUB

        status = LexiconService(SettingsLexiconStorage()).get_auth_status()
        assert (status.authenticated, status.username) == (True, "jane")
        assert TOKEN not in answer.model_dump_json() + status.model_dump_json()
        stored = _stored(path)
        assert (stored["token"], stored["signed_in_hub"]) == (TOKEN, HUB)
        assert datetime.fromisoformat(stored["expires_at"]) > datetime.now(UTC)

    @pytest.mark.asyncio
    async def test_an_answer_without_a_token_is_no_sign_in(
        self, path: Path, hub: Callable[..., Any]
    ) -> None:
        hub(200, json={"username": "jane"})
        with pytest.raises(LexiconClientError):
            await LexiconService(SettingsLexiconStorage()).login(
                LexiconLoginRequest(username="jane", password="x")
            )
        assert _stored(path) == {"url": HUB}

    @pytest.mark.skipif(os.name != "posix", reason="file modes")
    def test_nobody_else_can_read_the_file(self, path: Path) -> None:
        path.chmod(0o644)
        _sign_in()
        assert path.stat().st_mode & 0o077 == 0

    def test_the_settings_in_use_have_it_too(self, path: Path) -> None:
        before = get_settings()
        _sign_in()
        assert get_settings().lexicon.username == "jane"
        assert get_settings().llm == before.llm

    def test_a_save_by_another_process_is_seen(self, path: Path) -> None:
        get_settings()
        path.write_text(
            yaml.safe_dump({"lexicon": {"url": HUB, "token": TOKEN, "signed_in_hub": HUB}}),
            encoding="utf-8",
        )
        creds = SettingsLexiconStorage().load_credentials()
        assert creds is not None
        # Signing out removes it although this process never loaded it.
        LexiconService(SettingsLexiconStorage()).logout()
        assert _stored(path) == {"url": HUB}

    def test_a_new_sign_in_replaces_the_whole_old_one(self, path: Path) -> None:
        _sign_in(expires_at="2030-01-01T00:00:00+00:00")
        _sign_in(token="second", refresh_token=None, username=None)
        assert _stored(path) == {"url": HUB, "token": "second", "signed_in_hub": HUB}

    def test_the_same_person_signs_in_again(self, path: Path) -> None:
        _sign_in(expires_at="2020-01-01T00:00:00+00:00")
        _sign_in()
        assert _stored(path)["username"] == "jane"
        assert SettingsLexiconStorage().load_credentials().is_authenticated  # type: ignore[union-attr]

    def test_sign_out_leaves_the_address(self, path: Path) -> None:
        _sign_in()
        answer = LexiconService(SettingsLexiconStorage()).logout()
        assert answer.success
        assert _stored(path) == {"url": HUB}
        assert TOKEN not in path.read_text(encoding="utf-8")
        assert get_settings().lexicon.token is None

    def test_sign_out_says_when_the_environment_still_has_a_token(
        self, path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("CHAOSCYPHER_LEXICON__TOKEN", "from-env")
        monkeypatch.setenv("CHAOSCYPHER_LEXICON__SIGNED_IN_HUB", HUB)
        answer = LexiconService(SettingsLexiconStorage()).logout()
        assert not answer.success
        assert "environment variable" in answer.message

    def test_a_broken_settings_file_is_left_as_it_is(self, path: Path) -> None:
        get_settings()
        get_config_manager()
        path.write_text("lexicon: [", encoding="utf-8")
        with pytest.raises(ConflictError, match="Nothing was saved"):
            _sign_in()
        assert path.read_text(encoding="utf-8") == "lexicon: ["


class TestOnlyItsOwnHub:
    """The token goes to the hub it came from, and to no other."""

    def test_signing_in_to_another_hub_makes_it_the_hub(self, path: Path) -> None:
        _sign_in(f"{OTHER}/api/v1")
        assert _stored(path)["url"] == f"{OTHER}/api/v1"
        assert _stored(path)["signed_in_hub"] == OTHER
        assert SettingsLexiconStorage().load_credentials() is not None

    def test_a_changed_address_drops_the_sign_in(self, path: Path) -> None:
        _sign_in(expires_at="2030-01-01T00:00:00+00:00")
        get_config_manager().update_settings({"lexicon": {"url": OTHER}})
        assert _stored(path) == {"url": OTHER}
        # Going back does not bring it back.
        get_config_manager().update_settings({"lexicon": {"url": HUB}})
        assert SettingsLexiconStorage().load_credentials() is None

    def test_a_changed_address_drops_a_sign_in_this_process_never_saw(self, path: Path) -> None:
        get_config_manager()
        path.write_text(
            yaml.safe_dump({"lexicon": {"url": HUB, "token": TOKEN, "signed_in_hub": HUB}}),
            encoding="utf-8",
        )
        get_config_manager().update_settings({"lexicon": {"url": OTHER}})
        assert _stored(path) == {"url": OTHER}

    def test_another_spelling_or_setting_keeps_it(self, path: Path) -> None:
        _sign_in()
        get_config_manager().update_settings(
            {"lexicon": {"url": "https://HUB.example:443/", "timeout": 61}}
        )
        assert SettingsLexiconStorage().load_credentials() is not None

    def test_a_token_set_by_hand_is_bound_to_the_address(self, path: Path) -> None:
        _sign_in()
        get_config_manager().update_settings({"lexicon": {"token": "by-hand"}})
        assert _stored(path) == {"url": HUB, "token": "by-hand", "signed_in_hub": HUB}
        get_config_manager().update_settings({"lexicon": {"token": None}})
        assert _stored(path) == {"url": HUB}

    @pytest.mark.parametrize("signed_in_hub", [OTHER, None, "not an address"])
    def test_a_token_of_another_or_unknown_hub_is_not_given_out(
        self, path: Path, signed_in_hub: str | None
    ) -> None:
        path.write_text(
            yaml.safe_dump(
                {"lexicon": {"url": HUB, "token": TOKEN, "signed_in_hub": signed_in_hub}}
            ),
            encoding="utf-8",
        )
        assert SettingsLexiconStorage().load_credentials() is None

    def test_lexicon_url_in_the_environment_does_not_get_it(
        self, path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _sign_in()
        monkeypatch.setenv("LEXICON_URL", OTHER)
        assert SettingsLexiconStorage().load_credentials() is None

    @pytest.mark.asyncio
    async def test_a_client_for_another_hub_does_not_send_it(
        self, path: Path, hub: Callable[..., Any]
    ) -> None:
        """The address may change between reading it and reading the token."""
        seen = hub(200, json={"data": {"hits": []}})
        auth = AuthConfig(token=TOKEN, hub=HUB)
        for url in (OTHER, HUB):
            async with LexiconClient(base_url=url, auth=auth) as client:
                await client.search("x")
        assert ["Authorization" in request.headers for request in seen] == [False, True]

    @pytest.mark.asyncio
    async def test_a_request_goes_to_the_hub_in_the_settings(
        self, path: Path, hub: Callable[..., Any]
    ) -> None:
        """Not to the one that was set when the program started."""
        seen = hub(200, json=DEVICE)
        service = LexiconService(SettingsLexiconStorage())
        await service.request_device_code(LexiconDeviceCodeRequest())
        get_config_manager().update_settings({"lexicon": {"url": OTHER}})
        await service.request_device_code(LexiconDeviceCodeRequest())
        assert [request.url.host for request in seen] == ["hub.example", "other.example"]

    @pytest.mark.parametrize(
        ("one", "other", "same"),
        [
            ("https://hub.example", "https://hub.example/api/v1/", True),
            ("https://hub.example/x", "https://hub.example/y", False),
            ("https://hub.example", "http://hub.example", False),
            ("https://hub.example", "https://hub.example:8443", False),
            ("https://hub.example", "https://hub.example.evil.example", False),
            ("https://hub.example", "https://hub.example@evil.example", False),
            ("https://hub.example", "https://evil.example\\@hub.example", False),
            ("https://hub.example", "https://hub.example:port", False),
            ("nonsense", "nonsense", False),
            (None, None, False),
        ],
    )
    def test_same_hub(self, one: str | None, other: str | None, same: bool) -> None:
        assert same_hub(one, other) is same

    def test_the_address_leaves_out_a_password(self) -> None:
        address = "https://user:pw@hub.example/"  # gitleaks:allow  # pragma: allowlist secret
        assert hub_address(address) == HUB  # the password is made up


class TestRefusedOrExpired:
    """The person is told to sign in again, and the dead token is not sent on."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", ["upload", "search", "download"])
    async def test_a_refused_token(self, path: Path, hub: Callable[..., Any], call: str) -> None:
        _sign_in()
        seen = hub(401, json={"message": "jwt malformed"})
        service = LexiconService(SettingsLexiconStorage())
        run = _calls(service)[call]
        for _ in range(2):
            with pytest.raises(LexiconSignInError, match="Sign in again"):
                await run()
        # Sent once, not again after the hub refused it.
        assert sum("Authorization" in request.headers for request in seen) == 1
        status = service.get_auth_status()
        assert (status.authenticated, status.token_present, status.username) == (
            False,
            True,
            "jane",
        )

    @pytest.mark.asyncio
    async def test_an_expired_token_does_not_stop_a_public_search(
        self, path: Path, hub: Callable[..., Any]
    ) -> None:
        _sign_in(expires_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat())
        seen = hub(200, json={"data": {"hits": []}})
        service = LexiconService(SettingsLexiconStorage())
        await service.search(LexiconSearchRequest(query="x"))
        assert "Authorization" not in seen[0].headers
        with pytest.raises(LexiconSignInError, match="Sign in again"):
            await service.upload(b"x", LexiconUploadRequest())

    @pytest.mark.asyncio
    async def test_a_refusal_of_an_old_token_leaves_a_new_sign_in(self, path: Path) -> None:
        _sign_in(token="new")
        SettingsLexiconStorage().expire_credentials("old")
        assert SettingsLexiconStorage().load_credentials().is_authenticated  # type: ignore[union-attr]

    def test_a_sign_in_during_the_refusal_is_not_marked(
        self, path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Somebody signs in between the look at the file and the lock on it."""
        from chaoscypher_core.app_config import manager

        _sign_in(token="old")
        lock = manager.locked_folder

        def signed_in_meanwhile(folder: Path) -> Any:
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace("old", "newer"), encoding="utf-8")
            return lock(folder)

        monkeypatch.setattr(manager, "locked_folder", signed_in_meanwhile)
        SettingsLexiconStorage().expire_credentials("old")
        assert _stored(path)["token"] == "newer"
        assert "expires_at" not in _stored(path)

    @pytest.mark.asyncio
    async def test_without_a_sign_in(self, path: Path, hub: Callable[..., Any]) -> None:
        hub(401)
        with pytest.raises(LexiconSignInError, match="Sign in to the hub first"):
            await LexiconService(SettingsLexiconStorage()).upload(b"x", LexiconUploadRequest())

    @pytest.mark.asyncio
    async def test_a_wrong_password_is_not_a_lost_sign_in(
        self, path: Path, hub: Callable[..., Any]
    ) -> None:
        hub(401, json={"message": "wrong"})
        with pytest.raises(LexiconClientError) as exc:
            await LexiconService(SettingsLexiconStorage()).login(
                LexiconLoginRequest(username="jane", password="x")
            )
        assert not isinstance(exc.value, LexiconSignInError)

    def test_a_token_from_the_environment_is_not_marked(
        self, path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("CHAOSCYPHER_LEXICON__TOKEN", "from-env")
        SettingsLexiconStorage().expire_credentials("from-env")
        assert _stored(path) == {"url": HUB}

    @pytest.mark.parametrize(
        ("answer", "year"),
        [
            ({"expires_at": "2030-01-01T00:00:00Z"}, 2030),
            ({"expires_at": 1893456000}, 2030),
            ({"expires_at": 1893456000000}, 2030),
            ({"expires_at": "1893456000"}, 2030),
            ({"expires_in": 10**20}, None),
            ({"expires_at": 10**30}, None),
            ({"expires_at": "soon"}, None),
            ({"expires_at": True}, None),
            ({}, None),
        ],
    )
    def test_when_a_token_expires(self, answer: dict[str, Any], year: int | None) -> None:
        text = expiry_of(answer)
        assert (datetime.fromisoformat(text).year if text else None) == year


class TestNotShown:
    """The token is in the settings file and in the request to its hub, and nowhere else."""

    @pytest.mark.asyncio
    async def test_no_log_line_has_it(self, path: Path, hub: Callable[..., Any]) -> None:
        with capture_logs() as logs:
            hub(200, content=f'{{"access_token": "{TOKEN}"'.encode())
            with pytest.raises(LexiconClientError) as exc:
                await LexiconService(SettingsLexiconStorage()).poll_device_token(
                    LexiconPollRequest(device_code="d")
                )
            LexiconService(SettingsLexiconStorage()).set_token(
                LexiconTokenRequest(token=TOKEN, username="jane")
            )
            hub(401)
            with pytest.raises(LexiconSignInError):
                await LexiconService(SettingsLexiconStorage()).upload(b"x", LexiconUploadRequest())
            LexiconService(SettingsLexiconStorage()).logout()
        assert logs
        assert TOKEN not in str(logs)
        assert TOKEN not in str(exc.value) + str(exc.value.details)

    def test_the_settings_shown_and_reported_mask_it(self, path: Path) -> None:
        _sign_in()
        shown = mask_settings_dict(get_settings().model_dump(mode="json"))["lexicon"]
        assert TOKEN not in str(shown)
        assert shown["signed_in_hub"] == HUB

    def test_an_error_about_the_sign_in_does_not_quote_it(self) -> None:
        with pytest.raises(ValueError, match="token") as exc:
            LexiconAuthConfig(token=[TOKEN])  # type: ignore[arg-type]
        assert TOKEN not in str(exc.value)

    def test_the_refresh_value_is_not_kept(self, path: Path) -> None:
        """Nothing uses it yet. A new sign-in also removes one that is there."""
        path.write_text(
            yaml.safe_dump({"lexicon": {"url": HUB, "refresh_token": REFRESH}}), encoding="utf-8"
        )
        _sign_in()
        assert REFRESH not in path.read_text(encoding="utf-8")


class TestReadOften:
    """The page asks for the status often; the file holds much more than the hub."""

    def test_an_unchanged_file_is_read_once(
        self, path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _sign_in()
        reads: list[Any] = []
        load = app_config.Settings.load_from_yaml
        monkeypatch.setattr(
            app_config.Settings, "load_from_yaml", lambda file: reads.append(file) or load(file)
        )
        service = LexiconService(SettingsLexiconStorage())
        for _ in range(5):
            assert service.get_auth_status().authenticated
        assert len(reads) == 1

        monkeypatch.setenv("LEXICON_URL", OTHER)
        assert not service.get_auth_status().authenticated
        monkeypatch.delenv("LEXICON_URL")
        path.write_text(yaml.safe_dump({"lexicon": {"url": HUB}}), encoding="utf-8")
        assert not service.get_auth_status().token_present


class TestPlainHttp:
    """No sign-in, password or token crosses the internet unencrypted."""

    @pytest.fixture(autouse=True)
    def names(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Name resolution without a network."""
        known = {
            "public.example": ["8.8.8.8"],
            "home.example": ["192.168.7.7"],
            "both.example": ["192.168.7.7", "8.8.8.8"],
            "localhost": ["127.0.0.1"],
        }

        def resolve(host: str, *_: Any, **__: Any) -> list[Any]:
            if host not in known:
                raise OSError(host)
            return [(0, 0, 0, "", (address, 0)) for address in known[host]]

        monkeypatch.setattr("chaoscypher_core.utils.url_safety.socket.getaddrinfo", resolve)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "url", ["http://public.example", "http://8.8.8.8", "http://both.example:3001"]
    )
    async def test_a_public_hub(self, path: Path, hub: Callable[..., Any], url: str) -> None:
        seen = hub(200, json={**DEVICE, "token": TOKEN, "access_token": TOKEN})
        service = LexiconService(SettingsLexiconStorage())
        for ask in (
            service.request_device_code(LexiconDeviceCodeRequest(lexicon_url=url)),
            service.poll_device_token(LexiconPollRequest(device_code="d", lexicon_url=url)),
            service.login(LexiconLoginRequest(username="j", password="x", lexicon_url=url)),
        ):
            with pytest.raises(LexiconPlainHttpError, match="https"):
                await ask
        with pytest.raises(LexiconPlainHttpError, match="https"):
            service.set_token(LexiconTokenRequest(token=TOKEN, lexicon_url=url))
        assert seen == []
        assert _stored(path) == {"url": HUB}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "url",
        [
            "http://home.example",
            "http://localhost:3001",
            "http://[::1]:3001",
            "http://10.0.0.5",
            "https://public.example",
        ],
    )
    async def test_an_own_or_encrypted_hub(
        self, path: Path, hub: Callable[..., Any], url: str
    ) -> None:
        seen = hub(200, json={"token": TOKEN})
        service = LexiconService(SettingsLexiconStorage())
        await service.login(LexiconLoginRequest(username="j", password="x", lexicon_url=url))
        await service.search(LexiconSearchRequest(query="x"))
        assert "Authorization" in seen[-1].headers
        assert service.get_auth_status().note is None

    @pytest.mark.asyncio
    async def test_a_name_nobody_knows_is_not_reached(
        self, path: Path, hub: Callable[..., Any]
    ) -> None:
        seen = hub(200, json={"token": TOKEN})
        request = LexiconLoginRequest(username="j", password="x", lexicon_url="http://no.example")
        with pytest.raises(ExternalServiceError, match="not found"):
            await LexiconService(SettingsLexiconStorage()).login(request)
        assert seen == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", ["upload", "search", "download"])
    async def test_a_stored_token_stays_here(
        self, path: Path, hub: Callable[..., Any], call: str
    ) -> None:
        """Public packages work without it; what needs it says why it was not sent."""
        url = "http://public.example"
        _sign_in(url)
        service = LexiconService(SettingsLexiconStorage())
        seen = hub(200, json={"data": {"hits": []}})
        await service.search(LexiconSearchRequest(query="x"))
        seen += hub(401)
        with pytest.raises(LexiconPlainHttpError, match="https"):
            await _calls(service)[call]()
        assert all("Authorization" not in request.headers for request in seen)
        assert "https" in (service.get_auth_status().note or "")
        assert "expires_at" not in _stored(path)


def _calls(service: LexiconService) -> dict[str, Callable[[], Any]]:
    return {
        "upload": lambda: service.upload(b"x", LexiconUploadRequest()),
        "search": lambda: service.search(LexiconSearchRequest(query="x")),
        "download": lambda: service.download(
            LexiconDownloadRequest(owner_username="a", repo_name="b")
        ),
        "device": lambda: service.request_device_code(LexiconDeviceCodeRequest()),
        "poll": lambda: service.poll_device_token(LexiconPollRequest(device_code="d")),
        "login": lambda: service.login(LexiconLoginRequest(username="j", password="x")),
    }


class TestOddAnswers:
    """Whatever the hub answers, the person gets one plain sentence."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", ["upload", "search", "download", "device", "poll", "login"])
    @pytest.mark.parametrize(
        "answer",
        [
            {"status": 302, "headers": {"location": "http://169.254.169.254/"}},
            {"status": 307, "json": {"token": TOKEN}},
            {"status": 500, "text": "<html>"},
            {"status": 400, "json": {"message": ["x"], "details": "x"}},
            {"status": 400, "json": ["x"]},
        ],
    )
    async def test_a_redirect_or_error(
        self, path: Path, hub: Callable[..., Any], call: str, answer: dict[str, Any]
    ) -> None:
        _sign_in()
        seen = hub(**answer)
        with pytest.raises(LexiconClientError) as exc:
            await _calls(LexiconService(SettingsLexiconStorage()))[call]()
        assert len(seen) == 1
        assert isinstance(exc.value.message, str)
        if answer["status"] < 400:
            assert isinstance(exc.value, LexiconAnswerError)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", ["upload", "search", "device", "poll", "login"])
    @pytest.mark.parametrize(
        "answer",
        [
            {"text": "<html>"},
            {"json": [TOKEN]},
            {"json": None},
            {
                "json": {
                    "data": "x",
                    "token": {"a": TOKEN},
                    "access_token": [TOKEN],
                    "verification_uri": "javascript:alert(1)",
                }
            },
            {"json": {"data": {"hits": [1], "total": "many"}, **DEVICE, "expires_in": "soon"}},
        ],
    )
    async def test_an_answer_nobody_can_read(
        self, path: Path, hub: Callable[..., Any], call: str, answer: dict[str, Any]
    ) -> None:
        hub(200, **answer)
        service = LexiconService(SettingsLexiconStorage())
        if call == "upload":
            _sign_in()
        before = _stored(path)
        with pytest.raises(LexiconAnswerError) as exc:
            await _calls(service)[call]()
        assert TOKEN not in str(exc.value) + str(exc.value.details)
        assert exc.value.__cause__ is None or TOKEN not in str(exc.value.__cause__)
        assert _stored(path) == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", [{"json": {"data": {}}}, {"text": "<html>"}, {}])
    async def test_an_upload_the_hub_took_is_not_said_to_have_failed(
        self, path: Path, hub: Callable[..., Any], answer: dict[str, Any]
    ) -> None:
        _sign_in()
        hub(202, **answer)
        with pytest.raises(LexiconAnswerError, match="The hub took the upload"):
            await _calls(LexiconService(SettingsLexiconStorage()))["upload"]()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", ["upload", "download"])
    async def test_a_hub_that_is_not_there(
        self, path: Path, monkeypatch: pytest.MonkeyPatch, call: str
    ) -> None:
        _sign_in()

        def gone(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        monkeypatch.setattr(CHECKED_TRANSPORT, answering(gone))
        with pytest.raises(ExternalServiceError, match="unreachable"):
            await _calls(LexiconService(SettingsLexiconStorage()))[call]()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("uri", ["javascript:alert(1)", "file:///etc/passwd", "", "https:///x"])
    async def test_only_a_web_address_is_given_to_open(
        self, path: Path, hub: Callable[..., Any], uri: str
    ) -> None:
        service = LexiconService(SettingsLexiconStorage())
        hub(200, json={**DEVICE, "verification_uri": uri})
        with pytest.raises(LexiconAnswerError):
            await service.request_device_code(LexiconDeviceCodeRequest())
        hub(200, json={**DEVICE, "verification_uri_complete": uri})
        answer = await service.request_device_code(LexiconDeviceCodeRequest())
        assert answer.verification_uri_complete is None


class TestTokenOfTheEnvironment:
    """A sign-in does not replace it, so the answer says which one is used."""

    @pytest.mark.asyncio
    async def test_a_sign_in_says_that_it_stays_in_use(
        self, path: Path, hub: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hub(200, json={"token": TOKEN, "access_token": TOKEN})
        service = LexiconService(SettingsLexiconStorage())
        requests = _calls(service)
        for call in ("login", "poll"):
            assert (await requests[call]()).note is None
        monkeypatch.setenv("CHAOSCYPHER_LEXICON__TOKEN", "from-env")
        monkeypatch.setenv("CHAOSCYPHER_LEXICON__SIGNED_IN_HUB", HUB)
        answers = [await requests[call]() for call in ("login", "poll")]
        answers.append(service.set_token(LexiconTokenRequest(token=TOKEN)))
        for answer in answers:
            assert answer.success
            assert "environment variable" in (answer.note or "")
            assert "from-env" not in answer.model_dump_json()
