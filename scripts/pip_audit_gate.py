# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Expiring-acknowledgement ``pip-audit`` gate.

Why this exists: the ``security`` step used to run ``pip-audit
--ignore-vuln A --ignore-vuln B``, a hand-kept list with a comment per entry
saying when to drop it. Nothing enforced that comment. The nltk entry
(PYSEC-2026-3740) stayed in the list for six weeks after nltk 3.10.4 fixed it,
silently ignoring the ID in case it came back. And an upstream advisory with
**no published fix** (orjson, 2026-12) could only be cleared by adding yet
another unexpiring entry, or else it held public CI, and with it a release,
red with no action available.

So the ignore list is now data this gate checks against the live audit, and
every acknowledgement carries its own expiry:

* **unacknowledged** advisory → FAIL. Someone has to review its reach and
  either take the bump or acknowledge it below with a reason.
* **acknowledged, no fix published** → REPORT, exit 0. Loud in the output,
  never silent.
* **acknowledged, fix now published** → FAIL. The wait is over: take the bump
  and delete the acknowledgement.
* **acknowledgement whose advisory no longer appears** → FAIL. The package was
  bumped or dropped; delete the stale entry so it cannot hide a regression.

This mirrors ``scripts/npm_audit_gate.py`` (unfixable reported, fixable
blocking, self-clearing), with one difference: Python runtime dependencies
ship in the product, so an unfixable advisory still needs a human's written
reach review before it stops blocking.

Fail-closed: an audit that produces no parseable report (or one without a
``dependencies`` list) exits 2. The gate never vouches for an environment it
could not audit.

Usage:
    uv run python scripts/pip_audit_gate.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Acknowledgement:
    """One reviewed advisory that may pass only while no fix is published."""

    package: str
    reason: str


#: The one list of acknowledged Python advisories (keyed by the ID pip-audit
#: reports, or any of its aliases). Each entry passes only while no fixed
#: version exists. The gate fails as soon as a fix is published or the advisory
#: disappears, so an entry cannot outlive its reason.
ACKNOWLEDGED: dict[str, Acknowledgement] = {
    # orjson: three advisories published 2026-12, no fixed release yet (3.13.0,
    # the newest, is still flagged). orjson is transitive only, through langsmith (LangSmith
    # tracing client) and langgraph-sdk (remote-graph client). ChaosCypher never
    # imports orjson, never enables LangSmith tracing and never uses a remote
    # LangGraph client.
    "PYSEC-2026-4403": Acknowledgement(
        package="orjson", reason="transitive via langsmith/langgraph-sdk; never imported"
    ),
    "PYSEC-2026-4405": Acknowledgement(
        package="orjson", reason="transitive via langsmith/langgraph-sdk; never imported"
    ),
    "PYSEC-2026-4406": Acknowledgement(
        package="orjson", reason="transitive via langsmith/langgraph-sdk; never imported"
    ),
    # pillow: published 2026-12-22, no fixed release yet (13.0.0, the newest, is
    # flagged). The crash (INT32_MIN divided by -1) is in the integer divide and
    # modulo operators of PIL.ImageMath and nowhere else. A crafted TIFF that
    # carries such a pixel CAN be uploaded and opened, but opening, converting,
    # resizing or saving an image never runs ImageMath: only code that imports it
    # does, and neither ChaosCypher nor any installed dependency imports it.
    # test_pillow_acknowledgement_holds_nothing_uses_imagemath checks that on
    # every run, so a later import fails the tests instead of going unseen.
    "CVE-2026-137940": Acknowledgement(
        package="pillow",
        reason="only PIL.ImageMath integer divide/modulo; nothing we ship imports ImageMath",
    ),
}


@dataclass
class Finding:
    """One advisory against one installed package."""

    package: str
    version: str
    vuln_id: str
    aliases: list[str] = field(default_factory=list)
    fix_versions: list[str] = field(default_factory=list)

    def ids(self) -> list[str]:
        """Return the advisory's ID followed by its aliases."""
        return [self.vuln_id, *self.aliases]


@dataclass
class Verdict:
    """The gate's classification of one audit report."""

    unreviewed: list[Finding] = field(default_factory=list)
    waiting: list[tuple[Finding, str]] = field(default_factory=list)
    fix_published: list[tuple[Finding, str]] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        """Return True when anything needs action."""
        return bool(self.unreviewed or self.fix_published or self.stale)


