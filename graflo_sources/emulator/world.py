"""The fixture world: people, containers, a timeline of texts, tokens and apps.

One world feeds every façade. Each person has a handle per façade; containers
are public or private, and a private one is visible to its members only.
Times are UTC; a message becomes visible once the clock reaches it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DEFAULT_WORLD = "larkspur.yaml"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("times must carry a zone")
    return value.astimezone(UTC)


class Installation(_Model):
    """The tenant or site every façade serves."""

    id: str = Field(min_length=1)
    name: str


class Person(_Model):
    """A fixture user.

    Attributes:
        key: World-internal key, used by containers, messages and tokens.
        name: Display name.
        email: Email address; a reserved example domain.
        email_hidden: Façades omit the email, as providers do on request.
        handles: The person's id per façade.
    """

    key: str = Field(min_length=1)
    name: str
    email: str | None = None
    email_hidden: bool = False
    handles: dict[str, str] = Field(default_factory=dict)


class Container(_Model):
    """A channel, project or space; private ones are visible to members only."""

    id: str = Field(min_length=1)
    kind: str = "channel"
    name: str
    visibility: Literal["public", "private"] = "public"
    members: list[str] = Field(default_factory=list)


class Edit(_Model):
    """A later version of a message's text."""

    at: datetime
    text: str

    @field_validator("at")
    @classmethod
    def _at_utc(cls, value: datetime) -> datetime:
        return _utc(value)


class Message(_Model):
    """A text on the timeline.

    Attributes:
        id: Message id, unique in the world.
        container: Container id.
        author: Person key.
        at: When it was posted.
        text: Its text when posted.
        thread: Id of the message it replies to.
        edits: Later versions, in time order.
    """

    id: str = Field(min_length=1)
    container: str
    author: str
    at: datetime
    text: str
    thread: str | None = None
    edits: list[Edit] = Field(default_factory=list)

    @field_validator("at")
    @classmethod
    def _at_utc(cls, value: datetime) -> datetime:
        return _utc(value)


class TokenGrant(_Model):
    """A pre-issued access token for a person."""

    token: str = Field(min_length=1)
    person: str
    scopes: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None


class OAuthClient(_Model):
    """A registered OAuth client; ``client_secret`` is fixture data."""

    client_id: str
    client_secret: str
    redirect_uris: list[str] = Field(min_length=1)
    scopes: list[str] = Field(default_factory=list)


class RateTier(_Model):
    """Requests allowed per token in a window of wall-clock seconds."""

    limit: int = Field(gt=0)
    window_s: int = Field(gt=0)


class World(_Model):
    """The whole fixture world."""

    installation: Installation
    start: datetime
    people: list[Person]
    containers: list[Container]
    messages: list[Message] = Field(default_factory=list)
    tokens: list[TokenGrant] = Field(default_factory=list)
    oauth_clients: list[OAuthClient] = Field(default_factory=list)
    access_ttl_s: int = Field(default=3600, gt=0)
    rate_tiers: dict[str, RateTier] = Field(
        default_factory=lambda: {
            "read": RateTier(limit=600, window_s=60),
            "write": RateTier(limit=60, window_s=60),
        }
    )

    @field_validator("start")
    @classmethod
    def _start_utc(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def _references(self) -> World:
        people = {p.key for p in self.people}
        containers = {c.id for c in self.containers}
        messages = {m.id for m in self.messages}
        problems: list[str] = []
        if len(people) != len(self.people):
            problems.append("duplicate person keys")
        if len(messages) != len(self.messages):
            problems.append("duplicate message ids")
        for c in self.containers:
            problems += [
                f"{c.id}: unknown member {m}" for m in c.members if m not in people
            ]
        for m in self.messages:
            if m.container not in containers:
                problems.append(f"{m.id}: unknown container {m.container}")
            if m.author not in people:
                problems.append(f"{m.id}: unknown author {m.author}")
            if m.thread is not None and m.thread not in messages:
                problems.append(f"{m.id}: unknown thread {m.thread}")
        for t in self.tokens:
            if t.person not in people:
                problems.append(f"token for unknown person {t.person}")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def person(self, key: str) -> Person:
        """The person with *key*."""
        return next(p for p in self.people if p.key == key)

    def container(self, container_id: str) -> Container | None:
        """The container with *container_id*, if any."""
        return next((c for c in self.containers if c.id == container_id), None)


def packaged_worlds() -> list[str]:
    """Names of the worlds shipped with the emulator."""
    folder = resources.files("graflo_sources.emulator").joinpath("worlds")
    return sorted(
        item.name.removesuffix(".yaml")
        for item in folder.iterdir()
        if item.name.endswith(".yaml")
    )


def load_world(path: str | Path | None = None, *, name: str | None = None) -> World:
    """Read a world file, or the packaged world *name*; ``larkspur`` by default.

    Raises:
        ValueError: Both *path* and *name* are given, or no packaged world has
            that name.
    """
    if path is not None and name is not None:
        raise ValueError("pass a world path or a packaged world name, not both")
    if path is not None:
        text = Path(path).read_text(encoding="utf-8")
    else:
        name = name or DEFAULT_WORLD.removesuffix(".yaml")
        if name not in packaged_worlds():
            raise ValueError(
                f"no packaged world {name!r}; have {', '.join(packaged_worlds())}"
            )
        text = (
            resources.files("graflo_sources.emulator")
            .joinpath("worlds", f"{name}.yaml")
            .read_text(encoding="utf-8")
        )
    return World.model_validate(yaml.safe_load(text))
