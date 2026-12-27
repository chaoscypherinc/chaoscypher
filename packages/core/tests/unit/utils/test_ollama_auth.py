# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``llm.ollama_api_keys``: an Ollama server's key goes to that server and nowhere else.

Until 2026-12-23 only the ``ollama`` library sent a key (``OLLAMA_API_KEY``, to whatever
server it called); embedding, the health checks and the model pages sent none.
"""

from __future__ import annotations

import ast
import traceback
from pathlib import Path

import httpx
import pytest
from structlog.testing import capture_logs

from chaoscypher_core.adapters.embedding.factory import create_embedding_provider, provider_inputs
from chaoscypher_core.adapters.embedding.ollama_provider import OllamaEmbeddingProvider
from chaoscypher_core.adapters.llm.load_balancer import provider_config_fingerprint
from chaoscypher_core.adapters.llm.providers.ollama_provider import (
    ollama_model_build,
    ollama_runtime_config,
)
from chaoscypher_core.app_config import Settings, mask_settings_dict, set_settings
from chaoscypher_core.app_config.manager import ConfigManager
from chaoscypher_core.exceptions import ConfigError, ConflictError, ValidationError
from chaoscypher_core.settings import EngineSettings, LLMSettings
from chaoscypher_core.utils import url_safety
from chaoscypher_core.utils.ollama_auth import (
    OllamaKeyNotSentError,
    ollama_auth,
    server_address,
)


_KEY = "made-up-key-one"  # pragma: allowlist secret
_OTHER_KEY = "made-up-key-two"  # pragma: allowlist secret
_SERVER = "https://ollama.example.com"
_OTHER_SERVER = "https://other.example.com"


@pytest.fixture(autouse=True)
def _no_key_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)


def _text(error: BaseException) -> str:
    """The error as a log with a traceback shows it."""
    return "".join(traceback.format_exception(error))


def _llm(keys: object = None, *urls: str) -> LLMSettings:
    """Settings as settings.yaml hands them over, with an instance for each URL."""
    instances = [
        {"id": f"i{n}", "name": f"i{n}", "base_url": url, "enabled": True}
        for n, url in enumerate(urls or (_SERVER,))
    ]
    return LLMSettings.model_validate({"ollama_api_keys": keys, "ollama_instances": instances})


def _sent(llm: LLMSettings, url: str, **headers: str) -> str | None:
    """The Authorization header that reaches ``url``."""
    seen: list[str | None] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization"))
        return httpx.Response(200)

    with httpx.Client(transport=httpx.MockTransport(answer), auth=ollama_auth(llm)) as client:
        client.get(url, headers=headers)
    return seen[0]


def _resolve_to(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> None:
    import ipaddress

    monkeypatch.setattr(
        url_safety, "_resolve_all", lambda _host: [ipaddress.ip_address(a) for a in addresses]
    )


class TestWhoGetsTheKey:
    @pytest.mark.parametrize(
        "url", [_SERVER, f"{_SERVER}/api/tags", f"{_SERVER}:443/", "https://OLLAMA.example.com"]
    )
    def test_the_server_it_was_given_for(self, url: str) -> None:
        assert _sent(_llm({_SERVER: _KEY}), url) == f"Bearer {_KEY}"

    @pytest.mark.parametrize(
        "url",
        [
            "https://other.example.com",
            "https://ollama.example.com.evil.example",
            "https://ollama.example.com:8443",
            "http://ollama.example.com",
            "https://ollama.example.com@evil.example/",
        ],
    )
    def test_no_other_server(self, url: str) -> None:
        assert _KEY not in (_sent(_llm({_SERVER: _KEY}), url) or "")

    def test_each_instance_gets_its_own(self) -> None:
        second = "https://second.example.com"
        llm = _llm({_SERVER: _KEY, second: _OTHER_KEY}, _SERVER, second)
        assert _sent(llm, _SERVER) == f"Bearer {_KEY}"
        assert _sent(llm, second) == f"Bearer {_OTHER_KEY}"

    @pytest.mark.parametrize("status", [302, 307])
    def test_a_redirect_to_another_server_leaves_it_behind(self, status: int) -> None:
        seen: dict[str, str | None] = {}

        def answer(request: httpx.Request) -> httpx.Response:
            seen[request.url.host] = request.headers.get("Authorization")
            if request.url.host == "ollama.example.com":
                return httpx.Response(status, headers={"Location": "https://other.example.com/"})
            return httpx.Response(200)

        with httpx.Client(
            transport=httpx.MockTransport(answer),
            auth=ollama_auth(_llm({_SERVER: _KEY})),
            follow_redirects=True,
        ) as client:
            client.get(_SERVER)
        assert seen == {"ollama.example.com": f"Bearer {_KEY}", "other.example.com": None}

    def test_a_name_and_password_in_the_address_still_work(self) -> None:
        address = "https://name:word@ollama.example.com"  # pragma: allowlist secret
        assert (_sent(_llm(), address) or "").startswith("Basic ")


class TestPlainHttp:
    @pytest.mark.parametrize(
        "address", ["127.0.0.1", "192.168.1.5", "10.0.0.5", "100.64.0.5", "[::1]"]
    )
    def test_a_local_address_gets_the_key(self, address: str) -> None:
        url = f"http://{address}:11434"
        assert _sent(_llm({url: _KEY}, url), url) == f"Bearer {_KEY}"

    def test_a_name_that_leads_over_the_internet_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _resolve_to(monkeypatch, "192.168.1.5", "8.8.8.8")
        url = "http://ollama.example.com:11434"
        with capture_logs() as logs, pytest.raises(OllamaKeyNotSentError, match="https://") as err:
            _sent(_llm({url: _KEY}, url), url)
        assert _KEY not in f"{err.value}{logs}"

    def test_an_unknown_name_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _resolve_to(monkeypatch)
        url = "http://ollama.example.com:11434"
        with pytest.raises(httpx.ConnectError):
            _sent(_llm({url: _KEY}, url), url)

    async def test_the_async_client_refuses_it_too(self) -> None:
        url = "http://8.8.8.8:11434"
        transport = httpx.MockTransport(lambda _request: httpx.Response(200))
        async with httpx.AsyncClient(
            transport=transport, auth=ollama_auth(_llm({url: _KEY}, url))
        ) as client:
            with pytest.raises(OllamaKeyNotSentError):
                await client.get(url)

    def test_a_server_without_a_key_is_not_checked(self) -> None:
        assert _sent(_llm(None, "http://8.8.8.8:11434"), "http://8.8.8.8:11434") is None


class TestTheEnvironmentVariable:
    """``OLLAMA_API_KEY`` names no server, and the ``ollama`` library sends it to every one."""

    def test_it_is_the_key_of_the_only_server(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OLLAMA_API_KEY", _KEY)
        assert _sent(_llm(), _SERVER) == f"Bearer {_KEY}"
        assert _sent(_llm(), "https://other.example.com") is None

    def test_the_setting_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OLLAMA_API_KEY", _KEY)
        assert _sent(_llm({_SERVER: _OTHER_KEY}), _SERVER) == f"Bearer {_OTHER_KEY}"

    def test_with_two_servers_nobody_gets_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OLLAMA_API_KEY", _KEY)
        llm = _llm(None, _SERVER, "https://second.example.com")
        with capture_logs() as logs:
            assert _sent(llm, _SERVER, Authorization=f"Bearer {_KEY}") is None
        assert [entry["event"] for entry in logs] == ["ollama_environment_key_not_sent"]
        assert _KEY not in repr(logs)

    @pytest.mark.parametrize("keys", [None, {_SERVER: _OTHER_KEY}])
    def test_the_library_itself_does_not_send_it_elsewhere(
        self, monkeypatch: pytest.MonkeyPatch, keys: dict[str, str] | None
    ) -> None:
        """The real ``ollama`` client, which adds the variable's key to every request."""
        from ollama import Client

        monkeypatch.setenv("OLLAMA_API_KEY", _KEY)
        seen: dict[str, str | None] = {}

        def answer(request: httpx.Request) -> httpx.Response:
            seen[request.url.host] = request.headers.get("Authorization")
            return httpx.Response(200, json={"models": []})

        llm = _llm(keys, _SERVER, "https://second.example.com")
        for url in (_SERVER, "https://second.example.com"):
            Client(host=url, auth=ollama_auth(llm), transport=httpx.MockTransport(answer)).list()
        assert seen == {
            "ollama.example.com": f"Bearer {_OTHER_KEY}" if keys else None,
            "second.example.com": None,
        }

    @pytest.mark.parametrize("later", [None, "another-made-up-key"])
    def test_a_client_made_before_the_variable_changed(
        self, monkeypatch: pytest.MonkeyPatch, later: str | None
    ) -> None:
        """The library keeps the key it read when the client was made."""
        from ollama import Client

        monkeypatch.setenv("OLLAMA_API_KEY", _KEY)
        seen: list[str | None] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("Authorization"))
            return httpx.Response(200, json={"models": []})

        llm = _llm(None, _SERVER, "https://second.example.com")
        client = Client(host=_SERVER, auth=ollama_auth(llm), transport=httpx.MockTransport(answer))
        if later is None:
            monkeypatch.delenv("OLLAMA_API_KEY")
        else:
            monkeypatch.setenv("OLLAMA_API_KEY", later)
        client.list()
        assert seen == [None]


