# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""What a key, a password or a token looks like in free text.

The one definition behind both readers: the ``remember`` refusal
(:mod:`chaoscypher_core.mcp.secrets`) and :func:`mask_secrets`, the log scrubber of the
diagnostics bundle (:mod:`chaoscypher_core.services.diagnostics.collector`). A format added
here reaches both. They differ in what a mistake costs: a refusal loses a memory, so
``remember`` wants a value that looks like a secret; a log line only loses a word, so the
scrubber masks whatever stands behind a secret's name.

Every pattern runs over text somebody else wrote, so each must stay linear: a repeat that can
restart at every character is bounded or possessive, and no two neighbouring repeats accept the
same character. ``test_secret_patterns.py`` times them on long hostile input.
"""

from __future__ import annotations

import itertools
import re


# A format is a word of its own: "task-management-..." holds no "sk-" key.
_START = r"(?<![A-Za-z0-9_-])"
_AFTER_LETTER = r"(?<![A-Za-z0-9])"

TOKEN_FORMATS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "AWS access key",
        re.compile(rf"{_AFTER_LETTER}A(?:KIA|SIA)[0-9A-Z]{{16}}(?![A-Za-z0-9])"),
    ),
    (
        "API key",
        re.compile(
            rf"{_START}sk-[A-Za-z0-9_-]{{20,}}"
            rf"|{_AFTER_LETTER}(?:AIza[A-Za-z0-9_-]{{35}}|[rs]k_(?:live|test)_[A-Za-z0-9]{{16,}})"
        ),
    ),
    (
        "GitHub token",
        re.compile(
            rf"{_AFTER_LETTER}(?:gh[pousr]_[A-Za-z0-9]{{36,}}|github_pat_[A-Za-z0-9_]{{36,}})"
        ),
    ),
    ("GitLab token", re.compile(rf"{_START}glpat-[A-Za-z0-9_-]{{16,}}")),
    ("Slack token", re.compile(rf"{_START}xox[abceprs]-[A-Za-z0-9-]{{10,}}")),
    ("Hugging Face token", re.compile(rf"{_AFTER_LETTER}hf_[A-Za-z0-9]{{30,}}")),
    ("npm token", re.compile(rf"{_AFTER_LETTER}npm_[A-Za-z0-9]{{36,}}")),
    (
        "SendGrid key",
        re.compile(rf"{_AFTER_LETTER}SG\.[A-Za-z0-9_-]{{16,}}\.[A-Za-z0-9_-]{{16,}}"),
    ),
    # The header segment is bounded: an unbounded one rescans the run at every "eyJ" in it.
    ("JWT", re.compile(r"eyJ[A-Za-z0-9_-]{10,512}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]*")),
)
"""``(kind, pattern)`` for secrets that are recognisable without a name beside them."""

PRIVATE_KEY_HEADER = r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
"""The first line of a private key: PEM, OpenSSH or PGP."""

SECRET_NAME = (
    r"(?:password|passwd|passphrase|(?<![A-Za-z])pwd|api[_ -]?key"
    r"|secret[_ -]?(?:access[_ -]?)?key|(?:access|private)[_-]?key|secret"
    r"|(?:db|user|admin|root|mail|smtp|imap|ftp|ldap|mysql|postgres|pg|redis|mongo)[_-]?pass"
    r"(?![A-Za-z]))"
)
"""A name whose value is a secret. No left boundary: ``DB_PASSWORD`` and ``clientSecret`` count."""

TOKEN_NAME = r"token"
"""Kept apart from :data:`SECRET_NAME`: a log also counts tokens, so its value needs a floor."""

AUTH_SCHEME = r"(?:Bearer|Basic|Token|Digest|ApiKey|Api-Key|Negotiate|NTLM|AWS4-HMAC-SHA256)"
"""The word before the credential in an ``Authorization`` header."""

AUTH_HEADER = r"(?:proxy-)?authorization"
"""A header whose whole value is a credential."""

CLI_SECRET = (
    r"(?:--(?:password|passwd|passphrase|token|secret|api-key)\s{1,4}"
    r"|\bsshpass\s{1,4}-p\s{0,4}"
    r"|\bcurl\s[^\n]{0,200}?(?<=\s)(?:-u|--user)[\s=]{0,4}[\"']?[^\s:\"']{1,64}:"
    # -pX is one word; "-p" alone asks for the password, and -p3306:3306 is Docker's
    r"|\b(?:mysql|mariadb)[a-z-]{0,16}\s[^\n]{0,200}?(?<=\s)(?-i:-p)(?=\S)(?!\d{1,5}:\d))"
)
"""A command line up to the password it carries."""

URL_CREDENTIALS = re.compile(
    r"(://[^\s/:@]{0,64}:)(?!(?:\*{3,}|<[^\s<>]{0,64}>|\$\{[^\s{}]{0,64}\})@)"
    r"([^\s/?#;\"'`]{1,256})(?=@)"
)
"""A URL carrying a user and a password. Group 2 is the password, up to the last ``@`` of the
host part; a masked, ``<named>`` or ``${VAR}`` one is none, and nor is a port before a path."""

URL_SLASH_CREDENTIALS = re.compile(
    r"(://[^\s/:@.\[\]]{0,64}:)(?!(?:\d{1,5}|port|[$<{%*][^\s/]{0,64})/)"
    r"([^\s/?#;\"'`@]{1,64}/[^\s?#;\"'`]{0,192})(?=@[\w\[])",
    re.IGNORECASE,
)
"""The same with a ``/`` in the password, which a URL should not hold unescaped. What stands
before the slash is no port, and the user is no host name (``://localhost:8080/@me``)."""

LETTER_AND_DIGIT = r"(?=\S{0,64}[A-Za-z])(?=\S{0,64}\d)"
"""What sets most passwords apart from a word, and from a number."""

# "is" also opens ordinary sentences ("my password is strong", "the token is base64-encoded").
PROSE = (
    r"(?:https?://|\S{0,40}-(?:[a-z]{1,14}ed|bit|byte|digit|character|based|\d{0,3}words?)s?\b"
    r"|v?\d{1,4}(?:\.\d{1,4}){1,3}(?:-[a-z]{1,8})?\b)"
)
"""A value after "is" that is no secret: a link, "bcrypt12-hashed", a version."""

SPOKEN = (
    r"(?:\s{1,2}(?:for|to|on|at|of)(?:\s{1,2}[\w.'-]{1,32}){1,4}?)?"
    r"\s{1,4}(?:is|was)[:\s]{1,4}[\"'`]?"
)
"""Between a secret's name and its value in a sentence: ``for the staging box is``."""

SPOKEN_PASSWORD = (
    # "the pwd is /home/..." names the working directory
    rf"(?:(?:password|passwd|passphrase|passcode){SPOKEN}"
    rf"|\bpwd{SPOKEN}(?![\"'`]?[/~.]))(?!{PROSE})"
)
"""A sentence up to the password it says. The value still has to look like one."""


# ---------------------------------------------------------------------------
# Masking
# ---------------------------------------------------------------------------

_MASK = "***"

# password1, new_password_confirmation, secretKeyBase; not "secretary".
_NAMED = rf"(?:{SECRET_NAME}|passcode)(?:[_-]?\d{{1,3}}|[_-]\w{{1,32}}|(?-i:[A-Z])\w{{0,32}})?"
_SEPARATOR = r"\s*[:=]{1,2}>?\s*"
# An unset value says "nothing is configured", which is worth reading in a bug report.
_UNSET = r"(?!(?:None|null|true|false)(?=[\s,;&)}\]\"'\\]|$))"
_WRAPPER = r"(?:b|SecretStr\()?"  # a bytes literal, a pydantic secret's repr


def _quoted(before: str, depth: int, keep: str = "") -> re.Pattern[str]:
    r"""``before`` and a quoted value, masked up to the quote that really closes it.

    ``depth`` counts the backslashes in front of that quote: none in a JSON line, one when the
    line quotes another JSON text (``\"password\": \"ab cd\"``), three when that one quotes a
    third, and so on. A quote with another count belongs to the value. ``keep`` stays readable.
    """
    slashes = r"\\" * depth
    closing = rf"(?:\\{{{2 * (depth + 1)}}})*{slashes}(?P=quote)"
    return re.compile(
        rf"({before}{_WRAPPER}{slashes}(?P<quote>[\"']){keep})"
        rf"(?:(?!{closing})\\*+[^\\\n])++",
        re.IGNORECASE,
    )


def _container(depth: int) -> re.Pattern[str]:
    """A named number, list or object, read whole, and up to two more levels inside it.

    Its strings may hold brackets. The levels are written out, each with its own quote
    group, so a bracket that never closes is read at most once per level.
    """
    slashes = r"\\" * depth
    quotes = itertools.count()

    def content(levels: int) -> str:
        quote = f"q{next(quotes)}"
        closing = rf"(?:\\{{{2 * (depth + 1)}}})*{slashes}(?P={quote})"
        string = rf"{slashes}(?P<{quote}>[\"'])(?:(?!{closing})\\*+[^\\\n])*+{closing}"
        inside = rf"|[\[{{]{content(levels - 1)}[\]}}]" if levels else ""
        return rf"(?:[^\[\]{{}}\"'\\\n]|{string}{inside})*+"

    return re.compile(
        rf"({_NAMED}(?<!\\)(?P<quote>{slashes}[\"']){_SEPARATOR})"
        rf"(?:-?\d[\d.eE+-]*(?=[\s,}}\]]|$)|[\[{{]{content(2)}[\]}}])",
        re.IGNORECASE,
    )


_DEPTHS = (0, 1, 3, 7)  # not quoted, and in one, two and three JSON texts
_NAME_END = r"(?:\\{0,7}[\"'])?"
_HEADER = rf"(?<![A-Za-z])(?:{AUTH_HEADER}|(?:set-)?cookie){_NAME_END}"
_KEEP_SCHEME = rf"(?:{AUTH_SCHEME}\s{{1,4}})?"
# A header's own quoted parts (Digest response="...") do not end it.
_HEADER_PART = (
    r"\b(?:username|realm|nonce|cnonce|uri|response|opaque|nc|qop|algorithm|signature|keyid"
    r"|headers)=\"[^\"\n]*\""
)

# (what a line must hold, lower case, for the pattern to be worth trying; pattern; replacement).
# Group 1 stays in the line, the rest of the match is masked, and what closes a value (a quote, a
# comma) is never part of it: a JSON line (USE_JSON_LOGGING=true) stays parseable.
_NAME_HINTS = ("pass", "pwd", "secret", "key")
_NAME = re.compile(rf"{SECRET_NAME}|passcode", re.IGNORECASE)
"""Tried once before the rules of :data:`_NAME_HINTS`: "key" and "pass" are in many words."""
# A value in a sentence, or behind a name that is also a word ("pass=2", "pw").
_VALUE = r"[^\s\"'\\,;&]"
_LOOKS_SECRET = rf"(?={_VALUE}{{0,64}}[A-Za-z])(?={_VALUE}{{0,64}}[\d!@#$%^*+?~])"
_RULES: tuple[tuple[tuple[str, ...], re.Pattern[str], str], ...] = (
    # Whole headers, whatever the scheme: to the closing quote, else to the end of the line.
    *(
        (
            ("authorization", "cookie"),
            _quoted(rf"{_HEADER}(?:{_SEPARATOR}|,\s*)", depth, _KEEP_SCHEME),
            rf"\1{_MASK}",
        )
        for depth in _DEPTHS
    ),
    (
        ("authorization", "cookie"),
        re.compile(
            rf"({_HEADER}{_SEPARATOR}{_KEEP_SCHEME})(?!b[\"'])(?=[^\s\"'\\])"
            rf"(?:{_HEADER_PART}|[^\"'\\\n]|\\\\*+[^\\\n](?<!['\"])|\\\")++",
            re.IGNORECASE,
        ),
        rf"\1{_MASK}",
    ),
    (("bearer",), re.compile(r"(\bBearer\s{1,4})[\w.\-+/=]{16,}", re.IGNORECASE), rf"\1{_MASK}"),
    # A quoted value may hold spaces, and quotes of its own.
    *(
        (_NAME_HINTS, _quoted(rf"{_NAMED}{_NAME_END}{_SEPARATOR}", depth), rf"\1{_MASK}")
        for depth in _DEPTHS
    ),
    # A number or a list in JSON becomes a string: bare asterisks would break the line.
    *((_NAME_HINTS, _container(depth), rf"\1\g<quote>{_MASK}\g<quote>") for depth in _DEPTHS),
    (
        _NAME_HINTS,
        re.compile(
            rf"({_NAMED}{_NAME_END}{_SEPARATOR}){_UNSET}(?!SecretStr\(|b[\"'])[^\s\"'\\&\[{{][^ \t\n\"'\\&]*",
            re.IGNORECASE,
        ),
        rf"\1{_MASK}",
    ),
    # A log also counts passes ("pass=2", "PASS: test_x1"), so the value decides, behind "=" or
    # a quoted name only.
    (
        ("pass", "pw"),
        re.compile(
            r"((?<![A-Za-z])(?:pass|pw)(?:=|\\{0,7}[\"']\s{0,4}:)\s{0,4}(?:\\{0,7}[\"'])?)"
            rf"{_LOOKS_SECRET}{_VALUE}{{6,}}[^\s\"'\\&]*",
            re.IGNORECASE,
        ),
        rf"\1{_MASK}",
    ),
    (
        ("pass", "pwd"),
        re.compile(
            rf"({SPOKEN_PASSWORD})(?:\d{{8,}}\b|{_LOOKS_SECRET}(?={_VALUE}{{0,64}}\d){_VALUE}{{8,}})",
            re.IGNORECASE,
        ),
        rf"\1{_MASK}",
    ),
    # A log also counts tokens ("token=42"), so a token's value has a floor.
    (
        ("token", "session", "sessid"),
        re.compile(
            rf"((?:{TOKEN_NAME}|session[_-]?id|sessid){_NAME_END}{_SEPARATOR}{_WRAPPER}"
            r"(?:\\{0,7}[\"'])?)[\w.\-+/=]{16,}",
            re.IGNORECASE,
        ),
        rf"\1{_MASK}",
    ),
    # "auth=oauth2-client-credentials", "credentials=same-origin" say how, not with what.
    (
        ("auth", "credential"),
        re.compile(
            rf"((?<![A-Za-z])(?:auth|credentials?){_NAME_END}{_SEPARATOR}{_WRAPPER}"
            r"(?:\\{0,7}[\"'])?)(?=(?:[A-Za-z_.\-+/=]{0,64}\d){2})[\w.\-+/=]{16,}",
            re.IGNORECASE,
        ),
        rf"\1{_MASK}",
    ),
    # The one-time code for creating the account. It is written past the log files; this is
    # for a log somebody else kept.
    (
        ("setup code", "setup_code", "setup-code"),
        re.compile(
            rf"(setup[ _-]code{_NAME_END}{_SEPARATOR}{_WRAPPER}(?:\\{{0,7}}[\"'])?)[A-Z0-9-]{{8,64}}",
            re.IGNORECASE,
        ),
        rf"\1{_MASK}",
    ),
    # In a URL's query even a short one is a credential, and so is the setup link's fragment.
    (
        ("code=", "key=", "token=", "sig=", "signature="),
        re.compile(
            r"([?&#](?:code|key|(?:access_|refresh_|id_)?token|sig|signature)=)[^&\s\"'#\\]+",
            re.IGNORECASE,
        ),
        rf"\1{_MASK}",
    ),
    (
        ("--", "sshpass", "curl", "mysql", "mariadb"),
        re.compile(rf"({CLI_SECRET}[\"']?)(?!-)[^\s\"'\\]+", re.IGNORECASE),
        rf"\1{_MASK}",
    ),
    (("://",), URL_CREDENTIALS, rf"\1{_MASK}"),
    (("://",), URL_SLASH_CREDENTIALS, rf"\1{_MASK}"),
    # A key with no name beside it, such as one an error message quotes.
    (
        (
            *("akia", "asia", "sk-", "aiza", "k_live_", "k_test_", "ghp_", "gho_", "ghu_", "ghs_"),
            *("ghr_", "github_pat_", "glpat-", "xox", "hf_", "npm_", "sg.", "eyj"),
        ),
        re.compile("|".join(f"(?:{pattern.pattern})" for _, pattern in TOKEN_FORMATS)),
        _MASK,
    ),
)
_HINTS = tuple(sorted({hint for hints, _, _ in _RULES for hint in hints}))

# From the first line of a private key to its last, or as far as its base64 goes when the
# last one is missing. "-----" ends the body, so a run of first lines is read once.
_PRIVATE_KEY_BLOCK = re.compile(
    rf"({PRIVATE_KEY_HEADER})"
    r"(?:(?:[^-]|-(?!----)){0,65536}+(?=-----END )|(?:(?:\s|\\[rn])*+[A-Za-z0-9+/=]{16,}+)*+)"
)


def _mask_line(line: str) -> str:
    """``line`` with every credential it carries replaced by ``***``."""
    lowered = line.lower()
    # Most lines hold no hint at all: a bundle has megabytes of them.
    if not any([hint in lowered for hint in _HINTS]):  # noqa: C419 - faster than a generator
        return line
    named = any(hint in lowered for hint in _NAME_HINTS) and _NAME.search(line) is not None
    for hints, pattern, replacement in _RULES:
        if hints is _NAME_HINTS and not named:
            continue
        for hint in hints:
            if hint in lowered:
                line = pattern.sub(replacement, line)
                break
    return line


def mask_secrets(text: str) -> str:
    r"""``text`` with every credential it carries replaced by ``***``.

    A private key spans lines, so it goes first; everything else is read line by line. Only
    ``\n`` ends a line: a form feed or a carriage return may stand inside a value.
    """
    if "PRIVATE KEY" in text:
        text = _PRIVATE_KEY_BLOCK.sub(rf"\1{_MASK}", text)
    return "\n".join([_mask_line(line) for line in text.split("\n")])


__all__ = [
    "AUTH_HEADER",
    "AUTH_SCHEME",
    "CLI_SECRET",
    "LETTER_AND_DIGIT",
    "PRIVATE_KEY_HEADER",
    "PROSE",
    "SECRET_NAME",
    "SPOKEN",
    "SPOKEN_PASSWORD",
    "TOKEN_FORMATS",
    "TOKEN_NAME",
    "URL_CREDENTIALS",
    "URL_SLASH_CREDENTIALS",
    "mask_secrets",
]
