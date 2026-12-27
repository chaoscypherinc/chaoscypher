# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The all-in-one's own pages leave the network-access refusal and the setup code alone."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from chaoscypher_core.app_config import Settings
from chaoscypher_core.services.orchestration.renderer import render_template


_PAGES = Path(__file__).resolve().parents[6] / "packages" / "docker" / "config"


@pytest.mark.parametrize("template", ["nginx-http.conf", "nginx-https.conf"])
def test_the_page_of_a_refused_computer_is_not_replaced(template: str) -> None:
    """A 403 on the web app is Cortex's page with the way back; nginx's error page has none."""
    text = render_template(template, Settings())
    block = re.search(r"location / \{(.*?)\n    \}", text, re.DOTALL)
    assert block is not None
    assert "proxy_intercept_errors on;" in block[1]
    replaced = {
        code
        for codes in re.findall(r"^\s*error_page ([\d ]+)/", block[1], re.MULTILINE)
        for code in codes.split()
    }
    assert replaced == {"400", "404", "408", "413", "500", "502", "503", "504"}


def test_the_error_page_shows_no_fragment() -> None:
    """The setup link carries its code after '#', and this page fills a public bug report."""
    page = (_PAGES / "error.html").read_text(encoding="utf-8")
    assert "location.href" not in page
    assert "location.hash" not in page


def test_the_startup_page_hands_the_fragment_on() -> None:
    page = (_PAGES / "startup.html").read_text(encoding="utf-8")
    assert re.search(r"location\.replace\([^;]*\+ location\.hash\)", page)
