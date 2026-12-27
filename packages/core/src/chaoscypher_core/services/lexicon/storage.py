# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Lexicon Credential Storage - where the sign-in to a hub is kept.

- SettingsLexiconStorage: the ``lexicon`` section of settings.yaml, beside the
  other keys. The one place for the CLI, the web app and the worker.
- DictLexiconStorage: in memory, for tests and for library users who keep the
  token themselves.

Example:
    from chaoscypher_core.services.lexicon.storage import SettingsLexiconStorage

    creds = SettingsLexiconStorage().load_credentials()
    if creds and creds.is_authenticated:
        print(f"Logged in as {creds.username}")
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

import structlog

from chaoscypher_core.exceptions import ConfigError, ConflictError
from chaoscypher_core.services.lexicon.models import LexiconAuthConfig
from chaoscypher_core.settings import PathSettings, hub_address, same_hub


if TYPE_CHECKING:
    from chaoscypher_core.settings import LexiconSettings


logger = structlog.get_logger(__name__)


@runtime_checkable
class LexiconCredentialStorage(Protocol):
    """Protocol for lexicon credential storage.

    Defines the interface for storing and retrieving lexicon authentication
    credentials. Implementations can use files, databases, or in-memory
    storage depending on the use case.
    """

    def load_credentials(self) -> LexiconAuthConfig | None:
        """Load the credentials for the hub that ``get_lexicon_url`` names.

        Returns:
            LexiconAuthConfig if credentials exist, None otherwise.
        """
        ...

    def save_credentials(self, lexicon_url: str, auth: LexiconAuthConfig) -> None:
        """Save credentials.

        Args:
            lexicon_url: Lexicon URL these credentials are for.
            auth: Authentication configuration to save.
        """
        ...

    def expire_credentials(self, token: str) -> None:
        """Mark the stored token as expired, if it still is ``token``.

        Args:
            token: The token the hub refused.
        """
        ...

    def clear_credentials(self) -> None:
        """Clear stored credentials."""
        ...

    def get_lexicon_url(self) -> str:
        """Get configured lexicon URL.

        Returns:
            Lexicon URL (default if not configured).
        """
        ...


def _settings_path() -> Path:
    """The settings file of this installation."""
    paths = PathSettings()
    return Path(paths.data_dir) / paths.settings_filename


_last_read: tuple[Any, LexiconSettings] | None = None


