# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""ConfigManager: Handles reading and writing application settings.

Uses dynaconf-powered Settings with YAML persistence.
"""

import os
import re
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog
import yaml
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from chaoscypher_core.app_config import (
    DERIVED_LOCAL_AUTH_FIELDS,
    LocalAuthSettings,
    Settings,
    drops_shared_embedding_field,
    holds_unsent_preset_batch,
    invalid_settings,
    parse_settings_yaml,
    settings_lock,
    stored_settings,
    without_retired_keys,
)
from chaoscypher_core.app_config.stop_window import is_all_in_one
from chaoscypher_core.embedding_registry import refuse_too_many_dimensions
from chaoscypher_core.exceptions import ConfigError, ConflictError, ValidationError
from chaoscypher_core.settings import LexiconSettings, hub_address, same_hub
from chaoscypher_core.utils.filelock import locked_folder
from chaoscypher_core.utils.network_access import NetworkAccess
from chaoscypher_core.utils.secure_write import atomic_secret_write


logger = structlog.get_logger(__name__)

# The tempfile names of ``atomic_secret_write`` with the prefix used here.
_LEFTOVER = re.compile(r"\.settings_[a-z0-9_]{8}(\.yaml)?")
_LEFTOVER_AGE_SECONDS = 60


def _refuse_no_answer(current: Settings, requested: Settings) -> None:
    """Refuse to take back the answer who may reach the installation.

    "unanswered" marks an installation from before the question and is not a choice:
    before the setup is completed, such an installation lets everybody in.
    """
    now, wanted = current.security.network_access, requested.security.network_access
    if wanted is NetworkAccess.UNANSWERED and now is not wanted:
        msg = (
            "Who may reach this installation is answered already. Choose this_computer or "
            "home_network. If this page was open for long, load it again."
        )
        raise ValidationError(msg, field="security.network_access")


def _deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge overrides into base, returning a new dict.

    Nested dicts are merged key-by-key so that missing keys in overrides
    are preserved from base (e.g. a stripped secret field stays intact).
    Non-dict values in overrides replace base values outright.
    """
    merged = dict(base)
    for key, value in overrides.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _drop_null_entries(
    model: type[BaseModel], merged: dict[str, Any], updates: dict[str, Any]
) -> None:
    """Take the map entries that ``updates`` sets to null out of ``merged``, in place.

    Leaving an entry out keeps it, so null is how a save removes one. Only for the
    entries of a map-valued setting: null for the setting itself unsets it.
    """
    for name, value in updates.items():
        field = model.model_fields.get(name)
        if field is None or not isinstance(value, dict) or not isinstance(merged[name], dict):
            continue
        section = field.annotation
        if isinstance(section, type) and issubclass(section, BaseModel):
            _drop_null_entries(section, merged[name], value)
        else:
            removed = {key for key, item in value.items() if item is None}
            merged[name] = {k: item for k, item in merged[name].items() if k not in removed}


