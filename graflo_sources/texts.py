"""``texts.yaml``: which landed records a kit lands under which id, and which fields are text.

A text unit names a resource, optionally a list inside each of its records
(one unit per item), the field holding the text, and the fields that give the
unit its id, time, author, thread and access zone. Paths resolve on the item
first, then on the record.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .paths import TEMPLATE_FILTERS, template_filters

_PROVIDER = re.compile(r"^[a-z][a-z0-9-]*$")

MEDIA_TYPES: dict[str, str] = {"plain": "text/plain"}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RecordSpec(_Model):
    """How the lander names a resource's records.

    Attributes:
        id: Fields joined with ``:`` into the record id under which the record
            is landed.
    """

    id: list[str] = Field(default_factory=lambda: ["id"], min_length=1)


class ZoneTerm(_Model):
    """One base access zone a unit is visible in.

    Attributes:
        kind: The container kind in the zone key (``channel``, ``project-browse``).
        field: Path of the provider's immutable container id.
    """

    kind: str = Field(min_length=1)
    field: str = Field(min_length=1)

    @field_validator("kind")
    @classmethod
    def _no_separator(cls, value: str) -> str:
        if "|" in value:
            raise ValueError("a zone kind cannot contain '|'")
        return value


class TextUnitSpec(_Model):
    """One kind of text unit in a provider's records.

    Attributes:
        name: Handle of this unit kind; unique in the file.
        resource: Resource whose landed records carry the text.
        path: Path of a list inside each record; one unit per item. ``None``
            makes each record one unit.
        text: Path of the text field.
        unit_id: Fields joined with ``:`` after the provider prefix.
        written_at: Path of when the text was written.
        written_at_format: ``iso`` (ISO 8601) or ``epoch`` (Unix seconds,
            optionally fractional, as Slack's ``ts``); records carry it as ISO
            8601 in UTC either way.
        author: Path of the author's provider id.
        access_zone: Base zones the unit requires, all of them (AND).
        thread: Fields that name the unit's thread, joined like ``unit_id``;
            when one is missing the unit is its own thread.
        format: How the text is encoded.
        permalink: Template of the provider page that shows the unit; ``{path}``
            placeholders resolve on the item, the record, then ``base_url``,
            and ``{path|digits}`` keeps only the value's digits.
        metadata: Paths copied into the episode's metadata.
        skip_when_same: Two paths; an item whose values at both are equal is
            not a unit of this kind (a thread's parent among its replies).
    """

    name: str = Field(min_length=1)
    resource: str = Field(min_length=1)
    path: str | None = None
    text: str = Field(min_length=1)
    unit_id: list[str] = Field(min_length=1)
    written_at: str = Field(min_length=1)
    written_at_format: Literal["iso", "epoch"] = "iso"
    author: str = Field(min_length=1)
    access_zone: list[ZoneTerm] = Field(min_length=1)
    thread: list[str] | None = None
    format: Literal["plain"] = "plain"
    permalink: str | None = None
    metadata: list[str] = Field(default_factory=list)
    skip_when_same: tuple[str, str] | None = None

    @field_validator("permalink")
    @classmethod
    def _known_filters(cls, value: str | None) -> str | None:
        unknown = template_filters(value or "") - set(TEMPLATE_FILTERS)
        if unknown:
            raise ValueError(f"unknown permalink filters: {', '.join(sorted(unknown))}")
        return value

    @property
    def media_type(self) -> str:
        """The media type of the unit's text."""
        return MEDIA_TYPES[self.format]


class PeopleSpec(_Model):
    """Where a kit reads the person key of an author's provider id.

    Attributes:
        resource: Resource whose landed records are the provider's people.
        id: Path of the provider id, as text units name their author.
        key: Path of the person key (an email); a person without one has none.
    """

    resource: str = Field(min_length=1)
    id: str = Field(default="id", min_length=1)
    key: str = Field(min_length=1)


class TextsConfig(_Model):
    """The parsed ``texts.yaml`` of one kit.

    Attributes:
        version: File format version.
        provider: Provider prefix of every unit id and zone key.
        records: Record naming per landed resource; a resource not listed is
            landed under its ``id`` field.
        people: Where an author's person key is read; ``None`` leaves
            ``author_key`` unset.
        units: The text units.
    """

    version: Literal["1"] = "1"
    provider: str
    records: dict[str, RecordSpec] = Field(default_factory=dict)
    people: PeopleSpec | None = None
    units: list[TextUnitSpec] = Field(default_factory=list)

    @field_validator("provider")
    @classmethod
    def _provider_name(cls, value: str) -> str:
        if not _PROVIDER.match(value):
            raise ValueError(
                "provider must be lowercase letters, digits and '-', "
                f"starting with a letter: {value!r}"
            )
        return value

    @model_validator(mode="after")
    def _unique_names(self) -> TextsConfig:
        names = [unit.name for unit in self.units]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            raise ValueError(f"duplicate text unit names: {', '.join(duplicates)}")
        return self

    def record_spec(self, resource: str) -> RecordSpec:
        """How records of *resource* are named."""
        return self.records.get(resource, RecordSpec())


def load_texts(path: str | Path) -> TextsConfig:
    """Read and validate a ``texts.yaml`` file."""
    with open(path, encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}
    return TextsConfig.model_validate(raw)
