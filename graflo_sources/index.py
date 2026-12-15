"""The lake index: what each landing run read and wrote, as a graflo graph.

The index of one installation and kit is a graph-tables store at
``runs/<installation>/<kit>`` beside the lake's records
(:meth:`~graflo_sources.lake.Lake.tables_root`). Its manifest,
``index.manifest.yaml``, casts it in the provenance aspect's types:

- an ``Activity`` of kind ``land`` is one run, keyed by its run id;
- an ``Activity`` of kind ``read`` is one connector's read inside a run,
  keyed ``<run id>/<connector>``, ``isPartOf`` the run, with the watermark it
  resumed from and the one it reached;
- a ``SourceRecord``, keyed ``<kit>:<resource>:<record id>``, is one landed
  record: its current version's lake key and hash, and when it was last read.
  ``wasGeneratedBy`` names the read that wrote that version; a read that finds
  the record unchanged moves only ``retrieved_at``.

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
from functools import cache
from importlib.resources import files
from typing import Any

import yaml
from graflo.architecture.contract.manifest import GraphManifest
from graflo.connections.graph_tables import GraphTablesConfig
from pydantic import BaseModel, ConfigDict

from .lake import Lake
from .lander import LandedRecord, key_part

RUNS_PREFIX = "runs"
LAND = "land"
READ = "read"
MEDIA_TYPE = "application/json"
ACTIVITY = "Activity"
SOURCE_RECORD = "SourceRecord"
GENERATED_BY = "wasGeneratedBy"
PART_OF = "isPartOf"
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


@cache
def _manifest_config() -> dict[str, Any]:
    text = files("graflo_sources").joinpath("index.manifest.yaml").read_text("utf-8")
    return yaml.safe_load(text)


def index_manifest() -> GraphManifest:
    """The index's manifest, ready to cast with."""
    manifest = GraphManifest.from_config(_manifest_config())
    manifest.finish_init()
    return manifest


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

    def __init__(
        self,
        config: GraphTablesConfig,
        db: Any,
        run_id: str,
        held: dict[str, str | None],
    ) -> None:
        self.config = config
        self.run_id = run_id
        self._db = db
        self._row: dict[str, Any] = {}
        #: Per record, the hash of the version the index holds.
        self._held = held
        self._manifest = index_manifest()

    def _cast(self, **rows: list[dict[str, Any]]) -> None:
        """Cast *rows*, per push resource of the index manifest, in one ingestion."""
        pushed = {name: found for name, found in rows.items() if found}
        if not pushed:
            return
        from graflo import GraphEngine, IngestionParams
        from graflo.hq.registry_builder import RegistryBuilder

        manifest = self._manifest
        params = IngestionParams(resources=sorted(pushed))
        registry = RegistryBuilder(
            manifest.require_schema(), manifest.require_ingestion_model()
        ).build(manifest.require_bindings(), params, pushed=pushed)
        GraphEngine().ingest(
            manifest=manifest,
            target_db_config=self.config,
            ingestion_params=params,
            data_source_registry=registry,
        )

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
        self._cast(activities=[self._row])
        self._db.checkpoint_run()

    def resume(self, run: RunInfo) -> None:
        """Take up *run*, which stopped part way; nothing is written."""
        self._row = {
            "activity_id": run.run_id,
            "activity_kind": LAND,
            "started_at": _iso(run.started_at),
            "kit_version": run.kit_version,
            "manifest_key": run.manifest_key,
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

        A record whose hash the index does not hold yet was generated by this
        read; one it already holds was only read again.
        """
        rid = read_id(self.run_id, connector)
        activity = {
            "activity_id": rid,
            "activity_kind": READ,
            "run_id": self.run_id,
            "started_at": _iso(started_at),
            "ended_at": _iso(ended_at),
            "connector": connector,
            "since": _mark(since),
            "high_water": _mark(high_water),
            "records": len(records),
        }
        rows = []
        for record in records:
            row = _record_row(record)
            if self._held.get(row["source_record_id"]) != record.record_hash:
                row["generated_by"] = rid
            rows.append(row)
        self._cast(activities=[activity], records=rows)
        self._db.checkpoint_run()
        for row in rows:
            self._held[row["source_record_id"]] = row["content_hash"]

    def end(self, ended_at: datetime) -> None:
        """Close the run; the commit happens when :func:`open_run` exits."""
        self._cast(activities=[{**self._row, "ended_at": _iso(ended_at)}])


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
    from graflo.db.manager import write_run

    held = {
        doc["source_record_id"]: doc.get("content_hash")
        for doc in _docs(config, SOURCE_RECORD)
    }
    with write_run(config, index_manifest().require_schema()) as db:
        yield IndexRun(config, db, run_id, held)


def _docs(config: GraphTablesConfig, name: str) -> list[dict[str, Any]]:
    from graflo.db.manager import ConnectionManager

    with ConnectionManager(connection_config=config) as db:
        return db.fetch_all_docs(name)


def _edges(
    config: GraphTablesConfig, source: str, target: str, relation: str
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """``(source key, target key)`` per edge: each side's identity fields only."""
    from graflo.db.manager import ConnectionManager

    with ConnectionManager(connection_config=config) as db:
        return [(s, t) for s, t, _ in db.fetch_all_edges(source, target, relation)]


def _generated(config: GraphTablesConfig) -> dict[str, str]:
    """Per record, the read that wrote its current version."""
    return {
        record["source_record_id"]: activity["activity_id"]
        for record, activity in _edges(config, SOURCE_RECORD, ACTIVITY, GENERATED_BY)
    }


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
        for doc in _docs(config, ACTIVITY)
        if doc.get("activity_kind") == LAND
    ]
    return sorted(runs, key=lambda r: r.run_id)


def list_reads(config: GraphTablesConfig, run_id: str | None = None) -> list[ReadInfo]:
    """The connector reads of run *run_id*, or of every run, in run then connector order."""
    parents = {
        child["activity_id"]: run["activity_id"]
        for child, run in _edges(config, ACTIVITY, ACTIVITY, PART_OF)
    }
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
        for doc in _docs(config, ACTIVITY)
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
    generated = _generated(config)
    found: list[LandedRecord] = []
    for doc in _docs(config, SOURCE_RECORD):
        run_id = reads.get(generated.get(doc["source_record_id"], ""))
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
    generated = {key for key, by in _generated(config).items() if by == rid}
    found = [
        _landed(
            doc,
            installation,
            kit,
            run.started_at,
            written=doc["source_record_id"] in generated,
        )
        for doc in _docs(config, SOURCE_RECORD)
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
