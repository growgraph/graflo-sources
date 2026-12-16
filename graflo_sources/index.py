"""The lake index: what each landing run read and wrote, as a graflo graph.

The index of one installation and kit is graflo's lake index
(``graflo.lake.index``) at ``runs/<installation>/<kit>`` beside the lake's
records, with this package's columns added (:func:`index_manifest`):

- an ``Activity`` of kind ``land`` is one run, keyed by its run id;
- an ``Activity`` of kind ``read`` is one connector's read inside a run,
  keyed ``<run id>/<connector>``, ``isPartOf`` the run, with the watermark it
  resumed from and the one it reached;
- a ``SourceRecord``, keyed ``<kit>:<resource>:<record id>``, is one landed
  record: its current version's lake key and hash, and when it was last read.
  ``wasGeneratedBy`` names the read that wrote that version; a read that finds
  the record unchanged moves only ``retrieved_at``;
- an ``Activity`` of kind ``render`` is the rendering of the run's text units,
  keyed ``<run id>/render``, ``isPartOf`` the run;
- a ``SourceRecord`` keyed ``<kit>:<resource>/units:<unit id>`` is one
  rendered text, held the same way: an unchanged text keeps its address and is
  not written again.

A run commits one version when it begins, one per connector it reads whole and
one when it ends; ``ended_at`` stays unset on a run or read until then. A run
that stops part way keeps the reads it committed, and resuming it
(:func:`~graflo_sources.lander.land` with ``resume``) reads only the others.
The store takes one writer at a time.
"""

from __future__ import annotations

import hashlib
from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from graflo.architecture.contract.manifest import GraphManifest
from graflo.architecture.schema.vertex import Property, PropertyType
from graflo.connections.graph_tables import GraphTablesConfig
from graflo.lake import Lake
from graflo.lake.index import (
    PART_OF_FIELD,
    LakeIndex,
    activities,
    entries,
    generated,
    open_index,
    parts,
)
from graflo.lake.index import index_manifest as base_index_manifest
from pydantic import BaseModel, ConfigDict

from .lander import UNITS, LandedRecord, key_part

if TYPE_CHECKING:
    from .records import TextUnit

RUNS_PREFIX = "runs"
LAND = "land"
READ = "read"
RENDER = "render"
MEDIA_TYPE = "application/json"
ID_FORMAT = "%Y%m%dT%H%M%S%fZ"


class UnknownRunError(LookupError):
    """The index holds no run by that id."""


class RunInfo(BaseModel):
    """One landing run, as the index has it.

    Attributes:
        run_id: Its id.
        started_at: When it started; its records' ``run_at``.
        ended_at: When it ended; ``None`` while it is open or after it stopped.
        kit_version: The kit's version it ran.
        manifest_key: The kit manifest it read.
    """

    model_config = ConfigDict(extra="forbid")

    run_id: str
    started_at: datetime
    ended_at: datetime | None = None
    kit_version: str | None = None
    manifest_key: str | None = None


class ReadInfo(BaseModel):
    """One connector's read inside a run.

    Attributes:
        run_id: The run.
        connector: The connector.
        started_at: When the read started.
        ended_at: When it was read whole; ``None`` when it was not.
        since: The watermark it resumed from.
        high_water: The watermark it reached.
        records: How many records it read.
    """

    model_config = ConfigDict(extra="forbid")

    run_id: str
    connector: str
    started_at: datetime
    ended_at: datetime | None = None
    since: str | None = None
    high_water: str | None = None
    records: int = 0


def _column(name: str, kind: PropertyType = PropertyType.STRING) -> Property:
    return Property(name=name, type=kind)


def index_manifest() -> GraphManifest:
    """The index's manifest: graflo's lake index with this package's columns.

    A run carries its kit version and manifest; a read its connector, the
    watermark it resumed from, the one it reached and how many records it
    read. An entry carries its resource, connector and record id; a rendered
    text has no connector.
    """
    return base_index_manifest(
        activity=[
            _column("kit_version"),
            _column("manifest_key"),
            _column("connector"),
            _column("since"),
            _column("high_water"),
            _column("records", PropertyType.INT),
        ],
        entry=[_column("resource"), _column("connector"), _column("record_id")],
    )


def index_config(lake: Lake, installation: str, kit: str) -> GraphTablesConfig:
    """The graph-tables store indexing *kit*'s runs for *installation* in *lake*."""
    path = "/".join([RUNS_PREFIX, key_part(installation), key_part(kit)])
    return GraphTablesConfig(root=lake.tables_root(path))


def make_run_id(
    installation: str, kit: str, run_at: datetime, taken: Iterable[str] = ()
) -> str:
    """A run's id: its start in UTC, then a hash of where it ran.

    Sorts by start. The same installation, kit and start give the same id,
    unless it is *taken*: a run that starts at the same instant as one the
    index holds gets the next free one.
    """
    at = run_at.astimezone(UTC)
    held = set(taken)
    attempt = 0
    while True:
        seed = f"{installation}|{kit}|{at.isoformat()}|{attempt}".encode()
        found = f"{at.strftime(ID_FORMAT)}-{hashlib.sha256(seed).hexdigest()[:8]}"
        if found not in held:
            return found
        attempt += 1


