# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""ConfigManager write hardening: atomic replace + owner-only permissions."""

import stat
import sys
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from structlog.testing import capture_logs

from chaoscypher_core.app_config import Settings
from chaoscypher_core.app_config.manager import ConfigManager
from chaoscypher_core.exceptions import ValidationError


if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _isolate_global_settings():
    yield
    from chaoscypher_core.app_config import Settings, set_settings

    set_settings(Settings())


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes are a no-op on Windows")
def test_update_settings_writes_owner_only_permissions(tmp_path):
    settings_path = tmp_path / "settings.yaml"
    manager = ConfigManager(settings_path=str(settings_path))
    manager.update_settings({"llm": {"chat_provider": "ollama"}})
    assert stat.S_IMODE(settings_path.stat().st_mode) == 0o600


def test_update_settings_routes_through_atomic_secret_write(tmp_path, monkeypatch):
    """The write delegates to atomic_secret_write (0600 from creation).

    A plain open()-then-chmod leaves the secrets world-readable for the
    window before the chmod; the canonical helper creates the tempfile at
    0600 via mkstemp, so pin the delegation itself.
    """
    calls: list[tuple] = []

    def _record(path, data, *, prefix=".secret_", check=None):
        calls.append((path, data, prefix))
        path.write_text(data if isinstance(data, str) else data.decode("utf-8"))
        check(path)

    monkeypatch.setattr(
        "chaoscypher_core.app_config.manager.atomic_secret_write",
        _record,
    )
    settings_path = tmp_path / "settings.yaml"
    manager = ConfigManager(settings_path=str(settings_path))
    manager.update_settings({"llm": {"chat_provider": "openai"}})
    assert len(calls) == 1
    assert calls[0][0] == settings_path
    assert calls[0][2] == ".settings_"


def test_update_settings_leaves_no_temp_file_and_writes_content(tmp_path):
    settings_path = tmp_path / "settings.yaml"
    manager = ConfigManager(settings_path=str(settings_path))
    # Use a non-default provider: update_settings dumps with
    # exclude_defaults=True, so a value equal to chat_provider's "ollama"
    # default would be omitted from the file entirely and never reach disk.
    # "openai" exercises the atomic-write content round-trip we want to pin.
    manager.update_settings({"llm": {"chat_provider": "openai"}})
    leftovers = sorted(p.name for p in tmp_path.iterdir())
    assert leftovers == ["settings.yaml"]
    on_disk = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    assert on_disk["llm"]["chat_provider"] == "openai"


_TOO_SHORT = "shutdown:\n  cortex_shutdown_grace_seconds: 50\n  docker_compose_grace_seconds: 60\n"


def test_a_file_whose_shutdown_times_do_not_fit_still_loads_and_saves(tmp_path, monkeypatch):
    """After an upgrade the server starts, and every other setting can be changed."""
    monkeypatch.setenv("CHAOSCYPHER_ALL_IN_ONE", "1")
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(_TOO_SHORT)
    manager = ConfigManager(settings_path=str(settings_path))
    assert manager.get_settings().shutdown.stop_window_problem()

    manager.update_settings({"llm": {"chat_provider": "openai"}})

    saved = yaml.safe_load(settings_path.read_text())
    assert saved["llm"]["chat_provider"] == "openai"
    assert saved["shutdown"]["cortex_shutdown_grace_seconds"] == 50
    # A form that sends the section back unchanged is no change either.
    manager.update_settings({"shutdown": {"cortex_shutdown_grace_seconds": 50}})


def test_shutdown_times_that_do_not_fit_are_not_saved(tmp_path, monkeypatch):
    from chaoscypher_core.exceptions import ValidationError

    monkeypatch.setenv("CHAOSCYPHER_ALL_IN_ONE", "1")
    settings_path = tmp_path / "settings.yaml"
    manager = ConfigManager(settings_path=str(settings_path))
    before = settings_path.read_text()

    with pytest.raises(ValidationError, match="CHAOSCYPHER_STOP_GRACE_PERIOD") as exc:
        manager.update_settings({"shutdown": {"worker_shutdown_grace_seconds": 120}})

    assert exc.value.field == "shutdown.docker_compose_grace_seconds"
    assert settings_path.read_text() == before
    assert manager.get_settings().shutdown.worker_shutdown_grace_seconds == 30