class TestTheSetting:
    def test_json_text_from_the_environment(self) -> None:
        llm = _llm(f'{{"{_SERVER}": "{_KEY}"}}')
        assert llm.ollama_api_keys[_SERVER].get_secret_value() == _KEY

    def test_it_is_saved_plain_and_shown_masked(self) -> None:
        llm = _llm({_SERVER: _KEY})
        assert _KEY not in repr(llm)
        dumped = llm.model_dump()
        assert dumped["ollama_api_keys"] == {_SERVER: _KEY}
        assert LLMSettings.model_validate(dumped).ollama_api_keys == llm.ollama_api_keys
        shown = mask_settings_dict({"llm": dumped})["llm"]["ollama_api_keys"]
        assert list(shown) == [_SERVER]
        assert _KEY not in repr(shown)

    def test_an_empty_value_is_no_key(self) -> None:
        assert _sent(_llm({_SERVER: ""}), _SERVER) is None
        assert _sent(_llm({_SERVER: None}), _SERVER) is None

    def test_two_spellings_are_one_server_and_the_last_counts(self) -> None:
        llm = _llm({"https://OLLAMA.example.com:443/": _OTHER_KEY, _SERVER: _KEY})
        assert llm.model_dump()["ollama_api_keys"] == {_SERVER: _KEY}
        kept = _llm({"http://localhost:11434/api": _KEY})
        assert list(kept.ollama_api_keys) == ["http://localhost:11434"]

    @pytest.mark.parametrize("spelling", [_SERVER, "https://OLLAMA.example.com:443/"])
    @pytest.mark.parametrize("new", ["", _OTHER_KEY])
    @pytest.mark.parametrize("by_hand", [False, True])
    def test_a_save_replaces_or_removes_the_key(
        self, tmp_path: Path, spelling: str, new: str, by_hand: bool
    ) -> None:
        """The old key is gone from the file and from the settings in use."""
        file = tmp_path / "settings.yaml"
        kept = "https://second.example.com"
        if by_hand:
            text = f"llm:\n  ollama_api_keys:\n    {_SERVER}/: {_KEY}\n    {kept}: kept\n"
            file.write_text(text, encoding="utf-8")
        manager = ConfigManager(settings_path=str(file))
        if not by_hand:
            manager.update_settings({"llm": {"ollama_api_keys": {_SERVER: _KEY, kept: "kept"}}})
        assert _KEY in file.read_text(encoding="utf-8")

        try:
            llm = manager.update_settings({"llm": {"ollama_api_keys": {spelling: new}}}).llm
        finally:
            set_settings(Settings())

        assert _KEY not in file.read_text(encoding="utf-8")
        assert _sent(llm, _SERVER) == (f"Bearer {new}" if new else None)
        assert _sent(llm, kept) == "Bearer kept"

    @pytest.mark.parametrize(
        "keys",
        [
            {_KEY: _SERVER},
            {"ollama.example.com": _KEY},
            {"ftp://ollama.example.com": _KEY},
            {f"https://name:{_KEY}@ollama.example.com": "x"},
            {_SERVER: f"{_KEY}\r\nX-Injected: 1"},
            {_SERVER: [_KEY]},
            [_KEY],
            f"{_SERVER}={_KEY}",
        ],
    )
    def test_a_wrong_one_is_refused_without_repeating_the_key(self, keys: object) -> None:
        with pytest.raises(ValidationError) as err:
            _llm(keys)
        assert "ollama_api_keys" in str(err.value)
        assert _KEY not in str(err.value)

    def test_a_wrong_map_in_the_file_is_a_mistake_in_the_file(self, tmp_path: Path) -> None:
        """At the start and at a save it is the file's error, never one of what was sent."""
        file = tmp_path / "settings.yaml"
        manager = ConfigManager(settings_path=str(file))
        file.write_text(f"llm:\n  ollama_api_keys:\n    {_KEY}: {_SERVER}\n", encoding="utf-8")
        broken = file.read_bytes()

        with pytest.raises(ConfigError, match="ollama_api_keys") as at_start:
            Settings.load_from_yaml(file)
        assert str(file) in str(at_start.value)
        with (
            capture_logs() as logs,
            pytest.raises(ConflictError, match="Nothing was saved") as at_save,
        ):
            manager.update_settings({"llm": {"ollama_api_keys": {_OTHER_SERVER: _OTHER_KEY}}})

        assert file.read_bytes() == broken
        for shown in (_text(at_start.value), _text(at_save.value), str(logs)):
            assert _KEY not in shown

    @pytest.mark.parametrize("url", ["", "localhost:11434", "http://", "http://[::1"])
    def test_what_is_no_address(self, url: str) -> None:
        with pytest.raises(ValueError, match="address"):
            server_address(url)


