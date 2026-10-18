"""The Slack façade: the Web API methods a Slack kit reads, and the page a permalink opens.

Under ``/slack``:

* ``GET /api/conversations.list`` -- ``types`` of ``public_channel`` and
  ``private_channel``; a private channel is listed to its members only.
* ``GET /api/conversations.history`` -- a channel's top-level messages, newest
  first; ``oldest`` and ``latest`` are exclusive unless ``inclusive``.
* ``GET /api/conversations.replies`` -- a thread: the parent always, then
  the replies inside the same window.
* ``GET /api/conversations.members``, ``GET /api/users.list`` -- membership and
  people; ``profile.email`` only with ``users:read.email``.
* ``POST /api/chat.postMessage`` -- JSON or form; the message is readable at
  once, past any earlier ``ts``.
* ``GET /archives/{channel}/p{digits}`` -- the message page, as HTML, for the
  token in the ``Authorization`` header or the ``emu_slack_token`` cookie,
  which ``GET /signin?token=`` sets.

Lists page by cursor at ``response_metadata.next_cursor``, empty on the last
page. Errors are ``{"ok": false, "error": <code>}`` with HTTP 200, as Slack
answers; ``ratelimited`` is HTTP 429 with ``Retry-After``, and an injected
5xx keeps its status. A message's ``ts`` is its posting time.
"""

from __future__ import annotations

import calendar
import html
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Header, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from ..errors import EmulatorError, MalformedBody
from ..state import Emulator, MessageView, Token
from ..world import Container, Person
from .generic import decode_cursor, encode_cursor

MAX_PAGE = 1000
TOKEN_COOKIE = "emu_slack_token"
CHANNEL_TYPES = {"public_channel": "public", "private_channel": "private"}
_TS = re.compile(r"^\d{1,12}(\.\d{1,6})?$")
_PERMALINK = re.compile(r"^p(\d{7,18})$")


def slack_ts(t: datetime) -> str:
    """*t* as a Slack ``ts``: epoch seconds, a dot, six digits of microseconds."""
    t = t.astimezone(UTC)
    return f"{calendar.timegm(t.utctimetuple())}.{t.microsecond:06d}"


def parse_ts(text: str, code: str) -> datetime:
    """The time a Slack ``ts`` stands for.

    Raises:
        EmulatorError: Not a ``ts``; *code* is the error code to answer with.
    """
    if not _TS.match(text):
        raise EmulatorError(400, code, f"not a timestamp: {text!r}")
    seconds, _, fraction = text.partition(".")
    return datetime.fromtimestamp(int(seconds), UTC) + timedelta(
        microseconds=int(fraction.ljust(6, "0"))
    )


def permalink_ts(message: str) -> str | None:
    """The ``ts`` in a permalink's last segment (``p`` and the ts digits), if any."""
    found = _PERMALINK.match(message)
    if found is None:
        return None
    digits = found.group(1)
    return f"{digits[:-6]}.{digits[-6:]}"


def _in_window(
    t: datetime, oldest: datetime | None, latest: datetime | None, inclusive: bool
) -> bool:
    if oldest is not None and (t < oldest or (t == oldest and not inclusive)):
        return False
    return not (latest is not None and (t > latest or (t == latest and not inclusive)))


def _page(
    rows: list[dict[str, Any]], key: str, cursor: str | None, limit: int
) -> dict[str, Any]:
    start = decode_cursor(cursor)
    more = start + limit < len(rows)
    return {
        "ok": True,
        key: rows[start : start + limit],
        "response_metadata": {
            "next_cursor": encode_cursor(start + limit) if more else ""
        },
    }


