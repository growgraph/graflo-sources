"""SourceRecord records: one per text unit, an address and a hash, never the text.

Each record is what a kit manifest's ``source_records`` resource lands, through
a push connector, as the provenance aspect's ``SourceRecord`` with
``wasAttributedTo`` its author. The text stays in the lake, at the address
``lake_key`` and the pointer ``lake_pointer``: inside the landed record for a
plain unit, or, for a rendered or sectioned unit, as its own payload (pointer
``""``) in the segments of its resource's units folder
(:func:`~graflo_sources.lander.segment_prefix`). The run index holds each
rendered text's hash and address (:meth:`~graflo_sources.index.IndexRun.render`),
so an unchanged text keeps its address and is not written again.

:func:`record_containers` gives each landed record of a content resource its
unit's native container, for stamping what the record itself is cast to.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from graflo.lake import Lake, SegmentWriter
from graflo.lake.text import TextRef, text_hash
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .index import IndexRun, index_config, open_run
from .kit import Kit
from .lander import UNITS, LandedRecord, segment_prefix
from .paths import get_path, lookup, path_pointer, pointer, render_template
from .render import blocks, join, sections
from .texts import (
    NONE,
    ContainerPath,
    JoinSpec,
    SubjectSpec,
    TextsConfig,
    TextUnitSpec,
)

ISO_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

JsonScalar = str | int | float | bool | None

#: A value of an identity field: a scalar, never ``None`` or ``""``.
KeyValue = str | int | float | bool


class RecordSubject(BaseModel):
    """The vertex a record is about, by its identity.

    Attributes:
        vertex_type: Vertex type of the subject.
        key: Identity field -> value; every value set and non-empty.
        label: A display label; ``None`` when the kit declares none or it is unset.
    """

    model_config = ConfigDict(extra="forbid")

    vertex_type: str = Field(min_length=1)
    key: dict[str, KeyValue] = Field(min_length=1)
    label: str | None = None

    @field_validator("key")
    @classmethod
    def _key_values_set(cls, value: dict[str, KeyValue]) -> dict[str, KeyValue]:
        if any(v == "" for v in value.values()):
            raise ValueError("subject key values cannot be empty")
        return value


class TextUnit(BaseModel):
    """One text unit, as the provenance aspect's ``SourceRecord`` is landed from:
    a unit a kit's ``texts.yaml`` declares, or a section of an uploaded document.

    Attributes:
        source_record_id: The unit id, ``<provider>:<field>:...``.
        source_uri: The provider page that shows the unit; ``None`` when the
            kit declares no permalink or a placeholder is unset.
        lake_key: The lake address of the text's payload: the landed record,
            or the unit's rendered text; opaque.
        lake_pointer: JSON pointer to the text inside the landed record; ``""``
            when the payload is the text itself (UTF-8).
        media_type: Media type of the text.
        content_hash: ``sha256:<hex>`` of the text, UTF-8: of exactly the
            rendered text for a rendered unit.
        retrieved_at: When the record was read.
        written_at: When the text was written: ISO 8601 as the provider states
            it, or UTC with microseconds when the kit declares epoch times;
            ``None`` when unknown (a document that declares no date).
        author_id: The author's provider id; ``None`` for an upload.
        author_key: The author's person key (email) from the kit's ``people``
            records; ``None`` when the kit declares none or the person has none.
        role: The author's role towards the record.
        thread_id: The thread, in unit-id form.
        container: The unit's native access container: name -> the provider's
            immutable id, ``""`` where the provider states no restriction.
        section_index: Position of the section in its text; ``0`` for a whole
            text.
        unit: The text unit kind in ``texts.yaml``.
        resource: The resource the record was landed for.
        metadata: Fields the kit declares for the episode's metadata.
        subject: The vertex the unit is about, from its ``subject``; ``None``
            when the kit declares none or a key path does not resolve.
    """

    model_config = ConfigDict(extra="forbid")

    source_record_id: str
    source_uri: str | None
    lake_key: str
    lake_pointer: str
    media_type: str
    content_hash: str
    retrieved_at: datetime
    written_at: str | None
    author_id: str | None
    author_key: str | None = None
    role: str = "author"
    thread_id: str
    container: dict[str, str] = Field(min_length=1)
    section_index: int = Field(default=0, ge=0)
    unit: str
    resource: str
    metadata: dict[str, JsonScalar] = Field(default_factory=dict)
    subject: RecordSubject | None = None

    @property
    def text_ref(self) -> TextRef:
        """Where the text is in the lake, and the hash it must have."""
        return TextRef(self.lake_key, self.lake_pointer, self.content_hash)


class SkippedUnit(BaseModel):
    """A text unit that could not be compiled, and why; it is never emitted."""

    model_config = ConfigDict(extra="forbid")

    unit: str
    lake_key: str
    lake_pointer: str
    reason: str


class RecordsResult(BaseModel):
    """The SourceRecord records built from landed records, and the units skipped."""

    model_config = ConfigDict(extra="forbid")

    records: list[TextUnit] = Field(default_factory=list)
    skipped: list[SkippedUnit] = Field(default_factory=list)


class _Skip(Exception):
    pass


def _scalar(path: str, *scopes: Any) -> str:
    value = lookup(path, *scopes)
    if value is None or isinstance(value, (dict, list)):
        raise _Skip(f"no scalar value at {path!r}")
    return str(value)


_EPOCH = re.compile(r"^\d{1,12}(\.\d{1,9})?$")


def _written_at(value: str, fmt: str) -> str:
    if fmt == "iso":
        return value
    if not _EPOCH.match(value):
        raise _Skip(f"not an epoch time: {value!r}")
    seconds, _, fraction = value.partition(".")
    at = datetime.fromtimestamp(int(seconds), UTC) + timedelta(
        microseconds=int(fraction[:6].ljust(6, "0"))
    )
    return at.strftime(ISO_FORMAT)


def people_index(
    landed: Iterable[LandedRecord], texts: TextsConfig, lake: Lake
) -> dict[str, str]:
    """Provider id -> person key, from the landed records of the kit's ``people``.

    A person landed in several versions keeps the key of the one read last.
    """
    spec = texts.people
    if spec is None:
        return {}
    latest: dict[str, tuple[datetime, str | None]] = {}
    items = [item for item in landed if item.resource == spec.resource]
    for item, record in zip(items, _read(lake, items), strict=True):
        pid, key = get_path(record, spec.id), get_path(record, spec.key)
        if pid is None or isinstance(pid, (dict, list)):
            continue
        held = latest.get(str(pid))
        if held is None or item.retrieved_at >= held[0]:
            latest[str(pid)] = (
                item.retrieved_at,
                key if isinstance(key, str) and key else None,
            )
    return {pid: key for pid, (_, key) in latest.items() if key is not None}


def _units_of(
    spec: TextUnitSpec, record: dict[str, Any]
) -> list[tuple[dict[str, Any], str]]:
    """``(item, pointer prefix)`` for each unit *spec* finds in *record*."""
    if spec.path is None:
        return [] if _same(spec, record, record) else [(record, "")]
    items = get_path(record, spec.path)
    if not isinstance(items, list):
        return []
    prefix = path_pointer(spec.path)
    return [
        (item, prefix + pointer(index))
        for index, item in enumerate(items)
        if isinstance(item, dict) and not _same(spec, item, record)
    ]


def _same(spec: TextUnitSpec, item: dict[str, Any], record: dict[str, Any]) -> bool:
    if spec.skip_when_same is None:
        return False
    first, second = (lookup(path, item, record) for path in spec.skip_when_same)
    return first is not None and first == second


def _read(lake: Lake, items: list[LandedRecord]) -> list[dict[str, Any]]:
    """The landed records of *items*, in order; each segment read once."""
    return [json.loads(data) for data in lake.get_many(i.lake_key for i in items)]


def _texts(spec: TextUnitSpec, raw: str) -> list[tuple[str | None, str]]:
    """``(section anchor, text)`` of the unit, rendered to plain text; the
    anchor is ``None`` for a whole text.

    Raises:
        _Skip: The text cannot be rendered.
    """
    try:
        rendered = blocks(raw, spec.format)
        if not spec.sectioned:
            return [(None, join(rendered))]
        found = sections(
            rendered, headings=spec.split == "headings", max_chars=spec.max_chars
        )
    except Exception as exc:  # noqa: BLE001 -- one bad text skips its unit only
        raise _Skip(
            f"cannot render {spec.format}: {type(exc).__name__}: {exc}"
        ) from None
    return [(anchor, text) for anchor, text in found]


def _excluded(spec: TextUnitSpec, scopes: tuple[Any, ...]) -> str | None:
    """Why the unit's ``skip_if`` excludes it, or ``None``."""
    for path, values in spec.skip_if.items():
        value = lookup(path, *scopes)
        if value is not None and value in values:
            return f"excluded: {path} is {value!r}"
    return None


