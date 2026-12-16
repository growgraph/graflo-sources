"""SourceRecord records from landed records: containers, list paths, joins, skips."""

from __future__ import annotations

import copy
import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from graflo.lake import MemoryLake
from pydantic import ValidationError

from graflo_sources import records
from graflo_sources.episodes import (
    MAX_KNOWN,
    Episode,
    IntegrityError,
    KnownEntity,
    build_episodes,
    read_text,
)
from graflo_sources.index import (
    index_config,
    landed_records,
    list_reads,
    open_run,
    read_records,
)
from graflo_sources.kit import Kit, ManifestEntry, PackInfo
from graflo_sources.lander import UNITS, LandedRecord, canonical_bytes, segment_prefix
from graflo_sources.paths import render_template, resolve_pointer
from graflo_sources.records import RecordSubject, build_source_records, text_hash
from graflo_sources.texts import TextsConfig

AT = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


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
                "container": {
                    "project_id": "fields.project.id",
                    "security_level_id": "fields.security.id",
                },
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
    (key,) = lake.put_batch(
        segment_prefix("site-1", "tracker", "issues", "run-1"), [data]
    )
    return LandedRecord(
        installation="site-1",
        kit="tracker",
        resource="issues",
        connector="issues",
        record_id=record["key"],
        lake_key=key,
        record_hash=digest,
        retrieved_at=AT,
        run_at=AT,
        written=True,
    )


def test_a_list_path_gives_one_unit_per_item_with_a_pointer_to_its_text() -> None:
    lake = MemoryLake()
    landed = _landed(lake, ISSUE)
    result = build_source_records([landed], TRACKER, lake, run_id="run-1")
    ids = [r.source_record_id for r in result.records]
    assert ids == ["tracker:OPS-112:1", "tracker:OPS-112:3"]
    third = result.records[1]
    assert third.lake_pointer == "/fields/comments/2/body"
    assert resolve_pointer(ISSUE, third.lake_pointer) == "Fixed."
    assert third.content_hash == text_hash("Fixed.")
    assert third.author_id == "a2"
    assert third.thread_id == "tracker:OPS-112"
    assert third.container == {"project_id": "10001", "security_level_id": "10100"}
    (skipped,) = result.skipped
    assert skipped.reason == "empty text"


def test_a_unit_missing_a_required_container_id_is_skipped_never_emitted() -> None:
    lake = MemoryLake()
    issue = copy.deepcopy(ISSUE)
    issue["fields"]["security"] = None
    result = build_source_records([_landed(lake, issue)], TRACKER, lake, run_id="run-1")
    assert result.records == []
    assert {s.reason for s in result.skipped} >= {
        "no container security_level_id at fields.security.id"
    }


@pytest.mark.parametrize("bad", ["", " 10001", "10001 ", "-", True, {"id": 1}])
def test_a_container_id_that_is_no_clean_native_id_skips_the_unit(bad: Any) -> None:
    lake = MemoryLake()
    issue = copy.deepcopy(ISSUE)
    issue["fields"]["project"]["id"] = bad
    result = build_source_records([_landed(lake, issue)], TRACKER, lake, run_id="run-1")
    assert result.records == []
    assert "no container project_id at fields.project.id" in {
        s.reason for s in result.skipped
    }


def test_records_of_resources_without_text_units_are_ignored() -> None:
    lake = MemoryLake()
    landed = _landed(lake, ISSUE).model_copy(update={"resource": "projects"})
    assert build_source_records([landed], TRACKER, lake, run_id="run-1").records == []


TICKETS = TextsConfig.model_validate(
    {
        "provider": "tracker",
        "records": {"issues": {"id": ["key"]}},
        "units": [
            {
                "name": "description",
                "resource": "issues",
                "text": "fields.description",
                "unit_id": ["key"],
                "written_at": "fields.created",
                "author": "fields.reporter",
                "container": {"project_id": "fields.project"},
                "format": "html",
                "split": "headings",
            },
            {
                "name": "summary",
                "resource": "issues",
                "text": "fields.notes",
                "unit_id": ["key", "fields.project"],
                "written_at": "fields.created",
                "author": "fields.reporter",
                "container": {"project_id": "fields.project"},
                "format": "markdown",
            },
        ],
    }
)

