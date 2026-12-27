# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Settings for chaoscypher-engine.

Pure Pydantic settings (no dynaconf) - main app will construct these
from its own configuration and pass to engine services.

Engine needs only a subset of main app settings:
- Current database context
- LLM configuration (all providers)
- Batching settings
- Import/extraction settings
- Chunking settings
- Path settings (XDG-compliant)

**Intentional Duplication:** Some settings groups (LLM, batching, chunking, etc.)
appear in both this file and ``chaoscypher_core.app_config``. This is by design:
- This module: Pure Pydantic models, no dynaconf. Framework-agnostic.
- ``app_config``: Dynaconf-backed settings loaded from settings.yaml.
- Bridge: ``chaoscypher_core.app_config.engine_factory`` maps app_config → EngineSettings.
"""

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import platformdirs
import structlog
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from chaoscypher_core.constants import SOURCE_ROW_FILTERING_MODE
from chaoscypher_core.exceptions import ValidationError as SettingsValueError
from chaoscypher_core.media_types import default_upload_media_types
from chaoscypher_core.models import MCPMode
from chaoscypher_core.question_shapes import PRE_SHAPE_FIELDS, SHAPE_NAMES
from chaoscypher_core.utils.url_safety import (
    EMBEDDING_URL_SETTING,
    LEXICON_URL_SETTING,
    OLLAMA_URL_SETTING,
    OPENAI_URL_SETTING,
    why_not_allowed,
)


# LexiconSettings.url default — env-driven so operators can override
# without editing settings.yaml. Mirrors what models.py used to import
# from a top-level DEFAULT_LEXICON_URL constant; lifted here so the
# constant stays a single-purpose internal default.
PUBLIC_LEXICON_URL = "https://lexicon.chaoscypher.com"


def _default_lexicon_url() -> str:
    """Return the Lexicon URL from the LEXICON_URL env var (with a public hub default)."""
    return os.environ.get("LEXICON_URL", PUBLIC_LEXICON_URL)


_DEFAULT_LEXICON_API_PATH = "/api/v1"


def _default_lexicon_api_path() -> str:
    """Return the Lexicon API path from the LEXICON_API_PATH env var (default /api/v1)."""
    return os.environ.get("LEXICON_API_PATH", _DEFAULT_LEXICON_API_PATH)


def hub_address(url: str) -> str | None:
    """The hub a URL leads to: scheme, host, port and path, without the API path.

    Two spellings of one address give the same text. A user name or password in the
    URL is left out.

    Returns:
        The address, or None for a text that is no plain http(s) address.
    """
    if "\\" in url or any(char.isspace() or not char.isprintable() for char in url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    if port is not None and port != {"http": 80, "https": 443}[parts.scheme]:
        host = f"{host}:{port}"
    path = parts.path.rstrip("/")
    for api_path in (_default_lexicon_api_path(), _DEFAULT_LEXICON_API_PATH):
        path = path.removesuffix(f"/{api_path.strip('/')}")
    return f"{parts.scheme}://{host}{path}"


def same_hub(one: str | None, other: str | None) -> bool:
    """Whether both URLs lead to the same hub; an address nobody can read never does."""
    if not one or not other:
        return False
    address = hub_address(one)
    return address is not None and address == hub_address(other)


# LexiconSettings.timeout default — env-driven so operators can override the
# request timeout without editing settings.yaml. This is where the CLI's
# former CLIConfig._apply_env_overrides hook for CHAOSCYPHER_LEXICON_TIMEOUT
# now lives, making the engine config the single source of truth. A garbage
# value falls back to the package default rather than crashing at import.
_DEFAULT_LEXICON_TIMEOUT = 30


def _default_lexicon_timeout() -> int:
    """Return the Lexicon request timeout from CHAOSCYPHER_LEXICON_TIMEOUT (default 30)."""
    raw = os.environ.get("CHAOSCYPHER_LEXICON_TIMEOUT")
    if raw is None:
        return _DEFAULT_LEXICON_TIMEOUT
    try:
        return int(raw)
    except ValueError:
        return _DEFAULT_LEXICON_TIMEOUT


# ============================================================================
# Path Settings (XDG Base Directory Specification)
# ============================================================================


# System paths that are almost certainly a mistake as CHAOSCYPHER_DATA_DIR.
# Advisory only -- the validator warns but does not raise.
_SUSPICIOUS_DATA_DIR_ROOTS: tuple[str, ...] = (
    "/etc",
    "/root",
    "/boot",
    "/sys",
    "/proc",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/dev",
    "C:\\Windows",
    "C:\\Program Files",
    "C:\\Program Files (x86)",
)


class PathSettings(BaseModel):
    r"""Cross-platform path configuration following XDG Base Directory specification.

    Provides sensible defaults for data, config, and cache directories that work
    across Linux, macOS, and Windows:

    - Linux/Mac: ~/.local/share/chaoscypher/, ~/.config/chaoscypher/, ~/.cache/chaoscypher/
    - Windows: %LOCALAPPDATA%\\chaoscypher\\, %APPDATA%\\chaoscypher\\, %LOCALAPPDATA%\\chaoscypher\\cache\\

    Environment variables can override defaults:
    - CHAOSCYPHER_DATA_DIR: Override data directory
    - CHAOSCYPHER_CONFIG_DIR: Override config directory
    - CHAOSCYPHER_CACHE_DIR: Override cache directory

    Example:
        # Use XDG defaults
        paths = PathSettings()
        print(paths.data_dir)  # ~/.local/share/chaoscypher on Linux

        # Override with environment variable
        os.environ["CHAOSCYPHER_DATA_DIR"] = "/custom/path"
        paths = PathSettings()
        print(paths.data_dir)  # /custom/path

    """

    data_dir: str = Field(
        default_factory=lambda: os.getenv(
            "CHAOSCYPHER_DATA_DIR", platformdirs.user_data_dir("chaoscypher", appauthor=False)
        ),
        description="Data directory (databases, graphs, search indices)",
    )

    config_dir: str = Field(
        default_factory=lambda: os.getenv(
            "CHAOSCYPHER_CONFIG_DIR", platformdirs.user_config_dir("chaoscypher", appauthor=False)
        ),
        description="Configuration directory (settings, user config)",
    )

    cache_dir: str = Field(
        default_factory=lambda: os.getenv(
            "CHAOSCYPHER_CACHE_DIR",
            platformdirs.user_cache_dir("chaoscypher", appauthor=False),
        ),
        description="Cache directory (downloaded packages, temp files)",
    )

    # Subdirectory names (relative to data_dir)
    databases_subdir: str = Field(default="databases", description="Databases subdirectory name")
    graphs_subdir: str = Field(default="graphs", description="Graph data subdirectory")
    imports_subdir: str = Field(default="imports", description="Subdirectory for imported files")
    logs_subdir: str = Field(default="logs", description="Service logs subdirectory")

    # File names
    app_db_filename: str = Field(default="app.db", description="SQLite database filename")
    settings_filename: str = Field(default="settings.yaml", description="User settings filename")
    workers_config_filename: str = Field(
        default="workers.yaml", description="Worker config filename"
    )

    # Deployment-specific paths (overridden by env vars in Docker)
    default_settings_path: str = Field(
        default_factory=lambda: os.getenv(
            "CHAOSCYPHER_DEFAULT_SETTINGS_PATH", "/app/backend/default_settings.yaml"
        ),
        description="Default settings template path",
    )
    static_dir: str = Field(
        default_factory=lambda: os.getenv("CHAOSCYPHER_STATIC_DIR", "/app/backend/static"),
        description="Static files directory for SPA serving",
    )

    max_filename_length: int = Field(
        default=80,
        ge=8,
        le=255,
        description="Max chars for sanitized filenames (used by mcp/server.py).",
    )

    @field_validator("data_dir", "config_dir", "cache_dir")
    @classmethod
    def ensure_absolute_path(cls, v: str) -> str:
        """Ensure paths are absolute."""
        path = Path(v).expanduser().resolve()
        return str(path)

    @model_validator(mode="after")
    def _warn_suspicious_data_dir(self) -> PathSettings:
        """Warn if data_dir resolves under a system-sensitive root.

        This is advisory: running Chaos Cypher with
        ``CHAOSCYPHER_DATA_DIR=/etc`` is almost always a misconfiguration,
        but we don't raise because there exist unusual container layouts
        where unusual roots are intentional.
        """
        resolved = Path(self.data_dir).resolve()
        resolved_str = str(resolved)
        for root in _SUSPICIOUS_DATA_DIR_ROOTS:
            try:
                norm_root = str(Path(root).resolve())
            except OSError:
                continue
            try:
                resolved.relative_to(norm_root)
            except ValueError:
                continue
            structlog.get_logger(__name__).warning(
                "path_settings_suspicious_data_dir",
                data_dir=resolved_str,
                matched_root=norm_root,
                hint="CHAOSCYPHER_DATA_DIR resolves under a system path; "
                "user plugin files there would execute with the service's "
                "privileges. See plugins/TRUST_BOUNDARY.md.",
            )
            break
        return self

    @property
    def mcp_dir(self) -> Path:
        """Sandboxed root for files ingested via MCP add_document.

        Lives inside data_dir but is explicitly separated from operator
        data and deployment secrets — a prompt-injected LLM call cannot
        escape this directory to read anything under /data/secrets/ or
        /data/credentials.json.
        """
        return Path(self.data_dir) / "mcp"

    @property
    def packages_dir(self) -> Path:
        """Directory for cached package downloads."""
        return Path(self.cache_dir) / "packages"

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


# ============================================================================
# Lexicon Settings (Package Registry)
# ============================================================================


def check_server_address(url: str, setting: str) -> str:
    """The address of a server a setting names, for a field validator.

    The error is pydantic's own kind, whose message reaches the person who saves: the
    sentence shows no more of the address than its host and port.

    Args:
        url: The address as typed.
        setting: What to set instead, for the message (``OLLAMA_URL_SETTING``).

    Raises:
        PydanticCustomError: It leads to a blocked address, or is no http(s) address.
    """
    if reason := why_not_allowed(url, setting):
        raise PydanticCustomError("address_not_allowed", "{reason}", {"reason": reason})
    return url


def _is_the_default(url: str, default: str) -> bool:
    """Whether ``url`` is the environment's default, which is accepted wherever it leads.

    Settings are made, copied and compared with their defaults all the time, also where
    another server is configured: a default that leads to a blocked address here (rootless
    Podman gives ``host.docker.internal`` a link-local one) must not fail that. Nothing
    connects to it all the same: ``utils/checked_http.py`` checks at every request.
    """
    return url.rstrip("/") == default.rstrip("/")


class LexiconSettings(BaseModel):
    """Lexicon package registry connection settings.

    Configures the connection to the Chaos Cypher Lexicon for
    downloading, uploading, and searching packages. Used by both
    Cortex (server-side auth) and CLI (client-side requests).

    Environment variables:
        LEXICON_URL: Override Lexicon URL
        LEXICON_API_PATH: Override API path suffix
        CHAOSCYPHER_LEXICON_TIMEOUT: Override request timeout
    """

    url: str = Field(
        default_factory=_default_lexicon_url,
        description="Lexicon server base URL (without API path)",
    )

    @field_validator("url")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        """Reject Lexicon URLs that target cloud-metadata endpoints.

        Not the environment's own (:func:`_is_the_default`).
        """
        if _is_the_default(v, _default_lexicon_url()):
            return v
        return check_server_address(v, LEXICON_URL_SETTING)

    api_path: str = Field(
        default_factory=_default_lexicon_api_path,
        description="Lexicon API path suffix",
    )
    timeout: int = Field(
        default_factory=_default_lexicon_timeout,
        ge=5,
        le=300,
        description="HTTP request timeout in seconds (env: CHAOSCYPHER_LEXICON_TIMEOUT)",
    )
    upload_timeout: int = Field(
        default=300,
        ge=30,
        le=600,
        description="HTTP timeout for package uploads in seconds",
    )
    max_retries: int = Field(
        default=4,
        ge=0,
        le=10,
        description="Maximum retry attempts for failed requests",
    )
    retry_backoff: list[float] = Field(
        default=[2.0, 4.0, 8.0, 16.0],
        description="Exponential backoff delays in seconds for retries",
    )
    # token / refresh_token use SecretStr so they redact in repr() and
    # logs. A field_serializer round-trips the plaintext to disk so the
    # settings.yaml read-write cycle continues to work.
    #
    # These five are one sign-in, written together by ``save_hub_sign_in``. The
    # name of the hub field must not contain "token": it would be masked as one.
    token: SecretStr | None = Field(
        default=None,
        description="JWT access token (populated after auth)",
    )
    refresh_token: SecretStr | None = Field(
        default=None,
        description="JWT refresh token (populated after auth)",
    )
    username: str | None = Field(
        default=None,
        description="Authenticated username (populated after auth)",
    )
    expires_at: str | None = Field(
        default=None,
        description="When the token expires (ISO 8601, populated after auth)",
    )
    signed_in_hub: str | None = Field(
        default=None,
        description="Hub the token came from; it is sent to no other (populated after auth)",
    )

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    @property
    def token_is_for_this_hub(self) -> bool:
        """Whether there is a token, and it came from the hub that ``url`` leads to."""
        return bool(self.token and self.token.get_secret_value()) and same_hub(
            self.signed_in_hub, self.url
        )

    @field_serializer("token", "refresh_token", when_used="always")
    def _serialize_secret(self, v: SecretStr | None) -> str | None:
        """Unwrap SecretStr to its raw value (or None) for persistence."""
        return v.get_secret_value() if v is not None else None

    @property
    def api_url(self) -> str:
        """Get the full Lexicon API URL (base URL + API path)."""
        base = self.url.rstrip("/")
        path = self.api_path if self.api_path.startswith("/") else f"/{self.api_path}"
        return f"{base}{path}"


# ============================================================================
# LLM Settings (Extracted from main app)
# ============================================================================


class OllamaInstance(BaseModel):
    """Configuration for a single Ollama instance.

    Allows distributing LLM workload across multiple Ollama servers.
    All instances share the same model configuration from global settings.
    """

    # An address may hold a password.
    model_config = ConfigDict(hide_input_in_errors=True)

    id: str = Field(description="Unique identifier for this instance")
    name: str = Field(description="Display name (e.g., 'GPU Server 1')")
    base_url: str = Field(description="Ollama server URL (e.g., 'http://192.168.1.10:11434')")
    enabled: bool = Field(default=True, description="Whether this instance is active")
    healthy: bool = Field(default=True, description="Health status (auto-updated)")
    last_health_check: str | None = Field(
        default=None, description="ISO timestamp of last health check"
    )
    last_error: str | None = Field(default=None, description="Last error message if unhealthy")

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, v: str) -> str:
        """Reject base URLs that target cloud-metadata endpoints.

        Permissive policy: loopback/private IPs stay allowed so local
        Ollama on host.docker.internal / 127.0.0.1 / LAN continues to
        work. Cloud-metadata IPs and non-http schemes are rejected,
        except in the environment's own default (:func:`_is_the_default`).
        """
        if _is_the_default(v, _default_ollama_base_url()):
            return v
        return check_server_address(v, OLLAMA_URL_SETTING)


def _default_ollama_base_url() -> str:
    """Return the default Ollama base URL for first-boot settings.

    Defaults to localhost so bare-metal installs (pip/CLI users running
    Ollama on the same host) work out of the box. Docker images export
    ``CHAOSCYPHER_OLLAMA_URL=http://host.docker.internal:11434`` to reach
    the host's Ollama from inside the container instead.

    Only consulted when no persisted settings.yaml provides a value
    (first boot); an existing settings.yaml keeps whatever URL it stores.
    """
    return os.environ.get("CHAOSCYPHER_OLLAMA_URL", "http://localhost:11434")


# RFC 9110 field-name: a non-empty token (no spaces, colons, CR or LF).
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
# The client sets these from the API key; a configured override would break auth.
_RESERVED_HEADER_NAMES = frozenset({"authorization"})


def _parse_map(value: object, *, setting: str, of: str, example: str) -> Mapping[Any, Any]:
    """A setting that is a map, or a JSON object as text (from an environment variable).

    Raises:
        SettingsValueError: It is neither. The message does not repeat the value: it may
            hold a secret.
    """
    if value is None:
        return {}
    if isinstance(value, str):
        if not value.strip():
            return {}
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            msg = (
                f"{setting} must be a JSON object of {of}, for example {example}; "
                "the text given is not valid JSON."
            )
            raise SettingsValueError(msg, field=setting) from None
    if not isinstance(value, Mapping):
        msg = f"{setting} must be a map of {of}, not {type(value).__name__}."
        raise SettingsValueError(msg, field=setting)
    return value


def check_server_keys(value: object, *, setting: str) -> dict[str, str]:
    """Parse and check a map of server addresses to API keys.

    Each entry is named by :func:`~chaoscypher_core.utils.ollama_auth.server_address`, so
    another spelling of a saved address replaces its key (the last one counts). An empty
    value stays as an empty entry: that is how a save takes a key out. As in
    :func:`check_default_headers`, no message repeats a value, nor the name of an entry
    that is no address: that may be the key, put in the wrong place.
    """
    from chaoscypher_core.utils.ollama_auth import server_address

    given = _parse_map(
        value,
        setting=setting,
        of="server addresses to API keys",
        example='{"https://ollama.example.com": "your-key"}',
    )
    keys: dict[str, str] = {}
    for address, raw in given.items():
        try:
            server = server_address(str(address))
        except ValueError:
            msg = f"{setting} has an entry whose name is not an http:// or https:// address."
            raise SettingsValueError(msg, field=setting) from None
        if "@" in address:
            msg = f"{setting} has an address with a name or password in it. Leave that out."
            raise SettingsValueError(msg, field=setting)
        text = raw.get_secret_value() if isinstance(raw, SecretStr) else raw
        if text is None:
            text = ""
        if not isinstance(text, str) or not text.isascii() or not text.isprintable():
            msg = f"{setting}: the key of {address} must be plain text without line breaks."
            raise SettingsValueError(msg, field=setting)
        keys[server] = text
    return keys


def check_default_headers(value: object, *, setting: str) -> dict[str, str]:
    """Parse and check a map of extra HTTP header names to values.

    Accepts a mapping (settings.yaml, Python) or a JSON object string (an
    environment variable, which dynaconf hands over as text). Names must be
    HTTP tokens, values text without CR, LF or NUL, so a setting cannot
    inject a header line; ``Authorization`` is refused because the client
    sends it from the API key.

    Errors raise :class:`chaoscypher_core.exceptions.ValidationError`
    rather than ``ValueError`` on purpose: pydantic would wrap a
    ``ValueError`` in an error whose text repeats the whole input, and a
    header value may be a token. These messages name the header, never its
    value.
    """
    given = _parse_map(
        value, setting=setting, of="header names to values", example='{"X-Example-Route": "local"}'
    )
    headers: dict[str, str] = {}
    for name, raw in given.items():
        if not isinstance(name, str) or not _HEADER_NAME_RE.fullmatch(name):
            msg = (
                f"{setting} has an invalid header name {name!r}: a name must be "
                "letters, digits or !#$%&'*+-.^_`|~, with no spaces, colons or line breaks."
            )
            raise SettingsValueError(msg, field=setting)
        if name.lower() in _RESERVED_HEADER_NAMES:
            msg = (
                f"{setting} cannot set {name!r}: the client sends it from the API key, "
                "so setting it here would break sign-in. Put the key in llm.openai_api_key."
            )
            raise SettingsValueError(msg, field=setting)
        text = raw.get_secret_value() if isinstance(raw, SecretStr) else raw
        if not isinstance(text, str):
            msg = (
                f"{setting} header {name!r} must have a text value; "
                "quote it in settings.yaml if it looks like a number."
            )
            raise SettingsValueError(msg, field=setting)
        if any(ch in text for ch in "\r\n\0"):
            msg = f"{setting} header {name!r} has a line break or NUL in its value."
            raise SettingsValueError(msg, field=setting)
        headers[name] = text
    return headers


class LLMSettings(BaseModel):
    """LLM provider configuration.

    Engine needs all LLM settings to support multiple providers.
    """

    # Provider selection
    chat_provider: str = Field(
        default_factory=lambda: os.environ.get("CHAOSCYPHER_LLM_PROVIDER", "ollama"),
        description="Chat provider: ollama | openai | anthropic | gemini",
    )

    # Ollama instances. There is always at least one — the default factory
    # seeds a single "default" instance pointed at localhost (or at
    # CHAOSCYPHER_OLLAMA_URL, which the Docker images set to the Docker
    # host). Multi-GPU users can add more in the settings UI to enable
    # load balancing.
    ollama_instances: list[OllamaInstance] = Field(
        default_factory=lambda: [
            OllamaInstance(
                id="default",
                name="Default",
                base_url=_default_ollama_base_url(),
            )
        ],
        description=(
            "Ollama instances available for chat/embedding/extraction. The list "
            "must contain at least one entry; the default seeds one pointed at "
            "http://localhost:11434, overridable via the CHAOSCYPHER_OLLAMA_URL "
            "environment variable (the Docker images set it to the Docker host)."
        ),
    )
    ollama_api_keys: dict[str, SecretStr] = Field(
        default_factory=dict,
        description=(
            "API keys of Ollama servers that ask for one, by the server's address, e.g. "
            '{"https://ollama.example.com": "your-key"}. A key is sent to that server only '
            "(scheme, host and port), and never over http:// to a host on the internet. "
            "Values are treated as secrets. From the environment, give a JSON object in "
            "CHAOSCYPHER_LLM__OLLAMA_API_KEYS."
        ),
    )
    ollama_load_balancing: str = Field(
        default="round_robin",
        description="Load balancing strategy: round_robin, least_loaded, or random",
    )

    ollama_chat_model: str = Field(default="qwen3:30b-instruct", description="Ollama chat model")
    ollama_extraction_model: str | None = Field(
        default=None, description="Ollama extraction model (falls back to chat model if not set)"
    )
    ollama_vision_model: str | None = Field(
        default=None, description="Ollama vision model (None = vision disabled)"
    )
    ollama_num_batch: int = Field(
        default=512,
        description=(
            "Batch size (num_batch) every Ollama chat and extraction request asks for. Our "
            "model tests ask for 512; a model can answer differently at another size. "
            "Null or 0 means the default."
        ),
    )
    ollama_num_ctx: int | None = Field(default=32768, description="Ollama context size")
    ollama_num_parallel: int | None = Field(default=None, description="Ollama parallel requests")
    ollama_num_thread: int | None = Field(default=None, description="Ollama thread count")

    # Ollama configuration mode
    ollama_config_mode: str = Field(
        default="quick",
        description="Ollama configuration mode: quick (preset-based) | advanced (full control)",
    )
    ollama_quick_preset: str | None = Field(
        default=None, description="Selected VRAM preset ID for Quick mode"
    )

    # OpenAI configuration
    openai_api_key: SecretStr | None = Field(
        default_factory=lambda: SecretStr(v) if (v := os.environ.get("OPENAI_API_KEY")) else None,
        description="OpenAI API key",
    )
    openai_base_url: str = Field(
        default="https://api.openai.com/v1", description="OpenAI API base URL"
    )
    openai_chat_model: str = Field(default="gpt-4.1", description="OpenAI chat model")
    openai_extraction_model: str | None = Field(
        default=None, description="OpenAI extraction model (falls back to chat model if not set)"
    )
    openai_vision_model: str | None = Field(
        default=None, description="OpenAI vision model (None = vision disabled)"
    )
    openai_context_window: int | None = Field(
        default=1047576, description="OpenAI context window in tokens"
    )
    openai_max_output_tokens: int | None = Field(
        default=32768, description="OpenAI max output tokens"
    )
    openai_default_headers: dict[str, SecretStr] = Field(
        default_factory=dict,
        description=(
            "Extra HTTP headers sent with every OpenAI chat request, e.g. a routing "
            "header a local proxy reads. Values are treated as secrets (masked in "
            "settings dumps, never logged). Empty sends none. From the environment, "
            "give a JSON object: "
            'CHAOSCYPHER_LLM__OPENAI_DEFAULT_HEADERS=\'{"X-Example-Route": "local"}\''
        ),
    )

    # Anthropic configuration
    anthropic_api_key: SecretStr | None = Field(
        default_factory=lambda: (
            SecretStr(v) if (v := os.environ.get("ANTHROPIC_API_KEY")) else None
        ),
        description="Anthropic API key",
    )
    anthropic_chat_model: str = Field(
        default="claude-sonnet-4-5", description="Anthropic chat model"
    )
    anthropic_extraction_model: str | None = Field(
        default=None, description="Anthropic extraction model (falls back to chat model if not set)"
    )
    anthropic_vision_model: str | None = Field(
        default=None, description="Anthropic vision model (None = vision disabled)"
    )
    anthropic_context_window: int | None = Field(
        default=200000, description="Anthropic context window in tokens"
    )
    anthropic_max_output_tokens: int | None = Field(
        default=64000, description="Anthropic max output tokens"
    )

    # Gemini configuration
    gemini_api_key: SecretStr | None = Field(
        default_factory=lambda: SecretStr(v) if (v := os.environ.get("GEMINI_API_KEY")) else None,
        description="Gemini API key",
    )
    gemini_chat_model: str = Field(default="gemini-2.5-pro", description="Gemini chat model")
    gemini_extraction_model: str | None = Field(
        default=None, description="Gemini extraction model (falls back to chat model if not set)"
    )
    gemini_vision_model: str | None = Field(
        default=None, description="Gemini vision model (None = vision disabled)"
    )
    gemini_context_window: int | None = Field(
        default=1048576, description="Gemini context window in tokens"
    )
    gemini_max_output_tokens: int | None = Field(
        default=65536, description="Gemini max output tokens"
    )

    # Vision-specific output-token caps. Per-provider (matches the
    # existing <provider>_max_output_tokens convention) so a deployment
    # mixing providers can tune per-backend. Default 8192 covers ~95%
    # of pages comfortably and stops the 65,536-token runaway observed
    # on qwen3-vl:30b. Truncated pages (finish_reason='length') get
    # accepted with content + VISION_PAGES_TRUNCATED counter in v1;
    # v2 region-split is gated on vision_split_on_truncation below.
    ollama_vision_max_output_tokens: int | None = Field(
        default=8192,
        description=(
            "Per-call output token cap for Ollama vision model. "
            "None = unbounded (not recommended; runaway risk)."
        ),
    )
    openai_vision_max_output_tokens: int | None = Field(
        default=8192,
        description="Per-call output token cap for OpenAI vision model.",
    )
    anthropic_vision_max_output_tokens: int | None = Field(
        default=8192,
        description="Per-call output token cap for Anthropic vision model.",
    )
    gemini_vision_max_output_tokens: int | None = Field(
        default=8192,
        description="Per-call output token cap for Gemini vision model.",
    )
    vision_split_on_truncation: bool = Field(
        default=False,
        description=(
            "v2 hook: split truncated pages top/bottom and re-describe "
            "each half. Off in v1 — truncated pages are accepted and "
            "counted via the VISION_PAGES_TRUNCATED quality counter."
        ),
    )
    vision_image_dpi: int = Field(
        default=150,
        ge=72,
        le=300,
        description=(
            "DPI for rendering PDF pages to PNG before vision processing. "
            "Same value drives both the bytes sent to the vision LLM and "
            "the PNG persisted under "
            "``{data_dir}/databases/<db>/images/<source_id>/page_{N}.png`` "
            "for UI previews. 72 = screen DPI (smaller files, less detail); "
            "150 = balanced default; 300 = print DPI (sharpest, ~4x disk)."
        ),
    )
    vision_max_render_pixels: int = Field(
        default=25_000_000,
        ge=1_000_000,
        description=(
            "Upper bound on the pixel count of one rendered PDF page. The "
            "bitmap size is MediaBox x (dpi/72)^2, and the MediaBox comes "
            "from the uploaded file — a few-hundred-byte PDF declaring a "
            "10000x10000 pt page would otherwise allocate gigabytes. Pages "
            "whose render at ``vision_image_dpi`` would exceed this are "
            "rendered at the largest scale that fits instead. 25 MP covers "
            "A3 at 300 DPI and A0 at 125 DPI."
        ),
    )

    # LLM behavior
    ai_max_tokens: int = Field(default=65536, description="Maximum tokens per response")
    ai_context_window: int = Field(
        default=8192,
        ge=8192,
        description=(
            "Context window (tokens) used for prompt budgeting by chat and "
            "extraction. One of THREE related knobs: this one drives budget "
            "math; ollama_num_ctx is the value actually sent to the Ollama "
            "API (keep them equal for Ollama — the VRAM presets do); the "
            "per-provider *_context_window fields describe cloud model "
            "limits. Minimum 8192 (16GB VRAM)."
        ),
    )
    # Decoding is pinned by default (2026-10-06): the same document gives the same
    # graph and the same question the same grounded answer, which is what makes
    # extraction reproducible and auditable, and what the response and embedding
    # caches key on. Raise ai_temperature for variety in chat; extraction has no
    # reason to sample. Before 2026-10-06 the defaults were 0.3 / 0.1 / no seed.
    ai_temperature: float = Field(
        default=0.0,
        ge=0.0,
        le=2.0,
        description=(
            "LLM temperature for chat interactions. 0 (the default) gives the same "
            "grounded answer to the same question; raise it for variety."
        ),
    )
    extraction_temperature: float = Field(
        default=0.0,
        ge=0.0,
        le=2.0,
        description=(
            "LLM temperature for extraction and structured output. 0 (the default): the "
            "same document always extracts to the same graph."
        ),
    )
    seed: int | None = Field(
        default=42,
        description=(
            "Sampling seed for LLM calls, sent with every request so identical runs "
            "repeat (42 by default). None lets the provider pick one per request, so "
            "output varies between identical runs. Only Ollama honours a seed today; "
            "hosted providers ignore it."
        ),
    )

    # Extraction-specific limits
    extraction_max_tokens: int = Field(
        default=32768,
        gt=0,
        description="Maximum output tokens for extraction LLM calls",
    )

    # Extraction examples
    extraction_examples_enabled: bool = Field(
        default=True,
        description="Enable domain-specific extraction examples in prompts",
    )
    extraction_examples_max_chars: int = Field(
        default=800,
        ge=100,
        description="Maximum characters for formatted domain examples",
    )
    thinking_for_chat: bool = Field(default=True, description="Use thinking for chat operations")
    thinking_for_tools: bool = Field(
        default=False, description="Use thinking for tool call operations"
    )
    thinking_for_extraction: bool = Field(
        default=False, description="Use thinking for entity extraction"
    )
    # Streaming
    stream_chunk_timeout: float = Field(
        default=120.0, ge=1.0, description="Max seconds between streaming chunks before aborting"
    )
    llm_request_timeout: float = Field(
        default=300.0,
        ge=1.0,
        description=(
            "Bounded per-request timeout (seconds) for LangChain LLM providers. "
            "Protects non-queued callers (chat_sync, direct provider calls) from "
            "hanging indefinitely on an upstream network stall."
        ),
    )
    client_max_retries: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Retries the cloud LLM client (OpenAI, Anthropic, Gemini) makes inside one call. "
            "None keeps the library's default; the import-time summary uses 0 (one try)."
        ),
    )

    # Health check
    ollama_health_check_timeout: float = Field(
        default=5.0, ge=0.1, description="Ollama health check timeout in seconds"
    )
    ollama_unhealthy_recheck_seconds: float = Field(
        default=30.0,
        ge=1.0,
        description=(
            "How long an Ollama instance that failed is left out of the pool before it is asked "
            "again (seconds). The next request after that starts the check and does not wait for it"
        ),
    )
    ollama_recovery_delay: float = Field(
        default=0.2,
        ge=0.0,
        description="Delay (seconds) after an Ollama reasoning-mode failure before retrying without reasoning",
    )

    # Queue settings
    enable_llm_queueing: bool = Field(default=True, description="Enable LLM request queueing")
    llm_max_retries: int = Field(default=3, ge=0, description="Max retries for LLM operations")
    llm_max_concurrent: int = Field(default=1, ge=1, description="Max concurrent LLM requests")
    llm_reserved_interactive: int = Field(
        default=0, ge=0, description="Reserved slots for interactive requests"
    )
    llm_enable_priority: bool = Field(default=True, description="Enable priority queueing")

    # Cost tracking
    enable_token_cost_tracking: bool = Field(default=True, description="Track token costs")
    token_cost_input_per_million: float = Field(
        default=5.0, ge=0.0, description="Input token cost per million"
    )
    token_cost_output_per_million: float = Field(
        default=15.0, ge=0.0, description="Output token cost per million"
    )

    # Spend caps (2026-05-19): bound LLM token spend per source and per day.
    # Checked at the provider boundary (chunk_extraction_service.py, the chat
    # handler, and the CLI extraction path) — when exceeded, the next LLM call
    # raises LLMSpendCapExceededError (permanent, no queue retry) so a
    # pathological source can't rack up thousands of dollars overnight. Both
    # caps disabled by default (None) — operators opt in via settings.yaml.
    # Per-source tracking is in-memory; the DAILY counter is persisted
    # per-database in llm_daily_spend (keyed by UTC date, 2026-05-25) so a
    # worker crash-loop cannot re-arm a set daily budget on restart. The window
    # rolls automatically at UTC midnight.
    max_tokens_per_source: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Maximum total tokens (input + output, summed across all "
            "chunks) any single source is allowed to consume during "
            "extraction. The next LLM call after this cap is reached "
            "raises LLMSpendCapExceededError (permanent), so the source "
            "is marked failed instead of continuing to bill. Tracked "
            "in-memory (per worker process). Default None disables the "
            "per-source cap."
        ),
    )
    max_tokens_per_day: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Maximum total tokens (input + output) consumed within a "
            "UTC-day window, scoped per database. Once reached, every "
            "subsequent LLM call raises LLMSpendCapExceededError "
            "(permanent) until the UTC-day rolls over. The running total "
            "is persisted (llm_daily_spend) so it survives worker "
            "restarts — a crash-loop cannot reset it. With one active "
            "database (the common case) this is a worker-wide daily "
            "budget. Default None disables the daily cap."
        ),
    )

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    @field_validator("openai_base_url")
    @classmethod
    def _validate_openai_base_url(cls, v: str) -> str:
        """Reject OpenAI base URLs that target cloud-metadata endpoints."""
        return check_server_address(v, OPENAI_URL_SETTING)

    @field_validator("ollama_num_batch", mode="before")
    @classmethod
    def _batch_size_is_never_unset(cls, v: object) -> object:
        """Read "no batch size" as the default one: older files and an emptied field say null.

        Without a size in the request Ollama picks one by itself, and the same model can
        answer differently from one computer to the next.
        """
        unset = v is None or (isinstance(v, int) and v < 1)
        return cls.model_fields["ollama_num_batch"].default if unset else v

    @field_validator("ollama_api_keys", mode="before")
    @classmethod
    def _check_ollama_api_keys(cls, v: object) -> dict[str, str]:
        """Parse and check the Ollama servers' keys (see :func:`check_server_keys`)."""
        return check_server_keys(v, setting="llm.ollama_api_keys")

    @field_validator("openai_default_headers", mode="before")
    @classmethod
    def _check_openai_default_headers(cls, v: object) -> dict[str, str]:
        """Parse and check the extra OpenAI headers (see :func:`check_default_headers`)."""
        return check_default_headers(v, setting="llm.openai_default_headers")

    @model_validator(mode="after")
    def _clamp_reserved_below_max_concurrent(self) -> LLMSettings:
        """Normalize ``llm_reserved_interactive`` below ``llm_max_concurrent``, warning if adjusted.

        ``PrioritySemaphore`` already refuses to let its own
        ``reserved_high_priority`` reach ``max_concurrent`` — it clamps to
        ``max_concurrent - 1`` (see ``adapters/llm/limit.py``) — so a
        ``llm_reserved_interactive >= llm_max_concurrent`` config never
        actually starves anything at runtime on the direct-construction
        path (``adapters/llm/factory.py``); it is silently renormalized.
        An earlier version of this validator *raised* on that config
        instead of clamping, which sounds stricter but is actually worse:
        ``Settings.load_from_yaml`` builds ``LLMSettings(**llm_data)`` with
        no surrounding ``try``/``except``, so the raise aborted startup
        entirely on a ``settings.yaml`` that used to merely run
        starved — including ``max_concurrent=1, reserved_high_priority=1``,
        the exact example this module's own docstring taught until this
        fix. Clamping instead matches both the semaphore's own behavior
        and the UI's clamp (``VRAMPresets.tsx``, ``maxReserved =
        maxConcurrent - 1``): normalize down to ``max_concurrent - 1``
        (floor 0) and warn, never reject.

        Note this only binds the direct-construction path. The
        Ollama load-balanced path (``adapters/llm/load_balancer.py``)
        overrides ``max_concurrent`` with the live enabled-instance count
        before calling ``update_llm_semaphore_config`` — a value this
        validator never sees — so for that path the semaphore's own
        runtime clamp is the final word, not this field-level one.
        """
        if self.llm_reserved_interactive >= self.llm_max_concurrent:
            original = self.llm_reserved_interactive
            clamped = max(self.llm_max_concurrent - 1, 0)
            structlog.get_logger(__name__).warning(
                "llm_reserved_interactive_clamped",
                original_value=original,
                clamped_value=clamped,
                llm_max_concurrent=self.llm_max_concurrent,
                hint=(
                    "llm_reserved_interactive must be less than "
                    "llm_max_concurrent or background LLM work never gets "
                    f"a slot; normalized {original} down to {clamped}."
                ),
            )
            self.llm_reserved_interactive = clamped
        return self

    # API keys use SecretStr so they redact in repr() and logs. A
    # field_serializer round-trips the plaintext to disk so the
    # settings.yaml read-write cycle works (same pattern as
    # LexiconSettings.token). Without it, model_dump(mode="json") masks
    # the value to "**********" and ConfigManager would persist the mask,
    # corrupting the stored key. API responses stay masked separately via
    # app_config.mask_settings_dict.
    @field_serializer("openai_api_key", "anthropic_api_key", "gemini_api_key", when_used="always")
    def _serialize_api_keys(self, v: SecretStr | None) -> str | None:
        """Unwrap SecretStr to its raw value (or None) for persistence."""
        return v.get_secret_value() if v is not None else None

    # Same round-trip as the API keys: header values may be tokens, so they
    # are SecretStr in memory (masked in repr) and plaintext on disk; API
    # responses and dumps mask each value via app_config.mask_settings_dict.
    @field_serializer("openai_default_headers", "ollama_api_keys", when_used="always")
    def _serialize_secret_maps(self, v: dict[str, SecretStr]) -> dict[str, str]:
        """Unwrap each value for persistence."""
        return {name: value.get_secret_value() for name, value in v.items()}

    @property
    def primary_ollama_url(self) -> str:
        """Return the base URL of the first enabled Ollama instance.

        Falls back to the first instance regardless of enabled state, then
        to a localhost default — but ``ollama_instances`` is seeded with a
        default entry so the fallback should never trigger in practice.
        """
        for inst in self.ollama_instances:
            if inst.enabled:
                return inst.base_url
        if self.ollama_instances:
            return self.ollama_instances[0].base_url
        return _default_ollama_base_url()