#: Per join: the joined resource's latest records, by the value they are found by.
Joined = Mapping[tuple[str, str | None], dict[str, dict[str, Any]]]


def _join_key(join: JoinSpec) -> tuple[str, str | None]:
    return (join.resource, join.match)


def _joined(
    spec: TextUnitSpec, item: dict[str, Any], record: dict[str, Any], joined: Joined
) -> tuple[Any, ...]:
    """The scopes the unit's paths resolve on: item, record, its joined records,
    then the named joins as ``{name: record}``.

    Raises:
        _Skip: A join that applies finds no record among the landed ones.
    """
    scopes: list[Any] = [item, record]
    named: dict[str, dict[str, Any]] = {}
    for link in spec.join:
        if any(lookup(path, *scopes) != value for path, value in link.when.items()):
            continue
        ref = _scalar(link.by, *scopes)
        other = joined.get(_join_key(link), {}).get(ref)
        if other is None:
            raise _Skip(f"no {link.resource} record {ref!r} to join")
        scopes.append(other)
        if link.name is not None:
            named[link.name] = other
    if named:
        scopes.append(named)
    return tuple(scopes)


_ABSENT = object()


def _unset(value: Any) -> bool:
    return value is None or value == "" or value == {} or value == []


def _native_id(value: Any) -> str | None:
    """*value* as a native id: a scalar, not empty, not ``-``, not padded."""
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    text = str(value)
    if not text or text != text.strip() or text == "-":
        return None
    return text


