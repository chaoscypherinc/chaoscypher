# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""What a memory must never hold: keys and passwords (spec 2026-10-20 decision 2).

One pattern list, read by ``remember`` before anything is stored. A match names its kind so
the refusal can say what it saw without echoing the text. A wrong refusal loses a memory, so a
sentence is refused only for a value that looks like a secret. Known limits: a password of plain
words, one with no digit or under eight characters in a sentence, freer sentence shapes
("password - X", "use X as the password"), and a ``pass:`` value that reads like a ticket's
number.
"""

from __future__ import annotations

import re

from chaoscypher_core.utils.secret_patterns import (
    AUTH_HEADER,
    AUTH_SCHEME,
    CLI_SECRET,
    LETTER_AND_DIGIT,
    PRIVATE_KEY_HEADER,
    PROSE,
    SECRET_NAME,
    SPOKEN,
    SPOKEN_PASSWORD,
    TOKEN_FORMATS,
    TOKEN_NAME,
    URL_CREDENTIALS,
    URL_SLASH_CREDENTIALS,
)


# A page cursor and a form's token are no credentials.
_NOT_A_CREDENTIAL = "".join(
    rf"(?<!{word}{joint})"
    for word in ("page", "next", "csrf", "xsrf", "continuation")
    for joint in ("", "_", "-")
)
_NAME = rf"(?:{SECRET_NAME}\d{{0,3}}|{_NOT_A_CREDENTIAL}{TOKEN_NAME})"

# What stands in for a value, as the whole of it: ${VAR}, $(command), $VAR, {{ template }},
# <your-secret>, your-api-key, ***, xxxx, [redacted]; and a path is where something is, not
# what it is. A secret that only starts like one ("$UMMER2026", "/K7MDENG...") is a secret.
_PLACEHOLDER = (
    r"[\"'`]?(?:\$\{[^{}\s]{1,64}\}|\$\([^()\n]{1,64}\)|\$?\{\{[^{}\n]{1,64}\}\}"
    r"|<[^<>\n]{1,64}>|\[?redacted\]?|[*\u2022]{3,}|x{3,}"
    r"|(?-i:your(?:[_-][a-z]{1,16}){1,8}|YOUR(?:[_-][A-Z]{1,16}){1,8}"
    r"|\$[A-Z_]{1,64}|\$[A-Z][A-Z0-9]{0,31}(?:_[A-Z0-9]{1,32}){1,8}"
    r"|/[a-z0-9_.-]{1,64}(?:/[a-z0-9_.{}-]{0,64}){1,16}))"
    r"(?=[.)\]}]{0,3}(?:[\s\"'`,;]|$))"
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private key", re.compile(PRIVATE_KEY_HEADER)),
    *TOKEN_FORMATS,
    ("connection string", URL_CREDENTIALS),
    ("connection string", URL_SLASH_CREDENTIALS),
    # Authorization: Bearer ..., Authorization: <a key with digits>
    (
        "credential",
        re.compile(
            rf"(?i){AUTH_HEADER}[\"'`]?\s{{0,4}}[:=]\s{{0,4}}[\"'`]?"
            rf"(?:{AUTH_SCHEME}\s{{1,4}}(?!{_PLACEHOLDER})\S{{12,}}"
            rf"|(?!{_PLACEHOLDER}){LETTER_AND_DIGIT}\S{{12,}})"
        ),
    ),
    # API_TOKEN=..., "secret_key": "...", password: ...
    (
        "credential",
        re.compile(rf"(?i){_NAME}[\"'`]?\s*[:=]\s*(?!{_PLACEHOLDER})\S{{8,}}"),
    ),
    # passcode: four digits or more, or letters and digits; pw: letters and digits
    (
        "credential",
        re.compile(
            r"(?i)(?<![A-Za-z])(?:passcode[\"'`]?\s{0,4}[:=]\s{0,4}[\"'`]?"
            rf"(?:\d{{4,}}(?![\w/:-])|(?!{_PLACEHOLDER}|{PROSE}|\d{{1,2}}:\d)"
            rf"{LETTER_AND_DIGIT}\S{{6,}})"
            r"|pw[\"'`]?\s{0,4}[:=]\s{0,4}[\"'`]?"
            rf"(?!{_PLACEHOLDER}|{PROSE}){LETTER_AND_DIGIT}\S{{8,}})"
        ),
    ),
    # pass: a pass is also a ticket, a round and a result ("Boarding pass: QF12345678"), so
    # letters, a digit and a symbol inside, no address; or letters and a digit after a login name
    (
        "credential",
        re.compile(
            r"(?i)(?:(?<![A-Za-z])pass[\"'`]?\s{0,4}[:=]\s{0,4}[\"'`]?"
            rf"(?!{_PLACEHOLDER}|{PROSE}|\S{{1,64}}@[\w-]{{1,64}}\.[a-z]){LETTER_AND_DIGIT}"
            r"(?=\S{0,64}[!@#$%^&*+=?~]\w)\S{8,}"
            r"|(?:username|login|e-?mail)[\"'`]?\s{0,2}[:=]\s{0,2}[^\s,;|]{1,64}[\s,;|]{1,4}"
            rf"[\"'`]?pass[\"'`]?\s{{0,4}}[:=]\s{{0,4}}[\"'`]?(?!{_PLACEHOLDER}|{PROSE})"
            rf"{LETTER_AND_DIGIT}\S{{6,}})"
        ),
    ),
    # --password ..., sshpass -p ..., curl -u user:..., mysql -p...
    (
        "credential",
        re.compile(
            rf"(?i){CLI_SECRET}(?!{_PLACEHOLDER}|-)(?:(?<=:)\S{{4,}}|(?=\S{{0,64}}\d)\S{{6,}})"
        ),
    ),
    # my password is ...: eight characters or more with a letter and a digit, or all digits
    (
        "credential",
        re.compile(rf"(?i){SPOKEN_PASSWORD}(?:\d{{8,}}\b|{LETTER_AND_DIGIT}\S{{8,}})"),
    ),
    # the token for the staging server is ...: more is said about tokens and keys, so letters
    # with two digits or a digit and a symbol, and not "AES256-GCM encrypted"
    (
        "credential",
        re.compile(
            rf"(?i)(?:api[_ -]?key|secret[_ -]?(?:access[_ -]?)?key|(?:access|private)[_ -]?key"
            rf"|{TOKEN_NAME}){SPOKEN}"
            rf"(?!{PROSE}|0x[0-9a-f]{{1,40}}\b|\S{{1,40}}\s{{1,2}}[a-z]{{2,14}}ed\b)"
            rf"(?:\d{{8,}}\b|{LETTER_AND_DIGIT}"
            r"(?=\S{0,64}(?:\d\S{0,64}\d|[!@#$%^&*+=?~]))\S{8,})"
        ),
    ),
)
"""``(kind, pattern)`` in the order tried; the first match names the kind."""


def looks_like_secret(text: str) -> str | None:
    """The kind of secret ``text`` looks like, or None when it looks like none."""
    for kind, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return kind
    return None
