# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for the interactive `chaoscypher setup` wizard command.

Drives `commands/setup.py` through Click's CliRunner and by calling the
internal interactive helpers directly. All I/O is mocked:

- `_persist_wizard_state` is spied on (capturing the final WizardState) or
  settings.yaml is written under an isolated data dir, so no real config is
  touched and we can assert WHAT was persisted.
- The `_test_*_connection` network helpers are patched (or their underlying
  the clients and `get_settings` mocked) so no real network calls occur.
- Rich's `Prompt.ask` / `Confirm.ask` / `IntPrompt.ask` are scripted via a
  small helper so interactive flows are deterministic.

Scenarios covered:
- Non-interactive mode: explicit provider, env-detection (each provider),
  ollama fallback, ollama + matching/non-matching --vram preset.
- Already-configured short-circuit (decline reconfigure / non-interactive).
- Interactive provider selection (menu pick, quit/cancel).
- Ollama interactive configure: preset path, custom path, connection
  test pass/fail + continue/abort, vram pre-specified match/no-match,
  vision enable/disable.
- Cloud provider configure: existing key reuse/decline, env-var path
  (present/missing), manual key entry (present/empty), validation
  pass/fail + continue/abort, per-provider model prompts.
- Embedding configuration: local/ollama model pick + custom, cloud
  (openai/gemini) with key reuse/entry, cancel paths, auto-config.
- Error/abort branches: cancelled config exits 1, KeyboardInterrupt exits
  130, unexpected exception exits 1.
- Connection-test helpers happy/error/HTTP-error/timeout branches.
- VRAM preset settings loader fallback + global logging-state restoration.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
import yaml
from click.testing import CliRunner
from pydantic import SecretStr

from chaoscypher_cli.commands import setup as setup_mod
from chaoscypher_cli.commands.setup import (
    WizardState,
    _seed_wizard_state,
    _wizard_updates,
    setup,
)
from chaoscypher_core.app_config import Settings
from chaoscypher_core.settings import LLMSettings


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------


def _fresh_state() -> WizardState:
    """A real WizardState with default (unconfigured) answers.

    Replaces the pre-unification ``_fresh_config()`` (a ``CLIConfig``). The
    interactive helpers now mutate a ``WizardState`` in place, and its
    ``llm`` / ``embedding`` sub-objects expose the same field surface the old
    cli.yaml config did, so per-field assertions carry over unchanged.
    """
    return WizardState()


class _ScriptedPrompt:
    """Scripts rich Prompt/Confirm/IntPrompt answers deterministically.

    Each `.ask(...)` consumes the next answer. `Prompt`/`IntPrompt` return the
    scripted value (falling back to the `default=` kwarg when the scripted
    value is the sentinel `...`). `Confirm` coerces to bool.
    """

    def __init__(self, answers: list[Any]) -> None:
        self._answers: Iterator[Any] = iter(answers)

    def _next(self, default: Any) -> Any:
        try:
            value = next(self._answers)
        except StopIteration as exc:  # pragma: no cover - test misconfiguration
            raise AssertionError("Ran out of scripted prompt answers") from exc
        return default if value is ... else value

    def prompt(self, *args: Any, **kwargs: Any) -> Any:
        return self._next(kwargs.get("default"))

    def int_prompt(self, *args: Any, **kwargs: Any) -> int:
        value = self._next(kwargs.get("default"))
        return int(value)

    def confirm(self, *args: Any, **kwargs: Any) -> bool:
        # Every full run ends with this one; its own tests are in TestNetworkAccess.
        if "Let other computers" in str(args[0]):
            return bool(kwargs["default"])
        return bool(self._next(kwargs.get("default")))


def _patch_prompts(script: _ScriptedPrompt) -> Any:
    """Context-manager bundle patching the three rich prompt entry points."""
    return [
        patch.object(setup_mod.Prompt, "ask", side_effect=script.prompt),
        patch.object(setup_mod.IntPrompt, "ask", side_effect=script.int_prompt),
        patch.object(setup_mod.Confirm, "ask", side_effect=script.confirm),
    ]


def _run_setup(
    args: list[str],
    *,
    data_dir: Path | None = None,
    settings_seed: dict[str, Any] | None = None,
    prompts: list[Any] | None = None,
    test_results: dict[str, tuple[bool, str]] | None = None,
) -> tuple[Any, MagicMock]:
    """Invoke the setup command with network + prompts mocked.

    Engine config now persists to ``data_dir/settings.yaml`` (the config
    unification), so the command reads its starting point via
    ``reload_settings()`` and writes via ``ConfigManager`` rather than
    cli.yaml ``get_config`` / ``save_config``. We therefore:

    - pre-seed ``settings.yaml`` (when ``settings_seed`` is given) so the
      wizard's seeded ``WizardState`` reflects existing config, and
    - spy on ``_persist_wizard_state`` to capture the final ``WizardState``.

    The returned ``save_mock`` stands in for the old ``save_config`` mock:
    ``assert_called_once`` / ``assert_not_called`` work identically, and the
    captured wizard answers are exposed as ``save_mock.captured_state`` so
    per-field assertions (previously against the mutated ``CLIConfig``) read
    ``save_mock.captured_state.llm.*`` / ``.embedding.*`` instead.
    """
    if data_dir is not None and settings_seed is not None:
        (data_dir / "settings.yaml").write_text(yaml.safe_dump(settings_seed))

    runner = CliRunner()
    save_mock = MagicMock()
    save_mock.captured_state = None

    def _capture(state: WizardState) -> None:
        save_mock.captured_state = state
        save_mock(state)

    script = _ScriptedPrompt(prompts or [])

    test_results = test_results or {}
    ollama_res = test_results.get("ollama", (True, "Connected successfully"))
    openai_res = test_results.get("openai", (True, "API key valid"))
    anthropic_res = test_results.get("anthropic", (True, "API key valid"))
    gemini_res = test_results.get("gemini", (True, "API key valid"))

    cm_list = [
        patch.object(setup_mod, "_persist_wizard_state", side_effect=_capture),
        patch.object(setup_mod, "_test_ollama_connection", return_value=ollama_res),
        patch.object(setup_mod, "_test_openai_connection", return_value=openai_res),
        patch.object(setup_mod, "_test_anthropic_connection", return_value=anthropic_res),
        patch.object(setup_mod, "_test_gemini_connection", return_value=gemini_res),
        *_patch_prompts(script),
    ]

    from contextlib import ExitStack

    with ExitStack() as stack:
        for cm in cm_list:
            stack.enter_context(cm)
        result = runner.invoke(setup, args)

    return result, save_mock


# ===========================================================================
# Pure mapping functions (wizard state <-> core settings.yaml schema)
# ===========================================================================