def _container(
    container: Mapping[str, ContainerPath], scopes: tuple[Any, ...]
) -> dict[str, str]:
    """The ids of *container*, as they resolve on *scopes*.

    Raises:
        _Skip: A required id does not resolve to a native id.
    """
    found: dict[str, str] = {}
    for name, ref in container.items():
        if ref.none_without is not None:
            present = any(
                get_path(scope, ref.none_without, _ABSENT) is not _ABSENT
                for scope in scopes
            )
            if not present and ref.none_when == "null":
                raise _Skip(f"no {ref.none_without} to read container {name} by")
            if not present or _unset(lookup(ref.none_without, *scopes)):
                found[name] = NONE
                continue
        for path in ref.paths:
            value = _native_id(lookup(path, *scopes))
            if value is not None:
                found[name] = value
                break
        else:
            raise _Skip(f"no container {name} at {' or '.join(ref.paths)}")
    return found


def _key_value(value: Any) -> KeyValue | None:
    if isinstance(value, (str, int, float, bool)) and value != "":
        return value
    return None


def _subject(spec: SubjectSpec | None, scopes: tuple[Any, ...]) -> RecordSubject | None:
    """The unit's subject, or ``None`` when a key path does not resolve."""
    if spec is None:
        return None
    key: dict[str, KeyValue] = {}
    for field, path in spec.key.items():
        value = _key_value(lookup(path, *scopes))
        if value is None:
            return None
        key[field] = value
    label = None
    if spec.label is not None:
        found = _key_value(lookup(spec.label, *scopes))
        label = None if found is None else str(found)
    return RecordSubject(vertex_type=spec.type, key=key, label=label)


