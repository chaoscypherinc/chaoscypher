# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for DiagnosticCollector service."""

import gzip
import json
import zipfile
from pathlib import Path

import pytest


class TestCollectSystemInfo:
    """Tests for system info collection."""

    def test_returns_system_info(self) -> None:
        """Verify collect_system_info returns a populated SystemInfo."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector
        from chaoscypher_core.services.diagnostics.models import SystemInfo

        collector = DiagnosticCollector()
        info = collector.collect_system_info()
        assert isinstance(info, SystemInfo)
        assert info.python_version
        assert info.platform

    def test_includes_installed_packages(self) -> None:
        """Verify pydantic appears in discovered packages."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        collector = DiagnosticCollector()
        info = collector.collect_system_info()
        assert "pydantic" in info.packages


class TestSanitizeSettings:
    """Tests for sanitized settings collection."""

    def test_masks_secrets(self) -> None:
        """Verify secret keys are replaced with boolean-style 'configured'."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        collector = DiagnosticCollector()
        settings = {
            "name": "test",
            "api_key": "sk-secret123",
            "nested": {
                "password": "hunter2",
                "host": "localhost",
            },
        }
        sanitized = collector.sanitize_settings(settings)
        assert sanitized["name"] == "test"
        # Must not leak any portion of the real secret value
        assert sanitized["api_key"] == "configured"
        assert "sk-" not in str(sanitized["api_key"])
        assert sanitized["nested"]["password"] == "configured"
        assert sanitized["nested"]["host"] == "localhost"

    def test_handles_empty_settings(self) -> None:
        """Verify sanitize_settings works with empty dict."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        collector = DiagnosticCollector()
        assert collector.sanitize_settings({}) == {}