class _Threads:
    """Messages of one channel as they stand now, with their threads."""

    def __init__(self, emulator: Emulator, channel: str) -> None:
        views = [m for m in emulator.messages() if m.container == channel]
        self.by_id = {m.id: m for m in views}
        self.replies: dict[str, list[MessageView]] = {}
        for view in sorted(views, key=lambda m: (m.created_at, m.id)):
            if view.thread is not None:
                self.replies.setdefault(view.thread, []).append(view)
        self.top = [m for m in views if m.thread is None]

    def by_ts(self, ts: str) -> MessageView | None:
        return next(
            (m for m in self.by_id.values() if slack_ts(m.created_at) == ts), None
        )

    def root(self, view: MessageView) -> MessageView:
        return self.by_id.get(view.thread, view) if view.thread else view


class SlackFacade:
    """The Slack façade, under ``/slack``."""

    name = "slack"
    prefix = "/slack"

    # --- wire shapes ----------------------------------------------------------

    def handle(self, emulator: Emulator, person: str) -> str:
        """The person's Slack user id."""
        return emulator.world.person(person).handles.get(self.name, person)

    def user(self, emulator: Emulator, person: Person, token: Token) -> dict[str, Any]:
        """A ``users.list`` member; the email needs ``users:read.email``."""
        profile: dict[str, Any] = {
            "real_name": person.name,
            "display_name": person.name.split(" ")[0],
        }
        if (
            person.email
            and not person.email_hidden
            and "users:read.email" in token.scopes
        ):
            profile["email"] = person.email
        return {
            "id": self.handle(emulator, person.key),
            "team_id": emulator.world.installation.id,
            "name": person.key,
            "real_name": person.name,
            "deleted": False,
            "is_bot": False,
            "is_restricted": False,
            "is_ultra_restricted": False,
            "profile": profile,
        }

    def channel(
        self, emulator: Emulator, container: Container, token: Token
    ) -> dict[str, Any]:
        """A ``conversations.list`` channel with its permission-bearing fields."""
        return {
            "id": container.id,
            "name": container.name,
            "is_channel": True,
            "is_group": False,
            "is_im": False,
            "is_mpim": False,
            "is_private": container.visibility == "private",
            "is_archived": False,
            "is_member": token.person in container.members,
            "created": calendar.timegm(emulator.world.start.utctimetuple()),
            "num_members": len(container.members),
        }

    def message(
        self, emulator: Emulator, view: MessageView, threads: _Threads
    ) -> dict[str, Any]:
        """A message, with its thread fields when it has or is in a thread."""
        item: dict[str, Any] = {
            "type": "message",
            "user": self.handle(emulator, view.author),
            "text": view.text,
            "ts": slack_ts(view.created_at),
        }
        if view.thread is not None:
            parent = threads.by_id.get(view.thread)
            if parent is not None:
                item["thread_ts"] = slack_ts(parent.created_at)
                item["parent_user_id"] = self.handle(emulator, parent.author)
        else:
            replies = threads.replies.get(view.id, [])
            if replies:
                users = list(dict.fromkeys(r.author for r in replies))
                item["thread_ts"] = item["ts"]
                item["reply_count"] = len(replies)
                item["reply_users_count"] = len(users)
                item["reply_users"] = [self.handle(emulator, u) for u in users]
                item["latest_reply"] = slack_ts(replies[-1].created_at)
        if view.updated_at != view.created_at:
            item["edited"] = {
                "user": item["user"],
                "ts": slack_ts(view.updated_at),
            }
        return item

    def render_error(self, error: EmulatorError) -> JSONResponse:
        """``{"ok": false, "error": <code>}``; HTTP 200 unless 429 or 5xx."""
        status = error.status if error.status == 429 or error.status >= 500 else 200
        body: dict[str, Any] = {"ok": False, "error": error.code}
        headers = dict(error.headers)
        needed = headers.pop("X-Needed-Scope", None)
        if needed is not None:
            body["needed"] = needed
            headers["X-Accepted-OAuth-Scopes"] = needed
        return JSONResponse(body, status_code=status, headers=headers)

    # --- access ---------------------------------------------------------------

    @staticmethod
    def _admit(
        emulator: Emulator,
        authorization: str | None,
        scopes: list[str],
        tier: str,
        response: Response | None,
    ) -> Token:
        token = emulator.authenticate(authorization, scopes[0])
        for scope in scopes[1:]:
            if scope not in token.scopes:
                raise EmulatorError(
                    403,
                    "missing_scope",
                    f"token lacks scope {scope}",
                    {"X-Needed-Scope": scope},
                )
        gate = emulator.gate(token, tier)
        if response is not None:
            response.headers.update(gate.headers)
        if gate.malformed:
            raise MalformedBody()
        return token

    def _conversation(
        self,
        emulator: Emulator,
        authorization: str | None,
        channel: str,
        action: str,
        tier: str,
        response: Response | None,
    ) -> tuple[Token, Container]:
        """Admit a request on *channel*; the scope family follows its privacy."""
        found = emulator.world.container(channel)
        if found is not None and found.kind != "channel":
            found = None
        family = (
            "groups"
            if found is not None and found.visibility == "private"
            else "channels"
        )
        token = self._admit(
            emulator, authorization, [f"{family}:{action}"], tier, response
        )
        if found is None or not emulator.can_see(token, found):
            raise EmulatorError(404, "channel_not_found", f"no channel {channel}")
        return token, found

    @staticmethod
    def _find_channel(emulator: Emulator, ref: str) -> Container | None:
        name = ref.removeprefix("#")
        return next(
            (
                c
                for c in emulator.world.containers
                if c.kind == "channel" and (c.id == ref or c.name == name)
            ),
            None,
        )

    # --- routes ---------------------------------------------------------------

    def router(self, emulator: Emulator) -> APIRouter:
        """The façade's routes."""
        router = APIRouter(prefix=self.prefix)

        @router.get("/api/conversations.list")
        def conversations_list(
            response: Response,
            types: str = "public_channel",
            exclude_archived: bool = False,
            cursor: str | None = None,
            limit: int = Query(default=100, ge=1, le=MAX_PAGE),
            authorization: str | None = Header(default=None),
        ) -> dict[str, Any]:
            wanted = {t.strip() for t in types.split(",") if t.strip()}
            if not wanted or wanted - set(CHANNEL_TYPES):
                raise EmulatorError(400, "invalid_types", f"types {types!r}")
            scopes = [
                scope
                for kind, scope in (
                    ("public_channel", "channels:read"),
                    ("private_channel", "groups:read"),
                )
                if kind in wanted
            ]
            token = self._admit(emulator, authorization, scopes, "read", response)
            visibilities = {CHANNEL_TYPES[t] for t in wanted}
            rows = [
                self.channel(emulator, c, token)
                for c in emulator.visible_containers(token)
                if c.kind == "channel" and c.visibility in visibilities
            ]
            return _page(rows, "channels", cursor, limit)

        @router.get("/api/conversations.history")
        def conversations_history(
            response: Response,
            channel: str,
            cursor: str | None = None,
            limit: int = Query(default=100, ge=1, le=MAX_PAGE),
            oldest: str | None = None,
            latest: str | None = None,
            inclusive: bool = False,
            authorization: str | None = Header(default=None),
        ) -> dict[str, Any]:
            self._conversation(
                emulator, authorization, channel, "history", "read", response
            )
            low = parse_ts(oldest, "invalid_ts_oldest") if oldest else None
            high = parse_ts(latest, "invalid_ts_latest") if latest else None
            threads = _Threads(emulator, channel)
            found = sorted(
                (
                    m
                    for m in threads.top
                    if _in_window(m.created_at, low, high, inclusive)
                ),
                key=lambda m: (m.created_at, m.id),
                reverse=True,
            )
            page = _page(
                [self.message(emulator, m, threads) for m in found],
                "messages",
                cursor,
                limit,
            )
            page["has_more"] = bool(page["response_metadata"]["next_cursor"])
            return page

        @router.get("/api/conversations.replies")
        def conversations_replies(
            response: Response,
            channel: str,
            ts: str,
            cursor: str | None = None,
            limit: int = Query(default=100, ge=1, le=MAX_PAGE),
            oldest: str | None = None,
            latest: str | None = None,
            inclusive: bool = False,
            authorization: str | None = Header(default=None),
        ) -> dict[str, Any]:
            self._conversation(
                emulator, authorization, channel, "history", "read", response
            )
            low = parse_ts(oldest, "invalid_ts_oldest") if oldest else None
            high = parse_ts(latest, "invalid_ts_latest") if latest else None
            threads = _Threads(emulator, channel)
            found = threads.by_ts(ts)
            if found is None:
                raise EmulatorError(404, "thread_not_found", f"no message {ts}")
            root = threads.root(found)
            thread = [root, *threads.replies.get(root.id, [])]
            rows = [
                self.message(emulator, m, threads)
                for m in thread
                if m is root or _in_window(m.created_at, low, high, inclusive)
            ]
            page = _page(rows, "messages", cursor, limit)
            page["has_more"] = bool(page["response_metadata"]["next_cursor"])
            return page

        @router.get("/api/conversations.members")
        def conversations_members(
            response: Response,
            channel: str,
            cursor: str | None = None,
            limit: int = Query(default=100, ge=1, le=MAX_PAGE),
            authorization: str | None = Header(default=None),
        ) -> dict[str, Any]:
            _, found = self._conversation(
                emulator, authorization, channel, "read", "read", response
            )
            rows: list[Any] = [self.handle(emulator, m) for m in found.members]
            return _page(rows, "members", cursor, limit)

        @router.get("/api/users.list")
        def users_list(
            response: Response,
            cursor: str | None = None,
            limit: int = Query(default=100, ge=1, le=MAX_PAGE),
            authorization: str | None = Header(default=None),
        ) -> dict[str, Any]:
            token = self._admit(
                emulator, authorization, ["users:read"], "read", response
            )
            rows = [self.user(emulator, p, token) for p in emulator.world.people]
            return _page(rows, "members", cursor, limit)

        @router.post("/api/chat.postMessage")
        async def chat_post_message(
            request: Request,
            response: Response,
            authorization: str | None = Header(default=None),
        ) -> dict[str, Any]:
            token = self._admit(
                emulator, authorization, ["chat:write"], "write", response
            )
            body = await _arguments(request)
            ref, text = body.get("channel"), body.get("text")
            if not ref:
                raise EmulatorError(400, "channel_not_found", "channel is required")
            if not text or not text.strip():
                raise EmulatorError(400, "no_text", "text is empty")
            found = self._find_channel(emulator, ref)
            if found is None or not emulator.can_see(token, found):
                raise EmulatorError(404, "channel_not_found", f"no channel {ref}")
            if token.person not in found.members:
                raise EmulatorError(403, "not_in_channel", f"not in {found.name}")
            parent_id: str | None = None
            thread_ts = body.get("thread_ts")
            if thread_ts:
                parent = _Threads(emulator, found.id).by_ts(thread_ts)
                if parent is None:
                    raise EmulatorError(
                        404, "thread_not_found", f"no message {thread_ts}"
                    )
                parent_id = parent.thread or parent.id
            view = emulator.post_message(
                token,
                facade=self.name,
                route="POST chat.postMessage",
                container=found.id,
                text=text,
                thread=parent_id,
            )
            threads = _Threads(emulator, found.id)
            return {
                "ok": True,
                "channel": found.id,
                "ts": slack_ts(view.created_at),
                "message": self.message(emulator, view, threads),
            }

        @router.get("/archives/{channel}/{message}", response_class=HTMLResponse)
        def message_page(
            request: Request,
            channel: str,
            message: str,
            authorization: str | None = Header(default=None),
        ) -> HTMLResponse:
            if authorization is None and TOKEN_COOKIE in request.cookies:
                authorization = f"Bearer {request.cookies[TOKEN_COOKIE]}"
            try:
                _, found = self._conversation(
                    emulator, authorization, channel, "history", "read", None
                )
                ts = permalink_ts(message)
                threads = _Threads(emulator, found.id)
                target = threads.by_ts(ts) if ts is not None else None
                if target is None:
                    raise EmulatorError(404, "message_not_found", "no such message")
            except EmulatorError as error:
                return _error_page(error)
            root = threads.root(target)
            return HTMLResponse(
                self._render_thread(
                    emulator, found, [root, *threads.replies.get(root.id, [])], target
                )
            )

        @router.get("/signin", response_class=HTMLResponse)
        def signin(
            token: str, next_page: str | None = Query(default=None, alias="next")
        ) -> Response:
            try:
                held = emulator.authenticate(f"Bearer {token}", "channels:history")
            except EmulatorError as error:
                return _error_page(error)
            if next_page is not None and next_page.startswith(
                self.prefix + "/archives/"
            ):
                reply: Response = RedirectResponse(next_page, status_code=303)
            else:
                who = (
                    emulator.world.person(held.person).name if held.person else "an app"
                )
                reply = HTMLResponse(
                    _document("Signed in", f"<p>Signed in as {html.escape(who)}.</p>")
                )
            reply.set_cookie(TOKEN_COOKIE, token, httponly=True, samesite="lax")
            return reply

        return router

    def _render_thread(
        self,
        emulator: Emulator,
        channel: Container,
        thread: list[MessageView],
        target: MessageView,
    ) -> str:
        items: list[str] = []
        for view in thread:
            author = emulator.world.person(view.author).name
            mark = ' class="target"' if view.id == target.id else ""
            edited = " (edited)" if view.updated_at != view.created_at else ""
            items.append(
                f'<li{mark} id="{slack_ts(view.created_at)}">'
                f"<b>{html.escape(author)}</b> "
                f"<time>{view.created_at.strftime('%Y-%m-%d %H:%M UTC')}</time>"
                f"{edited}<p>{html.escape(view.text)}</p></li>"
            )
        title = f"#{channel.name}"
        body = (
            f"<h1>{html.escape(title)}</h1>"
            f'<p class="where">{html.escape(emulator.world.installation.name)}</p>'
            f"<ol>{''.join(items)}</ol>"
        )
        return _document(title, body)


