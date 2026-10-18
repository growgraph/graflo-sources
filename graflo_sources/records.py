"""SourceRecord records: one per text unit, an address and a hash, never the text.

Each record is what a kit manifest's ``source_records`` resource lands, through
a push connector, as the provenance aspect's ``SourceRecord`` with
``wasAttributedTo`` its author. The text stays in the lake, at ``lake_key``
and ``lake_pointer``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .lake import Lake
from .lander import LandedRecord
from .paths import get_path, lookup, path_pointer, pointer, render_template
from .texts import TextsConfig, TextUnitSpec
from .zones import ZoneId, base_zone_key, composite_zone_key

ISO_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

JsonScalar = str | int | float | bool | None


class SourceRecordRecord(BaseModel):
    """One text unit, as the provenance aspect's ``SourceRecord`` is landed from.

    Attributes:
        source_record_id: The unit id, ``<provider>:<field>:...``.
        source_uri: The provider page that shows the unit; ``None`` when the
            kit declares no permalink or a placeholder is unset.
        lake_key: The landed record holding the text.
        lake_pointer: JSON pointer to the text inside that record.
        media_type: Media type of the text.
        content_hash: ``sha256:<hex>`` of the text, UTF-8.
        retrieved_at: When the record was read.
        written_at: When the text was written: ISO 8601 as the provider states
            it, or UTC with microseconds when the kit declares epoch times.
        author_id: The author's provider id.
        author_key: The author's person key (email) from the kit's ``people``
            records; ``None`` when the kit declares none or the person has none.
        role: The author's role towards the record.
        thread_id: The thread, in unit-id form.
        zone_key: Canonical key of the unit's access zone; ``None`` for a
            composite zone when no zone id function was given.
        zone_requires: Base zone keys the unit requires, all of them.
        unit: The text unit kind in ``texts.yaml``.
        resource: The resource the record was landed for.
        metadata: Fields the kit declares for the episode's metadata.
    """

    model_config = ConfigDict(extra="forbid")

    source_record_id: str
    source_uri: str | None
    lake_key: str
    lake_pointer: str
    media_type: str
    content_hash: str
    retrieved_at: datetime
    written_at: str
    author_id: str
    author_key: str | None = None
    role: str = "author"
    thread_id: str
    zone_key: str | None
    zone_requires: list[str]
    unit: str
    resource: str
    metadata: dict[str, JsonScalar] = Field(default_factory=dict)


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

    records: list[SourceRecordRecord] = Field(default_factory=list)
    skipped: list[SkippedUnit] = Field(default_factory=list)


def text_hash(text: str) -> str:
    """``sha256:<hex>`` of *text* as UTF-8."""
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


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
    for item in landed:
        if item.resource != spec.resource:
            continue
        record = json.loads(lake.get(item.lake_key))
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


def _build_one(
    spec: TextUnitSpec,
    item: dict[str, Any],
    record: dict[str, Any],
    landed: LandedRecord,
    item_pointer: str,
    provider: str,
    base_url: str | None,
    zone_id: ZoneId | None,
    people: Mapping[str, str],
) -> SourceRecordRecord:
    text = lookup(spec.text, item)
    if not isinstance(text, str):
        raise _Skip(f"no text at {spec.text!r}")
    if not text.strip():
        raise _Skip("empty text")
    unit_id = ":".join([provider, *(_scalar(f, item, record) for f in spec.unit_id)])
    thread_id = unit_id
    if spec.thread:
        try:
            thread_id = ":".join(
                [provider, *(_scalar(f, item, record) for f in spec.thread)]
            )
        except _Skip:
            thread_id = unit_id
    requires = [
        base_zone_key(
            provider, landed.installation, term.kind, _scalar(term.field, item, record)
        )
        for term in spec.access_zone
    ]
    if len(set(requires)) == 1:
        zone_key: str | None = requires[0]
    elif zone_id is not None:
        zone_key = composite_zone_key(requires, zone_id)
    else:
        zone_key = None
    source_uri = None
    if spec.permalink is not None:
        try:
            source_uri = render_template(
                spec.permalink, item, record, {"base_url": base_url}
            )
        except KeyError:
            source_uri = None  # a citation link is optional; a zone is not
    author = _scalar(spec.author, item, record)
    metadata: dict[str, JsonScalar] = {}
    for path in spec.metadata:
        value = lookup(path, item, record)
        if value is None or isinstance(value, (str, int, float, bool)):
            metadata[path] = value
    return SourceRecordRecord(
        source_record_id=unit_id,
        source_uri=source_uri,
        lake_key=landed.lake_key,
        lake_pointer=item_pointer + path_pointer(spec.text),
        media_type=spec.media_type,
        content_hash=text_hash(text),
        retrieved_at=landed.retrieved_at,
        written_at=_written_at(
            _scalar(spec.written_at, item, record), spec.written_at_format
        ),
        author_id=author,
        author_key=people.get(author),
        thread_id=thread_id,
        zone_key=zone_key,
        zone_requires=sorted(set(requires)),
        unit=spec.name,
        resource=landed.resource,
        metadata=metadata,
    )


def build_source_records(
    landed: Iterable[LandedRecord],
    texts: TextsConfig,
    lake: Lake,
    *,
    base_url: str | None = None,
    zone_id: ZoneId | None = None,
) -> RecordsResult:
    """One SourceRecord record per text unit in *landed*, read from the lake.

    A unit missing its text, id, author, time or a zone field is skipped with
    its reason -- never emitted without a zone. The same unit landed twice
    (an unchanged re-pull, or under two resources) is emitted once; an edited
    unit once per version. Authors get their person key from the kit's
    ``people`` records among *landed*.

    Args:
        landed: Landed records, as the lander returns or an index lists them.
        texts: The kit's text units.
        lake: The lake the records were landed in.
        base_url: Fills ``{base_url}`` in permalink templates.
        zone_id: Maps a zone key to its id; needed only for composite zones.
    """
    landed = list(landed)
    people = people_index(landed, texts, lake)
    result = RecordsResult()
    seen: set[tuple[str, str]] = set()
    by_resource: dict[str, list[TextUnitSpec]] = {}
    for spec in texts.units:
        by_resource.setdefault(spec.resource, []).append(spec)
    for item in landed:
        specs = by_resource.get(item.resource)
        if not specs:
            continue
        record = json.loads(lake.get(item.lake_key))
        for spec in specs:
            for unit, item_pointer in _units_of(spec, record):
                try:
                    built = _build_one(
                        spec,
                        unit,
                        record,
                        item,
                        item_pointer,
                        texts.provider,
                        base_url,
                        zone_id,
                        people,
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
                identity = (built.source_record_id, built.content_hash)
                if identity in seen:
                    continue
                seen.add(identity)
                result.records.append(built)
    return result
