# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Stopping the all-in-one container must reach the services, not a shell.

supervisord signals the process it started and counts the program as stopped when
that process ends. While every program was ``bash -c 'exec X | log-prefix X'`` that
process was a shell: it died at once, supervisord moved on, and the service was
SIGKILLed with the container, mid-work. Signalling the whole group is no fix: the
shell still dies first, and the log pipe dies under a service that is still writing.

``run-logged`` is the process supervisord starts now. These tests run it for real.
"""

from __future__ import annotations

import configparser
import os
import signal
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from chaoscypher_core.app_config import Settings
from chaoscypher_core.services.orchestration import render_template


_REPO_ROOT = Path(__file__).resolve().parents[6]
_CONFIG = _REPO_ROOT / "packages" / "docker" / "config"

# The programs that hold work or data and must be given time to finish.
_SERVICES = ("nginx", "valkey", "cortex", "neuron")

# A service that needs a moment to finish after SIGTERM, and says so.
_SLOW_SERVICE = """
import os, signal, sys, time
def say(line):
    os.write(1, line + b"\\n")  # print() may not be re-entered from a signal handler
def stop(*_):
    say(b"stopping")
    time.sleep(0.5)
    say(b"work finished")
    sys.exit(3)
signal.signal(signal.SIGTERM, stop)
say(b"ready")
while True:
    time.sleep(0.05)
"""


def _supervisord(settings: Settings | None = None) -> configparser.RawConfigParser:
    parser = configparser.RawConfigParser()
    parser.read_string(render_template("supervisord.conf", settings or Settings()))
    return parser


# Bash's `wait` says 255 as a stop arrives, and the trap runs only after the script has
# looked at that answer. Rare; these make it happen, with the service gone or still there.
_WAIT_SAYS_255 = """
case "$0" in *run-logged.sh) ;; *) return ;; esac
asked=0
wait() {
    [ -n "${child:-}" ] && [ "$1" = "$child" ] || { builtin wait "$@"; return; }
    asked=$((asked + 1))
    if [ "$asked" -eq 1 ]; then FIRST; return 255; fi
    LATER
}
"""
_SERVICE_GONE = _WAIT_SAYS_255.replace("FIRST", 'builtin wait "$1"').replace("LATER", "return 127")
_SERVICE_GONE += """
trap '
    if [ "$asked" -eq 1 ] && [ -z "${stopping:-}" ] && [[ $BASH_COMMAND == *signalled*]* ]]
    then forward_stop; fi
' DEBUG
"""
_SERVICE_THERE = _WAIT_SAYS_255.replace("FIRST", ":").replace("LATER", 'builtin wait "$1"')


@pytest.fixture
def odd_wait(request, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the script the `wait` of the test's parameter (before ``run_logged``)."""
    (tmp_path / "odd-wait.bash").write_text(request.param)
    monkeypatch.setenv("BASH_ENV", str(tmp_path / "odd-wait.bash"))


@pytest.fixture
def run_logged(tmp_path: Path):
    """Start ``run-logged LABEL CMD...`` with ``log-prefix`` on PATH, logs in tmp_path."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_prefix = bin_dir / "log-prefix"  # the image sets the mode, the checkout does not
    log_prefix.write_text((_CONFIG / "log-prefix.sh").read_text())
    log_prefix.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "LOG_PREFIX_DIR": str(tmp_path),
        "RUN_LOGGED_LOCK_DIR": str(tmp_path),
    }
    started: list[subprocess.Popen[str]] = []

    def start(label: str, *cmd: str) -> subprocess.Popen[str]:
        proc = subprocess.Popen(  # noqa: S603 - our own script, fixed argv
            ["bash", str(_CONFIG / "run-logged.sh"), label, *cmd],  # noqa: S607 - bash from PATH
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        started.append(proc)
        return proc

    yield start
    for proc in started:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
        if proc.stdout is not None:
            proc.stdout.close()


def test_sigterm_reaches_the_service_and_its_last_lines_are_kept(run_logged, tmp_path) -> None:
    proc = run_logged("demo", sys.executable, "-c", _SLOW_SERVICE)
    assert proc.stdout.readline() == "[demo] ready\n"

    started = time.monotonic()
    proc.send_signal(signal.SIGTERM)  # what supervisord does: only its direct child
    rest = proc.stdout.read()
    code = proc.wait(timeout=10)

    assert rest == "[demo] stopping\n[demo] work finished\n"
    assert time.monotonic() - started >= 0.5, "ended before the service had finished"
    assert code == 3, "supervisord must see the service's own exit code"
    assert (tmp_path / "demo.log").read_text() == (
        "[demo] ready\n[demo] stopping\n[demo] work finished\n"
    )


def test_a_second_sigterm_does_not_end_the_wait(run_logged) -> None:
    proc = run_logged("demo", sys.executable, "-c", _SLOW_SERVICE)
    proc.stdout.readline()
    proc.send_signal(signal.SIGTERM)
    assert proc.stdout.readline() == "[demo] stopping\n"
    proc.send_signal(signal.SIGTERM)
    assert "work finished" in proc.stdout.read()


def test_a_crash_ends_the_wrapper_so_supervisord_restarts_the_service(run_logged) -> None:
    proc = run_logged("demo", "bash", "-c", "echo out; echo err >&2; kill -9 $$")
    out = proc.stdout.read()
    assert sorted(out.splitlines()) == ["[demo] err", "[demo] out"]
    assert proc.wait(timeout=10) == 128 + signal.SIGKILL


@pytest.mark.parametrize("odd_wait", [_SERVICE_GONE], indirect=True, ids=["gone"])
def test_a_code_lost_to_a_stop_is_reported_as_the_stop(odd_wait, run_logged) -> None:
    """The service was stopped and its own code is unknown: 143, not bash's 255."""
    assert run_logged("demo", "true").wait(timeout=10) == 143