def _apply_changes(
    model: type[BaseModel],
    stored: dict[str, Any],
    updates: dict[str, Any],
    *,
    before: dict[str, Any],
    after: dict[str, Any],
    not_default: dict[str, Any],
) -> list[tuple[str, ...]]:
    """Put the values of ``updates`` that differ between ``before`` and ``after`` into ``stored``.

    Args:
        model: The settings model of this level.
        stored: This level of the settings file; changed in place.
        updates: This level of the save; only the names in it are looked at.
        before: The values in use before the save, as JSON.
        after: The validated values the save asks for, as JSON.
        not_default: The part of ``after`` that is not the default.

    Returns:
        The path of every changed value.

    Raises:
        ConfigError: The file has something else where a section belongs; the save
            would take it out.
    """
    changed: list[tuple[str, ...]] = []
    for name, value in updates.items():
        section = model.model_fields[name].annotation
        if isinstance(section, type) and issubclass(section, BaseModel):
            part = stored.get(name)
            if part is None:
                part = {}
            elif not isinstance(part, dict):
                msg = f"The settings file has no 'name: value' lines under '{name}'."
                raise ConfigError(msg)
            inner = _apply_changes(
                section,
                part,
                value if isinstance(value, dict) else after[name],
                before=before[name],
                after=after[name],
                not_default=not_default.get(name, {}),
            )
            changed += [(name, *path) for path in inner]
            if part:
                stored[name] = part
            else:
                stored.pop(name, None)
            continue
        old, new = before[name], after[name]
        if new == old:
            continue
        changed.append((name,))
        derived = model is LocalAuthSettings and name in DERIVED_LOCAL_AUTH_FIELDS
        if isinstance(new, dict) and isinstance(old, dict):
            # A map in the file replaces the default map, so it is stored whole, but
            # without the entries that only the environment adds.
            base = stored.get(name)
            if not isinstance(base, dict):
                base = model.model_fields[name].get_default(call_default_factory=True) or {}
            # A validator may rename entries (the server addresses of ``ollama_api_keys``).
            # Under its old name an entry would stay beside the one that replaces it.
            try:
                named = model(**{name: base}).model_dump(mode="json")[name]
            except PydanticValidationError, ValidationError:
                # Broken by hand since the file was loaded: the check before the write
                # names the setting, and never a value as this error may.
                named = base
            if named.keys() != base.keys():
                base = named
            stored[name] = {
                **{key: item for key, item in base.items() if key in new or key not in old},
                **{key: item for key, item in new.items() if key not in old or item != old[key]},
            }
        elif name in not_default or derived:
            stored[name] = new
        else:
            stored.pop(name, None)
    return changed


_SIGN_IN_FIELDS = ("token", "refresh_token", "username", "expires_at", "signed_in_hub")


def _sign_in_follows_the_hub(
    stored: dict[str, Any],
    updates: dict[str, Any],
    changed: list[tuple[str, ...]],
    before: dict[str, Any],
    after: dict[str, Any],
) -> None:
    """Keep the hub sign-in in the file whole, and with the hub it came from.

    A save with a new token replaces the whole sign-in and binds it to a hub. A save
    that empties the token, or changes the hub's address without a new token, drops the
    sign-in: also one the file got from another process after this one loaded it.

    Args:
        stored: The settings file with the changes of the save; changed in place.
        updates: The save.
        changed: The path of every value the save changed.
        before: The ``lexicon`` values before the save.
        after: The ``lexicon`` values the save asks for.
    """
    lexicon = stored.get("lexicon")
    if not isinstance(lexicon, dict):
        return
    asked = updates.get("lexicon")
    asked = asked if isinstance(asked, dict) else {}
    if asked.get("token"):
        for name in _SIGN_IN_FIELDS:
            if asked.get(name) is None:
                lexicon.pop(name, None)
        lexicon.setdefault("signed_in_hub", hub_address(after["url"]))
    elif ("lexicon", "token") in changed or (
        ("lexicon", "url") in changed and not same_hub(before["url"], after["url"])
    ):
        for name in _SIGN_IN_FIELDS:
            lexicon.pop(name, None)
    if not lexicon:
        del stored["lexicon"]


def _value_at(values: dict[str, Any], path: tuple[str, ...]) -> Any:
    """The value at ``path`` of a dumped settings object."""
    value: Any = values
    for name in path:
        value = value[name]
    return value