def stored_lexicon_settings() -> LexiconSettings:
    """The ``lexicon`` settings as they are in the file now.

    Not from the settings a process loaded at its start: another process may have
    signed in or out since. A file that cannot be read leaves the loaded ones.

    The file and the environment are read again only when one of them changed. Reading
    checks every address in the file, which can wait for a name server: call it from a
    thread, not on an event loop.
    """
    global _last_read
    from chaoscypher_core.app_config import Settings, get_settings

    path = _settings_path()
    try:
        info = path.stat()
        file = (info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
    except OSError:
        file = None
    state = (path, file, dict(os.environ))
    last_read = _last_read
    if last_read is not None and last_read[0] == state:
        return last_read[1]
    try:
        lexicon = Settings.load_from_yaml(path).lexicon
    except ConfigError as exc:
        logger.warning("lexicon_settings_not_read", error=str(exc))
        return get_settings().lexicon
    _last_read = (state, lexicon)
    return lexicon


class SettingsLexiconStorage:
    """The hub sign-in in settings.yaml, for the CLI, the web app and the worker.

    The token is given out only for the hub it came from: a hand-edited file or a
    ``LEXICON_URL`` that names another hub makes it as good as absent.

    Example:
        storage = SettingsLexiconStorage()
        storage.save_credentials(
            "https://lexicon.example.com",
            LexiconAuthConfig(token="...", username="john"),
        )
    """

    def load_credentials(self) -> LexiconAuthConfig | None:
        """The stored credentials, if they are for the hub in the settings."""
        lexicon = stored_lexicon_settings()
        if not lexicon.token_is_for_this_hub:
            return None
        return LexiconAuthConfig(
            token=lexicon.token,
            refresh_token=lexicon.refresh_token,
            expires_at=lexicon.expires_at,
            username=lexicon.username,
            signed_in_hub=lexicon.signed_in_hub,
        )

    def save_credentials(self, lexicon_url: str, auth: LexiconAuthConfig) -> None:
        """Save credentials, and make their hub the one in the settings.

        The refresh value is left out: nothing uses it, so it is not kept on the disk.

        Args:
            lexicon_url: Lexicon URL these credentials are for.
            auth: Authentication configuration to save.
        """
        from chaoscypher_core.app_config import get_config_manager

        values: dict[str, Any] = {
            **auth.model_dump(),
            "refresh_token": None,
            "signed_in_hub": hub_address(lexicon_url),
        }
        if not same_hub(stored_lexicon_settings().url, lexicon_url):
            values["url"] = lexicon_url
        get_config_manager().save_hub_sign_in(values)

    def expire_credentials(self, token: str) -> None:
        """Mark the token in the file as expired, if it still is ``token``.

        A token from an environment variable is left alone: the mark would outlive it.
        """
        from chaoscypher_core.app_config import get_config_manager

        try:
            get_config_manager().save_hub_sign_in(
                {"expires_at": datetime.now(UTC).isoformat()}, only_for_token=token
            )
        except ConflictError as exc:  # The person still gets the hub's refusal.
            logger.warning("lexicon_refused_token_not_marked", error=str(exc))

    def clear_credentials(self) -> None:
        """Take the sign-in out of the settings. The hub's address stays."""
        from chaoscypher_core.app_config import get_config_manager

        get_config_manager().save_hub_sign_in(
            {
                "token": None,
                "refresh_token": None,
                "username": None,
                "expires_at": None,
                "signed_in_hub": None,
            }
        )

    def get_lexicon_url(self) -> str:
        """The hub address in the settings."""
        return stored_lexicon_settings().url


class DictLexiconStorage:
    """Dictionary-based credential storage.

    Stores credentials in memory using a dictionary, for tests and for library
    users who keep the token themselves. Nothing survives the object.

    Attributes:
        _data: Internal storage dictionary.

    Example:
        storage = DictLexiconStorage({"url": "https://lexicon.example.com", "token": "..."})
    """

    def __init__(
        self,
        initial_data: dict[str, Any] | None = None,
        *,
        on_save: Any | None = None,
    ) -> None:
        """Initialize dict credential storage.

        Args:
            initial_data: Initial credential data.
            on_save: Optional callback called when credentials are saved.
                     Signature: on_save(lexicon_url: str, auth: LexiconAuthConfig)
        """
        self._data: dict[str, Any] = dict(initial_data) if initial_data else {}
        self._on_save = on_save

    def load_credentials(self) -> LexiconAuthConfig | None:
        """Load credentials from internal dictionary.

        Returns:
            LexiconAuthConfig if token exists, None otherwise.
        """
        token = self._data.get("token")
        if not token:
            return None

        return LexiconAuthConfig(
            token=token,
            refresh_token=self._data.get("refresh_token"),
            expires_at=self._data.get("expires_at"),
            username=self._data.get("username"),
        )

    def save_credentials(self, lexicon_url: str, auth: LexiconAuthConfig) -> None:
        """Save credentials to internal dictionary.

        Args:
            lexicon_url: Lexicon URL these credentials are for.
            auth: Authentication configuration to save.
        """
        self._data["url"] = lexicon_url
        self._data["token"] = auth.token.get_secret_value() if auth.token else None
        self._data["refresh_token"] = (
            auth.refresh_token.get_secret_value() if auth.refresh_token else None
        )
        self._data["expires_at"] = auth.expires_at
        self._data["username"] = auth.username

        if self._on_save:
            self._on_save(lexicon_url, auth)

        logger.debug(
            "credentials_saved_to_dict",
            lexicon_url=lexicon_url,
            username=auth.username,
        )

    def expire_credentials(self, token: str) -> None:
        """Mark the token as expired, if it still is ``token``."""
        creds = self.load_credentials()
        if creds and creds.token and creds.token.get_secret_value() == token:
            self._data["expires_at"] = datetime.now(UTC).isoformat()

    def clear_credentials(self) -> None:
        """Clear credentials from dictionary."""
        self._data.pop("token", None)
        self._data.pop("refresh_token", None)
        self._data.pop("expires_at", None)
        self._data.pop("username", None)
        logger.debug("credentials_cleared_from_dict")

    def get_lexicon_url(self) -> str:
        """Get lexicon URL from dictionary or settings default.

        Returns:
            Lexicon URL from data, falling back to ``settings.lexicon.url``.
        """
        from chaoscypher_core.app_config import get_settings

        url: str = self._data.get("url", get_settings().lexicon.url)
        return url


__all__ = [
    "DictLexiconStorage",
    "LexiconCredentialStorage",
    "SettingsLexiconStorage",
    "stored_lexicon_settings",
]
