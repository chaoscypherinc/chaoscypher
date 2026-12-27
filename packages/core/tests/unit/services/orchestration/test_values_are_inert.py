# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""No setting value can become shell, nginx, supervisor or Valkey syntax.

The templates are rendered again from ``settings.yaml`` at every container start, so a
value with a quote or a newline would run on the next one.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from chaoscypher_core.app_config import PortSettings, QueueSettings, Settings, TLSSettings
from chaoscypher_core.exceptions import ConfigError
from chaoscypher_core.services.orchestration.renderer import list_templates, render_template


_PAYLOADS = [
    "/data/tls'; touch /tmp/x; '",
    "/data/tls; include /etc/passwd",
    "/data/tls\ncommand=sh",
    "/data/$(id)",
    "/data/`id`",
    "/data/%(ENV_HOME)s",
    "/data/a b",
    "/data/{x}",
    "/data/x#y",
    '/data/"x"',
    "/data/x\\y",
]


@pytest.mark.parametrize("payload", _PAYLOADS)
def test_the_renderer_refuses_a_value_with_syntax_in_it(payload: str) -> None:
    settings = Settings()
    # ``model_construct``: a value that got past the model's own check.
    settings.tls = TLSSettings.model_construct(
        **{**TLSSettings().model_dump(), "cert_dir": payload}
    )
    for name in ("supervisord.conf", "nginx-https.conf"):
        with pytest.raises(ConfigError, match="cannot be written"):
            render_template(name, settings)


def test_the_renderer_refuses_extra_valkey_arguments() -> None:
    settings = Settings()
    settings.queue = QueueSettings.model_construct(
        **{**settings.queue.model_dump(), "max_memory": "2gb --enable-debug-command yes"}
    )
    with pytest.raises(ConfigError):
        render_template("valkey-args.txt", settings)


def test_the_shipped_settings_render() -> None:
    for name in list_templates():
        assert render_template(name, Settings())


@pytest.mark.parametrize("payload", [*_PAYLOADS, "relative/tls", "/data/../etc", ""])
@pytest.mark.parametrize(
    "field", ["cert_dir", "nginx_active_conf", "nginx_http_conf", "nginx_https_conf"]
)
def test_a_tls_path_is_absolute_and_plain(field: str, payload: str) -> None:
    with pytest.raises(ValidationError):
        TLSSettings(**{field: payload})


@pytest.mark.parametrize("name", ["../server.crt", "a/b.crt", "/etc/x", "..", ".", "", "a b.crt"])
@pytest.mark.parametrize("field", ["cert_filename", "key_filename"])
def test_a_tls_file_name_is_only_a_name(field: str, name: str) -> None:
    with pytest.raises(ValidationError):
        TLSSettings(**{field: name})


@pytest.mark.parametrize(
    ("model", "values"),
    [
        (QueueSettings, {"max_memory": "2gb --port 1"}),
        (QueueSettings, {"max_memory": "lots"}),
        (QueueSettings, {"maxmemory_policy": "noeviction --port 1"}),
        (PortSettings, {"valkey": 0}),
        (PortSettings, {"web_ui_api": 70000}),
    ],
)
def test_a_bad_value_is_refused_when_it_is_saved(model: Any, values: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        model(**values)


@pytest.mark.parametrize("value", ["2gb", "256mb", "512MB", "1073741824", "0", "100k"])
def test_valkey_sizes_are_accepted(value: str) -> None:
    assert QueueSettings(max_memory=value).max_memory == value


def test_queue_patterns_hold_the_whole_value_and_suit_a_json_schema() -> None:
    r"""The published schema is read as ECMA-262, which has no ``\z``."""
    for field, good in (("max_memory", "256mb"), ("maxmemory_policy", "allkeys-lru")):
        assert getattr(QueueSettings(**{field: good}), field) == good
        with pytest.raises(ValidationError):
            QueueSettings(**{field: good + "\n"})
        assert "\\z" not in QueueSettings.model_json_schema()["properties"][field]["pattern"]
