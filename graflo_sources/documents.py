"""A document: Markdown with optional YAML front-matter, cut into sections.

Front-matter is a block that opens on the document's first line with ``---``
and closes at the next line that is ``---`` or ``...``; it holds a YAML
mapping. Its ``date`` or ``edition`` key declares the document's edition date,
which every section takes as ``written_at``::

    ---
    edition: 2026-10-12
    ---
    # Installation
    ...

The front-matter is never part of a section's text. A document without
front-matter, or whose front-matter declares no date, has ``written_at``
``None``: unknown.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .records import ISO_FORMAT
from .render import Format, blocks, sections

#: Front-matter keys that declare the edition date; at most one may be given.
DATE_KEYS = ("date", "edition")

_OPEN = re.compile(r"^---[ \t]*$")
_CLOSE = re.compile(r"^(?:---|\.\.\.)[ \t]*$")


class DocumentError(ValueError):
    """The document's front-matter is malformed or its edition date is not a date."""


class Section(BaseModel):
    """One section of a document.

    Attributes:
        anchor: The section's anchor (:func:`graflo_sources.render.sections`).
        index: Its position among the document's sections.
        text: Its plain text.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    anchor: str = Field(min_length=1)
    index: int = Field(ge=0)
    text: str = Field(min_length=1)


class Document(BaseModel):
    """A document's edition date and sections.

    Attributes:
        written_at: The edition date, ISO 8601 UTC with microseconds (as
            records carry epoch times); ``None`` when the document declares none.
        sections: Its non-empty sections, in order.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    written_at: str | None
    sections: list[Section]


def front_matter(text: str) -> tuple[dict[str, Any], str]:
    """``(front-matter, body)`` of *text*; ``({}, text)`` when it has none.

    A first line ``---`` with no closing line opens no front-matter.

    Raises:
        DocumentError: The front-matter is not a YAML mapping.
    """
    lines = text.removeprefix("\ufeff").replace("\r\n", "\n").split("\n")
    if not lines or not _OPEN.match(lines[0]):
        return {}, text
    close = next((i for i in range(1, len(lines)) if _CLOSE.match(lines[i])), None)
    if close is None:
        return {}, text
    try:
        meta = yaml.safe_load("\n".join(lines[1:close]))
    except (yaml.YAMLError, ValueError) as exc:  # ValueError: a timestamp out of range
        raise DocumentError(f"front-matter is not valid YAML: {exc}") from None
    if meta is None:
        meta = {}
    if not isinstance(meta, dict):
        raise DocumentError("front-matter must be a YAML mapping")
    return meta, "\n".join(lines[close + 1 :])


def _as_utc(value: Any, key: str) -> datetime:
    if isinstance(value, str):
        try:
            value = (
                date.fromisoformat(value)
                if len(value) == 10
                else datetime.fromisoformat(value)
            )
        except ValueError:
            raise DocumentError(
                f"front-matter {key!r} is not an ISO 8601 date or datetime: {value!r}"
            ) from None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise DocumentError(
                f"front-matter {key!r} is a datetime without a UTC offset: "
                f"{value.isoformat()}"
            )
        return value.astimezone(UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    raise DocumentError(
        f"front-matter {key!r} is not an ISO 8601 date or datetime: {value!r}"
    )


def edition_date(meta: dict[str, Any]) -> str | None:
    """The edition date *meta* declares, ISO 8601 UTC, or ``None``.

    A date is the start of that day in UTC; a datetime needs a UTC offset.

    Raises:
        DocumentError: Both ``date`` and ``edition`` are given, or the value is
            not an ISO 8601 date or datetime.
    """
    given = [key for key in DATE_KEYS if key in meta]
    if not given:
        return None
    if len(given) > 1:
        raise DocumentError(
            "front-matter gives both 'date' and 'edition'; give one edition date"
        )
    key = given[0]
    return _as_utc(meta[key], key).strftime(ISO_FORMAT)


def read_document(
    text: str, fmt: Format = "markdown", *, max_chars: int | None = None
) -> Document:
    """*text*'s edition date and its sections, cut at headings.

    Args:
        text: The document, front-matter first if it has one.
        fmt: How the body is encoded.
        max_chars: Cut a longer section between blocks
            (:func:`graflo_sources.render.sections`).

    Raises:
        DocumentError: The front-matter or its edition date is malformed.
    """
    meta, body = front_matter(text)
    written_at = edition_date(meta)
    found = sections(blocks(body, fmt), headings=True, max_chars=max_chars)
    return Document(
        written_at=written_at,
        sections=[
            Section(anchor=anchor, index=index, text=part)
            for index, (anchor, part) in enumerate(found)
            if part.strip()
        ],
    )