def test_shutdown_times_can_be_put_right(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAOSCYPHER_ALL_IN_ONE", "1")
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(_TOO_SHORT)
    manager = ConfigManager(settings_path=str(settings_path))
    new = manager.update_settings({"shutdown": {"docker_compose_grace_seconds": 75}})
    assert new.shutdown.stop_window_problem() is None


def test_outside_the_all_in_one_container_such_times_are_saved(tmp_path, monkeypatch):
    """There each service has a stop window of its own, so the sum decides nothing."""
    monkeypatch.delenv("CHAOSCYPHER_ALL_IN_ONE", raising=False)
    manager = ConfigManager(settings_path=str(tmp_path / "settings.yaml"))
    new = manager.update_settings({"shutdown": {"worker_shutdown_grace_seconds": 120}})
    assert new.shutdown.worker_shutdown_grace_seconds == 120


@pytest.mark.parametrize(
    "update",
    [
        {"search": {"vector_dimensions": 4096}},
        {"embedding": {"model": "embeddinggemma"}},  # 768, under the default 1024
    ],
)
def test_more_dimensions_than_the_embedding_model_has_are_refused(
    tmp_path: Path, update: dict[str, Any]
) -> None:
    """Every embed would raise: refused before the file is written, for the API and the CLI."""
    from chaoscypher_core.exceptions import ValidationError

    path = tmp_path / "settings.yaml"
    manager = ConfigManager(settings_path=str(path))
    manager.update_settings({"embedding": {"model": "qwen3-embedding:0.6b"}})
    before = path.read_text()
    with pytest.raises(ValidationError, match="vector_dimensions"):
        manager.update_settings(update)
    assert path.read_text() == before

    manager.update_settings({"search": {"vector_dimensions": 512}})  # a cut is allowed
    manager.update_settings({"embedding": {"model": "someone/custom"}})  # size unknown


def test_an_unrelated_change_passes_on_an_install_that_is_already_wrong(tmp_path: Path) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text("embedding:\n  model: embeddinggemma\nsearch:\n  vector_dimensions: 1024\n")
    manager = ConfigManager(settings_path=str(path))
    manager.update_settings({"search": {"enable_auto_embedding": False}})
    assert manager.get_settings().search.enable_auto_embedding is False


def test_no_answer_is_not_a_choice(tmp_path: Path) -> None:
    manager = ConfigManager(str(tmp_path / "settings.yaml"))
    unanswered = {"security": {"network_access": "unanswered"}}
    manager.update_settings(unanswered)  # the page of an old installation sends it back
    manager.update_settings({"security": {"network_access": "this_computer"}})
    with pytest.raises(ValidationError, match="answered already"):
        manager.update_settings(unanswered)
    assert manager.get_settings().security.network_access == "this_computer"
    # Only a setup that made no account takes its own answer back.
    taken_back = manager.update_settings(unanswered, may_take_answer_back=True)
    assert taken_back.security.network_access == "unanswered"


@pytest.mark.parametrize("damaged", [False, True])
def test_a_reset_keeps_who_may_reach_the_installation(tmp_path: Path, damaged: bool) -> None:
    path = tmp_path / "settings.yaml"
    manager = ConfigManager(str(path))
    answer = {"network_access": "home_network", "allowed_hosts": ["localhost", "nas.lan"]}
    manager.update_settings({"security": answer, "dark_mode": False})
    if damaged:
        path.write_text("security: [", encoding="utf-8")
    after = manager.reset_to_defaults()
    assert after.dark_mode is True
    assert after.security.model_dump(mode="json", include=set(answer)) == answer
    stored = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert "dark_mode" not in stored
    assert stored["security"] == answer


def test_a_reset_without_an_answer_writes_none(tmp_path: Path) -> None:
    path = tmp_path / "settings.yaml"
    manager = ConfigManager(str(path))
    manager.update_settings({"security": {"allow_external_access": True}})
    assert manager.reset_to_defaults().security.allow_external_access is False
    assert "security" not in yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("variable", "value", "in_force"),
    [
        ("CHAOSCYPHER_SECURITY", "x", "this_computer"),
        ("CHAOSCYPHER_SECURITY", '{network_access="unanswered"}', "this_computer"),
        ("CHAOSCYPHER_SECURITY__NETWORK_ACCESS", "unanswered", "this_computer"),
        # A real answer from the environment still wins.
        ("CHAOSCYPHER_SECURITY__NETWORK_ACCESS", "home_network", "home_network"),
        ("CHAOSCYPHER_SECURITY", '{network_access="home_network"}', "home_network"),
    ],
)
def test_the_environment_can_change_the_answer_but_not_take_it_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, value: str, in_force: str
) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text("security:\n  network_access: this_computer\n", encoding="utf-8")
    monkeypatch.setenv(variable, value)
    with capture_logs() as logs:
        settings = Settings.load_from_yaml(path)
    assert settings.security.network_access == in_force
    warned = [log for log in logs if log["event"] == "network_access_kept"]
    assert [log["variable"] for log in warned] == (
        [variable] if in_force == "this_computer" else []
    )
    for log in warned:
        assert set(log) == {"event", "log_level", "variable", "note"}  # never the value


def test_without_a_saved_answer_there_is_none_to_keep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text("security:\n  allow_external_access: true\n", encoding="utf-8")
    monkeypatch.setenv("CHAOSCYPHER_SECURITY", "x")
    assert Settings.load_from_yaml(path).security.network_access == "unanswered"
