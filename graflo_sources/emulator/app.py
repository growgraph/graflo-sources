"""The emulator app: every façade plus the admin, OAuth and app routes.

Admin routes live under ``/_emu`` and take no credential: the emulator is a
test fixture and must never be exposed beyond a test network.
"""

from __future__ import annotations

import base64
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from .errors import EmulatorError, MalformedBody
from .facades.base import Facade
from .facades.generic import GenericFacade
from .facades.jira import JiraFacade
from .facades.slack import SlackFacade
from .signing import SIGNATURE_HEADER, TIMESTAMP_HEADER
from .state import Deliverer, Emulator, Faults, iso
from .world import World

MALFORMED_BODY = b'{"items": [{"id": '


class ClockUpdate(BaseModel):
    """Set the clock to ``set``, or move it by ``advance_s``."""

    model_config = ConfigDict(extra="forbid")

    set: datetime | None = None
    advance_s: float | None = Field(default=None, ge=0)


class WebhookRegistration(BaseModel):
    """A receiver URL, its signing secret, and the events it wants (all if empty)."""

    model_config = ConfigDict(extra="forbid")

    url: str
    secret: str = Field(min_length=1)
    events: list[str] = Field(default_factory=list)


class TokenRequest(BaseModel):
    """Mint an access token for a fixture person."""

    model_config = ConfigDict(extra="forbid")

    person: str
    scopes: list[str] = Field(default_factory=list)
    ttl_s: int | None = Field(default=None, gt=0)


class AppRegistration(BaseModel):
    """Register an app by its RSA public key (PEM)."""

    model_config = ConfigDict(extra="forbid")

    app_id: str = Field(min_length=1)
    public_key_pem: str
    scopes: list[str] = Field(default_factory=list)


def default_facades() -> list[Facade]:
    """The façades the emulator serves by default."""
    return [GenericFacade(), SlackFacade(), JiraFacade()]


def _oauth_error(error: EmulatorError) -> JSONResponse:
    return JSONResponse(
        {"error": error.code, "error_description": error.message},
        status_code=error.status,
        headers=error.headers,
    )


def _plain_error(error: EmulatorError) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": error.code, "message": error.message}},
        status_code=error.status,
        headers=error.headers,
    )


async def _form(request: Request) -> dict[str, str]:
    """A form body, plus HTTP Basic client credentials when sent."""
    body = (await request.body()).decode()
    form = {k: v[0] for k, v in parse_qs(body).items()}
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("basic "):
        user, _, secret = (
            base64.b64decode(auth.split(" ", 1)[1]).decode().partition(":")
        )
        form.setdefault("client_id", user)
        form.setdefault("client_secret", secret)
    return form


