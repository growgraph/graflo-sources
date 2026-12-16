"""Episodes: SourceRecord records plus lake reads, ready for text extraction.

An episode is ``text, source_id, reference_time, metadata, context, known``;
context holds up to ``context_window`` earlier units of the same thread, oldest
first, drawn from the same native container only. The container is in the
metadata as ``container.<name>`` keys, so every metadata value stays a scalar.
``known`` names the entities the text is known to concern: its record's subject,
with role ``subject``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from graflo.lake import Lake
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .paths import resolve_pointer
from .records import JsonScalar, KeyValue, TextUnit, text_hash

#: The most known entities one episode carries.
MAX_KNOWN = 8


class IntegrityError(RuntimeError):
    """The text in the lake does not match its record's content hash."""


class ContextItem(BaseModel):
    """An earlier text in the same thread."""

    model_config = ConfigDict(extra="forbid")

    source_id: str
    text: str


class KnownEntity(BaseModel):
    """An entity the text is known to concern, by its identity.

    Attributes:
        vertex_type: Vertex type of the entity.
        key: Identity field -> value; every value set and non-empty.
        role: How the text relates to it: ``subject`` for the record it is
            about.
        label: A display label, if known.
    """

    model_config = ConfigDict(extra="forbid")

    vertex_type: str = Field(min_length=1)
    key: dict[str, KeyValue] = Field(min_length=1)
    role: str = Field(pattern=r"^[a-z][a-z_]*$")
    label: str | None = None

    @field_validator("key")
    @classmethod
    def _key_values_set(cls, value: dict[str, KeyValue]) -> dict[str, KeyValue]:
        if any(v == "" for v in value.values()):
            raise ValueError("known entity key values cannot be empty")
        return value


class Episode(BaseModel):
    """One text to cast, with where it came from.

    Attributes:
        known: Entities the text is known to concern; at most
            :data:`MAX_KNOWN`, no two with the same type and key.
    """

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    reference_time: str | None = None
    metadata: dict[str, JsonScalar] = Field(default_factory=dict)
    context: list[ContextItem] = Field(default_factory=list)
    known: list[KnownEntity] = Field(default_factory=list)

    @model_validator(mode="after")
    def _known_distinct(self) -> Episode:
        if len(self.known) > MAX_KNOWN:
            raise ValueError(f"at most {MAX_KNOWN} known entities")
        seen = [
            (k.vertex_type, tuple(sorted(k.key.items(), key=lambda kv: kv[0])))
            for k in self.known
        ]
        if len(set(seen)) != len(seen):
            raise ValueError("two known entities with the same type and key")
        return self


def read_text(lake: Lake, record: TextUnit) -> str:
    """The unit's text, read from the lake and checked against its hash.

    An empty ``lake_pointer`` names a whole payload holding the text (a
    rendered unit); any other points into a landed JSON record.

    Raises:
        IntegrityError: The text is missing or its hash differs.
    """
    return _text(record, lake.get(record.lake_key))


def read_texts(lake: Lake, records: Iterable[TextUnit]) -> list[str]:
    """:func:`read_text` of each record, in order; each segment read once.

    Raises:
        IntegrityError: A text is missing or its hash differs.
    """
    records = list(records)
    payloads = lake.get_many(record.lake_key for record in records)
    return [_text(r, data) for r, data in zip(records, payloads, strict=True)]


def _text(record: TextUnit, data: bytes) -> str:
    text: Any
    if record.lake_pointer == "":
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise IntegrityError(
                f"{record.source_record_id}: lake object is not UTF-8 text"
            ) from None
    else:
        try:
            text = resolve_pointer(json.loads(data), record.lake_pointer)
        except KeyError as exc:
            raise IntegrityError(f"{record.source_record_id}: {exc.args[0]}") from None
    if not isinstance(text, str) or text_hash(text) != record.content_hash:
        raise IntegrityError(
            f"{record.source_record_id}: lake text does not match content_hash"
        )
    return text


def _metadata(record: TextUnit) -> dict[str, JsonScalar]:
    return {
        **record.metadata,
        "author_id": record.author_id,
        "author_key": record.author_key,
        "thread_id": record.thread_id,
        **{f"container.{name}": value for name, value in record.container.items()},
        "source_uri": record.source_uri,
        "unit": record.unit,
    }


def _known(record: TextUnit) -> list[KnownEntity]:
    subject = record.subject
    if subject is None:
        return []
    return [
        KnownEntity(
            vertex_type=subject.vertex_type,
            key=subject.key,
            role="subject",
            label=subject.label,
        )
    ]


def build_episodes(
    records: Iterable[TextUnit],
    lake: Lake,
    *,
    context_window: int = 0,
) -> list[Episode]:
    """One episode per record, ordered by thread and time; a record's subject
    is the episode's one ``known`` entity, role ``subject``.

    Args:
        records: SourceRecord records; when a unit appears in several versions,
            the one retrieved last is used.
        lake: The lake the records point into.
        context_window: How many earlier units of the thread to attach.

    Raises:
        ValueError: *context_window* is negative.
        IntegrityError: A text does not match its content hash.
    """
    if context_window < 0:
        raise ValueError("context_window must be zero or more")
    latest: dict[str, TextUnit] = {}
    for record in records:
        held = latest.get(record.source_record_id)
        if held is None or record.retrieved_at >= held.retrieved_at:
            latest[record.source_record_id] = record

    threads: dict[str, list[TextUnit]] = {}
    for record in latest.values():
        threads.setdefault(record.thread_id, []).append(record)

    ordered = {
        thread_id: sorted(
            threads[thread_id],
            key=lambda r: (r.written_at or "", r.section_index, r.source_record_id),
        )
        for thread_id in sorted(threads)
    }
    every = [unit for units in ordered.values() for unit in units]
    read = dict(
        zip(
            (unit.source_record_id for unit in every),
            read_texts(lake, every),
            strict=True,
        )
    )
    episodes: list[Episode] = []
    for units in ordered.values():
        texts = [read[unit.source_record_id] for unit in units]
        for index, unit in enumerate(units):
            earlier = [
                ContextItem(source_id=units[j].source_record_id, text=texts[j])
                for j in range(index)
                if units[j].container == unit.container
            ]
            context = earlier[-context_window:] if context_window else []
            episodes.append(
                Episode(
                    text=texts[index],
                    source_id=unit.source_record_id,
                    reference_time=unit.written_at,
                    metadata=_metadata(unit),
                    context=context,
                    known=_known(unit),
                )
            )
    return episodes
