"""The generic façade: people, containers and messages, in a neutral wire shape.

It names no provider. It is the façade the library and the example kit are
tested against, and the reference a provider façade is written beside.

* ``GET /people`` -- offset paging: ``{"items", "total", "offset"}``.
* ``GET /containers``, ``GET /messages`` -- cursor paging:
  ``{"items", "next_cursor"}``; ``next_cursor`` is ``null`` on the last page.
* ``GET /messages?since=`` -- only messages changed strictly after ``since``.
* ``POST /messages`` -- the recording write side.
* Errors: ``{"error": {"code", "message"}}`` with the HTTP status.
"""

from __future__ import annotations

import base64
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ..errors import EmulatorError
from ..state import Emulator, MessageView, Token, iso, parse_time
from ..world import Container, Person
from .base import guarded

MAX_PAGE = 200


class PostMessage(BaseModel):
    """Body of ``POST /messages``."""

    model_config = ConfigDict(extra="forbid")

    container: str
    text: str
    thread: str | None = None


def encode_cursor(offset: int) -> str:
    """An opaque cursor for *offset*."""
    return base64.urlsafe_b64encode(f"o:{offset}".encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    """The offset an opaque cursor stands for.

    Raises:
        EmulatorError: Not a cursor this façade issued.
    """
    if not cursor:
        return 0
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        kind, value = raw.split(":", 1)
        if kind != "o" or int(value) < 0:
            raise ValueError
        return int(value)
    except ValueError as exc:
        raise EmulatorError(
            400, "invalid_cursor", "cursor was not issued here"
        ) from exc


def _since(text: str | None) -> datetime | None:
    if text is None:
        return None
    try:
        return parse_time(text)
    except ValueError as exc:
        raise EmulatorError(400, "invalid_since", "since must be ISO 8601") from exc


def _cursor_page(
    rows: list[dict[str, Any]], cursor: str | None, limit: int
) -> dict[str, Any]:
    start = decode_cursor(cursor)
    page = rows[start : start + limit]
    more = start + limit < len(rows)
    return {
        "items": page,
        "next_cursor": encode_cursor(start + limit) if more else None,
    }


class GenericFacade:
    """The generic façade, under ``/generic/v1``."""

    name = "generic"
    prefix = "/generic/v1"

    def handle(self, emulator: Emulator, person: str) -> str:
        """The person's id on this façade."""
        return emulator.world.person(person).handles.get(self.name, person)

    def person(self, emulator: Emulator, person: Person) -> dict[str, Any]:
        """A person as this façade shows them; a hidden email is left out."""
        item: dict[str, Any] = {
            "id": self.handle(emulator, person.key),
            "name": person.name,
        }
        if person.email and not person.email_hidden:
            item["email"] = person.email
        return item

    def container(self, emulator: Emulator, container: Container) -> dict[str, Any]:
        """A container with its permission-bearing fields."""
        return {
            "id": container.id,
            "kind": container.kind,
            "name": container.name,
            "visibility": container.visibility,
            "members": [
                self.handle(emulator, m) for m in container.members_at(emulator.now())
            ],
        }

    def message(self, emulator: Emulator, message: MessageView) -> dict[str, Any]:
        """A message as this façade shows it."""
        return {
            "id": message.id,
            "container": message.container,
            "author": self.handle(emulator, message.author),
            "text": message.text,
            "created_at": iso(message.created_at),
            "updated_at": iso(message.updated_at),
            "thread": message.thread,
        }

    def render_error(self, error: EmulatorError) -> JSONResponse:
        """``{"error": {"code", "message"}}``."""
        return JSONResponse(
            {"error": {"code": error.code, "message": error.message}},
            status_code=error.status,
            headers=error.headers,
        )

    def router(self, emulator: Emulator) -> APIRouter:
        """The façade's routes."""
        router = APIRouter(prefix=self.prefix)

        @router.get("/people")
        def list_people(
            offset: int = Query(default=0, ge=0),
            limit: int = Query(default=50, ge=1, le=MAX_PAGE),
            token: Token = Depends(guarded(emulator, "people:read", "read")),
        ) -> dict[str, Any]:
            people = emulator.world.people
            return {
                "items": [
                    self.person(emulator, p) for p in people[offset : offset + limit]
                ],
                "total": len(people),
                "offset": offset,
            }

        @router.get("/containers")
        def list_containers(
            cursor: str | None = None,
            limit: int = Query(default=50, ge=1, le=MAX_PAGE),
            token: Token = Depends(guarded(emulator, "containers:read", "read")),
        ) -> dict[str, Any]:
            rows = [
                self.container(emulator, c) for c in emulator.visible_containers(token)
            ]
            return _cursor_page(rows, cursor, limit)

        @router.get("/messages")
        def list_messages(
            container: str | None = None,
            since: str | None = None,
            cursor: str | None = None,
            limit: int = Query(default=50, ge=1, le=MAX_PAGE),
            token: Token = Depends(guarded(emulator, "messages:read", "read")),
        ) -> dict[str, Any]:
            found = emulator.visible_messages(
                token, container=container, since=_since(since)
            )
            return _cursor_page(
                [self.message(emulator, m) for m in found], cursor, limit
            )

        @router.post("/messages", status_code=201)
        def post_message(
            body: PostMessage,
            token: Token = Depends(guarded(emulator, "messages:write", "write")),
        ) -> dict[str, Any]:
            view = emulator.post_message(
                token,
                facade=self.name,
                route="POST /messages",
                container=body.container,
                text=body.text,
                thread=body.thread,
            )
            return {"item": self.message(emulator, view)}

        return router