@pytest.mark.parametrize("odd_wait", [_SERVICE_THERE], indirect=True, ids=["there"])
def test_a_service_that_is_still_there_is_waited_for(odd_wait, run_logged) -> None:
    """The 255 is not the service's end: it finishes its work, and its code counts."""
    proc = run_logged("demo", "bash", "-c", "sleep 0.5; echo work finished; exit 3")
    assert "work finished" in proc.stdout.read()
    assert proc.wait(timeout=10) == 3


def test_a_service_that_ends_with_255_keeps_that_code(run_logged) -> None:
    """Only after a stop does a 255 mean that bash lost the service's code."""
    assert run_logged("demo", "bash", "-c", "exit 255").wait(timeout=10) == 255


def test_a_service_that_ends_at_once_keeps_its_exit_code(run_logged) -> None:
    """The signal ends the wrapper's ``wait`` with 143; that is not the service's code."""
    service = "trap 'exit 7' TERM; echo ready; while :; do read -rt 0.01 <> <(:); done"
    codes = set()
    for _ in range(20):
        proc = run_logged("demo", "bash", "-c", service)
        assert proc.stdout.readline() == "[demo] ready\n"
        proc.send_signal(signal.SIGTERM)
        codes.add(proc.wait(timeout=10))
    assert codes == {7}


def test_a_stop_as_the_service_ends_neither_hangs_nor_invents_a_code(run_logged) -> None:
    """Bash can lose a child that ends at the moment a signal interrupts ``wait``.

    ``wait`` then blocked until another child ended, or gave -1, reported as 255.
    """
    service = "import os, time; os.write(1, b'ready\\n'); time.sleep(0.02); os._exit(7)"

    def one(turn: int) -> int:
        proc = run_logged(f"demo{turn % 4}", sys.executable, "-c", service)
        proc.stdout.readline()
        time.sleep(0.012 + (turn % 16) * 0.001)
        proc.send_signal(signal.SIGTERM)
        return proc.wait(timeout=20)

    with ThreadPoolExecutor(4) as pool:
        codes = set(pool.map(one, range(300)))
    assert codes <= {7, 128 + signal.SIGTERM}


def test_the_service_can_be_interrupted(run_logged) -> None:
    """A shell starts background programs with INT and QUIT ignored."""
    show = (
        "import signal as s; print(*(s.getsignal(n) == s.SIG_IGN for n in (s.SIGINT, s.SIGQUIT)))"
    )
    proc = run_logged("demo", sys.executable, "-c", show)
    assert proc.stdout.read() == "[demo] False False\n"


# Listens on a port with a worker beside it, as nginx does: the worker holds the same
# socket, ignores SIGTERM, and is not told when its parent dies.
_SERVICE_WITH_WORKER = """
import os, signal, socket, sys, time
sock = socket.socket()
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sock.bind(("127.0.0.1", int(sys.argv[1])))
sock.listen()
worker = os.fork()
if worker == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    while True:
        time.sleep(60)
os.write(1, f"{os.getpid()} {worker}\\n".encode())
time.sleep(60)
"""


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _start_with_worker(run_logged, port: int) -> tuple[subprocess.Popen[str], list[int]]:
    proc = run_logged("demo", sys.executable, "-c", _SERVICE_WITH_WORKER, str(port))
    line = proc.stdout.readline()
    assert line.startswith("[demo] "), line
    return proc, [int(pid) for pid in line.split()[1:]]


