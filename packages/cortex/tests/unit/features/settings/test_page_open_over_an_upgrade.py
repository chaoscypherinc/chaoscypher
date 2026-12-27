# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A settings page left open over an upgrade can still save.

It sends the whole settings object back, with keys that the upgrade retired.
Each one made the save fail until the page was loaded again.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from chaoscypher_core.app_config import (
    _RETIRED_KEYS,
    get_config_manager,
    get_settings,
    reload_settings,
    set_settings,
)
from chaoscypher_cortex.shared.auth.dependencies import get_current_username


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    original = get_settings()
    directory = tmp_path / "data"
    directory.mkdir()
    monkeypatch.setenv("CHAOSCYPHER_DATA_DIR", str(directory))
    get_config_manager.cache_clear()
    reload_settings()
    from chaoscypher_cortex.app_factory import create_app

    app = create_app()
    app.dependency_overrides[get_current_username] = lambda: "test-user"
    try:
        yield TestClient(app, base_url="http://localhost")
    finally:
        get_config_manager.cache_clear()
        set_settings(original)


def _stored() -> dict[str, Any]:
    path = Path(get_config_manager().settings_path)
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}


def _page_from_before(client: TestClient) -> dict[str, Any]:
    """Every setting as the page has it, with the retired keys an older version sent."""
    page: dict[str, Any] = client.get("/api/v1/settings").json()
    for section, keys in _RETIRED_KEYS.items():
        page[section] = {**page[section], **dict.fromkeys(keys, 7)}
    return page | {"data_dir": "/evil"}


def test_an_old_page_saves_and_the_answer_names_what_is_gone(client: TestClient) -> None:
    data_dir = str(get_settings().data_dir)
    page = _page_from_before(client)
    page["search"]["enable_auto_embedding"] = not page["search"]["enable_auto_embedding"]

    response = client.patch("/api/v1/settings", json=page)

    assert response.status_code == 200, response.text
    answer = response.json()
    changed = page["search"]["enable_auto_embedding"]
    assert answer["settings"]["search"]["enable_auto_embedding"] is changed
    assert _stored().pop("search") == {"enable_auto_embedding": changed}
    assert not set(_stored()) & {*_RETIRED_KEYS, "data_dir"}
    [warning] = [w for w in answer["warnings"] if "no longer exist" in w["message"]]
    assert "timeouts.sqlite_connection" in warning["message"]
    assert "data_dir" in warning["message"]
    assert str(get_settings().data_dir) == data_dir
    # The page takes the answer over: its next save has nothing to leave out.
    again = client.patch("/api/v1/settings", json=answer["settings"])
    assert again.status_code == 200
    assert "no longer exist" not in again.text


@pytest.mark.parametrize("sent", [{"timeouts": {"never_known": 1}}, {"never_known": 1}])
def test_a_key_that_never_was_is_still_refused(client: TestClient, sent: dict[str, Any]) -> None:
    before = _stored()

    response = client.patch("/api/v1/settings", json=sent)

    assert response.status_code in {400, 422}
    assert "never_known" in response.text
    assert _stored() == before
