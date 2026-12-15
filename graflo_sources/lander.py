"""The lander: read a kit's API connectors through GraFlo and land each raw record once.

Records are read by GraFlo's ``APIDataSource`` -- paging, retries, body
errors, the watermark and one request per parent record are core's -- and
written to the lake as canonical JSON under::

    lake/<installation>/<kit>/<resource>/<record id>/<content hash>.json

A record that has not changed lands on the key it already has, so a re-pull
writes nothing; an edited record lands beside its earlier versions.

Each run is indexed as it goes (:mod:`graflo_sources.index`): what each
connector read, the watermark it reached and the record versions it wrote, cast
into a graph-tables store beside the records. Every record of one run carries
that run's time, ``run_at``, in the index, not in the lake. :func:`landed_document` hands a record to a kit manifest with it as
``seen_at``: kits stamp membership edges and their containers with it, so an
edge a later run no longer lands keeps an older ``seen_at`` than its container.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from graflo.architecture.contract.bindings import APIConnector, Bindings
from graflo.architecture.contract.manifest import GraphManifest
from graflo.connections.provider import InMemoryConnectionProvider
from graflo.connections.sources import ApiAuth, RestApiConnConfig
from graflo.hq.registry_builder import RegistryBuilder
from pydantic import BaseModel, ConfigDict, Field

from .kit import Kit
from .lake import Lake
from .paths import get_path

LAKE_PREFIX = "lake"
HASH_CHARS = 16
#: The field :func:`landed_document` adds: the landing run's time, ISO 8601 UTC.
SEEN_AT = "seen_at"
SEEN_AT_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


class LandError(RuntimeError):
    """A record that cannot be landed."""


class ApiConnection(BaseModel):
    """Where and as whom the lander reads.

    Attributes:
        base_url: The provider's API root.
        token: Bearer token; ``None`` sends no credential.
    """

    model_config = ConfigDict(extra="forbid")

    base_url: str
    token: str | None = None

    def provider_config(self) -> RestApiConnConfig:
        """This connection as GraFlo's runtime config."""
        auth = ApiAuth(auth_type="bearer", token=self.token) if self.token else None
        return RestApiConnConfig(base_url=self.base_url, auth=auth)


class LandedRecord(BaseModel):
    """One raw record in the lake.

    Attributes:
        installation: The provider installation it was read from.
        kit: The kit that read it.
        resource: The resource its connector is bound to.
        connector: The connector that read it.
        record_id: Its id under the kit's ``records`` naming.
        lake_key: Where it is in the lake.
        record_hash: SHA-256 of the landed bytes.
        retrieved_at: When it was read.
        run_at: When the run that read it started; the same for every record
            of one run.
        written: Whether this run wrote the key; ``False`` when it was already there.
        record: The record itself; not serialized.
    """

    model_config = ConfigDict(extra="forbid")

    installation: str
    kit: str
    resource: str
    connector: str
    record_id: str
    lake_key: str
    record_hash: str
    retrieved_at: datetime
    run_at: datetime
    written: bool
    record: dict[str, Any] | None = Field(default=None, exclude=True)


class LandResult(BaseModel):
    """What one run landed.

    Attributes:
        run_id: The run's id in the index.
        run_at: When the run started.
        records: Every record read, in read order.
        high_water: Per connector name, the watermark to resume from; only
            connectors with a watermark that yielded a row appear.
    """

    model_config = ConfigDict(extra="forbid")

    run_id: str
    run_at: datetime
    records: list[LandedRecord] = Field(default_factory=list)
    high_water: dict[str, Any] = Field(default_factory=dict)

    @property
    def written(self) -> int:
        """How many keys this run wrote."""
        return sum(1 for r in self.records if r.written)