class TestWizardMapping:
    def test_ollama_maps_to_core_schema(self) -> None:
        state = WizardState()
        state.llm.provider = "ollama"
        state.llm.ollama_url = "http://gpu:11434"
        state.llm.ollama_chat_model = "qwen3:30b"
        state.llm.ollama_extraction_model = "qwen3:30b-instruct"
        state.llm.ollama_vision_model = None
        state.llm.ollama_num_ctx = 16384

        updates = _wizard_updates(state)

        assert updates["setup_completed"] is True
        llm = updates["llm"]
        assert llm["chat_provider"] == "ollama"  # NOT the legacy 'provider' name
        assert "provider" not in llm
        assert llm["ollama_instances"] == [
            {
                "id": "default",
                "name": "Default",
                "base_url": "http://gpu:11434",
                "enabled": True,
                "healthy": True,
            }
        ]
        assert llm["ollama_chat_model"] == "qwen3:30b"
        assert llm["ollama_extraction_model"] == "qwen3:30b-instruct"
        assert llm["ollama_num_ctx"] == 16384

    def test_a_rerun_keeps_the_other_ollama_instances(self) -> None:
        """A re-run wrote one fresh ``default`` instance over the whole list: every other
        instance was deleted and ``embedding.ollama_instance_id`` named one that was gone.
        """
        backend = Settings(
            llm={
                "chat_provider": "ollama",
                "ollama_instances": [
                    {"id": "off", "name": "Off", "base_url": "http://off:11434", "enabled": False},
                    {"id": "gpu1", "name": "GPU 1", "base_url": "http://gpu1:11434"},
                    {"id": "gpu2", "name": "GPU 2", "base_url": "http://gpu2:11434"},
                ],
            },
            embedding={"provider": "ollama", "ollama_instance_id": "gpu2"},
        )
        state = _seed_wizard_state(backend)
        assert state.llm.ollama_url == "http://gpu1:11434"  # the primary: first enabled

        untouched = _wizard_updates(state)["llm"]["ollama_instances"]
        assert untouched == [inst.model_dump() for inst in backend.llm.ollama_instances]

        state.llm.ollama_url = "http://moved:11434"
        saved = _wizard_updates(state)["llm"]["ollama_instances"]
        assert [(i["id"], i["base_url"], i["enabled"]) for i in saved] == [
            ("off", "http://off:11434", False),
            ("gpu1", "http://moved:11434", True),
            ("gpu2", "http://gpu2:11434", True),
        ]
        # The saved list is one the settings schema accepts.
        assert len(Settings(llm={"ollama_instances": saved}).llm.ollama_instances) == 3

    @pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini"])
    def test_no_part_of_a_key_is_shown(self, provider: str, capsys) -> None:
        """The summary and the "use the existing key?" step say it is configured, no more."""
        state = WizardState()
        state.llm.provider = provider
        setattr(state.llm, f"{provider}_api_key", SecretStr("abcdefgh-ijkl-mnop-qrst"))

        setup_mod._show_summary(state)
        with patch.object(setup_mod.Confirm, "ask", side_effect=KeyboardInterrupt):
            with pytest.raises(KeyboardInterrupt):
                setup_mod._configure_cloud_provider_interactive(state, provider, test=False)

        shown = capsys.readouterr().out
        assert "configured" in shown
        assert not any(part in shown for part in ("abcd", "qrst"))

    def test_cloud_provider_maps_key_and_models(self) -> None:
        state = WizardState()
        state.llm.provider = "anthropic"
        state.llm.anthropic_api_key = SecretStr("ant-1")
        state.llm.anthropic_chat_model = "claude-sonnet-4-5"

        updates = _wizard_updates(state)

        llm = updates["llm"]
        assert llm["chat_provider"] == "anthropic"
        assert llm["anthropic_api_key"].get_secret_value() == "ant-1"
        assert llm["anthropic_chat_model"] == "claude-sonnet-4-5"
        assert "ollama_instances" not in llm  # don't clobber existing instances

    def test_embedding_section_round_trips(self) -> None:
        state = WizardState()
        state.llm.provider = "ollama"
        state.embedding.provider = "ollama"
        state.embedding.model = "qwen3-embedding:0.6b"
        state.embedding.is_configured = True

        updates = _wizard_updates(state)

        assert updates["embedding"]["provider"] == "ollama"
        assert updates["embedding"]["model"] == "qwen3-embedding:0.6b"
        assert updates["embedding"]["is_configured"] is True

    def test_seed_reflects_existing_settings(self) -> None:
        backend = Settings(
            llm={
                "chat_provider": "ollama",
                "ollama_instances": [
                    {"id": "default", "name": "Default", "base_url": "http://gpu:11434"}
                ],
                "ollama_chat_model": "qwen3:30b",
            },
            embedding={"provider": "ollama", "model": "qwen3-embedding:0.6b"},
        )

        state = _seed_wizard_state(backend)

        assert state.llm.provider == "ollama"
        assert state.llm.ollama_url == "http://gpu:11434"
        assert state.llm.ollama_chat_model == "qwen3:30b"
        assert state.embedding.model == "qwen3-embedding:0.6b"

    def test_seed_defaults_to_localhost_ollama_url_on_fresh_install(self) -> None:
        """Factory-default instances may point somewhere environment-specific
        (CHAOSCYPHER_OLLAMA_URL — e.g. host.docker.internal inside the Docker
        images). A wizard run on a fresh bare-metal install must seed
        localhost — only an operator-configured instance list should carry
        through to the prompt default.
        """
        state = _seed_wizard_state(Settings())

        assert state.llm.ollama_url == "http://localhost:11434"


# ===========================================================================
# Command-level persistence (writes data_dir/settings.yaml)
# ===========================================================================


class TestSetupCommandPersistence:
    def test_non_interactive_ollama_writes_settings_yaml(self, isolated_settings) -> None:
        runner = CliRunner()
        result = runner.invoke(setup, ["--non-interactive", "--provider", "ollama"])

        assert result.exit_code == 0, result.output
        settings_path = isolated_settings / "settings.yaml"
        on_disk = yaml.safe_load(settings_path.read_text())
        # ConfigManager writes with model_dump(exclude_defaults=True), so the
        # default chat_provider ("ollama") is DROPPED from disk. Assert the
        # setup flag (non-default) and round-trip the provider through a fresh
        # Settings load instead of the literal key.
        #
        # NOTE: the planned assertion on the ollama instance base_url does NOT
        # hold for the non-interactive command path. The command seeds the
        # wizard's ollama_url from the freshly-reloaded settings'
        # primary_ollama_url, whose default instance is host.docker.internal —
        # so the written instance equals the field default and exclude_defaults
        # drops `ollama_instances` from disk entirely. We therefore rely on the
        # setup flag plus the provider round-trip (both robust to this interplay).
        assert on_disk["setup_completed"] is True
        assert Settings.load_from_yaml(settings_path).llm.chat_provider == "ollama"

    def test_non_interactive_detects_provider_from_env(
        self, isolated_settings, monkeypatch
    ) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "ant-env-key")
        runner = CliRunner()
        result = runner.invoke(setup, ["--non-interactive"])

        assert result.exit_code == 0, result.output
        settings_path = isolated_settings / "settings.yaml"
        on_disk = yaml.safe_load(settings_path.read_text())
        # chat_provider="anthropic" is non-default (default is "ollama"), so it
        # persists. The API key, however, is seeded from ANTHROPIC_API_KEY and
        # the LLMSettings.anthropic_api_key field ALSO defaults (via
        # default_factory) to that same env var — so the persisted value equals
        # the field default and exclude_defaults DROPS it from disk. We assert
        # the key resolves through the loaded settings (env default) instead.
        assert on_disk["llm"]["chat_provider"] == "anthropic"
        loaded = Settings.load_from_yaml(settings_path)
        assert loaded.llm.anthropic_api_key.get_secret_value() == "ant-env-key"

    def test_already_configured_short_circuits_without_force(self, isolated_settings) -> None:
        (isolated_settings / "settings.yaml").write_text(
            yaml.safe_dump({"setup_completed": True, "llm": {"chat_provider": "ollama"}})
        )
        runner = CliRunner()
        result = runner.invoke(setup, ["--non-interactive"])
        assert result.exit_code == 0
        assert "already configured" in result.output.lower()


# ===========================================================================
# Command registration / help
# ===========================================================================


class TestCommandRegistration:
    def test_setup_cmd_name(self) -> None:
        assert setup.name == "setup"

    def test_setup_has_expected_options(self) -> None:
        params = {p.name for p in setup.params}
        assert {"provider", "vram", "non_interactive", "test", "force"} <= params

    def test_help_exits_0(self) -> None:
        runner = CliRunner()
        result = runner.invoke(setup, ["--help"])
        assert result.exit_code == 0
        assert "provider" in result.output.lower()


# ===========================================================================
# Non-interactive mode
# ===========================================================================


