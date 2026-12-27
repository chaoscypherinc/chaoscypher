# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Self-tests for CC054 — document text in a model prompt without the untrusted fence.

The rule lives in ``check_unfenced_prompt_text`` inside ``scripts/lint_claude_rules.py``.

Pins:
- each of the four shapes that build a prompt fires on an unfenced value, also through a local;
- fenced text, the person's own words and an assistant message are silent;
- defanging without the fence tags, and the tags without defanging, both fire;
- a listed value is silent, a baseline entry is a warning, and an unlisted one beside it still fires;
- without its baseline file the rule does not run, and no listed value is stale.
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
from typing import Any

import pytest


_REPO_ROOT = Path(__file__).resolve().parents[5]
_WHERE = "packages/core/src/example/tools.py"


def _load_linter() -> Any:
    script_path = _REPO_ROOT / "scripts" / "lint_claude_rules.py"
    spec = importlib.util.spec_from_file_location("lint_claude_rules", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_LINTER = _load_linter()


def _check(source: str, where: str = _WHERE, **lists: Any) -> list[Any]:
    violations: list[Any] = _LINTER.check_unfenced_prompt_text(
        Path(where), ast.parse(source), **{"safe": {}, "gaps": {}, **lists}
    )
    return violations


@pytest.mark.parametrize(
    "source",
    [
        'def f(text):\n    return [{"role": "user", "content": f"Read: {text}"}]\n',
        (
            'def f(chunks):\n    body = "\\n".join(c["content"] for c in chunks)\n'
            '    return {"role": "system", "content": "Read: " + body}\n'
        ),
        'def f(service, titles):\n    service.add_message("c1", role="system", content=titles)\n',
        "def f(template, text):\n    return template.format(document=text)\n",
        "def f(self, text):\n    return self.ENTITY_TEMPLATE.format(text)\n",
        'def f(text):\n    analysis_prompt = f"Read: {text}"\n    return analysis_prompt\n',
        'def build_prompt(text):\n    base = "Read:"\n    base += f"<doc>{text}</doc>"\n    return base\n',
        (
            "def f(parts):\n    out = []\n    for p in parts:\n        out.append(p)\n"
            '    return {"role": "user", "content": "".join(out)}\n'
        ),
        (
            'class A:\n    async def f(self):\n        node = self.graph.get("n1")\n'
            '        return {"role": "user", "content": node.label}\n'
        ),
    ],
    ids=[
        "message",
        "message-through-a-local",
        "stored-message",
        "template",
        "class-template",
        "prompt-variable",
        "prompt-function",
        "appended-parts",
        "repository-read",
    ],
)
def test_an_unfenced_value_fires(source: str) -> None:
    (violation,) = _check(source)
    assert violation.rule == "CC054"
    assert violation.severity == "error"
    assert "_CC054_NOT_DOCUMENT_TEXT" in violation.message


_FENCED = (
    "def f(text):\n"
    '    body = f"{UNTRUSTED_FENCE_OPEN}\\n{neutralize_untrusted_fence(text)}\\n{UNTRUSTED_FENCE_CLOSE}"\n'
    '    return {"role": "user", "content": body}\n'
)


@pytest.mark.parametrize(
    "source",
    [
        _FENCED,
        (
            "def f(text):\n    body, _n = format_chunk_content(text, 'a.txt', 'C0')\n"
            '    return {"role": "user", "content": body}\n'
        ),
        'def f(query):\n    return {"role": "user", "content": f"<query>{query}</query>"}\n',
        'def f(text):\n    return {"role": "user", "content": f"{len(text)} characters"}\n',
        'def f(reply):\n    return {"role": "assistant", "content": reply}\n',
        'def f():\n    return {"role": "system", "content": SYSTEM_PROMPT}\n',
        'def build_prompt(name):\n    msg = f"unknown {name}"\n    raise ValueError(msg)\n',
        'def f(text):\n    label = f"Read: {text}"\n    return label\n',
    ],
    ids=[
        "fenced",
        "chunk-formatter",
        "the-persons-query",
        "a-count",
        "assistant",
        "constant",
        "exception-text",
        "not-a-prompt",
    ],
)
def test_fenced_or_harmless_text_is_silent(source: str) -> None:
    assert _check(source) == []


@pytest.mark.parametrize(
    "source",
    [
        _FENCED.replace("{UNTRUSTED_FENCE_OPEN}", "").replace("{UNTRUSTED_FENCE_CLOSE}", ""),
        _FENCED.replace("neutralize_untrusted_fence(text)", "text"),
    ],
    ids=["defanged-without-tags", "tags-without-defanging"],
)
def test_half_a_fence_fires(source: str) -> None:
    assert [v.severity for v in _check(source)] == ["error"]


def test_a_listed_value_is_silent_and_a_baseline_entry_warns() -> None:
    source = 'def f(text, label):\n    return {"role": "user", "content": f"{text} {label}"}\n'
    entry = "core/src/example/tools.py::f"
    both = {entry: {"text": "a pack's own text", "label": "a pack's own text"}}
    assert _check(source, safe=both) == []

    (gap,) = _check(source, gaps={entry: {"text": "pending", "label": "pending"}})
    assert gap.severity == "warning"
    assert "in the baseline: pending" in gap.message

    # Excusing one value of a prompt does not excuse the next one added to it.
    error, warning = _check(source, gaps={entry: {"text": "pending"}})
    assert (error.severity, warning.severity) == ("error", "warning")
    assert "'label'" in error.message and "'text'" not in error.message


@pytest.mark.parametrize(
    "where",
    [
        "packages/core/tests/unit/test_tools.py",
        "packages/cli/src/chaoscypher_cli/benchmark/tools.py",
        "packages/docs/scripts/tools.py",
        "scripts/tools.py",
    ],
)
def test_other_files_are_out_of_scope(where: str) -> None:
    assert _check('def f(text):\n    return {"role": "user", "content": text}\n', where) == []


def _shipped_files() -> list[tuple[Path, ast.Module]]:
    files = _LINTER.find_python_files([_REPO_ROOT / "packages"])
    return [
        (path, ast.parse(path.read_text(encoding="utf-8")))
        for path in files
        if _LINTER._cc054_key(path) is not None
    ]


def test_no_listed_value_is_stale() -> None:
    """Remove or fence a listed value and its entry must go, so the list never excuses a mistake."""
    found: set[tuple[str, str]] = set()
    for path, tree in _shipped_files():
        scan = _LINTER._PromptScan()
        scan.visit(tree)
        key = _LINTER._cc054_key(path)
        found |= {(f"{key}::{function}", value) for function, value in scan.found}
    listed = _LINTER._CC054_NOT_DOCUMENT_TEXT
    assert {(entry, value) for entry in listed for value in listed[entry]} - found == set()


def test_the_rule_does_not_run_without_its_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = 'def f(text):\n    return {"role": "user", "content": text}\n'
    baseline = tmp_path / "cc054_baseline.json"
    monkeypatch.setattr(_LINTER, "_CC054_BASELINE", baseline)

    def check() -> list[str]:
        _LINTER._cc054_baseline.cache_clear()
        found = _LINTER.check_unfenced_prompt_text(Path(_WHERE), ast.parse(source), safe={})
        return [violation.severity for violation in found]

    try:
        assert check() == []
        baseline.write_text("{}", encoding="utf-8")
        assert check() == ["error"]
        baseline.write_text('{"core/src/example/tools.py::f": {"text": "later"}}', encoding="utf-8")
        assert check() == ["warning"]
    finally:
        _LINTER._cc054_baseline.cache_clear()
