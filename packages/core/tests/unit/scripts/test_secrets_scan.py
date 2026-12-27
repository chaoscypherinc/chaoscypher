# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for the tree-wide secret scan's engine choice (scripts/secrets_scan.py).

detect-secrets runs everywhere and gitleaks runs beside it where installed: the two disagree,
and until 2026-10-17 a hex fixture only detect-secrets flagged (#775) kept the routine sandbox
red for six nights while the gitleaks-only pre-push hook and GitHub CI stayed green.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest


def _load_scan():
    script_path = Path(__file__).resolve().parents[5] / "scripts" / "secrets_scan.py"
    spec = importlib.util.spec_from_file_location("secrets_scan", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_SCAN = _load_scan()


def _run_main(
    monkeypatch: pytest.MonkeyPatch, *, gitleaks: int | None, detect_secrets: int
) -> tuple[int, list[str]]:
    ran: list[str] = []

    def fake_gitleaks() -> int:
        ran.append("gitleaks")
        assert gitleaks is not None
        return gitleaks

    def fake_detect_secrets(refresh: bool = False) -> int:
        ran.append("detect-secrets")
        return detect_secrets

    monkeypatch.setattr(
        _SCAN.shutil, "which", lambda name: "/bin/gitleaks" if gitleaks is not None else None
    )
    monkeypatch.setattr(_SCAN, "_run_gitleaks", fake_gitleaks)
    monkeypatch.setattr(_SCAN, "_run_detect_secrets", fake_detect_secrets)
    monkeypatch.setattr(sys, "argv", ["secrets_scan.py"])
    return _SCAN.main(), ran


def test_a_clean_gitleaks_scan_does_not_skip_detect_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, ran = _run_main(monkeypatch, gitleaks=0, detect_secrets=1)
    assert ran == ["gitleaks", "detect-secrets"]
    assert code == 1


def test_without_gitleaks_detect_secrets_alone_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    code, ran = _run_main(monkeypatch, gitleaks=None, detect_secrets=0)
    assert ran == ["detect-secrets"]
    assert code == 0


@pytest.mark.parametrize(("gitleaks", "detect_secrets", "want"), [(1, 0, 1), (2, 1, 2), (0, 0, 0)])
def test_the_worst_status_wins(
    monkeypatch: pytest.MonkeyPatch, gitleaks: int, detect_secrets: int, want: int
) -> None:
    assert _run_main(monkeypatch, gitleaks=gitleaks, detect_secrets=detect_secrets)[0] == want


# Notes the files it was handed and the baseline, waits for ``together`` hooks to have begun, and
# exits as the first of its files named "exit-N" says; a drift rewrites its baseline, as the real one.
_FAKE_HOOK = """#!{python}
import sys, time
from pathlib import Path

notes, together = Path({notes!r}), {together}
baseline, files = sys.argv[2], sys.argv[3:]
(notes / Path(baseline).name).write_text("\\n".join([baseline, *files]))
deadline = time.monotonic() + 30
while len(list(notes.iterdir())) < together:
    if time.monotonic() > deadline:
        sys.exit("the chunks do not run side by side")
    time.sleep(0.01)
code = max((int(f.removeprefix("exit-")) for f in files if f.startswith("exit-")), default=0)
if code == 3:
    Path(baseline).write_text("rewritten")
print("chunk said", code)
sys.exit(code)
"""


class _Scan:
    """The scan over made-up files, by a hook that does as they say."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.notes = tmp_path / "notes"
        self.notes.mkdir()
        self.hook = tmp_path / "hook"
        self.baseline = tmp_path / "tracked.baseline"
        self.baseline.write_text("as committed")
        self._monkeypatch = monkeypatch
        monkeypatch.setattr(_SCAN, "BASELINE", self.baseline)
        monkeypatch.setattr(_SCAN, "_CHUNK", 3)
        monkeypatch.setattr(_SCAN.os, "cpu_count", lambda: 2)

    def run(self, files: list[str], *, together: int = 1, refresh: bool = False) -> int:
        self.hook.write_text(
            _FAKE_HOOK.format(python=sys.executable, notes=str(self.notes), together=together)
        )
        self.hook.chmod(0o755)
        self._monkeypatch.setattr(_SCAN, "_preflight", lambda _refresh: (str(self.hook), files))
        return _SCAN._run_detect_secrets(refresh=refresh)

    def chunks(self) -> list[list[str]]:
        """What each hook was handed: its baseline, then its files."""
        return [note.read_text().split("\n") for note in self.notes.iterdir()]


@pytest.fixture
def scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Scan:
    if sys.platform == "win32":
        pytest.skip("the fake hook is a script with a #! line")
    return _Scan(tmp_path, monkeypatch)


def test_the_chunks_run_side_by_side_and_leave_no_file_out(scan: _Scan) -> None:
    files = [f"file-{n}" for n in range(10)]
    assert scan.run(files, together=2) == 0
    chunks = scan.chunks()
    assert len(chunks) == 4
    assert sorted(name for _, *names in chunks for name in names) == files
    baselines = {baseline for baseline, *_ in chunks}
    assert len(baselines) == 4  # one each: a hook may rewrite the one it is given
    assert str(scan.baseline) not in baselines


@pytest.mark.parametrize("place", [0, 5, 9])
@pytest.mark.parametrize(
    ("hook_exit", "want", "says"),
    [(1, 1, "potential secrets found"), (3, 0, "have drifted"), (7, 2, "exited 7")],
    ids=["a secret", "line drift", "a broken hook"],
)
def test_what_any_chunk_says_decides(
    scan: _Scan,
    capsys: pytest.CaptureFixture[str],
    place: int,
    hook_exit: int,
    want: int,
    says: str,
) -> None:
    files = [f"file-{n}" for n in range(10)]
    files[place] = f"exit-{hook_exit}"
    assert scan.run(files) == want
    out, err = capsys.readouterr()
    assert says in out + err
    assert f"chunk said {hook_exit}" in out  # the hook's own words name the secret
    assert scan.baseline.read_text() == "as committed"


def test_a_refresh_rewrites_the_tracked_baseline_one_chunk_at_a_time(
    scan: _Scan, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_SCAN, "_normalize_baseline", lambda: None)
    assert scan.run(["exit-3", *(f"file-{n}" for n in range(5))], refresh=True) == 0
    assert scan.baseline.read_text() == "rewritten"
    assert {baseline for baseline, *_ in scan.chunks()} == {str(scan.baseline)}


def _hook_flags(tmp_path: Path, line: str, rel: str = "board.json") -> bool:
    """Whether the real detect-secrets hook, on the committed baseline's filters, flags ``line``."""
    import shutil
    import subprocess
    import sys

    repo = Path(__file__).resolve().parents[5]
    baseline = tmp_path / "baseline.json"
    shutil.copy(repo / ".secrets.baseline", baseline)  # the hook may rewrite its baseline
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{\n" + line + "\n}\n", encoding="utf-8")
    # the hook diffs through git, so it only scans inside a repository
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)  # noqa: S607 - fixed argv
    done = subprocess.run(  # noqa: S603 - the installed hook, fixed argv
        [
            sys.executable,
            "-m",
            "detect_secrets.pre_commit_hook",
            "--baseline",
            str(baseline),
            rel,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "Not a git repository" not in done.stderr, done.stderr
    return "Potential secrets" in done.stdout + done.stderr


DIGEST = (
    "ac715178a3dbc83a3ecd180e79bf81c99013ba2fd151af10343bf1e8e80e4ba6"  # pragma: allowlist secret
)


def test_a_sha256_digest_field_is_not_a_secret(tmp_path: Path) -> None:
    """A generated file's ``*_sha256`` digest (the leaderboard's fixture_sha256) passes the scan."""
    assert not _hook_flags(tmp_path, f'  "fixture_sha256": "{DIGEST}"')


def test_the_same_hex_under_another_key_is_still_flagged(tmp_path: Path) -> None:
    """The digest rule is keyed on the field name, so a hex token elsewhere still trips the scan."""
    assert _hook_flags(tmp_path, f'  "api_token": "{DIGEST}"')


RECIPE = "14edff24a295"  # pragma: allowlist secret


def test_a_scorer_recipe_field_is_not_a_secret(tmp_path: Path) -> None:
    """The leaderboard's ``scorer_recipe`` (12 hex characters, a hash of the scorer) passes the scan."""
    assert not _hook_flags(tmp_path, f'  "scorer_recipe": "{RECIPE}"')


def test_a_short_hex_under_another_key_is_still_flagged(tmp_path: Path) -> None:
    """The recipe rule is keyed on the field name, like the digest rule."""
    assert _hook_flags(tmp_path, f'  "api_secret": "{RECIPE}"')


PASSAGE = (
    '           "context": "base_url=\'http://localhost:11434\',\\n'
    "    api_key='ollama',  # required but ignored\\n)\","  # pragma: allowlist secret
)


def test_a_retrieved_passage_on_the_board_is_not_scanned(tmp_path: Path) -> None:
    """A board row's ``context`` is corpus text retrieved as is, like the corpus file itself."""
    assert not _hook_flags(tmp_path, PASSAGE)


def test_the_same_example_outside_a_passage_is_still_flagged(tmp_path: Path) -> None:
    """The passage rule is keyed on the ``context`` field: the line under another key trips the scan."""
    assert _hook_flags(tmp_path, PASSAGE.replace('"context"', '"settings"'))


CORPUS = "packages/cli/src/chaoscypher_cli/benchmark/data/datasets/ollama_docs/ollama_docs.txt"


def test_a_benchmark_corpus_is_not_scanned_for_placeholder_keys(tmp_path: Path) -> None:
    """A corpus is third-party text measured as is: its docs' ``"your_api_key"`` examples pass."""
    line = 'export OLLAMA_API_KEY="your_api_key"'  # pragma: allowlist secret
    assert not _hook_flags(tmp_path, line, rel=CORPUS)
    assert _hook_flags(tmp_path, line, rel="packages/cli/src/chaoscypher_cli/settings_example.txt")


def test_the_scan_and_the_baseline_exclude_the_same_files() -> None:
    """``_FALLBACK_EXCLUDE`` (files the scan never hands the hook) is the baseline's own list."""
    import json

    repo = Path(__file__).resolve().parents[5]
    filters = json.loads((repo / ".secrets.baseline").read_text(encoding="utf-8"))["filters_used"]
    baseline = next(
        f["pattern"] for f in filters if f["path"].endswith("regex.should_exclude_file")
    )
    assert list(_load_scan()._FALLBACK_EXCLUDE) == baseline