class TestNonInteractive:
    def test_explicit_ollama(self, isolated_settings) -> None:
        result, save_mock = _run_setup(["--non-interactive", "--provider", "ollama"])
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.provider == "ollama"
        save_mock.assert_called_once_with(save_mock.captured_state)
        assert "Configured ollama" in result.output

    @pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini"])
    def test_a_cloud_provider_without_a_key_is_refused(self, isolated_settings, provider) -> None:
        """It used to say "Configured" and mark setup done with a provider that cannot answer."""
        result, save_mock = _run_setup(["--non-interactive", "--provider", provider])
        assert result.exit_code == 1
        assert f"{provider.upper()}_API_KEY" in result.output
        save_mock.assert_not_called()

    def test_explicit_openai(self, isolated_settings, monkeypatch) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        result, save_mock = _run_setup(["--non-interactive", "--provider", "openai"])
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.provider == "openai"
        save_mock.assert_called_once()

    def test_env_detect_openai(self, isolated_settings, monkeypatch) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        result, save_mock = _run_setup(["--non-interactive"])
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.provider == "openai"

    def test_env_detect_anthropic(self, isolated_settings, monkeypatch) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "ak-test")
        result, save_mock = _run_setup(["--non-interactive"])
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.provider == "anthropic"

    def test_env_detect_gemini(self, isolated_settings, monkeypatch) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "gk-test")
        result, save_mock = _run_setup(["--non-interactive"])
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.provider == "gemini"

    def test_env_detect_fallback_ollama(self, isolated_settings) -> None:
        # isolated_settings clears the provider API-key env vars, so detection
        # falls through to the ollama default.
        result, save_mock = _run_setup(["--non-interactive"])
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.provider == "ollama"

    def test_ollama_with_matching_vram_preset(self, isolated_settings) -> None:
        preset_settings = {
            "ollama_chat_model": "qwen3:30b",
            "ollama_extraction_model": "qwen3:30b-instruct",
            "ollama_vision_model": "llava:13b",
            "ollama_num_ctx": 32768,
        }
        with patch.object(
            setup_mod, "_get_vram_preset_settings", return_value=preset_settings
        ) as mock_preset:
            result, save_mock = _run_setup(
                ["--non-interactive", "--provider", "ollama", "--vram", "24"]
            )
        assert result.exit_code == 0, result.output
        mock_preset.assert_called_once_with("vram_24gb")
        assert save_mock.captured_state.llm.ollama_chat_model == "qwen3:30b"
        assert save_mock.captured_state.llm.ollama_num_ctx == 32768
        # The interactive path copied the preset's vision model; the
        # non-interactive one silently dropped it (2026-09-24 llm audit).
        assert save_mock.captured_state.llm.ollama_vision_model == "llava:13b"
        save_mock.assert_called_once()

    def test_ollama_with_nonmatching_vram_skips_preset(self, isolated_settings) -> None:
        original_model = WizardState().llm.ollama_chat_model
        with patch.object(setup_mod, "_get_vram_preset_settings") as mock_preset:
            result, save_mock = _run_setup(
                ["--non-interactive", "--provider", "ollama", "--vram", "999"]
            )
        assert result.exit_code == 0, result.output
        mock_preset.assert_not_called()
        # Unchanged because no preset matched VRAM=999 — and the operator is told so.
        assert save_mock.captured_state.llm.ollama_chat_model == original_model
        assert "No VRAM preset for 999" in result.output

    def test_non_interactive_ollama_keeps_environment_url(
        self, isolated_settings, monkeypatch
    ) -> None:
        """With no prompt to answer, the persisted instance URL is the
        environment's default (CHAOSCYPHER_OLLAMA_URL, host.docker.internal
        in the Docker images) — not the wizard's localhost prompt default,
        which written to settings.yaml overrode the env default and pointed
        containers at themselves (2026-09-24 llm audit).
        """
        monkeypatch.setenv("CHAOSCYPHER_OLLAMA_URL", "http://host.docker.internal:11434")
        result, save_mock = _run_setup(["--non-interactive", "--provider", "ollama"])
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.ollama_url == "http://host.docker.internal:11434"


# ===========================================================================
# Already-configured short circuit
# ===========================================================================


class TestAlreadyConfigured:
    # "Already configured" now means settings.yaml has setup_completed=True
    # and an llm.chat_provider (replacing cli.yaml's llm.is_configured).
    _CONFIGURED_OLLAMA = {"setup_completed": True, "llm": {"chat_provider": "ollama"}}
    _CONFIGURED_OPENAI = {"setup_completed": True, "llm": {"chat_provider": "openai"}}

    def test_decline_reconfigure_returns_without_saving(self, isolated_settings) -> None:
        # Interactive run, Confirm.ask("Reconfigure?") -> False
        result, save_mock = _run_setup(
            [],
            data_dir=isolated_settings,
            settings_seed=self._CONFIGURED_OLLAMA,
            prompts=[False],
        )
        assert result.exit_code == 0, result.output
        assert "already configured" in result.output.lower()
        assert "--force" in result.output
        save_mock.assert_not_called()

    def test_non_interactive_already_configured_short_circuits(self, isolated_settings) -> None:
        # non-interactive on an already-configured engine short-circuits
        # (the rewritten guard treats non_interactive like a declined
        # Reconfigure?) and does NOT re-persist without --force.
        result, save_mock = _run_setup(
            ["--non-interactive", "--provider", "ollama"],
            data_dir=isolated_settings,
            settings_seed=self._CONFIGURED_OLLAMA,
        )
        assert result.exit_code == 0, result.output
        assert "already configured" in result.output.lower()
        save_mock.assert_not_called()

    def test_force_skips_already_configured_check(self, isolated_settings) -> None:
        # --force + non-interactive: no Reconfigure? prompt, reconfigures ollama
        result, save_mock = _run_setup(
            ["--force", "--non-interactive", "--provider", "ollama"],
            data_dir=isolated_settings,
            settings_seed=self._CONFIGURED_OPENAI,
        )
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.provider == "ollama"
        save_mock.assert_called_once()


# ===========================================================================
# Interactive provider selection
# ===========================================================================


class TestInteractiveProviderSelection:
    def test_cancel_provider_selection_returns(self, isolated_settings) -> None:
        # _select_provider_interactive returns None -> "Cancelled."
        with patch.object(setup_mod, "_select_provider_interactive", return_value=None):
            result, save_mock = _run_setup(["--no-test"])
        assert result.exit_code == 0, result.output
        assert "Cancelled" in result.output
        save_mock.assert_not_called()

    def test_select_provider_menu_pick(self) -> None:
        # _select_provider_interactive: Prompt.ask returns "2" -> openai
        script = _ScriptedPrompt(["2"])
        from contextlib import ExitStack

        with ExitStack() as stack:
            for cm in _patch_prompts(script):
                stack.enter_context(cm)
            provider = setup_mod._select_provider_interactive()
        assert provider == "openai"

    def test_select_provider_menu_quit(self) -> None:
        script = _ScriptedPrompt(["q"])
        from contextlib import ExitStack

        with ExitStack() as stack:
            for cm in _patch_prompts(script):
                stack.enter_context(cm)
            provider = setup_mod._select_provider_interactive()
        assert provider is None

    def test_select_provider_value_error_returns_none(self) -> None:
        # Prompt.ask raises -> caught -> None
        with patch.object(setup_mod.Prompt, "ask", side_effect=ValueError("bad")):
            assert setup_mod._select_provider_interactive() is None


# ===========================================================================
# Ollama interactive configuration (full wizard via CliRunner)
# ===========================================================================