def read_id(run_id: str, connector: str) -> str:
    """The id of *connector*'s read inside run *run_id*."""
    return f"{run_id}/{connector}"


def source_record_id(kit: str, resource: str, record_id: str) -> str:
    """The index key of one record."""
    return f"{kit}:{resource}:{record_id}"


def text_resource(resource: str) -> str:
    """The index resource of the texts rendered from *resource*'s records."""
    return f"{resource}/{UNITS}"


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _mark(value: Any) -> str | None:
    return None if value is None else str(value)


def _time(value: Any) -> datetime | None:
    """A stored time, in UTC; ``None`` when unset."""
    if value is None:
        return None
    if not isinstance(value, datetime):
        value = datetime.fromisoformat(str(value))
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _required_time(value: Any) -> datetime:
    found = _time(value)
    if found is None:
        raise ValueError("the index holds an activity or record with no time")
    return found


class IndexRun:
    """One run's writes to the index; see :func:`open_run`."""

    def __init__(self, index: LakeIndex, run_id: str) -> None:
        self.config = index.config
        self.run_id = run_id
        self._index = index
        self._row: dict[str, Any] = {}

    def begin(
        self, started_at: datetime, *, kit_version: str, manifest_key: str | None
    ) -> None:
        """Record the run as open and commit it."""
        self._row = {
            "activity_id": self.run_id,
            "activity_kind": LAND,
            "started_at": _iso(started_at),
            "kit_version": kit_version,
            "manifest_key": manifest_key,
        }
        self._index.activity(self._row)
        self._index.commit()

    def resume(self, run: RunInfo) -> None:
        """Take up *run*, which stopped part way; nothing is written."""
        self._row = {
            "activity_id": run.run_id,
            "activity_kind": LAND,
            "started_at": _iso(run.started_at),
            "kit_version": run.kit_version,
            "manifest_key": run.manifest_key,
        }

    def held(self, kit: str, resource: str, record_id: str) -> tuple[str, str] | None:
        """``(hash, address)`` of the record's version the index holds, if any."""
        return self._index.held(source_record_id(kit, resource, record_id))

    def _step(self, kind: str, name: str, **row: Any) -> dict[str, Any]:
        return {
            "activity_id": read_id(self.run_id, name),
            "activity_kind": kind,
            PART_OF_FIELD: self.run_id,
            **row,
        }

    def read(
        self,
        connector: str,
        records: list[LandedRecord],
        *,
        started_at: datetime,
        ended_at: datetime,
        since: Any,
        high_water: Any,
    ) -> None:
        """Record *connector*'s read, whole, with the records it read; commit it.

        A record whose hash or address the index does not hold yet was
        generated by this read; one it already holds was only read again.
        """
        activity = self._step(
            READ,
            connector,
            started_at=_iso(started_at),
            ended_at=_iso(ended_at),
            connector=connector,
            since=_mark(since),
            high_water=_mark(high_water),
            records=len(records),
        )
        self._index.record(activity, [_record_row(r) for r in records])

    def held_text(self, kit: str, unit: TextUnit) -> str | None:
        """The address of *unit*'s text when the index holds it with the same hash."""
        found = self.held(kit, text_resource(unit.resource), unit.source_record_id)
        if found is None or found[0] != unit.content_hash:
            return None
        return found[1]

    def render(
        self,
        kit: str,
        units: list[TextUnit],
        *,
        started_at: datetime,
        ended_at: datetime,
    ) -> None:
        """Record the rendering of *units*' texts, whole; commit it.

        A text whose hash or address the index does not hold yet was generated
        by this render; one it already holds was only rendered again.
        """
        activity = self._step(
            RENDER,
            RENDER,
            started_at=_iso(started_at),
            ended_at=_iso(ended_at),
            records=len(units),
        )
        rows = []
        for unit in units:
            resource = text_resource(unit.resource)
            rows.append(
                {
                    "source_record_id": source_record_id(
                        kit, resource, unit.source_record_id
                    ),
                    "media_type": unit.media_type,
                    "content_hash": unit.content_hash,
                    "retrieved_at": _iso(unit.retrieved_at),
                    "resource": resource,
                    "record_id": unit.source_record_id,
                    "lake_key": unit.lake_key,
                }
            )
        self._index.record(activity, rows)

    def end(self, ended_at: datetime) -> None:
        """Close the run; the commit happens when :func:`open_run` exits."""
        self._index.activity({**self._row, "ended_at": _iso(ended_at)})


def _record_row(record: LandedRecord) -> dict[str, Any]:
    return {
        "source_record_id": source_record_id(
            record.kit, record.resource, record.record_id
        ),
        "media_type": MEDIA_TYPE,
        "content_hash": record.record_hash,
        "retrieved_at": _iso(record.retrieved_at),
        "resource": record.resource,
        "connector": record.connector,
        "record_id": record.record_id,
        "lake_key": record.lake_key,
    }