def canonical_bytes(record: Mapping[str, Any]) -> bytes:
    """The bytes a record is landed as: sorted keys, compact separators, UTF-8."""
    return json.dumps(
        record, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def key_part(value: str) -> str:
    """*value* as one lake key segment, percent-encoded."""
    return quote(value, safe=":@-._~")


def record_id(record: Mapping[str, Any], fields: Iterable[str]) -> str:
    """Join the values of *fields* in *record* with ``:``.

    Raises:
        LandError: A field is missing.
    """
    parts: list[str] = []
    for field in fields:
        value = get_path(record, field)
        if value is None or isinstance(value, (dict, list)):
            raise LandError(f"record has no scalar {field!r} to name it by")
        parts.append(str(value))
    return ":".join(parts)


def lake_key(installation: str, kit: str, resource: str, rid: str, digest: str) -> str:
    """The lake key of one version of a record."""
    return "/".join(
        [
            LAKE_PREFIX,
            key_part(installation),
            key_part(kit),
            key_part(resource),
            key_part(rid),
            f"{digest[:HASH_CHARS]}.json",
        ]
    )


def api_connectors(
    kit: Kit, manifest_key: str | None = None
) -> list[tuple[str, APIConnector, str | None]]:
    """``(resource, connector, conn_proxy)`` for every API connector of a kit manifest."""
    return _api_connectors(kit.manifest(manifest_key))


def _api_connectors(
    manifest: GraphManifest,
) -> list[tuple[str, APIConnector, str | None]]:
    bindings = manifest.require_bindings()
    found: list[tuple[str, APIConnector, str | None]] = []
    for resource in manifest.require_ingestion_model().resources:
        for connector in bindings.get_connectors_for_resource(resource.name):
            if isinstance(connector, APIConnector):
                proxy = bindings.get_conn_proxy_for_connector(connector)
                found.append((resource.name, connector, proxy))
    return found


def _provider(
    bindings: Bindings,
    connectors: list[tuple[str, APIConnector, str | None]],
    connection: ApiConnection,
) -> InMemoryConnectionProvider:
    """One connection answering every proxy.

    A connector with neither a proxy nor a parent is given its own name as its
    proxy in *bindings*; a child without a proxy reads through its parent's.
    """
    labels = {proxy for _, _, proxy in connectors if proxy is not None}
    for _, connector, proxy in connectors:
        if proxy is None and connector.parent is None:
            label = connector.name or connector.hash
            bindings.bind_connector_to_conn_proxy(connector, label)
            labels.add(label)
    config = connection.provider_config()
    return InMemoryConnectionProvider(dict.fromkeys(labels, config))


def land(
    kit: Kit,
    connection: ApiConnection,
    lake: Lake,
    *,
    installation: str,
    since: Mapping[str, Any] | None = None,
    resources: Iterable[str] | None = None,
    manifest_key: str | None = None,
    clock: Callable[[], datetime] | None = None,
    resume: str | None = None,
) -> LandResult:
    """Read every API connector of a kit manifest, land each record once, index the run.

    Args:
        kit: The kit.
        connection: The provider's base URL and token; it answers every
            ``conn_proxy`` the manifest names.
        lake: Where records land.
        installation: The provider installation (tenant, site) read from.
        since: Per connector name, the stored watermark to resume from.
        resources: Only these resources; all by default.
        manifest_key: The kit manifest; its first by default.
        clock: Source of ``retrieved_at``; UTC now by default.
        resume: A run that stopped part way: its id. The connectors it read
            whole are not read again; their records come from the index.

    The run holds the index store until it ends; it commits once at the
    start, once per connector read whole, and once at the end. An error
    leaves the committed part and names the run to resume in a note.

    A connector with a ``parent`` makes one request per parent record, and its
    rows carry the parent's fields. Its watermark applies to its own requests
    only: the parent is read whole, so a child resuming from its mark still
    asks every parent record.

    Returns:
        The landed records and, per watermarked connector that yielded a row,
        the later of *since* and the largest value read.

    Raises:
        LandError: A record lacks its id fields, or *resume* names a run
            that ended or ran another kit manifest.
        UnknownRunError: The index has no run *resume*.
        LakeConflictError: A key already holds different bytes.
        APIBodyError: A body reported a failure (``ok: false``).
        requests.RequestException: A page failed after core's retries.
    """
    from .index import (
        RunInfo,
        find_run,
        index_config,
        list_reads,
        list_runs,
        make_run_id,
        open_run,
    )
    from .index import read_records as indexed_reads

    now = clock or (lambda: datetime.now(UTC))
    wanted = set(resources) if resources is not None else None
    since = dict(since or {})
    config = index_config(lake, installation, kit.name)
    done = {}
    run: RunInfo | None = None
    if resume is None:
        run_at = now()
        taken = (run.run_id for run in list_runs(config))
        run_id = make_run_id(installation, kit.name, run_at, taken)
    else:
        run = find_run(config, resume)
        if run.ended_at is not None:
            raise LandError(f"run {resume!r} ended; there is nothing to resume")
        if run.manifest_key != manifest_key:
            raise LandError(
                f"run {resume!r} read manifest {run.manifest_key!r}, "
                f"not {manifest_key!r}"
            )
        run_at, run_id = run.started_at, run.run_id
        done = {r.connector: r for r in list_reads(config, run_id) if r.ended_at}
    result = LandResult(run_id=run_id, run_at=run_at)
    manifest = kit.manifest(manifest_key)
    bindings = manifest.require_bindings()
    connectors = _api_connectors(manifest)
    provider = _provider(bindings, connectors, connection)
    try:
        with open_run(config, run_id) as index:
            if run is None:
                index.begin(
                    run_at, kit_version=kit.pack.version, manifest_key=manifest_key
                )
            else:
                index.resume(run)
            for resource, connector, _ in connectors:
                if wanted is not None and resource not in wanted:
                    continue
                name = connector.name or connector.hash
                read = done.get(name)
                if read is not None:
                    result.records.extend(
                        indexed_reads(
                            config, read, installation=installation, kit=kit.name
                        )
                    )
                    if read.high_water is not None:
                        result.high_water[name] = read.high_water
                    continue
                started_at = now()
                source = RegistryBuilder.api_source(connector, bindings, provider)
                if connector.watermark is not None and since.get(name) is not None:
                    params = {
                        **source.config.params,
                        **connector.watermark.render(since[name]),
                    }
                    source = source.model_copy(
                        update={
                            "config": source.config.model_copy(
                                update={"params": params}
                            )
                        }
                    )
                naming = kit.texts.record_spec(resource).id
                landed = [
                    _land_one(
                        lake,
                        kit,
                        installation,
                        resource,
                        name,
                        naming,
                        row,
                        now(),
                        run_at,
                    )
                    for batch in source.iter_batches()
                    for row in batch
                ]
                mark = _newer(since.get(name), source.high_water)
                if source.high_water is not None and mark is not None:
                    result.high_water[name] = mark
                index.read(
                    name,
                    landed,
                    started_at=started_at,
                    ended_at=now(),
                    since=since.get(name),
                    high_water=mark if connector.watermark is not None else None,
                )
                result.records.extend(landed)
            index.end(now())
    except Exception as exc:
        exc.add_note(f"landing run {run_id!r} can be resumed")
        raise
    return result


def _as_number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _newer(old: Any, new: Any) -> Any:
    """The later of two watermarks, compared as core compares them.

    A mark never moves back: a run can yield rows older than the mark it
    resumed from (a thread's parent, read again with its replies).
    """
    if old is None or new is None:
        return new if old is None else old
    a, b = _as_number(new), _as_number(old)
    later = a > b if a is not None and b is not None else str(new) > str(old)
    return new if later else old


def _land_one(
    lake: Lake,
    kit: Kit,
    installation: str,
    resource: str,
    connector: str,
    naming: list[str],
    row: dict[str, Any],
    retrieved_at: datetime,
    run_at: datetime,
) -> LandedRecord:
    data = canonical_bytes(row)
    digest = hashlib.sha256(data).hexdigest()
    rid = record_id(row, naming)
    key = lake_key(installation, kit.name, resource, rid, digest)
    existed = lake.exists(key)
    lake.put(key, data)
    return LandedRecord(
        installation=installation,
        kit=kit.name,
        resource=resource,
        connector=connector,
        record_id=rid,
        lake_key=key,
        record_hash=digest,
        retrieved_at=retrieved_at,
        run_at=run_at,
        written=not existed,
        record=row,
    )


def read_record(lake: Lake, landed: LandedRecord) -> dict[str, Any]:
    """The landed record, read back from the lake."""
    return json.loads(lake.get(landed.lake_key))


def seen_at(landed: LandedRecord) -> str:
    """The landing run's time, as kits stamp it: ISO 8601 UTC with microseconds."""
    return landed.run_at.astimezone(UTC).strftime(SEEN_AT_FORMAT)


def landed_document(lake: Lake, landed: LandedRecord) -> dict[str, Any]:
    """The landed record as a kit manifest casts it: read from the lake, plus
    ``seen_at``, its landing run's time.

    Raises:
        LandError: The record already has a ``seen_at`` field.
    """
    record = read_record(lake, landed)
    if SEEN_AT in record:
        raise LandError(f"record {landed.record_id!r} already has a {SEEN_AT!r} field")
    return {**record, SEEN_AT: seen_at(landed)}