TICKET: dict[str, Any] = {
    "key": "OPS-7",
    "fields": {
        "project": "10001",
        "created": "2026-03-02T08:00:00.000+0000",
        "reporter": "a1",
        "description": "<p>Seen at night.</p><h2>Symptom</h2><p>It stops &amp; restarts.</p>"
        "<h2>Next</h2><p>Check the sensor.</p>",
        "notes": "**Urgent**: see [the log](https://example.com).",
    },
}


def test_an_html_unit_split_at_headings_lands_each_section_as_its_own_text() -> None:
    lake = MemoryLake()
    landed = _landed(lake, TICKET)
    raw = lake.get(landed.lake_key)
    result = build_source_records([landed], TICKETS, lake, run_id="run-1")
    assert result.skipped == []
    sections = {
        r.source_record_id: r for r in result.records if r.unit == "description"
    }
    assert list(sections) == [
        "tracker:OPS-7#_top",
        "tracker:OPS-7#symptom",
        "tracker:OPS-7#next",
    ]
    second = sections["tracker:OPS-7#symptom"]
    text = "Symptom\n\nIt stops & restarts."
    assert second.lake_pointer == ""
    assert second.media_type == "text/plain"
    assert second.content_hash == text_hash(text)
    assert lake.get(second.lake_key) == text.encode("utf-8")
    units = segment_prefix("site-1", "tracker", "issues", UNITS)
    assert second.lake_key.startswith(f"{units}/")
    assert second.thread_id == "tracker:OPS-7"
    assert lake.get(landed.lake_key) == raw  # the landed record is untouched
    assert [read_text(lake, r) for r in sections.values()] == [
        "Seen at night.",
        text,
        "Next\n\nCheck the sensor.",
    ]


def test_a_markdown_unit_without_split_keeps_its_unit_id() -> None:
    lake = MemoryLake()
    result = build_source_records(
        [_landed(lake, TICKET)], TICKETS, lake, run_id="run-1"
    )
    (notes,) = [r for r in result.records if r.unit == "summary"]
    assert notes.source_record_id == "tracker:OPS-7:10001"
    assert read_text(lake, notes) == "Urgent: see the log."
    assert notes.lake_pointer == ""


def test_rendered_units_of_an_unchanged_body_land_on_the_same_addresses() -> None:
    lake = MemoryLake()
    landed = _landed(lake, TICKET)
    first = build_source_records([landed], TICKETS, lake, run_id="run-1").records
    held = dict(lake.objects)
    again = build_source_records([landed], TICKETS, lake, run_id="run-1").records
    assert again == first and lake.objects == held

    edited = copy.deepcopy(TICKET)
    edited["fields"]["description"] = TICKET["fields"]["description"].replace(
        "the sensor", "the sensor cable"
    )
    later = build_source_records(
        [_landed(lake, edited)], TICKETS, lake, run_id="run-1"
    ).records
    hashes = {r.source_record_id: r.content_hash for r in first}
    changed = {
        r.source_record_id
        for r in later
        if hashes[r.source_record_id] != r.content_hash
    }
    assert changed == {"tracker:OPS-7#next"}
    # Only the changed section is written again; the others keep their address.
    addresses = {r.source_record_id: r.lake_key for r in first}
    moved = {
        r.source_record_id for r in later if addresses[r.source_record_id] != r.lake_key
    }
    assert moved == changed


def test_the_index_holds_each_rendered_text_and_lists_none_as_landed() -> None:
    lake = MemoryLake()
    landed = _landed(lake, TICKET)
    config = index_config(lake, "site-1", "tracker")
    with open_run(config, "run-1") as index:
        index.begin(AT, kit_version="1.0.0", manifest_key=None)
        index.read(
            "issues", [landed], started_at=AT, ended_at=AT, since=None, high_water=None
        )
        index.end(AT)

    built = build_source_records([landed], TICKETS, lake, run_id="run-1").records

    with open_run(config, "run-2") as index:
        for unit in built:
            assert index.held_text("tracker", unit) == unit.lake_key
    (read,) = list_reads(config, "run-1")
    assert [
        r.record_id
        for r in read_records(config, read, installation="site-1", kit="tracker")
    ] == ["OPS-7"]
    listed = landed_records(config, installation="site-1", kit="tracker")
    assert [r.record_id for r in listed] == ["OPS-7"]


