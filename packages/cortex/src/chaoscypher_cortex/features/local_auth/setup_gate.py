# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Who may create the account, and the answer about network access that comes with it."""

from __future__ import annotations

import os
import threading
from typing import TYPE_CHECKING, Any

import structlog
from fastapi import HTTPException
from pydantic import SecretStr

from chaoscypher_core.app_config.network_access import (
    ALLOWED_HOSTS_ENVS,
    NETWORK_ACCESS_ENVS,
    security_in_force,
    variable_that_is_set,
)
from chaoscypher_core.services.local_auth import (
    SETUP_CODE_ENV,
    CredentialsFile,
    SetupCode,
    announce,
)
from chaoscypher_core.utils.filelock import held_lock
from chaoscypher_core.utils.host_header import request_hostname
from chaoscypher_core.utils.network_access import (
    NetworkAccess,
    PublishedOn,
    Surroundings,
    hosts_with,
    read_surroundings,
    setup_code_needed,
)
from chaoscypher_cortex.features.local_auth.bearer_throttle import FailureThrottle
from chaoscypher_cortex.shared.api.responses import ErrorDetail
from chaoscypher_cortex.shared.network_access import (
    caller_of,
    would_be_refused,
    would_lose_access,
)


if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from pathlib import Path

    from starlette.types import Scope

    from chaoscypher_core.app_config import SecuritySettings, Settings


logger = structlog.get_logger(__name__)


def _refused(status_code: int, code: str, message: str, **more: Any) -> HTTPException:
    """The answer to a setup that is not let through."""
    detail = ErrorDetail(code=code, message=message).model_dump()
    return HTTPException(status_code=status_code, detail=detail, **more)