def _build_units(
    spec: TextUnitSpec,
    item: dict[str, Any],
    record: dict[str, Any],
    landed: LandedRecord,
    item_pointer: str,
    provider: str,
    base_url: str | None,
    people: Mapping[str, str],
    joined: Joined,
) -> list[tuple[TextUnit, str | None]]:
    """The unit's records, each with the text to write for it: ``None`` for a
    plain unit, whose text stays in the landed record; a rendered one is
    returned with an empty ``lake_key``."""
    scopes = _joined(spec, item, record, joined)
    excluded = _excluded(spec, scopes)
    if excluded is not None:
        raise _Skip(excluded)
    raw = lookup(spec.text, item)
    if not isinstance(raw, str):
        raise _Skip(f"no text at {spec.text!r}")
    if not raw.strip():
        raise _Skip("empty text")
    texts = _texts(spec, raw) if spec.rendered else [(None, raw)]
    texts = [(anchor, t) for anchor, t in texts if t.strip()]
    if not texts:
        raise _Skip("empty text")
    unit_id = ":".join([provider, *(_scalar(f, *scopes) for f in spec.unit_id)])
    thread_id = unit_id
    if spec.thread:
        try:
            thread_id = ":".join(
                [provider, *(_scalar(f, *scopes) for f in spec.thread)]
            )
        except _Skip:
            thread_id = unit_id
    container = _container(spec.container, scopes)
    source_uri = None
    if spec.permalink is not None:
        try:
            source_uri = render_template(
                spec.permalink, *scopes, {"base_url": base_url}
            )
        except KeyError:
            source_uri = None  # a citation link is optional; a container is not
    author = _scalar(spec.author, *scopes)
    metadata: dict[str, JsonScalar] = {}
    for path in spec.metadata:
        value = lookup(path, *scopes)
        if value is None or isinstance(value, (str, int, float, bool)):
            metadata[path] = value
    written_at = _written_at(_scalar(spec.written_at, *scopes), spec.written_at_format)
    subject = _subject(spec.subject, scopes)
    built: list[tuple[TextUnit, str | None]] = []
    for index, (anchor, text) in enumerate(texts):
        if not spec.rendered:
            source_id, key, pending = unit_id, landed.lake_key, None
            text_pointer = item_pointer + path_pointer(spec.text)
        else:
            source_id = unit_id if anchor is None else f"{unit_id}#{anchor}"
            key, pending, text_pointer = "", text, ""
        built_record = TextUnit(
            source_record_id=source_id,
            source_uri=source_uri,
            lake_key=key,
            lake_pointer=text_pointer,
            media_type=spec.media_type,
            content_hash=text_hash(text),
            retrieved_at=landed.retrieved_at,
            written_at=written_at,
            author_id=author,
            author_key=people.get(author),
            thread_id=thread_id,
            container=container,
            section_index=index,
            unit=spec.name,
            resource=landed.resource,
            metadata=metadata,
            subject=subject,
        )
        built.append((built_record, pending))
    return built


def _join_index(landed: list[LandedRecord], texts: TextsConfig, lake: Lake) -> Joined:
    """Per join, the latest landed record of the joined resource by the value it
    is found by: its record id, or the value at the join's ``match``."""
    keys = {_join_key(link) for spec in texts.units for link in spec.join}
    wanted = {resource for resource, _ in keys}
    latest: dict[tuple[str, str], LandedRecord] = {}
    for item in landed:
        if item.resource not in wanted:
            continue
        held = latest.get((item.resource, item.record_id))
        if held is None or item.retrieved_at >= held.retrieved_at:
            latest[(item.resource, item.record_id)] = item
    index: dict[tuple[str, str | None], dict[str, dict[str, Any]]] = {
        key: {} for key in keys
    }
    ordered = sorted(latest.items())
    records = _read(lake, [item for _, item in ordered])
    for ((resource, rid), _), record in zip(ordered, records, strict=True):
        for res, match in keys:
            if res != resource:
                continue
            value = rid if match is None else get_path(record, match)
            if value is not None and not isinstance(value, (dict, list)):
                index[(res, match)].setdefault(str(value), record)
    return index