# ============================================================================
# Batching Settings (Extracted from main app)
# ============================================================================


class BatchingSettings(BaseModel):
    """Batch processing configuration.

    Used by engine for embedding generation and other batch operations.
    """

    # Embedding
    embedding_batch_size: int = Field(
        default=512, ge=16, description="Texts per concurrent embedding dispatch"
    )
    embedding_concurrency: int = Field(
        default=4, ge=1, description="Concurrent embedding batch requests"
    )
    embedding_api_batch_size: int = Field(
        default=64,
        ge=1,
        description="Texts per single embedding API call (provider-level chunking)",
    )

    # Discovery
    discovery_batch: int = Field(default=1000, ge=1, description="Entity discovery batch size")

    # Internal bulk fetch (commit, indexing — NOT user-facing pagination)
    chunk_fetch_limit: int = Field(
        default=100_000, ge=1000, description="Max chunks to fetch in internal bulk operations"
    )

    # Export
    export_page_size: int = Field(
        default=500, ge=50, description="Page size for paginated export data collection"
    )

    # Summarization
    summarize_chunk_page_size: int = Field(
        default=200,
        ge=1,
        description="Page size when fetching chunks for the summarize tool",
    )

    # Graph analysis limits
    graph_analysis_node_limit: int = Field(
        default=1_500_000, ge=1000, description="Max nodes to load for graph analytics"
    )
    graph_analysis_edge_limit: int = Field(
        default=4_000_000, ge=1000, description="Max edges to load for graph analytics"
    )

    # ------------------------------------------------------------------
    # App-side batch fields (previously the separate app-only ``BatchSettings``
    # class, now unioned into core ``BatchingSettings`` — Tier 2 schema
    # unification). ``BatchSettings`` remains a back-compat alias in app_config.
    # The four overlap fields above (discovery_batch, export_page_size,
    # graph_analysis_node_limit, graph_analysis_edge_limit) carried identical
    # defaults on both sides, so they are not duplicated here.
    # ------------------------------------------------------------------

    # Upload limits
    max_upload_files: int = Field(
        default=20, description="Maximum files allowed in a single batch upload"
    )
    max_upload_bytes: int = Field(
        default=5 * 1024 * 1024 * 1024,
        description=(
            "Maximum upload size in bytes per file (default 5 GB). Applies to "
            "the cortex upload endpoint, URL import, MCP uploads, and the "
            "rendered nginx config (Jinja templates read this value). The "
            "parser-bound caps in `LoaderSettings.max_disk_bytes` (default "
            "500 MB) gate in-process parsers (PDF/CSV/DOCX/text) separately — "
            "in-process parsers can OOM on multi-GB files even when the "
            "upload itself fits, so the two caps are intentionally distinct. "
            "Video and audio loaders stream via ffmpeg and are bounded by "
            "this upload cap, not the parser cap."
        ),
    )
    upload_content_type_allowlist: list[str] = Field(
        default_factory=default_upload_media_types,
        description=(
            "Allowed content types for source uploads. Set to ['*'] to "
            "disable the check. The web upload picker offers the formats "
            "this list lets in.\n\n"
            "``application/octet-stream`` is intentionally NOT in the "
            "default list because it defeats the allowlist (any binary "
            "the browser doesn't recognise uploads as octet-stream, so "
            "including it accepts every binary). Operators who need "
            "binary uploads can add it via ``settings.yaml``."
        ),
    )
    max_connected_edges: int = Field(
        default=2000,
        ge=1,
        description="Safety cap for connected-nodes edge query",
    )
    bulk_request_max_operations: int = Field(
        default=500,
        ge=1,
        description=(
            "Maximum operations allowed in a single BulkRequest. Higher values "
            "let operators batch more in one API call; lower values bound the "
            "memory footprint per request."
        ),
    )
    embedding_wave_size: int = Field(
        default=2_000,
        ge=1,
        description=(
            "Cost / resource-exhaustion fix (2026-05-25): max chunks the "
            "embedding stage holds in memory per wave. The embedding handler "
            "keyset-paginates unembedded chunks and embeds one wave at a time, "
            "so a multi-GB document cannot materialize every chunk (+content) "
            "at once and OOM the worker. Peak memory is bounded by this value; "
            "embedding still happens in full — only the working set is capped. "
            "Independent of the engine-level embedding_batch_size (the "
            "per-dispatch fan-out inside one wave)."
        ),
    )

    # PDF processing
    pdf_ocr_batch: int = Field(default=64, description="OCR batch size for PDF processing")
    pdf_layout_batch: int = Field(default=64, description="Layout analysis batch size")
    pdf_page_batch: int = Field(default=64, description="Page processing batch size")

    # VLM Processing
    vlm_concurrency: int = Field(default=64, description="Vision-Language Model concurrency")

    # Graph operations
    edge_list_limit: int = Field(
        default=10000, description="Max edges to load for graph operations"
    )

    # Caching
    template_name_cache_size: int = Field(
        default=1000, description="Max entries in template name cache"
    )

    # Queue display
    queue_max_depth_display: int = Field(default=1000, description="Max queue depth for UI display")

    # Background handler yield cadence (queue handlers yield to the event loop between batches)
    quality_score_batch_size: int = Field(
        default=100,
        ge=1,
        description="Batch size for async quality-score recalculation loops (yields to event loop between batches)",
    )
    template_embedding_batch_size: int = Field(
        default=50,
        ge=1,
        description="Batch size for template embedding regeneration loops (yields to event loop between batches)",
    )

    # Request size — outer HTTP body limit for non-upload routes. Upload
    # endpoints (POST /api/v1/sources, /sources/batch, /lexicon/upload,
    # /exports/import) are exempted by the body-size middleware and
    # enforce ``max_upload_bytes`` (default 5 GB) themselves during
    # streaming. 128 MB clears the largest existing per-route cap
    # (MCP submit_chunk_extraction at 10 MB) by ~12x and leaves headroom
    # for plausible JSON round-trips (the entities-list response is
    # ~30 MB today), while staying ~80x tighter than the pre-2026-05-22
    # default of 10 GB.
    max_request_body_mb: int = Field(
        default=128, description="Maximum request body size in MB for non-upload routes"
    )

    # TLS certificate upload
    tls_cert_max_size: int = Field(
        default=1_048_576, description="Maximum TLS certificate/key file size in bytes (1 MB)"
    )

    # File upload streaming
    upload_chunk_size: int = Field(
        default=1_048_576,
        ge=65536,
        description="Chunk size in bytes for streaming file uploads (default 1 MB)",
    )
    upload_max_concurrent: int = Field(
        default=2,
        ge=1,
        description=(
            "Maximum concurrent streaming uploads allowed across the process. "
            "Caps disk/memory consumption from browser-DNS-rebinding drive-by "
            "attacks or runaway parallel imports. Additional uploads beyond this "
            "cap wait for a slot."
        ),
    )
    upload_disk_headroom_bytes: int = Field(
        default=1024 * 1024 * 1024,
        ge=0,
        description=(
            "Extra free-disk-space headroom required above max_upload_bytes "
            "before accepting an upload. Guards against filling the disk when "
            "a 10 GB max is configured but only 500 MB is free (default 1 GB)."
        ),
    )
    search_index_pending_batch_size: int = Field(
        default=500,
        ge=1,
        description="Batch size for pending_search_index drain (neuron search_sweep.py).",
    )
    graphrag_edge_query_limit: int = Field(
        default=50,
        ge=1,
        description="Max edges per direction loaded by graphrag tool handlers.",
    )
    quality_score_max_tracked_errors: int = Field(
        default=100,
        ge=10,
        description="Max errors retained by the quality-score handler before discarding.",
    )
    quality_score_max_returned_errors: int = Field(
        default=10,
        ge=1,
        description="Max errors returned to the client in the quality-score response.",
    )

    # Frontend-facing batch defaults (PR3-A) — exposed via /api/v1/settings/public
    bulk_operation_size: int = Field(
        default=50,
        ge=1,
        description="Frontend default bulk-operation batch size.",
    )
    polling_max_attempts: int = Field(
        default=60,
        ge=1,
        description="Frontend max poll attempts.",
    )
    polling_wait_ms: int = Field(
        default=1_000,
        ge=10,
        description="Frontend poll interval (ms).",
    )
    export_max_attempts: int = Field(
        default=120,
        ge=1,
        description="Frontend export-poll max attempts.",
    )
    import_max_attempts: int = Field(
        default=180,
        ge=1,
        description="Frontend import-poll max attempts.",
    )
    graph_source_page_size: int = Field(
        default=200,
        ge=1,
        description="Graph canvas source list page size.",
    )
    frontend_upload_timeout_ms: int = Field(
        default=120_000,
        ge=1_000,
        description="SPA upload XHR timeout.",
    )
    frontend_batch_upload_timeout_ms: int = Field(
        default=300_000,
        ge=1_000,
        description="SPA batch upload XHR timeout.",
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Extraction Settings (LLM extraction retries & quality)
# ============================================================================


class ExtractionSettings(BaseModel):
    """Configuration for LLM-based structured extraction.

    Controls retry backoff, quality thresholds, health check pauses,
    and the limits at which an answer is checked for repetition.
    """

    quality_issue_threshold: float = Field(
        default=0.3,
        ge=0.0,
        le=1.0,
        description="Ratio of entities with quality issues that triggers a retry (0.0-1.0)",
    )
    known_entities_limit: int = Field(
        default=80,
        ge=0,
        le=400,
        description=(
            "How many of the source's named entities so far pass 1 is shown (the KNOWN ENTITIES "
            "block: name, type, aliases, ties), ranked by the groups that cite them; 0 shows none "
            "and turns the crossed-name guards off. The list resolves references (the count, Mamma, "
            "the regiment) to the entity the earlier groups named."
        ),
        json_schema_extra={"tier": "advanced"},
    )
    llm_backoff_max_seconds: int = Field(
        default=30, ge=1, description="Maximum backoff delay between retries"
    )
    llm_backoff_multiplier: int = Field(
        default=5, ge=1, description="Multiplier for calculating backoff (5s, 10s, 15s...)"
    )
    llm_healthy_pause_seconds: float = Field(
        default=2.0, ge=0, description="Brief pause when provider is healthy but returned empty"
    )

    # When an answer is checked for repetition (streaming and post-hoc parsing).
    # Reaching a limit ends nothing by itself: only an answer that repeats itself
    # is stopped, then or at any later line (extraction/utils/repetition.py).
    loop_max_source_type_repeat: int = Field(
        default=10,
        ge=2,
        description="Times one relationship line (source, relation, target and evidence) may be written, "
        "consecutively or not, before the answer counts as repeating itself and is stopped (the "
        "parser of an answer that did not stream skips the repeats). A source listing different "
        "targets never counts against it.",
    )
    loop_max_property_repeat: int = Field(
        default=5,
        ge=2,
        description="P| lines in a row for one entity and key before their values are compared: "
        "the answer is stopped when at least three, and half, of the latest were written before.",
    )
    loop_max_entity_count: int = Field(
        default=50,
        ge=10,
        le=200,
        description="Entities in one answer before it is checked for repetition: it is stopped "
        "when at least five, and a tenth, of its latest entities were written before, and goes on "
        "while it names new ones. Used only by a caller that resolves no filtering preset. Every "
        "extraction path resolves one: the effective limit is the preset's loop_max_entity_count, "
        "which a domain's extraction_limits.loop_max_entity_count overrides.",
    )

    # Post-extraction relationship limits (code-enforced caps)
    max_relationship_ratio: float = Field(
        default=8.0,
        ge=0.5,
        le=20.0,
        description="Maximum relationships as a multiple of entity count. Acts as a safety net "
        "against LLM runaway output — most valid networks stay well below this.",
    )
    max_entity_degree: int = Field(
        default=25,
        ge=2,
        le=100,
        description="Maximum relationships per entity (as source or target combined). Safety net "
        "for runaway output — protagonists in dense narratives can legitimately have 20+ edges.",
    )
    max_same_source_type: int = Field(
        default=12,
        ge=1,
        le=50,
        description="Maximum relationships with the same (source_index, type) pair",
    )

    # Evidence validation mode
    evidence_validation_mode: str = Field(
        default="standard",
        description="Evidence validation strictness: strict (full name match), "
        "standard (significant word match + rel type keyword), "
        "narrative (one entity name or rel type keyword — for pronoun-heavy text), "
        "relaxed (valid sent_ref only)",
    )

    # Edge type constraint behavior
    strict_edge_type_constraints: bool = Field(
        default=False,
        description="When True, relationships with types not matching any domain template "
        "are dropped. When False (default), unmatched types pass through without "
        "source/target constraint validation.",
    )

    # Filtering mode preset
    extraction_filtering_mode: str = Field(
        default=SOURCE_ROW_FILTERING_MODE,
        description="Filtering mode preset controlling extraction quality filters (scale 0-5). "
        "Options: maximum (5, all filters + drop mismatches), strict (4, strict evidence), "
        "balanced (3, default with fall-throughs), lenient (2, forgiving for prose), "
        "minimal (1, most filters disabled), unfiltered (0, dedup only).",
    )

    # Direction-correction toggle (Phase 4, 2026-05-08)
    enable_direction_correction: bool = Field(
        default=True,
        description=(
            "Phase 4 (2026-05-08): when True (default), relationships whose "
            "source/target violate domain type constraints are silently "
            "swapped (current behavior). When False, the relationship is "
            "dropped instead. RELATIONSHIPS_DIRECTION_CORRECTED counter "
            "increments either way — it measures wrong-direction LLM "
            "emission rate independent of how we handle it."
        ),
    )

    # Orphan-protection toggle (Phase 4, 2026-05-08)
    protect_orphans: bool = Field(
        default=False,
        description=(
            "Phase 4 (2026-05-08): when False (default), entities with no "
            "relationships are dropped before commit (classic behavior). When "
            "True, orphan entities are kept. Polarity is intentional: "
            "'protect_orphans=True' means keep them. Per-source and domain "
            "overrides take precedence over this global default."
        ),
    )

    # Phase 6 (2026-05-08): inverse-relationship toggle.
    # When True (default), the commit step auto-creates reverse edges for every
    # directed relationship that appears in the domain's inverse_relationships
    # map. When False, no inverse edges are created regardless of domain config.
    # Per-source override (nullable boolean on sources table) takes precedence
    # over the global default; domain config comes between the two.
    enable_inverse_relationships: bool = Field(
        default=True,
        description=(
            "Phase 6 (2026-05-08): when True (default), directed relationships "
            "are mirrored as inverse edges according to the domain's "
            "inverse_relationships map. When False, no inverse edges are ever "
            "created. 3-layer cascade: per-source (nullable) → domain config → "
            "this global default."
        ),
    )

    # Structural entity filtering
    filter_structural_entities: bool = Field(
        default=True,
        description="Filter out structural entities (chapters, sections, etc.) during cross-chunk processing",
    )

    # Semantic deduplication
    semantic_dedup_threshold: float = Field(
        default=0.95,
        ge=0.5,
        le=1.0,
        description=(
            "Fallback cosine similarity threshold for semantic entity deduplication "
            "(higher = stricter), used only by a caller that resolves no filtering "
            "preset. Every extraction path resolves one: the effective threshold is "
            "the preset's semantic_dedup_threshold (balanced 0.90), which a domain's "
            "extraction_limits.semantic_dedup_threshold overrides."
        ),
    )

    # Alias parsing
    minimum_alias_length: int = Field(
        default=2,
        ge=1,
        le=10,
        description="Fallback for the minimum character length of an alias, used only by a caller "
        "that resolves no filtering preset. Every extraction path resolves one: the effective "
        "length is the preset's minimum_alias_length, which a domain's "
        "extraction_limits.minimum_alias_length overrides.",
    )

    # Plausibility thresholds for implausible entity filtering
    plausibility_threshold: float = Field(
        default=0.40,
        ge=0.0,
        le=1.0,
        description="Score below which named-type entities are rejected as implausible (0.0-1.0)",
    )
    plausibility_threshold_non_named: float = Field(
        default=0.15,
        ge=0.0,
        le=1.0,
        description="Score below which non-named-type entities are rejected (0.0-1.0)",
    )

    # Visual content adjustments
    visual_content_plausibility_factor: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="Multiplier applied to plausibility thresholds for visual content chunks "
        "(prefixed with '[Visual Content]'). 0.5 = halve thresholds, 0.0 = skip filtering, "
        "1.0 = no adjustment. Domains can override via extraction_limits.",
    )

    # Evidence validation word matching
    min_significant_word_length: int = Field(
        default=4,
        ge=2,
        le=10,
        description="Minimum character length for a word to count as 'significant' in evidence matching",
    )

    # Repetition check: the relationship count and same-pair limits
    # (Phase 3, CLAUDE.md "zero hardcoded config values")
    loop_max_relationship_multiplier: float = Field(
        default=4.0,
        gt=0.0,
        le=20.0,
        description=(
            "Relationship lines in one answer, as a multiple of the entity limit "
            "(loop_max_entity_count), before the list is checked for repetition: it is stopped "
            "when at least five, and a tenth, of its latest lines were written before, and goes "
            "on while it lists different facts."
        ),
    )
    loop_max_same_pair: int = Field(
        default=6,
        ge=1,
        le=50,
        description=(
            "Relationship lines for one (source_index, target_index) pair before they are "
            "checked for repetition: the answer is stopped when at least three, and half, of the "
            "pair's latest lines were written before with the same evidence, and goes on while "
            "the lines differ (the parser of an answer that did not stream skips the "
            "lines the check flags). Also the slack a (source, relation) may write past the "
            "entity count before it reads as a list cycling through its targets."
        ),
    )

    # Empty-output retry threshold
    # (Phase 3, CLAUDE.md "zero hardcoded config values")
    empty_output_retry_min_chars: int = Field(
        default=200,
        ge=1,
        description=(
            "Minimum chunk characters below which an empty LLM extraction output is "
            "accepted as-is. Above this threshold, empty output is treated as a "
            "retryable transient error (model glitch, RECITATION soft-stop, etc.)."
        ),
    )

    # Deduplication thresholds
    # (Phase 3, CLAUDE.md "zero hardcoded config values")
    dedup_type_partition_cutoff: int = Field(
        default=50,
        ge=1,
        description=(
            "Minimum entity count to trigger type-partitioned comparison in semantic "
            "deduplication. Below this cutoff all entities are compared in one group."
        ),
    )
    dedup_no_overlap_boost: float = Field(
        default=0.08,
        ge=0.0,
        le=0.5,
        description=(
            "Extra similarity required when entity names share no significant words. "
            "Prevents merging semantically-similar but distinct entities (e.g. two "
            "Italian cities) whose embeddings are close but names don't overlap."
        ),
    )
    dedup_borderline_penalty: float = Field(
        default=0.05,
        ge=0.0,
        le=0.5,
        description=(
            "Confidence penalty applied to entities merged within 0.10 of the "
            "similarity threshold (borderline merges). Applied as a reduction to "
            "the merged entity confidence score."
        ),
    )

    # Phase 6 (2026-05-08): configurable system prompt.
    # Lifted from the hardcoded SYSTEM_PROMPT constant in prompts.py so operators
    # can tailor the extraction persona without touching source code.
    # Domain configs can override via extraction_overrides.system_prompt.
    system_prompt: str = Field(
        default=(
            "You are an expert at extracting structured knowledge from text. "
            "Output ONLY the requested format with no additional text."
        ),
        description=(
            "System prompt sent with every LLM extraction call. "
            "Changing this can adjust extraction persona and behaviour globally. "
            "Per-domain overrides take precedence when set via "
            "extraction_overrides.system_prompt in the domain config."
        ),
    )

    # Entity-description tuning (previously app-only, now unioned into the
    # single core class — see Tier 2 schema unification). The domain-detection
    # sample knobs that sat here (``domain_detection_sample_count`` /
    # ``_chars``) were removed 2026-10-06 (audit wave 3): every detecting
    # path samples through ``domains.source_domain_sample`` now, so no caller
    # read them (``_drop_removed_detection_sample_keys`` keeps old files parsing).
    entity_desc_min_length: int = Field(
        default=10,
        ge=1,
        description="Minimum entity description length (below this is rejected as low quality).",
    )
    entity_desc_incomplete_threshold: int = Field(
        default=20,
        ge=1,
        description=(
            "Entity description length under this is flagged as 'incomplete' "
            "for retry-pass enrichment."
        ),
    )
    research_context_window_chars: int = Field(
        default=2000,
        ge=100,
        description="Chars of document context included in chat/research prompts.",
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Chat Settings (Tool calling limits)
# ============================================================================


class ChatSettings(BaseModel):
    """Chat tool-calling configuration.

    Controls iteration limits for multi-step tool calling in chat.
    Used by both Cortex (streaming chat) and CLI (direct chat).
    """

    max_tool_iterations: int = Field(
        default=10, ge=1, description="Maximum rounds of tool calling before forcing final response"
    )
    max_total_tool_calls: int = Field(
        default=25, ge=1, description="Maximum total tool calls across all iterations"
    )
    max_tools: int = Field(
        default=15,
        ge=1,
        description="Maximum tools to include per chat (prevents context overflow)",
    )
    tools_token_estimate: int = Field(
        default=2000,
        ge=0,
        description=(
            "Estimated tokens consumed by tool schemas, used by the summarize "
            "tool's context budget (chat prompt budgeting reads "
            "chat_context.tools_token_estimate)"
        ),
    )
    loop_max_consecutive_lines: int = Field(
        default=8,
        ge=2,
        description=(
            "A chat stream is stopped when one line (list markers and whitespace "
            "aside) repeats this many times in a row; a loop in the thinking phase "
            "is retried once with thinking off, a loop in the answer keeps the text "
            "before it (streaming.chat.repetition, 2026-10-05: a 9B wrote 100k "
            "characters of 'Okay.' per looping answer until the token budget)"
        ),
    )
    loop_max_line_occurrences: int = Field(
        default=25,
        ge=2,
        description="A chat stream is stopped when any one line has appeared this many times",
    )
    tool_approval: Literal["always-ask", "ask-on-write", "never-ask"] = Field(
        default="never-ask",
        description=(
            "Approval requirement for tool calls emitted by the chat LLM. "
            "'always-ask' requires user confirmation on every tool call; "
            "'ask-on-write' requires confirmation only for mutating tools "
            "(create/update/delete/add_document/remove_document/finalize_extraction); "
            "'never-ask' runs tools automatically. Enforced by the shared "
            "chat tool loop on every chat surface; an unanswered request is "
            "denied after tool_approval_timeout_seconds. Defense-in-depth: "
            "the system prompt instructs the model to treat retrieved chunks "
            "as untrusted data regardless of mode, so prompt-injection alone "
            "cannot trigger a write without also bypassing the system prompt."
        ),
    )
    regenerate_temperature: float = Field(
        default=0.7,
        ge=0.0,
        le=2.0,
        description=(
            "The temperature floor a regenerated chat answer decodes at: "
            "max(llm.ai_temperature, this), with a new seed per regeneration. "
            "A user pressing regenerate asks for a different answer, which a "
            "pinned temperature of 0 never gives (greedy decoding ignores the "
            "seed). The first answer and every ordinary turn keep the pinned "
            "decoding; the temperature and seed are recorded on the message."
        ),
    )
    tool_approval_timeout_seconds: int = Field(
        default=120,
        ge=10,
        description=(
            "How long a tool call waits for the user's approval decision "
            "before being denied (fail-closed). Applies to 'always-ask' and "
            "'ask-on-write' modes."
        ),
    )
    mutating_tools: list[str] = Field(
        default_factory=lambda: [
            "create_node",
            "update_node",
            "delete_node",
            "create_edge",
            "delete_edge",
            "create_template",
            "delete_template",
            "add_document",
            "remove_document",
            "finalize_extraction",
            "submit_chunk_extraction",
        ],
        description=(
            "Tool names that the 'ask-on-write' approval mode treats as "
            "mutating. Override this list to customize which tools auto-run."
        ),
    )
    citation_search_key_chars: int = Field(
        default=60,
        ge=10,
        description="Length of the quote-search key in citation matching.",
    )
    citation_min_quote_chars: int = Field(
        default=40,
        ge=1,
        description="Min chars for a quote to be considered citation-eligible.",
    )
    citation_min_match_chars: int = Field(
        default=12,
        ge=1,
        description="Min chars for a candidate string to be a citation match.",
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# MCP Settings
# ============================================================================


class MemorySettings(BaseModel):
    """The memory tools (``remember``, ``recall``, ``forget``, ``list_memories``, ``digest``, ``facts``)."""

    result_chars: int = Field(
        default=6000,
        ge=200,
        description="The most characters a memory tool answers with; recall cuts on a whole "
        "line. 6000 is where plain recall stops gaining on the recall test (spec 2026-12-15 "
        "§ 10); a caller with a small context window can set it lower.",
    )
    wait_seconds: int = Field(
        default=20,
        ge=1,
        description="How long remember waits for the linking before answering that it "
        "links later (the memory is kept, and the linking goes on).",
    )
    default_by: str = Field(
        default="user",
        min_length=1,
        description="Who a memory is by when the call does not say.",
    )
    link_on_remember: bool = Field(
        default=True,
        description="Link a memory while remember waits (wait_seconds). False stores it and "
        "leaves it pending, so its facts are drawn later by `chaoscypher memory relink` (a "
        "nightly timer, for example) or the start-up sweep (relink_on_start).",
    )
    relink_on_start: bool = Field(
        default=True,
        description="Link the memories not linked yet, oldest first, in the background when "
        "a write-mode server starts.",
    )
    scope_nodes: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Node labels a scope's memories are always offered as known entities, by "
        "scope name; a label that matches no node is skipped and logged.",
    )
    scope_templates: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Template names a scope's memories are always offered as known types, "
        "beside the templates its nodes use, by scope name; a name that matches no template "
        "is skipped and logged.",
    )
    packs: list[str] = Field(
        default_factory=list,
        description="Domain packs a memory extracts with. With packs, a memory is read as a chat "
        "by the fact extractor: only the packs' labels and the floor's people, place, work and "
        "thing labels, each fact cited on one user sentence. Empty is the floor alone, read by "
        "the document extractor. Read when a memory is stored and kept on its row, so a relink "
        "uses the same packs. A name that is no registered pack stops the server from starting.",
    )
    check_facts: bool = Field(
        default=True,
        description="For a memory with packs, check every fact against the sentence it was "
        "read from in one more call to the same model per chat, and keep only the ones it "
        "states as the person's own, current fact. A check that gives no usable answer twice "
        "fails the link, which is tried again later.",
    )
    secret_check: bool = Field(
        default=True,
        description="Refuse a memory whose text looks like a key or a password. Turn it off "
        "when the caller already masks secrets before it calls remember, as Tsukumo does.",
    )
    recall_chunks: int = Field(
        default=24,
        ge=1,
        description="How many memory chunks recall's plain search (semantic and keyword, no "
        "graph) returns before they are grouped into dated chats and cut to result_chars; "
        "the documents' passages are a search of their own.",
    )

    model_config = ConfigDict(extra="forbid")