async def _arguments(request: Request) -> dict[str, str]:
    """A Web API method's arguments: a JSON body, or a form body."""
    raw = await request.body()
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            data = json.loads(raw or b"{}")
        except json.JSONDecodeError as exc:
            raise EmulatorError(400, "invalid_json", "body is not JSON") from exc
        if not isinstance(data, dict):
            raise EmulatorError(400, "invalid_json", "body is not an object")
        return {k: str(v) for k, v in data.items() if v is not None}
    return {k: v[0] for k, v in parse_qs(raw.decode()).items()}


_STYLE = (
    "body{font:15px/1.5 system-ui,sans-serif;max-width:44rem;margin:2rem auto;"
    "padding:0 1rem;color:#1d1c1d}ol{list-style:none;padding:0}"
    "li{padding:.5rem .75rem;border-left:3px solid #ddd;margin:.5rem 0}"
    "li.target{border-color:#1264a3;background:#f2f8fc}time{color:#616061;"
    "font-size:.85em}p{margin:.25rem 0}.where{color:#616061}"
)


def _document(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{_STYLE}</style></head>"
        f"<body>{body}</body></html>"
    )


def _error_page(error: EmulatorError) -> HTMLResponse:
    status = error.status if error.status in (401, 403, 404, 429) else 400
    if error.code in ("channel_not_found", "message_not_found"):
        status = 404
    return HTMLResponse(
        _document("Not available", f"<p>{html.escape(error.code)}</p>"),
        status_code=status,
        headers={k: v for k, v in error.headers.items() if k == "Retry-After"},
    )
