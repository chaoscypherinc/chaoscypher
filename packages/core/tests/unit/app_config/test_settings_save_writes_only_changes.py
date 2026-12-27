# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A settings save writes what the person changed, and nothing else.

It used to write every value that was not the default: the environment's among
them, and the ones another process had changed in the file since this one read it.
"""

from __future__ import annotations

import copy
import os
import threading
import traceback
from pathlib import Path
from typing import Any

import pytest
import yaml
from structlog.testing import capture_logs

from chaoscypher_core.app_config import (
    _RETIRED_KEYS,
    Settings,
    get_config_manager,
    get_settings,
    reload_settings,
    set_settings,
)
from chaoscypher_core.app_config.manager import ConfigManager
from chaoscypher_core.exceptions import ConfigError, ConflictError, ValidationError


@pytest.fixture(autouse=True)
def _isolate_global_settings() -> Any:
    yield
    set_settings(Settings())


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "settings.yaml"


def _stored(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("CHAOSCYPHER_LLM__OPENAI_CHAT_MODEL", "env-model"),
        ("CHAOSCYPHER_CACHE__DIR", "/env/cache"),
        ("CHAOSCYPHER_LLM__OPENAI_DEFAULT_HEADERS__X_ENV", "env-header"),
        ("QUEUE_HOST", "env-queue"),
        ("QUEUE_PASSWORD", "env-password"),
        ("OPENAI_API_KEY", "env-openai"),
        ("CHAOSCYPHER_EDGE_AUTH_TOKEN", "env-edge"),
        ("SUPERVISOR_PASSWORD", "env-supervisor"),
        ("LEXICON_URL", "https://env.example"),
        ("CHAOSCYPHER_CONFIG_DIR", "/env/config"),
    ],
)
def test_environment_values_never_reach_the_file(
    path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    """Neither for a sparse save nor for a page that sends every value back."""
    monkeypatch.setenv(name, value)
    manager = ConfigManager(settings_path=str(path))
    everything = manager.get_settings().model_dump(mode="json")
    everything["lexicon"]["timeout"] = 62

    manager.update_settings({"lexicon": {"timeout": 61}})
    manager.update_settings(everything)

    assert value not in path.read_text(encoding="utf-8")
    assert {k: v for k, v in _stored(path).items() if v} == {"lexicon": {"timeout": 62}}


def test_a_change_by_another_process_survives(path: Path) -> None:
    """The CLI writes while the server runs; the server's next save keeps it."""
    server = ConfigManager(settings_path=str(path))
    page = server.get_settings().model_dump(mode="json")
    cli = ConfigManager(settings_path=str(path))
    cli.update_settings({"llm": {"chat_provider": "openai"}})
    cli.update_settings({"llm": {"openai_api_key": "cli-key"}})  # pragma: allowlist secret
    cli.update_settings({"security": {"allowed_hosts": ["cli.example"]}})
    cli.update_settings({"current_database": "other"})

    page["lexicon"]["timeout"] = 61
    settings = server.update_settings(page)

    assert settings.llm.chat_provider == "openai"
    assert settings.llm.openai_api_key is not None
    assert settings.llm.openai_api_key.get_secret_value() == "cli-key"
    assert settings.security.allowed_hosts == ["cli.example"]
    assert settings.current_database == "other"
    assert settings.lexicon.timeout == 61
    assert Settings.load_from_yaml(path).llm.chat_provider == "openai"


