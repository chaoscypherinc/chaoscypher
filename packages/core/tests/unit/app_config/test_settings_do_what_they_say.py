# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A setting has an effect, or it is not a setting (to-do sweep, 2026-12-23)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import BaseModel, ValidationError
from structlog.testing import capture_logs

from chaoscypher_core.adapters.llm.providers.ollama_provider import OLLAMA_RUNTIME_OPTIONS
from chaoscypher_core.app_config import Settings
from chaoscypher_core.app_config.manager import ConfigManager
from chaoscypher_core.settings import ArchiveSettings, ChunkingSettings, EngineSettings, LLMSettings


RETIRED: dict[str, dict[str, Any]] = {
    "services": {
        "cortex_internal_url": "http://elsewhere:8080",
        "valkey_internal_url": "valkey://elsewhere:6379",
    },
    "timeouts": {"sqlite_connection": 5, "sqlite_busy_timeout_ms": 5000},
    "source_processing": {"source_processing_chunking_strategy": "fixed"},
    "cli": {"download_chunk_size_bytes": 4096},
    "embedding": {"default_ollama_model": "other"},
    "chunking": {"quick_mode_max_groups": 8},
    "retries": {"sqlite_max_attempts": 9, "ollama_drain_max_iterations": 3},
    "backoff": {"sqlite_base_delay": 2.5},
    "batching": {"sqlite_cache_size_kb": 1234},
    "quality": {"llm_outlier_std_dev_threshold": 3.0},
    "extraction": {
        "loop_max_out_of_bounds": 3,
        "loop_invalid_relationship_rate_warmup": 10,
        "loop_invalid_relationship_rate_threshold": 0.5,
    },
}
"""Keys no code read, or that a second key already named."""


def _file(tmp_path: Path, content: dict[str, Any]) -> Path:
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    return path


def _manager(tmp_path: Path, content: dict[str, Any]) -> ConfigManager:
    return ConfigManager(str(_file(tmp_path, content)), str(tmp_path / "no-template.yaml"))


@pytest.fixture(autouse=True)
def _restore_settings() -> Iterator[None]:
    """A save replaces the process-wide settings: put the defaults back."""
    yield
    from chaoscypher_core.app_config import set_settings

    set_settings(Settings())


# ---------------------------------------------------------------------------
# Retired keys
# ---------------------------------------------------------------------------


def test_an_old_file_with_the_retired_keys_loads_and_each_is_named(tmp_path: Path) -> None:
    """No key fails the load, none is a field any more, and the log names every one."""
    path = _file(tmp_path, {**RETIRED, "data_dir": "/elsewhere"})
    with capture_logs() as logs:
        settings = Settings.load_from_yaml(path)
    named = {
        (e.get("section"), e.get("key"))
        for e in logs
        if e["event"] == "settings_retired_key_ignored"
    }
    expected = {(section, key) for section, keys in RETIRED.items() for key in keys}
    assert named == {*expected, (None, "data_dir")}
    for section, keys in RETIRED.items():
        for key in keys:
            assert not hasattr(getattr(settings, section), key), f"{section}.{key}"


def test_a_key_with_another_name_today_says_which(tmp_path: Path) -> None:
    """The database keys had an effect elsewhere: the warning says where to put the value."""
    with capture_logs() as logs:
        Settings.load_from_yaml(_file(tmp_path, RETIRED))
    replaced = {
        f"{e['section']}.{e['key']}": e["replacement"]
        for e in logs
        if e["event"] == "settings_retired_key_ignored" and e.get("replacement")
    }
    assert replaced == {
        "timeouts.sqlite_connection": "database.connection_timeout_secs",
        "timeouts.sqlite_busy_timeout_ms": "database.busy_timeout_ms",
        "batching.sqlite_cache_size_kb": "database.cache_size_kb",
        "retries.sqlite_max_attempts": "database.commit_max_retries",
        "backoff.sqlite_base_delay": "database.commit_base_delay_secs",
        "retries.ollama_drain_max_iterations": "timeouts.instance_drain_max_wait",
        "chunking.quick_mode_max_groups": "analysis.quick_sample_size",
    }


def test_a_save_takes_the_retired_keys_out_of_the_file(tmp_path: Path) -> None:
    """The next save writes a file without them, whatever case they were in."""
    manager = _manager(tmp_path, {**RETIRED, "DATA_DIR": "/elsewhere"})
    manager.update_settings({"dark_mode": False})
    stored = yaml.safe_load(Path(manager.settings_path).read_text(encoding="utf-8"))
    assert "dark_mode" in stored
    assert "data_dir" not in {str(key).lower() for key in stored}
    assert not any(stored.get(section) for section in RETIRED)


