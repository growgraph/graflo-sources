"""Emulator world -> lander (core APIDataSource) -> lake -> SourceRecord records -> episodes."""

from __future__ import annotations

import json
import time

import pytest
import requests
from graflo.lake import MemoryLake
from graflo.lake.text import TextIntegrityError

from graflo_sources.emulator.state import Faults
from graflo_sources.emulator.testing import LiveEmulator
from graflo_sources.episodes import build_episodes
from graflo_sources.kit import Kit
from graflo_sources.lander import ApiConnection, LandResult, land
from graflo_sources.records import build_source_records

from .conftest import INSTALLATION


def _land(
    kit: Kit, live: LiveEmulator, lake: MemoryLake, token: str, **kwargs
) -> LandResult:
    return land(
        kit,
        ApiConnection(base_url=live.base_url, token=token),
        lake,
        installation=INSTALLATION,
        clock=live.emulator.now,
        **kwargs,
    )


def _message_ids(result: LandResult) -> set[str]:
    return {r.record_id for r in result.records if r.resource == "messages"}


def test_a_pull_lands_every_record_once_in_segments_of_its_run(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    result = _land(example_kit, live_emulator, lake, "emu-ada")

    by_resource = {
        r: [x for x in result.records if x.resource == r]
        for r in ("people", "containers", "messages")
    }
    assert len(by_resource["people"]) == 4
    assert len(by_resource["containers"]) == 3
    assert _message_ids(result) == {
        f"C20{c}:M{i}" for c, i in [(0, 1), (0, 2), (0, 3), (1, 4), (1, 5), (2, 6)]
    }
    assert result.written == len(result.records)
    # one segment per connector, under the run
    assert len(lake.objects) == 3
    assert all(f"/{result.run_id}/" in key for key in lake.objects)
    first = by_resource["messages"][0]
    assert json.loads(lake.get(first.lake_key))["id"] == "M1"
    assert first.retrieved_at == live_emulator.emulator.now()
    assert result.high_water == {"example_messages": "2026-03-02T08:40:00.000000Z"}


def test_a_watermarked_re_pull_lands_nothing_new(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    first = _land(example_kit, live_emulator, lake, "emu-ada")
    again = _land(
        example_kit,
        live_emulator,
        lake,
        "emu-ada",
        since=first.high_water,
        resources=["messages"],
    )
    assert again.records == []
    assert again.high_water == {}


def test_an_unwatermarked_re_pull_writes_no_new_keys(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    _land(example_kit, live_emulator, lake, "emu-ada")
    keys = set(lake.objects)
    again = _land(example_kit, live_emulator, lake, "emu-ada")
    assert again.written == 0
    assert set(lake.objects) == keys


def test_time_passing_lands_new_and_edited_messages_only(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    first = _land(example_kit, live_emulator, lake, "emu-ada")
    live_emulator.emulator.advance(3600)
    later = _land(
        example_kit,
        live_emulator,
        lake,
        "emu-ada",
        since=first.high_water,
        resources=["messages"],
    )
    assert _message_ids(later) == {"C202:M6", "C200:M7", "C201:M8"}
    assert all(r.written for r in later.records)
    (before,) = [r for r in first.records if r.record_id == "C202:M6"]
    (after,) = [r for r in later.records if r.record_id == "C202:M6"]
    # the edit lands in the later run's segment; the original stays readable
    assert before.lake_key != after.lake_key
    assert lake.get(before.lake_key) != lake.get(after.lake_key)
    assert later.high_water["example_messages"] == "2026-03-02T09:45:00.000000Z"


def test_a_write_is_landed_past_the_watermark(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    first = _land(example_kit, live_emulator, lake, "emu-ada")
    response = requests.post(
        f"{live_emulator.base_url}/generic/v1/messages",
        json={
            "container": "C200",
            "text": "Dock 4 checked again, all good.",
            "thread": "M1",
        },
        headers={"Authorization": "Bearer emu-ada"},
        timeout=5,
    )
    assert response.status_code == 201
    later = _land(
        example_kit,
        live_emulator,
        lake,
        "emu-ada",
        since=first.high_water,
        resources=["messages"],
    )
    assert _message_ids(later) == {"C200:W1"}


def test_each_token_lands_only_what_its_person_may_read(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    ada = _land(example_kit, live_emulator, MemoryLake(), "emu-ada")
    bruno = _land(example_kit, live_emulator, MemoryLake(), "emu-bruno")
    assert {i for i in _message_ids(ada) if i.startswith("C201:")} == {
        "C201:M4",
        "C201:M5",
    }
    assert not any(i.startswith("C201:") for i in _message_ids(bruno))
    bruno_containers = {
        r.record_id for r in bruno.records if r.resource == "containers"
    }
    assert bruno_containers == {"C200", "C202"}


def test_source_records_point_into_the_lake_and_carry_container_and_thread(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    landed = _land(example_kit, live_emulator, lake, "emu-ada")
    result = build_source_records(
        landed.records,
        example_kit.texts,
        lake,
        base_url="https://chat.example",
        run_id="run-1",
    )
    assert result.skipped == []
    records = {r.source_record_id: r for r in result.records}
    assert set(records) == {
        "example:C200:M1",
        "example:C200:M2",
        "example:C200:M3",
        "example:C201:M4",
        "example:C201:M5",
        "example:C202:M6",
    }
    m2 = records["example:C200:M2"]
    assert m2.thread_id == "example:C200:M1"
    assert records["example:C200:M1"].thread_id == "example:C200:M1"
    assert m2.author_id == "U101" and m2.role == "author"
    assert m2.container == {"container_id": "C200"}
    assert m2.lake_pointer == "/text"
    assert m2.media_type == "text/plain"
    assert m2.content_hash.startswith("sha256:")
    assert m2.source_uri == "https://chat.example/generic/v1/messages?container=C200#M2"
    assert m2.metadata["container"] == "C200"


def test_source_records_land_through_the_kit_push_resource(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    landed = _land(example_kit, live_emulator, lake, "emu-ada")
    record = build_source_records(
        landed.records, example_kit.texts, lake, run_id="run-1"
    ).records[0]
    resource = (
        example_kit.manifest()
        .require_ingestion_model()
        .fetch_resource("source_records")
    )
    entities = resource.cast_document(record.model_dump(mode="json")).entities
    (source,) = entities["SourceRecord"]
    assert source["source_record_id"] == record.source_record_id
    assert "text" not in source
    edges = entities[("SourceRecord", "Agent", "wasAttributedTo")]
    assert edges[0][2] == {"role": "author"}


def test_episodes_carry_the_threads_earlier_units_as_context(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    landed = _land(example_kit, live_emulator, lake, "emu-ada")
    records = build_source_records(
        landed.records, example_kit.texts, lake, run_id="run-1"
    ).records
    episodes = {e.source_id: e for e in build_episodes(records, lake, context_window=1)}
    m3 = episodes["example:C200:M3"]
    assert m3.text == "Swapped the unit, logged under OPS-115."
    assert [c.source_id for c in m3.context] == ["example:C200:M2"]
    assert episodes["example:C200:M1"].context == []
    assert m3.reference_time == "2026-03-02T08:20:00.000000Z"
    assert m3.metadata["author_id"] == "U102"
    assert m3.metadata["container.container_id"] == "C200"
    wide = {e.source_id: e for e in build_episodes(records, lake, context_window=5)}
    assert [c.source_id for c in wide["example:C200:M3"].context] == [
        "example:C200:M1",
        "example:C200:M2",
    ]
    assert all(e.context == [] for e in build_episodes(records, lake))


def test_an_edited_unit_is_cast_from_its_latest_version(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    first = _land(example_kit, live_emulator, lake, "emu-ada")
    live_emulator.emulator.advance(1200)  # past the edit of M6, before M7
    later = _land(
        example_kit,
        live_emulator,
        lake,
        "emu-ada",
        since=first.high_water,
        resources=["messages"],
    )
    records = build_source_records(
        [*first.records, *later.records], example_kit.texts, lake, run_id="run-1"
    ).records
    # one record per unit: the version read last
    assert len([r for r in records if r.source_record_id == "example:C202:M6"]) == 1
    (m6,) = [
        e for e in build_episodes(records, lake) if e.source_id == "example:C202:M6"
    ]
    assert "brakes" in m6.text


def test_a_text_that_no_longer_matches_its_hash_is_refused(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    landed = _land(example_kit, live_emulator, lake, "emu-ada")
    records = build_source_records(
        landed.records, example_kit.texts, lake, run_id="run-1"
    ).records
    data = json.loads(lake.get(records[0].lake_key))
    data["text"] = "something else"
    (address,) = lake.put_batch("lake/tampered", [json.dumps(data).encode()])
    tampered = records[0].model_copy(update={"lake_key": address})
    with pytest.raises(TextIntegrityError):
        build_episodes([tampered], lake)


def test_a_429_with_retry_after_is_waited_out_by_core_retries(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    live_emulator.emulator.set_faults(
        Faults(rate_limit_count=1, rate_limit_tier="read", retry_after_s=1)
    )
    started = time.monotonic()
    result = _land(
        example_kit, live_emulator, MemoryLake(), "emu-ada", resources=["people"]
    )
    assert time.monotonic() - started >= 1
    assert len(result.records) == 4
    assert live_emulator.emulator.faults.rate_limit_count == 0


def test_a_fault_outlasting_core_retries_fails_the_pull(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    live_emulator.emulator.set_faults(Faults(error_count=10, error_status=500))
    with pytest.raises(requests.RequestException):
        _land(example_kit, live_emulator, MemoryLake(), "emu-ada", resources=["people"])


def test_a_token_without_the_scope_fails_the_pull(
    example_kit: Kit, live_emulator: LiveEmulator
) -> None:
    with pytest.raises(requests.HTTPError) as caught:
        _land(
            example_kit,
            live_emulator,
            MemoryLake(),
            "emu-dara-people-only",
            resources=["messages"],
        )
    assert caught.value.response is not None
    assert caught.value.response.status_code == 403