def test_a_rendered_text_that_does_not_match_its_hash_fails_integrity() -> None:
    lake = MemoryLake()
    records = build_source_records(
        [_landed(lake, TICKET)], TICKETS, lake, run_id="run-1"
    ).records
    (address,) = lake.put_batch("lake/tampered", [b"tampered"])
    target = records[0].model_copy(update={"lake_key": address})
    with pytest.raises(IntegrityError):
        read_text(lake, target)


JOINED = TextsConfig.model_validate(
    {
        "provider": "tracker",
        "records": {"issues": {"id": ["id"]}, "comments": {"id": ["issue", "id"]}},
        "units": [
            {
                "name": "description",
                "resource": "issues",
                "text": "body",
                "unit_id": ["id"],
                "written_at": "updated",
                "author": "reporter",
                "container": {
                    "project_id": "project",
                    "security_level_id": {
                        "path": "security.id",
                        "none_without": "security",
                    },
                },
                "skip_if": {"subtype": ["moved"]},
            },
            {
                "name": "comment",
                "resource": "comments",
                "text": "body",
                "unit_id": ["issue", "id"],
                "written_at": "created",
                "author": "author",
                "thread": ["issue"],
                "join": [
                    {"resource": "issues", "by": "issue"},
                    {
                        "name": "role",
                        "resource": "roles",
                        "by": "visibility.value",
                        "match": "name",
                        "when": {"visibility.type": "role"},
                    },
                ],
                "container": {
                    "project_id": "project",
                    "security_level_id": {
                        "path": "security.id",
                        "none_without": "security",
                    },
                    "visibility_type": {
                        "path": "visibility.type",
                        "none_without": "visibility",
                        "none_when": "unset",
                    },
                    "visibility_id": {
                        "path": ["role.id", "visibility.identifier"],
                        "none_without": "visibility",
                        "none_when": "unset",
                    },
                },
            },
        ],
    }
)


def _row(
    lake: MemoryLake, resource: str, rid: str, record: dict[str, Any]
) -> LandedRecord:
    data = canonical_bytes(record)
    digest = hashlib.sha256(data).hexdigest()
    (key,) = lake.put_batch(
        segment_prefix("site-1", "tracker", resource, "run-1"), [data]
    )
    return LandedRecord(
        installation="site-1",
        kit="tracker",
        resource=resource,
        connector=resource,
        record_id=rid,
        lake_key=key,
        record_hash=digest,
        retrieved_at=AT,
        run_at=AT,
        written=True,
    )


def test_restricted_units_are_emitted_with_their_native_container() -> None:
    lake = MemoryLake()
    issue = {
        "id": "1",
        "body": "Open.",
        "updated": "t",
        "reporter": "a",
        "project": "P",
        "security": None,
    }
    secured = {**issue, "id": "2", "body": "Secret.", "security": {"id": "100"}}
    system = {**issue, "id": "3", "subtype": "moved"}
    comment = {
        "issue": "1",
        "id": "9",
        "body": "Fine.",
        "created": "t",
        "author": "a",
        "project": "P",
    }
    by_role = {"type": "role", "value": "Admins", "identifier": "Admins"}
    by_group = {"type": "group", "value": "leads", "identifier": "g-77"}
    landed = [
        _row(lake, "issues", "1", issue),
        _row(lake, "issues", "2", secured),
        _row(lake, "issues", "3", system),
        _row(lake, "roles", "P:7", {"id": 7, "name": "Admins"}),
        _row(lake, "comments", "1:9", comment),
        _row(lake, "comments", "1:10", {**comment, "id": "10", "visibility": by_role}),
        _row(lake, "comments", "1:11", {**comment, "id": "11", "visibility": by_group}),
        _row(lake, "comments", "2:12", {**comment, "issue": "2", "id": "12"}),
        _row(lake, "comments", "4:13", {**comment, "issue": "4", "id": "13"}),
        _row(
            lake,
            "comments",
            "1:14",
            {**comment, "id": "14", "visibility": {**by_role, "value": "Gone"}},
        ),
        _row(
            lake,
            "comments",
            "1:15",
            {**comment, "id": "15", "visibility": {"type": "group", "value": "x"}},
        ),
    ]
    result = build_source_records(landed, JOINED, lake, run_id="run-1")
    none = {"visibility_type": "", "visibility_id": ""}
    assert {r.source_record_id: r.container for r in result.records} == {
        "tracker:1": {"project_id": "P", "security_level_id": ""},
        "tracker:2": {"project_id": "P", "security_level_id": "100"},
        "tracker:1:9": {"project_id": "P", "security_level_id": "", **none},
        "tracker:1:10": {
            "project_id": "P",
            "security_level_id": "",
            "visibility_type": "role",
            "visibility_id": "7",  # the role's id, found by its name
        },
        "tracker:1:11": {
            "project_id": "P",
            "security_level_id": "",
            "visibility_type": "group",
            "visibility_id": "g-77",
        },
        # the joined issue's level
        "tracker:2:12": {"project_id": "P", "security_level_id": "100", **none},
    }
    assert sorted(s.reason for s in result.skipped) == [
        "excluded: subtype is 'moved'",
        "no container visibility_id at role.id or visibility.identifier",
        "no issues record '4' to join",
        "no roles record 'Gone' to join",
    ]