def test_the_data_folder_is_the_one_in_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Backups, uploads and the disk check read ``settings.data_dir``, which was always /data."""
    monkeypatch.delenv("CHAOSCYPHER_DATA_DIR", raising=False)
    monkeypatch.setenv("DATA_DIR", "/from-another-program")
    settings = Settings.load_from_yaml(_file(tmp_path, {"paths": {"data_dir": str(tmp_path)}}))
    assert settings.data_dir == tmp_path.resolve()
    assert "data_dir" not in Settings.model_fields


# ---------------------------------------------------------------------------
# Settings that did something else than they say
# ---------------------------------------------------------------------------


def test_dev_mode_in_the_file_is_not_taken_and_says_so(tmp_path: Path) -> None:
    """It switches the sign-in check off: only the environment may, and a file that tries is told."""
    with capture_logs() as logs:
        settings = Settings.load_from_yaml(_file(tmp_path, {"dev_mode": True}))
    assert settings.dev_mode is False
    assert [e["log_level"] for e in logs if e["event"] == "settings_dev_mode_in_file_ignored"] == [
        "warning"
    ]
    with capture_logs() as logs:
        Settings.load_from_yaml(_file(tmp_path, {"dev_mode": False}))
    assert not logs


def test_dev_mode_from_the_environment_still_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``DEV_MODE=true`` is the one way, as before."""
    monkeypatch.setenv("DEV_MODE", "true")
    assert Settings.load_from_yaml(_file(tmp_path, {})).dev_mode is True