class TestScrubLogLine:
    """Tests for the mask_secrets helper."""

    def test_scrubs_authorization_bearer(self) -> None:
        """Bearer token in Authorization header is replaced with ***."""
        from chaoscypher_core.utils.secret_patterns import mask_secrets

        line = "2026-04-26 INFO endpoint_call authorization: Bearer cc_live_supersecret"
        result = mask_secrets(line)
        assert "cc_live_supersecret" not in result
        assert "Bearer ***" in result

    def test_scrubs_api_key_query_param(self) -> None:
        """api_key in URL query string is replaced with ***."""
        from chaoscypher_core.utils.secret_patterns import mask_secrets

        line = "2026-04-26 INFO outbound_call ?api_key=sk-realsecret"
        result = mask_secrets(line)
        assert "sk-realsecret" not in result
        assert "***" in result

    def test_scrubs_api_key_structured_field(self) -> None:
        """api_key as a structured key=value field is replaced with ***."""
        from chaoscypher_core.utils.secret_patterns import mask_secrets

        line = "llm_request api_key=sk-abc123xyz provider=openai"
        result = mask_secrets(line)
        assert "sk-abc123xyz" not in result
        assert "***" in result
        assert "provider=openai" in result

    def test_scrubs_token_field(self) -> None:
        """Long token values in key=value form are replaced with ***."""
        from chaoscypher_core.utils.secret_patterns import mask_secrets

        line = "auth_check token=eyJhbGciOiJIUzI1NiJ9.payload.signature"
        result = mask_secrets(line)
        assert "eyJhbGciOiJIUzI1NiJ9.payload.signature" not in result
        assert "***" in result

    def test_does_not_scrub_tokenizer_word(self) -> None:
        """The word 'tokenizer' should not be affected by the token pattern."""
        from chaoscypher_core.utils.secret_patterns import mask_secrets

        line = "embedding_init tokenizer=cl100k_base model=text-embedding-3-small"
        result = mask_secrets(line)
        # Should be unchanged — "tokenizer" is not a secret key
        assert result == line

    def test_leaves_safe_lines_unchanged(self) -> None:
        """Log lines with no credentials pass through unmodified."""
        from chaoscypher_core.utils.secret_patterns import mask_secrets

        line = "2026-04-26 INFO worker_started queue=operations concurrency=8"
        assert mask_secrets(line) == line

    def test_short_token_values_not_scrubbed(self) -> None:
        """Token values shorter than 16 chars are not scrubbed (avoids false positives)."""
        from chaoscypher_core.utils.secret_patterns import mask_secrets

        line = "cfg_loaded token=short"
        result = mask_secrets(line)
        assert result == line

    def test_scrubs_json_quoted_api_key(self) -> None:
        """The production JSON log rendering of api_key is scrubbed.

        USE_JSON_LOGGING=true (the documented multi-container production
        stack) renders structlog fields as quoted JSON key/value pairs —
        the quote between key and colon defeated the plain-form pattern, so
        quoted-field secrets survived the scrub the threat model
        documents as an active control. Lines are built with json.dumps
        so they are byte-exact JSONRenderer output (and stay out of
        secret-keyword shape for the secrets scanner).
        """
        import json

        from chaoscypher_core.utils.secret_patterns import mask_secrets

        scrub_target = "sk-live-fake123"
        line = json.dumps({"event": "llm_request", "api_key": scrub_target})
        result = mask_secrets(line)
        assert scrub_target not in result
        assert "***" in result

    def test_scrubs_json_quoted_authorization_bearer(self) -> None:
        """The JSON-quoted Authorization header form is scrubbed, quotes intact."""
        import json

        from chaoscypher_core.utils.secret_patterns import mask_secrets

        scrub_target = "cc-live-fake-bearer"
        line = json.dumps({"event": "endpoint_call", "authorization": f"Bearer {scrub_target}"})
        result = mask_secrets(line)
        assert scrub_target not in result
        assert 'Bearer ***"' in result

    @pytest.mark.parametrize(
        ("line", "scrubbed"),
        [
            ("Authorization: Basic bWFkZTp1cA==", "Authorization: Basic ***"),
            ("retrying with Bearer made-up-bearer-value", "retrying with Bearer ***"),
            ("DB_PASSWORD=made-up", "DB_PASSWORD=***"),
            ("AWS_SECRET_ACCESS_KEY=made/up+value", "AWS_SECRET_ACCESS_KEY=***"),
            (
                '{"queue_password": "made up"}',  # pragma: allowlist secret
                '{"queue_password": "***"}',
            ),
            (
                "{'password': 'made up'}",  # pragma: allowlist secret
                "{'password': '***'}",
            ),
            ('{"password": null, "a": 1}', '{"password": null, "a": 1}'),
            ("connect valkey://:made-up@queue:6379/0", "connect valkey://:***@queue:6379/0"),
            (
                "postgres://app:made-up@db/main",  # pragma: allowlist secret
                "postgres://app:***@db/main",
            ),
            (
                "Incorrect API key provided: sk-madeupmadeupmadeup00",
                "Incorrect API key provided: ***",
            ),
            ("GET http://localhost:8080/api", "GET http://localhost:8080/api"),
            # a whole header, whatever its scheme
            ("Authorization: ApiKey made up, x", "Authorization: ApiKey ***"),
            ("Proxy-Authorization: Negotiate made==", "Proxy-Authorization: Negotiate ***"),
            (
                "curl -H 'Authorization: made up' https://x",
                "curl -H 'Authorization: ***' https://x",
            ),
            (
                "headers={'authorization': b'Bearer made'}",
                "headers={'authorization': b'Bearer ***'}",
            ),
            ("[('authorization', 'Bearer made')]", "[('authorization', 'Bearer ***')]"),
            (
                "Authorization: AWS4-HMAC-SHA256 Credential=a/2026, Signature=made",
                "Authorization: AWS4-HMAC-SHA256 ***",
            ),
            (
                'Authorization: Digest username="bob", response="made"',
                "Authorization: Digest ***",
            ),
            (
                '{"h": "Authorization: Basic bWFkZTp1cA=", "next": 1}',
                '{"h": "Authorization: Basic ***", "next": 1}',
            ),
            ("Cookie: sid=made; x=1", "Cookie: ***"),
            ("{'set-cookie': 'sid=made; Path=/'}", "{'set-cookie': '***'}"),
            # names with a suffix
            ("password1=made&password2=up", "password1=***&password2=***"),
            ("new_password_confirmation=made", "new_password_confirmation=***"),
            ("secret_key_base: made", "secret_key_base: ***"),
            ("Pwd=made", "Pwd=***"),
            ("secretary=Margaret", "secretary=Margaret"),
            # a query, a command line, a raw @ in a URL's password
            ("GET /cb?code=made&state=1", "GET /cb?code=***&state=1"),
            ("GET /x?key=made", "GET /x?key=***"),
            ("cmd: mysql --password made x", "cmd: mysql --password *** x"),
            ("curl -u bob:made https://x", "curl -u bob:*** https://x"),
            (
                "postgres://app:made@up@db/main",  # pragma: allowlist secret
                "postgres://app:***@db/main",
            ),
            ("queue_password=SecretStr('made')", "queue_password=SecretStr('***')"),
            ("password=b'made'", "password=b'***'"),
            ("password=NoneMade", "password=***"),
            ("password=None ok=1", "password=None ok=1"),
            (
                "GET /blog/task-management-for-busy-people",
                "GET /blog/task-management-for-busy-people",
            ),
            ("input_tokens=1234567890123456789", "input_tokens=1234567890123456789"),
            # a password said in a sentence, when it looks like one
            ("login failed, password is made0up1, retry", "login failed, password is ***, retry"),
            ('{"event":"password is made0up1","n":1}', '{"event":"password is ***","n":1}'),
            (
                '{"event":"password is required","n":12345}',
                '{"event":"password is required","n":12345}',
            ),
            ("the password is incorrect", "the password is incorrect"),
            ("password is bcrypt12-hashed", "password is bcrypt12-hashed"),
            # names that are words too: the value decides
            ("smtp user=bob pass=made0up", "smtp user=bob pass=***"),
            ('{"pass": "made0up", "n": 1}', '{"pass": "***", "n": 1}'),
            ("DB_PASS=made", "DB_PASS=***"),
            ("pass=2,fail=10 second_pass=extraction", "pass=2,fail=10 second_pass=extraction"),
            ("PASS: test_name_1x bypass=enabled2x", "PASS: test_name_1x bypass=enabled2x"),
            ("auth=made00up00made00up", "auth=***"),
            ("auth=oauth2-client-credentials", "auth=oauth2-client-credentials"),
            ("credentials=made00up00made00up", "credentials=***"),
            ("credentials=same-origin allow_credentials=True",) * 2,
            ("GET /messages/?session_id=" + "madeup" * 4, "GET /messages/?session_id=***"),
            ("session_id=None session=12", "session_id=None session=12"),
            # a command line, a slash in a URL's password
            ("mysql -u root -pmade shop", "mysql -u root -p*** shop"),
            ("docker run --name mysql -p3306:3306 mysql",) * 2,
            ("postgres://app:made/up@db/main", "postgres://app:***@db/main"),
            ("GET http://localhost:8080/users/@me", "GET http://localhost:8080/users/@me"),
        ],
    )
    def test_scrubs_every_kind_of_credential(self, line: str, scrubbed: str) -> None:
        """What ``remember`` refuses as a secret does not reach a bug report either."""
        from chaoscypher_core.utils.secret_patterns import mask_secrets

        assert mask_secrets(line) == scrubbed

    def test_scrubs_json_quoted_token(self) -> None:
        """The JSON-quoted token field form is scrubbed."""
        import json

        from chaoscypher_core.utils.secret_patterns import mask_secrets

        scrub_target = "eyJhbGciOiJIUzI1NiJ9payload"
        line = json.dumps({"event": "auth_check", "token": scrub_target})
        result = mask_secrets(line)
        assert scrub_target not in result
        assert "***" in result

    @pytest.mark.parametrize(
        "value",
        [
            'made"up x',
            "made\\",
            "made\\\\ up",
            {"password": "made up"},  # pragma: allowlist secret
            {"password": 'made" up'},
            {"a": {"password": "made up"}},  # pragma: allowlist secret
            1234567890,
            ["made", "up]"],
            {"x": "made"},
            {"x": ["made", {"y": 'up"} made'}], "z": {"y": "made"}},
            [["made"], {"x": "up"}],
            "",
            None,
            True,
        ],
    )
    @pytest.mark.parametrize("depth", [1, 2, 3])
    def test_a_json_line_stays_json(self, value: object, depth: int) -> None:
        """Quoted in another JSON text, or in that one's, no part of the value is left."""
        import json

        from chaoscypher_core.utils.secret_patterns import mask_secrets

        text: object = {"password": value, "after": "kept"}
        for _ in range(depth):
            text = {"msg": json.dumps(text)} if not isinstance(text, str) else text
        line = json.dumps(text)

        masked: object = mask_secrets(line)
        assert "made" not in str(masked)
        assert "1234567890" not in str(masked)
        for _ in range(depth + 1):
            masked = json.loads(str(masked))
            if "msg" in masked:  # type: ignore[operator]
                masked = masked["msg"]  # type: ignore[index]
        assert masked["after"] == "kept"  # type: ignore[index]

    @pytest.mark.parametrize("use_json", [True, False])
    def test_lines_cortex_and_neuron_write(
        self, use_json: bool, monkeypatch: pytest.MonkeyPatch, logging_left_as_found: None
    ) -> None:
        """Through the real logging setup of both services, structlog and stdlib records alike."""
        import io
        import json
        import logging

        import structlog

        from chaoscypher_core.testing.structlog_fixtures import forget_cached_loggers
        from chaoscypher_core.utils.logging.config import configure_logging
        from chaoscypher_core.utils.secret_patterns import mask_secrets

        stream = io.StringIO()
        monkeypatch.setattr(logging, "_chaoscypher_logging_configured", False, raising=False)
        configure_logging(use_json=use_json, stream=stream)
        forget_cached_loggers()
        logger = structlog.get_logger("chaoscypher_neuron.worker")
        logger.info("request_finished", method="GET", path="/api/v1/sources", input_tokens=12345)
        harmless = stream.getvalue()

        logger.warning(
            "provider_refused",
            headers={"Authorization": "Bearer made up", "accept": "*/*"},
            body=json.dumps({"api_key": 'made" up', "model": "m"}),
            url="postgres://app:made@db/main",  # pragma: allowlist secret
            queue_password="made up",  # pragma: allowlist secret
            pins=[{"password": 1234567890}],
            model="kept",
        )
        try:
            raise ValueError("refused: api_key=made")
        except ValueError:
            logger.exception("call_failed", error_message="token=made" + "up" * 10)
        logging.getLogger("uvicorn.error").warning("bad request %s", "/cb?code=made&x=1")

        assert mask_secrets(harmless) == harmless
        written = stream.getvalue().removeprefix(harmless)
        assert written.count("made") >= 8
        masked = mask_secrets(written)
        assert "made" not in masked
        assert "1234567890" not in masked
        assert "kept" in masked
        if use_json:
            assert [json.loads(line)["level"] for line in masked.splitlines()] == [
                *("warning", "error", "warning"),
            ]

    @pytest.mark.parametrize(
        ("line", "masked"),
        [
            (  # access.log, nginx's own "combined" format
                '10.0.0.7 - - [23/Dec/2026:10:00:00 +0000] "GET /api/v1/x?token=made&page=2 HTTP/1.1"'
                ' 200 512 "https://host/cb?code=made" "Mozilla/5.0 (X11; Linux x86_64)"',
                '10.0.0.7 - - [23/Dec/2026:10:00:00 +0000] "GET /api/v1/x?token=***&page=2 HTTP/1.1"'
                ' 200 512 "https://host/cb?code=***" "Mozilla/5.0 (X11; Linux x86_64)"',
            ),
            (  # error.log
                "2026/12/23 10:00:00 [error] 31#31: *7 connect() failed (111: Connection refused) "
                'while connecting to upstream, client: 10.0.0.7, server: _, request: "GET '
                '/api/v1/x?api_key=made HTTP/1.1", upstream: "http://127.0.0.1:8081/", host: "h:80"',
                "2026/12/23 10:00:00 [error] 31#31: *7 connect() failed (111: Connection refused) "
                'while connecting to upstream, client: 10.0.0.7, server: _, request: "GET '
                '/api/v1/x?api_key=*** HTTP/1.1", upstream: "http://127.0.0.1:8081/", host: "h:80"',
            ),
        ],
    )
    def test_lines_nginx_writes(self, line: str, masked: str) -> None:
        """A request's query is masked, the rest of the line is what a bug report needs."""
        from chaoscypher_core.utils.secret_patterns import mask_secrets

        assert mask_secrets(line) == masked

    def test_a_private_key_is_masked_across_lines(self) -> None:
        """From its first line to its last, or as far as its base64 goes when that is cut off."""
        from chaoscypher_core.services.diagnostics.collector import _scrub_log_text

        header = "-----BEGIN RSA " + "PRIVATE KEY-----"
        footer = "-----END RSA " + "PRIVATE KEY-----"
        body = "\n".join(["MadeUp0123456789" * 4, "MadeUp=="])
        whole = _scrub_log_text(f"before\n{header}\n{body}\n{footer}\nafter\n".encode())
        assert whole == f"before\n{header}***{footer}\nafter"
        cut = _scrub_log_text(f"{header}\n{'MadeUp0123456789' * 4}\nINFO after\n".encode())
        assert cut == f"{header}***\nINFO after"

    def test_only_a_line_feed_ends_a_line(self) -> None:
        """Python's ``splitlines`` also cuts at a form feed, in the middle of a value."""
        from chaoscypher_core.services.diagnostics.collector import _scrub_log_text

        assert _scrub_log_text(
            "password='made\x0cup\x85x'\r\nok".encode()  # pragma: allowlist secret
        ) == ("password='***'\r\nok")