def test_a_permalink_filter_keeps_digits_and_an_unknown_one_is_refused() -> None:
    assert render_template("p{ts|digits}", {"ts": "1792141200.000123"}) == (
        "p1792141200000123"
    )
    with pytest.raises(ValidationError, match="unknown permalink filters"):
        TextsConfig.model_validate(
            {
                "provider": "chat",
                "units": [
                    {
                        "name": "m",
                        "resource": "messages",
                        "text": "text",
                        "unit_id": ["id"],
                        "written_at": "ts",
                        "author": "user",
                        "container": {"channel_id": "channel"},
                        "permalink": "{base_url}/{ts|upper}",
                    }
                ],
            }
        )


def test_epoch_times_become_iso_and_a_bad_one_skips_the_unit() -> None:
    texts = TextsConfig.model_validate(
        {
            "provider": "chat",
            "units": [
                {
                    "name": "m",
                    "resource": "messages",
                    "text": "text",
                    "unit_id": ["channel", "ts"],
                    "written_at": "ts",
                    "written_at_format": "epoch",
                    "author": "user",
                    "container": {"channel_id": "channel"},
                    "skip_when_same": ["ts", "thread_ts"],
                }
            ],
        }
    )
    lake = MemoryLake()
    message = {"channel": "C1", "ts": "1792141200.5", "user": "U1", "text": "Hi."}
    parent = {**message, "ts": "1792141100.000000", "thread_ts": "1792141100.000000"}
    broken = {**message, "ts": "yesterday"}
    landed = [
        _row(lake, "messages", f"C1:{m['ts']}", m) for m in (message, parent, broken)
    ]
    result = build_source_records(landed, texts, lake, run_id="run-1")
    assert [r.written_at for r in result.records] == ["2026-10-16T09:00:00.500000Z"]
    assert [r.container for r in result.records] == [{"channel_id": "C1"}]
    assert [s.reason for s in result.skipped] == ["not an epoch time: 'yesterday'"]


def test_a_text_that_fails_to_render_skips_its_unit_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = records.blocks

    def fragile(text: str, fmt: Any) -> Any:
        if "Urgent" in text:
            raise RecursionError("too deep")
        return real(text, fmt)

    monkeypatch.setattr(records, "blocks", fragile)
    lake = MemoryLake()
    result = build_source_records(
        [_landed(lake, TICKET)], TICKETS, lake, run_id="run-1"
    )
    assert {r.unit for r in result.records} == {"description"}
    (skipped,) = result.skipped
    assert skipped.unit == "summary"
    assert skipped.reason == "cannot render markdown: RecursionError: too deep"


def test_episode_context_is_drawn_from_the_same_container_only() -> None:
    lake = MemoryLake()
    issue = {
        "id": "1",
        "body": "Open.",
        "updated": "t0",
        "reporter": "a",
        "project": "P",
        "security": None,
    }
    comment = {"issue": "1", "body": "Fine.", "author": "a", "project": "P"}
    restricted = {"type": "group", "value": "leads", "identifier": "g-77"}
    landed = [
        _row(lake, "issues", "1", issue),
        _row(lake, "comments", "1:9", {**comment, "id": "9", "created": "t1"}),
        _row(
            lake,
            "comments",
            "1:10",
            {**comment, "id": "10", "created": "t2", "visibility": restricted},
        ),
        _row(lake, "comments", "1:11", {**comment, "id": "11", "created": "t3"}),
    ]
    built = build_source_records(landed, JOINED, lake, run_id="run-1").records
    episodes = {e.source_id: e for e in build_episodes(built, lake, context_window=5)}
    assert [c.source_id for c in episodes["tracker:1:11"].context] == ["tracker:1:9"]
    assert episodes["tracker:1:10"].context == []
    assert episodes["tracker:1:10"].metadata["container.visibility_id"] == "g-77"


