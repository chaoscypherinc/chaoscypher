# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Which database a queued task names, and settings that name it."""

import pytest

from chaoscypher_core.app_config import Settings
from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.queue.client import QueueClient
from chaoscypher_core.queue.task_database import settings_for_database, task_database_name


@pytest.mark.parametrize(
    ("data", "metadata", "expected"),
    [
        (None, None, None),
        ({}, {"database_name": ""}, None),
        ({"database_name": "a"}, {}, "a"),
        ({}, {"database_name": "a"}, "a"),
        ({"database_name": "a"}, {"database_name": "a"}, "a"),
    ],
)
def test_the_name_comes_from_either_place(data, metadata, expected) -> None:
    """Enqueue sites use the data, the metadata, or both."""
    assert task_database_name(data, metadata) == expected


@pytest.mark.parametrize(
    ("data", "metadata", "words"),
    [
        ({"database_name": "a"}, {"database_name": "b"}, "two databases: 'a' and 'b'"),
        ({"database_name": 7}, {}, "must be text, not int"),
        ({"database_name": 0}, {}, "must be text, not int"),
        ({"database_name": ["a"]}, {"database_name": "a"}, "must be text, not list"),
    ],
)
def test_an_unclear_name_is_refused(data, metadata, words) -> None:
    """Two names, or something that is not a name."""
    with pytest.raises(ValidationError, match=words):
        task_database_name(data, metadata)


def test_settings_follow_the_name() -> None:
    """Only the name (and the paths made from it) changes, in a copy."""
    settings = Settings().model_copy(update={"current_database": "a"})

    assert settings_for_database(settings, None) is settings
    assert settings_for_database(settings, "a") is settings
    other = settings_for_database(settings, "b")
    assert (settings.current_database, other.current_database) == ("a", "b")
    assert other.database_dir.name == "b"


async def test_collected_handlers_do_not_replace_the_registered_ones() -> None:
    """Building a second set leaves the worker's registry as it was."""

    async def own(data, metadata=None, task_id=None):
        """The worker's handler."""

    async def other(data, metadata=None, task_id=None):
        """The second set's handler."""

    client = QueueClient()
    client.register_handlers("operations", {"op": own})
    with client.collect_handlers() as collected:
        client.register_handlers("operations", {"op": other})
    client.register_handlers("operations", {"later": own})

    assert collected == {"operations": {"op": other}}
    assert client.handlers == {"operations": {"op": own, "later": own}}


def test_a_database_waiting_for_an_upgrade_is_tried_again() -> None:
    """Whatever the upgrade record's words say ("quota exceeded" alone reads as permanent)."""
    from chaoscypher_core.exceptions import DatabaseNotReadyError
    from chaoscypher_core.queue.service import classify_error

    assert classify_error(DatabaseNotReadyError("a", "quota exceeded")) == "transient"


def test_a_task_whose_database_was_replaced_under_it_is_tried_again() -> None:
    """Nothing it wrote was saved; the next try writes to the file that is there now."""
    from chaoscypher_core.exceptions import DatabaseReplacedError
    from chaoscypher_core.queue.service import classify_error

    assert classify_error(DatabaseReplacedError()) == "transient"