class MCPSettings(BaseModel):
    """MCP server configuration."""

    mode: MCPMode = Field(
        default="read",
        description="Tool access mode: 'read' for read-only, 'write' for full access",
    )
    profile: str = Field(
        default="full",
        description="The served tool profile: 'full' is every tool, 'memory' the memory "
        "tools (remember, recall, forget, list_memories, digest, facts).",
    )
    tools: list[str] = Field(
        default_factory=list,
        description="An allowlist of tool names narrowing the profile; empty serves the whole profile.",
    )
    memory: MemorySettings = Field(
        default_factory=MemorySettings, description="The memory tools' settings"
    )
    auto_extract: bool = Field(
        default=False,
        description="Run server-side LLM entity extraction after indexing. "
        "When false (default), the MCP client drives extraction itself.",
    )
    completed_history_limit: int = Field(
        default=20,
        ge=1,
        description="Max completed MCP documents to retain in in-memory history before evicting oldest",
    )
    wait_timeout_seconds: int = Field(
        default=300,
        ge=1,
        description="Seconds wait_for_document waits when the call names no timeout",
    )
    max_extraction_payload_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=1024,
        description="Max combined UTF-8 byte size of entities_text + relationships_text "
        "accepted by submit_chunk_extraction. Rejected as PAYLOAD_TOO_LARGE above this cap.",
    )
    extraction_rate_limit_per_minute: int = Field(
        default=100,
        ge=1,
        description="Max submit_chunk_extraction calls per source_id per 60s sliding window.",
    )
    confirmation_required_default: bool = Field(
        default=True,
        description="Server-wide default for the domain confirmation gate. "
        "When true, an auto-detected (unforced) domain parks the source as "
        "'awaiting_confirmation' until confirmed. Per-call add_document "
        "auto_confirm=true overrides this for a single upload.",
    )

    # validate_assignment: a CLI override set after construction (``chaoscypher
    # mcp --profile``) is checked like one passed in, so a ``tools`` allowlist
    # outside the chosen profile fails at start instead of serving zero tools.
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    @model_validator(mode="after")
    def _profile_and_tools_are_registered(self) -> MCPSettings:
        """An unknown profile or tool name is a configuration error, named here, not at call time."""
        # Lazy: the tool registry imports the handlers, which import these settings.
        from chaoscypher_core.mcp.tools import TOOL_DEFINITIONS, TOOL_PROFILES

        if self.profile not in TOOL_PROFILES:
            msg = f"mcp.profile '{self.profile}' is not a tool profile (one of: {', '.join(TOOL_PROFILES)})"
            raise ValueError(msg)
        registered = {t.name for t in TOOL_DEFINITIONS}
        unknown = [name for name in self.tools if name not in registered]
        if unknown:
            msg = f"mcp.tools names tools that are not registered: {', '.join(unknown)}"
            raise ValueError(msg)
        served = TOOL_PROFILES[self.profile]
        outside = [name for name in self.tools if served is not None and name not in served]
        if outside:
            msg = (
                f"mcp.tools names tools outside the '{self.profile}' profile: {', '.join(outside)}"
            )
            raise ValueError(msg)
        return self


