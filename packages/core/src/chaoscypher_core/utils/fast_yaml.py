# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``yaml.safe_load`` for our own long files, read by the C parser.

A benchmark's question file has thousands of lines, and one command reads it many times. The
parser written in Python takes a fifth of a second for each reading, libyaml's a tenth of
that. Both build the same plain values. A file from outside goes through
:mod:`chaoscypher_core.utils.untrusted_yaml` instead.
"""

from __future__ import annotations

from typing import Any

import yaml


_LOADER = yaml.CSafeLoader if yaml.__with_libyaml__ else yaml.SafeLoader


def load_yaml(text: str) -> Any:
    """Load one YAML document of plain values.

    Raises:
        yaml.YAMLError: The text is not YAML, or asks for anything but plain values.
    """
    return yaml.load(text, Loader=_LOADER)  # noqa: S506 - both are safe loaders
