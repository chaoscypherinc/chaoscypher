# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The multi-container web server must send every /api/ path to Cortex.

nginx tries regex locations before prefix ones, so the static-asset rule took
``/api/v1/sources/{id}/images/page-1.png`` and looked for it on disk: 404.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from chaoscypher_core.app_config import Settings
from chaoscypher_core.services.orchestration import render_template


_STATIC = (
    Path(__file__).resolve().parents[6]
    / "packages"
    / "docker"
    / "config"
    / "multi-interface-nginx.conf"
)
_LOCATION = re.compile(r"^\s*location\s+(?:(=|~\*?|\^~)\s+)?(\S+)\s*\{", re.MULTILINE)


def _confs() -> dict[str, str]:
    return {
        "static": _STATIC.read_text(encoding="utf-8"),
        "template": render_template("multi-interface-nginx.conf", Settings()),
    }


def _location_for(conf: str, uri: str) -> str:
    """The location nginx picks: exact, else first matching regex, else longest prefix."""
    locations = _LOCATION.findall(conf)
    for modifier, pattern in locations:
        if modifier == "=" and pattern == uri:
            return pattern
    for modifier, pattern in locations:
        if modifier.startswith("~") and re.search(
            pattern, uri, re.IGNORECASE if modifier == "~*" else 0
        ):
            return pattern
    prefixes = [p for m, p in locations if m in ("", "^~") and uri.startswith(p)]
    return max(prefixes, key=len)


@pytest.mark.parametrize("which", ["static", "template"])
@pytest.mark.parametrize(
    "uri",
    ["/api/v1/sources/abc/images/page-1.png", "/api/v1/x/y.JPG", "/api/v1/plugins/a.js"],
)
def test_api_paths_that_look_like_files_go_to_cortex(which: str, uri: str) -> None:
    assert _location_for(_confs()[which], uri) == "/api/"


@pytest.mark.parametrize("which", ["static", "template"])
def test_assets_uploads_and_pages_keep_their_locations(which: str) -> None:
    conf = _confs()[which]
    assert "png" in _location_for(conf, "/assets/logo.png")
    assert "sources" in _location_for(conf, "/api/v1/sources/batch")
    assert _location_for(conf, "/sources/abc") == "/"


def test_the_static_file_and_the_template_have_the_same_locations() -> None:
    """The interface image ships the static file, everything else the template."""
    confs = _confs()
    assert _LOCATION.findall(confs["static"]) == _LOCATION.findall(confs["template"])


def test_the_web_health_checks_ask_ipv4() -> None:
    """``localhost`` is ``::1`` first and nginx listens on IPv4 only.

    busybox ``wget`` does not try the second address, so the web container was
    marked unhealthy while it served every page.
    """
    docker = _STATIC.parents[1]
    files = [*docker.rglob("Dockerfile*"), *docker.rglob("docker-compose*.yml")]
    checks = [
        f"{path.relative_to(docker)}: {line.strip()}"
        for path in files
        for line in path.read_text(encoding="utf-8").splitlines()
        if "wget" in line and "--spider" in line
    ]
    assert checks
    assert [c for c in checks if "localhost" in c] == []


@pytest.mark.parametrize("which", ["static", "template"])
def test_cortex_is_found_again_at_a_new_address(which: str) -> None:
    """A plain name in ``proxy_pass`` is looked up once, when nginx starts.

    After only Cortex restarted, it could have another address, and every API call hung
    until nginx was restarted too.
    """
    conf = _confs()[which]
    upstream = re.search(r"^upstream cortex_api \{\n(.*?)^\}", conf, re.MULTILINE | re.DOTALL)
    assert upstream
    lines = [line.strip() for line in upstream[1].splitlines()]
    assert "server cortex.chaoscypher.internal:8080 resolve;" in lines
    assert any(line.startswith("zone ") for line in lines)  # nginx needs it for `resolve`
    # The engine's own name server, not a fixed address, and asked again soon.
    assert any(re.fullmatch(r"resolver \$\{NGINX_LOCAL_RESOLVERS\} valid=\ds .*", x) for x in lines)

    targets = set(re.findall(r"proxy_pass\s+(\S+);", conf))
    assert targets == {"http://cortex_api", "http://cortex_api/api/v1/auth/verify"}


