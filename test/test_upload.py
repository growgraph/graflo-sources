"""An uploaded document: landed once, a run in the index, sections cast through the kit."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from graflo import GraphEngine, IngestionParams
from graflo.connections.graph_tables import GraphTablesConfig
from graflo.db.manager import ConnectionManager
from graflo.hq.registry_builder import RegistryBuilder
from graflo.lake import MemoryLake

from graflo_sources.index import index_config, landed_records, list_reads, list_runs
from graflo_sources.kit import check_kit, kits_root, load_kit
from graflo_sources.upload import DOCUMENT_KIT, UPLOAD_INSTALLATION, land_document

MANUAL = """---
edition: 2026-10-12
---
# Installation

Mount the scanner on the dock rail.

# Faults

E-31 means the belt sensor is dirty.
"""

AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


def _index(lake: MemoryLake) -> GraphTablesConfig:
    return index_config(lake, UPLOAD_INSTALLATION, DOCUMENT_KIT)


def test_an_upload_lands_the_file_and_one_record_per_section() -> None:
    lake = MemoryLake()
    landing = land_document(lake, "manual", MANUAL, clock=lambda: AT)

    assert landing.new
    assert [r.source_record_id for r in landing.records] == [
        "doc:manual#installation",
        "doc:manual#faults",
    ]
    first = landing.records[0]
    # the file in a segment of the upload's run, the sections in the units folder
    assert sorted(key.split("/")[-2] for key in lake.objects) == [
        landing.run_id,
        "units",
    ]
    assert (
        lake.get(first.lake_key).decode()
        == "Installation\n\nMount the scanner on the dock rail."
    )
    assert first.written_at == "2026-10-12T00:00:00.000000Z"
    assert (first.thread_id, first.section_index, first.retrieved_at) == (
        "manual",
        0,
        AT,
    )
    assert [e.source_id for e in landing.episodes] == [
        r.source_record_id for r in landing.records
    ]
    assert landing.episodes[1].metadata["container.document"] == "manual"


def test_an_upload_is_a_run_in_the_index_and_its_file_the_landed_record() -> None:
    lake = MemoryLake()
    first = land_document(lake, "manual", MANUAL, clock=lambda: AT)
    again = land_document(lake, "manual", MANUAL, clock=lambda: AT)

    assert not again.new and again.run_id != first.run_id
    # Neither the file nor an unchanged section is written again.
    assert len(lake.objects) == 2
    assert [r.lake_key for r in again.records] == [r.lake_key for r in first.records]
    runs = list_runs(_index(lake))
    assert [r.run_id for r in runs] == sorted([first.run_id, again.run_id])
    assert all(r.ended_at is not None for r in runs)
    assert runs[0].kit_version == load_kit(kits_root() / "document").pack.version
    (read,) = list_reads(_index(lake), first.run_id)
    assert (read.connector, read.records) == ("upload", 1)
    (file,) = landed_records(
        _index(lake), installation=UPLOAD_INSTALLATION, kit=DOCUMENT_KIT
    )
    assert (file.resource, file.record_id) == ("document", "manual")
    assert lake.get(file.lake_key) == MANUAL.encode()
    # The same file again wrote no version.
    assert (
        landed_records(
            _index(lake),
            installation=UPLOAD_INSTALLATION,
            kit=DOCUMENT_KIT,
            runs=[again.run_id],
        )
        == []
    )


def test_the_document_kit_is_acceptable() -> None:
    assert check_kit(load_kit(kits_root() / "document")) == []


def test_the_kits_push_resource_casts_the_sections(tmp_path: Path) -> None:
    landing = land_document(MemoryLake(), "manual", MANUAL, clock=lambda: AT)
    manifest = load_kit(kits_root() / "document").manifest()
    rows = [record.model_dump(mode="json") for record in landing.records]
    params = IngestionParams(resources=["source_records"])
    registry = RegistryBuilder(
        manifest.require_schema(), manifest.require_ingestion_model()
    ).build(manifest.require_bindings(), params, pushed={"source_records": rows})
    target = GraphTablesConfig(root=tmp_path / "graph")

    GraphEngine().ingest(
        manifest=manifest,
        target_db_config=target,
        ingestion_params=params,
        data_source_registry=registry,
    )

    with ConnectionManager(connection_config=target) as db:
        stored = {d["source_record_id"]: d for d in db.fetch_all_docs("SourceRecord")}
    assert sorted(stored) == ["doc:manual#faults", "doc:manual#installation"]
    faults = stored["doc:manual#faults"]
    assert (faults["section_index"], faults["thread_id"]) == (1, "manual")
    assert faults["lake_key"] == landing.records[1].lake_key