class TestOllamaInteractive:
    def test_ollama_preset_path_full_flow(self, isolated_settings) -> None:
        """--provider ollama + --vram preset path, no embedding config."""
        preset_settings = {
            "ollama_chat_model": "qwen3:30b",
            "ollama_extraction_model": "qwen3:30b-instruct",
            "ollama_vision_model": None,
            "ollama_num_ctx": 32768,
        }
        # Prompts in order:
        #  - "Ollama URL" -> default
        #  - "Vision model ..." -> "disabled"
        #  - Confirm "Configure embedding provider?" -> False (auto-config ollama)
        prompts: list[Any] = [..., "disabled", False]
        with patch.object(setup_mod, "_get_vram_preset_settings", return_value=preset_settings):
            result, save_mock = _run_setup(
                ["--provider", "ollama", "--vram", "24"], prompts=prompts
            )
        assert result.exit_code == 0, result.output
        state = save_mock.captured_state
        assert state.llm.provider == "ollama"
        assert state.llm.ollama_chat_model == "qwen3:30b"
        # auto-config embedding to ollama
        assert state.embedding.provider == "ollama"
        assert state.embedding.is_configured is True
        save_mock.assert_called_once()
        assert "Configuration Complete" in result.output

    def test_ollama_custom_path_via_interactive_provider_selection(self, isolated_settings) -> None:
        """No --provider flag: provider chosen interactively, then custom VRAM."""
        prompts: list[Any] = [
            "http://localhost:11434",  # Ollama URL
            "mychat:latest",  # Chat model
            "myextract:latest",  # Extraction model
            8192,  # Context window (IntPrompt)
            "disabled",  # Vision model
            False,  # Configure embedding provider?
        ]
        with patch.object(setup_mod, "_select_vram_interactive", return_value=(None, None)):
            with patch.object(setup_mod, "_select_provider_interactive", return_value="ollama"):
                result, save_mock = _run_setup(["--no-test"], prompts=prompts)
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.provider == "ollama"
        assert save_mock.captured_state.llm.ollama_chat_model == "mychat:latest"
        save_mock.assert_called_once()

    def test_ollama_custom_path_with_provider_flag(self, isolated_settings) -> None:
        prompts: list[Any] = [
            "http://localhost:11434",  # Ollama URL
            "mychat:latest",  # Chat model
            "myextract:latest",  # Extraction model
            8192,  # Context window (IntPrompt)
            "llava:latest",  # Vision model (enabled)
            False,  # Configure embedding provider?
        ]
        with patch.object(setup_mod, "_select_vram_interactive", return_value=(None, None)):
            result, save_mock = _run_setup(["--provider", "ollama", "--no-test"], prompts=prompts)
        assert result.exit_code == 0, result.output
        state = save_mock.captured_state
        assert state.llm.ollama_chat_model == "mychat:latest"
        assert state.llm.ollama_extraction_model == "myextract:latest"
        assert state.llm.ollama_num_ctx == 8192
        assert state.llm.ollama_vision_model == "llava:latest"
        save_mock.assert_called_once()

    def test_ollama_connection_fail_then_abort(self, isolated_settings) -> None:
        # URL prompt, then Confirm "Continue anyway?" -> False -> returns False
        prompts: list[Any] = [..., False]
        result, save_mock = _run_setup(
            ["--provider", "ollama"],
            prompts=prompts,
            test_results={"ollama": (False, "Connection failed")},
        )
        assert result.exit_code == 1
        assert "Configuration cancelled" in result.output
        save_mock.assert_not_called()

    def test_ollama_connection_fail_then_continue(self, isolated_settings) -> None:
        preset_settings = {
            "ollama_chat_model": "qwen3:30b",
            "ollama_num_ctx": 32768,
        }
        # URL prompt, Confirm "Continue anyway?" -> True, then vram match preset,
        # Vision -> disabled, Configure embedding? -> False
        prompts: list[Any] = [..., True, "disabled", False]
        with patch.object(setup_mod, "_get_vram_preset_settings", return_value=preset_settings):
            result, save_mock = _run_setup(
                ["--provider", "ollama", "--vram", "24"],
                prompts=prompts,
                test_results={"ollama": (False, "Connection failed")},
            )
        assert result.exit_code == 0, result.output
        save_mock.assert_called_once()

    def test_ollama_preset_with_vision_model(self, isolated_settings) -> None:
        """Preset that supplies a vision model prints + persists it."""
        preset_settings = {
            "ollama_chat_model": "qwen3:30b",
            "ollama_extraction_model": "qwen3:30b-instruct",
            "ollama_vision_model": "llava:13b",
            "ollama_num_ctx": 32768,
        }
        # URL -> default, Vision prompt keeps default (the preset's vision model),
        # Configure embedding? -> False
        prompts: list[Any] = [..., ..., False]
        with patch.object(setup_mod, "_get_vram_preset_settings", return_value=preset_settings):
            result, save_mock = _run_setup(
                ["--provider", "ollama", "--vram", "24", "--no-test"],
                prompts=prompts,
            )
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.ollama_vision_model == "llava:13b"
        save_mock.assert_called_once()

    def test_ollama_vram_no_matching_preset_falls_to_prompts(self, isolated_settings) -> None:
        """--vram with no matching preset -> settings None -> custom prompts."""
        prompts: list[Any] = [
            "http://localhost:11434",  # URL
            "c:1",  # Chat model
            "e:1",  # Extraction model
            4096,  # ctx
            "disabled",  # vision
            False,  # embedding
        ]
        result, save_mock = _run_setup(
            ["--provider", "ollama", "--vram", "7", "--no-test"], prompts=prompts
        )
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.ollama_chat_model == "c:1"
        save_mock.assert_called_once()


# ===========================================================================
# Cloud provider interactive configuration
# ===========================================================================


class TestCloudProviderInteractive:
    def test_openai_manual_key_entry_and_models(self, isolated_settings) -> None:
        prompts: list[Any] = [
            "2",  # storage option: enter here
            "sk-manualkey-123456",  # API key
            "gpt-4o",  # Chat model
            "gpt-4o-mini",  # Extraction model
            "disabled",  # Vision model
            False,  # Configure embedding provider?
        ]
        result, save_mock = _run_setup(["--provider", "openai"], prompts=prompts)
        assert result.exit_code == 0, result.output
        state = save_mock.captured_state
        assert state.llm.provider == "openai"
        assert state.llm.openai_api_key is not None
        assert state.llm.openai_api_key.get_secret_value() == "sk-manualkey-123456"
        assert state.llm.openai_chat_model == "gpt-4o"
        assert state.llm.openai_extraction_model == "gpt-4o-mini"
        assert state.llm.openai_vision_model is None
        save_mock.assert_called_once()

    def test_openai_env_var_path_present(self, isolated_settings, monkeypatch) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "sk-fromenv")
        prompts: list[Any] = [
            "1",  # storage option: env var
            "gpt-4o",  # Chat model
            "gpt-4o",  # Extraction model
            "disabled",  # Vision model
            False,  # Configure embedding provider?
        ]
        result, save_mock = _run_setup(["--provider", "openai"], prompts=prompts)
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.openai_api_key.get_secret_value() == "sk-fromenv"
        save_mock.assert_called_once()

    def test_openai_env_var_missing_returns_false(self, isolated_settings) -> None:
        # isolated_settings clears OPENAI_API_KEY, so the env-var storage path
        # finds nothing and aborts.
        prompts: list[Any] = ["1"]  # env var path, but env missing
        result, save_mock = _run_setup(["--provider", "openai"], prompts=prompts)
        assert result.exit_code == 1
        assert "Configuration cancelled" in result.output
        save_mock.assert_not_called()

    def test_openai_manual_key_empty_returns_false(self, isolated_settings) -> None:
        prompts: list[Any] = ["2", ""]  # enter here, empty key
        result, save_mock = _run_setup(["--provider", "openai"], prompts=prompts)
        assert result.exit_code == 1
        assert "API key is required" in result.output
        save_mock.assert_not_called()

    def test_openai_existing_key_reused(self, isolated_settings) -> None:
        prompts: list[Any] = [
            True,  # Use existing key? -> yes
            "gpt-4o",  # Chat model
            "gpt-4o",  # Extraction model
            "disabled",  # Vision
            False,  # embedding
        ]
        # The existing key now lives in settings.yaml (seeded), and the wizard
        # state is built from it via _seed_wizard_state.
        result, save_mock = _run_setup(
            ["--provider", "openai"],
            data_dir=isolated_settings,
            settings_seed={
                "llm": {"chat_provider": "openai", "openai_api_key": "sk-existingkey-7890"}
            },
            prompts=prompts,
        )
        assert result.exit_code == 0, result.output
        assert (
            save_mock.captured_state.llm.openai_api_key.get_secret_value() == "sk-existingkey-7890"
        )
        assert "An API key is already configured." in result.output
        assert "7890" not in result.output
        save_mock.assert_called_once()

    @pytest.mark.parametrize(
        ("base_url", "host"),
        [(None, "api.openai.com"), ("http://127.0.0.1:8000/v1", "127.0.0.1:8000")],
    )
    def test_the_host_a_key_goes_to_is_named_before_the_test(
        self, isolated_settings, base_url: str | None, host: str
    ) -> None:
        llm = {"chat_provider": "openai", "openai_api_key": "sk-existingkey-7890"}
        result, _save = _run_setup(
            ["--provider", "openai"],
            data_dir=isolated_settings,
            settings_seed={"llm": {**llm, **({"openai_base_url": base_url} if base_url else {})}},
            prompts=[True, "gpt-4o", "gpt-4o", "disabled", False],
        )
        assert result.exit_code == 0, result.output
        assert f"Validating API key with {host}..." in result.output

    def test_openai_existing_key_declined_then_manual(self, isolated_settings) -> None:
        prompts: list[Any] = [
            False,  # Use existing key? -> no
            "2",  # storage option: enter here
            "sk-newkey-abcdef",  # API key
            "gpt-4o",  # Chat model
            "gpt-4o",  # Extraction model
            "disabled",  # Vision
            False,  # embedding
        ]
        result, save_mock = _run_setup(
            ["--provider", "openai"],
            data_dir=isolated_settings,
            settings_seed={
                "llm": {"chat_provider": "openai", "openai_api_key": "sk-existingkey-7890"}
            },
            prompts=prompts,
        )
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.llm.openai_api_key.get_secret_value() == "sk-newkey-abcdef"
        save_mock.assert_called_once()

    def test_openai_validation_fail_then_abort(self, isolated_settings) -> None:
        prompts: list[Any] = [
            "2",  # enter here
            "sk-bad",  # key
            False,  # Continue anyway? -> no
        ]
        result, save_mock = _run_setup(
            ["--provider", "openai"],
            prompts=prompts,
            test_results={"openai": (False, "Invalid API key")},
        )
        assert result.exit_code == 1
        assert "Configuration cancelled" in result.output
        save_mock.assert_not_called()

    def test_openai_validation_fail_then_continue(self, isolated_settings) -> None:
        prompts: list[Any] = [
            "2",  # enter here
            "sk-bad",  # key
            True,  # Continue anyway? -> yes
            "gpt-4o",  # Chat model
            "gpt-4o",  # Extraction model
            "disabled",  # Vision
            False,  # embedding
        ]
        result, save_mock = _run_setup(
            ["--provider", "openai"],
            prompts=prompts,
            test_results={"openai": (False, "Invalid API key")},
        )
        assert result.exit_code == 0, result.output
        save_mock.assert_called_once()

    def test_anthropic_manual_flow(self, isolated_settings) -> None:
        prompts: list[Any] = [
            "2",  # enter here
            "ak-manual-123456789",  # key
            "claude-sonnet-4-5",  # Chat
            "claude-sonnet-4-5",  # Extraction
            "disabled",  # Vision
            False,  # embedding
        ]
        result, save_mock = _run_setup(["--provider", "anthropic"], prompts=prompts)
        assert result.exit_code == 0, result.output
        state = save_mock.captured_state
        assert state.llm.provider == "anthropic"
        assert state.llm.anthropic_api_key.get_secret_value() == "ak-manual-123456789"
        save_mock.assert_called_once()

    def test_gemini_manual_flow_with_vision(self, isolated_settings) -> None:
        prompts: list[Any] = [
            "2",  # enter here
            "gk-manual-123456789",  # key
            "gemini-2.5-pro",  # Chat
            "gemini-2.5-pro",  # Extraction
            "gemini-vision",  # Vision (enabled)
            False,  # embedding
        ]
        result, save_mock = _run_setup(["--provider", "gemini"], prompts=prompts)
        assert result.exit_code == 0, result.output
        state = save_mock.captured_state
        assert state.llm.provider == "gemini"
        assert state.llm.gemini_vision_model == "gemini-vision"
        save_mock.assert_called_once()