def parse_report(report: object) -> list[Finding]:
    """Turn a ``pip-audit -f json`` report into findings, or raise ValueError."""
    if isinstance(report, dict):
        deps = report.get("dependencies")
    elif isinstance(report, list):  # pip-audit < 2.5 emitted the bare list
        deps = report
    else:
        deps = None
    if not isinstance(deps, list):
        msg = f"report has no 'dependencies' list (got {type(report).__name__})"
        raise ValueError(msg)  # noqa: TRY004 - malformed input, not a type bug
    findings: list[Finding] = []
    for dep in deps:
        findings.extend(
            Finding(
                package=str(dep.get("name", "?")),
                version=str(dep.get("version", "?")),
                vuln_id=str(vuln.get("id", "?")),
                aliases=[str(a) for a in vuln.get("aliases") or []],
                fix_versions=[str(v) for v in vuln.get("fix_versions") or []],
            )
            for vuln in dep.get("vulns") or []
        )
    return findings


def _match(finding: Finding, acks: dict[str, Acknowledgement]) -> str | None:
    """Return the acknowledged key covering ``finding``, if any."""
    for vid in finding.ids():
        ack = acks.get(vid)
        if ack is not None and ack.package.lower() == finding.package.lower():
            return vid
    return None


def classify(findings: list[Finding], acks: dict[str, Acknowledgement]) -> Verdict:
    """Split findings against the acknowledgement list."""
    verdict = Verdict()
    used: set[str] = set()
    for finding in findings:
        key = _match(finding, acks)
        if key is None:
            verdict.unreviewed.append(finding)
            continue
        used.add(key)
        if finding.fix_versions:
            verdict.fix_published.append((finding, key))
        else:
            verdict.waiting.append((finding, key))
    verdict.stale = sorted(set(acks) - used)
    return verdict


def _run_audit() -> object:
    """Run ``pip-audit -f json`` and return the parsed report."""
    proc = subprocess.run(
        [sys.executable, "-m", "pip_audit", "-f", "json", "--progress-spinner", "off"],
        capture_output=True,
        text=True,
        check=False,
    )
    # pip-audit exits 1 whenever it finds anything; the report body is the signal.
    if not proc.stdout.strip():
        msg = f"pip-audit produced no report (exit {proc.returncode}; stderr: {proc.stderr.strip()[-400:]})"
        raise RuntimeError(msg)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        msg = f"could not parse pip-audit JSON: {exc}"
        raise RuntimeError(msg) from exc


def _describe(finding: Finding) -> str:
    aliases = f" ({', '.join(finding.aliases)})" if finding.aliases else ""
    fix = ", ".join(finding.fix_versions) or "none published"
    return f"{finding.package} {finding.version} — {finding.vuln_id}{aliases} — fix: {fix}"


def report(verdict: Verdict, acks: dict[str, Acknowledgement]) -> int:
    """Print the verdict and return the exit code."""
    if verdict.waiting:
        print(
            f"\nACKNOWLEDGED ({len(verdict.waiting)}) — reported, not blocking (no fix published yet):"
        )
        for finding, key in verdict.waiting:
            print(f"  - {_describe(finding)}\n      reason: {acks[key].reason}")
    if verdict.unreviewed:
        print(f"\nUNREVIEWED ({len(verdict.unreviewed)}) — blocking:")
        for finding in verdict.unreviewed:
            print(f"  - {_describe(finding)}")
        print(
            "  Take the bump if a fix exists; otherwise review the reach and add an entry to "
            "ACKNOWLEDGED in scripts/pip_audit_gate.py."
        )
    if verdict.fix_published:
        print(f"\nFIX PUBLISHED ({len(verdict.fix_published)}) — blocking, the wait is over:")
        for finding, key in verdict.fix_published:
            print(f"  - {_describe(finding)}")
            print(f"      bump {finding.package} and delete ACKNOWLEDGED[{key!r}]")
    if verdict.stale:
        print(
            f"\nSTALE ACKNOWLEDGEMENT ({len(verdict.stale)}) — blocking, the advisory no longer appears:"
        )
        for key in verdict.stale:
            print(f"  - {key} ({acks[key].package}): delete it from ACKNOWLEDGED")
    if verdict.failed:
        print("\n[pip-audit-gate] FAIL")
        return 1
    if verdict.waiting:
        print(
            f"\n[pip-audit-gate] PASS: {len(verdict.waiting)} acknowledged advisory(ies) wait on upstream. "
            "They block again the moment a fix is published."
        )
    else:
        print("[pip-audit-gate] PASS: no known vulnerabilities.")
    return 0


def main() -> int:
    """Run the gate and return a process exit code."""
    try:
        findings = parse_report(_run_audit())
    except (RuntimeError, ValueError) as exc:
        print(f"[pip-audit-gate] ERROR: {exc} — failing closed", file=sys.stderr)
        return 2
    return report(classify(findings, ACKNOWLEDGED), ACKNOWLEDGED)


if __name__ == "__main__":
    sys.exit(main())