def test_an_absent_restriction_skips_and_a_null_one_is_none() -> None:
    lake = MemoryLake()
    base = {"body": "Open.", "updated": "t", "reporter": "a", "project": "P"}
    landed = [
        _row(lake, "issues", "1", {**base, "id": "1", "security": None}),
        _row(lake, "issues", "2", {**base, "id": "2"}),  # the field was not read
    ]
    result = build_source_records(landed, JOINED, lake, run_id="run-1")
    assert [(r.source_record_id, r.container) for r in result.records] == [
        ("tracker:1", {"project_id": "P", "security_level_id": ""})
    ]
    assert [s.reason for s in result.skipped] == [
        "no security to read container security_level_id by"
    ]


def test_the_latest_version_of_a_unit_wins_with_its_container() -> None:
    lake = MemoryLake()
    issue = {
        "id": "1",
        "body": "Open.",
        "updated": "t",
        "reporter": "a",
        "security": None,
    }
    later = AT.replace(hour=10)
    first = _row(lake, "issues", "1", {**issue, "project": "P"})
    moved = _row(lake, "issues", "1", {**issue, "project": "Q"}).model_copy(
        update={"retrieved_at": later, "run_at": later}
    )
    for order in ([first, moved], [moved, first]):
        (record,) = build_source_records(order, JOINED, lake, run_id="run-1").records
        assert record.container["project_id"] == "Q"
        assert record.retrieved_at == later


def _kit(texts: TextsConfig) -> Kit:
    pack = PackInfo(
        pack_format="1.0",
        id="tracker",
        version="0.1.0",
        manifests=[ManifestEntry(key="tracker", path="tracker.yaml")],
    )
    return Kit(root=Path("."), pack=pack, manifests={}, texts=texts)


def test_record_containers_resolve_whole_record_units_and_fail_closed() -> None:
    lake = MemoryLake()
    base = {"body": "Open.", "updated": "t", "reporter": "a"}
    later = AT.replace(hour=10)
    landed = [
        _row(
            lake, "issues", "1", {**base, "id": "1", "project": "P", "security": None}
        ),
        # moved: the version read last gives the container
        _row(
            lake, "issues", "1", {**base, "id": "1", "project": "Q", "security": None}
        ).model_copy(update={"retrieved_at": later, "run_at": later}),
        # no text, still content
        _row(lake, "issues", "2", {"id": "2", "project": "P", "security": None}),
        # a required id that does not resolve
        _row(lake, "issues", "3", {**base, "id": "3", "security": None}),
        # a comment whose issue is not among the landed records
        _row(lake, "comments", "9:1", {"issue": "9", "id": "1", "body": "Hi."}),
        _row(lake, "roles", "r1", {"id": "r1", "name": "Staff"}),
    ]
    kit = _kit(JOINED)
    assert kit.content_resources == {"issues", "comments"}

    containers = records.record_containers(kit, landed, lake)

    assert containers == {
        ("issues", "1"): {"project_id": "Q", "security_level_id": ""},
        ("issues", "2"): {"project_id": "P", "security_level_id": ""},
        ("issues", "3"): None,
        ("comments", "9:1"): None,
    }


def test_a_record_spec_container_resolves_on_the_record_and_fails_closed() -> None:
    lake = MemoryLake()
    raw = JOINED.model_dump(exclude_defaults=True)
    raw["records"]["projects"] = {"id": ["id"], "container": {"project_id": "id"}}
    kit = _kit(TextsConfig.model_validate(raw))
    assert kit.contained_resources == {"issues", "comments", "projects"}
    landed = [
        _row(lake, "projects", "P", {"id": "P", "name": "Support"}),
        _row(lake, "projects", "x", {"name": "no id"}),
        _row(lake, "roles", "r1", {"id": "r1", "name": "Staff"}),
    ]

    assert records.record_containers(kit, landed, lake) == {
        ("projects", "P"): {"project_id": "P"},
        ("projects", "x"): None,
    }