class ConfigManager:
    """Manages application configuration with YAML persistence."""

    def __init__(
        self,
        settings_path: str | None = None,
        default_settings_path: str | None = None,
    ):
        """Initialize config manager.

        Args:
            settings_path: Path to user settings file (defaults to PathSettings.data_dir / PathSettings.settings_filename)
            default_settings_path: Path to default settings template (defaults to PathSettings.default_settings_path)

        """
        from chaoscypher_core.app_config import PathSettings

        # Use centralized PathSettings for defaults
        path_defaults = PathSettings()

        # Use provided paths or fall back to centralized settings
        self.settings_path = (
            settings_path or f"{path_defaults.data_dir}/{path_defaults.settings_filename}"
        )
        self.default_settings_path = default_settings_path or path_defaults.default_settings_path
        self._settings: Settings | None = None

        # Ensure data directory exists
        os.makedirs(os.path.dirname(self.settings_path), exist_ok=True)

        # Initialize settings file if it doesn't exist
        if not os.path.exists(self.settings_path):
            self._create_default_settings()

        # Load settings
        self.load_settings()

    def _create_default_settings(self) -> None:
        """Copy default settings to user settings location."""
        try:
            if os.path.exists(self.default_settings_path):
                shutil.copy2(self.default_settings_path, self.settings_path)
                logger.info(
                    "settings_file_created_from_default",
                    settings_path=self.settings_path,
                )
            else:
                # Create minimal settings file. All values default from code
                # so users only need to add specific overrides.
                self._write_minimal_settings_file()
                logger.info("minimal_settings_file_created", settings_path=self.settings_path)

        except Exception as e:
            logger.exception(
                "default_settings_creation_failed",
                error_type=type(e).__name__,
                error_message=str(e),
            )
            raise

    def _write_minimal_settings_file(self) -> None:
        """Write a minimal settings file with only a comment header.

        All configuration values default from code (Pydantic models), so new
        installs start with an empty file.  Users add only the specific keys
        they want to override.  This prevents stale YAML values from silently
        hiding improved code defaults after upgrades.
        """
        header = (
            "# Chaos Cypher Settings\n"
            "#\n"
            "# All values default from code. Add only the keys you want to\n"
            "# override.  Example:\n"
            "#\n"
            "#   llm:\n"
            "#     chat_provider: openai\n"
            "#     openai_chat_model: gpt-4o\n"
            "#\n"
            "# See documentation for all available settings.\n"
            "custom_settings: {}\n"
        )
        with open(self.settings_path, "w", encoding="utf-8") as f:
            f.write(header)

    def _write_settings_to_file(self, settings_dict: dict[str, Any]) -> Settings:
        """Write settings dictionary to YAML file atomically and owner-only.

        The file can hold plaintext provider API keys, so it must be
        owner-only from the moment it exists: ``atomic_secret_write``
        creates the tempfile at 0600 via ``mkstemp`` — no umask window
        between the secrets landing on disk and a later ``chmod`` — and
        renames atomically, so concurrent readers (Cortex on the same
        data_dir, a second CLI invocation) never observe a torn or
        world-readable file.

        An unset embedding key is left out: the version before the per-provider
        keys refuses a file that names them, even with no value.

        Returns:
            The new file as a restart would load it. It is loaded before it takes the
            old one's place, so a file that cannot be loaded never does.
        """
        path = Path(self.settings_path)
        loaded: list[Settings] = []

        def check(written: Path) -> None:
            """Load the new file, then see to what only the old one holds."""
            try:
                loaded.append(Settings.load_from_yaml(written))
            except ConfigError as exc:
                msg = str(exc).replace(str(written), str(path))
                raise ConfigError(msg) from None
            self._keep_copy_of_a_dropped_key()

        try:
            embedding = settings_dict.get("embedding")
            if isinstance(embedding, dict):
                unset = {
                    k for k in ("openai_api_key", "gemini_api_key") if embedding.get(k) is None
                }
                kept = {k: v for k, v in embedding.items() if k not in unset}
                settings_dict = {**settings_dict, "embedding": kept}
                if not kept:
                    del settings_dict["embedding"]
            content = yaml.safe_dump(settings_dict, default_flow_style=False, sort_keys=False)
            atomic_secret_write(path, content, prefix=".settings_", check=check)
            logger.debug("settings_written_to_file", settings_path=self.settings_path)
            return loaded[0]

        except Exception as e:
            logger.exception(
                "settings_write_failed",
                error_type=type(e).__name__,
                error_message=str(e),
            )
            raise

    def _keep_copy_of_a_dropped_key(self) -> None:
        """Before the write that loses an old shared embedding key or endpoint, copy the file.

        The key was stored beside a provider that uses none, so nobody can say whose
        it is. The write takes it out of the file, so this happens once.
        """
        path = Path(self.settings_path)
        if not path.exists():
            return
        content = path.read_bytes()
        stored = parse_settings_yaml(content, path)
        sections = {str(k).lower(): v for k, v in stored.items()}
        if not drops_shared_embedding_field(sections.get("embedding")):
            return
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
        copy = path.with_name(f"{path.name}.before_embedding_keys_{stamp}")
        atomic_secret_write(copy, content, prefix=".settings_")
        logger.warning(
            "embedding_shared_setting_kept_in_copy",
            settings_path=self.settings_path,
            path=str(copy),
            note="set the key or address under its provider's own name, then delete the copy",
        )

    def load_settings(self) -> Settings:
        """Load settings from file using dynaconf-powered Settings."""
        try:
            # Use the new Settings.load_from_yaml() method
            self._settings = Settings.load_from_yaml(self.settings_path)
            logger.debug("settings_loaded_successfully")
            return self._settings

        except FileNotFoundError:
            logger.exception("settings_file_not_found", settings_path=self.settings_path)
            raise
        except Exception as e:
            logger.exception(
                "settings_load_failed",
                error_type=type(e).__name__,
                error_message=str(e),
            )
            raise

    def invalidate_cache(self) -> None:
        """Invalidate the cached settings, forcing a reload on next access."""
        self._settings = None

    def get_settings(self) -> Settings:
        """Get current settings (cached)."""
        if self._settings is None:
            self._settings = self.load_settings()
        return self._settings

    def update_settings(
        self, updates: dict[str, Any], *, may_take_answer_back: bool = False
    ) -> Settings:
        """Save the values in ``updates`` that differ from the current ones.

        Only those go into settings.yaml, read again for the purpose: what the
        environment sets is never written down, and what another process changed in
        the file meanwhile stays. A value put back to its default leaves the file,
        so a later release's default is not hidden. An entry of a map-valued setting
        (``llm.openai_default_headers``) is removed by setting it to None. A key that
        an upgrade retired is left out, as it is when the file is loaded.

        Args:
            updates: The new values, nested like the file.
            may_take_answer_back: Whether ``security.network_access`` may go from an
                answer to "unanswered". Only for a setup that saved the answer and then
                could not make the account: it would open the installation again.

        Returns:
            The settings as a restart would load them. A value the environment also
            sets is therefore the environment's: ``overridden_by_environment`` names it.

        Raises:
            ValidationError: A value in ``updates`` is not valid.
            ConflictError: The file, as somebody edited it, cannot be read. It is left
                as it is; the message names the line or the setting.
        """
        try:
            current = self.get_settings()
            updates, _ = without_retired_keys(updates)

            # Deep-merge updates so that stripped secret fields (removed by
            # strip_masked_values) are preserved from current settings rather
            # than falling back to Pydantic defaults.
            merged = _deep_merge(current.model_dump(), updates)
            _drop_null_entries(Settings, merged, updates)

            # A value worked out from the certificates or the data directory is
            # worked out again. The web page sends every setting back, so an
            # unchanged one in ``updates`` is no choice either; a different one is.
            local_auth = merged["local_auth"]
            for name, derived in current.derived_local_auth().items():
                if str(local_auth[name]) == str(derived):
                    del local_auth[name]
            requested = self._validated(merged)
            refuse_too_many_dimensions(current, requested)

            # Only a change of these times is refused: a file that was already like this
            # still loads, and its other settings can still be saved. Outside the
            # all-in-one container the services do not share one stop window.
            problem = requested.shutdown.stop_window_problem()
            if problem and is_all_in_one() and requested.shutdown != current.shutdown:
                raise ValidationError(problem, field="shutdown.docker_compose_grace_seconds")

            if not may_take_answer_back:
                _refuse_no_answer(current, requested)

            from chaoscypher_core.app_config import set_settings

            with settings_lock:
                with locked_folder(Path(self.settings_path).parent):
                    self._remove_leftovers()
                    new_settings = self._store_changes(updates, current, requested)

                # Update both this manager's instance cache AND the module-global
                # singleton + lru_cache so callers reading via the top-level
                # ``get_settings()`` (notably hot-reloading middleware like
                # ``NetworkAccessMiddleware``) see the change on the very next
                # request instead of holding stale policy until restart.
                self._settings = new_settings
                set_settings(new_settings)

            logger.info("settings_updated_successfully")
            return new_settings

        except ConfigError as e:
            logger.exception(
                "settings_update_failed",
                error_type=type(e).__name__,
                error_message=str(e),
            )
            msg = f"Nothing was saved. {e}"
            raise ConflictError(msg) from e
        except ValidationError as e:  # refused input, not a failure: no traceback
            logger.warning("settings_update_refused", error_message=str(e))
            raise
        except Exception as e:
            logger.exception(
                "settings_update_failed",
                error_type=type(e).__name__,
                error_message=str(e),
            )
            raise

    def save_hub_sign_in(
        self, values: dict[str, Any], *, only_for_token: str | None = None
    ) -> LexiconSettings:
        """Save values of the ``lexicon`` section that belong to a sign-in.

        Unlike ``update_settings`` this compares with the file, not with the settings
        this process loaded: the CLI and the web app sign in and out of the same file.
        Only the ``lexicon`` section of the settings in use is replaced.

        Args:
            values: The new values by field name; ``None`` removes one.
            only_for_token: Save only if this is the token in the file. One that comes
                from an environment variable is not.

        Returns:
            The ``lexicon`` settings as a restart would load them.

        Raises:
            ValidationError: A value is not valid.
            ConflictError: The settings file cannot be read. It is left as it is.
        """
        from chaoscypher_core.app_config import set_settings

        path = Path(self.settings_path)
        updates = {"lexicon": values}
        try:
            with settings_lock:
                with locked_folder(path.parent):
                    self._remove_leftovers()
                    current = Settings.load_from_yaml(path)
                    if only_for_token is not None and self._token_in_file() != only_for_token:
                        return current.lexicon
                    requested = self._validated(_deep_merge(current.model_dump(), updates))
                    lexicon = self._store_changes(updates, current, requested).lexicon
                self._settings = self.get_settings().model_copy(update={"lexicon": lexicon})
                set_settings(self._settings)
        except ConfigError as exc:
            msg = f"Nothing was saved. {exc}"
            raise ConflictError(msg) from exc
        logger.info("lexicon_sign_in_stored", signed_in=lexicon.token is not None)
        return lexicon

    def _answer_in_file(self) -> dict[str, Any]:
        """Who may reach the installation, with the names it answers to; empty if unanswered."""
        path = Path(self.settings_path)
        try:
            stored = stored_settings(parse_settings_yaml(path.read_bytes(), path))
        except FileNotFoundError:
            return {}
        except ConfigError:
            # A reset is the way out of a damaged file, so go by what was loaded before it.
            if self._settings is None:
                return {}
            stored = {"security": self._settings.security.model_dump(mode="json")}
        security = stored.get("security")
        if not isinstance(security, dict):
            return {}
        if security.get("network_access") in {None, NetworkAccess.UNANSWERED}:
            return {}
        return {
            key: security[key] for key in ("network_access", "allowed_hosts") if key in security
        }

    def _token_in_file(self) -> Any:
        """The hub token as the settings file has it, whatever the environment says."""
        path = Path(self.settings_path)
        if not path.exists():
            return None
        section = stored_settings(parse_settings_yaml(path.read_bytes(), path)).get("lexicon")
        return section.get("token") if isinstance(section, dict) else None

    def _remove_leftovers(self) -> None:
        """Remove what a save that was killed left behind: it holds every key of the file.

        Only old ones: where the folder cannot be locked, another save may be writing.
        """
        path = Path(self.settings_path)
        for entry in path.parent.iterdir():
            if not _LEFTOVER.fullmatch(entry.name):
                continue
            try:
                if time.time() - entry.lstat().st_mtime > _LEFTOVER_AGE_SECONDS:
                    entry.unlink()
                    logger.info("settings_leftover_removed", path=str(entry))
            except OSError as exc:
                logger.warning("settings_leftover_kept", path=str(entry), error=str(exc))

    @staticmethod
    def _validated(values: dict[str, Any]) -> Settings:
        """The settings these values make, or an error that names the wrong ones."""
        try:
            return Settings(**values)
        except PydanticValidationError as exc:
            problem = invalid_settings(exc)
        # Outside the ``except``: the first error quotes the values, keys among them.
        raise ValidationError(problem)

    def _store_changes(
        self, updates: dict[str, Any], current: Settings, requested: Settings
    ) -> Settings:
        """Write what ``requested`` changes against ``current``; the new file, loaded."""
        path = Path(self.settings_path)
        previous = path.read_bytes() if path.exists() else b""
        stored = stored_settings(parse_settings_yaml(previous, path))
        after = requested.model_dump(mode="json")
        # Validated from the same input as ``requested``: a default is not validated on
        # load, so one the validator rewrites ("~/...") would look like a change.
        before = Settings(**current.model_dump()).model_dump(mode="json")
        changed = _apply_changes(
            Settings,
            stored,
            updates,
            before=before,
            after=after,
            not_default=requested.model_dump(mode="json", exclude_defaults=True),
        )
        _sign_in_follows_the_hub(stored, updates, changed, before["lexicon"], after["lexicon"])
        preset_left_out = None
        if holds_unsent_preset_batch(stored.get("llm")):
            # Chosen in this save (an old one is out already). The file could not tell the two
            # apart, so the preset's name goes: with another batch size it is not that preset.
            preset_left_out = stored["llm"].pop("ollama_quick_preset")
        # Earlier versions stored the paths that follow the data directory at every save.
        kept = stored.get("local_auth") or {}
        for name, derived in current.derived_local_auth().items():
            if isinstance(derived, Path) and str(kept.get(name)) == str(derived):
                del kept[name]
        if not kept:
            stored.pop("local_auth", None)
        loaded = self._write_settings_to_file(stored)

        effective = loaded.model_dump(mode="json")
        name_is_gone = preset_left_out is not None and loaded.llm.ollama_quick_preset is None
        overridden = tuple(
            ".".join(key)
            for key in changed
            if _value_at(effective, key) != _value_at(after, key)
            and not (key == ("llm", "ollama_quick_preset") and name_is_gone)
        )
        if name_is_gone:
            loaded._preset_name_left_out = preset_left_out  # noqa: SLF001 - as below
            logger.info(
                "preset_name_left_out",
                preset=preset_left_out,
                ollama_num_batch=loaded.llm.ollama_num_batch,
                note="with this batch size it is not that preset",
            )
        if overridden:
            loaded._overridden = overridden  # noqa: SLF001 - set by the save, read-only for others
            logger.warning(
                "settings_change_overridden_by_environment",
                settings=overridden,
                note="saved, but an environment variable sets the value in use",
            )
        return loaded

    def reset_to_defaults(self) -> Settings:
        """Reset settings to default values, except who may reach the installation.

        Without its answer the installation would count as one from before the question,
        and other computers could reach it.
        """
        try:
            with locked_folder(Path(self.settings_path).parent):
                answer = self._answer_in_file()
                # Remove current settings
                if os.path.exists(self.settings_path):
                    os.remove(self.settings_path)

                # Recreate from defaults
                self._create_default_settings()
                if answer:
                    path = Path(self.settings_path)
                    stored = stored_settings(parse_settings_yaml(path.read_bytes(), path))
                    stored["security"] = {**(stored.get("security") or {}), **answer}
                    self._write_settings_to_file(stored)

            # Reload
            return self.load_settings()

        except Exception as e:
            logger.exception(
                "settings_reset_failed",
                error_type=type(e).__name__,
                error_message=str(e),
            )
            raise
