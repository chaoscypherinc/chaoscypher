# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for the expiring-acknowledgement pip-audit gate (scripts/pip_audit_gate.py).

The gate replaces a hand-kept ``--ignore-vuln`` list whose entries never
expired: the nltk ignore outlived its fix by six weeks, and the ``py`` one
outlived its advisory. The load-bearing behaviour is that an acknowledgement
passes ONLY while its advisory is present and unfixed, so these tests pin
every direction, including the two ways an acknowledgement expires.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest


def _load_gate():
    """Import scripts/pip_audit_gate.py as a module."""
    script_path = Path(__file__).resolve().parents[5] / "scripts" / "pip_audit_gate.py"
    spec = importlib.util.spec_from_file_location("pip_audit_gate", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve their module through sys.modules, so register it first.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


GATE = _load_gate()
ACKS = {"PYSEC-1": GATE.Acknowledgement(package="orjson", reason="never imported")}


def _report(*deps: tuple[str, str, list[dict]]) -> dict:
    """Build a ``pip-audit -f json`` report (the 2.x shape: dependencies + fixes)."""
    return {
        "dependencies": [{"name": n, "version": v, "vulns": vulns} for n, v, vulns in deps],
        "fixes": [],
    }


def _vuln(vid: str, fixes: list[str] | None = None, aliases: list[str] | None = None) -> dict:
    return {"id": vid, "fix_versions": fixes or [], "aliases": aliases or [], "description": ""}


def _verdict(report: dict, acks=ACKS):
    return GATE.classify(GATE.parse_report(report), acks)


def test_acknowledged_advisory_without_a_fix_passes_and_is_reported(capsys) -> None:
    verdict = _verdict(_report(("orjson", "3.11.8", [_vuln("PYSEC-1")])))
    assert not verdict.failed
    assert [f.vuln_id for f, _ in verdict.waiting] == ["PYSEC-1"]
    assert GATE.report(verdict, ACKS) == 0
    assert "ACKNOWLEDGED (1)" in capsys.readouterr().out


def test_acknowledgement_expires_when_a_fix_is_published(capsys) -> None:
    verdict = _verdict(_report(("orjson", "3.11.8", [_vuln("PYSEC-1", ["3.14.0"])])))
    assert verdict.failed
    assert [f.vuln_id for f, _ in verdict.fix_published] == ["PYSEC-1"]
    assert GATE.report(verdict, ACKS) == 1
    assert "bump orjson" in capsys.readouterr().out


def test_acknowledgement_expires_when_the_advisory_disappears() -> None:
    """The nltk / py case: the ignore must not outlive the advisory."""
    verdict = _verdict(_report(("orjson", "3.14.0", [])))
    assert verdict.failed
    assert verdict.stale == ["PYSEC-1"]


def test_unacknowledged_advisory_blocks_even_without_a_fix() -> None:
    """Runtime deps ship, so an unfixable advisory still needs a written reach review."""
    verdict = _verdict(
        _report(("orjson", "3.11.8", [_vuln("PYSEC-1")]), ("lxml", "6.0", [_vuln("PYSEC-9")]))
    )
    assert verdict.failed
    assert [f.vuln_id for f in verdict.unreviewed] == ["PYSEC-9"]


def test_acknowledgement_matches_an_alias() -> None:
    verdict = _verdict(_report(("orjson", "3.11.8", [_vuln("GHSA-x", aliases=["PYSEC-1"])])))
    assert not verdict.failed


def test_acknowledgement_is_scoped_to_its_package() -> None:
    """The same ID on a different package is not covered by the acknowledgement."""
    verdict = _verdict(_report(("other", "1.0", [_vuln("PYSEC-1")])))
    assert [f.package for f in verdict.unreviewed] == ["other"]
    assert verdict.stale == ["PYSEC-1"]


def test_clean_report_passes(capsys) -> None:
    verdict = _verdict(_report(("orjson", "3.14.0", [])), acks={})
    assert GATE.report(verdict, {}) == 0
    assert "no known vulnerabilities" in capsys.readouterr().out


@pytest.mark.parametrize("bad", [None, "x", {"error": "boom"}, {"dependencies": "nope"}])
def test_malformed_report_is_rejected(bad) -> None:
    with pytest.raises(ValueError):
        GATE.parse_report(bad)


def test_main_fails_closed_when_pip_audit_prints_nothing(monkeypatch, capsys) -> None:
    def fake_run(*_a, **_k):
        return subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="network down")

    monkeypatch.setattr(GATE.subprocess, "run", fake_run)
    assert GATE.main() == 2
    assert "failing closed" in capsys.readouterr().err


def test_main_classifies_the_live_audit_output(monkeypatch) -> None:
    """main() wires the subprocess report through parse -> classify -> report."""
    payload = json.dumps(_report(("orjson", "3.11.8", [_vuln("PYSEC-1", ["3.14.0"])])))

    def fake_run(*_a, **_k):
        return subprocess.CompletedProcess(args=[], returncode=1, stdout=payload, stderr="")

    monkeypatch.setattr(GATE.subprocess, "run", fake_run)
    monkeypatch.setattr(GATE, "ACKNOWLEDGED", ACKS)
    assert GATE.main() == 1


def test_every_acknowledgement_has_a_package_and_a_reason() -> None:
    for key, ack in GATE.ACKNOWLEDGED.items():
        assert ack.package.strip(), key
        assert ack.reason.strip(), key


@pytest.mark.skipif(
    "CVE-2026-137940" not in GATE.ACKNOWLEDGED, reason="the pillow acknowledgement is gone"
)
def test_pillow_acknowledgement_holds_nothing_uses_imagemath() -> None:
    """The reach review behind CVE-2026-137940: only Pillow's own code names ImageMath.

    The flaw is in ``PIL.ImageMath``'s integer divide and modulo, whose C half is
    ``PIL._imagingmath``; code could reach either by name. If this fails, a
    dependency or our own code started using the module: review the reach again
    before keeping the acknowledgement.
    """
    import PIL

    pil_dir = Path(PIL.__file__).resolve().parent
    repo = Path(__file__).resolve().parents[5]
    sources = [
        path
        for package in ("core", "cortex", "neuron", "cli")
        for path in (repo / "packages" / package / "src").rglob("*.py")
    ]
    installed = [p for p in pil_dir.parent.rglob("*.py") if pil_dir not in p.parents]
    assert sources
    assert len(installed) > 1000, "scanned the wrong directory"

    named = re.compile(rb"ImageMath|_imagingmath")
    users = [str(p) for p in [*sources, *installed] if named.search(p.read_bytes())]

    assert users == []
    assert b"_imagingmath" in (pil_dir / "ImageMath.py").read_bytes(), "Pillow moved the module"