def test_a_content_resource_cannot_declare_a_container_of_its_own() -> None:
    raw = JOINED.model_dump(exclude_defaults=True)
    raw["records"]["issues"] = {"id": ["id"], "container": {"project_id": "project"}}
    with pytest.raises(ValidationError, match="takes its unit's container"):
        TextsConfig.model_validate(raw)


def test_record_spec_container_names_are_snake_case() -> None:
    with pytest.raises(ValidationError, match="snake_case"):
        TextsConfig.model_validate(
            {"provider": "tracker", "records": {"p": {"container": {"Project": "id"}}}}
        )


def test_units_of_one_resource_that_disagree_on_its_container_give_none() -> None:
    lake = MemoryLake()
    unit = JOINED.units[0].model_dump()
    texts = TextsConfig.model_validate(
        {
            "provider": "tracker",
            "units": [
                unit,
                {**unit, "name": "title", "container": {"project_id": "other"}},
            ],
        }
    )
    issue = {"id": "1", "body": "x", "updated": "t", "reporter": "a", "project": "P"}
    landed = [_row(lake, "issues", "1", {**issue, "security": None, "other": "Q"})]
    assert records.record_containers(_kit(texts), landed, lake) == {
        ("issues", "1"): None
    }
    same = [_row(lake, "issues", "1", {**issue, "security": None, "other": "P"})]
    texts_same = TextsConfig.model_validate(
        {"provider": "tracker", "units": [unit, {**unit, "name": "title"}]}
    )
    assert records.record_containers(_kit(texts_same), same, lake) == {
        ("issues", "1"): {"project_id": "P", "security_level_id": ""}
    }


def _about_issues(description: dict[str, Any], comment: dict[str, Any]) -> TextsConfig:
    """JOINED, each unit about its issue."""
    raw = JOINED.model_dump(exclude_defaults=True)
    first, second = raw["units"]
    first["subject"] = description
    second["subject"] = comment
    return TextsConfig.model_validate(raw)


SUBJECTED = _about_issues(
    {"type": "Issue", "key": {"issue_id": "id"}, "label": "key"},
    {"type": "Issue", "key": {"issue_id": "issue"}, "label": "key"},
)

OPEN_ISSUE = {
    "id": "1",
    "key": "OPS-1",
    "body": "Open.",
    "updated": "t0",
    "reporter": "a",
    "project": "P",
    "security": None,
}
COMMENT = {
    "issue": "1",
    "id": "9",
    "body": "Fine.",
    "created": "t1",
    "author": "a",
    "project": "P",
}


def test_a_description_is_about_its_record_and_a_comment_about_its_joined_issue() -> (
    None
):
    lake = MemoryLake()
    landed = [
        _row(lake, "issues", "1", OPEN_ISSUE),
        _row(lake, "comments", "1:9", COMMENT),
    ]
    result = build_source_records(landed, SUBJECTED, lake, run_id="run-1")
    assert result.skipped == []
    subject = RecordSubject(vertex_type="Issue", key={"issue_id": "1"}, label="OPS-1")
    # the comment's label is its issue's key, through the join
    assert {r.source_record_id: r.subject for r in result.records} == {
        "tracker:1": subject,
        "tracker:1:9": subject,
    }
    dumped = result.records[1].model_dump(mode="json")["subject"]
    assert dumped == {
        "vertex_type": "Issue",
        "key": {"issue_id": "1"},
        "label": "OPS-1",
    }


@pytest.mark.parametrize("value", [None, "", {"id": "1"}, ["1"]])
def test_an_unresolved_subject_key_gives_no_subject_never_a_skipped_unit(
    value: Any,
) -> None:
    lake = MemoryLake()
    texts = _about_issues(
        {"type": "Issue", "key": {"issue_id": "id", "site": "site"}},
        {"type": "Issue", "key": {"issue_id": "missing"}},
    )
    issue = {**OPEN_ISSUE, "site": value}
    landed = [_row(lake, "issues", "1", issue), _row(lake, "comments", "1:9", COMMENT)]
    result = build_source_records(landed, texts, lake, run_id="run-1")
    assert result.skipped == []
    assert {r.source_record_id: r.subject for r in result.records} == {
        "tracker:1": None,
        "tracker:1:9": None,
    }


