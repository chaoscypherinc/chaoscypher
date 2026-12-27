# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Libraries that are loaded when something first needs them, not when the program starts.

A command that lists sources does not open a workbook or talk to a model, yet importing the
libraries for it took more than half of every start. They are reached through :func:`load`,
:class:`FirstUse` or, for the names a package of ours gathers, :func:`names_on_first_use`. A test
for each entry point asserts that no heavy library is loaded once it has started
(``chaoscypher_core.testing.entry_points`` lists them).

Threads: two that import overlapping modules for the first time can each hold what the other waits
for, and Python then fails one of them (``_DeadlockError``) or hands it a half-loaded module. So the
libraries are imported under one lock, where the second thread waits and finds the module whole. Our
own modules import each other in many places that take no lock; a program that works in threads calls
:func:`load_own_modules` before it starts one, as :class:`~chaoscypher_core.bootstrap.Engine` does
for whoever makes one. The body of a module must not take a library's first use itself: a thread
that waits for the lock while it holds that module's would hang.
"""

from __future__ import annotations

import importlib
import os
import sys
import threading
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from types import ModuleType


_LOCK = threading.RLock()


def _new_lock() -> None:
    """In a forked child: another thread of the parent may have held the lock, and is gone here."""
    global _LOCK
    _LOCK = threading.RLock()


if hasattr(os, "register_at_fork"):  # not on Windows
    os.register_at_fork(after_in_child=_new_lock)


_LOADED: dict[str, ModuleType] = {}
_GATHERED: dict[str, tuple[str, ...]] = {}
"""The modules each package gathers its names from (:func:`names_on_first_use`)."""


def load(name: str) -> ModuleType:
    """The module ``name``, imported now if this is its first use. Safe from any thread."""
    module = _LOADED.get(name)
    if module is not None and sys.modules.get(name) is module:
        return module
    with _LOCK:
        module = importlib.import_module(name)
        _LOADED[name] = module
        return module


class FirstUse:
    """A class or function of a library, standing in for it until it is called.

    ``ChatOllama = FirstUse("langchain_ollama", "ChatOllama")`` at the top of a module reads and
    is patched like the import it replaces. Where the object itself is needed (an ``except``, an
    ``isinstance``), take :meth:`load`.
    """

    def __init__(self, module: str, name: str) -> None:
        """Stand in for ``name`` of ``module``."""
        self._module = module
        self._name = name

    def load(self) -> Any:
        """The object itself."""
        return getattr(load(self._module), self._name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Call it."""
        return self.load()(*args, **kwargs)

    def __repr__(self) -> str:
        """The name it stands for."""
        return f"<first use of {self._module}.{self._name}>"


def load_own_modules(*also: str) -> None:
    """Load every module our packages gather names from, before a thread could be the first to.

    Under half a second, once; none of them loads a heavy library. ``also`` names modules the
    caller's threads use that no package gathers.
    """
    with _LOCK:
        done: set[str] = set()
        # loading one can register another package
        while waiting := [name for name in _GATHERED if name not in done]:
            for package in waiting:
                done.add(package)
                for module in _GATHERED[package]:
                    importlib.import_module(f"{package}.{module}")
        for module in also:
            importlib.import_module(module)


def names_on_first_use(
    package: str,
    names_of: Mapping[str, Sequence[str]],
    *,
    all_at_once: bool = False,
    at_start: bool = True,
) -> tuple[Callable[[str], Any], Callable[[], list[str]]]:
    """The ``__getattr__`` and ``__dir__`` (PEP 562) of a package that only gathers names.

    ``names_of`` lists the names by the module that has them, relative to ``package``. Each is
    imported when it is first read, so a program that needs one module of the package does not
    load all the others, and two modules that import each other's package do not go in a circle.
    The package keeps the plain imports under ``TYPE_CHECKING``; ``test_public_names`` holds the
    two lists together. A module on the list is itself readable as an attribute, as it was when
    the package imported it.

    ``all_at_once``: the first name read loads every one of our modules
    (:func:`load_own_modules`), for the package that programs outside use, from any thread.
    ``at_start=False``: :func:`load_own_modules` leaves this package out, as few programs use it.
    """
    module_of = {name: module for module, names in names_of.items() for name in names}
    children = {module.partition(".")[0] for module in names_of}
    if at_start:
        _GATHERED[package] = tuple(names_of)

    def read(name: str) -> Any:
        """A name of the package on its first use."""
        module = module_of.get(name)
        if module is not None:
            if all_at_once:
                load_own_modules()
            value = getattr(importlib.import_module(f"{package}.{module}"), name)
        elif name in children:
            value = importlib.import_module(f"{package}.{name}")
        else:
            msg = f"module {package!r} has no attribute {name!r}"
            raise AttributeError(msg)
        setattr(sys.modules[package], name, value)
        return value

    def names() -> list[str]:
        """Every name, read yet or not."""
        return sorted({*vars(sys.modules[package]), *module_of, *children})

    return read, names


__all__ = ["FirstUse", "load", "load_own_modules", "names_on_first_use"]