@contextmanager
def open_run(config: GraphTablesConfig, run_id: str) -> Generator[IndexRun]:
    """Hold the index store for one run: what it committed is kept if it raises.

    Raises:
        graflo.hq.tables.lock.StoreLockedError: Another run holds the store.
    """
    with open_index(config, index_manifest()) as index:
        yield IndexRun(index, run_id)


def _record_docs(config: GraphTablesConfig) -> list[dict[str, Any]]:
    """The landed records the index holds; a rendered text has no connector."""
    return [doc for doc in entries(config) if doc.get("connector")]


def list_runs(config: GraphTablesConfig) -> list[RunInfo]:
    """Every run the index holds, oldest first."""
    runs = [
        RunInfo(
            run_id=doc["activity_id"],
            started_at=_required_time(doc["started_at"]),
            ended_at=_time(doc.get("ended_at")),
            kit_version=doc.get("kit_version"),
            manifest_key=doc.get("manifest_key"),
        )
        for doc in activities(config)
        if doc.get("activity_kind") == LAND
    ]
    return sorted(runs, key=lambda r: r.run_id)


def list_reads(config: GraphTablesConfig, run_id: str | None = None) -> list[ReadInfo]:
    """The connector reads of run *run_id*, or of every run, in run then connector order."""
    parents = parts(config)
    reads = [
        ReadInfo(
            run_id=parents[doc["activity_id"]],
            connector=doc["connector"],
            started_at=_required_time(doc["started_at"]),
            ended_at=_time(doc.get("ended_at")),
            since=doc.get("since"),
            high_water=doc.get("high_water"),
            records=int(doc.get("records") or 0),
        )
        for doc in activities(config)
        if doc.get("activity_kind") == READ and doc["activity_id"] in parents
    ]
    if run_id is not None:
        reads = [r for r in reads if r.run_id == run_id]
    return sorted(reads, key=lambda r: (r.run_id, r.connector))


def find_run(config: GraphTablesConfig, run_id: str) -> RunInfo:
    """Run *run_id*.

    Raises:
        UnknownRunError: The index has no such run.
    """
    for run in list_runs(config):
        if run.run_id == run_id:
            return run
    raise UnknownRunError(f"the index has no run {run_id!r}")


def since_last(config: GraphTablesConfig) -> dict[str, str]:
    """Per connector, the watermark its newest whole read reached."""
    marks: dict[str, str] = {}
    for read in sorted(list_reads(config), key=lambda r: r.ended_at or r.started_at):
        if read.ended_at is not None and read.high_water is not None:
            marks[read.connector] = read.high_water
    return marks


def landed_records(
    config: GraphTablesConfig,
    *,
    installation: str,
    kit: str,
    runs: Iterable[str] | None = None,
) -> list[LandedRecord]:
    """The current version of every indexed record, or of those *runs* wrote.

    A record's ``run_at`` is the start of the run that wrote its current version.

    Raises:
        UnknownRunError: A run in *runs* is not in the index.
    """
    started = {run.run_id: run.started_at for run in list_runs(config)}
    wanted = None if runs is None else set(runs)
    for run_id in wanted or ():
        if run_id not in started:
            raise UnknownRunError(f"the index has no run {run_id!r}")
    reads = {read_id(r.run_id, r.connector): r.run_id for r in list_reads(config)}
    writers = generated(config)
    found: list[LandedRecord] = []
    for doc in _record_docs(config):
        run_id = reads.get(writers.get(doc["source_record_id"], ""))
        if run_id is None or (wanted is not None and run_id not in wanted):
            continue
        found.append(_landed(doc, installation, kit, started[run_id], written=True))
    return sorted(found, key=lambda r: (r.resource, r.record_id))


def read_records(
    config: GraphTablesConfig, read: ReadInfo, *, installation: str, kit: str
) -> list[LandedRecord]:
    """The records *read* read: its connector's, last read inside its window.

    For a read committed whole and then resumed past: a later read of the same
    connector moves ``retrieved_at`` on, so this holds until the store is read
    by another run.
    """
    if read.ended_at is None:
        return []
    run = find_run(config, read.run_id)
    rid = read_id(read.run_id, read.connector)
    wrote = {key for key, by in generated(config).items() if by == rid}
    found = [
        _landed(
            doc,
            installation,
            kit,
            run.started_at,
            written=doc["source_record_id"] in wrote,
        )
        for doc in _record_docs(config)
        if doc.get("connector") == read.connector
        and read.started_at <= _required_time(doc["retrieved_at"]) <= read.ended_at
    ]
    return sorted(found, key=lambda r: (r.resource, r.record_id))


def _landed(
    doc: Mapping[str, Any],
    installation: str,
    kit: str,
    run_at: datetime,
    *,
    written: bool,
) -> LandedRecord:
    return LandedRecord(
        installation=installation,
        kit=kit,
        resource=doc["resource"],
        connector=doc["connector"],
        record_id=doc["record_id"],
        lake_key=doc["lake_key"],
        record_hash=doc["content_hash"],
        retrieved_at=_required_time(doc["retrieved_at"]),
        run_at=run_at,
        written=written,
    )