def create_app(
    world: World | None = None,
    *,
    facades: list[Facade] | None = None,
    deliver: Deliverer | None = None,
    emulator: Emulator | None = None,
) -> FastAPI:
    """Build the emulator app.

    Args:
        world: The world to serve; required unless *emulator* is given.
        facades: Façades to serve; :func:`default_facades` by default.
        deliver: Webhook sender; HTTP POST by default.
        emulator: An existing state to serve instead of a new one.
    """
    if emulator is None:
        if world is None:
            raise TypeError("create_app needs a world or an emulator")
        emulator = Emulator(world, deliver=deliver)
    emu = emulator
    served = facades if facades is not None else default_facades()
    app = FastAPI(title="graflo-sources emulator", version="1")
    app.state.emulator = emu
    app.state.facades = served

    def owner(path: str) -> Facade | None:
        return next((f for f in served if path.startswith(f.prefix + "/")), None)

    @app.exception_handler(EmulatorError)
    async def on_emulator_error(request: Request, exc: EmulatorError) -> Response:
        facade = owner(request.url.path)
        if facade is not None:
            return facade.render_error(exc)
        if request.url.path.startswith("/oauth/"):
            return _oauth_error(exc)
        return _plain_error(exc)

    @app.exception_handler(MalformedBody)
    async def on_malformed(request: Request, exc: MalformedBody) -> Response:
        return Response(MALFORMED_BODY, status_code=200, media_type="application/json")

    @app.exception_handler(RequestValidationError)
    async def on_invalid(request: Request, exc: RequestValidationError) -> Response:
        error = EmulatorError(400, "invalid_arguments", str(exc.errors()))
        facade = owner(request.url.path)
        return facade.render_error(error) if facade is not None else _plain_error(error)

    for facade in served:
        app.include_router(facade.router(emu))

    # --- admin -------------------------------------------------------------

    @app.get("/_emu/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "facades": [f.name for f in served]}

    @app.get("/_emu/clock")
    def get_clock() -> dict[str, Any]:
        return {"now": iso(emu.now())}

    @app.post("/_emu/clock")
    def move_clock(update: ClockUpdate) -> dict[str, Any]:
        if update.set is not None:
            sent = emu.set_time(update.set)
        else:
            sent = emu.advance(update.advance_s or 0)
        return {"now": iso(emu.now()), "deliveries": [d.model_dump() for d in sent]}

    @app.get("/_emu/faults")
    def get_faults() -> dict[str, Any]:
        return emu.faults.model_dump()

    @app.put("/_emu/faults")
    def set_faults(faults: Faults) -> dict[str, Any]:
        emu.set_faults(faults)
        return faults.model_dump()

    @app.delete("/_emu/faults")
    def clear_faults() -> dict[str, Any]:
        emu.set_faults(Faults())
        return emu.faults.model_dump()

    @app.get("/_emu/writes")
    def list_writes() -> list[dict[str, Any]]:
        return [w.model_dump(mode="json") for w in emu.writes]

    @app.post("/_emu/webhooks", status_code=201)
    def register_webhook(body: WebhookRegistration) -> dict[str, Any]:
        sub = emu.subscribe(body.url, body.secret, body.events)
        return {
            "id": sub.id,
            "signature_header": SIGNATURE_HEADER,
            "timestamp_header": TIMESTAMP_HEADER,
        }

    @app.get("/_emu/deliveries")
    def list_deliveries() -> list[dict[str, Any]]:
        return [d.model_dump() for d in emu.deliveries]

    @app.post("/_emu/tokens", status_code=201)
    def mint_token(body: TokenRequest) -> dict[str, Any]:
        if body.person not in {p.key for p in emu.world.people}:
            raise EmulatorError(404, "not_found", f"no person {body.person}")
        token = emu.issue(body.person, body.scopes, ttl_s=body.ttl_s)
        return {
            "token": token.value,
            "expires_at": iso(token.expires_at) if token.expires_at else None,
        }

    @app.post("/_emu/apps", status_code=201)
    def register_app(body: AppRegistration) -> dict[str, Any]:
        emu.register_app(body.app_id, body.public_key_pem, body.scopes)
        return {"app_id": body.app_id}

    # --- OAuth ---------------------------------------------------------------

    @app.get("/oauth/authorize")
    def authorize(
        client_id: str,
        redirect_uri: str,
        scope: str = "",
        state: str | None = None,
        login_hint: str | None = None,
        response_type: str = "code",
    ) -> RedirectResponse:
        if response_type != "code":
            raise EmulatorError(400, "unsupported_response_type", response_type)
        url = emu.authorize(
            client_id=client_id,
            redirect_uri=redirect_uri,
            scope=scope,
            state=state,
            login_hint=login_hint,
        )
        return RedirectResponse(url, status_code=302)

    @app.post("/oauth/token")
    async def token(request: Request) -> dict[str, Any]:
        return emu.token(await _form(request))

    @app.post("/oauth/revoke")
    async def revoke(request: Request) -> Response:
        form = await _form(request)
        emu.revoke(form.get("token", ""))
        return Response(status_code=200)

    # --- apps ----------------------------------------------------------------

    @app.post("/apps/{app_id}/access_tokens", status_code=201)
    def installation_token(
        app_id: str, authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        token = emu.installation_token(authorization, app_id)
        assert token.expires_at is not None
        return {"token": token.value, "expires_at": iso(token.expires_at)}

    return app