def test_a_subject_label_that_does_not_resolve_is_none() -> None:
    lake = MemoryLake()
    texts = _about_issues(
        {"type": "Issue", "key": {"issue_id": "id", "n": "n"}, "label": "title"},
        {"type": "Issue", "key": {"issue_id": "issue"}},
    )
    landed = [
        _row(lake, "issues", "1", {**OPEN_ISSUE, "n": 7}),
        _row(lake, "comments", "1:9", COMMENT),
    ]
    by_id = {
        r.source_record_id: r.subject
        for r in build_source_records(landed, texts, lake, run_id="run-1").records
    }
    assert by_id["tracker:1"] == RecordSubject(
        vertex_type="Issue", key={"issue_id": "1", "n": 7}
    )
    assert by_id["tracker:1:9"] == RecordSubject(
        vertex_type="Issue", key={"issue_id": "1"}, label=None
    )


def test_every_section_of_a_unit_shares_its_subject() -> None:
    lake = MemoryLake()
    raw = TICKETS.model_dump(exclude_defaults=True)
    raw["units"][0]["subject"] = {
        "type": "Ticket",
        "key": {"ticket_key": "key"},
        "label": "fields.project",
    }
    texts = TextsConfig.model_validate(raw)
    records = build_source_records(
        [_landed(lake, TICKET)], texts, lake, run_id="run-1"
    ).records
    sections = [r for r in records if r.unit == "description"]
    assert len(sections) == 3
    subject = RecordSubject(
        vertex_type="Ticket", key={"ticket_key": "OPS-7"}, label="10001"
    )
    assert [r.subject for r in sections] == [subject] * 3
    # the other unit declares none
    assert [r.subject for r in records if r.unit == "summary"] == [None]


@pytest.mark.parametrize(
    "key", [{}, {"issue_id": ""}, {"issue_id": None}, {"issue_id": {"a": 1}}]
)
def test_a_record_subject_needs_a_set_key(key: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RecordSubject(vertex_type="Issue", key=key)


def test_an_episode_knows_its_records_subject_and_none_without_one() -> None:
    lake = MemoryLake()
    landed = [
        _row(lake, "issues", "1", OPEN_ISSUE),
        _row(lake, "comments", "1:9", COMMENT),
    ]
    episodes = build_episodes(
        build_source_records(landed, SUBJECTED, lake, run_id="run-1").records, lake
    )
    known = KnownEntity(
        vertex_type="Issue", key={"issue_id": "1"}, role="subject", label="OPS-1"
    )
    assert {e.source_id: e.known for e in episodes} == {
        "tracker:1": [known],
        "tracker:1:9": [known],
    }
    plain = build_episodes(
        build_source_records(landed, JOINED, lake, run_id="run-1").records, lake
    )
    assert [e.known for e in plain] == [[], []]


def _known(n: int, role: str = "mentioned") -> KnownEntity:
    return KnownEntity(vertex_type="Issue", key={"issue_id": str(n)}, role=role)


def _episode(*known: KnownEntity) -> Episode:
    return Episode(text="x", source_id="s", known=list(known))


def test_an_episode_knows_at_most_eight_distinct_entities() -> None:
    assert len(_episode(*(_known(n) for n in range(MAX_KNOWN))).known) == 8
    with pytest.raises(ValidationError, match="at most 8"):
        _episode(*(_known(n) for n in range(MAX_KNOWN + 1)))
    # the same entity twice, whatever its role
    with pytest.raises(ValidationError, match="same type and key"):
        _episode(_known(1, "subject"), _known(1))
    other = KnownEntity(vertex_type="Project", key={"issue_id": "1"}, role="subject")
    assert len(_episode(_known(1), other).known) == 2


@pytest.mark.parametrize(
    "fields",
    [
        {"vertex_type": "", "key": {"id": "1"}, "role": "subject"},
        {"vertex_type": "Issue", "key": {}, "role": "subject"},
        {"vertex_type": "Issue", "key": {"id": ""}, "role": "subject"},
        {"vertex_type": "Issue", "key": {"id": None}, "role": "subject"},
        {"vertex_type": "Issue", "key": {"id": "1"}, "role": "Subject"},
        {"vertex_type": "Issue", "key": {"id": "1"}, "role": "about-1"},
        {"vertex_type": "Issue", "key": {"id": "1"}, "role": "subject", "x": 1},
    ],
)
def test_a_known_entity_is_typed_keyed_and_has_a_snake_case_role(
    fields: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        KnownEntity.model_validate(fields)
