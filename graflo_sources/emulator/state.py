"""The emulator's state, independent of HTTP: clock, tokens, permissions,
faults, rate tiers, the recording write side, webhooks, OAuth and apps.

Façades read the world only through :class:`Emulator`, so every façade sees the
same clock, the same permission world and the same writes.
"""

from __future__ import annotations

import copy
import json
import math
import secrets
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field

from .errors import EmulatorError
from .signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign
from .world import Container, Message, World

ISO_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
INSTALLATION_TOKEN_TTL_S = 3600
CODE_TTL_S = 600

Deliverer = Callable[[str, bytes, dict[str, str]], int]


def iso(t: datetime) -> str:
    """*t* in the one sortable form every façade writes: UTC, microseconds, ``Z``."""
    return t.astimezone(UTC).strftime(ISO_FORMAT)


def parse_time(text: str) -> datetime:
    """Parse an ISO 8601 time; a time without a zone is UTC."""
    t = datetime.fromisoformat(text)
    return t if t.tzinfo else t.replace(tzinfo=UTC)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Token(_Model):
    """A credential the emulator issued or was seeded with.

    Attributes:
        value: The bearer string.
        kind: ``access`` and ``installation`` authenticate requests; ``refresh``
            only buys new ones.
        person: The person it acts as; ``None`` for an app installation.
        app_id: The app an installation token belongs to.
        scopes: What it may do.
        expires_at: When it stops working, on the emulator clock.
        client_id: The OAuth client it was issued to.
        revoked: Revoked or rotated away.
    """

    value: str
    kind: Literal["access", "refresh", "installation"] = "access"
    person: str | None = None
    app_id: str | None = None
    scopes: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None
    client_id: str | None = None
    revoked: bool = False


class Faults(_Model):
    """Fault knobs; each count is consumed by the next matching façade requests.

    Attributes:
        error_count: Requests answered with ``error_status``.
        error_status: The 5xx status to answer with.
        latency_ms: Delay added to every façade request.
        malformed_count: Requests answered with a body that is not JSON.
        rate_limit_count: Requests answered with ``429``.
        rate_limit_tier: Only requests in this tier; any tier when ``None``.
        retry_after_s: ``Retry-After`` on those ``429`` responses.
    """

    error_count: int = Field(default=0, ge=0)
    error_status: int = Field(default=503, ge=500, le=599)
    latency_ms: int = Field(default=0, ge=0)
    malformed_count: int = Field(default=0, ge=0)
    rate_limit_count: int = Field(default=0, ge=0)
    rate_limit_tier: str | None = None
    retry_after_s: int = Field(default=1, ge=0)


class MessageView(_Model):
    """A message as it stands at the current clock."""

    id: str
    container: str
    author: str
    text: str
    created_at: datetime
    updated_at: datetime
    thread: str | None = None
    broadcast: bool = False
    subtype: str | None = None


class RecordedWrite(_Model):
    """A write a façade accepted."""

    at: datetime
    facade: str
    route: str
    person: str | None
    body: dict[str, Any]
    result_id: str


class Subscription(_Model):
    """A registered webhook receiver; ``events`` empty means all events."""

    id: str
    url: str
    secret: str
    events: list[str] = Field(default_factory=list)


class Delivery(_Model):
    """One webhook delivery attempt."""

    subscription: str
    event: str
    url: str
    timestamp: str
    body: str
    signature: str
    status: int | None = None
    error: str | None = None


class GateResult(_Model):
    """What the gate decided for a request that may proceed."""

    headers: dict[str, str] = Field(default_factory=dict)
    malformed: bool = False


class AuthCode(_Model):
    code: str
    client_id: str
    redirect_uri: str
    person: str
    scopes: list[str]
    expires_at: datetime
    used: bool = False


class App(_Model):
    app_id: str
    public_key_pem: str
    scopes: list[str] = Field(default_factory=list)


def deliver_http(url: str, body: bytes, headers: dict[str, str]) -> int:
    """POST *body* to *url*; return the status code."""
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


class EmulatorSnapshot:
    """An emulator's mutable state at one moment, from :meth:`Emulator.snapshot`."""

    __slots__ = ("_state",)

    def __init__(self, state: dict[str, Any]) -> None:
        self._state = state


#: What a snapshot leaves out: what the emulator was built with, and its lock.
_NOT_STATE = frozenset({"world", "deliver", "lock"})