# ===========================================================================
# Embedding configuration
# ===========================================================================


class TestEmbeddingConfiguration:
    def test_embedding_local_model_pick(self) -> None:
        """Configure embedding -> local provider -> pick curated model #1."""
        state = _fresh_state()
        state.llm.provider = "openai"  # so default emb idx is "1" (local)
        # cloud provider already done via flag below; here just drive embedding.
        # Use _configure_embedding_interactive directly for focus.
        script = _ScriptedPrompt(
            [
                "1",  # Select embedding provider -> local
                "1",  # Select model -> first curated
            ]
        )
        from contextlib import ExitStack

        with ExitStack() as stack:
            for cm in _patch_prompts(script):
                stack.enter_context(cm)
            setup_mod._configure_embedding_interactive(state)

        from chaoscypher_core.embedding_registry import CURATED_EMBEDDING_MODELS

        assert state.embedding.provider == "local"
        assert state.embedding.model == CURATED_EMBEDDING_MODELS[0].local
        assert state.embedding.is_configured is True

    def test_embedding_ollama_custom_model(self) -> None:
        state = _fresh_state()
        state.llm.provider = "ollama"
        from chaoscypher_core.embedding_registry import CURATED_EMBEDDING_MODELS

        custom_idx = len(CURATED_EMBEDDING_MODELS) + 1
        script = _ScriptedPrompt(
            [
                "2",  # Select embedding provider -> ollama
                str(custom_idx),  # Select model -> Custom
                "my-custom-embed",  # Model name
            ]
        )
        from contextlib import ExitStack

        with ExitStack() as stack:
            for cm in _patch_prompts(script):
                stack.enter_context(cm)
            setup_mod._configure_embedding_interactive(state)

        assert state.embedding.provider == "ollama"
        assert state.embedding.model == "my-custom-embed"
        assert state.embedding.is_configured is True

    def test_embedding_provider_selection_cancelled(self) -> None:
        state = _fresh_state()
        with patch.object(setup_mod.Prompt, "ask", side_effect=ValueError("x")):
            setup_mod._configure_embedding_interactive(state)
        # Returned early -> not configured
        assert state.embedding.is_configured is False

    def test_embedding_model_selection_cancelled(self) -> None:
        state = _fresh_state()
        # First prompt selects provider; second (model) raises -> early return
        calls: list[int] = []

        def _ask(*args: Any, **kwargs: Any) -> str:
            calls.append(1)
            if len(calls) == 1:
                return "1"  # local
            raise ValueError("cancel model")

        with patch.object(setup_mod.Prompt, "ask", side_effect=_ask):
            setup_mod._configure_embedding_interactive(state)
        # provider set, but model selection cancelled before is_configured
        assert state.embedding.provider == "local"
        assert state.embedding.is_configured is False

    def test_embedding_cloud_model_selection_cancelled(self) -> None:
        """Cloud model selection that raises rolls back the provider switch.

        A half-configured section (openai provider + local model + no API
        key) must never be left behind for the wizard to persist.
        """
        state = _fresh_state()
        state.llm.provider = "ollama"
        original_provider = state.embedding.provider
        original_model = state.embedding.model
        calls: list[int] = []

        def _ask(*args: Any, **kwargs: Any) -> str:
            calls.append(1)
            if len(calls) == 1:
                return "3"  # embedding provider -> openai (cloud)
            raise ValueError("cancel cloud model")

        with patch.object(setup_mod.Prompt, "ask", side_effect=_ask):
            setup_mod._configure_embedding_interactive(state)
        assert state.embedding.provider == original_provider
        assert state.embedding.model == original_model
        assert state.embedding.is_configured is False

    def test_embedding_openai_cloud_with_key_reuse(self) -> None:
        state = _fresh_state()
        state.llm.provider = "openai"
        state.llm.openai_api_key = SecretStr("sk-llmkey-12345")
        script = _ScriptedPrompt(
            [
                "3",  # Select embedding provider -> openai
                "1",  # Select model -> first cloud
                True,  # Reuse openai API key from LLM config? -> yes
            ]
        )
        from contextlib import ExitStack

        with ExitStack() as stack:
            for cm in _patch_prompts(script):
                stack.enter_context(cm)
            setup_mod._configure_embedding_interactive(state)

        from chaoscypher_core.embedding_registry import CLOUD_EMBEDDING_MODELS

        assert state.embedding.provider == "openai"
        assert state.embedding.model == CLOUD_EMBEDDING_MODELS["openai"][0].model
        assert state.embedding.api_key.get_secret_value() == "sk-llmkey-12345"
        assert state.embedding.is_configured is True

    @pytest.mark.parametrize(
        ("choice", "llm_base", "embedding_base", "offered"),
        [
            ("3", "http://127.0.0.1:8000/v1", None, False),
            ("3", "https://api.openai.com/v1", "http://127.0.0.1:8000", False),
            ("3", "http://127.0.0.1:8000/v1", "http://127.0.0.1:8000", True),
            ("4", None, "http://127.0.0.1:8000", False),
            ("4", None, None, True),
        ],
    )
    def test_the_llm_key_is_offered_only_for_the_same_server(
        self, choice: str, llm_base: str | None, embedding_base: str | None, offered: bool
    ) -> None:
        """A key for one server is not offered for embeddings that go to another."""
        state = _fresh_state()
        state.llm.openai_api_key = SecretStr("llm-key")
        state.llm.gemini_api_key = SecretStr("llm-key")
        state.embedding.openai_api_key = state.embedding.gemini_api_key = None
        setattr(
            state.embedding,
            "openai_api_base" if choice == "3" else "gemini_api_base",
            embedding_base,
        )
        settings = _settings_with_timeouts()
        settings.llm = LLMSettings(**({"openai_base_url": llm_base} if llm_base else {}))
        # provider, first model, then "reuse the key?" or the key itself
        script = _ScriptedPrompt([choice, "1", True if offered else "own-key"])
        from contextlib import ExitStack

        with ExitStack() as stack:
            stack.enter_context(patch.object(setup_mod, "get_settings", return_value=settings))
            for cm in _patch_prompts(script):
                stack.enter_context(cm)
            setup_mod._configure_embedding_interactive(state)

        assert state.embedding.api_key is not None
        assert state.embedding.api_key.get_secret_value() == ("llm-key" if offered else "own-key")

    def test_embedding_gemini_cloud_manual_key(self) -> None:
        state = _fresh_state()
        state.llm.provider = "ollama"  # no gemini llm key to reuse
        from chaoscypher_core.embedding_registry import CLOUD_EMBEDDING_MODELS

        cloud_custom_idx = len(CLOUD_EMBEDDING_MODELS["gemini"]) + 1
        script = _ScriptedPrompt(
            [
                "4",  # Select embedding provider -> gemini
                str(cloud_custom_idx),  # Select model -> Custom
                "my-gemini-embed",  # Model name
                "emb-key-987654",  # Embedding API key
            ]
        )
        from contextlib import ExitStack

        with ExitStack() as stack:
            for cm in _patch_prompts(script):
                stack.enter_context(cm)
            setup_mod._configure_embedding_interactive(state)

        assert state.embedding.provider == "gemini"
        assert state.embedding.model == "my-gemini-embed"
        assert state.embedding.api_key.get_secret_value() == "emb-key-987654"
        assert state.embedding.is_configured is True

    def test_a_switch_of_embedding_provider_asks_for_that_providers_key(self) -> None:
        """OpenAI's key stays OpenAI's: Gemini needs its own, and the save names whose it is."""
        state = _fresh_state()
        state.llm.provider = "ollama"
        state.embedding.provider = "openai"
        state.embedding.openai_api_key = SecretStr("openai-emb")
        script = _ScriptedPrompt(["4", "1", "gemini-emb"])
        from contextlib import ExitStack

        with ExitStack() as stack:
            for cm in _patch_prompts(script):
                stack.enter_context(cm)
            setup_mod._configure_embedding_interactive(state)

        saved = _wizard_updates(state)["embedding"]
        assert saved["gemini_api_key"].get_secret_value() == "gemini-emb"
        assert "openai_api_key" not in saved

    def test_embedding_configured_via_full_flow(self, isolated_settings) -> None:
        """Confirm 'Configure embedding provider?' -> True wires embedding."""
        prompts: list[Any] = [
            "http://localhost:11434",  # Ollama URL
            "c:1",  # Chat model
            "e:1",  # Extraction model
            4096,  # ctx
            "disabled",  # vision
            True,  # Configure embedding provider? -> YES
            "1",  # Select embedding provider -> local
            "1",  # Select model -> first curated
        ]
        with patch.object(setup_mod, "_select_vram_interactive", return_value=(None, None)):
            result, save_mock = _run_setup(["--provider", "ollama", "--no-test"], prompts=prompts)
        assert result.exit_code == 0, result.output
        assert save_mock.captured_state.embedding.provider == "local"
        assert save_mock.captured_state.embedding.is_configured is True
        save_mock.assert_called_once()