class TestTheClients:
    async def test_the_model_build_sends_it(self) -> None:
        seen: list[str | None] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("Authorization"))
            return httpx.Response(200, json={})

        await ollama_model_build(
            _SERVER,
            "m",
            transport=httpx.MockTransport(answer),
            auth=ollama_auth(_llm({_SERVER: _KEY})),
        )
        assert seen
        assert set(seen) == {f"Bearer {_KEY}"}

    async def test_the_embedding_client_sends_it(self) -> None:
        provider = OllamaEmbeddingProvider(
            model_name="m",
            vector_dimensions=2,
            base_url=_SERVER,
            auth=ollama_auth(_llm({_SERVER: _KEY})),
        )
        request = httpx.Request("POST", f"{_SERVER}/api/embed")
        flow = provider._get_client().auth.async_auth_flow(request)
        assert (await anext(flow)).headers["Authorization"] == f"Bearer {_KEY}"
        await flow.aclose()
        await provider.aclose()

    @pytest.mark.parametrize(("server", "key"), [(_SERVER, _KEY), (_OTHER_SERVER, _OTHER_KEY)])
    async def test_the_embedder_of_the_settings_sends_its_own_servers_key(
        self, server: str, key: str
    ) -> None:
        """Built by the factory, with the embedding server beside another one for the chat."""
        settings = EngineSettings(
            llm=_llm({_SERVER: _KEY, _OTHER_SERVER: _OTHER_KEY}, _SERVER, _OTHER_SERVER)
        )
        settings.embedding.provider = "ollama"
        settings.embedding.ollama_api_base = server
        settings.cache.embeddings.enabled = False
        provider = create_embedding_provider(settings)
        assert isinstance(provider, OllamaEmbeddingProvider)
        flow = provider._get_client().auth.async_auth_flow(
            httpx.Request("POST", f"{provider.base_url}/api/embed")
        )
        assert (await anext(flow)).headers["Authorization"] == f"Bearer {key}"
        await flow.aclose()
        await provider.aclose()

    def test_a_changed_key_makes_new_providers(self) -> None:
        def engine(key: str) -> EngineSettings:
            settings = EngineSettings(llm=_llm({_SERVER: key}))
            settings.embedding.provider = "ollama"
            return settings

        one, two = engine(_KEY), engine(_OTHER_KEY)
        assert provider_inputs(one) == provider_inputs(engine(_KEY))
        assert provider_inputs(one) != provider_inputs(two)
        prints = [
            provider_config_fingerprint(ollama_runtime_config(settings.llm))
            for settings in (one, engine(_KEY), two)
        ]
        assert prints[0] == prints[1] != prints[2]