def test_the_environment_wins_over_a_saved_value_at_once(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What is used now is what a restart would use; the choice is kept for later."""
    monkeypatch.setenv("QUEUE_HOST", "env-queue")
    manager = ConfigManager(settings_path=str(path))

    settings = manager.update_settings({"queue": {"queue_host": "chosen"}})

    assert settings.queue.queue_host == "env-queue"
    assert settings.overridden_by_environment == ("queue.queue_host",)
    assert _stored(path)["queue"]["queue_host"] == "chosen"


def test_back_to_the_default_leaves_the_file(path: Path) -> None:
    """A later release's better default is not hidden by an old one written down."""
    manager = ConfigManager(settings_path=str(path))
    default = manager.get_settings().lexicon.timeout
    manager.update_settings({"lexicon": {"timeout": default + 1}})
    assert _stored(path)["lexicon"] == {"timeout": default + 1}

    manager.update_settings({"lexicon": {"timeout": default}})

    assert "lexicon" not in _stored(path)
    assert manager.get_settings().lexicon.timeout == default


def test_a_save_into_a_map_broken_by_hand_is_refused_and_quotes_nothing(path: Path) -> None:
    """The file was fine when the server read it; the save finds the mistake."""
    manager = ConfigManager(settings_path=str(path))
    path.write_text("graph:\n  inverse_relationship_map:\n    owns: [HANDVALUE]\n", "utf-8")
    broken = path.read_bytes()

    with (
        capture_logs() as logs,
        pytest.raises(
            ConflictError, match=r"Nothing was saved.*graph\.inverse_relationship_map"
        ) as err,
    ):
        manager.update_settings({"graph": {"inverse_relationship_map": {"feeds": "fed_by"}}})

    assert path.read_bytes() == broken
    assert "HANDVALUE" not in str(logs)
    assert "HANDVALUE" not in "".join(traceback.format_exception(err.value))


def test_one_new_map_entry_keeps_the_others(path: Path) -> None:
    """What the file already holds of a map stays when an entry is added."""
    manager = ConfigManager(settings_path=str(path))
    manager.update_settings({"llm": {"openai_default_headers": {"X-One": "1"}}})
    settings = manager.update_settings({"llm": {"openai_default_headers": {"X-Two": "2"}}})
    assert len(settings.model_dump()["llm"]["openai_default_headers"]) == 2


def test_upper_case_keys_in_the_file_are_the_same_setting(path: Path) -> None:
    path.write_text("LEXICON:\n  TIMEOUT: 50\n", encoding="utf-8")
    manager = ConfigManager(settings_path=str(path))
    assert manager.update_settings({"lexicon": {"timeout": 70}}).lexicon.timeout == 70
    assert _stored(path)["lexicon"] == {"timeout": 70}


def test_a_refused_change_leaves_the_file_alone(path: Path) -> None:
    manager = ConfigManager(settings_path=str(path))
    manager.update_settings({"lexicon": {"timeout": 50}})
    before = path.read_bytes()
    for bad in ({"lexicon": {"timeout": "soon"}}, {"no_such_section": {"a": 1}}):
        with pytest.raises(ValidationError):
            manager.update_settings(bad)
    assert path.read_bytes() == before
    assert manager.get_settings().lexicon.timeout == 50


def test_saves_at_the_same_time_all_arrive(path: Path) -> None:
    """Several managers (as in several processes) do not overwrite each other."""
    ConfigManager(settings_path=str(path))
    changes: list[dict[str, Any]] = [
        {"lexicon": {"timeout": 77}},
        {"llm": {"chat_provider": "openai"}},
        {"llm": {"openai_chat_model": "m"}},
        {"security": {"allowed_hosts": ["a.example"]}},
    ]
    managers = [ConfigManager(settings_path=str(path)) for _ in changes]
    barrier = threading.Barrier(len(changes))

    def save(manager: ConfigManager, change: dict[str, Any]) -> None:
        barrier.wait()
        manager.update_settings(change)

    threads = [
        threading.Thread(target=save, args=pair) for pair in zip(managers, changes, strict=True)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    stored = _stored(path)
    assert stored["llm"] == {"chat_provider": "openai", "openai_chat_model": "m"}
    assert stored["lexicon"] == {"timeout": 77}
    assert stored["security"] == {"allowed_hosts": ["a.example"]}


_KEY = "sk-made-up"  # pragma: allowlist secret


@pytest.mark.parametrize(
    ("content", "named"),
    [
        (f"lexicon:\n  timeout: 50\nllm:\n  openai_api_key: '{_KEY}\n", "line"),
        (f"llm:\n  chat_provider: x: {_KEY}\n", "line 2"),
        (f"openai_api_key:{_KEY}\n", "mapping"),
        (f"llm:\n  openai_api_key:{_KEY}\n", "llm"),
        (f"llm:\n  openai_max_tokens: {_KEY}\n", "llm.openai_max_tokens"),
        (f"current_database: ../{_KEY}\n", "current_database"),
    ],
)
def test_a_mistake_in_the_file_is_named_without_its_text(
    path: Path, content: str, named: str
) -> None:
    """The person edited it by hand; the quoted line, a key perhaps, went to the log."""
    manager = ConfigManager(settings_path=str(path))
    path.write_text(content, encoding="utf-8")

    with capture_logs() as logs, pytest.raises(ConflictError) as refused:
        manager.update_settings({"llm": {"chat_provider": "openai"}})

    shown = "".join(traceback.format_exception(refused.value)) + str(logs)
    assert named in str(refused.value)
    assert _KEY not in shown
    assert path.read_text(encoding="utf-8") == content
    assert [p.name for p in path.parent.iterdir()] == ["settings.yaml"]


@pytest.mark.parametrize("content", [f"a: b: {_KEY}\n", f"llm:\n  openai_max_tokens: {_KEY}\n"])
def test_a_mistake_found_at_startup_is_not_quoted_either(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    with capture_logs() as logs, pytest.raises(ConfigError) as refused:
        ConfigManager(settings_path=str(path))
    assert _KEY not in "".join(traceback.format_exception(refused.value)) + str(logs)


def test_a_refused_value_is_not_quoted(path: Path) -> None:
    manager = ConfigManager(settings_path=str(path))
    with capture_logs() as logs, pytest.raises(ValidationError, match="openai_max_tokens") as error:
        manager.update_settings({"llm": {"openai_max_tokens": _KEY}})
    assert _KEY not in "".join(traceback.format_exception(error.value)) + str(logs)


def test_a_save_follows_no_link_beside_the_file(path: Path, tmp_path: Path) -> None:
    """The lock used to be a file opened for writing: a link there emptied its target."""
    victim = tmp_path / "victim"
    victim.write_text("kept", encoding="utf-8")
    Path(f"{path}.lock").symlink_to(victim)
    ConfigManager(settings_path=str(path)).update_settings({"lexicon": {"timeout": 61}})
    assert victim.read_text(encoding="utf-8") == "kept"


def test_a_load_from_before_a_reload_is_not_stored_after_it(
    path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed switch to HTTPS removes the pair and reloads while a save has loaded with it."""
    monkeypatch.setenv("CHAOSCYPHER_DATA_DIR", str(tmp_path))
    pair = [tmp_path / "server.crt", tmp_path / "server.key"]
    for file in pair:
        file.touch()
    path.write_text(yaml.safe_dump({"tls": {"cert_dir": str(tmp_path)}}), encoding="utf-8")
    get_config_manager.cache_clear()
    manager = get_config_manager()
    loaded, reloaded = threading.Event(), threading.Event()
    load = Settings.load_from_yaml

    def slow(source: str | Path) -> Settings:
        settings = load(source)
        if threading.current_thread() is save:
            loaded.set()
            reloaded.wait(0.5)
        return settings

    save = threading.Thread(target=manager.update_settings, args=({"lexicon": {"timeout": 61}},))
    monkeypatch.setattr(Settings, "load_from_yaml", slow)
    try:
        save.start()
        assert loaded.wait(10)
        for file in pair:
            file.unlink()
        reload_settings()
        reloaded.set()
        save.join()
        assert get_settings().local_auth.cookie_secure is False
        assert manager.get_settings().local_auth.cookie_secure is False
        assert get_settings().lexicon.timeout == 61
    finally:
        get_config_manager.cache_clear()


def test_a_reload_of_a_broken_file_keeps_the_settings_in_use(
    path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHAOSCYPHER_DATA_DIR", str(tmp_path))
    in_use = Settings()
    set_settings(in_use)
    path.write_text("a: b: c\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        reload_settings()
    assert get_settings() is in_use


def test_a_save_removes_what_a_killed_save_left(path: Path, tmp_path: Path) -> None:
    manager = ConfigManager(settings_path=str(path))
    old = [tmp_path / ".settings_ab12_xyz.yaml", tmp_path / ".settings_ab12_xyz"]
    kept = [tmp_path / ".settings_fresh123.yaml", tmp_path / ".settings_mine.yaml"]
    for file in [*old, *kept]:
        file.write_text("key", encoding="utf-8")
    for file in [*old, kept[1]]:
        os.utime(file, (0, 0))
    manager.update_settings({"lexicon": {"timeout": 61}})
    assert not any(file.exists() for file in old)
    assert all(file.exists() for file in kept)


def test_a_fixed_reason_of_our_own_is_passed_on(path: Path) -> None:
    manager = ConfigManager(settings_path=str(path))
    with pytest.raises(ValidationError, match="must be a valid database name"):
        manager.update_settings({"current_database": "../x"})


def test_a_save_leaves_out_keys_that_were_retired(path: Path) -> None:
    """As loading the file does; a caller's own copy is not touched."""
    updates: dict[str, Any] = {
        section: dict.fromkeys(keys, 7) for section, keys in _RETIRED_KEYS.items()
    }
    updates |= {"data_dir": "/elsewhere", "dark_mode": False}
    updates["timeouts"]["http_request"] = 91
    before = copy.deepcopy(updates)
    manager = ConfigManager(settings_path=str(path))
    data_dir = manager.get_settings().data_dir

    saved = manager.update_settings(updates)

    assert (saved.dark_mode, saved.timeouts.http_request) == (False, 91)
    assert saved.data_dir == data_dir
    stored = _stored(path)
    assert (stored["dark_mode"], stored["timeouts"]) == (False, {"http_request": 91})
    assert not set(stored) & ({*_RETIRED_KEYS, "data_dir"} - {"timeouts"})
    assert updates == before


def test_a_save_still_refuses_a_key_that_never_was(path: Path) -> None:
    manager = ConfigManager(settings_path=str(path))
    before = path.read_text(encoding="utf-8")
    with pytest.raises(ValidationError):
        manager.update_settings({"timeouts": {"never_known": 1}})
    assert path.read_text(encoding="utf-8") == before
