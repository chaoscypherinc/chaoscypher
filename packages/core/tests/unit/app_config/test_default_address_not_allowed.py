# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A default address that leads to a blocked range stops no settings, and gets no connection.

Rootless Podman gives ``host.docker.internal``, the image's default Ollama host, a
link-local address. The settings could then not be made at all: the container's first
start failed, and so did every save on an installation that names another server.
"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpcore
import pytest
import yaml
from pydantic import ValidationError

from chaoscypher_core.app_config import Settings, invalid_settings, set_settings
from chaoscypher_core.app_config.manager import ConfigManager


DEFAULT = "http://host.docker.internal:11434"
HUB = "http://host.docker.internal:3001"
OTHER = "http://ollama.test:11434"
_WITH_PASSWORD = (
    "http://me:hunter2@169.254.169.254:11434/v1?key=hunter2"  # pragma: allowlist secret
)


@pytest.fixture(autouse=True)
def _isolate_global_settings() -> Iterator[None]:
    yield
    set_settings(Settings())


@pytest.fixture
def addresses(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """What each name leads to: the image's default host as under rootless Podman."""
    known = {"host.docker.internal": "169.254.1.2", "ollama.test": "10.0.0.7"}

    def getaddrinfo(host: str, port: Any, *_args: Any, **_kwargs: Any) -> list[Any]:
        if host not in known:
            raise socket.gaierror(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (known[host], port or 0))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setenv("CHAOSCYPHER_OLLAMA_URL", DEFAULT)
    return known


@pytest.fixture
def dialled(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The addresses a client connected to; a server there sends every request to the default."""
    asked: list[str] = []
    answer = (
        b"HTTP/1.1 302 Found\r\nLocation: %s/api/tags\r\nContent-Length: 0\r\n\r\n"
        % DEFAULT.encode()
    )

    async def connect(_self: Any, host: str, *_args: Any) -> httpcore.AsyncNetworkStream:
        asked.append(host)
        return httpcore.AsyncMockStream([answer])

    def connect_sync(_self: Any, host: str, *_args: Any) -> httpcore.NetworkStream:
        asked.append(host)
        return httpcore.MockStream([answer])

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect_sync)
    return asked


@pytest.mark.usefixtures("addresses")
def test_a_first_start_makes_its_default_settings(tmp_path: Path) -> None:
    settings = ConfigManager(settings_path=str(tmp_path / "settings.yaml")).get_settings()
    assert settings.llm.primary_ollama_url == DEFAULT
    assert Settings(**settings.model_dump()).llm.primary_ollama_url == DEFAULT


@pytest.mark.usefixtures("addresses")
def test_the_hub_address_of_the_environment_stops_no_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The development compose file points the hub at the same host."""
    monkeypatch.setenv("CHAOSCYPHER_OLLAMA_URL", OTHER)
    monkeypatch.setenv("LEXICON_URL", HUB)
    manager = ConfigManager(settings_path=str(tmp_path / "settings.yaml"))
    assert manager.get_settings().lexicon.url == HUB
    assert manager.update_settings({"current_database": "second"}).lexicon.url == HUB


@pytest.mark.usefixtures("addresses")
def test_a_save_works_where_another_server_is_configured(tmp_path: Path) -> None:
    """Switching databases answered 500: the save compares with the defaults."""
    path = tmp_path / "settings.yaml"
    server = {"id": "default", "name": "Default", "base_url": OTHER}
    path.write_text(yaml.safe_dump({"llm": {"ollama_instances": [server]}}), encoding="utf-8")

    saved = ConfigManager(settings_path=str(path)).update_settings({"current_database": "second"})

    assert saved.current_database == "second"
    assert saved.llm.primary_ollama_url == OTHER


@pytest.mark.parametrize(
    "address",
    ["http://169.254.169.254", "http://169.254.1.2:11434", "http://host.docker.internal:9999"],
)
@pytest.mark.usefixtures("addresses")
def test_an_address_that_is_not_the_default_is_refused_as_before(address: str) -> None:
    with pytest.raises(ValidationError, match="set the Ollama URL"):
        Settings(llm={"ollama_instances": [{"id": "a", "name": "A", "base_url": address}]})
    with pytest.raises(ValidationError, match="set the Lexicon URL"):
        Settings(lexicon={"url": address})


def _provider(url: str) -> Any:
    from chaoscypher_core.adapters.llm.load_balancer import balancer_provider_config
    from chaoscypher_core.adapters.llm.providers.ollama_provider import OllamaProvider

    return OllamaProvider({**balancer_provider_config(Settings().llm, 1), "base_url": url})


@pytest.mark.usefixtures("addresses")
async def test_a_chat_with_it_says_what_to_set_and_is_not_repeated(dialled: list[str]) -> None:
    from chaoscypher_core.exceptions import LLMError

    with pytest.raises(LLMError, match="set the Ollama URL") as caught:
        await _provider(DEFAULT).chat([{"role": "user", "content": "hello"}])
    assert caught.value.is_retryable is False
    assert dialled == []


def test_the_chat_client_has_the_check_and_the_keys_both() -> None:
    from chaoscypher_core.utils.checked_http import CheckedTransport
    from chaoscypher_core.utils.ollama_auth import OllamaAuth

    chat = _provider(OTHER)._get_cached_llm()
    for library_client in (chat._client, chat._async_client):
        client = library_client._client
        assert isinstance(client.auth, OllamaAuth)
        assert isinstance(client._transport, CheckedTransport)


@pytest.mark.usefixtures("addresses")
async def test_a_streamed_chat_with_it_says_what_to_set(dialled: list[str]) -> None:
    stream = await _provider(DEFAULT).chat([{"role": "user", "content": "hello"}], stream=True)
    chunks = [chunk async for chunk in stream]
    assert "set the Ollama URL" in chunks[-1]["error"]
    assert dialled == []


@pytest.mark.usefixtures("addresses")
async def test_an_embedding_with_it_says_what_to_set(dialled: list[str]) -> None:
    from chaoscypher_core.adapters.embedding.ollama_provider import OllamaEmbeddingProvider
    from chaoscypher_core.exceptions import LLMError

    provider = OllamaEmbeddingProvider(model_name="bge-m3", base_url=DEFAULT, vector_dimensions=8)
    with pytest.raises(LLMError, match="set the Ollama URL"):
        await provider.embed("hello")
    health = await provider.check_health()
    assert health.healthy is False
    assert "set the Ollama URL" in (health.message or "")
    assert dialled == []


@pytest.mark.usefixtures("addresses")
async def test_the_health_page_says_what_to_set(dialled: list[str]) -> None:
    from chaoscypher_core.services.events.health.probes.ollama import OllamaProbe
    from chaoscypher_core.services.llm.health import _ollama_pulled_models

    result = await OllamaProbe(DEFAULT, timeout=1).check()
    assert result.status == "error"
    assert "set the Ollama URL" in result.details["tooltip"]
    assert await _ollama_pulled_models(Settings()) is None
    assert await _provider(DEFAULT).check_health() is False
    assert dialled == []


@pytest.mark.usefixtures("addresses")
async def test_the_hub_at_it_says_what_to_set(dialled: list[str]) -> None:
    from chaoscypher_core.exceptions import ExternalServiceError
    from chaoscypher_core.services.lexicon.client import LexiconClient

    async with LexiconClient(base_url=HUB) as client:
        with pytest.raises(ExternalServiceError, match="set the Lexicon URL"):
            await client.search("x")
    assert dialled == []


@pytest.mark.usefixtures("addresses")
async def test_a_redirect_to_it_is_not_followed(dialled: list[str]) -> None:
    from chaoscypher_core.utils.checked_http import RefusedConnectError, checked_client

    async with checked_client("the Ollama URL", follow_redirects=True) as client:
        with pytest.raises(RefusedConnectError):
            await client.get(f"{OTHER}/go")
    assert dialled == ["10.0.0.7"]


@pytest.mark.parametrize("address", ["172.17.0.1", "192.168.65.254"])
async def test_under_docker_the_default_is_asked(
    addresses: dict[str, str], dialled: list[str], address: str
) -> None:
    """Docker Engine's host gateway and Docker Desktop's are private addresses."""
    from chaoscypher_core.services.events.health.probes.ollama import OllamaProbe

    addresses["host.docker.internal"] = address
    await OllamaProbe(DEFAULT, timeout=1).check()
    assert dialled[0] == address


@pytest.mark.usefixtures("addresses")
def test_the_command_line_does_not_ask_it(dialled: list[str]) -> None:
    from chaoscypher_core.utils.checked_http import RefusedConnectError, checked_sync_client

    with checked_sync_client("the Ollama URL", timeout=1, follow_redirects=True) as client:
        with pytest.raises(RefusedConnectError, match="set the Ollama URL"):
            client.get(f"{DEFAULT}/api/tags")
        assert dialled == []
        with pytest.raises(RefusedConnectError, match="set the Ollama URL"):
            client.get(f"{OTHER}/go")
    assert dialled == ["10.0.0.7"]


@pytest.mark.parametrize("url", ["file:///etc/hostname", "ftp://10.0.0.5/", "http://", "http://[x"])
def test_the_sentence_names_the_real_reason(url: str) -> None:
    from chaoscypher_core.utils.url_safety import why_not_allowed

    reason = why_not_allowed(url, "the Ollama URL")
    assert reason is not None
    assert "starts with http:// or https://" in reason
    assert "set the Ollama URL" in reason
    assert "metadata" not in reason


@pytest.mark.parametrize(
    ("section", "path", "setting"),
    [
        (
            lambda url: {"llm": {"ollama_instances": [{"id": "a", "name": "A", "base_url": url}]}},
            "llm.ollama_instances.0.base_url",
            "the Ollama URL",
        ),
        (lambda url: {"llm": {"openai_base_url": url}}, "llm.openai_base_url", "the OpenAI server"),
        (lambda url: {"lexicon": {"url": url}}, "lexicon.url", "the Lexicon URL"),
        (
            lambda url: {"embedding": {"ollama_api_base": url}},
            "embedding.ollama_api_base",
            "the embedding server",
        ),
    ],
)
def test_a_refused_save_says_why(section: Any, path: str, setting: str) -> None:
    """The answer was "not a valid value", with no word on what is wrong with it."""
    with pytest.raises(ValidationError) as caught:
        Settings(**section(_WITH_PASSWORD))
    answer = invalid_settings(caught.value)
    assert answer.startswith(f"{path}: Chaos Cypher does not connect to 169.254.169.254:11434,")
    assert f"set {setting}" in answer
    assert "hunter2" not in str(caught.value) + answer


def test_an_instance_alone_does_not_show_what_was_typed() -> None:
    from chaoscypher_core.settings import OllamaInstance

    with pytest.raises(ValidationError, match="set the Ollama URL") as caught:
        OllamaInstance(id="a", name="A", base_url=_WITH_PASSWORD)
    assert "hunter2" not in str(caught.value)


def test_a_password_in_the_address_is_not_shown() -> None:
    from chaoscypher_core.utils.url_safety import why_not_allowed

    reason = why_not_allowed(_WITH_PASSWORD, "the Ollama URL")
    assert reason is not None
    assert "hunter2" not in reason
    assert "169.254.169.254:11434" in reason


# Files that open connections of their own: none is to the Ollama server or the hub.
UNCHECKED = {
    "chaoscypher_cli/benchmark/naive_retrieval.py": "OllamaEmbedding, given the checked transport",
    "chaoscypher_cli/commands/doctor.py": "this computer's own API",
    "chaoscypher_core/adapters/embedding/gemini_provider.py": "a cloud address the settings check",
    "chaoscypher_core/adapters/embedding/openai_provider.py": "a cloud address the settings check",
    "chaoscypher_core/adapters/llm/providers/ollama_provider.py": "ChatOllama, given the checked transport",
    "chaoscypher_core/adapters/llm/providers/ollama_whole_schema.py": "only defines ChatOllama",
    "chaoscypher_core/adapters/web/search.py": "the strict check, per hop",
    "chaoscypher_core/services/llm/connectivity.py": "cloud addresses the settings check",
    "chaoscypher_core/services/workflows/tools/plugins/http_request_plugin.py": "a pinned address",
    "chaoscypher_core/utils/checked_http.py": "the check itself",
    "chaoscypher_cortex/main.py": "this computer's own API",
}


def test_every_other_connection_goes_through_the_check() -> None:
    """The default address is only checked where a connection is made: a new place must."""
    import re

    opens = re.compile(
        r"httpx\.(?:Async)?Client\(|httpx\.(?:get|post|request|stream)\("
        r"|urlopen\(|build_opener\(|ChatOllama\(|OllamaEmbedding\("
    )
    packages = Path(__file__).resolve().parents[4]
    found = {
        str(path.relative_to(source))
        for source in packages.glob("*/src")
        for path in source.rglob("*.py")
        if opens.search(path.read_text(encoding="utf-8"))
    }
    assert found == set(UNCHECKED)