# ===========================================================================
# Error / abort branches
# ===========================================================================


class TestErrorAndAbort:
    # The command lazily imports reload_settings from app_config at runtime, so
    # patch the source module (it is the first call inside the try block).
    def test_keyboard_interrupt_exits_130(self, isolated_settings) -> None:
        runner = CliRunner()
        with patch("chaoscypher_core.app_config.reload_settings", side_effect=KeyboardInterrupt):
            result = runner.invoke(setup, ["--non-interactive", "--provider", "ollama"])
        assert result.exit_code == 130
        assert "Cancelled" in result.output

    def test_unexpected_exception_exits_1(self, isolated_settings) -> None:
        runner = CliRunner()
        with patch("chaoscypher_core.app_config.reload_settings", side_effect=RuntimeError("boom")):
            result = runner.invoke(setup, ["--non-interactive", "--provider", "ollama"])
        assert result.exit_code == 1
        assert "Error:" in result.output
        assert "boom" in result.output


# ===========================================================================
# VRAM interactive selection helper
# ===========================================================================


class TestVramInteractive:
    def test_vram_select_preset(self) -> None:
        preset_settings = {"ollama_chat_model": "qwen3:30b", "ollama_num_ctx": 32768}
        script = _ScriptedPrompt(["3"])  # 24GB tier (index 2)
        from contextlib import ExitStack

        with ExitStack() as stack:
            for cm in _patch_prompts(script):
                stack.enter_context(cm)
            with patch.object(setup_mod, "_get_vram_preset_settings", return_value=preset_settings):
                name, settings = setup_mod._select_vram_interactive()
        assert name == "vram_24gb"
        assert settings == preset_settings

    def test_vram_select_custom(self) -> None:
        custom_idx = len(setup_mod.VRAM_PRESETS) + 1
        script = _ScriptedPrompt([str(custom_idx)])
        from contextlib import ExitStack

        with ExitStack() as stack:
            for cm in _patch_prompts(script):
                stack.enter_context(cm)
            name, settings = setup_mod._select_vram_interactive()
        assert name is None
        assert settings is None

    def test_vram_select_invalid_returns_none(self) -> None:
        with patch.object(setup_mod.Prompt, "ask", side_effect=ValueError("x")):
            name, settings = setup_mod._select_vram_interactive()
        assert name is None
        assert settings is None


# ===========================================================================
# VRAM preset settings loader
# ===========================================================================


class TestGetVramPresetSettings:
    def test_returns_preset_settings_when_found(self) -> None:
        mock_preset = MagicMock()
        mock_preset.get_ollama_settings.return_value = {
            "ollama_chat_model": "qwen3:30b",
            "ollama_num_ctx": 32768,
        }
        mock_registry = MagicMock()
        mock_registry.get.return_value = mock_preset
        with patch(
            "chaoscypher_core.services.presets.get_preset_registry",
            return_value=mock_registry,
        ):
            result = setup_mod._get_vram_preset_settings("vram_24gb")
        assert result == {"ollama_chat_model": "qwen3:30b", "ollama_num_ctx": 32768}

    def test_falls_back_when_preset_missing(self) -> None:
        mock_registry = MagicMock()
        mock_registry.get.return_value = None
        with patch(
            "chaoscypher_core.services.presets.get_preset_registry",
            return_value=mock_registry,
        ):
            result = setup_mod._get_vram_preset_settings("nope")
        assert result["ollama_chat_model"] == setup_mod._DEFAULT_OLLAMA_CHAT_MODEL
        assert result["ollama_num_ctx"] == setup_mod._DEFAULT_OLLAMA_NUM_CTX

    def test_falls_back_on_import_error(self) -> None:
        with patch(
            "chaoscypher_core.services.presets.get_preset_registry",
            side_effect=AttributeError("boom"),
        ):
            result = setup_mod._get_vram_preset_settings("vram_24gb")
        assert result["ollama_chat_model"] == setup_mod._DEFAULT_OLLAMA_CHAT_MODEL

    def test_restores_logging_state_after_load_failure(self) -> None:
        """A failing preset load must not leave process-global logging dead.

        The loader silences stdlib logging + structlog while the registry
        loads; if the load blows up, both must still be restored — otherwise
        every later log call in the process (and any structlog-capturing
        test in the same run) is silently swallowed.
        """
        import logging

        import structlog

        config_before = structlog.get_config()
        try:
            with patch(
                "chaoscypher_core.services.presets.get_preset_registry",
                side_effect=AttributeError("boom"),
            ):
                setup_mod._get_vram_preset_settings("vram_24gb")
            disable_after = logging.root.manager.disable
            config_after = structlog.get_config()
        finally:
            # Undo any leak ourselves so a RED assertion below can't poison
            # sibling tests in the same pytest invocation.
            logging.disable(logging.NOTSET)
            structlog.configure(**config_before)

        assert disable_after == logging.NOTSET
        assert config_after == config_before

    def test_restores_prior_global_state_after_successful_load(self) -> None:
        """A successful load hands back the caller's exact prior state.

        Both the pre-existing ``logging.disable`` level and the pre-existing
        structlog configuration must survive the call — not be reset to
        library defaults.
        """
        import logging

        import structlog

        config_before = structlog.get_config()
        distinctive_wrapper = structlog.make_filtering_bound_logger(logging.WARNING)
        mock_preset = MagicMock()
        mock_preset.get_ollama_settings.return_value = {"ollama_num_ctx": 32768}
        mock_registry = MagicMock()
        mock_registry.get.return_value = mock_preset
        try:
            logging.disable(logging.WARNING)
            structlog.configure(wrapper_class=distinctive_wrapper)
            with patch(
                "chaoscypher_core.services.presets.get_preset_registry",
                return_value=mock_registry,
            ):
                setup_mod._get_vram_preset_settings("vram_24gb")
            disable_after = logging.root.manager.disable
            wrapper_after = structlog.get_config()["wrapper_class"]
        finally:
            logging.disable(logging.NOTSET)
            structlog.configure(**config_before)

        assert disable_after == logging.WARNING
        assert wrapper_after is distinctive_wrapper