class Emulator:
    """All mutable emulator state, behind one lock.

    Args:
        world: The fixture world.
        deliver: Sends one webhook; HTTP POST by default.
    """

    def __init__(self, world: World, deliver: Deliverer | None = None) -> None:
        self.world = world
        self.deliver = deliver or deliver_http
        self.lock = threading.RLock()
        self._now = world.start
        self.tokens: dict[str, Token] = {
            g.token: Token(
                value=g.token,
                person=g.person,
                scopes=list(g.scopes),
                expires_at=g.expires_at,
            )
            for g in world.tokens
        }
        self.codes: dict[str, AuthCode] = {}
        self.apps: dict[str, App] = {}
        self.faults = Faults()
        self.writes: list[RecordedWrite] = []
        self.posted: list[Message] = []
        self.subscriptions: list[Subscription] = []
        self.deliveries: list[Delivery] = []
        self._rate: dict[tuple[str, str], tuple[float, int]] = {}

    # --- snapshots ---------------------------------------------------------

    def snapshot(self) -> EmulatorSnapshot:
        """Its state now: clock, tokens, apps, faults, writes, posts and deliveries."""
        with self.lock:
            return EmulatorSnapshot(
                copy.deepcopy(
                    {k: v for k, v in vars(self).items() if k not in _NOT_STATE}
                )
            )

    def restore(self, snapshot: EmulatorSnapshot) -> None:
        """Put back the state of *snapshot*, in place: a served app serves it at once.

        The snapshot is kept as it was, so it can be restored again.
        """
        with self.lock:
            for name, value in copy.deepcopy(snapshot._state).items():
                setattr(self, name, value)

    # --- clock -------------------------------------------------------------

    def now(self) -> datetime:
        """The emulator clock."""
        with self.lock:
            return self._now

    def set_time(self, t: datetime) -> list[Delivery]:
        """Move the clock to *t* and deliver the events it passes.

        Raises:
            EmulatorError: *t* is before the current time.
        """
        t = t.astimezone(UTC)
        with self.lock:
            if t < self._now:
                raise EmulatorError(
                    400, "clock_backwards", "the clock only moves forward"
                )
            old, self._now = self._now, t
            events = self._events_between(old, t)
        return self._send(events)

    def advance(self, seconds: float) -> list[Delivery]:
        """Move the clock forward by *seconds*; see :meth:`set_time`."""
        return self.set_time(self.now() + timedelta(seconds=seconds))

    # --- auth --------------------------------------------------------------

    def issue(
        self,
        person: str | None,
        scopes: list[str],
        *,
        kind: Literal["access", "refresh", "installation"] = "access",
        ttl_s: int | None = None,
        client_id: str | None = None,
        app_id: str | None = None,
    ) -> Token:
        """Mint a token on the emulator clock."""
        prefix = {"access": "emu-at-", "refresh": "emu-rt-", "installation": "emu-it-"}[
            kind
        ]
        with self.lock:
            token = Token(
                value=prefix + secrets.token_urlsafe(18),
                kind=kind,
                person=person,
                app_id=app_id,
                scopes=list(scopes),
                expires_at=self._now + timedelta(seconds=ttl_s) if ttl_s else None,
                client_id=client_id,
            )
            self.tokens[token.value] = token
            return token

    def authenticate(self, authorization: str | None, scope: str) -> Token:
        """The token behind an ``Authorization`` header, if it may use *scope*.

        Raises:
            EmulatorError: 401 when absent, unknown, revoked or expired; 403
                when the scope is missing.
        """
        if not authorization or not authorization.lower().startswith("bearer "):
            raise EmulatorError(401, "not_authed", "no bearer token")
        value = authorization.split(" ", 1)[1].strip()
        with self.lock:
            token = self.tokens.get(value)
            if token is None or token.kind == "refresh":
                raise EmulatorError(401, "invalid_auth", "unknown token")
            if token.revoked:
                raise EmulatorError(401, "token_revoked", "token was revoked")
            if token.expires_at is not None and token.expires_at <= self._now:
                raise EmulatorError(401, "token_expired", "token has expired")
            if scope not in token.scopes:
                raise EmulatorError(
                    403,
                    "missing_scope",
                    f"token lacks scope {scope}",
                    {"X-Needed-Scope": scope},
                )
            return token

    # --- faults and rate tiers ----------------------------------------------

    def set_faults(self, faults: Faults) -> None:
        """Replace the fault knobs."""
        with self.lock:
            self.faults = faults

    def gate(self, token: Token, tier: str) -> GateResult:
        """Apply latency, injected faults and the rate tier to one request.

        Raises:
            EmulatorError: An injected ``429`` or 5xx, or the tier is exhausted.
        """
        with self.lock:
            faults = self.faults
            latency = faults.latency_ms
            if faults.rate_limit_count and faults.rate_limit_tier in (None, tier):
                faults.rate_limit_count -= 1
                raise EmulatorError(
                    429,
                    "ratelimited",
                    "rate limited",
                    {"Retry-After": str(faults.retry_after_s)},
                )
            if faults.error_count:
                faults.error_count -= 1
                raise EmulatorError(
                    faults.error_status, "fatal_error", "injected fault"
                )
            malformed = False
            if faults.malformed_count:
                faults.malformed_count -= 1
                malformed = True
            headers = self._count(token.value, tier)
        if latency:
            time.sleep(latency / 1000)
        return GateResult(headers=headers, malformed=malformed)

    def _count(self, token: str, tier: str) -> dict[str, str]:
        spec = self.world.rate_tiers.get(tier)
        if spec is None:
            return {}
        now = time.monotonic()
        start, count = self._rate.get((token, tier), (now, 0))
        if now - start >= spec.window_s:
            start, count = now, 0
        reset_in = spec.window_s - (now - start)
        reset_at = str(math.ceil(time.time() + reset_in))
        if count >= spec.limit:
            raise EmulatorError(
                429,
                "ratelimited",
                f"tier {tier} exhausted",
                {
                    "Retry-After": str(max(1, math.ceil(reset_in))),
                    "X-RateLimit-Limit": str(spec.limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": reset_at,
                },
            )
        self._rate[(token, tier)] = (start, count + 1)
        return {
            "X-RateLimit-Limit": str(spec.limit),
            "X-RateLimit-Remaining": str(spec.limit - count - 1),
            "X-RateLimit-Reset": reset_at,
        }

    # --- the permission world -------------------------------------------------

    def can_see(self, token: Token, container: Container) -> bool:
        """Whether *token*'s holder may read *container*: a public one, or one
        they are a member of now."""
        now = self.now()
        if not container.private_at(now):
            return True
        return token.person is not None and token.person in container.members_at(now)

    def visible_containers(self, token: Token) -> list[Container]:
        """The containers *token* may read, in world order."""
        return [c for c in self.world.containers if self.can_see(token, c)]

    def _view(self, message: Message, now: datetime) -> MessageView | None:
        if message.at > now:
            return None
        if message.deleted_at is not None and message.deleted_at <= now:
            return None
        text, updated = message.text, message.at
        for edit in message.edits:
            if edit.at <= now:
                text, updated = edit.text, edit.at
        return MessageView(
            id=message.id,
            container=message.container,
            author=message.author,
            text=text,
            created_at=message.at,
            updated_at=updated,
            thread=message.thread,
            broadcast=message.broadcast,
        )

    def messages(self) -> list[MessageView]:
        """Every message as it stands now, oldest change first."""
        with self.lock:
            now = self._now
            views = [self._view(m, now) for m in [*self.world.messages, *self.posted]]
        found = [v for v in views if v is not None]
        return sorted(found, key=lambda v: (v.updated_at, v.id))

    def visible_messages(
        self,
        token: Token,
        *,
        container: str | None = None,
        since: datetime | None = None,
    ) -> list[MessageView]:
        """Messages *token* may read, changed after *since*, oldest change first.

        Raises:
            EmulatorError: *container* is unknown or not visible (404, as
                providers answer for a container the caller cannot see).
        """
        if container is not None:
            found = self.world.container(container)
            if found is None or not self.can_see(token, found):
                raise EmulatorError(
                    404, "channel_not_found", f"no container {container}"
                )
        visible = {c.id for c in self.visible_containers(token)}
        return [
            m
            for m in self.messages()
            if m.container in visible
            and (container is None or m.container == container)
            and (since is None or m.updated_at > since)
        ]

    # --- the recording write side ----------------------------------------------

    def post_message(
        self,
        token: Token,
        *,
        facade: str,
        route: str,
        container: str,
        text: str,
        thread: str | None = None,
    ) -> MessageView:
        """Accept a posted message, record the write, and make it readable.

        Raises:
            EmulatorError: No person behind the token, an invisible container or
                thread, or an empty text.
        """
        if token.person is None:
            raise EmulatorError(403, "not_allowed_token_type", "only a person may post")
        target = self.world.container(container)
        if target is None or not self.can_see(token, target):
            raise EmulatorError(404, "channel_not_found", f"no container {container}")
        if not text.strip():
            raise EmulatorError(400, "no_text", "text is empty")
        with self.lock:
            if thread is not None:
                parent = next(
                    (
                        m
                        for m in self.messages()
                        if m.id == thread and m.container == container
                    ),
                    None,
                )
                if parent is None:
                    raise EmulatorError(404, "thread_not_found", f"no message {thread}")
            # Two writes never share a time, so a watermark never splits them.
            if self.posted and self.posted[-1].at >= self._now:
                self._now = self.posted[-1].at + timedelta(microseconds=1)
            at = self._now
            message = Message(
                id=f"W{len(self.posted) + 1}",
                container=container,
                author=token.person,
                at=at,
                text=text,
                thread=thread,
            )
            self.posted.append(message)
            self.writes.append(
                RecordedWrite(
                    at=self._now,
                    facade=facade,
                    route=route,
                    person=token.person,
                    body={"container": container, "text": text, "thread": thread},
                    result_id=message.id,
                )
            )
            view = self._view(message, at)
        assert view is not None
        self._send([("message.created", view)])
        return view

    # --- webhooks -----------------------------------------------------------

    def subscribe(
        self, url: str, secret: str, events: list[str] | None = None
    ) -> Subscription:
        """Register a webhook receiver."""
        with self.lock:
            sub = Subscription(
                id=f"S{len(self.subscriptions) + 1}",
                url=url,
                secret=secret,
                events=events or [],
            )
            self.subscriptions.append(sub)
            return sub

    def _events_between(
        self, old: datetime, new: datetime
    ) -> list[tuple[str, MessageView]]:
        events: list[tuple[datetime, str, MessageView]] = []
        for message in self.world.messages:
            if old < message.at <= new:
                view = self._view(message, message.at)
                assert view is not None
                events.append((message.at, "message.created", view))
            for edit in message.edits:
                if old < edit.at <= new:
                    view = self._view(message, edit.at)
                    assert view is not None
                    events.append((edit.at, "message.updated", view))
        events.sort(key=lambda e: (e[0], e[2].id))
        return [(name, view) for _, name, view in events]

    def _send(self, events: list[tuple[str, MessageView]]) -> list[Delivery]:
        with self.lock:
            subs = list(self.subscriptions)
            timestamp = str(int(self._now.timestamp()))
        sent: list[Delivery] = []
        for name, view in events:
            payload = json.dumps(
                {
                    "event": name,
                    "installation": self.world.installation.id,
                    "message": view.model_dump(mode="json"),
                },
                separators=(",", ":"),
                sort_keys=True,
            ).encode()
            for sub in subs:
                if sub.events and name not in sub.events:
                    continue
                signature = sign(sub.secret, timestamp, payload)
                delivery = Delivery(
                    subscription=sub.id,
                    event=name,
                    url=sub.url,
                    timestamp=timestamp,
                    body=payload.decode(),
                    signature=signature,
                )
                try:
                    delivery.status = self.deliver(
                        sub.url,
                        payload,
                        {
                            "Content-Type": "application/json",
                            TIMESTAMP_HEADER: timestamp,
                            SIGNATURE_HEADER: signature,
                        },
                    )
                except Exception as exc:  # noqa: BLE001 -- a dead receiver is recorded, not raised
                    delivery.error = f"{type(exc).__name__}: {exc}"
                sent.append(delivery)
        with self.lock:
            self.deliveries.extend(sent)
        return sent

    # --- OAuth ----------------------------------------------------------------

    def _client(self, client_id: str | None, client_secret: str | None):
        client = next(
            (c for c in self.world.oauth_clients if c.client_id == client_id), None
        )
        if client is None or (
            client_secret is not None and client.client_secret != client_secret
        ):
            raise EmulatorError(401, "invalid_client", "unknown client or bad secret")
        return client

    def authorize(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        scope: str,
        state: str | None,
        login_hint: str | None,
    ) -> str:
        """Consent on behalf of *login_hint* and return the redirect URL with a code.

        Raises:
            EmulatorError: Unknown client, unregistered redirect, unknown person
                or a scope the client may not ask for.
        """
        client = self._client(client_id, None)
        if redirect_uri not in client.redirect_uris:
            raise EmulatorError(
                400, "invalid_request", "redirect_uri is not registered"
            )
        people = {p.key for p in self.world.people}
        if login_hint not in people:
            raise EmulatorError(
                400, "invalid_request", "login_hint must name a fixture person"
            )
        scopes = [s for s in scope.replace(",", " ").split() if s]
        if any(s not in client.scopes for s in scopes):
            raise EmulatorError(
                400, "invalid_scope", "scope not allowed for this client"
            )
        with self.lock:
            code = AuthCode(
                code="emu-code-" + secrets.token_urlsafe(12),
                client_id=client_id,
                redirect_uri=redirect_uri,
                person=login_hint,
                scopes=scopes,
                expires_at=self._now + timedelta(seconds=CODE_TTL_S),
            )
            self.codes[code.code] = code
        query = {"code": code.code, **({"state": state} if state is not None else {})}
        return f"{redirect_uri}?{urlencode(query)}"

    def _pair(self, person: str, scopes: list[str], client_id: str) -> dict[str, Any]:
        ttl = self.world.access_ttl_s
        access = self.issue(person, scopes, ttl_s=ttl, client_id=client_id)
        refresh = self.issue(person, scopes, kind="refresh", client_id=client_id)
        return {
            "access_token": access.value,
            "token_type": "bearer",
            "expires_in": ttl,
            "refresh_token": refresh.value,
            "scope": " ".join(scopes),
        }

    def token(self, form: dict[str, str]) -> dict[str, Any]:
        """The token endpoint: ``authorization_code`` and ``refresh_token`` grants.

        A refresh rotates: the refresh token used is revoked, and a second use
        of it is ``invalid_grant``.

        Raises:
            EmulatorError: An RFC 6749 error code.
        """
        client = self._client(form.get("client_id"), form.get("client_secret", ""))
        grant = form.get("grant_type")
        with self.lock:
            if grant == "authorization_code":
                code = self.codes.get(form.get("code", ""))
                if (
                    code is None
                    or code.used
                    or code.client_id != client.client_id
                    or code.redirect_uri != form.get("redirect_uri")
                    or code.expires_at <= self._now
                ):
                    raise EmulatorError(400, "invalid_grant", "bad or used code")
                code.used = True
                return self._pair(code.person, code.scopes, client.client_id)
            if grant == "refresh_token":
                old = self.tokens.get(form.get("refresh_token", ""))
                if (
                    old is None
                    or old.kind != "refresh"
                    or old.revoked
                    or old.client_id != client.client_id
                    or old.person is None
                ):
                    raise EmulatorError(400, "invalid_grant", "bad refresh token")
                old.revoked = True
                return self._pair(old.person, old.scopes, client.client_id)
        raise EmulatorError(400, "unsupported_grant_type", f"grant {grant!r}")

    def revoke(self, value: str) -> None:
        """Revoke a token; an unknown token is ignored, as RFC 7009 asks."""
        with self.lock:
            token = self.tokens.get(value)
            if token is not None:
                token.revoked = True

    # --- apps -----------------------------------------------------------------

    def register_app(self, app_id: str, public_key_pem: str, scopes: list[str]) -> None:
        """Register an app by its public key."""
        with self.lock:
            self.apps[app_id] = App(
                app_id=app_id, public_key_pem=public_key_pem, scopes=scopes
            )

    def installation_token(self, authorization: str | None, app_id: str) -> Token:
        """Trade an app's RS256 JWT for an installation token.

        An installation token reads public containers only.

        Raises:
            EmulatorError: 401 for an unknown app or a JWT that fails verification.
        """
        from .jwt import JWTError, verify_rs256

        app = self.apps.get(app_id)
        if app is None:
            raise EmulatorError(404, "not_found", f"no app {app_id}")
        if not authorization or not authorization.lower().startswith("bearer "):
            raise EmulatorError(401, "not_authed", "an app JWT is required")
        try:
            verify_rs256(
                authorization.split(" ", 1)[1].strip(),
                app.public_key_pem.encode(),
                issuer=app_id,
                now=self.now(),
            )
        except JWTError as exc:
            raise EmulatorError(401, "bad_jwt", str(exc)) from exc
        return self.issue(
            None,
            app.scopes,
            kind="installation",
            ttl_s=INSTALLATION_TOKEN_TTL_S,
            app_id=app_id,
        )