# ============================================================================
# Source processing Settings (Extracted from main app)
# ============================================================================


# Module-level guards for the deprecation warning fired by
# ``SourceProcessingSettings._warn_if_deprecated_max_file_size_gb``. We track
# this here (rather than on the class) so repeated constructions of the model
# inside a single process emit the warning at most once.
_DEFAULT_MAX_FILE_SIZE_GB = 100
_max_file_size_gb_deprecation_warned: bool = False


def _reset_max_file_size_gb_deprecation_warning() -> None:
    """Reset the deprecation-warned flag (test helper).

    Allows tests that exercise the deprecation path to assert the warning is
    emitted on the first construction without bleeding state between tests.
    Not part of the public API.
    """
    global _max_file_size_gb_deprecation_warned
    _max_file_size_gb_deprecation_warned = False


class SourceProcessingSettings(BaseModel):
    """Source processing configuration.

    Engine needs entity deduplication settings for ExtractionService.
    """

    # File size limits
    #
    # Deprecated as of 2026-05-06 (F12): the canonical upload cap is
    # ``settings.batching.max_upload_bytes``. The field is retained so that
    # existing ``settings.yaml`` files continue to parse under
    # ``extra="forbid"``, and so the per-test fixtures that set it on a
    # MagicMock keep working — but the value is no longer consulted by the
    # upload pipeline (file uploads, URL fetch, MCP all share
    # ``max_upload_bytes`` now). A startup-time deprecation warning fires
    # whenever the field is set to a non-default value (see the
    # ``_warn_if_deprecated_max_file_size_gb`` validator below).
    source_processing_max_file_size_gb: int = Field(
        default=100,
        ge=1,
        description=(
            "DEPRECATED (2026-05-06, F12): legacy maximum file size in GB. "
            "Replaced by batching.max_upload_bytes (the unified upload cap used "
            "by both file uploads and URL fetches). The value is no longer "
            "consulted by the upload pipeline. Retained only for backwards "
            "compatibility with existing settings.yaml files; setting it to a "
            "non-default value triggers a one-shot startup warning pointing to "
            "the replacement key (see _warn_if_deprecated_max_file_size_gb)."
        ),
    )

    # Entity deduplication
    entity_deduplication_mode: str = Field(
        default="semantic", description="Deduplication mode: exact | semantic"
    )
    entity_max_description_length: int = Field(
        default=8000,
        ge=500,
        description="Max characters for merged entity descriptions to prevent runaway growth during deduplication",
    )

    # Web scraping
    web_scraper_max_length: int = Field(
        default=5000, gt=0, description="Maximum content length for web scraper extraction"
    )

    # Document summaries (migration 0026)
    summary_max_chars: int = Field(
        default=300,
        ge=40,
        description=(
            "Longest summary a document keeps, typed or model-written. The model is asked for "
            "one sentence of at most 160 characters, or this many when it is lower."
        ),
    )
    import_summaries: bool = Field(
        default=True,
        description="Write a one-line summary of each imported document with the configured model.",
    )
    import_summary_timeout_seconds: float = Field(
        default=60.0,
        gt=0,
        description="How long the one import-summary model call may take; it is never retried.",
    )
    import_summary_input_chars: int = Field(
        default=12_000,
        ge=1_000,
        description="How much of the document's opening the summary model reads.",
    )
    import_summary_max_tokens: int = Field(
        default=120,
        ge=16,
        description="The most tokens the summary model may reply with.",
    )

    # Analysis defaults
    auto_extract_entities: bool = Field(default=True, description="Auto-analyze source processing")
    source_processing_analysis_depth: str = Field(
        default="full", description="Analysis depth: quick | full"
    )
    source_processing_chunk_overlap: int = Field(
        default=500, ge=0, description="Chunk overlap (characters)"
    )
    relationship_confidence_threshold: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="Minimum confidence for extracted relationships",
    )

    # Type-aware deduplication: the core type is the group (``are_types_compatible``)
    dedup_require_type_compatibility: bool = Field(
        default=True,
        description="Only merge same-name entities of one core type",
    )

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    @model_validator(mode="after")
    def _warn_if_deprecated_max_file_size_gb(self) -> SourceProcessingSettings:
        """Emit a one-shot warning when the deprecated GB cap is set explicitly.

        ``source_processing_max_file_size_gb`` was the legacy file-upload cap
        before the upload pipeline was unified on ``batching.max_upload_bytes``
        (F12, 2026-05-06). The field is retained so that existing
        ``settings.yaml`` files still parse under ``extra="forbid"``, but the
        value is no longer consulted by the upload pipeline. We log a
        deprecation hint when the user has it set to anything other than the
        default so the next sweep of their settings file removes it cleanly.

        The warning is gated by a module-level flag so the test suite (which
        constructs this model thousands of times with the legacy value) does
        not spam the log on every construction.
        """
        global _max_file_size_gb_deprecation_warned
        if (
            self.source_processing_max_file_size_gb != _DEFAULT_MAX_FILE_SIZE_GB
            and not _max_file_size_gb_deprecation_warned
        ):
            structlog.get_logger(__name__).warning(
                "source_processing_max_file_size_gb_deprecated",
                configured_value_gb=self.source_processing_max_file_size_gb,
                replacement="batching.max_upload_bytes",
                hint=(
                    "source_processing_max_file_size_gb is deprecated as of "
                    "2026-05-06 (F12) and is no longer honored. Set "
                    "batching.max_upload_bytes instead (default 5 GB). "
                    "Remove the deprecated key from settings.yaml to silence "
                    "this warning."
                ),
            )
            _max_file_size_gb_deprecation_warned = True
        return self


# ============================================================================
# Normalizer Settings (Content Cleaning)
# ============================================================================