class SetupGate:
    """Guards ``POST /auth/setup`` until the account exists."""

    def __init__(
        self,
        code: SetupCode,
        *,
        lock_path: Path,
        has_account: Callable[[], bool],
        settings_provider: Callable[[], Settings],
        save_settings: Callable[[dict[str, Any]], object],
        place_provider: Callable[[], Surroundings] = read_surroundings,
        show: Callable[[SetupCode], None] = announce,
    ) -> None:
        """Bind the gate to its collaborators.

        Args:
            code: The setup code of this installation.
            lock_path: The file that lets one setup through at a time, whatever the process.
            has_account: Whether the account exists.
            settings_provider: Returns the current settings.
            save_settings: Saves a partial settings update and applies it.
            place_provider: Returns what the process knows of its network place.
            show: Shows the code to the person at the server.
        """
        self._code = code
        self._lock_path = lock_path
        self._has_account = has_account
        self._settings = settings_provider
        self._save = save_settings
        self._place = place_provider
        self._show = show
        self._shown = False
        self._shown_lock = threading.Lock()
        limits = settings_provider().rate_limit
        self._wrong_codes = FailureThrottle(
            limit=limits.setup_max_requests,
            window_seconds=limits.setup_window_seconds,
            block_seconds=limits.setup_window_seconds,
        )
        self._limit = f"{limits.setup_max_requests}/{limits.setup_window_seconds}s"
        self._wait_seconds = limits.setup_window_seconds

    def alone(self) -> AbstractContextManager[None]:
        """Hold off every other setup, also one in another server process.

        The loser must find the account there before it saves an answer of its own.
        """
        return held_lock(self._lock_path)

    def code_needed(self, scope: Scope) -> bool:
        """Whether this caller must give the setup code."""
        return setup_code_needed(caller_of(scope, self._settings()), self._place())

    def show_code_once(self) -> None:
        """Show the code to the person at the server, once for each account to be made."""
        with self._shown_lock:
            if self._shown:
                return
            self._show(self._code)
            self._shown = True

    def at_start(self) -> None:
        """Drop a code nobody needs any more, or show the one that will be asked for."""
        if self._has_account():
            self._code.discard()
            return
        place = self._place()
        if place.container and place.published_on is not PublishedOn.THIS_COMPUTER:
            self.show_code_once()

    def check_code(self, scope: Scope, given: str | None) -> None:
        """Refuse a caller that needs the setup code and has not given the right one.

        Only wrong codes count towards the limit, and the right one passes it: callers can
        share one address, and somebody's guesses must not keep the owner out. That makes a
        made code no easier to find, its 49 random bits are out of reach at any speed. A
        chosen code may be a weaker one, so there the limit holds for every code.
        """
        if not self.code_needed(scope):
            return
        if not given:
            self.show_code_once()
            raise _refused(
                403,
                "SETUP_CODE_NEEDED",
                "Creating the account from here needs the setup code. It is in the "
                "server's log or terminal.",
            )
        caller = caller_of(scope, self._settings()).address
        right = self._code.matches(given)
        over_limit = self._wrong_codes.is_blocked(caller)
        if right and not (over_limit and self._code.is_chosen):
            return
        if over_limit:
            raise _refused(
                429,
                "rate_limited",
                "Too many wrong setup codes. Please try again later.",
                headers={"Retry-After": str(self._wait_seconds)},
            )
        if self._wrong_codes.record_failure(caller):
            logger.warning("setup_code_limit_reached", client_ip=caller, limit=self._limit)
        self.show_code_once()
        raise _refused(
            403,
            "SETUP_CODE_WRONG",
            "That is not the setup code. It is in the server's log or terminal.",
        )

    def check_answer(self, scope: Scope, access: NetworkAccess, *, accepted: bool) -> None:
        """Refuse an answer that would not hold, or that would lock its own sender out.

        Raises:
            HTTPException: 400 without a Host header, else 409. An environment variable wins over the answer, or over the
                name this caller uses; or the caller could not come back and has not said
                that this is meant.
        """
        settings = self._settings()
        caller, place = caller_of(scope, settings), self._place()
        in_force = security_in_force(self._with_answer(scope, access))
        if in_force.network_access is not access:
            raise _refused(
                409,
                "SET_BY_ENVIRONMENT",
                f"The environment variable {variable_that_is_set(NETWORK_ACCESS_ENVS)} decides "
                f"who can reach this installation ({in_force.network_access}), and it wins over "
                "the answer given here. Choose the same answer, or change or remove the variable "
                "and start the server again.",
            )
        if access is NetworkAccess.THIS_COMPUTER:
            if not accepted and would_lose_access(caller, place, settings):
                raise _refused(
                    409,
                    "WOULD_LOSE_ACCESS",
                    "With 'only this computer' you could not open Chaos Cypher from here any "
                    "more. Send accept_losing_access to do it all the same.",
                )
            return
        if would_be_refused(caller, place, in_force):
            if not request_hostname(caller.host):
                raise _refused(400, "HOST_HEADER_MISSING", "The request has no Host header.")
            raise _refused(
                409,
                "SET_BY_ENVIRONMENT",
                f"The environment variable {variable_that_is_set(ALLOWED_HOSTS_ENVS)} lists the "
                f"names Chaos Cypher answers to, and '{request_hostname(caller.host)}' is not one "
                "of them. Add it there and start the server again, or open the setup by the IP "
                "address of this server.",
            )

    def _with_answer(self, scope: Scope, access: NetworkAccess) -> SecuritySettings:
        """The security settings with this answer.

        With the home network, the name this caller used joins the allowed ones: it has
        given the setup code, and it would be refused otherwise.
        """
        settings = self._settings()
        security = settings.security.model_copy(update={"network_access": access})
        caller = caller_of(scope, settings)
        if access is NetworkAccess.HOME_NETWORK and would_be_refused(
            caller, self._place(), security
        ):
            security.allowed_hosts = hosts_with(security.allowed_hosts, caller.host)
        return security

    def save_answer(self, scope: Scope, access: NetworkAccess) -> dict[str, Any]:
        """Save who may reach this installation; the values before it."""
        saved = {"network_access", "allowed_hosts"}
        before = self._settings().security.model_dump(include=saved)
        self._save({"security": self._with_answer(scope, access).model_dump(include=saved)})
        return before

    def take_answer_back(self, before: dict[str, Any]) -> None:
        """Undo :meth:`save_answer`: this setup made no account.

        If there is one all the same, somebody else made it. No answer would open the
        installation to everybody then, so it gets the narrow one.
        """
        if before["network_access"] is NetworkAccess.UNANSWERED and self._has_account():
            before = {**before, "network_access": NetworkAccess.THIS_COMPUTER}
        self._save({"security": before})

    def forget_code(self) -> None:
        """The account exists. A later one, after a forgotten password, gets a new code."""
        self._code.discard()
        with self._shown_lock:
            self._shown = False


def build_setup_gate(credentials_path: Path) -> SetupGate:
    """The gate of the installation whose credentials are at ``credentials_path``."""
    from chaoscypher_core.app_config import get_config_manager, get_settings

    chosen = os.environ.get(SETUP_CODE_ENV)
    return SetupGate(
        SetupCode(credentials_path, SecretStr(chosen) if chosen else None),
        lock_path=credentials_path.with_name("setup.lock"),
        has_account=CredentialsFile(credentials_path).is_initialized,
        settings_provider=get_settings,
        save_settings=lambda updates: get_config_manager().update_settings(
            updates, may_take_answer_back=True
        ),
    )


__all__ = ["SetupGate", "build_setup_gate"]
