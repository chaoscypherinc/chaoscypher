# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``looks_like_secret``: memories never hold keys or passwords (spec decision 2)."""

from __future__ import annotations

import pytest

from chaoscypher_core.mcp.secrets import SECRET_PATTERNS, looks_like_secret
from chaoscypher_core.utils.secret_patterns import TOKEN_FORMATS


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("-----BEGIN RSA PRIVATE KEY-----\nMIIE...", "private key"),  # pragma: allowlist secret
        ("the key is AKIAIOSFODNN7EXAMPLE ok", "AWS access key"),  # pragma: allowlist secret
        ("use sk-abcdefghijklmnopqrstuvwxyz123456 for that", "API key"),
        (
            "token ghp_abcdefghijklmnopqrstuvwxyz0123456789ABCD",  # pragma: allowlist secret
            "GitHub token",
        ),
        ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc", "JWT"),  # pragma: allowlist secret
        ("my password = hunter2hunter2", "credential"),
        ("api_key: 0123456789abcdef", "credential"),
        ("API_TOKEN=made-up-value", "credential"),
        ("export DB_PASSWORD=made-up-value", "credential"),
        ("secret_key=made-up-value", "credential"),
        ("AWS_SECRET_ACCESS_KEY=made-up-value", "credential"),
        ("clientSecret: made-up-value", "credential"),
        ('{"password": "made-up-value"}', "credential"),  # pragma: allowlist secret
        ("my password is hunter2hunter2", "credential"),
        ("User: My wifi password is: Sunny-Day!7", "credential"),
        ("the password for the staging box is q7Lm2Vx9", "credential"),
        ("The API key was 19283746", "credential"),
        ("postgres://app:made-up@db.example/main", "connection string"),  # pragma: allowlist secret
        ("redis://:made-up@cache:6379/0", "connection string"),  # pragma: allowlist secret
        ("postgres://app:made@up@db/main", "connection string"),  # pragma: allowlist secret
        ("-----BEGIN PGP PRIVATE KEY BLOCK-----", "private key"),  # pragma: allowlist secret
        ("xoxb-" + "1234567890-madeup", "Slack token"),
        ("glpat-" + "madeupmadeup00112233", "GitLab token"),
        ("sk_live_" + "madeupmadeup0011", "API key"),
        ("rk_live_" + "madeupmadeup0011", "API key"),
        ("hf_" + "madeup" * 6, "Hugging Face token"),
        ("npm_" + "madeup" * 6, "npm token"),
        ("SG." + "madeup" * 4 + "." + "madeup" * 6, "SendGrid key"),
        ("curl -H 'Authorization: Bearer " + "madeup" * 4 + "' https://x", "credential"),
        ("Proxy-Authorization: Negotiate " + "madeup" * 4, "credential"),
        ("Authorization: madeup001122madeup", "credential"),
        ("my password is Password1", "credential"),
        ("the wifi password is letmein1", "credential"),
        ("my password is Monkey7!", "credential"),
        ("Server=db;Uid=app;Pwd=made-up-value;", "credential"),
        ("password1=made-up-value", "credential"),
        ("mysql --password Made0up1", "credential"),
        ("sshpass -p Made0up1 ssh host", "credential"),
        ("curl -u admin:made-up https://x", "credential"),
        ("curl -s --user admin:made-up https://x", "credential"),
        ("the token is a1b2c3d4e5f6", "credential"),
        # a value that only starts like a path or a placeholder
        ("password=/K7MDENGbPxRfiCYEXAMPLEKEYwJalr", "credential"),  # pragma: allowlist secret
        ("secret: /Xy9+Kp4RZq9Xw7Lm2Vx9==", "credential"),  # pragma: allowlist secret
        ("api_key: /Zq9Xw7Lm2V", "credential"),  # pragma: allowlist secret
        ("password: <Zq9>Xw7Lm2V", "credential"),  # pragma: allowlist secret
        ("password: $UMMER2026", "credential"),  # pragma: allowlist secret
        ("password: your-Zq9Xw7Lm2V", "credential"),  # pragma: allowlist secret
        ("password: ${Zq9}Xw7Lm2V", "credential"),  # pragma: allowlist secret
        ("password: ***Zq9Xw7Lm2V", "credential"),  # pragma: allowlist secret
        ("my pwd is Zq9Xw7Lm2V", "credential"),  # pragma: allowlist secret
        # short names, which are words too
        ("passcode: 482913", "credential"),
        ("Zoom passcode: Abc123", "credential"),
        ('{"passcode": "madeup01"}', "credential"),
        ("pw: madeup00madeup", "credential"),
        ("pass: Sunny-Day!7", "credential"),
        ("pass=M@deup01", "credential"),
        ("username: bob, pass: madeup01", "credential"),
        ("login=bob pass=madeup01", "credential"),
        ("DB_PASS=made-up-value", "credential"),
        ("smtp_pass: made-up-value", "credential"),
        ("mysql -u root -pMade0up1 shop", "credential"),
        ("mysqldump --host db -pMade0up1 shop", "credential"),
        ("postgres://app:made/up@db.example/main", "connection string"),
        ("redis://:made/up@cache:6379/0", "connection string"),
    ],
)
def test_each_pattern_names_its_kind(text: str, kind: str) -> None:
    assert looks_like_secret(text) == kind


