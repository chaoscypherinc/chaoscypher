# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""What is loaded at its first use loads whole, from several threads at once too."""

from __future__ import annotations

import ast
import importlib
import os
from pathlib import Path

import pytest

from chaoscypher_core.testing.entry_points import HEAVY_LIBRARIES, loaded_after
from chaoscypher_core.utils.first_use import FirstUse


GATHERING_PACKAGES = (
    "chaoscypher_core",
    "chaoscypher_core.adapters",
    "chaoscypher_core.mcp",
    "chaoscypher_core.services",
)

AT_ONCE = """
import threading
sys.setswitchinterval(1e-5)

def at_once(jobs):
    start, failed = threading.Barrier(len(jobs)), []
    def run(job):
        start.wait()
        try:
            job()
        except BaseException as error:
            failed.append(repr(error))
    threads = [threading.Thread(target=run, args=(job,)) for job in jobs]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    print("failed", failed)
"""

LIBRARIES = """
from chaoscypher_core.utils.first_use import FirstUse
at_once([FirstUse(module, name).load for module, name in [
    ("openpyxl", "load_workbook"), ("openpyxl.utils.exceptions", "InvalidFileException"),
    ("docx", "Document"), ("docx.opc.exceptions", "PackageNotFoundError"),
    ("langchain_core.messages", "AIMessage"), ("langgraph.graph", "StateGraph"),
    ("langchain_ollama", "ChatOllama"), ("langchain_openai", "ChatOpenAI"),
]])
"""

OWN = """
import chaoscypher_core
at_once([lambda name=name: getattr(chaoscypher_core, name) for name in (
    "Engine", "ExtractionService", "SearchService", "NodeService", "LLMProvider", "Loaders",
    "ProviderFactory", "SqliteAdapter",
)])
"""


# only submodules, as a plugin or a script may import them, and no Engine
SUBMODULES = """
import importlib
FIRST
at_once([lambda name=name: importlib.import_module(f"chaoscypher_core.{name}") for name in (
    "bootstrap", "services.sources.engine.extraction.service", "services.search.engine.search",
    "services.graph.management.node", "adapters.llm.provider", "adapters.sqlite.adapter",
    "services.workflows.tools.engine.context", "operations",
)])
"""

FORK = """
import os, signal, threading, time
from chaoscypher_core.utils import first_use
held, release = threading.Event(), threading.Event()
def hold():
    with first_use._LOCK:
        held.set()
        release.wait()
threading.Thread(target=hold).start()
held.wait()
child = os.fork()
if child == 0:
    signal.alarm(20)  # ends a child that hangs
    first_use.load("fractions")
    os._exit(0)
status = os.waitpid(child, 0)[1]
release.set()
print("child", status)
"""


@pytest.mark.parametrize(
    "first",
    [
        "from chaoscypher_core import load_own_modules; load_own_modules()",
        "from chaoscypher_core.utils.chunk import ChunkingService; ChunkingService()",
        "from chaoscypher_core.adapters.llm.provider import LLMProvider; LLMProvider()",
    ],
    ids=["load_own_modules", "ChunkingService", "LLMProvider"],
)
def test_submodules_in_threads_after_one_call(first: str, tmp_path: Path) -> None:
    code = AT_ONCE + SUBMODULES.replace("FIRST", first)
    _, output = loaded_after(code, (), home=tmp_path)
    assert output.splitlines()[-1] == "failed []"


@pytest.mark.skipif(not hasattr(os, "fork"), reason="this system has no fork")
def test_a_forked_child_does_not_wait_for_a_thread_it_does_not_have(tmp_path: Path) -> None:
    _, output = loaded_after(FORK, (), home=tmp_path)
    assert output.splitlines()[-1] == "child 0"


@pytest.mark.parametrize("package", GATHERING_PACKAGES)
def test_the_type_checker_does_not_see_the_catch_all(package: str) -> None:
    """With a module ``__getattr__`` in sight, mypy takes every wrong name of the package."""
    source = Path(str(importlib.import_module(package).__file__)).read_text(encoding="utf-8")
    [home] = [node for node in ast.parse(source).body if "__getattr__" in ast.unparse(node)]
    assert isinstance(home, ast.If)
    assert ast.unparse(home.test) == "not TYPE_CHECKING"


@pytest.mark.parametrize("code", [LIBRARIES, OWN], ids=["libraries", "own"])
def test_first_uses_at_once_all_get_whole_modules(code: str, tmp_path: Path) -> None:
    _, output = loaded_after(AT_ONCE + code, (), home=tmp_path)
    assert output.splitlines()[-1] == "failed []"


def test_loading_our_own_modules_loads_all_of_them_and_no_library(tmp_path: Path) -> None:
    gathered = [
        f"{package}.{module}"
        for package in GATHERING_PACKAGES
        if package != "chaoscypher_core.mcp"  # for the MCP servers, which import it themselves
        for module in _imports_for_the_type_checker(package)
    ]
    code = "from chaoscypher_core.utils.first_use import load_own_modules\nload_own_modules()"
    loaded, _ = loaded_after(code, (*gathered, *HEAVY_LIBRARIES, "mcp"), home=tmp_path)
    assert loaded == sorted(set(gathered))


@pytest.mark.parametrize("package", GATHERING_PACKAGES)
def test_public_names_are_the_ones_the_type_checker_sees(package: str) -> None:
    module = importlib.import_module(package)
    for source, names in _imports_for_the_type_checker(package).items():
        for name in names:
            assert getattr(module, name) is getattr(
                importlib.import_module(f"{package}.{source}"), name
            )
    assert set(module.__all__) <= set(dir(module))
    for name in module.__all__:
        getattr(module, name)
    with pytest.raises(AttributeError, match="has no attribute 'no_such_name'"):
        _ = module.no_such_name


def _imports_for_the_type_checker(package: str) -> dict[str, list[str]]:
    """The names under a package's ``if TYPE_CHECKING:``, by their module relative to it."""
    source = Path(str(importlib.import_module(package).__file__)).read_text(encoding="utf-8")
    names: dict[str, list[str]] = {}
    for block in ast.parse(source).body:
        if isinstance(block, ast.If) and ast.unparse(block.test) == "TYPE_CHECKING":
            for node in block.body:
                assert isinstance(node, ast.ImportFrom)
                module = str(node.module).removeprefix(f"{package}.")
                names.setdefault(module, []).extend(alias.name for alias in node.names)
    return names


def test_a_stand_in_is_the_thing_itself_when_called() -> None:
    fraction = FirstUse("fractions", "Fraction")
    assert fraction(1, 2) == fraction.load()(1, 2)
    assert repr(fraction) == "<first use of fractions.Fraction>"