@pytest.mark.parametrize("name", ["WORKERS", "LLM", "CACHE", "CUSTOM_SETTINGS"])
def test_a_bare_variable_is_no_settings_section(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """``WORKERS=4`` belongs to some other program: it failed every ``Settings()``."""
    plain = Settings()
    monkeypatch.setenv(name, "4")
    assert getattr(Settings(), name.lower()) == getattr(plain, name.lower())


def test_a_save_can_remove_one_entry_of_a_map(tmp_path: Path) -> None:
    """``null`` takes an entry out; the others, and entries not named, stay."""
    manager = _manager(tmp_path, {"llm": {"openai_default_headers": {"X-One": "1", "X-Two": "2"}}})
    saved = manager.update_settings({"llm": {"openai_default_headers": {"X-One": None}}})
    assert set(saved.llm.openai_default_headers) == {"X-Two"}
    stored = yaml.safe_load(Path(manager.settings_path).read_text(encoding="utf-8"))
    assert stored["llm"]["openai_default_headers"] == {"X-Two": "2"}

    saved = manager.update_settings({"llm": {"openai_default_headers": {"X-Two": None}}})
    assert not saved.llm.openai_default_headers
    # A name that is not there is no error.
    manager.update_settings({"llm": {"openai_default_headers": {"X-Two": None}}})


def test_a_save_can_remove_a_default_entry_of_a_map(tmp_path: Path) -> None:
    """The map in the file replaces the default one, so the entry must not come back on load."""
    default = Settings().graphrag.shape_levers
    name = next(iter(default))
    manager = _manager(tmp_path, {})
    saved = manager.update_settings({"graphrag": {"shape_levers": {name: None}}})
    assert saved.graphrag.shape_levers == {k: v for k, v in default.items() if k != name}


def test_null_for_a_setting_that_is_no_map_is_unchanged(tmp_path: Path) -> None:
    """``null`` still unsets a value that may be empty."""
    manager = _manager(tmp_path, {"embedding": {"openai_api_base": "https://one.example"}})
    assert (
        manager.update_settings({"embedding": {"openai_api_base": None}}).embedding.openai_api_base
        is None
    )


def test_chunk_sizes_are_checked_on_assignment_too() -> None:
    """The cross-field check ran at load only: an override set afterwards skipped it."""
    chunking = ChunkingSettings()
    with pytest.raises(ValidationError, match="small_chunk_overlap"):
        chunking.small_chunk_overlap = chunking.small_chunk_size


def test_a_cross_check_runs_on_assignment_everywhere() -> None:
    """Every section with a check over its fields also makes it when one is assigned."""
    checked = {
        section
        for model in (Settings, EngineSettings)
        for section in _sections(model)
        if any(
            d.info.mode == "after"
            for d in section.__pydantic_decorators__.model_validators.values()
        )
    }
    assert ChunkingSettings in checked
    # Its check rewrites a field, which would run it again.
    assert {s for s in checked if not s.model_config.get("validate_assignment")} == {LLMSettings}


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------


def _sections(model: type[BaseModel]) -> Iterator[type[BaseModel]]:
    """Every section and subsection under ``model``."""
    for field in model.model_fields.values():
        annotation = field.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            yield annotation
            yield from _sections(annotation)


KNOWN_UNREAD = frozenset(
    {
        "analysis.extraction_max_input_chars",
        "app_name",
        "backoff.retry_delays",
        "batching.discovery_batch",
        "batching.pdf_layout_batch",
        "batching.pdf_ocr_batch",
        "batching.pdf_page_batch",
        "batching.vlm_concurrency",
        "chunking.default_extraction_density",
        "compose.process_terminate_timeout",
        "custom_settings",
        "graph.inverse_relationship_map",
        "graph.sourced_from_label",
        "health_monitor.max_audit_events",
        "llm.ollama_config_mode",
        "llm.vision_split_on_truncation",
        "pagination.workflow_history_limit",
        "rate_limit.api_general_window_seconds",
        "rate_limit.mutations_window_seconds",
        "rate_limit.uploads_window_seconds",
        "retries.ai_executor_retries",
        "retries.http_max_retries",
        "retries.structured_extraction_max",
        "search.fulltext_language",
        "search.max_elements",
        "search.max_search_results",
        "source_processing.relationship_confidence_threshold",
        "source_processing.source_processing_chunk_overlap",
        "source_processing.web_scraper_max_length",
        "timeouts.hot_reload_delay",
        "timeouts.job_abort",
        "timeouts.nginx_reload_subprocess",
        "timeouts.process_wait",
        "timeouts.trigger_event_queue",
    }
)
"""Settings no code reads, listed in ``internal/TODO.md``: retire or wire one, and drop it here."""

_PACKAGES = Path(__file__).resolve().parents[4]
_DEFINITIONS = (
    _PACKAGES / "core/src/chaoscypher_core/settings.py",
    _PACKAGES / "core/src/chaoscypher_core/app_config/__init__.py",
)


def _names_read() -> set[str]:
    """Every attribute, string and template name in the code, class defaults (``XSettings().y``) aside.

    The page's code counts too, its types do not. Of the two files that define the
    settings only what a property reads (``self.x``) counts.
    """
    sources = [p for p in _PACKAGES.glob("*/src/**/*.py") if p not in _DEFINITIONS]
    sources += [p for ext in ("j2", "html", "yml") for p in _PACKAGES.glob(f"docker/**/*.{ext}")]
    sources += _PACKAGES.glob("core/src/**/*.j2")
    sources += [
        p
        for p in _PACKAGES.glob("interface/src/**/*.ts*")
        if not {"types", "__tests__", "test"} & set(p.parts)
    ]
    names = {f"ollama_{option}" for option in OLLAMA_RUNTIME_OPTIONS}
    built: set[str] = set()
    for path in [*sources, *_DEFINITIONS]:
        text = path.read_text(encoding="utf-8")
        built.update(re.findall(r'f"\{[^}]*\}(_\w+)"', text))
        if path in _DEFINITIONS:
            names.update(re.findall(r"self\.(?:\w+\.)?(\w+)", text))
            continue
        text = re.sub(r"\b[A-Z]\w*Settings\(\)\.\w+", "", text)
        for attribute, string in re.findall(r"\.(\w+)|[\"'](\w+)[\"']", text):
            names.add(attribute or string)
    # ``f"{provider}_vision_model"``: every setting that ends like this is read.
    names.update(
        name
        for model in (Settings, EngineSettings)
        for _, name in _fields(model)
        if name.endswith(tuple(built))
    )
    return names


def _fields(model: type[BaseModel], prefix: str = "") -> Iterator[tuple[str, str]]:
    """``(dotted name, field name)`` of every setting under ``model``."""
    for name, field in model.model_fields.items():
        annotation = field.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            yield from _fields(annotation, f"{prefix}{name}.")
        else:
            yield f"{prefix}{name}", name


def test_every_setting_has_a_reader() -> None:
    """A setting whose name is nowhere in the code, or only as a class default, does nothing."""
    read = _names_read()
    unread = {
        dotted
        for model in (Settings, EngineSettings)
        for dotted, name in _fields(model)
        if name not in read
    }
    assert unread - KNOWN_UNREAD == set()
    existing = {dotted for model in (Settings, EngineSettings) for dotted, _ in _fields(model)}
    assert (KNOWN_UNREAD & existing) - unread == set(), "read now: take it off the list"


def test_the_example_for_the_settings_file_has_no_fallback_only_key() -> None:
    """A domain or built-in value always wins over these three, so an example misleads."""
    page = _PACKAGES / "docs/docs/getting-started/configuration.md"
    examples = "\n".join(re.findall(r"```yaml\n(.*?)```", page.read_text(encoding="utf-8"), re.S))
    for key in ("loop_max_entity_count", "semantic_dedup_threshold", "minimum_alias_length"):
        assert key not in examples


def test_every_archive_setting_has_a_reader() -> None:
    """Seven of them had none."""
    read = _names_read()
    assert [name for name in ArchiveSettings.model_fields if name not in read] == []