# ===========================================================================
# Connection-test helpers (network mocked)
# ===========================================================================


def _settings_with_timeouts() -> MagicMock:
    settings = MagicMock()
    settings.cli.setup_ollama_test_timeout_seconds = 2
    settings.cli.api_test_timeout_seconds = 5
    return settings


class TestOllamaConnectionHelper:
    def test_success(self) -> None:
        with patch.object(setup_mod, "get_settings", return_value=_settings_with_timeouts()):
            with patch(
                "chaoscypher_core.utils.checked_http.CheckedTransport.handle_request",
                return_value=httpx.Response(200),
            ):
                ok, msg = setup_mod._test_ollama_connection("http://localhost:11434/")
        assert ok is True
        assert "Connected" in msg

    def test_unexpected_status(self) -> None:
        with patch.object(setup_mod, "get_settings", return_value=_settings_with_timeouts()):
            with patch(
                "chaoscypher_core.utils.checked_http.CheckedTransport.handle_request",
                return_value=httpx.Response(500),
            ):
                ok, msg = setup_mod._test_ollama_connection("http://localhost:11434")
        assert ok is False
        assert "500" in msg

    def test_url_error(self) -> None:
        with patch.object(setup_mod, "get_settings", return_value=_settings_with_timeouts()):
            with patch(
                "chaoscypher_core.utils.checked_http.CheckedTransport.handle_request",
                side_effect=httpx.ConnectError("refused"),
            ):
                ok, msg = setup_mod._test_ollama_connection("http://localhost:11434")
        assert ok is False
        assert "Connection failed" in msg

    def test_timeout(self) -> None:
        with patch.object(setup_mod, "get_settings", return_value=_settings_with_timeouts()):
            with patch(
                "chaoscypher_core.utils.checked_http.CheckedTransport.handle_request",
                side_effect=httpx.ConnectTimeout("slow"),
            ):
                ok, msg = setup_mod._test_ollama_connection("http://localhost:11434")
        assert ok is False
        assert "timed out" in msg

    def test_generic_exception(self) -> None:
        with patch.object(setup_mod, "get_settings", return_value=_settings_with_timeouts()):
            with patch(
                "chaoscypher_core.utils.checked_http.CheckedTransport.handle_request",
                side_effect=ValueError("weird"),
            ):
                ok, msg = setup_mod._test_ollama_connection("http://localhost:11434")
        assert ok is False
        assert "Error" in msg


