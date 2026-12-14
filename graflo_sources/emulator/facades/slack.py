"""The Slack façade: the Web API methods a Slack kit reads, and the page a permalink opens.

Under ``/slack``:

* ``GET /api/conversations.list`` -- ``types`` of ``public_channel``,
  ``private_channel``, ``mpim`` and ``im``, each with its own ``*:read`` scope;
  ``exclude_archived``.
* ``GET /api/users.conversations`` -- the conversations a user is in, among
  those the caller may see; ``GET /api/conversations.info`` -- one of them.
* ``GET /api/conversations.history`` -- a conversation's top-level messages,
  newest first, with ``channel_join``, ``channel_leave``,
  ``channel_convert_to_private`` and ``channel_archive`` messages where its
  membership or kind changed; ``oldest`` and ``latest`` are exclusive unless
  ``inclusive``.
* ``GET /api/conversations.replies`` -- a thread: the parent always, then
  the replies inside the same window.
* ``GET /api/conversations.members``, ``GET /api/users.list`` -- current
  membership and people with their role flags; ``profile.email`` only with
  ``users:read.email``.
* ``GET /api/usergroups.list``, ``GET /api/usergroups.users.list`` -- user
  groups, which grant nothing.
* ``POST /api/chat.postMessage`` -- JSON or form; the message is readable at
  once, past any earlier ``ts``.
* ``GET /archives/{channel}`` -- the conversation page: its top-level messages
  oldest first, each thread folded under its parent, each message linking to
  its permalink; read as ``conversations.history`` is.
* ``GET /archives/{channel}/p{digits}`` -- the message page, as HTML.
* ``GET /`` -- the home page: the conversations whose page the caller opens,
  each linking to it.
* ``GET /signin?token=`` -- sets the cookie, then opens ``next`` (a
  conversation or message page) or the home page.

The pages read the token in the ``Authorization`` header or the
``emu_slack_token`` cookie, which ``GET /signin?token=`` sets.
Each page lists the reader's conversations in a sidebar (``pages.shell``).

Who reads what is Slack's rule. A conversation's members read it; a full
member (no guest, bot, app or invited user) also reads every public channel
without joining it; guests read only their channels; owners and admins get
nothing from their role; a bot or an app installation sees public channels
listed but reads only the conversations it is in (``not_in_channel``); a
deactivated account's token is ``account_inactive`` and it is in no
conversation, though its messages stay. A deleted message is gone; a reply also
sent to the channel is in its history as ``thread_broadcast``. Membership is current:
someone who left a private channel no longer reads its history.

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
from ..world import Container, ContainerEvent, Person, SlackAccount
from . import pages
from .generic import decode_cursor, encode_cursor

MAX_PAGE = 1000
TOKEN_COOKIE = "emu_slack_token"
_MENTION = re.compile(r"<@([A-Z0-9]+)>")
#: Conversation type -> the scope family of its ``:read`` and ``:history`` scopes.
CONVERSATION_TYPES = {
    "public_channel": "channels",
    "private_channel": "groups",
    "mpim": "mpim",
    "im": "im",
}
SYSTEM_TEXTS = {
    "join": ("channel_join", "<@{user}> has joined the channel"),
    "leave": ("channel_leave", "<@{user}> has left the channel"),
    "convert_to_private": (
        "channel_convert_to_private",
        "<@{user}> made this channel private",
    ),
    "archive": ("channel_archive", "<@{user}> archived the channel"),
}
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


def _system_view(
    emulator: Emulator, container: Container, index: int, event: ContainerEvent
) -> MessageView:
    subtype, text = SYSTEM_TEXTS[event.action]
    user = emulator.world.person(event.person).handles.get("slack", event.person)
    return MessageView(
        id=f"{container.id}#{index}",
        container=container.id,
        author=event.person,
        text=text.format(user=user),
        created_at=event.at,
        updated_at=event.at,
        subtype=subtype,
    )


class _Threads:
    """Messages of one channel as they stand now, with their threads and the
    system messages of its events."""

    def __init__(self, emulator: Emulator, channel: str) -> None:
        views = [m for m in emulator.messages() if m.container == channel]
        found = emulator.world.container(channel)
        if found is not None:
            now = emulator.now()
            views += [
                _system_view(emulator, found, index, event)
                for index, event in enumerate(found.events)
                if event.at <= now
            ]
        self.by_id = {m.id: m for m in views}
        self.replies: dict[str, list[MessageView]] = {}
        for view in sorted(views, key=lambda m: (m.created_at, m.id)):
            if view.thread is not None:
                self.replies.setdefault(view.thread, []).append(view)
        self.top = [m for m in views if m.thread is None or m.broadcast]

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
        """A ``users.list`` member with its role flags; the email needs
        ``users:read.email``."""
        profile: dict[str, Any] = {
            "real_name": person.name,
            "display_name": person.name.split(" ")[0],
        }
        if person.title:
            profile["title"] = person.title
        if (
            person.email
            and not person.email_hidden
            and "users:read.email" in token.scopes
        ):
            profile["email"] = person.email
        account = person.slack
        return {
            "id": self.handle(emulator, person.key),
            "team_id": emulator.world.installation.id,
            "name": person.key,
            "real_name": person.name,
            "deleted": account.deleted,
            "is_admin": account.role in ("primary_owner", "owner", "admin"),
            "is_owner": account.role in ("primary_owner", "owner"),
            "is_primary_owner": account.role == "primary_owner",
            "is_restricted": account.guest,
            "is_ultra_restricted": account.role == "single_channel_guest",
            "is_bot": account.bot,
            "is_app_user": account.app_user,
            "is_workflow_bot": account.workflow_bot,
            "is_invited_user": account.invited,
            "is_stranger": account.stranger,
            "profile": profile,
        }

    @staticmethod
    def account(emulator: Emulator, token: Token) -> SlackAccount | None:
        """The Slack account behind *token*; ``None`` for an app installation."""
        if token.person is None:
            return None
        return emulator.world.person(token.person).slack

    @staticmethod
    def members(emulator: Emulator, container: Container) -> list[str]:
        """The conversation's members now; a deactivated account is in none."""
        world = emulator.world
        return [
            m
            for m in container.members_at(emulator.now())
            if not world.person(m).slack.deleted
        ]

    @staticmethod
    def conversation_type(emulator: Emulator, container: Container) -> str:
        """``public_channel``, ``private_channel``, ``mpim`` or ``im``, now."""
        if container.kind in ("im", "mpim"):
            return container.kind
        if container.private_at(emulator.now()):
            return "private_channel"
        return "public_channel"

    def can_see(self, emulator: Emulator, token: Token, container: Container) -> bool:
        """Whether *token* finds *container*: listed, described, its members read.

        Members find it; a public channel is found by full members and bots,
        and by an app installation; a guest finds only their conversations.
        """
        if token.person in self.members(emulator, container):
            return True
        if self.conversation_type(emulator, container) != "public_channel":
            return False
        account = self.account(emulator, token)
        return account is None or account.full_member or account.bot

    def can_read(self, emulator: Emulator, token: Token, container: Container) -> bool:
        """Whether *token* reads *container*'s messages: a member, or a full
        member for a public channel; a bot or an app installation only where it
        is a member."""
        if token.person in self.members(emulator, container):
            return True
        if self.conversation_type(emulator, container) != "public_channel":
            return False
        account = self.account(emulator, token)
        return account is not None and account.full_member

    def channel(
        self, emulator: Emulator, container: Container, token: Token
    ) -> dict[str, Any]:
        """A conversation object with its permission-bearing fields."""
        now = emulator.now()
        kind = self.conversation_type(emulator, container)
        members = self.members(emulator, container)
        item: dict[str, Any] = {"id": container.id}
        if kind == "im":
            other = next(
                (m for m in container.members if m != token.person),
                container.members[0],
            )
            item["user"] = self.handle(emulator, other)
            item["is_user_deleted"] = emulator.world.person(other).slack.deleted
        else:
            item["name"] = container.name
        item.update(
            {
                "is_channel": container.kind == "channel",
                "is_group": False,
                "is_im": kind == "im",
                "is_mpim": kind == "mpim",
                "is_private": kind != "public_channel",
                "is_archived": container.archived_at(now),
                "is_general": container.general,
                "is_member": token.person in members,
                "context_team_id": emulator.world.installation.id,
                "created": calendar.timegm(emulator.world.start.utctimetuple()),
            }
        )
        if kind != "im":
            item["num_members"] = len(members)
        return item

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
        if view.subtype is not None:
            item["subtype"] = view.subtype
        elif view.broadcast:
            item["subtype"] = "thread_broadcast"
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
        if (
            token.person is not None
            and emulator.world.person(token.person).slack.deleted
        ):
            raise EmulatorError(401, "account_inactive", "the account is deactivated")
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

    @staticmethod
    def conversations(emulator: Emulator) -> list[Container]:
        """Every Slack conversation in the world, in world order."""
        return [
            c for c in emulator.world.containers if c.kind in ("channel", "im", "mpim")
        ]

    def _conversation(
        self,
        emulator: Emulator,
        authorization: str | None,
        channel: str,
        action: str,
        tier: str,
        response: Response | None,
    ) -> tuple[Token, Container]:
        """Admit a request on *channel*; the scope family follows its type.

        Raises:
            EmulatorError: ``channel_not_found`` for a conversation the token
                does not find; ``not_in_channel`` for ``history`` on one it
                finds but may not read.
        """
        found = next((c for c in self.conversations(emulator) if c.id == channel), None)
        kind = (
            self.conversation_type(emulator, found)
            if found is not None
            else "public_channel"
        )
        token = self._admit(
            emulator,
            authorization,
            [f"{CONVERSATION_TYPES[kind]}:{action}"],
            tier,
            response,
        )
        if found is None or not self.can_see(emulator, token, found):
            raise EmulatorError(404, "channel_not_found", f"no channel {channel}")
        if action == "history" and not self.can_read(emulator, token, found):
            raise EmulatorError(403, "not_in_channel", f"not in {channel}")
        return token, found

    def _find_channel(self, emulator: Emulator, ref: str) -> Container | None:
        name = ref.removeprefix("#")
        return next(
            (
                c
                for c in self.conversations(emulator)
                if c.id == ref or (c.kind == "channel" and c.name == name)
            ),
            None,
        )

    @staticmethod
    def _types(types: str) -> set[str]:
        wanted = {t.strip() for t in types.split(",") if t.strip()}
        if not wanted or wanted - set(CONVERSATION_TYPES):
            raise EmulatorError(400, "invalid_types", f"types {types!r}")
        return wanted

    def _listed(
        self,
        emulator: Emulator,
        token: Token,
        wanted: set[str],
        exclude_archived: bool,
        member: str | None = None,
    ) -> list[dict[str, Any]]:
        now = emulator.now()
        return [
            self.channel(emulator, c, token)
            for c in self.conversations(emulator)
            if self.conversation_type(emulator, c) in wanted
            and self.can_see(emulator, token, c)
            and not (exclude_archived and c.archived_at(now))
            and (member is None or member in self.members(emulator, c))
        ]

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
            wanted = self._types(types)
            scopes = [
                f"{family}:read"
                for kind, family in CONVERSATION_TYPES.items()
                if kind in wanted
            ]
            token = self._admit(emulator, authorization, scopes, "read", response)
            rows = self._listed(emulator, token, wanted, exclude_archived)
            return _page(rows, "channels", cursor, limit)

        @router.get("/api/users.conversations")
        def users_conversations(
            response: Response,
            user: str | None = None,
            types: str = "public_channel",
            exclude_archived: bool = False,
            cursor: str | None = None,
            limit: int = Query(default=100, ge=1, le=MAX_PAGE),
            authorization: str | None = Header(default=None),
        ) -> dict[str, Any]:
            wanted = self._types(types)
            scopes = [
                f"{family}:read"
                for kind, family in CONVERSATION_TYPES.items()
                if kind in wanted
            ]
            token = self._admit(emulator, authorization, scopes, "read", response)
            member = token.person
            if user is not None:
                member = next(
                    (
                        p.key
                        for p in emulator.world.people
                        if p.on(self.name) and self.handle(emulator, p.key) == user
                    ),
                    None,
                )
                if member is None:
                    raise EmulatorError(404, "user_not_found", f"no user {user}")
            if member is None:
                raise EmulatorError(
                    400, "user_not_found", "an app installation has no user"
                )
            rows = self._listed(emulator, token, wanted, exclude_archived, member)
            return _page(rows, "channels", cursor, limit)

        @router.get("/api/conversations.info")
        def conversations_info(
            response: Response,
            channel: str,
            authorization: str | None = Header(default=None),
        ) -> dict[str, Any]:
            token, found = self._conversation(
                emulator, authorization, channel, "read", "read", response
            )
            return {"ok": True, "channel": self.channel(emulator, found, token)}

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
            rows: list[Any] = [
                self.handle(emulator, m) for m in self.members(emulator, found)
            ]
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
            rows = [
                self.user(emulator, p, token)
                for p in emulator.world.people
                if p.on(self.name)
            ]
            return _page(rows, "members", cursor, limit)

        @router.get("/api/usergroups.list")
        def usergroups_list(
            response: Response,
            include_users: bool = False,
            include_count: bool = False,
            authorization: str | None = Header(default=None),
        ) -> dict[str, Any]:
            self._admit(emulator, authorization, ["usergroups:read"], "read", response)
            created = calendar.timegm(emulator.world.start.utctimetuple())
            groups: list[dict[str, Any]] = []
            for group in emulator.world.user_groups:
                item: dict[str, Any] = {
                    "id": group.id,
                    "team_id": emulator.world.installation.id,
                    "is_usergroup": True,
                    "name": group.name,
                    "description": "",
                    "handle": group.handle,
                    "date_create": created,
                    "prefs": {"channels": list(group.channels), "groups": []},
                }
                if include_count:
                    item["user_count"] = len(group.members)
                if include_users:
                    item["users"] = [self.handle(emulator, m) for m in group.members]
                groups.append(item)
            return {"ok": True, "usergroups": groups}

        @router.get("/api/usergroups.users.list")
        def usergroups_users_list(
            response: Response,
            usergroup: str,
            authorization: str | None = Header(default=None),
        ) -> dict[str, Any]:
            self._admit(emulator, authorization, ["usergroups:read"], "read", response)
            group = next(
                (g for g in emulator.world.user_groups if g.id == usergroup), None
            )
            if group is None:
                raise EmulatorError(
                    404, "no_such_subteam", f"no user group {usergroup}"
                )
            return {
                "ok": True,
                "users": [self.handle(emulator, m) for m in group.members],
            }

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
            if found is None or not self.can_see(emulator, token, found):
                raise EmulatorError(404, "channel_not_found", f"no channel {ref}")
            if token.person not in self.members(emulator, found):
                raise EmulatorError(403, "not_in_channel", f"not in {found.name}")
            if found.archived_at(emulator.now()):
                raise EmulatorError(403, "is_archived", f"{found.name} is archived")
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

        @router.get("/", response_class=HTMLResponse)
        def home_page(
            request: Request,
            authorization: str | None = Header(default=None),
        ) -> HTMLResponse:
            if authorization is None and TOKEN_COOKIE in request.cookies:
                authorization = f"Bearer {request.cookies[TOKEN_COOKIE]}"
            try:
                token = self._admit(
                    emulator, authorization, ["channels:history"], "read", None
                )
            except EmulatorError as error:
                return _error_page(error)
            return HTMLResponse(self._render_home(emulator, token))

        @router.get("/archives/{channel}", response_class=HTMLResponse)
        def channel_page(
            request: Request,
            channel: str,
            authorization: str | None = Header(default=None),
        ) -> HTMLResponse:
            if authorization is None and TOKEN_COOKIE in request.cookies:
                authorization = f"Bearer {request.cookies[TOKEN_COOKIE]}"
            try:
                token, found = self._conversation(
                    emulator, authorization, channel, "history", "read", None
                )
            except EmulatorError as error:
                return _error_page(error)
            return HTMLResponse(self._render_channel(emulator, token, found))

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
                token, found = self._conversation(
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
                    emulator,
                    token,
                    found,
                    [root, *threads.replies.get(root.id, [])],
                    target,
                )
            )

        @router.get("/signin", response_class=HTMLResponse)
        def signin(
            token: str, next_page: str | None = Query(default=None, alias="next")
        ) -> Response:
            try:
                emulator.authenticate(f"Bearer {token}", "channels:history")
            except EmulatorError as error:
                return _error_page(error)
            if next_page is None or not next_page.startswith(
                self.prefix + "/archives/"
            ):
                next_page = self.prefix + "/"
            reply = RedirectResponse(next_page, status_code=303)
            reply.set_cookie(TOKEN_COOKIE, token, httponly=True, samesite="lax")
            return reply

        return router

    def _opened(self, emulator: Emulator, token: Token) -> list[Container]:
        """The conversations whose page *token* opens: channels by name, then
        direct messages."""
        opened = [
            c
            for c in self.conversations(emulator)
            if f"{CONVERSATION_TYPES[self.conversation_type(emulator, c)]}:history"
            in token.scopes
            and self.can_read(emulator, token, c)
        ]
        opened.sort(key=lambda c: (c.kind != "channel", c.name))
        return opened

    def _page(
        self,
        emulator: Emulator,
        token: Token,
        title: str,
        *,
        current: str | None,
        header: str,
        content: str,
        footer: str = "",
    ) -> str:
        """A page in the workspace shell: the reader's conversations in the sidebar."""
        world = emulator.world
        now = emulator.now()
        opened = self._opened(emulator, token)

        def item(c: Container) -> pages.NavItem:
            return pages.NavItem(
                href=f"{self.prefix}/archives/{c.id}",
                label=_title(emulator, c, token.person),
                current=c.id == current,
                note="archived" if c.archived_at(now) else "",
                locked=self.conversation_type(emulator, c) == "private_channel",
            )

        sidebar = pages.nav(
            [
                ("Channels", [item(c) for c in opened if c.kind == "channel"]),
                ("Direct messages", [item(c) for c in opened if c.kind != "channel"]),
            ]
        )
        return pages.shell(
            title,
            look="chat",
            world=world,
            reader=token.person,
            sidebar=sidebar,
            header=header,
            content=content,
            footer=footer,
        )

    def _render_home(self, emulator: Emulator, token: Token) -> str:
        """The workspace with no conversation open: the sidebar lists the ones
        *token* opens."""
        world = emulator.world
        count = len(self._opened(emulator, token))
        header = (
            f"<h1>{html.escape(world.installation.name)}</h1>"
            f'<p class="where">{count} conversation{"" if count == 1 else "s"}</p>'
        )
        return self._page(
            emulator,
            token,
            world.installation.name,
            current=None,
            header=header,
            content='<p class="none">Choose a conversation.</p>',
        )

    def _render_channel(
        self, emulator: Emulator, token: Token, channel: Container
    ) -> str:
        """The conversation as it stands now: top-level messages oldest first under
        day dividers, each thread folded under its parent, each message linking
        to its permalink."""
        threads = _Threads(emulator, channel.id)
        items: list[str] = []
        last_day = ""
        for view in sorted(threads.top, key=lambda m: (m.created_at, m.id)):
            label = pages.day(view.created_at)
            if label != last_day:
                items.append(f'<li class="day" role="separator">{label}</li>')
                last_day = label
            folded = threads.replies.get(view.id, [])
            replies = "".join(
                _message_item(emulator, reply, link=self._permalink(channel, reply))
                for reply in folded
            )
            items.append(
                _message_item(
                    emulator,
                    view,
                    link=self._permalink(channel, view),
                    replies=(
                        f'<p class="n">{len(folded)} '
                        f"repl{'y' if len(folded) == 1 else 'ies'}</p>"
                        f'<ol class="replies">{replies}</ol>'
                        if replies
                        else ""
                    ),
                )
            )
        title = _title(emulator, channel, token.person)
        members = len(channel.members_at(emulator.now()))
        header = (
            f"<h1>{html.escape(title)}</h1>"
            f'<p class="where">{members} member{"" if members == 1 else "s"}</p>'
        )
        return self._page(
            emulator,
            token,
            title,
            current=channel.id,
            header=header,
            content=f'<ol class="msgs">{"".join(items)}</ol>',
            footer=f'<div class="box" aria-hidden="true">Message {html.escape(title)}</div>',
        )

    def _render_thread(
        self,
        emulator: Emulator,
        token: Token,
        channel: Container,
        thread: list[MessageView],
        target: MessageView,
    ) -> str:
        """One thread: its parent, then its replies, the linked message marked."""
        items = "".join(
            _message_item(emulator, view, target=view.id == target.id)
            for view in thread
        )
        title = _title(emulator, channel, token.person)
        replies = len(thread) - 1
        header = (
            f'<p class="crumbs"><a href="{self.prefix}/archives/{html.escape(channel.id)}">'
            f"{html.escape(title)}</a></p>"
            f"<h1>Thread</h1>"
            f'<p class="where">{replies} repl{"y" if replies == 1 else "ies"}</p>'
        )
        return self._page(
            emulator,
            token,
            f"Thread in {title}",
            current=channel.id,
            header=header,
            content=f'<ol class="msgs">{items}</ol>',
        )

    def _permalink(self, channel: Container, view: MessageView) -> str:
        """The path of *view*'s permalink page."""
        digits = slack_ts(view.created_at).replace(".", "")
        return f"{self.prefix}/archives/{channel.id}/p{digits}"


