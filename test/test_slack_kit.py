"""The Slack kit end to end: emulator -> core APIDataSource (channels -> history ->
replies by parent) -> lake -> SourceRecord records, episodes and the
authorization snapshot."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import requests
from click.testing import CliRunner
from graflo.architecture.contract.bindings import APIConnector
from graflo.connections.sources import ApiAuth
from graflo.data_source.api import APIDataSource
from graflo.data_source.api_response import APIBodyError

from graflo_sources.access import build_snapshot, principal_by_email
from graflo_sources.cli import main
from graflo_sources.emulator.facades.slack import slack_ts
from graflo_sources.emulator.testing import LiveEmulator
from graflo_sources.emulator.world import World, load_world
from graflo_sources.episodes import build_episodes
from graflo_sources.kit import Kit, check_kit
from graflo_sources.lake import MemoryLake
from graflo_sources.lander import ApiConnection, LandResult, land
from graflo_sources.records import base_zone_key, build_source_records

from .conftest import KITS, SLACK_INSTALLATION
from .test_records import reference_zone_id

SUPPORT, INCIDENT = "C0SUPPORT1", "C0INCP2001"
ANN, JONAS, RAVI = "U0ANNBECK", "U0JONASWB", "U0RAVIMEN"


@pytest.fixture
def emulator_world() -> World:
    return load_world(name="support")


def _land(
    kit: Kit, live: LiveEmulator, lake: MemoryLake, token: str, **kwargs: Any
) -> LandResult:
    return land(
        kit,
        ApiConnection(base_url=f"{live.base_url}/slack/api", token=token),
        lake,
        installation=SLACK_INSTALLATION,
        clock=live.emulator.now,
        **kwargs,
    )


def _ids(result: LandResult, *resources: str) -> set[str]:
    return {r.record_id for r in result.records if r.resource in resources}


def _ts(live: LiveEmulator, message_id: str) -> str:
    (view,) = [m for m in live.emulator.messages() if m.id == message_id]
    return slack_ts(view.created_at)


def _post(live: LiveEmulator, token: str, **body: str) -> dict[str, Any]:
    response = requests.post(
        f"{live.base_url}/slack/api/chat.postMessage",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
        timeout=5,
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True, payload
    return payload


def test_the_slack_kit_checks_clean(slack_kit: Kit) -> None:
    assert check_kit(slack_kit) == []
    assert slack_kit.access is not None


def test_both_channels_land_through_the_parent_chain(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    result = _land(slack_kit, live_emulator, lake, "xoxp-emu-ann")
    assert _ids(result, "channels") == {SUPPORT, INCIDENT}
    assert len(_ids(result, "users")) == 5
    assert f"{INCIDENT}:{RAVI}" in _ids(result, "channel_members")
    history = _ids(result, "history")
    replies = _ids(result, "replies")
    s1, i1 = _ts(live_emulator, "S1"), _ts(live_emulator, "I1")
    assert f"{SUPPORT}:{s1}" in history and f"{INCIDENT}:{i1}" in history
    # history holds top-level messages; replies hold each thread, parent first
    assert f"{SUPPORT}:{_ts(live_emulator, 'S4')}" not in history
    assert f"{SUPPORT}:{_ts(live_emulator, 'S4')}" in replies
    assert f"{INCIDENT}:{_ts(live_emulator, 'I3')}" in replies
    assert len(history) == 5 + 2 and len(replies) == 4 + 2 + 3
    # child rows carry the fields they were fetched with
    reply = next(r for r in result.records if r.resource == "replies")
    assert reply.record is not None and {"channel", "thread"} <= set(reply.record)
    assert set(result.high_water) == {"slack_history", "slack_replies"}


def test_a_re_pull_past_the_watermark_lands_nothing(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    first = _land(slack_kit, live_emulator, lake, "xoxp-emu-ann")
    keys = set(lake.objects)
    again = _land(
        slack_kit, live_emulator, lake, "xoxp-emu-ann", since=first.high_water
    )
    assert _ids(again, "history") == set()
    assert again.written == 0  # replies re-read each parent, unchanged
    # the parents read again are older than the mark, which never moves back
    assert again.high_water == {"slack_replies": first.high_water["slack_replies"]}
    assert set(lake.objects) == keys
    assert build_source_records(again.records, slack_kit.texts, lake).records == []


def test_a_posted_message_lands_as_exactly_one_new_record(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    first = _land(slack_kit, live_emulator, lake, "xoxp-emu-ann")
    posted = _post(
        live_emulator,
        "xoxp-emu-jonas",
        channel="#support",
        text="Brookmere called again: the Berlin pump stopped twice overnight.",
    )
    later = _land(
        slack_kit, live_emulator, lake, "xoxp-emu-ann", since=first.high_water
    )
    assert [r.record_id for r in later.records if r.written] == [
        f"{SUPPORT}:{posted['ts']}"
    ]
    records = build_source_records(later.records, slack_kit.texts, lake).records
    assert [r.source_record_id for r in records] == [f"slack:{SUPPORT}:{posted['ts']}"]


def test_a_posted_reply_lands_as_exactly_one_new_record(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    first = _land(slack_kit, live_emulator, lake, "xoxp-emu-ann")
    s8 = _ts(live_emulator, "S8")
    posted = _post(
        live_emulator,
        "xoxp-emu-ann",
        channel=SUPPORT,
        text="That one is SUP-51, I'll take it.",
        thread_ts=s8,
    )
    later = _land(
        slack_kit, live_emulator, lake, "xoxp-emu-ann", since=first.high_water
    )
    # the parent's raw record changes (reply_count), and is no unit of replies
    assert {(r.resource, r.record_id) for r in later.records if r.written} == {
        ("replies", f"{SUPPORT}:{posted['ts']}"),
        ("replies", f"{SUPPORT}:{s8}"),
    }
    (record,) = build_source_records(later.records, slack_kit.texts, lake).records
    assert record.source_record_id == f"slack:{SUPPORT}:{posted['ts']}"
    assert record.thread_id == f"slack:{SUPPORT}:{s8}"


def test_a_token_lands_only_the_channels_its_person_may_read(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    result = _land(slack_kit, live_emulator, MemoryLake(), "xoxp-emu-jonas")
    assert _ids(result, "channels") == {SUPPORT}
    landed = _ids(result, "history", "replies", "channel_members")
    assert landed and not any(i.startswith(INCIDENT) for i in landed)


def test_an_ok_false_body_raises_api_body_error(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    with pytest.raises(APIBodyError) as caught:
        _land(slack_kit, live_emulator, MemoryLake(), "xoxp-emu-mei-public")
    assert caught.value.code == "missing_scope"
    with pytest.raises(APIBodyError) as caught:
        _land(slack_kit, live_emulator, MemoryLake(), "xoxp-unknown")
    assert caught.value.code == "invalid_auth"


def test_a_channel_the_token_cannot_see_is_channel_not_found(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    connector = next(
        c
        for c in slack_kit.manifest().require_bindings().connectors
        if isinstance(c, APIConnector) and c.name == "slack_history"
    )
    config = connector.model_copy(
        update={"parent": None, "params": {}}
    ).build_api_config(
        base_url=f"{live_emulator.base_url}/slack/api",
        auth=ApiAuth(auth_type="bearer", token="xoxp-emu-jonas"),
    )
    config = config.model_copy(update={"params": {"channel": INCIDENT}})
    with pytest.raises(APIBodyError) as caught:
        list(APIDataSource(config=config).iter_batches())
    assert caught.value.code == "channel_not_found"


def test_source_records_carry_permalinks_zones_threads_and_person_keys(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    landed = _land(slack_kit, live_emulator, lake, "xoxp-emu-ann")
    workspace = f"{live_emulator.base_url}/slack"
    result = build_source_records(
        landed.records, slack_kit.texts, lake, base_url=workspace
    )
    assert result.skipped == []
    records = {r.source_record_id: r for r in result.records}
    assert len(records) == 13  # a thread's parent is a history unit only
    s1, s4 = _ts(live_emulator, "S1"), _ts(live_emulator, "S4")
    reply = records[f"slack:{SUPPORT}:{s4}"]
    assert reply.thread_id == f"slack:{SUPPORT}:{s1}"
    assert reply.author_id == RAVI
    assert reply.author_key == "ravi.menon@kestrel-pumps.example"
    assert reply.written_at == "2026-10-14T10:00:00.000000Z"
    assert reply.zone_key == base_zone_key(
        "slack", SLACK_INSTALLATION, "channel", SUPPORT
    )
    assert reply.source_uri == (
        f"{workspace}/archives/{SUPPORT}/p{s4.replace('.', '')}"
        f"?thread_ts={s1}&cid={SUPPORT}"
    )
    s5 = records[f"slack:{SUPPORT}:{_ts(live_emulator, 'S8')}"]
    assert s5.thread_id == s5.source_record_id  # no replies: its own thread
    private = records[f"slack:{INCIDENT}:{_ts(live_emulator, 'I4')}"]
    assert private.zone_key == "gf-zone/1|slack|T0KESTREL|channel|C0INCP2001"

    # the permalink opens the message page, for a member's token only
    page = requests.get(
        private.source_uri or "",
        headers={"Authorization": "Bearer xoxp-emu-ann"},
        timeout=5,
    )
    assert page.status_code == 200 and "Hotfix 3.0.2" in page.text
    hidden = requests.get(
        private.source_uri or "",
        headers={"Authorization": "Bearer xoxp-emu-jonas"},
        timeout=5,
    )
    assert hidden.status_code == 404 and "Hotfix" not in hidden.text


def test_source_records_land_through_the_push_resource_on_the_persons_agent(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    landed = _land(slack_kit, live_emulator, lake, "xoxp-emu-ann")
    record = next(
        r
        for r in build_source_records(landed.records, slack_kit.texts, lake).records
        if r.author_id == ANN
    )
    model = slack_kit.manifest().require_ingestion_model()
    entities = (
        model.fetch_resource("source_records")
        .cast_document(record.model_dump(mode="json"))
        .entities
    )
    (agent,) = entities["Agent"]
    assert agent == {"agent_id": "ann.becker@kestrel-pumps.example", "slack_id": ANN}
    ((source, target, props),) = entities[("SourceRecord", "Agent", "wasAttributedTo")]
    assert source["source_record_id"] == record.source_record_id
    assert target["agent_id"] == "ann.becker@kestrel-pumps.example"
    assert props == {"role": "author"}

    user = next(r.record for r in landed.records if r.resource == "users")
    assert user is not None
    (person,) = model.fetch_resource("users").cast_document(user).entities["Agent"]
    assert person["agent_id"] == person["email"] == user["profile"]["email"]


def test_episodes_carry_the_threads_earlier_messages(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    landed = _land(slack_kit, live_emulator, lake, "xoxp-emu-ann")
    records = build_source_records(landed.records, slack_kit.texts, lake).records
    episodes = {e.source_id: e for e in build_episodes(records, lake, context_window=5)}
    s4 = episodes[f"slack:{SUPPORT}:{_ts(live_emulator, 'S4')}"]
    assert s4.text.startswith("Correction: the controller runs firmware 3.0")
    assert [c.source_id for c in s4.context] == [
        f"slack:{SUPPORT}:{_ts(live_emulator, m)}" for m in ("S1", "S2", "S3")
    ]
    assert s4.reference_time == "2026-10-14T10:00:00.000000Z"
    assert s4.metadata["author_key"] == "ravi.menon@kestrel-pumps.example"
    ambiguous = episodes[f"slack:{SUPPORT}:{_ts(live_emulator, 'S8')}"]
    assert ambiguous.context == []
    edited = episodes[f"slack:{SUPPORT}:{_ts(live_emulator, 'S9')}"]
    assert edited.text.endswith("linking the two.")


def test_the_authorization_snapshot_compiles_channel_membership(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    assert slack_kit.access is not None
    lake = MemoryLake()
    landed = _land(slack_kit, live_emulator, lake, "xoxp-emu-ann")
    snapshot = build_snapshot(
        landed.records,
        slack_kit.access,
        lake,
        provider=slack_kit.provider,
        zone_id=reference_zone_id,
        principal_of=principal_by_email,
    )
    support = base_zone_key("slack", SLACK_INSTALLATION, "channel", SUPPORT)
    incident = base_zone_key("slack", SLACK_INSTALLATION, "channel", INCIDENT)
    assert {z.key for z in snapshot.zones} == {support, incident}
    assert all(z.zone_id == reference_zone_id(z.key) for z in snapshot.zones)
    prefix = f"slack|{SLACK_INSTALLATION}"
    assert {(o.source, o.target) for o in snapshot.opens} == {
        (f"{prefix}|channel-members|{SUPPORT}", support),
        (f"{prefix}|team", support),
        (f"{prefix}|channel-members|{INCIDENT}", incident),
    }
    jonas, ravi = f"{prefix}|account|{JONAS}", f"{prefix}|account|{RAVI}"
    assert snapshot.open_zones(jonas) == {support}
    assert snapshot.open_zones(ravi) == {support, incident}
    assert len(snapshot.accounts) == len(snapshot.principals) == 5
    assert (ravi, "ravi.menon@kestrel-pumps.example") in {
        (h.source, h.target) for h in snapshot.holds
    }
    assert snapshot.taken_at == live_emulator.emulator.now()
    lines = snapshot.lines()
    assert lines[0]["type"] == "snapshot" and lines[0]["installation"] == "T0KESTREL"
    assert {row["type"] for row in lines} == {
        "snapshot",
        "principal",
        "account",
        "group",
        "zone",
        "holds",
        "member",
        "opens",
    }


def test_the_cli_lands_slack_and_writes_the_snapshot(
    live_emulator: LiveEmulator, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SLACK_SOURCE_TOKEN", "xoxp-emu-ann")
    authz = tmp_path / "authz.jsonl"
    result = CliRunner().invoke(
        main,
        [
            "land",
            "--kit",
            str(KITS / "slack"),
            "--base-url",
            f"{live_emulator.base_url}/slack/api",
            "--token-env",
            "SLACK_SOURCE_TOKEN",
            "--lake",
            str(tmp_path / "lake"),
            "--installation",
            SLACK_INSTALLATION,
            "--index",
            str(tmp_path / "landed.jsonl"),
            "--authz",
            str(authz),
            "--holds-by-email",
        ],
    )
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in authz.read_text().splitlines()]
    kinds = [r["type"] for r in rows]
    assert kinds[0] == "snapshot" and kinds.count("zone") == 2
    assert kinds.count("holds") == 5


def test_the_cli_refuses_a_snapshot_without_access_yaml(
    live_emulator: LiveEmulator, tmp_path: Path
) -> None:
    result = CliRunner().invoke(
        main,
        [
            "land",
            "--kit",
            str(KITS / "example"),
            "--base-url",
            live_emulator.base_url,
            "--lake",
            str(tmp_path / "lake"),
            "--installation",
            "T1",
            "--index",
            str(tmp_path / "landed.jsonl"),
            "--authz",
            str(tmp_path / "authz.jsonl"),
        ],
    )
    assert result.exit_code == 2 and "no access.yaml" in result.output