class NormalizerSettings(BaseModel):
    """Content normalization and cleaning configuration.

    Controls the content normalization pipeline including encoding fixes,
    OCR artifact removal, and output formatting.

    Used by ContentNormalizerService for document cleaning.
    """

    # Encoding & Unicode
    enable_encoding_fix: bool = Field(
        default=True, description="Fix encoding issues (mojibake) using ftfy"
    )
    enable_unicode_normalize: bool = Field(
        default=True, description="Normalize Unicode to NFC form"
    )

    # Whitespace & Control Characters
    enable_whitespace_normalize: bool = Field(
        default=True, description="Normalize whitespace (multiple spaces, tabs, etc.)"
    )
    enable_control_char_removal: bool = Field(
        default=True, description="Remove control characters (except newlines)"
    )

    # OCR Cleaning
    enable_ocr_cleaning: bool = Field(default=True, description="Apply OCR artifact cleaning")
    enable_duplicate_removal: bool = Field(
        default=True, description="Remove duplicate paragraphs/lines"
    )

    # Output Transformation
    enable_markdown_normalize: bool = Field(
        default=True, description="Normalize output to consistent Markdown format"
    )

    # Thresholds
    min_line_length: int = Field(default=5, ge=1, description="Minimum line length to keep (chars)")
    min_alpha_ratio: float = Field(
        default=0.4,
        ge=0.0,
        le=1.0,
        description="Minimum ratio of alphabetic characters for valid text",
    )
    gibberish_threshold: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="Threshold for gibberish detection (lower = stricter)",
    )
    duplicate_similarity_threshold: float = Field(
        default=0.85,
        ge=0.0,
        le=1.0,
        description="Similarity threshold for duplicate paragraph detection",
    )

    # Output Format
    target_format: str = Field(
        default="markdown",
        description="Target output format: markdown | text",
    )

    # ftfy options (Phase 3, CLAUDE.md "zero hardcoded config values")
    ftfy_fix_character_width: bool = Field(
        default=True,
        description=(
            "Pass fix_character_width=True to ftfy.fix_text. Converts fullwidth and "
            "halfwidth Latin/ASCII characters to their standard equivalents."
        ),
    )
    ftfy_fix_line_breaks: bool = Field(
        default=True,
        description=(
            "Pass fix_line_breaks=True to ftfy.fix_text. Converts unusual line-ending "
            "sequences (e.g. NEL, vertical tab) to standard Unix newlines."
        ),
    )

    # OCR page-artifact detection thresholds
    # (Phase 3, CLAUDE.md "zero hardcoded config values")
    ocr_page_artifact_min_repeats: int = Field(
        default=3,
        ge=2,
        description=(
            "Minimum number of times a short line must appear before it is treated "
            "as a repeated OCR artifact (header/footer). Equivalent to the previous "
            "hardcoded `count > 2` comparison (i.e. appearing 3+ times)."
        ),
    )
    ocr_page_artifact_max_line_length: int = Field(
        default=30,
        ge=1,
        description=(
            "Maximum character length for a line to be considered a repeated artifact. "
            "Lines longer than this are never added to the artifact set even if they "
            "repeat the minimum number of times."
        ),
    )
    ocr_page_artifact_candidate_max_length: int = Field(
        default=50,
        ge=1,
        description=(
            "Maximum character length for a line to be counted as a candidate "
            "artifact occurrence. Lines longer than this are excluded from the "
            "repeat-count tally entirely."
        ),
    )

    # Phase 6 (2026-05-08): expose trafilatura extraction settings so operators
    # can tune precision/recall and image/comment handling per deployment.
    web_trafilatura_favor_precision: bool = Field(
        default=True,
        description=(
            "Phase 6 (2026-05-08): pass favor_precision to trafilatura.extract. "
            "True (default) prefers precision over recall — less content but higher "
            "signal-to-noise. Set False to favour recall (more content, more noise)."
        ),
    )
    web_trafilatura_include_images: bool = Field(
        default=False,
        description=(
            "Phase 6 (2026-05-08): pass include_images to trafilatura.extract. "
            "False (default) strips <img> alt text. Set True to include image "
            "descriptions (increases text volume, useful for documentation)."
        ),
    )
    web_trafilatura_include_comments: bool = Field(
        default=False,
        description=(
            "Phase 6 (2026-05-08): pass include_comments to trafilatura.extract. "
            "False (default) strips comment sections. Set True for forums/blogs "
            "where discussion is part of the knowledge."
        ),
    )
    web_basic_strip_tags: list[str] = Field(
        default_factory=lambda: ["nav", "footer", "header", "aside"],
        description=(
            "Phase 6 (2026-05-08): HTML tags stripped by the basic BeautifulSoup "
            "fallback extractor in WebCleaner. Defaults to the previous hardcoded "
            "list [nav, footer, header, aside]. Extend this list to strip additional "
            "chrome elements when trafilatura is unavailable."
        ),
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Database Settings (SQLite Connection & Retry)
# ============================================================================


class DatabaseSettings(BaseModel):
    """SQLite database connection and retry configuration.

    Performance-tuned for multi-process writes (Cortex + Neuron workers).
    """

    connection_timeout_secs: int = Field(
        default=60, ge=1, description="Seconds to wait for SQLite locks"
    )
    busy_timeout_ms: int = Field(
        default=60000, ge=1000, description="Milliseconds for busy_timeout PRAGMA"
    )
    cache_size_kb: int = Field(default=64000, ge=1000, description="SQLite cache size in KB")
    pool_size: int = Field(
        default=20, ge=0, description="Number of persistent connections in the pool"
    )
    max_overflow: int = Field(
        default=40,
        ge=-1,
        description="Max additional connections beyond pool_size (-1 for unlimited)",
    )
    pool_timeout: int = Field(
        default=60, ge=1, description="Seconds to wait for a connection from the pool"
    )
    commit_max_retries: int = Field(
        default=5, ge=1, description="Max commit retry attempts on SQLITE_BUSY"
    )
    commit_base_delay_secs: float = Field(
        default=1.0, gt=0, description="Base delay for commit retry backoff (doubles each retry)"
    )
    strict_schema_drift: bool = Field(
        default=True,
        description=(
            "When true (default), refuse to boot if Alembic's compare_metadata reports "
            "any diff between the live DB and SQLModel.metadata after "
            "run_startup_migrations(). Self-hosted operators see a clear startup error "
            "('container won't start, drift at column X') rather than silent corruption "
            "on the first request that hits the renamed/missing column. "
            "Set to false to revert to lenient drift handling: startup logs "
            "'schema_drift_detected' and continues. Useful during incremental migrations "
            "or when benign textual drift from legacy migrations is known "
            "(see KNOWN_DRIFT in test_roundtrip.py)."
        ),
    )

    model_config = ConfigDict(extra="forbid")


_database_settings_in_use = DatabaseSettings()


def use_database_settings(settings: DatabaseSettings) -> None:
    """Make ``settings`` the ones this process opens its databases and commits with.

    Connections and sessions are made in many places that hold no settings. Whoever has
    them (the loaded settings.yaml, an ``Engine``) says so here.
    """
    global _database_settings_in_use
    if isinstance(settings, DatabaseSettings):  # not the stand-in of a test
        _database_settings_in_use = settings.model_copy()


def database_settings_in_use() -> DatabaseSettings:
    """What :func:`use_database_settings` was last given; the defaults before that."""
    return _database_settings_in_use


# ============================================================================
# Migration Settings (startup auto-apply behaviour)
# ============================================================================
def _env_auto_apply_destructive() -> bool:
    """Default for auto_apply_destructive, honouring the env override.

    Mirrors the per-field os.getenv convention used throughout this module
    (e.g. CHAOSCYPHER_LLM_PROVIDER). Truthy unless explicitly disabled.
    """
    return os.getenv("CHAOSCYPHER_AUTO_APPLY_DESTRUCTIVE", "true").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


class MigrationsSettings(BaseModel):
    """Startup migration auto-apply behaviour."""

    auto_apply_destructive: bool = Field(
        default_factory=_env_auto_apply_destructive,
        description=(
            "When true (default), startup auto-applies pending migrations "
            "including destructive (tier=manual) ones, after a verified backup. "
            "When false, safe/data-changing migrations still auto-apply but "
            "destructive ones gate to the maintenance flow. Either way a "
            "migration that lists changes to the data first (0026's tag "
            "renames) waits for confirmation. Env override: "
            "CHAOSCYPHER_AUTO_APPLY_DESTRUCTIVE (0/false/no/off disables)."
        ),
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Pagination Settings
# ============================================================================


class PaginationSettings(BaseModel):
    """Pagination configuration for list operations.

    Used by services for consistent pagination across the application.
    """

    default_page_size: int = Field(default=50, ge=1, le=1000, description="Default items per page")
    default_list_limit: int = Field(default=100, ge=1, description="Default limit for list queries")
    max_page_size: int = Field(default=1000, ge=1, le=10000, description="Maximum items per page")
    # Canvas caps (2026-05-19): pre-launch P0. The previous defaults
    # (100k nodes / 300k edges) materialised hundreds of MB of JSON on
    # a single endpoint that runs inside the FastAPI event loop — every
    # other /api/ request stalled until serialisation completed. The
    # canvas renderer struggles past ~5k nodes anyway; operators with
    # legitimate larger views can raise the cap explicitly via
    # settings.yaml.
    canvas_max_nodes: int = Field(
        default=5_000, ge=1000, description="Max nodes for graph canvas bulk endpoint"
    )
    canvas_max_edges: int = Field(
        default=15_000, ge=1000, description="Max edges for graph canvas bulk endpoint"
    )
    max_citation_page_size: int = Field(
        default=100, ge=1, description="Maximum page size for citations"
    )
    workflow_history_limit: int = Field(
        default=10, ge=1, description="Workflow history retention limit"
    )
    trigger_history_limit: int = Field(
        default=100, ge=1, description="How many of its newest runs a trigger's history keeps"
    )
    stats_max_executions: int = Field(
        default=100,
        ge=100,
        le=10000,
        description="Maximum executions to fetch for stats calculation",
    )
    export_page_size: int = Field(
        default=500,
        ge=1,
        le=10000,
        description="Page size used when paginating sources during export",
    )
    graph_list_page_size: int = Field(
        default=1000,
        ge=1,
        le=10000,
        description="Page size used when listing graph nodes/edges in service handlers",
    )
    log_tail_lines: int = Field(
        default=2000,
        ge=100,
        le=100000,
        description="Default number of log lines returned by the logs service",
    )
    default_search_results: int = Field(
        default=10,
        ge=1,
        le=1000,
        description="Default result limit for search operations (keyword, semantic, hybrid)",
    )
    extraction_tasks_page_size: int = Field(
        default=20,
        ge=1,
        le=1000,
        description="Default page size for extraction task listings",
    )
    workflow_executions_fetch_limit: int = Field(
        default=10_000,
        ge=1,
        description="Max workflow execution records returned by the bulk fetch endpoint.",
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Graph Settings (Commit & Template Defaults)
# ============================================================================


class GraphSettings(BaseModel):
    """Graph commit and template configuration.

    Centralizes system template IDs, default relationship types,
    and inverse relationship mappings used during source commits.
    """

    # Default templates
    default_node_template: str = Field(
        default="system_template_item",
        description="Fallback node template when no specific type matches",
    )
    default_edge_template: str = Field(
        default="system_template_link",
        description="Fallback edge template for relationships",
    )

    # Default relationship
    default_relationship_type: str = Field(
        default="related_to",
        description="Default relationship type when none specified",
    )
    sourced_from_label: str = Field(
        default="sourced from",
        description="Edge label linking entities to their source document",
    )

    # Inverse relationship map — loaded from domain configs at extraction time.
    # This field exists for user overrides via settings.yaml; the default is empty
    # because each domain .jsonld provides its own inverse_relationships section.
    inverse_relationship_map: dict[str, str] = Field(
        default={},
        description="User overrides for inverse relationship types (domain configs provide defaults)",
    )

    resolve_identities: bool = Field(
        default=True,
        description=(
            "Run the identity resolver over the graph after every commit: nodes that are one "
            "entity under two names are merged, aliases that name another node are moved, and "
            "family edges whose justification names someone else are flagged for review "
            "(services.graph.resolution). On by default since 2026-10-06 (the resolved Book One "
            "graph was level on the panel and the holdout with every real split fixed). Part of "
            "the graph recipe: the benchmark keys its graph cache on it."
        ),
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Cache Settings (LLM responses and embeddings)
# ============================================================================


_CACHE_DEFAULT_MAX_BYTES = 2 * 1024**3
"""Default size cap of each cache (2 GB, decided 2026-10-06)."""

_CACHE_MIN_MAX_BYTES = 16 * 1024**2
"""Smallest cap a cache accepts (16 MB): below it eviction would thrash."""


class CacheStoreSettings(BaseModel):
    """One cache (completions or embeddings): whether it serves and stores, and how big it may grow."""

    enabled: bool = Field(
        default=True,
        description=(
            "Serve hits and store misses. Off stops both reads and writes for providers built "
            "afterwards; the store and its stats are kept."
        ),
    )
    max_bytes: int = Field(
        default=_CACHE_DEFAULT_MAX_BYTES,
        ge=_CACHE_MIN_MAX_BYTES,
        description="Size cap in bytes; least-recently-hit entries are evicted past it.",
    )
    require_hit: bool = Field(
        default=False,
        description=(
            "Replay mode: a miss is refused instead of calling the model (the benchmark's "
            "--replay sets it so a pack's graph rebuilds from its store alone)."
        ),
    )

    model_config = ConfigDict(extra="forbid")


class CacheSettings(BaseModel):
    """The LLM response and embedding caches (the public Cache page under getting-started documents them).

    Pinned decoding is the product default, so a completion is a function of
    (model build, input, decoding) and can be served again; embeddings are
    deterministic. The stores live under the data directory (never the
    platformdirs cache dir) so the same Docker mount carries them.
    """

    dir: str | None = Field(
        default=None,
        description="Directory of the cache files; <data_dir>/cache/llm when unset.",
    )
    completions: CacheStoreSettings = Field(
        default_factory=CacheStoreSettings,
        description="The completion cache: pinned chat and extraction answers.",
    )
    embeddings: CacheStoreSettings = Field(
        default_factory=CacheStoreSettings,
        description="The embedding cache: vectors per (model build, text).",
    )
    model_build_timeout: float = Field(
        default=5.0,
        gt=0,
        description=(
            "Seconds to wait for an Ollama server to say which build of a model it serves. "
            "Past it the call bypasses the cache; raise it for a loaded server."
        ),
    )

    model_config = ConfigDict(extra="forbid")

    def resolved_dir(self, data_dir: str | Path) -> Path:
        """Where the cache files live: ``dir`` when set, else ``<data_dir>/cache/llm``."""
        return Path(self.dir) if self.dir else Path(data_dir) / "cache" / "llm"


# ============================================================================
# GraphRAG Settings
# ============================================================================


class GraphRAGProfileRule(BaseModel):
    """When a named profile applies: an exact chat model, a parameter-size band, a corpus domain.

    Every given condition must hold; the first rule that matches wins
    (``GraphRAGSettings.profile_rules`` is read in order, so the most specific
    rule goes first). A rule with no condition matches everything.
    """

    profile: str = Field(description="A key of GraphRAGSettings.profiles")
    model: str | None = Field(
        default=None,
        description="The chat model this rule is for, as the provider names it (e.g. 'gemma4:31b')",
    )
    min_params_b: float | None = Field(
        default=None, ge=0, description="Lowest parameter count, in billions, inclusive"
    )
    max_params_b: float | None = Field(
        default=None, ge=0, description="Highest parameter count, in billions, exclusive"
    )
    domain: str | None = Field(
        default=None,
        description=(
            "The corpus domain: the packs' label extraction records (e.g. 'literary', "
            "'historical+literary'; 'generic' is the floor alone). Matches the label exactly "
            "or any one of its packs, so 'literary' also holds for 'historical+literary'"
        ),
    )

    model_config = ConfigDict(extra="forbid")


RESOLUTION_FIELDS: frozenset[str] = frozenset(
    {"profiles", "profile_rules", "shape_levers", "router"}
)
"""The GraphRAG fields that decide which levers run, which no lever bundle may set.

A model profile (``profiles``) and a shape bundle (``shape_levers``) both
refuse them: ``graphrag_profiles`` reads this set, and so does the
``shape_levers`` validator.
"""


class GraphRAGSettings(BaseModel):
    """GraphRAG search tuning parameters.

    Controls the behavior of the graphrag_search tool, which fuses
    Personalized PageRank graph traversal with vector/keyword search.
    """

    seed_similarity_threshold: float = Field(
        default=0.3,
        ge=0.0,
        le=1.0,
        description="Minimum cosine similarity for an entity to qualify as a PPR seed",
    )
    ppr_top_k: int = Field(
        default=20,
        ge=1,
        description="Number of top PPR-scored entities to include in graph context",
    )
    ppr_damping: float = Field(
        default=0.85,
        ge=0.0,
        le=1.0,
        description="PPR damping factor (higher = more exploration away from seeds)",
    )
    max_triples: int = Field(
        default=40,
        ge=10,
        description="Maximum triples to include in graph context summary",
    )
    vector_overfetch_multiplier: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Multiplier for vector search overfetch (fetch N*multiplier, filter to N seeds)",
    )
    max_graph_nodes: int = Field(
        default=50000,
        ge=1000,
        description="Maximum graph nodes to load for PPR (skip PPR if graph exceeds this)",
    )
    chunk_limit: int = Field(
        default=10,
        ge=1,
        description=(
            "Document chunks a graphrag_search (and the hybrid arm alone) returns into "
            "the chat context: the tool schema's default limit, the benchmark's chat "
            "budget and the pins' fingerprint all read this one field (2026-10-05; it "
            "was the literal 10 in each of them)."
        ),
    )
    vector_reserve: int = Field(
        default=10,
        ge=0,
        description=(
            "The hybrid (semantic + keyword) arm's top-N chunks are kept in the "
            "graphrag_search budget: each one rank fusion dropped replaces the "
            "lowest-ranked kept chunk outside the reserve, a provenance-only chunk "
            "first. 0 keeps whatever fusion ranks. At N equal to chunk_limit (the "
            "default, 10 of 10) every slot is the hybrid arm's while it has that many "
            "hits: graphrag_search returns exactly hybrid search's chunks, and a "
            "chunk only the graph found enters only when the hybrid arm comes up "
            "short (the graph then adds its entity and relationship lines, not "
            "chunks). Below chunk_limit, chunk_limit - N slots go to rank fusion, "
            "where provenance chunks compete. 8 of 10 was set by the Book One "
            "retrieval sweep (internal/benchmarks/tools/retrieval_mode_check.py, "
            "2026-10-02); 10 of 10 by the Phase 2 panel of 2026-10-04/05: up on all "
            "five models against 8, median +4, held without the noisy questions and "
            "on a blind holdout set, with the gain in multi-hop questions. That panel "
            "ran before the reserve was honoured whole (audit R5, 2026-10-06); the "
            "re-run at a true temperature 0 measures 8 against 10 again."
        ),
    )
    # How the graph is handed to the chat model (2026-10-02). The Book One
    # review found eleven of twelve graph-question misses had the facts in the
    # context: every edge of the top PageRank nodes, up to 200 lines of bare
    # names and triples before the documents, and the model did not use them.
    # The defaults are the variant the review settled on (Gemma 4 31B, seven
    # cumulative variants, each run twice where it mattered): connected triples
    # capped at 40, descriptions, seed paths, the explanation line, keyword
    # seeds, seed-ranked chunks, the question gate, citations asked, documents
    # first. Three more graph questions right of forty, flat elsewhere, a
    # fifth less context; paths_to_top added runtime and nothing else.
    triple_selection: Literal["all_edges", "connected"] = Field(
        default="connected",
        description=(
            "Which edges of the top PageRank nodes become relationship lines: "
            "all_edges (every edge, in node order) or connected (edges between the "
            "top nodes, or touching a seed entity, ranked by the higher endpoint's "
            "PageRank), capped by max_triples either way."
        ),
    )
    entity_descriptions: bool = Field(
        default=True,
        description=(
            "Put each entity's extracted description on its line (name: description), "
            "kept to entity_description_chars."
        ),
    )
    entity_description_chars: int = Field(
        default=400,
        ge=20,
        description=(
            "Characters kept of an entity description (400 and sentence-bounded since "
            "2026-10-09: the one lever that moved the panel, decision 18)."
        ),
    )
    seed_paths: bool = Field(
        default=True,
        description=(
            "List the relation chains (up to two hops over the fetched edges) between "
            "the seed entities the query matched, before the relationship lines."
        ),
    )
    max_paths: int = Field(default=10, ge=1, description="Paths listed when seed_paths is on.")
    explain_lines: bool = Field(
        default=True,
        description=(
            "Open the rendered context with one sentence saying what the graph lines are "
            "(entities, paths, relationships) and that the documents follow."
        ),
    )
    graph_block_last: bool = Field(
        default=True,
        description="Render the documents first and the graph lines after them.",
    )
    question_gate: bool = Field(
        default=True,
        description=(
            "Keep only the entities and relationships that share a significant word with the "
            "query (seed entities and their edges always stay)."
        ),
    )
    ask_for_citations: bool = Field(
        default=True,
        description=(
            "The benchmark's grounded-chat prompt asks for the app's citation markers "
            "([[cite:Cn:Sm|filename]]) after each claim, as the app's system prompt does."
        ),
    )
    answer_policy: bool = Field(
        default=True,
        description=(
            "Add the grounded answer policy (services.chat.engine.constants."
            "GROUNDED_ANSWER_POLICY) to the app's system prompt and the benchmark's "
            "grounded-chat prompt: every line of the context is evidence, never decline "
            "after naming a candidate, name variants are one person, join facts across "
            "passages, answer every part. Prompt-only: it changes no retrieval and no "
            "pin. On since 2026-10-05: 59% of the panel's misses were declines with the "
            "fact in the context; the policy was up on all five panel models (median "
            "+3.5 of ~105 with repeats) and on all five on the frozen holdout (+2 of 22)."
        ),
    )
    paths_to_top: bool = Field(
        default=False,
        description=(
            "With seed_paths: also list one-hop chains from each seed entity to the other "
            "top PageRank entities (a question that names one person reaches its neighbours)."
        ),
    )
    keyword_seeds: bool = Field(
        default=True,
        description=(
            "Entities whose name or alias matches the query by keyword search seed PageRank "
            "too, ahead of the vector matches (an exact surname always seeds). A match is a "
            "whole naming word, possessives folded and titles left out (the name rule's "
            "words): 'Andrew's' seeds Prince Andrew, 'prince' alone seeds nobody."
        ),
    )
    dedupe_graph_lines: bool = Field(
        default=False,
        description=(
            "Drop a relationship line a path line already states, and keep one line of a "
            "generic symmetric relation stated in both directions (A interacts_with B, B "
            "interacts_with A), before the max_triples cap, so the cap fills with distinct "
            "facts."
        ),
    )
    generic_relations_last: bool = Field(
        default=False,
        description=(
            "Rank relationship lines whose relation says little (interacts_with, "
            "related_to, references, associated_with, mentions: the catch-alls the "
            "extraction prompt calls generic) after the specific ones before the "
            "max_triples cap, so the cap keeps spouse_of over interacts_with."
        ),
    )
    include_unevidenced_edges: bool = Field(
        default=False,
        description=(
            "Let relationships no cited sentence states (flagged unevidenced by the "
            "extraction's evidence filter, which keeps them rather than deleting them) into "
            "the graph context: PageRank, the paths and the relationship lines, ranked after "
            "every evidenced line before the max_triples cap. Off by default: the chat reads "
            "only relationships a sentence of the source states."
        ),
    )
    entity_aliases: bool = Field(
        default=False,
        description=(
            "Show an entity's stored aliases on its line (Lise Meinen (also: Lise, the "
            "little princess): ...), so a question that names someone by another name "
            "finds them."
        ),
    )
    clean_descriptions: bool = Field(
        default=True,
        description=(
            "Entity descriptions drop a sentence whose content words are all in a kept "
            "one (merged entities carry one per mention; counted as "
            "descriptions_dropped) and end at a sentence boundary within "
            "entity_description_chars instead of mid-word (400 and sentence-bounded "
            "since 2026-10-09: the one lever that moved the panel, decision 18)."
        ),
    )
    relationship_evidence: bool = Field(
        default=False,
        description=(
            "Mark a relationship or path step with [C3:S2] when a sentence of the "
            "retrieved documents names both of its entities, so the model can check "
            "the fact in the text and cite it."
        ),
    )
    question_entities_first: bool = Field(
        default=False,
        description=(
            "Entities the question names (a naming word of the query, titles left out, is "
            "a naming word of the label or an alias: the keyword seeds' rule), and the "
            "lines touching them, rank before the rest before the "
            "max_triples cap, and seed paths join only named seeds when two or more are "
            "named: a city that became a seed through its description no longer leads the "
            "graph block."
        ),
    )
    rank_chunks_by_seeds: bool = Field(
        default=True,
        description=(
            "Order the returned chunks by how many seed entities each mentions (stable: the "
            "fusion order breaks ties), so the chunk naming both people the question asks "
            "about comes first."
        ),
    )

    # Question shapes (2026-10-09, the graph-native retrieval spec): the router names a
    # question's shape and ``apply_shape_levers`` runs that shape's bundle on top of the
    # model's profile; the walk, aggregate and evidence levers are what the bundles set.
    router: Literal["off", "rules", "llm", "rules_then_llm"] = Field(
        default="rules",
        description=(
            "How graphrag_search decides a question's shape (lookup, aggregate, path, "
            "global): off is today's assembly for every question; rules (the default since "
            "2026-10-19: the shape the chat panel measured ahead on four graph builds, with "
            "no extra model call) decides the clear cases from the question's named entities "
            "and cue words and leaves the rest as lookup; llm asks the chat model once (a "
            "short JSON answer, temperature 0); rules_then_llm asks the model only when the "
            "rules abstain. The shape sets the budget and the rendering (shape_levers), never "
            "whether the graph is used."
        ),
    )
    shape_levers: dict[str, dict[str, Any]] = Field(
        default_factory=lambda: {
            "aggregate": {"vector_reserve": 4, "evidence_chunks": 6},
            "path": {"vector_reserve": 4, "evidence_chunks": 6},
            "global": {"vector_reserve": 4, "evidence_chunks": 2},
        },
        description=(
            "Lever values applied on top of the model's profile for one question shape "
            "(aggregate, path, global; lookup runs the profile as is): a bundle may set "
            "any field but router, shape_levers, profiles, profile_rules and the fields "
            "read before the shape is known (PRE_SHAPE_FIELDS: the seeds' and PageRank's). "
            "The shipped bundles free chunk slots for the chunks the graph block cites."
        ),
    )

    @field_validator("shape_levers")
    @classmethod
    def _known_shapes_and_levers_only(
        cls, v: dict[str, dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """Refuse a bundle the retrieval could not run: an unknown shape, or a field no shape may set.

        A key that is no question shape (``paht``) would never run; a lever
        that is no field, a resolution field (:data:`RESOLUTION_FIELDS`) or a
        field read before the shape is known (:data:`PRE_SHAPE_FIELDS`) would
        fail or split the call. Refused here, when configured, never
        mid-retrieval. A value the field rejects is caught when the bundle is
        applied (``apply_shape_levers``; the pipeline then records the fault
        ``shape_levers`` and runs on the base settings).
        """
        unknown = sorted(set(v) - set(SHAPE_NAMES))
        if unknown:
            msg = (
                f"GraphRAG shape_levers keys {', '.join(map(repr, unknown))} are not question "
                f"shapes; expected one of {', '.join(SHAPE_NAMES)}"
            )
            raise ValueError(msg)
        allowed = set(cls.model_fields) - RESOLUTION_FIELDS - set(PRE_SHAPE_FIELDS)
        for shape, bundle in v.items():
            bad = sorted(set(bundle) - allowed)
            if bad:
                msg = (
                    f"GraphRAG shape_levers[{shape!r}] may not set {', '.join(map(repr, bad))}: "
                    "a bundle sets the levers read after the shape is known, never a resolution "
                    "field, a field read before the shape (PRE_SHAPE_FIELDS) or an unknown name"
                )
                raise ValueError(msg)
        return v

    evidence_chunks: int = Field(
        default=0,
        ge=0,
        description=(
            "Chunks the rendered graph block cites (an aggregate row's or a walk hop's "
            "evidence sentence) that enter the chunk budget by right, ahead of the "
            "provenance and hybrid arms, so every [Cn:Sm] marker on a graph line resolves. "
            "0 keeps today's chunk sets; the shipped shape_levers raise it for aggregate and path."
        ),
    )
    max_hops: int = Field(
        default=3,
        ge=1,
        le=4,
        description="Longest relation chain a walk between two named entities may have.",
    )
    max_walks: int = Field(
        default=6,
        ge=1,
        description=(
            "Walks a path question lists in all, across its pairs of named entities: each "
            "pair's shortest walk first, then the rest shortest first. A walk is a shortest "
            "chain or one a relation longer, never more."
        ),
    )
    aggregate_per_label: int = Field(
        default=12,
        ge=1,
        description=(
            "Rows an aggregate block lists per relation label of one entity before it says "
            "how many more there are."
        ),
    )
    question_aware_descriptions: bool = Field(
        default=True,
        description=(
            "Within entity_description_chars, put the description's sentences that share a "
            "word with the question first (stable), then the rest in stored order, so a cast "
            "question sees the sentence naming the children before the one about temperament. "
            "On by default since 2026-10-19 (measured with router=rules on the chat panel)."
        ),
    )
    question_parts: bool = Field(
        default=False,
        description=(
            "Search the chunk index for each part of a two-part question as well as the whole "
            "(split where 'and' opens a new question: ', and what did he say?'), interleaving "
            "the hits so each part keeps its share of the hybrid arm. A one-part question is "
            "searched once, as before."
        ),
    )

    # Lever profiles (2026-10-05): the shapes a chat model answers best with differ by
    # size (the Phase 2 panel: aliases and evidence lines helped the models under
    # 27B and cost the largest), so a named bundle of lever values can be bound to a
    # model, a size band or a corpus domain. ``resolve_graphrag_profile`` applies it.
    profiles: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description=(
            "Named bundles of GraphRAGSettings field values (levers: vector_reserve, "
            "chunk_limit, entity_aliases, clean_descriptions, relationship_evidence, "
            "question_entities_first, dedupe_graph_lines, generic_relations_last, "
            "answer_policy, ...). A profile may set any field but profiles, "
            "profile_rules, shape_levers and router."
        ),
    )
    profile_rules: list[GraphRAGProfileRule] = Field(
        default_factory=list,
        description=(
            "Which profile applies to which chat model, in order: exact model, then "
            "parameter-size band, then domain (put the most specific first). No match: "
            "the plain settings."
        ),
    )

    # validate_assignment: a lever set after construction (a sweep override, a
    # profile, a test) is checked like one passed in, so
    # ``triple_selection = "conected"`` raises instead of running all_edges
    # under its own pin fingerprint (audit R9).
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


# ============================================================================
# Search Settings
# ============================================================================


class SearchSettings(BaseModel):
    """Search repository configuration.

    Used by SearchRepository for vector search operations.
    """

    max_search_results: int = Field(
        default=100, ge=1, description="Maximum search results to return"
    )
    vector_dimensions: int = Field(
        default=1024,
        ge=1,
        description=(
            "Dimensions the vector index stores. A model whose native size is larger is "
            "cut to this many (Matryoshka truncation) and re-normalised to unit length, "
            "and the provider logs the cut (embedding_mrl_truncation); a model whose "
            "vectors are shorter is refused. Benchmark reference packs index at the "
            "embedder's native size instead (benchmark.reference.embedder_dimensions)."
        ),
    )
    max_elements: int = Field(
        default=100000, ge=1000, description="Maximum number of vectors in vector search index"
    )
    fulltext_language: str = Field(
        default="en", description="Language for full-text search indexing"
    )
    enable_auto_embedding: bool = Field(
        default=False,
        description=(
            "Run the shipped 'Auto-Embed on Node Create' trigger after an import. An import "
            "embeds its nodes itself; the trigger embeds those left without a vector."
        ),
    )
    min_similarity_threshold: float = Field(
        default=0.55,
        ge=0.0,
        le=1.0,
        description="Minimum cosine similarity for vector search results",
    )
    enable_vector_search: bool = Field(default=True, description="Enable vector similarity search")

    # ---- Re-ranking settings (CrossEncoder) ----
    enable_rerank: bool = Field(
        default=True,
        description="Use CrossEncoder to re-rank search_chunks results by relevance",
    )
    rerank_model_name: str = Field(
        default="Alibaba-NLP/gte-reranker-modernbert-base",
        description="HuggingFace cross-encoder model ID for reranking (149M params, ~600MB)",
    )
    rerank_candidate_multiplier: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Fetch limit * this multiplier candidates from search, then rerank down to limit",
    )
    rerank_cache_dir: str | None = Field(
        default=None,
        description="Directory to cache reranking models (None = HuggingFace Hub default via HF_HOME)",
    )
    rerank_min_candidates: int = Field(
        default=15,
        ge=5,
        le=100,
        description="Minimum candidates to fetch for reranking, regardless of requested limit",
    )
    search_chunks_min_limit: int = Field(
        default=5,
        ge=1,
        le=50,
        description="Minimum chunks returned to the LLM from search_chunks",
    )
    result_preview_chars: int = Field(
        default=100,
        ge=10,
        description="Max chars for search result label previews.",
    )

    # Frontend-facing search defaults (PR3-A) — exposed via /api/v1/settings/public
    default_result_limit: int = Field(
        default=10,
        ge=1,
        description="Frontend search default result count.",
    )
    omnibar_entity_limit: int = Field(
        default=10,
        ge=1,
        description="Omnibar entity result cap.",
    )
    omnibar_source_limit: int = Field(
        default=5,
        ge=1,
        description="Omnibar source result cap.",
    )
    debounce_ms: int = Field(
        default=300,
        ge=10,
        description="Search input debounce (ms).",
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Archive Settings (Documentation Archive Loader)
# ============================================================================


class ArchiveSettings(BaseModel):
    """Archive loader configuration.

    Controls extraction limits, format detection, and handler behavior
    for documentation archive source processing (ZIP/TAR.GZ files).
    """

    # Extraction limits
    max_extracted_size_mb: int = Field(
        default=500,
        ge=10,
        le=5000,
        description="Maximum extracted archive size in MB",
    )
    max_files: int = Field(
        default=10000,
        ge=100,
        le=100000,
        description="Maximum number of files to extract from archive",
    )
    max_nesting_depth: int = Field(
        default=3,
        ge=1,
        le=10,
        description=(
            "Maximum archive-within-archive nesting depth. GenericHandler "
            "re-enters the loader registry for any extracted file with a "
            "supported suffix, and .zip/.tar.gz/.tgz are supported -- so "
            "nested archives recurse. max_extracted_size_mb and max_files are "
            "enforced per archive and do NOT compose across levels, meaning "
            "one upload can otherwise authorise unbounded downstream work."
        ),
    )

    # Archive handler walk depth
    # (Phase 3, CLAUDE.md "zero hardcoded config values")
    max_walk_depth: int = Field(
        default=5,
        ge=1,
        description=(
            "Maximum directory depth when walking an extracted archive looking for "
            "a nested documentation root (e.g. mkdocs.yml / index.html inside "
            "docs/_build/html/). Applies to MarkdownHandler and SphinxHTMLHandler. "
            "Equivalent to the previous hardcoded MAX_WALK_DEPTH = 5."
        ),
    )

    # Markdown handler detection thresholds
    # (Phase 3, CLAUDE.md "zero hardcoded config values")
    markdown_min_files: int = Field(
        default=5,
        ge=1,
        description=(
            "Minimum number of Markdown files required for a candidate directory to "
            "pass the MarkdownHandler detection filter. Equivalent to the previous "
            "hardcoded `md_count < 5` check."
        ),
    )
    markdown_min_confidence: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description=(
            "Minimum detection confidence score (0.0-1.0) required for a candidate "
            "directory to pass the MarkdownHandler detection filter. Equivalent to "
            "the previous hardcoded `confidence < 0.5` check."
        ),
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Loader Settings
# ============================================================================


class LoaderSettings(BaseModel):
    """Configuration knobs for individual source loaders.

    Covers Whisper transcription (audio/video loaders) and CSV dialect
    detection. Archive-handler walk depth and Markdown detection thresholds
    live in :class:`ArchiveSettings` since they are archive-specific.

    These values were previously hardcoded literals in the loaders and are
    lifted here so operators can configure them.
    """

    # Whisper transcription settings (audio + video loaders)
    whisper_model_size: str = Field(
        default="base",
        description=(
            "faster-whisper model size used for audio/video transcription. "
            "Common values: tiny, base, small, medium, large. Larger models are "
            "more accurate but slower and require more RAM. "
            "Equivalent to the previous hardcoded WhisperModel('base', ...)."
        ),
    )
    whisper_device: str = Field(
        default="cpu",
        description=(
            "Device to run faster-whisper on. Use 'cpu' (default) for "
            "GPU-free deployments or 'cuda' / 'auto' when a CUDA GPU is available. "
            "Equivalent to the previous hardcoded device='cpu'."
        ),
    )
    whisper_timeout_seconds: int = Field(
        default=600,
        gt=0,
        description=(
            "Hard timeout in seconds for ffmpeg audio conversion / audio extraction. "
            "Prevents a crafted media file from wedging the worker indefinitely. "
            "600 s (10 min) covers any legitimate multi-GB audio/video file. "
            "Equivalent to the previous hardcoded timeout=600."
        ),
    )

    # CSV dialect detection settings
    csv_dialect_sample_bytes: int = Field(
        default=8192,
        gt=0,
        description=(
            "Number of bytes fed to csv.Sniffer for delimiter detection. "
            "8 KiB is the convention used by csvkit, pandas, etc.: large enough "
            "to be statistically meaningful, small enough to avoid reading a full "
            "1-GB CSV twice. Equivalent to the previous hardcoded _SAMPLE_BYTES = 8192."
        ),
    )

    # Encoding detection settings (Phase 4, 2026-05-08)
    encoding_chardet_min_input_size: int = Field(
        default=32,
        ge=1,
        description=(
            "Phase 4 (2026-05-08): minimum input size in bytes for "
            "charset-normalizer + chardet detection. Files smaller than this "
            "skip statistical detection and fall through to Latin-1. Default "
            "lowered from the previous hardcoded 256 to support short legacy-"
            "encoded files (cp1251 Cyrillic / Shift-JIS Japanese)."
        ),
    )
    encoding_chardet_confidence_threshold: float = Field(
        default=0.7,
        ge=0.0,
        le=1.0,
        description=(
            "Phase 4 (2026-05-08): if charset-normalizer's top result has "
            "coherence below this threshold, run chardet as a second-opinion "
            "detector and prefer the higher-confidence result. The coherence "
            "score from charset-normalizer ranges from 0.0 (uncertain) to 1.0 "
            "(highly confident). 0.7 is a conservative threshold that fires "
            "chardet for short inputs where charset-normalizer's statistical "
            "model has too few bytes to be reliable."
        ),
    )

    # File-size guard (2026-05-19): pre-launch P0 to prevent worker OOM
    # when a single multi-GB upload hits a non-streaming parser
    # (pypdf, python-docx, full-text read). nginx caps the upload at the
    # request boundary (10 GB) and FastAPI streams to disk safely, but
    # the loader stage materialises the staged file into RAM at 5-10x
    # disk size for PDF/DOCX. This cap stops the worker from being
    # OOM-killed mid-source — the user gets a typed 400 instead of a
    # stuck `extracting` row. Set None to disable (e.g. trusted-input
    # local CLI runs); production deployments should keep the default.
    max_disk_bytes: int | None = Field(
        default=500 * 1024 * 1024,
        ge=1,
        description=(
            "Maximum on-disk size in bytes that a single file is allowed "
            "to have before it reaches a loader. Files larger than this "
            "are rejected with a LoaderFileTooLargeError BEFORE the "
            "heavyweight parser is invoked, so a malicious or accidental "
            "multi-GB upload cannot OOM the worker. Default 500 MiB. "
            "Set to None to disable the cap (single-user trusted "
            "deployments only)."
        ),
    )
    max_unpacked_bytes: int = Field(
        default=200 * 1024 * 1024,
        ge=1,
        description=(
            "Maximum size in bytes that a document which is a zip inside "
            "(DOCX, PPTX, XLSX, EPUB) may unpack to. Its parser holds the "
            "unpacked parts in memory, and a file of a few hundred kB can "
            "unpack to gigabytes. Holds also when max_disk_bytes is None. "
            "Default 200 MiB."
        ),
    )

    # PDF loader settings (Phase 5b, 2026-05-08)
    pdf_max_pages: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Phase 5b (2026-05-08): maximum number of pages to extract from a "
            "single PDF. When set and the PDF exceeds this cap, pages beyond "
            "the limit are silently skipped and a loader_warnings entry is "
            "attached describing the truncation. Default None (no cap). "
            "Prevents a 10,000-page PDF from wedging a worker indefinitely."
        ),
    )

    # Vision sampling settings (Wave 4-5, 2026-05-23)
    vision_quick_sample_max_pages: int = Field(
        default=20,
        ge=1,
        description=(
            "Wave 4-5 (2026-05-23): cap on the number of pages the vision-LLM "
            "stage processes when ``extraction_depth='quick'``. The work-queue "
            "builder selects cover + last page + N evenly-spaced body pages "
            "and trims to this cap. Default 20 is tight enough that a "
            "400-page book runs in seconds (5%% of pages), but loose enough "
            "to give a representative sample. The pages not selected are "
            "counted via VISION_PAGES_SAMPLED_QUICK_MODE so the Processing "
            "tab can show 'Quick mode: 20 of 400 pages processed' rather "
            "than mistaking the skip for a partial failure. Has no effect "
            "when ``extraction_depth='full'`` — every image page is "
            "processed."
        ),
    )

    # Cost / resource-exhaustion backstop (2026-05-25 review pass 2):
    # per-source full-mode vision-page ceiling. Full mode enqueues one
    # OP_VISION_PAGE LLM task per image page; without a ceiling a pathological
    # multi-thousand-page PDF explodes into thousands of vision-LLM calls. When
    # the page count exceeds this value the source is hard-failed before any
    # vision job is created (zero vision spend). Generous by default (covers
    # large books) so it only trips on clearly-pathological inputs. Has no
    # effect in quick mode — that is already capped by
    # vision_quick_sample_max_pages.
    vision_max_pages: int = Field(
        default=2_000,
        ge=1,
        description=(
            "Maximum image pages a single source may fan out into in full-mode "
            "vision (one OP_VISION_PAGE task each). Sources over this ceiling "
            "are failed before any vision call. Quick mode is capped separately "
            "by vision_quick_sample_max_pages, so this only affects full mode."
        ),
    )

    # OpenAPI loader settings (Phase 5c, 2026-05-08)
    openapi_max_schema_depth: int = Field(
        default=4,
        ge=1,
        description=(
            "Phase 5c (2026-05-08): maximum recursion depth for the OpenAPI "
            "schema walker (_expand_schema). Schemas nested beyond this depth "
            "are summarised as '<schema (depth N reached)>' to prevent "
            "unbounded expansion on deeply nested or self-referential specs. "
            "Default 4 covers the vast majority of real-world API schemas "
            "without runaway recursion."
        ),
    )
    openapi_max_schema_chars: int = Field(
        default=10_000_000,
        ge=1,
        description=(
            "Maximum characters of schema text the OpenAPI schema walker "
            "expands across one spec file. The depth cap alone does not "
            "bound output: a self-referencing object with W properties "
            "expands to W^depth nodes, so a 1.6 KB spec rendered ~800M "
            "characters. Schemas reached after the budget is spent are "
            "summarised as '<schema (expansion budget reached)>'."
        ),
    )

    # XLSX loader settings (2026-10-11)
    xlsx_max_content_chars: int | None = Field(
        default=50_000_000,
        ge=1,
        description=(
            "Maximum characters an XLSX workbook may flatten to. Shared "
            "strings let a few-KB workbook point every cell at one 32,000-"
            "character string, so on-disk size does not bound loader output. "
            "Workbooks over this cap are rejected with a ValidationError. "
            "Set to None to disable."
        ),
    )

    # Phase 6 (2026-05-08): skip-list configurability for archive handlers.
    markdown_skip_files: list[str] = Field(
        default_factory=lambda: ["CHANGELOG.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md"],
        description=(
            "Phase 6 (2026-05-08): filenames skipped by the markdown archive handler "
            "(in addition to .DS_Store and Thumbs.db). Defaults match the previous "
            "hardcoded SKIP_FILES set. Extend to omit additional boilerplate files."
        ),
    )
    markdown_skip_dirs: list[str] = Field(
        default_factory=lambda: [
            "node_modules",
            ".git",
            "__pycache__",
            "venv",
            ".venv",
            "dist",
            "build",
            ".next",
            ".nuxt",
            "coverage",
            ".cache",
            ".idea",
            ".vscode",
        ],
        description=(
            "Directories the Markdown archive handler skips during walk. "
            "Phase 7 audit-remediation (2026-05-09): lifted from the "
            "MarkdownHandler.SKIP_DIRS ClassVar so operators can override "
            "(e.g., to index a docs archive that legitimately stores "
            "content under a default-skipped directory)."
        ),
    )
    sphinx_skip_patterns: list[str] = Field(
        default_factory=lambda: [
            "genindex.html",
            "search.html",
            "searchindex.js",
            "objects.inv",
            "_static/*",
            "_sources/*",
            "_modules/*",
            "_images/*",
            ".buildinfo",
        ],
        description=(
            "File patterns the Sphinx archive handler skips. Phase 7 "
            "audit-remediation (2026-05-09): lifted from the "
            "SphinxHandler.SKIP_PATTERNS ClassVar."
        ),
    )
    archive_skip_dirs: list[str] = Field(
        default_factory=lambda: [
            "node_modules",
            ".git",
            "__pycache__",
            "venv",
            ".venv",
            "dist",
            "build",
            ".next",
            ".nuxt",
            "coverage",
            ".cache",
            ".idea",
            ".vscode",
        ],
        description=(
            "Phase 6 (2026-05-08): directory names skipped by the generic archive "
            "handler. Defaults match the previous hardcoded SKIP_DIRS set."
        ),
    )
    archive_skip_extensions: list[str] = Field(
        default_factory=lambda: [
            ".exe",
            ".dll",
            ".so",
            ".dylib",
            ".pyc",
            ".pyo",
            ".whl",
            ".egg",
            ".egg-info",
            ".class",
            ".jar",
            ".war",
            ".map",
            ".min.js",
            ".min.css",
            ".lock",
        ],
        description=(
            "Phase 6 (2026-05-08): file extensions skipped by the generic archive "
            "handler. Defaults match the previous hardcoded SKIP_EXTENSIONS set."
        ),
    )
    archive_skip_files: list[str] = Field(
        default_factory=lambda: [
            ".DS_Store",
            "Thumbs.db",
            ".gitignore",
            ".gitattributes",
            ".npmrc",
            ".yarnrc",
            "package-lock.json",
            "yarn.lock",
            "pnpm-lock.yaml",
        ],
        description=(
            "Phase 6 (2026-05-08): exact filenames skipped by the generic archive "
            "handler. Defaults match the previous hardcoded SKIP_FILES set."
        ),
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Chunking Settings (Extracted from main app)
# ============================================================================


class ChunkingSettings(BaseModel):
    """Hierarchical chunking configuration.

    Used by ExtractionService for text chunking.

    Research-based defaults (GraphRAG paper, RAG best practices 2025):
    - 900-char small chunks (~225 tokens) for balanced RAG retrieval and extraction
    - 4 chunks per group (~800-900 tokens after overlap) for entity extraction
    - 150-char overlap (~16%) within optimal 10-20% range
    - Larger chunks improve entity co-occurrence and relationship discovery
      while remaining well within Qwen3 30B's 32K context window
    """

    # Small chunks (for RAG retrieval and extraction grouping)
    # tier=basic: these are the 3 knobs most users ever need to touch
    small_chunk_size: int = Field(
        default=900,
        ge=100,
        description="Small chunk size (characters, ~225 tokens)",
        json_schema_extra={"tier": "basic"},
    )
    small_chunk_overlap: int = Field(
        default=150,
        ge=0,
        description="Small chunk overlap (characters)",
        json_schema_extra={"tier": "basic"},
    )
    min_chunk_size: int = Field(
        default=100,
        ge=0,
        description=(
            "Coalesce threshold (characters). Chunks shorter than this are "
            "merged into a neighbor instead of being emitted as their own "
            "row, so natural-prose imports (dialogue, transitions, short "
            "paragraphs) keep all content reaching extraction. Set to 0 to "
            "disable coalescing entirely."
        ),
        json_schema_extra={"tier": "advanced"},
    )
    max_chunk_size: int = Field(
        default=1100,
        ge=100,
        description="Maximum chunk size (hard limit)",
        json_schema_extra={"tier": "advanced"},
    )
    respect_boundaries: bool = Field(
        default=True,
        description="Break at sentence/paragraph boundaries",
        json_schema_extra={"tier": "advanced"},
    )

    # Hierarchical grouping (for entity extraction)
    # 4 chunks x 900 chars = 3600 chars (~900 tokens) — good balance of context and precision
    group_size: int = Field(
        default=4,
        ge=1,
        description="How many small chunks per group",
        json_schema_extra={"tier": "basic"},
    )
    group_overlap: int = Field(
        default=1,
        ge=0,
        description="Overlap between groups (sliding window)",
        json_schema_extra={"tier": "advanced"},
    )

    # Token-budget group sizing for extraction (replaces fixed group_size for extraction)
    target_group_tokens: int = Field(
        default=900,
        ge=200,
        le=4000,
        description="Target content tokens per extraction group. Groups pack chunks until this budget is reached.",
    )

    # Expected output tokens per chunk during entity extraction (initial pass only)
    # Conservative estimate based on real-world data: avg ~1,500, max ~5,000 per chunk
    # Using 2,000 (~33% above average) for initial pass context estimation
    output_tokens_per_chunk: int = Field(
        default=2000,
        ge=500,
        le=10000,
        description="Expected output tokens per chunk for context utilization estimation",
    )

    # Extraction density (domain may override)
    default_extraction_density: float = Field(
        default=1.0,
        ge=0.5,
        le=2.0,
        description="Default extraction density factor. Domains may override. Higher = more entities per chunk.",
    )

    # Text normalization
    normalize_newlines: bool = Field(
        default=True,
        description="Convert single newlines to spaces (recommended for books/PDFs)",
    )

    # Structural noise removal
    normalize_remove_structural_noise: bool = Field(
        default=True,
        description="Pre-strip TOC blocks, repeated headers, structural markers before extraction",
    )

    # Phase 5a: citation correctness
    preserve_original_text_for_citations: bool = Field(
        default=True,
        description=(
            "When True (default), chunk char offsets are recomputed against the text "
            "as it was read from the upload rather than the post-cleaner text, and "
            "that text is kept with the source in the database. Disable this flag "
            "for large-corpus deployments where the database's size is a concern — chunks will "
            "still be produced correctly but citation_offset_method will be 'exact' "
            "relative to cleaned text (the pre-5a behaviour), not the upload."
        ),
        json_schema_extra={"tier": "advanced"},
    )

    # Cost / resource-exhaustion backstop (2026-05-25 review pass 2):
    # per-source full-mode fan-out ceiling. Full-mode extraction enqueues one
    # OP_EXTRACT_CHUNK LLM task per chunk-group; without a ceiling a single
    # pathological upload (default max_upload_bytes is 5 GB) can explode into
    # millions of tasks. When the group count exceeds this value the source is
    # hard-failed before any chunk task is enqueued (zero LLM spend). The
    # default is generous (~36 MB of text / ~10000 LLM calls) so it only trips
    # on clearly-pathological inputs, not real documents — raise it for a
    # genuinely huge single document, or split the document.
    max_groups_per_source: int = Field(
        default=10_000,
        ge=1,
        description=(
            "Maximum hierarchical groups a single source may fan out into in "
            "full-mode extraction (one OP_EXTRACT_CHUNK task each). Sources "
            "over this ceiling are failed before any LLM call. Quick mode is "
            "already capped by analysis.quick_sample_size, so this only affects "
            "full mode."
        ),
        json_schema_extra={"tier": "advanced"},
    )

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    @model_validator(mode="after")
    def _sizes_are_consistent(self) -> ChunkingSettings:
        """Refuse field combinations the chunker cannot honour, at load and on assignment.

        Each field is bounded on its own, but three pairs must also agree,
        and each disagreement used to surface only at chunking time:
        ``small_chunk_size`` above ``max_chunk_size`` made the hard cap cut
        every chunk and drop its tail (silent text loss); an overlap not
        below its size made LangChain raise (small chunks) or gave the
        grouping window a zero or negative step (every import failed, or
        stored no chunks).
        """
        problems = []
        if self.small_chunk_overlap >= self.small_chunk_size:
            problems.append(
                f"small_chunk_overlap ({self.small_chunk_overlap}) must be below "
                f"small_chunk_size ({self.small_chunk_size})"
            )
        if self.small_chunk_size > self.max_chunk_size:
            problems.append(
                f"small_chunk_size ({self.small_chunk_size}) must not exceed "
                f"max_chunk_size ({self.max_chunk_size}); raise max_chunk_size with it"
            )
        if self.group_overlap >= self.group_size:
            problems.append(
                f"group_overlap ({self.group_overlap}) must be below group_size ({self.group_size})"
            )
        if problems:
            msg = "chunking: " + "; ".join(problems)
            raise ValueError(msg)
        return self


# ============================================================================
# Embedding Settings
# ============================================================================


class EmbeddingSettings(BaseModel):
    """Embedding provider configuration.

    Controls which embedding provider and model are used for generating
    vector embeddings throughout the platform (indexing, search, deduplication).

    Supports local CPU inference, Ollama, and cloud providers (OpenAI, Gemini).
    The keys are independent from the chat LLM keys, allowing different
    providers for chat vs. embeddings. Each provider has its own key and its
    own endpoint, so switching provider never sends one vendor's key to
    another; :attr:`api_key` and :attr:`api_base` are the active provider's.
    """

    provider: str = Field(
        default="local",
        description="Embedding provider: local, ollama, openai, gemini",
    )
    model: str = Field(
        default="Qwen/Qwen3-Embedding-0.6B",
        description="Provider-specific model name",
    )
    openai_api_key: SecretStr | None = Field(
        default=None,
        description="API key for OpenAI embeddings (independent from chat)",
    )
    gemini_api_key: SecretStr | None = Field(
        default=None,
        description="API key for Gemini embeddings (independent from chat)",
    )
    ollama_api_base: str | None = Field(
        default=None,
        description="Ollama URL for embeddings only (default: the Ollama instance's URL)",
    )
    openai_api_base: str | None = Field(
        default=None,
        description="Custom OpenAI-compatible endpoint; receives the OpenAI embedding key",
    )
    gemini_api_base: str | None = Field(
        default=None,
        description="Custom Gemini endpoint; receives the Gemini embedding key",
    )
    is_configured: bool = Field(
        default=False,
        description="Whether embedding has been explicitly configured via setup wizard",
    )
    ollama_instance_id: str = Field(
        default="default",
        description="Ollama instance ID for embedding requests",
    )
    ollama_num_ctx: int | None = Field(
        default=None,
        ge=256,
        description=(
            "Context window in tokens for Ollama embedding requests. Empty: 4,096, raised when "
            "a text needs more. A number set here is never raised, and a longer text is refused."
        ),
    )
    allow_model_download: bool = Field(
        default=False,
        description=(
            "Permit the Neuron warmup task to download the local embedding "
            "model from HuggingFace on first boot when the cache is empty. "
            "Default False so a fresh install makes zero outbound HF calls "
            "until the operator opts in."
        ),
    )

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    @property
    def api_key(self) -> SecretStr | None:
        """The active provider's key; None when it has none or needs none."""
        key: SecretStr | None = getattr(self, f"{self.provider}_api_key", None)
        return key

    @property
    def api_base(self) -> str | None:
        """The active provider's custom endpoint, if one is set."""
        base: str | None = getattr(self, f"{self.provider}_api_base", None)
        return base

    @field_validator("ollama_api_base", "openai_api_base", "gemini_api_base")
    @classmethod
    def _validate_api_base(cls, v: str | None) -> str | None:
        """Reject embedding api_base URLs that target cloud-metadata endpoints.

        Same permissive policy as ``OllamaInstance.base_url`` /
        ``LLMSettings.openai_base_url``: loopback/private/LAN http URLs
        stay allowed, cloud-metadata hosts and non-http schemes are
        rejected. The Ollama one outranks the validated
        ``ollama_instances[].base_url`` in the embedding factory and the
        cloud ones receive the API key with every request, so they
        must not be the unvalidated custom-endpoint fields.
        ``None``/empty pass through — the factory treats falsy as unset.
        """
        if not v:
            return v
        return check_server_address(v, EMBEDDING_URL_SETTING)

    @field_serializer("openai_api_key", "gemini_api_key", when_used="always")
    def _serialize_api_keys(self, v: SecretStr | None) -> str | None:
        """Unwrap SecretStr to its raw value (or None) for persistence.

        Same rationale as LLMSettings._serialize_api_keys.
        """
        return v.get_secret_value() if v is not None else None


class ExportSettings(BaseModel):
    """CCX export package metadata defaults."""

    export_package_name: str | None = Field(
        default=None, description="Package name for CCX exports (e.g. 'owner/my-package')"
    )
    export_version: str = Field(default="1.0.0", description="Default package version")
    export_license: str = Field(default="CC-BY-SA-4.0", description="Default package license")
    export_author: str | None = Field(default=None, description="Default package author")
    export_description: str | None = Field(default=None, description="Default package description")
    export_tags: list[str] = Field(default_factory=list, description="Default package tags")
    export_derived_from: dict[str, Any] = Field(
        default_factory=dict, description="Provenance metadata"
    )
    export_dependencies: dict[str, Any] = Field(
        default_factory=dict, description="Package dependencies"
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# CLI Settings (CLI-specific defaults)
# ============================================================================


class CLISettings(BaseModel):
    """CLI-specific configuration defaults.

    Controls CLI server ports and Ollama interaction timeouts used
    by ``chaoscypher serve`` / ``chaoscypher run`` and the CLI context.
    """

    api_port: int = Field(
        default=8081,
        ge=1,
        le=65535,
        description="Default port for the CLI local API server (serve/run commands)",
    )
    ollama_connect_timeout: int = Field(
        default=2,
        ge=1,
        description="Timeout in seconds for checking Ollama connectivity",
    )
    ollama_pull_timeout: int = Field(
        default=600,
        ge=30,
        description="Timeout in seconds for pulling Ollama models",
    )

    # CLI tunables (timeouts, page sizes, concurrency, file I/O) — previously
    # the app-only ``CliSettings`` class, now unioned into core ``CLISettings``
    # (Tier 2 schema unification). ``CliSettings`` remains a back-compat alias
    # in app_config.
    ollama_connect_timeout_seconds: int = Field(
        default=3,
        ge=1,
        description="Timeout for Ollama connectivity probes (cli health/setup commands).",
    )
    setup_ollama_test_timeout_seconds: int = Field(
        default=5,
        ge=1,
        description="Timeout for Ollama connection test in setup wizard.",
    )
    api_test_timeout_seconds: int = Field(
        default=15,
        ge=1,
        description="Timeout for external API key validation (OpenAI, Anthropic, Gemini) in setup.",
    )
    health_check_workers: int = Field(
        default=2,
        ge=1,
        le=16,
        description="Thread pool size for parallel CLI health checks.",
    )
    list_page_size: int = Field(
        default=50,
        ge=1,
        description="Default page size for `node list` / `link list` / etc.",
    )
    search_default_limit: int = Field(
        default=20,
        ge=1,
        description="Default result count for CLI search commands.",
    )
    edge_batch_size: int = Field(
        default=100,
        ge=1,
        description="Page size for fetching edges during node get/delete operations.",
    )
    serve_default_page_size: int = Field(
        default=50,
        ge=1,
        description="Default page size for `chaoscypher serve` /nodes and /edges endpoints.",
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Compose Settings
# ============================================================================


class ComposeSettings(BaseModel):
    """Configuration for the package composition runtime."""

    process_terminate_timeout: int = Field(
        default=5,
        ge=1,
        description="Seconds to wait for a spawned compose server to exit gracefully "
        "before force-killing it",
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Analysis Settings
# ============================================================================


class AnalysisSettings(BaseModel):
    """Analysis sampling configuration.

    Mirrors ``app_config.AnalysisSettings`` so the standalone Engine /
    MCP path can read ``analysis.quick_sample_size`` from
    ``EngineSettings`` directly. ``settings.yaml``'s ``analysis.*``
    block is the single source of truth for both Cortex and MCP.
    """

    quick_sample_size: int = Field(
        default=5,
        ge=1,
        le=100,
        description="Number of groups to sample when analysis_depth='quick'. "
        "Evenly-distributed across the document.",
    )
    extraction_max_input_chars: int = Field(
        default=8000, description="Maximum input characters for extraction"
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Web Settings (HTTP / web-fetch behavior)
# ============================================================================


def _default_user_agent() -> str:
    """The User-Agent the web fetcher sends: product, version and a contact URL.

    Read lazily (``default_factory``) because ``chaoscypher_core.__version__``
    is set by the package ``__init__``, which imports this module.
    """
    from chaoscypher_core import __version__

    return f"ChaosCypher/{__version__} (+https://chaoscypher.com)"


class WebSettings(BaseModel):
    """HTTP / web-fetch behavior (used by adapters/web/search.py and HTTP plugins)."""

    fetch_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        description="HTTP timeout for web scraping (adapters/web/search.py).",
    )
    workflow_http_default_timeout_seconds: float = Field(
        default=60.0,
        gt=0,
        description="Default HTTP timeout for workflow http_request plugin invocations.",
    )
    workflow_http_max_response_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=1024,
        description=(
            "Largest answer, unpacked, the workflow http_request tool reads. A longer one "
            "is dropped and the step reports a failure."
        ),
    )
    max_redirects: int = Field(
        default=10,
        ge=0,
        le=100,
        description=(
            "Max redirect hops the web fetcher will follow before bailing. "
            "Security-sensitive: higher values increase SSRF surface."
        ),
    )
    content_type_detection_window_bytes: int = Field(
        default=2048,
        ge=128,
        le=1_048_576,
        description=(
            "Bytes/chars at the head of a fetched/uploaded payload used for "
            "content-type sniffing (consumed by source normalizer + web_cleaner)."
        ),
    )
    user_agent: str = Field(
        default_factory=_default_user_agent,
        min_length=1,
        description=(
            "User-Agent header the web fetcher sends on every request "
            "(adapters/web/search.py), and the name robots.txt rules are matched "
            "against during a site import. Default: "
            "'ChaosCypher/<version> (+https://chaoscypher.com)'."
        ),
    )
    crawl_delay_seconds: float = Field(
        default=0.5,
        ge=0.0,
        le=60.0,
        description=(
            "Minimum pause between the starts of two requests to one site during a "
            "site import or its discovery. A site's robots.txt Crawl-delay wins "
            "when it is larger."
        ),
    )
    crawl_concurrency: int = Field(
        default=2,
        ge=1,
        le=16,
        description="Maximum requests in flight to one site during a site import.",
    )
    respect_robots_txt: bool = Field(
        default=True,
        description=(
            "Honour the site's robots.txt during a site import: disallowed pages "
            "are skipped and a larger Crawl-delay is used."
        ),
    )
    site_max_pages: int = Field(
        default=500,
        ge=1,
        le=100_000,
        description=(
            "Maximum pages one site import discovers and imports; the crawl "
            "fallback also stops after this many page fetches."
        ),
    )
    site_crawl_max_depth: int = Field(
        default=3,
        ge=0,
        le=10,
        description=(
            "How many links deep the site-import link crawl goes from the given "
            "address (0 = the address alone). Used only when the site publishes "
            "neither llms.txt nor a sitemap."
        ),
    )
    site_max_sitemaps: int = Field(
        default=50,
        ge=1,
        le=1000,
        description=(
            "Maximum sitemap documents (sitemap.xml files and sitemap indexes) one "
            "site discovery fetches. Bounds a sitemap index that lists sitemaps "
            "without end."
        ),
    )
    site_preview_max_pages: int = Field(
        default=25,
        ge=1,
        le=100_000,
        description=(
            "Page fetches a site preview's link crawl may make before it answers "
            "with what it found (marked capped). Only the crawl fallback is "
            "bounded this way: llms.txt and sitemaps are a few fetches. The "
            "import itself crawls up to site_max_pages."
        ),
    )
    site_preview_seconds: float = Field(
        default=10.0,
        gt=0.0,
        le=600.0,
        description=(
            "Seconds a whole site preview may take (robots.txt, llms.txt, sitemaps "
            "and the link crawl together) before it answers with what it found "
            "(marked capped), so the Add Source dialog's check answers quickly."
        ),
    )
    site_preview_max_sitemaps: int = Field(
        default=3,
        ge=1,
        le=1000,
        description=(
            "Sitemap documents a site preview fetches at most (the import itself "
            "fetches up to site_max_sitemaps); past it the preview answers capped."
        ),
    )
    site_preview_document_max_bytes: int = Field(
        default=5 * 1024 * 1024,
        ge=1024,
        le=1024 * 1024 * 1024,
        description=(
            "Largest document a site preview downloads or inflates (default 5 MiB; "
            "the import itself reads up to site_document_max_bytes)."
        ),
    )
    site_run_max_seconds: float = Field(
        default=1800.0,
        gt=0.0,
        le=86_400.0,
        description=(
            "Seconds one site-import run works through pages before it saves its "
            "place and queues the rest as a new run, so a large or slow site never "
            "meets the operations worker's timeout. Keep it below that timeout."
        ),
    )
    site_title_max_chars: int = Field(
        default=120,
        ge=8,
        le=1000,
        description=(
            "Longest site title kept from a site's llms.txt heading or page <title> "
            "(one line, markup and control characters removed); the title reaches "
            "the sources list and MCP clients' agents."
        ),
    )
    site_pages_named_max: int = Field(
        default=5,
        ge=1,
        le=100,
        description=(
            "How many page addresses a site's messages name before 'and N more': "
            "the pages it leaves out, and the ones a check brings back (the web "
            "UI, the CLI and MCP answers)."
        ),
    )
    crawl_delay_max_seconds: float = Field(
        default=5.0,
        ge=0.0,
        le=600.0,
        description=(
            "Largest robots.txt Crawl-delay a site import honours; a larger one is "
            "cut to this. A site preview ignores Crawl-delay for its few fetches."
        ),
    )
    site_preview_debounce_ms: int = Field(
        default=800,
        ge=0,
        le=10_000,
        description=(
            "How long the Add Source dialog waits after the last keystroke in its "
            "URL field before it checks the address for a site to import (ms)."
        ),
    )
    site_document_max_bytes: int = Field(
        default=50 * 1024 * 1024,
        ge=1024,
        le=1024 * 1024 * 1024,
        description=(
            "Largest document a site discovery downloads or inflates (robots.txt, "
            "llms.txt, a sitemap, a crawled HTML page). Default 50 MiB, the "
            "sitemap protocol's uncompressed limit; larger documents are skipped."
        ),
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Backoff Settings (Exponential backoff)
# ============================================================================


class BackoffSettings(BaseModel):
    """Exponential backoff configuration."""

    retry_delays: list[float] = Field(
        default=[2.0, 4.0, 8.0, 16.0],
        description="Backoff delays in seconds for each retry attempt",
    )
    max_seconds: int = Field(default=30, description="Maximum backoff delay in seconds")
    llm_backoff_multiplier: int = Field(
        default=5, description="Multiplier for LLM backoff calculation"
    )
    queue_poller_error_delay: float = Field(
        default=1.0,
        ge=0.0,
        description="Pause (seconds) after a queue poller error before re-entering the poll loop",
    )
    exponential_multiplier: float = Field(
        default=2.0,
        gt=1.0,
        le=10.0,
        description=(
            "Base of exponential backoff growth. 2.0 = doubling each attempt; "
            "1.5 = 50% growth (gentler). Used by workflow step retries; "
            "a commit retried on a busy database always doubles its wait."
        ),
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Retry Settings
# ============================================================================


class RetrySettings(BaseModel):
    """Retry configuration."""

    llm_max_retries: int = Field(default=3, description="Max retries for LLM operations")
    llm_worker_max_tries: int = Field(
        default=5, description="Max tries for LLM worker jobs (includes retries)"
    )
    operations_worker_max_tries: int = Field(
        default=5, description="Max tries for operations worker jobs"
    )
    ai_executor_retries: int = Field(default=2, description="AI executor retry attempts")
    http_max_retries: int = Field(default=4, description="Max retries for HTTP requests")
    extraction_chunk_max: int = Field(
        default=2, description="Max retries for chunk extraction (3 total attempts)"
    )
    extraction_finalize_max: int = Field(
        default=2, description="Max retries for extraction finalization (3 total attempts)"
    )
    structured_extraction_max: int = Field(
        default=5, description="Max retries for structured LLM extraction"
    )
    embedding_max_retries: int = Field(
        default=3,
        ge=0,
        description="Attempts per embedding provider call, the first one included (0 counts as 1).",
    )
    embedding_initial_backoff_seconds: float = Field(
        default=0.5,
        gt=0,
        description="Initial backoff before first embedding-call retry.",
    )
    workflow_rename_max_attempts: int = Field(
        default=10,
        ge=1,
        description="Max retries for workflow rename collisions (services/workflows/management/io.py).",
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Quality Settings (Quality dashboard / analysis tuning)
# ============================================================================


class QualitySettings(BaseModel):
    """Quality dashboard / analysis tuning."""

    top_sources_count: int = Field(
        default=5,
        ge=1,
        description="Number of top-scored sources shown on the quality dashboard.",
    )
    top_cited_entities_limit: int = Field(
        default=10,
        ge=1,
        description="Max entities returned by the top-cited-entities query.",
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Main Engine Settings
# ============================================================================


class EngineSettings(BaseModel):
    """Complete settings for chaoscypher-engine.

    Main application constructs this from its own Settings instance
    and passes to engine services.

    Example:
        # In main app
        from chaoscypher_engine import EngineSettings

        engine_settings = EngineSettings(
            current_database=settings.current_database,
            llm=LLMSettings(
                chat_provider=settings.llm.chat_provider,
                ollama_chat_model=settings.llm.ollama_chat_model,
                # ... all other LLM settings
            ),
            batching=BatchingSettings(
                # ... batching settings
            ),
            source_processing=SourceProcessingSettings(
                entity_deduplication_mode=settings.source_processing.entity_deduplication_mode,
                # ... other source_processing settings
            ),
            chunking=ChunkingSettings(
                small_chunk_size=settings.chunking.small_chunk_size,
                # ... other chunking settings
            )
        )

    """

    # Database context
    current_database: str = Field(default="default", description="Current database name")

    # Nested settings groups
    paths: PathSettings = Field(
        default_factory=PathSettings, description="Path configuration (XDG-compliant)"
    )
    llm: LLMSettings = Field(default_factory=LLMSettings, description="LLM provider configuration")
    batching: BatchingSettings = Field(
        default_factory=BatchingSettings, description="Batch processing configuration"
    )
    source_processing: SourceProcessingSettings = Field(
        default_factory=SourceProcessingSettings, description="Source processing configuration"
    )
    extraction: ExtractionSettings = Field(
        default_factory=ExtractionSettings,
        description="LLM extraction retry and quality configuration",
    )
    chunking: ChunkingSettings = Field(
        default_factory=ChunkingSettings, description="Chunking configuration"
    )
    analysis: AnalysisSettings = Field(
        default_factory=AnalysisSettings,
        description="Analysis sampling configuration (e.g. quick-mode sample size)",
    )
    normalizer: NormalizerSettings = Field(
        default_factory=NormalizerSettings, description="Content normalization configuration"
    )
    pagination: PaginationSettings = Field(
        default_factory=PaginationSettings, description="Pagination configuration"
    )
    database: DatabaseSettings = Field(
        default_factory=DatabaseSettings, description="SQLite connection and retry configuration"
    )
    migrations: MigrationsSettings = Field(
        default_factory=MigrationsSettings,
        description="Startup migration auto-apply behaviour",
    )
    search: SearchSettings = Field(
        default_factory=SearchSettings, description="Search repository configuration"
    )
    embedding: EmbeddingSettings = Field(
        default_factory=EmbeddingSettings, description="Embedding provider configuration"
    )
    graphrag: GraphRAGSettings = Field(
        default_factory=GraphRAGSettings, description="GraphRAG search configuration"
    )
    graph: GraphSettings = Field(
        default_factory=GraphSettings, description="Graph commit and template configuration"
    )
    cache: CacheSettings = Field(
        default_factory=CacheSettings, description="LLM response and embedding caches"
    )
    archive: ArchiveSettings = Field(
        default_factory=ArchiveSettings, description="Archive loader configuration"
    )
    loader: LoaderSettings = Field(
        default_factory=LoaderSettings,
        description="Loader-level knobs (Whisper model/device/timeout, CSV sniffer)",
    )
    chat: ChatSettings = Field(
        default_factory=ChatSettings, description="Chat tool-calling configuration"
    )
    mcp: MCPSettings = Field(default_factory=MCPSettings, description="MCP server settings")
    export: ExportSettings = Field(
        default_factory=ExportSettings, description="CCX export package metadata defaults"
    )
    compose: ComposeSettings = Field(
        default_factory=ComposeSettings, description="Compose runtime configuration"
    )
    cli: CLISettings = Field(
        default_factory=CLISettings, description="CLI-specific defaults (ports, timeouts)"
    )
    web: WebSettings = Field(default_factory=WebSettings, description="HTTP / web-fetch behavior")
    backoff: BackoffSettings = Field(
        default_factory=BackoffSettings, description="Exponential backoff configuration"
    )
    retries: RetrySettings = Field(default_factory=RetrySettings, description="Retry configuration")
    quality: QualitySettings = Field(
        default_factory=QualitySettings, description="Quality dashboard / analysis tuning"
    )

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Export
# ============================================================================

__all__ = [
    "PUBLIC_LEXICON_URL",
    "RESOLUTION_FIELDS",
    "AnalysisSettings",
    "ArchiveSettings",
    "BackoffSettings",
    "BatchingSettings",
    "CLISettings",
    "CacheSettings",
    "CacheStoreSettings",
    "ChatSettings",
    "ChunkingSettings",
    "ComposeSettings",
    "DatabaseSettings",
    "EmbeddingSettings",
    "EngineSettings",
    "ExportSettings",
    "ExtractionSettings",
    "GraphRAGSettings",
    "GraphSettings",
    "LLMSettings",
    "LexiconSettings",
    "LoaderSettings",
    "MCPSettings",
    "MigrationsSettings",
    "NormalizerSettings",
    "OllamaInstance",
    "PaginationSettings",
    "PathSettings",
    "QualitySettings",
    "RetrySettings",
    "SearchSettings",
    "SourceProcessingSettings",
    "WebSettings",
    "hub_address",
    "same_hub",
]
