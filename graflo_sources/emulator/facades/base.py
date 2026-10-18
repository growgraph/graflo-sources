"""What a façade is: a named router under one prefix, with its own error shape.

A façade reads the world only through :class:`~graflo_sources.emulator.state.Emulator`
and guards each route with :func:`guarded`, which authenticates, checks the
scope, applies faults and the rate tier, and sets the rate headers.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from fastapi import APIRouter, Header, Response
from fastapi.responses import JSONResponse

from ..errors import EmulatorError, MalformedBody
from ..state import Emulator, Token


class Facade(Protocol):
    """A provider-shaped API over the shared world."""

    name: str
    prefix: str

    def router(self, emulator: Emulator) -> APIRouter:
        """The façade's routes, mounted under :attr:`prefix`."""
        ...

    def render_error(self, error: EmulatorError) -> JSONResponse:
        """*error* in this provider's error shape."""
        ...


def guarded(emulator: Emulator, scope: str, tier: str) -> Callable[..., Token]:
    """A dependency that admits a request holding *scope*, in rate tier *tier*."""

    def dependency(
        response: Response, authorization: str | None = Header(default=None)
    ) -> Token:
        token = emulator.authenticate(authorization, scope)
        gate = emulator.gate(token, tier)
        response.headers.update(gate.headers)
        if gate.malformed:
            raise MalformedBody()
        return token

    return dependency