def _ask_probe(
    probe: str, answer: httpx.Response | Exception, **llm: Any
) -> tuple[bool, str, httpx.Request]:
    """Run the wizard's key test ``probe`` against a server that gives ``answer``."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if isinstance(answer, Exception):
            raise answer
        return answer

    client = partial(httpx.AsyncClient, transport=httpx.MockTransport(handler))
    settings = _settings_with_timeouts()
    settings.llm = LLMSettings(**llm)
    with (
        patch.object(setup_mod, "get_settings", return_value=settings),
        patch("chaoscypher_core.services.llm.connectivity.httpx.AsyncClient", client),
    ):
        ok, message = getattr(setup_mod, probe)("made-up-key")
    return ok, message, seen[0]


class TestOpenAIConnectionHelper:
    """The wizard's OpenAI test is Core's probe, against the server the person set."""

    @staticmethod
    def _ask(answer: httpx.Response | Exception, **llm: Any) -> tuple[bool, str, httpx.Request]:
        return _ask_probe("_test_openai_connection", answer, **llm)

    def test_openai_itself(self) -> None:
        ok, message, request = self._ask(httpx.Response(200))
        assert (ok, message) == (True, "API key valid")
        assert str(request.url) == "https://api.openai.com/v1/models"

    def test_the_persons_own_server(self) -> None:
        ok, _message, request = self._ask(
            httpx.Response(200),
            openai_base_url="http://127.0.0.1:8000/v1",
            openai_default_headers={"X-Route": "local"},
        )
        assert ok is True
        assert str(request.url) == "http://127.0.0.1:8000/v1/models"
        assert request.headers["x-route"] == "local"

    @pytest.mark.parametrize(
        ("answer", "message"),
        [
            (httpx.Response(401), "Invalid API key"),
            (httpx.Response(500), "Unexpected status: 500"),
            (httpx.ConnectTimeout("slow"), "Connection timed out"),
            (httpx.ConnectError("refused"), "Network error: refused"),
        ],
    )
    def test_failures(self, answer: httpx.Response | Exception, message: str) -> None:
        ok, said, _request = self._ask(answer)
        assert (ok, said) == (False, message)


class TestAnthropicAndGeminiConnectionHelpers:
    """The wizard's other two key tests are Core's probes too: no model named, no key in the URL."""

    @pytest.mark.parametrize(
        ("probe", "url", "header"),
        [
            (
                "_test_anthropic_connection",
                "https://api.anthropic.com/v1/models",
                "x-api-key",
            ),
            (
                "_test_gemini_connection",
                "https://generativelanguage.googleapis.com/v1beta/models",
                "x-goog-api-key",
            ),
        ],
    )
    def test_the_key_travels_in_a_header(self, probe: str, url: str, header: str) -> None:
        ok, message, request = _ask_probe(probe, httpx.Response(200))
        assert (ok, message) == (True, "API key valid")
        assert (request.method, str(request.url)) == ("GET", url)
        assert request.headers[header] == "made-up-key"

    @pytest.mark.parametrize("probe", ["_test_anthropic_connection", "_test_gemini_connection"])
    @pytest.mark.parametrize(
        ("answer", "message"),
        [
            (httpx.Response(401), "Invalid API key"),
            (httpx.Response(503), "Unexpected status: 503"),
            (httpx.ConnectTimeout("slow"), "Connection timed out"),
            (httpx.ConnectError("refused"), "Network error: refused"),
        ],
    )
    def test_failures(self, probe: str, answer: httpx.Response | Exception, message: str) -> None:
        ok, said, _request = _ask_probe(probe, answer)
        assert (ok, said) == (False, message)


@pytest.mark.parametrize(
    "probe",
    ["_test_openai_connection", "_test_anthropic_connection", "_test_gemini_connection"],
)
@pytest.mark.parametrize("key", ["made-up-key\n", "made-\u0443p-key"])
def test_a_key_that_cannot_be_sent_is_answered_in_words(probe: str, key: str) -> None:
    """A pasted line break or a Cyrillic letter ended the wizard with a traceback."""
    settings = _settings_with_timeouts()
    settings.llm = LLMSettings()
    with (
        patch.object(setup_mod, "get_settings", return_value=settings),
        patch("chaoscypher_core.services.llm.connectivity.httpx.AsyncClient") as client,
    ):
        client.side_effect = AssertionError("the key was about to be sent")
        ok, message = getattr(setup_mod, probe)(key)
    assert ok is False
    assert "plain English" in message
    assert "made" not in message


# ===========================================================================
# Summary renderer (per-provider branches)
# ===========================================================================


class TestShowSummary:
    # _show_summary reads get_config_manager().settings_path for the "Config
    # File" row, so each test runs under isolated_settings (tmp data dir).
    @staticmethod
    def _render(state: WizardState) -> str:
        """Render _show_summary to a string via a real capturing Console."""
        from rich.console import Console as RichConsole

        capture_console = RichConsole(width=120, record=True)
        with patch.object(setup_mod, "console", capture_console):
            setup_mod._show_summary(state)
        return capture_console.export_text()

    def test_summary_ollama(self, isolated_settings) -> None:
        state = _fresh_state()
        state.llm.provider = "ollama"
        state.llm.ollama_url = "http://localhost:11434"
        state.llm.ollama_chat_model = "qwen3:30b"
        text = self._render(state)
        assert "ollama" in text
        assert "http://localhost:11434" in text
        assert "qwen3:30b" in text
        assert "Configuration Complete" in text

    def test_summary_openai_with_long_key(self, isolated_settings) -> None:
        state = _fresh_state()
        state.llm.provider = "openai"
        state.llm.openai_chat_model = "gpt-4o"
        state.llm.openai_api_key = SecretStr("sk-abcdefghijklmnop")
        text = self._render(state)
        assert "openai" in text
        assert "gpt-4o" in text
        assert "configured" in text
        assert "abcde" not in text
        assert "mnop" not in text

    def test_summary_anthropic_short_key(self, isolated_settings) -> None:
        state = _fresh_state()
        state.llm.provider = "anthropic"
        state.llm.anthropic_api_key = SecretStr("zq7")
        text = self._render(state)
        assert "anthropic" in text
        assert "configured" in text
        assert "not set" not in text
        # Not "short": the settings path in the summary holds this test's name.
        assert "zq7" not in text

    def test_summary_gemini(self, isolated_settings) -> None:
        state = _fresh_state()
        state.llm.provider = "gemini"
        state.llm.gemini_chat_model = "gemini-2.5-pro"
        state.llm.gemini_api_key = SecretStr("gk-abcdefghijklmnop")
        text = self._render(state)
        assert "gemini" in text
        assert "gemini-2.5-pro" in text


# ---------------------------------------------------------------------------
# VRAM preset table accuracy (display rows vs core preset JSONs)
# ---------------------------------------------------------------------------


class TestVramPresetTableAccuracy:
    """VRAM_PRESETS display rows must agree with the core preset JSONs.

    The wizard table is the only thing many operators read before picking a
    tier — a wrong GPU example (e.g. a 24 GB card listed on the 32 GB row)
    steers them into a preset whose context size OOMs their hardware.
    """

    @staticmethod
    def _load_preset_json(preset_name: str) -> dict:
        """Read the bundled core preset JSON for ``preset_name``."""
        import json
        from importlib import resources

        pkg = resources.files("chaoscypher_core.services.presets.plugins")
        return json.loads((pkg / f"{preset_name}.json").read_text(encoding="utf-8"))

    @staticmethod
    def _norm(value: str) -> str:
        """Normalize a GPU name for fuzzy display-vs-JSON comparison."""
        return value.lower().replace("nvidia", "").replace("rtx", "").replace(" ", "")

    def test_32gb_row_names_rtx_5090(self) -> None:
        """The 32 GB row lists the RTX 5090 (not the 24 GB 4090/3090 cards)."""
        row = next(p for p in setup_mod.VRAM_PRESETS if p["vram"] == 32)
        assert row["gpus"] == "RTX 5090"

    @pytest.mark.parametrize("row", setup_mod.VRAM_PRESETS, ids=lambda r: str(r["preset"]))
    def test_row_gpus_exist_in_preset_json(self, row: dict) -> None:
        """Every GPU named in a display row appears in the preset's gpu_examples."""
        preset = self._load_preset_json(str(row["preset"]))
        examples = [self._norm(e) for e in preset["gpu_examples"]]
        for piece in str(row["gpus"]).split(","):
            needle = self._norm(piece)
            assert any(needle in example for example in examples), (
                f"{row['preset']}: display GPU {piece.strip()!r} not found in "
                f"preset gpu_examples {preset['gpu_examples']}"
            )

    @pytest.mark.parametrize("row", setup_mod.VRAM_PRESETS, ids=lambda r: str(r["preset"]))
    def test_row_model_matches_preset_json(self, row: dict) -> None:
        """Every display row's model equals the preset's ollama_chat_model."""
        preset = self._load_preset_json(str(row["preset"]))
        assert row["model"] == preset["ollama_settings"]["ollama_chat_model"]


class TestWizardEmbeddingDimensions:
    """2026-10-19 audit: the CLI wizard indexes a registry model at its native size."""

    def test_registry_model_sets_vector_dimensions(self) -> None:
        from chaoscypher_core.embedding_registry import get_curated_dimensions

        state = WizardState()
        state.llm.provider = "ollama"
        state.embedding.provider = "ollama"
        state.embedding.model = "qwen3-embedding:0.6b"
        state.embedding.is_configured = True

        updates = _wizard_updates(state)

        expected = get_curated_dimensions("qwen3-embedding:0.6b")
        assert expected is not None
        assert updates["search"] == {"vector_dimensions": expected}

    def test_custom_model_leaves_vector_dimensions_alone(self) -> None:
        state = WizardState()
        state.llm.provider = "ollama"
        state.embedding.provider = "ollama"
        state.embedding.model = "my-own-embedder:latest"
        state.embedding.is_configured = True

        assert "search" not in _wizard_updates(state)

    def test_a_rerun_keeps_the_configured_dimensions_of_an_unchanged_model(
        self, isolated_settings, monkeypatch
    ) -> None:
        """Re-running setup to change the LLM must not re-size the vector index (#824 review).

        An install auto-configured with qwen3-embedding:4b at the old 1024
        default would get 2560 written, and the next start drops every vector
        table (``SqliteSearchRepository`` on a dimension change) and forces a
        full re-embed. The wizard says so in one line and changes nothing.
        """
        (isolated_settings / "settings.yaml").write_text(
            yaml.safe_dump(
                {
                    "setup_completed": True,
                    "llm": {"chat_provider": "ollama"},
                    "embedding": {
                        "provider": "ollama",
                        "model": "qwen3-embedding:4b",
                        "is_configured": True,
                    },
                    "search": {"vector_dimensions": 1024},
                }
            )
        )
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

        result = CliRunner().invoke(setup, ["--force", "--non-interactive", "--provider", "openai"])

        assert result.exit_code == 0, result.output
        loaded = Settings.load_from_yaml(isolated_settings / "settings.yaml")
        assert loaded.llm.chat_provider == "openai"
        assert loaded.search.vector_dimensions == 1024
        assert "2560" in result.output
        assert "rebuild-search" in result.output

    def test_a_rerun_that_changes_the_model_writes_its_dimensions(self) -> None:
        backend = Settings(
            setup_completed=True,
            embedding={
                "provider": "ollama",
                "model": "qwen3-embedding:0.6b",
                "is_configured": True,
            },
            search={"vector_dimensions": 1024},
        )
        state = _seed_wizard_state(backend)
        state.embedding.model = "qwen3-embedding:4b"

        assert _wizard_updates(state)["search"] == {"vector_dimensions": 2560}

    def test_a_rerun_with_an_unchanged_model_writes_no_dimensions(self) -> None:
        backend = Settings(
            setup_completed=True,
            embedding={
                "provider": "ollama",
                "model": "qwen3-embedding:4b",
                "is_configured": True,
            },
            search={"vector_dimensions": 1024},
        )

        assert "search" not in _wizard_updates(_seed_wizard_state(backend))

    def test_the_menu_default_is_the_registry_default(self) -> None:
        from chaoscypher_cli.commands.setup import _default_curated_choice
        from chaoscypher_core.embedding_registry import (
            CURATED_EMBEDDING_MODELS,
            get_default_model,
        )

        chosen = CURATED_EMBEDDING_MODELS[int(_default_curated_choice()) - 1]
        assert chosen is get_default_model()