def _running(pid: int) -> bool:
    """Whether the process still runs (a zombie waiting to be reaped does not)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except FileNotFoundError, ProcessLookupError:
        return False
    return stat.rpartition(")")[2].split()[0] not in {"Z", "X"}


def _wait_gone(pids: list[int]) -> list[int]:
    deadline = time.monotonic() + 10
    while (left := [pid for pid in pids if _running(pid)]) and time.monotonic() < deadline:
        time.sleep(0.02)
    return left


def test_a_killed_wrapper_takes_the_service_and_its_children_along(run_logged) -> None:
    """Otherwise the orphan keeps the port and every restart fails with EADDRINUSE."""
    proc, pids = _start_with_worker(run_logged, _free_port())
    proc.kill()
    proc.wait(timeout=10)
    assert _wait_gone(pids) == []


def test_a_restart_finds_the_port_free(run_logged) -> None:
    """Supervisord starts the next one at once; it must wait for the old one to go."""
    port = _free_port()
    for _ in range(5):
        proc, _pids = _start_with_worker(run_logged, port)
        proc.kill()
        proc.wait(timeout=10)
    _start_with_worker(run_logged, port)


def test_a_killed_group_takes_the_service_along(run_logged) -> None:
    """``killasgroup``: what supervisord does when the stop window is over."""
    proc, pids = _start_with_worker(run_logged, _free_port())
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=10)
    assert _wait_gone(pids) == []


def test_a_service_that_dies_leaves_no_children_and_is_reported(run_logged) -> None:
    """A worker holding the log pipe must not keep the wrapper waiting for ever."""
    proc, (service, worker) = _start_with_worker(run_logged, _free_port())
    os.kill(service, signal.SIGKILL)
    assert proc.wait(timeout=10) == 128 + signal.SIGKILL
    assert _wait_gone([worker]) == []


def test_a_wrapper_killed_while_it_starts_leaves_nothing(run_logged, tmp_path) -> None:
    """The kernel tie is set by the child itself, so the wrapper can die before it is."""
    marker = f"cc-start-race-{tmp_path.name}-{os.getpid()}"
    for step in range(40):
        proc = run_logged("demo", sys.executable, "-c", "import time; time.sleep(60)", marker)
        time.sleep(step * 0.001)
        proc.kill()
        proc.wait(timeout=10)

    def left() -> list[int]:
        found = []
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit() and int(entry.name) != os.getpid():
                try:
                    cmdline = (entry / "cmdline").read_bytes()
                except OSError:
                    continue
                if marker.encode() in cmdline:
                    found.append(int(entry.name))
        return found

    deadline = time.monotonic() + 10
    while left() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert left() == []


@pytest.mark.parametrize("name", _SERVICES)
def test_each_service_is_started_through_run_logged(name: str) -> None:
    program = _supervisord()[f"program:{name}"]
    assert program["command"].startswith(f"run-logged {name} "), program["command"]
    assert "|" not in program["command"]
    # Only the wrapper gets TERM (it passes it on); a SIGKILL takes the whole group.
    assert program.get("stopasgroup", "false") == "false"
    assert program["killasgroup"] == "true"


def test_services_stop_after_what_uses_them_and_inside_the_docker_grace() -> None:
    """Cortex and neuron stop together, then valkey, then nginx.

    supervisord stops one group at a time, highest priority number first, and
    waits for it. Were cortex and neuron two groups their windows would add up
    past ``docker_compose_grace_seconds`` and docker would kill valkey.
    """
    settings = Settings()
    conf = _supervisord(settings)
    assert conf["group:app"]["programs"].split(",") == ["cortex", "neuron"]
    assert (
        int(conf["group:app"]["priority"])
        > int(conf["program:valkey"]["priority"])
        > int(conf["program:nginx"]["priority"])
    )

    def window(name: str) -> int:
        return int(conf[f"program:{name}"]["stopwaitsecs"])

    # Room to close down after the drain itself has used its whole budget.
    assert window("cortex") > settings.shutdown.cortex_shutdown_grace_seconds
    assert window("neuron") > settings.shutdown.worker_shutdown_grace_seconds
    assert window("valkey") == settings.shutdown.valkey_shutdown_grace_seconds
    worst = max(window("cortex"), window("neuron")) + window("valkey") + window("nginx")
    assert worst == settings.shutdown.longest_stop_seconds
    assert worst < settings.shutdown.docker_compose_grace_seconds


def test_stop_windows_are_cut_to_fit_the_docker_grace() -> None:
    settings = Settings()
    settings.shutdown.cortex_shutdown_grace_seconds = 300
    settings.shutdown.worker_shutdown_grace_seconds = 20
    conf = _supervisord(settings)
    windows = {n: int(conf[f"program:{n}"]["stopwaitsecs"]) for n in _SERVICES}
    assert windows == {"nginx": 5, "valkey": 10, "cortex": 45, "neuron": 30}


def test_logrotate_runs_in_the_container() -> None:
    program = _supervisord()["program:logrotate"]
    assert "/etc/logrotate.d/chaoscypher" in program["command"]
    assert program["autorestart"] == "true"
    rules = (_CONFIG / "logrotate.conf").read_text()
    assert "/data/logs/*.log" in rules
    # tee keeps the file open, so the file must be emptied in place, not renamed.
    assert "copytruncate" in rules
    assert "maxsize" in rules


def test_ports_come_from_settings_everywhere() -> None:
    settings = Settings()
    settings.ports.web_ui_api = 9191
    settings.ports.valkey = 7373
    conf = render_template("supervisord.conf", settings)
    rendered = conf + "".join(
        render_template(name, settings)
        for name in ("nginx-http.conf", "nginx-https.conf", "valkey-args.txt", "cortex-port.txt")
    )
    assert "8080" not in rendered
    assert "6379" not in rendered
    assert "--port 9191" in conf
    assert conf.count('QUEUE_PORT="7373"') == 2
    assert render_template("cortex-port.txt", settings).strip() == "9191"