def _title(emulator: Emulator, channel: Container, reader: str | None) -> str:
    """A conversation's title: ``#name`` for a channel; for a DM, the names of
    its other members, as the reader sees it."""
    if channel.kind == "channel":
        return f"#{channel.name}"
    world = emulator.world
    others = [m for m in channel.members_at(emulator.now()) if m != reader]
    return ", ".join(world.person(m).name for m in others) or channel.name


def _mentions(emulator: Emulator, text: str) -> str:
    """*text*, escaped, with each ``<@user>`` shown as ``@`` and the person's name."""
    names = {
        p.handles["slack"]: p.name
        for p in emulator.world.people
        if "slack" in p.handles
    }
    return "".join(
        html.escape(f"@{names.get(part, part)}" if i % 2 else part)
        for i, part in enumerate(_MENTION.split(text))
    )


def _message_item(
    emulator: Emulator,
    view: MessageView,
    *,
    target: bool = False,
    link: str | None = None,
    replies: str = "",
) -> str:
    """One message as a list item: avatar, author, time, text; optionally a link
    to its permalink and its folded replies."""
    author = emulator.world.person(view.author).name
    classes = " ".join(
        c
        for c in ("msg", "target" if target else "", "system" if view.subtype else "")
        if c
    )
    edited = (
        ' <span class="edited">(edited)</span>'
        if view.updated_at != view.created_at
        else ""
    )
    when = pages.clock(view.created_at)
    if link is not None:
        when = f'<a href="{html.escape(link)}">{when}</a>'
    return (
        f'<li class="{classes}" id="{slack_ts(view.created_at)}">'
        f"{pages.avatar(emulator.world, view.author)}<div>"
        f'<div class="who"><b>{html.escape(author)}</b>{when}{edited}</div>'
        f"<p>{_mentions(emulator, view.text)}</p>{replies}</div></li>"
    )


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


def _error_page(error: EmulatorError) -> HTMLResponse:
    status = error.status if error.status in (401, 403, 404, 429) else 400
    if error.code in ("channel_not_found", "message_not_found"):
        status = 404
    return HTMLResponse(
        pages.plain("Not available", error.code),
        status_code=status,
        headers={k: v for k, v in error.headers.items() if k == "Retry-After"},
    )
