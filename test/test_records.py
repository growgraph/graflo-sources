"""SourceRecord records from landed records: zones, list paths, skips."""

from __future__ import annotations

import copy
import hashlib
from datetime import UTC, datetime
from typing import Any

import pytest

from graflo_sources.lake import MemoryLake
from graflo_sources.lander import LandedRecord, canonical_bytes, lake_key
from graflo_sources.paths import resolve_pointer
from graflo_sources.records import (
    base_zone_key,
    build_source_records,
    composite_zone_key,
    text_hash,
)
from graflo_sources.texts import TextsConfig

AT = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


def reference_zone_id(key: str) -> int:
    """The first 53 bits of SHA-256 over the key: the zone id the library expects from core."""
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big") >> 11


@pytest.mark.parametrize(
    ("key", "zone_id"),
    [
        ("gf-zone/1|slack|T0123ABCD|channel|C024BE91L", 355191336251936),
        ("gf-zone/1|jira|7f3c2a10-acme|project-browse|10001", 2152054361761790),
        ("gf-zone/1|jira|7f3c2a10-acme|security-level|10100", 5191116537116375),
        ("gf-zone/1|and|2152054361761790,5191116537116375", 7396338283029169),
    ],
)
def test_zone_keys_meet_the_published_test_vectors(key: str, zone_id: int) -> None:
    assert reference_zone_id(key) == zone_id


def test_base_and_composite_keys_are_canonical() -> None:
    project = base_zone_key("jira", "7f3c2a10-acme", "project-browse", "10001")
    level = base_zone_key("jira", "7f3c2a10-acme", "security-level", "10100")
    assert project == "gf-zone/1|jira|7f3c2a10-acme|project-browse|10001"
    composite = composite_zone_key([level, project, level], reference_zone_id)
    assert composite == "gf-zone/1|and|2152054361761790,5191116537116375"
    assert reference_zone_id(composite) == 7396338283029169


@pytest.mark.parametrize("bad", ["", "a|b"])
def test_a_zone_key_part_cannot_be_empty_or_carry_the_separator(bad: str) -> None:
    with pytest.raises(ValueError):
        base_zone_key("jira", "site", "project-browse", bad)


TRACKER = TextsConfig.model_validate(
    {
        "provider": "tracker",
        "records": {"issues": {"id": ["key"]}},
        "units": [
            {
                "name": "comment",
                "resource": "issues",
                "path": "fields.comments",
                "text": "body",
                "unit_id": ["key", "id"],
                "written_at": "created",
                "author": "author.id",
                "access_zone": [
                    {"kind": "project-browse", "field": "fields.project.id"},
                    {"kind": "security-level", "field": "fields.security.id"},
                ],
                "thread": ["key"],
            }
        ],
    }
)

ISSUE: dict[str, Any] = {
    "key": "OPS-112",
    "fields": {
        "project": {"id": "10001"},
        "security": {"id": "10100"},
        "comments": [
            {
                "id": "1",
                "body": "First look.",
                "created": "2026-03-02T08:00:00Z",
                "author": {"id": "a1"},
            },
            {
                "id": "2",
                "body": "  ",
                "created": "2026-03-02T08:01:00Z",
                "author": {"id": "a2"},
            },
            {
                "id": "3",
                "body": "Fixed.",
                "created": "2026-03-02T08:02:00Z",
                "author": {"id": "a2"},
            },
        ],
    },
}


def _landed(lake: MemoryLake, record: dict) -> LandedRecord:
    data = canonical_bytes(record)
    digest = hashlib.sha256(data).hexdigest()
    key = lake.put(lake_key("site-1", "tracker", "issues", record["key"], digest), data)
    return LandedRecord(
        installation="site-1",
        kit="tracker",
        resource="issues",
        connector="issues",
        record_id=record["key"],
        lake_key=key,
        record_hash=digest,
        retrieved_at=AT,
        written=True,
    )


def test_a_list_path_gives_one_unit_per_item_with_a_pointer_to_its_text() -> None:
    lake = MemoryLake()
    landed = _landed(lake, ISSUE)
    result = build_source_records([landed], TRACKER, lake, zone_id=reference_zone_id)
    ids = [r.source_record_id for r in result.records]
    assert ids == ["tracker:OPS-112:1", "tracker:OPS-112:3"]
    third = result.records[1]
    assert third.lake_pointer == "/fields/comments/2/body"
    assert resolve_pointer(ISSUE, third.lake_pointer) == "Fixed."
    assert third.content_hash == text_hash("Fixed.")
    assert third.author_id == "a2"
    assert third.thread_id == "tracker:OPS-112"
    assert third.zone_requires == [
        "gf-zone/1|tracker|site-1|project-browse|10001",
        "gf-zone/1|tracker|site-1|security-level|10100",
    ]
    assert third.zone_key is not None and third.zone_key.startswith("gf-zone/1|and|")
    (skipped,) = result.skipped
    assert skipped.reason == "empty text"


def test_a_composite_zone_without_a_zone_id_function_is_left_open() -> None:
    lake = MemoryLake()
    result = build_source_records([_landed(lake, ISSUE)], TRACKER, lake)
    assert all(r.zone_key is None and len(r.zone_requires) == 2 for r in result.records)


def test_a_unit_missing_a_zone_field_is_skipped_never_emitted() -> None:
    lake = MemoryLake()
    issue = copy.deepcopy(ISSUE)
    issue["fields"]["security"] = None
    result = build_source_records(
        [_landed(lake, issue)], TRACKER, lake, zone_id=reference_zone_id
    )
    assert result.records == []
    assert {s.reason for s in result.skipped} >= {
        "no scalar value at 'fields.security.id'"
    }


def test_records_of_resources_without_text_units_are_ignored() -> None:
    lake = MemoryLake()
    landed = _landed(lake, ISSUE).model_copy(update={"resource": "projects"})
    assert build_source_records([landed], TRACKER, lake).records == []