def place_texts(
    index: IndexRun,
    lake: Lake,
    installation: str,
    kit: str,
    pending: list[tuple[TextUnit, str]],
    *,
    clock: Callable[[], datetime],
) -> list[TextUnit]:
    """Each of *pending*'s units with the address of its text, rendering recorded.

    A text *index* holds with the same hash keeps its address; the others are
    written to the segments of their resource's units folder. The rendering is
    recorded in *index* (:meth:`~graflo_sources.index.IndexRun.render`).

    Args:
        index: The open run the texts are rendered in.
        lake: Where the texts land.
        installation: The installation the units come from.
        kit: The kit the units come from.
        pending: Units of rendered texts, each with its text.
        clock: Times the rendering.
    """
    started_at = clock()
    writers: dict[str, SegmentWriter] = {}
    slots: list[tuple[TextUnit, str, int | None]] = []
    for unit, text in pending:
        held = index.held_text(kit, unit)
        if held is not None:
            slots.append((unit, held, None))
            continue
        prefix = segment_prefix(installation, kit, unit.resource, UNITS)
        writer = writers.setdefault(prefix, SegmentWriter(lake, prefix))
        slots.append((unit, prefix, writer.add(text.encode("utf-8"))))
    for writer in writers.values():
        writer.flush()
    placed = [
        unit.model_copy(
            update={"lake_key": where if slot is None else writers[where].address(slot)}
        )
        for unit, where, slot in slots
    ]
    index.render(kit, placed, started_at=started_at, ended_at=clock())
    return placed


def build_source_records(
    landed: Iterable[LandedRecord],
    texts: TextsConfig,
    lake: Lake,
    *,
    run_id: str,
    base_url: str | None = None,
    clock: Callable[[], datetime] | None = None,
) -> RecordsResult:
    """One SourceRecord record per text unit in *landed*, read from the lake.

    A unit missing its text, id, author, time or a required container id is
    skipped with its reason -- never emitted without its container. The same
    unit landed several times (re-pulled, edited, moved, or under two
    resources) is emitted once, as read last: its latest text and container.
    Authors get their person key from the kit's ``people`` records among
    *landed*. A unit its ``skip_if`` excludes is skipped with the reason, as is
    one a ``join`` that applies finds no record for among *landed*, or whose
    text cannot be rendered. The texts of the rendered or sectioned units are
    placed by :func:`place_texts`, in run *run_id* of the index of *landed*'s
    installation and kit.

    Args:
        landed: Landed records of one installation and kit, as the lander
            returns or an index lists them.
        texts: The kit's text units.
        lake: The lake the records were landed in.
        run_id: The run the texts are rendered in.
        base_url: Fills ``{base_url}`` in permalink templates.
        clock: Times the rendering; UTC now by default.

    Raises:
        ValueError: *landed* spans more than one installation or kit.
    """
    landed = list(landed)
    origins = {(item.installation, item.kit) for item in landed}
    if len(origins) > 1:
        raise ValueError(f"landed records of several kits: {sorted(origins)}")
    people = people_index(landed, texts, lake)
    joined = _join_index(landed, texts, lake)
    result = RecordsResult()
    #: Per unit, its record as read last and the text to place.
    latest: dict[str, tuple[TextUnit, str | None]] = {}
    by_resource: dict[str, list[TextUnitSpec]] = {}
    for spec in texts.units:
        by_resource.setdefault(spec.resource, []).append(spec)
    items = [item for item in landed if item.resource in by_resource]
    for item, record in zip(items, _read(lake, items), strict=True):
        for spec in by_resource[item.resource]:
            for unit, item_pointer in _units_of(spec, record):
                try:
                    built = _build_units(
                        spec,
                        unit,
                        record,
                        item,
                        item_pointer,
                        texts.provider,
                        base_url,
                        people,
                        joined,
                    )
                except _Skip as exc:
                    result.skipped.append(
                        SkippedUnit(
                            unit=spec.name,
                            lake_key=item.lake_key,
                            lake_pointer=item_pointer,
                            reason=str(exc),
                        )
                    )
                    continue
                for one, text in built:
                    held = latest.get(one.source_record_id)
                    if held is None or one.retrieved_at >= held[0].retrieved_at:
                        latest[one.source_record_id] = (one, text)
    pending = [(one, text) for one, text in latest.values() if text is not None]
    placed: dict[str, TextUnit] = {}
    if pending:
        ((installation, kit),) = origins
        with open_run(index_config(lake, installation, kit), run_id) as index:
            for one in place_texts(
                index,
                lake,
                installation,
                kit,
                pending,
                clock=clock or (lambda: datetime.now(UTC)),
            ):
                placed[one.source_record_id] = one
    result.records = [
        placed.get(source_id, one) for source_id, (one, _) in latest.items()
    ]
    return result


