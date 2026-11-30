"""``texts.yaml``: which landed records a kit lands under which id, and which fields are text.

A text unit names a resource, optionally a list inside each of its records
(one unit per item), the field holding the text, and the fields that give the
unit its id, time, author, thread, native container and subject. Paths resolve on the
item first, then on the record, then on its joined records.
"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .paths import TEMPLATE_FILTERS, template_filters
from .render import Format

_PROVIDER = re.compile(r"^[a-z][a-z0-9-]*$")

#: The media type of every unit's text: HTML and Markdown are rendered to plain text.
MEDIA_TYPE = "text/plain"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


#: A container value meaning the provider states no restriction of that kind.
NONE = ""

_CONTAINER_KEY = re.compile(r"^[a-z][a-z0-9_]*$")

JsonScalar = str | int | float | bool | None


class ContainerPath(_Model):
    """Where one native id of a unit's container is.

    Attributes:
        path: Path of the id, or several tried in order; the first that holds a
            non-empty scalar gives it.
        none_without: Path of the native restriction the id belongs to (an
            issue's ``fields.security``, a comment's ``visibility``). Where it
            states no restriction, the id is :data:`NONE`; where it holds one,
            the id must resolve. ``None`` makes the id required.
        none_when: What states no restriction at ``none_without``: ``null``, a
            key present with a null or empty value (an absent key skips the
            unit), or ``unset``, also an absent key, for a provider that leaves
            the key out.
    """

    path: str | list[str]
    none_without: str | None = None
    none_when: Literal["null", "unset"] = "null"

    @field_validator("path")
    @classmethod
    def _some_path(cls, value: str | list[str]) -> str | list[str]:
        paths = [value] if isinstance(value, str) else value
        if not paths or not all(paths):
            raise ValueError("a container path cannot be empty")
        return value

    @property
    def paths(self) -> list[str]:
        """The paths tried, in order."""
        return [self.path] if isinstance(self.path, str) else list(self.path)


def _path_shorthand(value: object) -> object:
    """A container whose ids are bare paths, as :class:`ContainerPath` specs."""
    if isinstance(value, dict):
        return {
            key: {"path": item} if isinstance(item, (str, list)) else item
            for key, item in value.items()
        }
    return value


def _container_keys(value: dict[str, ContainerPath]) -> dict[str, ContainerPath]:
    bad = sorted(key for key in value if not _CONTAINER_KEY.match(key))
    if bad:
        raise ValueError(f"container names must be snake_case: {', '.join(bad)}")
    return value


#: A native container: snake_case name -> where its id is; a bare path is short
#: for ``{path: ...}``.
Container = Annotated[
    dict[str, ContainerPath],
    BeforeValidator(_path_shorthand),
    AfterValidator(_container_keys),
]


class RecordSpec(_Model):
    """How the lander names a resource's records, and their native container.

    Attributes:
        id: Fields joined with ``:`` into the record id under which the record
            is landed.
        container: The native access container of each record: name -> where
            its immutable provider id is, read on the record alone. Empty for a
            resource whose records have none of their own, or whose container
            its whole-record text unit gives.
    """

    id: list[str] = Field(default_factory=lambda: ["id"], min_length=1)
    container: Container = Field(default_factory=dict)


class JoinSpec(_Model):
    """Another landed record a unit's paths may read: its issue, for a comment.

    Attributes:
        resource: Resource of the record joined.
        by: Path, in the unit's item or record, of the value the joined record
            is found by.
        match: Path, in the joined resource's records, that holds that value;
            ``None`` matches the record id, as ``records`` names it.
        name: Also reach the joined record as ``<name>.<path>``.
        when: Path -> value; the join applies only to a unit whose paths hold
            every value. A join that applies and finds no record skips the unit.
    """

    resource: str = Field(min_length=1)
    by: str = Field(min_length=1)
    match: str | None = None
    name: str | None = None
    when: dict[str, JsonScalar] = Field(default_factory=dict)


class SubjectSpec(_Model):
    """The record a unit is about: the vertex its text belongs to.

    Attributes:
        type: Vertex type of the subject, as the kit's schema names it.
        key: Identity field -> path of its value; a unit where one does not
            resolve to a non-empty scalar has no subject.
        label: Path of a display label; optional.
    """

    type: str = Field(min_length=1)
    key: dict[str, str] = Field(min_length=1)
    label: str | None = None

    @field_validator("key")
    @classmethod
    def _key_paths(cls, value: dict[str, str]) -> dict[str, str]:
        if not all(field and path for field, path in value.items()):
            raise ValueError("subject key fields and paths cannot be empty")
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
        container: The unit's native access container: name -> where its
            immutable provider id is. A unit whose required id does not
            resolve is skipped, never emitted.
        thread: Fields that name the unit's thread, joined like ``unit_id``;
            when one is missing the unit is its own thread.
        format: How the text is encoded: ``plain``, ``markdown`` or ``html``.
            Markdown and HTML are rendered to plain text, which is stored in
            the lake beside the record.
        split: ``headings`` makes each section of the text (from one heading
            to the next) its own unit, ``<unit id>#<anchor>``, the anchor
            named by its heading (:func:`graflo_sources.render.sections`).
        max_chars: Cut a longer section between paragraphs; the second and
            later pieces are ``<anchor>.<n>``. A paragraph longer than this
            stays whole.
        permalink: Template of the provider page that shows the unit; ``{path}``
            placeholders resolve on the item, the record, then ``base_url``,
            and ``{path|digits}`` keeps only the value's digits.
        metadata: Paths copied into the episode's metadata.
        skip_when_same: Two paths; an item whose values at both are equal is
            not a unit of this kind (a thread's parent among its replies).
        skip_if: Path -> values; an item whose value at a path is one of them
            is no text unit (a provider's system message), and is skipped with
            the reason recorded.
        join: Other landed records the unit's paths resolve on, in order, after
            the item and the record.
        subject: The record the unit is about; its paths resolve like
            ``metadata``. ``None`` declares none.
    """

    name: str = Field(min_length=1)
    resource: str = Field(min_length=1)
    path: str | None = None
    text: str = Field(min_length=1)
    unit_id: list[str] = Field(min_length=1)
    written_at: str = Field(min_length=1)
    written_at_format: Literal["iso", "epoch"] = "iso"
    author: str = Field(min_length=1)
    container: Container = Field(min_length=1)
    thread: list[str] | None = None
    format: Format = "plain"
    split: Literal["headings"] | None = None
    max_chars: int | None = Field(default=None, gt=0)
    permalink: str | None = None
    metadata: list[str] = Field(default_factory=list)
    skip_when_same: tuple[str, str] | None = None
    skip_if: dict[str, list[JsonScalar]] = Field(default_factory=dict)
    join: list[JoinSpec] = Field(default_factory=list)
    subject: SubjectSpec | None = None

    @model_validator(mode="after")
    def _unique_join_names(self) -> TextUnitSpec:
        names = [j.name for j in self.join if j.name is not None]
        if len(set(names)) != len(names):
            raise ValueError("join names must be unique")
        return self

    @field_validator("permalink")
    @classmethod
    def _known_filters(cls, value: str | None) -> str | None:
        unknown = template_filters(value or "") - set(TEMPLATE_FILTERS)
        if unknown:
            raise ValueError(f"unknown permalink filters: {', '.join(sorted(unknown))}")
        return value

    @property
    def media_type(self) -> str:
        """The media type of the unit's text, as its record points at it."""
        return MEDIA_TYPE

    @property
    def rendered(self) -> bool:
        """Whether the unit's text is rendered and stored in the lake, not
        addressed inside the landed record."""
        return self.format != "plain" or self.sectioned

    @property
    def sectioned(self) -> bool:
        """Whether the text is cut into numbered section units."""
        return self.split is not None or self.max_chars is not None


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
        provider: Provider prefix of every unit id.
        records: Record naming and container per landed resource; a resource
            not listed is landed under its ``id`` field, with no container.
        people: Where an author's person key is read; ``None`` leaves
            ``author_key`` unset.
        units: The text units.
        staleness: How far the landed access data may lag the provider when the
            kit is pulled on its usual schedule; ``None`` states no window.
    """

    version: Literal["1"] = "1"
    provider: str
    records: dict[str, RecordSpec] = Field(default_factory=dict)
    people: PeopleSpec | None = None
    units: list[TextUnitSpec] = Field(default_factory=list)
    staleness: timedelta | None = None

    @field_validator("staleness")
    @classmethod
    def _positive_window(cls, value: timedelta | None) -> timedelta | None:
        if value is not None and value <= timedelta(0):
            raise ValueError(f"staleness must be positive: {value}")
        return value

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

    @model_validator(mode="after")
    def _one_container_source(self) -> TextsConfig:
        both = sorted(
            name
            for name, spec in self.records.items()
            if spec.container and name in self.content_resources
        )
        if both:
            raise ValueError(
                "a resource with a whole-record text unit takes its unit's "
                f"container, not one of its own: {', '.join(both)}"
            )
        return self

    def record_spec(self, resource: str) -> RecordSpec:
        """How records of *resource* are named."""
        return self.records.get(resource, RecordSpec())

    @property
    def content_resources(self) -> frozenset[str]:
        """Resources with a whole-record text unit (``path`` unset): each of
        their landed records is content, in the native container of its unit.
        The kit's other resources describe access: accounts, memberships,
        roles, grants."""
        return frozenset(unit.resource for unit in self.units if unit.path is None)

    @property
    def contained_resources(self) -> frozenset[str]:
        """Resources whose landed records each have a native container: the
        content resources, and those whose record spec declares one."""
        own = {name for name, spec in self.records.items() if spec.container}
        return self.content_resources | own


def load_texts(path: str | Path) -> TextsConfig:
    """Read and validate a ``texts.yaml`` file."""
    with open(path, encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}
    return TextsConfig.model_validate(raw)