@pytest.mark.parametrize(
    "text",
    [
        "my password is strong",
        "the token of friendship",
        "the password is required for every login",
        "the token is base64-encoded",
        "the secret is SHA256-hashed before it is stored",
        "the token is https://example.com/a1b2c3d4",
        "my password is <secret>",
        "max_tokens: 100000000",
        "the site is http://localhost:8080/path@home",
        "postgres://app:***@db.example/main",
        "postgres://app:${DB_PASSWORD}@db.example/main",
        "mail me at first.last@example.com",
        " ".join(["word"] * 40),
        # a format's letters inside a word
        "https://example.com/blog/task-management-for-busy-people-2026",
        "risk-adjusted-return-on-capital-metric",
        "ASIAPACIFICREGION2026Q4REPORT",  # pragma: allowlist secret
        # what stands in for a value
        "docker run -e POSTGRES_PASSWORD=${PG_PASSWORD} postgres",
        "OPENAI_API_KEY=$OPENAI_API_KEY",
        "export GITHUB_TOKEN=$(gh auth token)",
        "token: ${{ secrets.GITHUB_TOKEN }}",
        "client_secret=<your-client-secret>",
        "password=<your password here>",
        "password: ********",
        'api_key: "[redacted]"',
        "API_KEY=your-api-key-here",
        "curl -u admin:$ADMIN_PASSWORD https://x",
        "curl -u admin:<password> https://x",
        "Authorization: Bearer <your-api-token>",
        "Authorization: Bearer ${LONG_TOKEN_NAME}",
        # prose about a token or a secret
        "the token is base58check-encoded",
        "the secret is AES256-GCM encrypted",
        "the token is AES256-GCM encrypted",
        "The secret is v1.2.3-beta",
        "The secret is 10000000 dollars",
        "the password is bcrypt12-hashed",
        "the password was 12/25/2026",
        "My password manager is 1Password8",
        "Authorization: required for every administrator",
        "the --password option is required",
        "Bearer authentication-with-refresh",
        # a cursor, a form token, a path
        "the API returns nextPageToken=CAESBggDEAEYAQ for paging",
        "pageToken: abcdefgh",
        "csrf_token: abc123def456",
        "reset_password: /api/v1/reset",
        "reset_password=/api/{user_id}/reset.",
        "the pwd is /home/user/project2",
        "the pwd is ~/work/project2",
        "xoxo-love-from-grandma-2026",
        "password: $DB_PASSWORD_2.",
        "password: {{ vault_password }}",
        "API_KEY=YOUR_API_KEY",
        # a port, and an @ later in the address
        "https://example.com:8080?email=a@b.com",
        "see http://localhost:3000#/users/@me",
        "http://host:8080;jsessionid@x",
        '{"url":"http://localhost:8080","mail":"a@b.example"}',
        "Pierre moved to Lyon in the spring of 2026 and keeps bees.",
        # a pass that is a ticket, a round, a result or a road
        "User: boarding pass: QF1234567!",
        "Season pass: Epic2026Local",
        "Ski pass: 2026-2027ABC, bought in Denver",
        "first pass: chapter2-rewrite",
        "pass: 10/12 tests, fail: 2",
        "PASS: tests/unit/test_secrets2.py",
        "bus pass: sent2anna@example.com",
        "Email: anna@example.com pass: tomorrow morning",
        "Mountain pass: Tizi-n-Test 2092m",
        "Pass: the salt, 2 spoons please",
        "passcode: required for the call",
        "The passcode: 4-digit number on the door",
        "passcode: 2026-12-24 is when it changes",
        "passcode: 10:30am",
        "the password is 12-character long",
        "PW: 500mW laser",
        "wpw: abc12345678",
        # -p with a space asks for the password; Docker's -p is a port
        "I run mysql -u root -p shop2026db to open it",
        "docker run --name mysql -p3306:3306 mysql:8",
        # a slash behind a port, an IPv6 host, a git remote
        "http://localhost:port/users/@me",
        "http://host:${PORT}/x@y",
        "http://[::1]:8080/users/@me",
        "https://github.com:org/repo@v1",
        "docker://localhost:5000/image@sha256:abc",
    ],
)
def test_plain_text_is_not_a_secret(text: str) -> None:
    assert looks_like_secret(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "password - Made0up1",
        "use Made0up1 as the password",
        "my password is hunter2",
        "pass: madeup01",  # as a ticket's number reads
        "mysql -pmadeup shop",
    ],
)
def test_known_limits(text: str) -> None:
    """Shapes the module names as not caught: widening them would refuse ordinary sentences."""
    assert looks_like_secret(text) is None


def test_the_pattern_list_is_the_one_source() -> None:
    assert next(kind for kind, _ in SECRET_PATTERNS) == "private key"
    assert set(TOKEN_FORMATS) <= set(SECRET_PATTERNS)
