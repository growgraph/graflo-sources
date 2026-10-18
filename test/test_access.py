"""access.yaml and the authorization snapshot; the epoch times and filters Slack units use."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from graflo_sources.access import (
    AccessConfig,
    build_snapshot,
    principal_by_email,
)
from graflo_sources.lake import MemoryLake
from graflo_sources.lander import LandedRecord, canonical_bytes, lake_key
from graflo_sources.paths import render_template
from graflo_sources.records import build_source_records
from graflo_sources.texts import TextsConfig

AT = datetime(2026, 10, 16, 9, 0, tzinfo=UTC)

SPEC: dict[str, Any] = {
    "accounts": {"resource": "users", "id": "id", "email": "profile.email"},
    "groups": [
        {
            "kind": "team",
            "members": {"resource": "users", "account": "id", "unless": ["is_bot"]},
        },
        {
            "kind": "channel-members",
            "key": "channel",
            "members": {"resource": "channel_members", "account": "value"},
        },
    ],
    "zones": [
        {
            "kind": "channel",
            "resource": "channels",
            "opened_by": [
                {"group": "channel-members", "key": "id"},
                {"group": "team", "unless": ["is_private"]},
            ],
        }
    ],
}


def _landed(
    lake: MemoryLake,
    resource: str,
    rid: str,
    record: dict[str, Any],
    *,
    installation: str = "T1",
    at: datetime = AT,
) -> LandedRecord:
    data = canonical_bytes(record)
    digest = hashlib.sha256(data).hexdigest()
    key = lake.put(lake_key(installation, "chat", resource, rid, digest), data)
    return LandedRecord(
        installation=installation,
        kit="chat",
        resource=resource,
        connector=resource,
        record_id=rid,
        lake_key=key,
        record_hash=digest,
        retrieved_at=at,
        written=True,
    )


def _world(lake: MemoryLake) -> list[LandedRecord]:
    users: list[dict[str, Any]] = [
        {"id": "U1", "profile": {"email": "one@example.org"}},
        {"id": "U2", "profile": {}},
        {"id": "B1", "is_bot": True, "profile": {}},
    ]
    channels: list[dict[str, Any]] = [
        {"id": "C1", "is_private": False},
        {"id": "C2", "is_private": True},
    ]
    members = [("C1", "U1"), ("C2", "U2"), ("C2", "X9")]
    return [
        *(_landed(lake, "users", u["id"], u) for u in users),
        *(_landed(lake, "channels", c["id"], c) for c in channels),
        *(
            _landed(lake, "channel_members", f"{c}:{u}", {"channel": c, "value": u})
            for c, u in members
        ),
    ]


def test_an_opener_must_name_a_declared_group_with_the_matching_key() -> None:
    unknown = json.loads(json.dumps(SPEC))
    unknown["zones"][0]["opened_by"].append({"group": "user-group"})
    with pytest.raises(ValidationError, match="unknown group"):
        AccessConfig.model_validate(unknown)
    keyless = json.loads(json.dumps(SPEC))
    del keyless["zones"][0]["opened_by"][0]["key"]
    with pytest.raises(ValidationError, match="needs key"):
        AccessConfig.model_validate(keyless)
    keyed = json.loads(json.dumps(SPEC))
    keyed["zones"][0]["opened_by"][1]["key"] = "id"
    with pytest.raises(ValidationError, match="takes no key"):
        AccessConfig.model_validate(keyed)


def test_group_kinds_are_unique_and_kinds_carry_no_separator() -> None:
    twice = json.loads(json.dumps(SPEC))
    twice["groups"].append(twice["groups"][0])
    with pytest.raises(ValidationError, match="unique"):
        AccessConfig.model_validate(twice)
    piped = json.loads(json.dumps(SPEC))
    piped["zones"][0]["kind"] = "a|b"
    with pytest.raises(ValidationError, match="cannot contain"):
        AccessConfig.model_validate(piped)


def test_the_snapshot_compiles_members_openers_and_flags() -> None:
    lake = MemoryLake()
    snapshot = build_snapshot(
        _world(lake),
        AccessConfig.model_validate(SPEC),
        lake,
        provider="chat",
        principal_of=principal_by_email,
    )
    c1 = "gf-zone/1|chat|T1|channel|C1"
    c2 = "gf-zone/1|chat|T1|channel|C2"
    assert [z.key for z in snapshot.zones] == [c1, c2]
    assert all(z.zone_id is None for z in snapshot.zones)
    assert {(o.source, o.target) for o in snapshot.opens} == {
        ("chat|T1|channel-members|C1", c1),
        ("chat|T1|team", c1),
        ("chat|T1|channel-members|C2", c2),
    }
    # a bot is no team member; an account seen only in a membership is kept
    assert snapshot.open_zones("chat|T1|account|B1") == set()
    assert snapshot.open_zones("chat|T1|account|U2") == {c1, c2}
    assert snapshot.open_zones("chat|T1|account|X9") == {c2}
    accounts = {a.provider_id: a for a in snapshot.accounts}
    assert accounts["X9"].email is None
    assert [(h.source, h.target) for h in snapshot.holds] == [
        ("chat|T1|account|U1", "one@example.org")
    ]
    assert [p.id for p in snapshot.principals] == ["one@example.org"]


def test_without_a_principal_mapping_there_are_no_principals() -> None:
    lake = MemoryLake()
    snapshot = build_snapshot(
        _world(lake), AccessConfig.model_validate(SPEC), lake, provider="chat"
    )
    assert snapshot.principals == [] and snapshot.holds == []


def test_the_latest_version_of_a_record_decides() -> None:
    lake = MemoryLake()
    landed = _world(lake)
    landed.append(
        _landed(
            lake,
            "channels",
            "C1",
            {"id": "C1", "is_private": True},
            at=AT + timedelta(minutes=5),
        )
    )
    snapshot = build_snapshot(
        landed, AccessConfig.model_validate(SPEC), lake, provider="chat"
    )
    assert ("chat|T1|team", "gf-zone/1|chat|T1|channel|C1") not in {
        (o.source, o.target) for o in snapshot.opens
    }
    assert snapshot.taken_at == AT + timedelta(minutes=5)


def test_a_snapshot_covers_one_installation() -> None:
    lake = MemoryLake()
    landed = [
        *_world(lake),
        _landed(lake, "users", "U7", {"id": "U7"}, installation="T2"),
    ]
    with pytest.raises(ValueError, match="one installation"):
        build_snapshot(landed, AccessConfig.model_validate(SPEC), lake, provider="chat")
    with pytest.raises(ValueError, match="one installation"):
        build_snapshot([], AccessConfig.model_validate(SPEC), lake, provider="chat")


def test_the_snapshot_writes_one_typed_row_per_element(tmp_path: Path) -> None:
    lake = MemoryLake()
    snapshot = build_snapshot(
        _world(lake),
        AccessConfig.model_validate(SPEC),
        lake,
        provider="chat",
        zone_id=lambda key: len(key),
    )
    path = tmp_path / "authz.jsonl"
    snapshot.write_jsonl(path)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[0] == {
        "type": "snapshot",
        "version": "1",
        "provider": "chat",
        "installation": "T1",
        "taken_at": "2026-10-16T09:00:00Z",
    }
    zones = [r for r in rows if r["type"] == "zone"]
    assert zones[0]["zone_id"] == len(zones[0]["key"])
    assert len([r for r in rows if r["type"] == "member"]) == len(snapshot.member)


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
                        "access_zone": [{"kind": "channel", "field": "channel"}],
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
                    "access_zone": [{"kind": "channel", "field": "channel"}],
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
        _landed(lake, "messages", f"C1:{m['ts']}", m) for m in (message, parent, broken)
    ]
    result = build_source_records(landed, texts, lake)
    assert [r.written_at for r in result.records] == ["2026-10-16T09:00:00.500000Z"]
    assert [s.reason for s in result.skipped] == ["not an epoch time: 'yesterday'"]