# ---------------------------------------------------------------------------
# No client without it
# ---------------------------------------------------------------------------

_PACKAGES = Path(__file__).resolve().parents[4]
_OLLAMA_PATHS = (
    "/api/tags",
    "/api/chat",
    "/api/generate",
    "/api/embed",  # and /api/embeddings
    "/api/pull",
    "/api/show",
    "/api/delete",
    "/api/ps",
    "/api/version",
)
# Each library client, with the argument that carries ``auth``.
_LIBRARY_CLIENTS = {
    "ChatOllama": "client_kwargs",
    "OllamaLLM": "client_kwargs",
    "OllamaEmbedding": "client_kwargs",
    "OllamaEmbeddings": "client_kwargs",
    "ollama.Client": "auth",
    "ollama.AsyncClient": "auth",
}


def _calls_without_auth(source: str) -> list[int]:
    """Lines of a file that calls Ollama where a client or request is made without the key.

    An ``httpx`` client may be made in one function and used in another, so any file that
    names an Ollama path counts; a ``urllib`` request is judged in its own function (the
    setup wizard also asks cloud providers), and never has it.
    """
    tree = ast.parse(source)

    def calls(root: ast.AST) -> list[tuple[str, ast.Call]]:
        return [(ast.unparse(n.func), n) for n in ast.walk(root) if isinstance(n, ast.Call)]

    def passes(call: ast.Call, argument: str) -> bool:
        return any(word.arg in (argument, None) for word in call.keywords)

    def talks(root: ast.AST) -> bool:
        return any(
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value.startswith(_OLLAMA_PATHS)
            for node in ast.walk(root)
        )

    # ``from ollama import Client`` is ``ollama.Client`` under a short name.
    imported = {
        alias.asname or alias.name: f"ollama.{alias.name}"
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "ollama"
        for alias in node.names
    }
    bad = []
    for name, call in calls(tree):
        known = imported.get(name, name)
        carrier = _LIBRARY_CLIENTS.get(known) or _LIBRARY_CLIENTS.get(known.split(".")[-1])
        if carrier and not passes(call, carrier):
            bad.append(call.lineno)
    if talks(tree):
        bad += [
            call.lineno
            for name, call in calls(tree)
            if name
            in ("httpx.AsyncClient", "httpx.Client", "checked_client", "checked_sync_client")
            and not passes(call, "auth")
        ]
    for function in ast.walk(tree):
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef) and talks(function):
            inside = calls(function)
            bad += [call.lineno for name, call in inside if name.endswith("request.Request")]
    return bad