#: A landed record by resource and record id, as the lander names it.
RecordRef = tuple[str, str]


def record_containers(
    kit: Kit, landed: Iterable[LandedRecord], lake: Lake
) -> dict[RecordRef, dict[str, str] | None]:
    """The native container of each landed record that has one.

    A record of a content resource, which has a whole-record text unit
    (:attr:`~graflo_sources.texts.TextsConfig.content_resources`), has its
    unit's: it resolves on the record as in :func:`build_source_records`,
    joins included, whether or not the record holds a text. A record of a
    resource whose record spec declares a container has that one, read on the
    record alone. A record landed in several versions gets the container of
    the one read last. Records of other resources are left out
    (:attr:`~graflo_sources.texts.TextsConfig.contained_resources`).

    Args:
        kit: The kit the records were landed with.
        landed: Landed records, as the lander returns or an index lists them;
            the records a join reads must be among them.
        lake: The lake the records were landed in.

    Returns:
        ``(resource, record id)`` -> container, name -> native id; ``None``
        where it does not resolve: a required id is missing, a join that
        applies finds no record among *landed*, or the resource's units
        resolve to different containers.
    """
    landed = list(landed)
    texts = kit.texts
    specs: dict[str, list[TextUnitSpec]] = {}
    for spec in texts.units:
        if spec.path is None:
            specs.setdefault(spec.resource, []).append(spec)
    contained = texts.contained_resources
    latest: dict[RecordRef, LandedRecord] = {}
    for item in landed:
        if item.resource not in contained:
            continue
        ref = (item.resource, item.record_id)
        held = latest.get(ref)
        if held is None or item.retrieved_at >= held.retrieved_at:
            latest[ref] = item
    if not latest:
        return {}
    joined = _join_index(landed, texts, lake)
    found: dict[RecordRef, dict[str, str] | None] = {}
    refs = list(latest)
    records = _read(lake, [latest[ref] for ref in refs])
    for ref, record in zip(refs, records, strict=True):
        item = latest[ref]
        if item.resource in specs:
            found[ref] = _record_container(specs[item.resource], record, joined)
            continue
        try:
            found[ref] = _container(
                texts.record_spec(item.resource).container, (record,)
            )
        except _Skip:
            found[ref] = None
    return found


def _record_container(
    specs: list[TextUnitSpec], record: dict[str, Any], joined: Joined
) -> dict[str, str] | None:
    """The container every whole-record unit in *specs* gives *record*, or ``None``."""
    found: list[dict[str, str]] = []
    for spec in specs:
        try:
            found.append(
                _container(spec.container, _joined(spec, record, record, joined))
            )
        except _Skip:
            return None
    return found[0] if all(c == found[0] for c in found) else None