class TestCollectLogs:
    """Tests for log file collection."""

    def test_unpacking_stops_at_a_ceiling(self, tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        """A small file that unpacks to gigabytes gives the tail read so far, not a stall."""
        from chaoscypher_core.services.diagnostics import collector as collector_mod

        monkeypatch.setattr(collector_mod, "_MAX_ROTATED_LOG_BYTES", 100)
        monkeypatch.setattr(collector_mod, "_MAX_UNPACKED_LOG_BYTES", 1000)
        text = "".join(f"line {i:04d}\n" for i in range(1000))  # 10 bytes a line
        (tmp_path / "cortex.log.1.gz").write_bytes(gzip.compress(text.encode()))

        kept = collector_mod.DiagnosticCollector(log_dir=tmp_path).collect_logs()["cortex.1"]

        assert kept.splitlines()[-1] == "line 0099"

    def test_a_rotation_and_its_compressed_copy_both_stay(self, tmp_path: Path) -> None:
        """Logrotate caught between renaming and compressing leaves both for a moment."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        (tmp_path / "cortex.log.1").write_text("plain")
        (tmp_path / "cortex.log.1.gz").write_bytes(gzip.compress(b"packed"))

        logs = DiagnosticCollector(log_dir=tmp_path).collect_logs()

        assert logs == {"cortex.1": "plain", "cortex.1.gz": "packed"}

    def test_reads_log_files(self, tmp_path: Path) -> None:
        """Verify log files are read and keyed by service name."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        (log_dir / "cortex.log").write_text("INFO Started\nINFO Ready\n")
        (log_dir / "neuron.log").write_text("INFO Worker started\n")

        collector = DiagnosticCollector(log_dir=log_dir)
        logs = collector.collect_logs()
        assert "cortex" in logs
        assert "INFO Started" in logs["cortex"]
        assert "neuron" in logs

    def test_no_log_dir_returns_empty(self) -> None:
        """Verify missing log_dir returns empty dict."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        collector = DiagnosticCollector(log_dir=Path("/nonexistent"))
        logs = collector.collect_logs()
        assert logs == {}

    def test_skips_non_log_files(self, tmp_path: Path) -> None:
        """Verify non-.log files are not included."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        (log_dir / "cortex.log").write_text("log data")
        (log_dir / "readme.txt").write_text("not a log")

        collector = DiagnosticCollector(log_dir=log_dir)
        logs = collector.collect_logs()
        assert "cortex" in logs
        assert "readme" not in logs

    def test_includes_rotated_log_files(self, tmp_path: Path) -> None:
        """Verify rotated log files (e.g. cortex.log.1) are included."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        (log_dir / "cortex.log").write_text("current log")
        (log_dir / "cortex.log.1").write_text("previous log")

        collector = DiagnosticCollector(log_dir=log_dir)
        logs = collector.collect_logs()
        assert "cortex" in logs
        assert "cortex.1" in logs

    def test_compressed_rotation_is_unpacked_and_scrubbed(self, tmp_path: Path) -> None:
        """Logrotate's ``compress`` writes ``cortex.log.1.gz``: readable text, not gzip bytes."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        (log_dir / "cortex.log.1.gz").write_bytes(
            gzip.compress(b"INFO started\nINFO Authorization: Bearer made-up-value\n")
        )
        (log_dir / "neuron.log.2.gz").write_bytes(gzip.compress(b"INFO " * 500)[:-12])  # torn
        (log_dir / "cortex.log.bak").write_text("not a rotation")

        logs = DiagnosticCollector(log_dir=log_dir).collect_logs()

        assert logs == {"cortex.1": "INFO started\nINFO Authorization: Bearer ***"}

    def test_compressed_rotation_keeps_its_tail(self, tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        from chaoscypher_core.services.diagnostics import collector as collector_mod

        monkeypatch.setattr(collector_mod, "_MAX_ROTATED_LOG_BYTES", 512)
        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        lines = [f"INFO line {i:05d}" for i in range(500)]
        (log_dir / "cortex.log.1.gz").write_bytes(gzip.compress("\n".join(lines).encode()))

        kept = collector_mod.DiagnosticCollector(log_dir=log_dir).collect_logs()["cortex.1"]

        assert len(kept) <= 512
        assert kept.splitlines() == lines[-len(kept.splitlines()) :]

    def test_large_log_is_truncated_to_its_tail(self, tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        """A log past the cap contributes only its newest bytes.

        logrotate rotates these files daily with no size directive, so a
        single day's file is unbounded. The cap is monkeypatched down so
        the test does not have to write 8 MB.
        """
        from chaoscypher_core.services.diagnostics import collector as collector_mod
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        monkeypatch.setattr(collector_mod, "_MAX_LOG_BYTES", 2048)
        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        filler = "\n".join(f"INFO line {i:05d}" for i in range(500))
        (log_dir / "cortex.log").write_text(f"OLDEST-MARKER\n{filler}\nNEWEST-MARKER\n")

        logs = DiagnosticCollector(log_dir=log_dir).collect_logs()

        assert len(logs["cortex"].encode()) <= 2048
        # Tail, not head: the newest line survives and the oldest is dropped.
        assert "NEWEST-MARKER" in logs["cortex"]
        assert "OLDEST-MARKER" not in logs["cortex"]

    def test_truncated_log_never_starts_mid_line(self, tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        """The window opens mid-line; that fragment is dropped, not emitted."""
        from chaoscypher_core.services.diagnostics import collector as collector_mod
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        monkeypatch.setattr(collector_mod, "_MAX_LOG_BYTES", 512)
        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        lines = [f"INFO this is log line number {i:04d}" for i in range(100)]
        (log_dir / "cortex.log").write_text("\n".join(lines) + "\n")

        logs = DiagnosticCollector(log_dir=log_dir).collect_logs()

        first = logs["cortex"].splitlines()[0]
        assert first in lines, f"first line is a fragment: {first!r}"

    def test_small_log_is_read_whole(self, tmp_path: Path) -> None:
        """Below the cap nothing changes — a negative seek must not fire."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        (log_dir / "cortex.log").write_text("FIRST\nmiddle\nLAST\n")

        logs = DiagnosticCollector(log_dir=log_dir).collect_logs()

        assert logs["cortex"].splitlines() == ["FIRST", "middle", "LAST"]

    def test_scrubbing_survives_truncation(self, tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
        """Truncation must not become a way around the secret scrubber."""
        from chaoscypher_core.services.diagnostics import collector as collector_mod
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        monkeypatch.setattr(collector_mod, "_MAX_LOG_BYTES", 1024)
        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        filler = "\n".join(f"INFO line {i:05d}" for i in range(300))
        (log_dir / "cortex.log").write_text(
            f"{filler}\nINFO Authorization: Bearer sk-secret-value-123\n"
        )

        logs = DiagnosticCollector(log_dir=log_dir).collect_logs()

        assert "sk-secret-value-123" not in logs["cortex"]


class TestExportBundle:
    """Tests for ZIP bundle export."""

    def test_creates_zip_file(self, tmp_path: Path) -> None:
        """Verify export_bundle creates a valid ZIP with expected entries."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        (log_dir / "cortex.log").write_text("INFO test")

        collector = DiagnosticCollector(log_dir=log_dir)
        output = tmp_path / "bundle.zip"
        result = collector.export_bundle(output)

        assert result == output
        assert output.exists()

        with zipfile.ZipFile(output) as zf:
            names = zf.namelist()
            assert "system_info.json" in names
            assert "settings.json" in names
            assert "logs/cortex.log" in names

    def test_system_info_json_is_valid(self, tmp_path: Path) -> None:
        """Verify system_info.json in the ZIP is valid JSON."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        collector = DiagnosticCollector()
        output = tmp_path / "bundle.zip"
        collector.export_bundle(output)

        with zipfile.ZipFile(output) as zf:
            data = json.loads(zf.read("system_info.json"))
            assert "python_version" in data
            assert "platform" in data

    @pytest.mark.unit
    def test_export_zip_scrubs_authorization_headers(self, tmp_path: Path) -> None:
        """Log files in the ZIP must not contain raw Bearer tokens or api_key values."""
        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        log_dir = tmp_path / "logs"
        log_dir.mkdir()
        log_path = log_dir / "cortex.log"
        log_path.write_text(
            "2026-04-26 INFO endpoint_call authorization: Bearer cc_live_supersecret\n"
            "2026-04-26 INFO outbound_call ?api_key=sk-realsecret\n"
            "2026-04-26 INFO worker_started queue=operations concurrency=8\n"
        )

        collector = DiagnosticCollector(log_dir=log_dir)
        output = tmp_path / "bundle.zip"
        collector.export_bundle(output)

        with zipfile.ZipFile(output) as zf:
            body = zf.read("logs/cortex.log").decode()

        assert "cc_live_supersecret" not in body
        assert "sk-realsecret" not in body
        assert "***" in body
        # Safe content must be preserved
        assert "worker_started" in body


class TestCollectDatabaseStats:
    """Tests for database-stats collection."""

    def test_returns_counts_for_real_db(self, tmp_path: Path) -> None:
        """A real DB yields table counts without error."""
        import sqlite3

        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        db_dir = tmp_path / "default"
        db_dir.mkdir()
        db_path = db_dir / "app.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE widgets (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO widgets (id) VALUES (1), (2)")
        conn.commit()
        conn.close()

        stats = DiagnosticCollector(db_path=db_path).collect_database_stats()
        assert stats.table_counts == {"widgets": 2}

    def test_closes_connection_when_query_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Regression: the sqlite connection must be closed even when a query
        raises — the old code only closed it on the success path and leaked
        the connection on any failure.
        """
        import sqlite3

        from chaoscypher_core.services.diagnostics.collector import DiagnosticCollector

        db_dir = tmp_path / "default"
        db_dir.mkdir()
        db_path = db_dir / "app.db"
        db_path.write_bytes(b"")  # must exist so stats collection is attempted

        closed = {"count": 0}

        class _FakeConn:
            def execute(self, *_args: object) -> object:
                raise sqlite3.OperationalError("boom")

            def close(self) -> None:
                closed["count"] += 1

        monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_kw: _FakeConn())

        # Failure is swallowed into a warning; the return is still well-formed.
        stats = DiagnosticCollector(db_path=db_path).collect_database_stats()
        assert stats.table_counts == {}
        # The connection must have been closed exactly once despite the error.
        assert closed["count"] == 1