def test_every_ollama_client_is_given_the_keys() -> None:
    found: dict[str, list[int]] = {}
    checked = 0
    for file in sorted(_PACKAGES.glob("*/src/**/*.py")):
        source = file.read_text(encoding="utf-8")
        if "llama" not in source:
            continue
        checked += 1
        if lines := _calls_without_auth(source):
            found[file.relative_to(_PACKAGES).as_posix()] = lines
    assert checked > 10
    assert not found, f"give these Ollama clients auth=ollama_auth(settings.llm): {found}"


@pytest.mark.parametrize(
    "source",
    [
        "async def f(url):\n    async with httpx.AsyncClient(timeout=1) as c:\n"
        "        await c.get(f'{url}/api/tags')\n",
        "def f(url):\n    return urllib.request.Request(f'{url}/api/pull')\n",
        "def f(url):\n    return ChatOllama(base_url=url)\n",
        "def f(url):\n    return langchain_ollama.OllamaEmbeddings(base_url=url)\n",
        "def f(url):\n    return ollama.AsyncClient(host=url)\n",
        "from ollama import Client as C\ndef f(url):\n    return C(host=url)\n",
        "def f(url):\n    return httpx.Client().get(f'{url}/api/version')\n",
        "async def f(url):\n    async with checked_client(SETTING, timeout=1) as c:\n"
        "        await c.get(f'{url}/api/tags')\n",
        "def f(url):\n    return checked_sync_client(SETTING).get(f'{url}/api/tags')\n",
    ],
)
def test_the_guard_sees_a_client_without_them(source: str) -> None:
    assert _calls_without_auth(source)
