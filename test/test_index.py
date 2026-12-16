"""The lake index: each run, its reads and the record versions they wrote, as a graph."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from graflo.architecture.evolution.aspects.provenance import plan_provenance
from graflo.lake import FileLake, MemoryLake
from graflo.lake.index import index_manifest as base_index_manifest

from graflo_sources import lander
from graflo_sources.emulator.testing import LiveEmulator
from graflo_sources.index import (
    UnknownRunError,
    index_config,
    index_manifest,
    landed_records,
    list_reads,
    list_runs,
    make_run_id,
    since_last,
)
from graflo_sources.kit import Kit
from graflo_sources.lander import ApiConnection, LandError, LandResult, land

from .conftest import INSTALLATION


def _land(kit: Kit, live: LiveEmulator, lake: Any, **kwargs: Any) -> LandResult:
    return land(
        kit,
        ApiConnection(base_url=live.base_url, token="emu-ada"),
        lake,
        installation=INSTALLATION,
        clock=live.emulator.now,
        **kwargs,
    )


def test_the_index_columns_leave_the_provenance_vocabulary_as_it_is() -> None:
    assert plan_provenance(index_manifest()) == plan_provenance(base_index_manifest())


def test_a_run_is_indexed_with_a_read_per_connector(
    example_kit: Kit, live_emulator: LiveEmulator, tmp_path: Path
) -> None:
    lake = FileLake(tmp_path)
    result = _land(example_kit, live_emulator, lake)
    config = index_config(lake, INSTALLATION, "example")

    (run,) = list_runs(config)
    assert run.run_id == result.run_id
    assert run.started_at == result.run_at and run.ended_at is not None
    assert run.kit_version == example_kit.pack.version
    reads = {r.connector: r for r in list_reads(config, run.run_id)}
    assert sorted(reads) == ["example_containers", "example_messages", "example_people"]
    assert reads["example_messages"].high_water == result.high_water["example_messages"]
    assert sum(r.records for r in reads.values()) == len(result.records)
    indexed = landed_records(config, installation=INSTALLATION, kit="example")
    assert {(r.resource, r.record_id, r.lake_key) for r in indexed} == {
        (r.resource, r.record_id, r.lake_key) for r in result.records
    }
    assert isinstance(config.root, Path)
    assert config.root.is_relative_to(tmp_path / "runs")


def test_a_record_read_again_unchanged_keeps_the_run_that_wrote_it(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    first = _land(example_kit, live_emulator, lake)
    live_emulator.emulator.advance(3600)
    later = _land(example_kit, live_emulator, lake)
    config = index_config(lake, INSTALLATION, "example")

    assert later.run_id != first.run_id
    rewritten = {
        r.record_id
        for r in landed_records(
            config, installation=INSTALLATION, kit="example", runs=[later.run_id]
        )
    }
    # Only the records that changed or are new: the edited and the new messages.
    assert rewritten == {"C202:M6", "C200:M7", "C201:M8"}
    kept = landed_records(
        config, installation=INSTALLATION, kit="example", runs=[first.run_id]
    )
    assert kept and all(r.run_at == first.run_at for r in kept)
    assert "C202:M6" not in {r.record_id for r in kept}
    with pytest.raises(UnknownRunError):
        landed_records(config, installation=INSTALLATION, kit="example", runs=["x"])


def test_since_last_is_each_connectors_newest_whole_read(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    first = _land(example_kit, live_emulator, lake)
    config = index_config(lake, INSTALLATION, "example")
    assert since_last(config) == first.high_water

    # Nothing newer: the read resumes from the mark and holds it.
    again = _land(example_kit, live_emulator, lake, since=since_last(config))
    assert again.high_water == {}
    assert since_last(config) == first.high_water


def _failing_on(*resources: str) -> Callable[..., Any]:
    land_connector = lander._land_connector

    def fail(*args: Any) -> Any:
        resource = args[5]
        if resource in resources:
            raise RuntimeError(f"the provider went away reading {resource}")
        return land_connector(*args)

    return fail


def test_a_stopped_run_resumes_past_the_connectors_it_read_whole(
    example_kit: Kit,
    live_emulator: LiveEmulator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lake = MemoryLake()
    config = index_config(lake, INSTALLATION, "example")
    whole = _land(example_kit, live_emulator, MemoryLake())
    monkeypatch.setattr(lander, "_land_connector", _failing_on("messages"))
    with pytest.raises(RuntimeError, match="went away") as stopped:
        _land(example_kit, live_emulator, lake)
    (run,) = list_runs(config)
    assert run.ended_at is None
    assert any(run.run_id in note for note in stopped.value.__notes__)
    assert [r.connector for r in list_reads(config, run.run_id)] == [
        "example_containers",
        "example_people",
    ]
    # The resumed run reads only what the stopped one did not read whole.
    monkeypatch.undo()
    monkeypatch.setattr(lander, "_land_connector", _failing_on("people", "containers"))
    resumed = _land(example_kit, live_emulator, lake, resume=run.run_id)
    monkeypatch.undo()

    assert resumed.run_id == run.run_id and resumed.run_at == run.started_at
    assert {(r.resource, r.record_id) for r in resumed.records} == {
        (r.resource, r.record_id) for r in whole.records
    }
    assert resumed.high_water == whole.high_water
    (ended,) = list_runs(config)
    assert ended.ended_at is not None
    with pytest.raises(LandError, match="nothing to resume"):
        _land(example_kit, live_emulator, lake, resume=run.run_id)
    with pytest.raises(UnknownRunError):
        _land(example_kit, live_emulator, lake, resume="nope")


def test_two_runs_at_one_instant_get_two_ids() -> None:
    at = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
    first = make_run_id(INSTALLATION, "example", at)
    assert first.startswith("20260302T080000000000Z-")
    assert make_run_id(INSTALLATION, "example", at) == first
    assert make_run_id(INSTALLATION, "example", at, [first]) not in {first}