def test_the_web_image_reads_the_name_servers_of_its_container() -> None:
    """Without the switch the base image leaves ``${NGINX_LOCAL_RESOLVERS}`` as it is."""
    dockerfile = _STATIC.parents[1] / "multi-container" / "interface" / "Dockerfile"
    assert "ENV NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1" in dockerfile.read_text(encoding="utf-8")


def test_nobody_outside_is_asked_who_cortex_is() -> None:
    """The web server needs no name from outside, so it gets no name server there."""
    compose = _STATIC.parents[1] / "multi-container" / "docker-compose.prod.yml"
    services = yaml.safe_load(compose.read_text(encoding="utf-8"))["services"]
    assert services["interface"]["dns"] == ["127.0.0.1"]
    assert services["interface"]["dns_opt"] == ["ndots:1"]


_DOCKER = _STATIC.parents[1]
_STACKS = ["docker-compose.dev.yml", "docker-compose.prod.yml"]


def _services(name: str) -> dict[str, dict]:
    text = (_DOCKER / "multi-container" / name).read_text(encoding="utf-8")
    return yaml.safe_load(text)["services"]


def test_no_shipped_file_points_at_a_bare_service_name() -> None:
    """The engine passes the bare name of a stopped container on to the network's name server.

    Whoever is called ``valkey`` or ``cortex`` there got the queue password and the jobs, or
    the sessions and the edge token.
    """
    names = "|".join(sorted({s for stack in _STACKS for s in _services(stack)}))
    pointing = re.compile(rf"""(?:HOST["',=\s]+|//|@|\bserver\s+|-h\s+)(?:{names})\.?(?![\w.-])""")
    assert all(
        pointing.search(line)
        for line in (
            "- QUEUE_HOST=valkey",
            'get("QUEUE_HOST", "valkey")',
            "URL=http://cortex:8080",
            "server cortex:8080 resolve;",
            "proxy_pass http://cortex/api;",
        )
    )

    templates = _DOCKER.parent / "core/src/chaoscypher_core/services/orchestration/templates"
    files = [
        _DOCKER / "docker-compose.yml",
        *(_DOCKER / "multi-container").rglob("*"),
        *(_DOCKER / "config").rglob("*"),
        *templates.glob("*.j2"),
    ]
    found = [
        f"{path.name}: {line.strip()}"
        for path in files
        if path.is_file() and path.suffix != ".pyc"
        for line in path.read_text(encoding="utf-8").splitlines()
        if pointing.search(line)
    ]
    assert found == []


@pytest.mark.parametrize("stack", _STACKS)
def test_the_services_have_the_names_they_are_asked_for(stack: str) -> None:
    services = _services(stack)
    # On the networks that the asking services are in.
    assert services["valkey"]["networks"]["backend"]["aliases"] == ["valkey.chaoscypher.internal"]
    assert services["cortex"]["networks"]["frontend"]["aliases"] == ["cortex.chaoscypher.internal"]
    assert services["interface"]["networks"] == ["frontend"]
    assert services["neuron"]["networks"] == ["backend"]
    assert "backend" in services["cortex"]["networks"]
    for name in ("cortex", "neuron"):
        # With the dot at the end the search domain is not added, which a home network
        # may answer for every name.
        assert "QUEUE_HOST=valkey.chaoscypher.internal." in services[name]["environment"]


def test_cortex_takes_the_name_the_dev_web_server_asks_for() -> None:
    """The dev server passes the name on as the Host header; an unknown one answers 421."""
    services = _services("docker-compose.dev.yml")
    assert (
        "VITE_API_URL=http://cortex.chaoscypher.internal:8080"
        in (services["interface"]["environment"])
    )
    hosts = next(e for e in services["cortex"]["environment"] if "ALLOWED_HOSTS" in e)
    assert "cortex.chaoscypher.internal" in hosts.rstrip("}").split(",")


def test_only_the_web_server_has_ndots_1() -> None:
    """With a working name server, Docker then asks outside first and that answer wins."""
    for stack in _STACKS:
        assert {n for n, s in _services(stack).items() if "dns_opt" in s} <= {"interface"}


def test_a_silent_old_address_holds_requests_up_only_briefly() -> None:
    """Every way to Cortex sets the time, also the check that leaves the shared file out."""
    conf = _confs()["static"]
    verify = conf[conf.index("location = /auth/verify") :].split("\n    }\n", 1)[0]
    shared = _STATIC.with_name("proxy-common.conf").read_text(encoding="utf-8")
    assert "proxy_connect_timeout 5s;" in verify
    assert "proxy_connect_timeout 5s;" in shared
