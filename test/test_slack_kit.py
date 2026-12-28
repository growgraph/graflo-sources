"""The Slack kit end to end: emulator -> core APIDataSource (conversations ->
history -> replies by parent, members, user groups) -> lake -> SourceRecord
records, episodes and Slack's native access data cast as graph elements."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import requests
from click.testing import CliRunner
from graflo.architecture.contract.bindings import APIConnector
from graflo.connections.sources import ApiAuth
from graflo.data_source.api import APIDataSource
from graflo.data_source.api_response import APIBodyError
from graflo.lake import FileLake, MemoryLake

from graflo_sources.cli import main
from graflo_sources.emulator.app import create_app
from graflo_sources.emulator.facades.slack import slack_ts
from graflo_sources.emulator.testing import LiveEmulator
from graflo_sources.emulator.testing import live_emulator as serve
from graflo_sources.emulator.world import World, load_world
from graflo_sources.episodes import build_episodes
from graflo_sources.index import index_config, landed_records
from graflo_sources.kit import Kit, check_kit, load_kit
from graflo_sources.lander import (
    ApiConnection,
    LandedRecord,
    LandResult,
    canonical_bytes,
    land,
    landed_document,
    read_record,
    segment_prefix,
)
from graflo_sources.records import build_source_records, record_containers

from .conftest import KITS, SLACK_INSTALLATION, Landing

WORLDS = Path(__file__).resolve().parent / "worlds"

SUPPORT, INCIDENT = "C0SUPPORT1", "C0INCSYNC1"
GENERAL, RELEASES, ESCALATIONS = "C0GENERAL1", "C0RELEASE1", "C0ESCALAT1"
EXTERNAL, LEGACY, DM, GROUP_DM = "C0EXTPIN01", "C0V1LEGAC1", "D0RAJKIM01", "G0ARKMPIM1"
ADA, JON, RAJ = "U0ADAHOLM", "U0JONBERG", "U0RAJIYER"
# What Ada's token reads: every conversation but Raj's DM with Kim.
ANNS = {GENERAL, SUPPORT, INCIDENT, RELEASES, ESCALATIONS, EXTERNAL, LEGACY, GROUP_DM}


@pytest.fixture
def emulator_world() -> World:
    return load_world(WORLDS / "access.yaml")


@pytest.fixture(scope="module")
def shared_ada() -> Iterator[Landing]:
    """The access world landed once as Ada, for the tests that only read it."""
    with serve(create_app(load_world(WORLDS / "access.yaml"))) as live:
        lake = MemoryLake()
        yield Landing.of(
            live, _land(load_kit(KITS / "slack"), live, lake, "xoxp-emu-ada"), lake
        )


@pytest.fixture
def ada(shared_ada: Landing) -> Landing:
    return shared_ada.copy()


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


def test_both_channels_land_through_the_parent_chain(ada: Landing) -> None:
    result = ada.result
    assert _ids(result, "channels") == ANNS
    assert len(_ids(result, "users")) == 9
    assert f"{INCIDENT}:{RAJ}" in _ids(result, "channel_members")
    history = _ids(result, "history")
    replies = _ids(result, "replies")
    s1, i1 = _ts(ada.live, "S1"), _ts(ada.live, "I1")
    assert f"{SUPPORT}:{s1}" in history and f"{INCIDENT}:{i1}" in history
    # history holds top-level messages; replies hold each thread, parent first
    assert f"{SUPPORT}:{_ts(ada.live, 'S4')}" not in history
    assert f"{SUPPORT}:{_ts(ada.live, 'S4')}" in replies
    assert f"{INCIDENT}:{_ts(ada.live, 'I3')}" in replies
    # #support 5 and a reply also sent to it, #incident-sync 2 and a join and a
    # leave, the others 6 and a conversion and an archiving
    assert len(history) == 6 + 4 + 6 + 2 and len(replies) == 4 + 3 + 3
    # child rows carry the fields they were fetched with
    reply = next(r for r in result.records if r.resource == "replies")
    assert {"channel", "thread"} <= set(read_record(ada.lake, reply))
    assert set(result.high_water) == {"slack_history", "slack_replies"}


def test_a_re_pull_past_the_watermark_lands_nothing(
    slack_kit: Kit, ada: Landing
) -> None:
    live, first, lake = ada.live, ada.result, ada.lake
    keys = set(lake.objects)
    again = _land(slack_kit, live, lake, "xoxp-emu-ada", since=first.high_water)
    assert _ids(again, "history") == set()
    assert again.written == 0  # replies re-read each parent, unchanged
    # the parents read again are older than the mark, which never moves back
    assert again.high_water == {"slack_replies": first.high_water["slack_replies"]}
    assert set(lake.objects) == keys
    assert (
        build_source_records(
            again.records, slack_kit.texts, lake, run_id="run-1"
        ).records
        == []
    )


def test_a_posted_message_lands_as_exactly_one_new_record(
    slack_kit: Kit, ada: Landing
) -> None:
    live, first, lake = ada.live, ada.result, ada.lake
    posted = _post(
        live,
        "xoxp-emu-jon",
        channel="#support",
        text="Pinecrest called again: the Oslo sync stopped twice overnight.",
    )
    later = _land(slack_kit, live, lake, "xoxp-emu-ada", since=first.high_water)
    assert [r.record_id for r in later.records if r.written] == [
        f"{SUPPORT}:{posted['ts']}"
    ]
    records = build_source_records(
        later.records, slack_kit.texts, lake, run_id="run-1"
    ).records
    assert [r.source_record_id for r in records] == [f"slack:{SUPPORT}:{posted['ts']}"]


def test_a_posted_reply_lands_as_exactly_one_new_record(
    slack_kit: Kit, ada: Landing
) -> None:
    live, first, lake = ada.live, ada.result, ada.lake
    s8 = _ts(live, "S8")
    posted = _post(
        live,
        "xoxp-emu-ada",
        channel=SUPPORT,
        text="That one is SUP-51, I'll take it.",
        thread_ts=s8,
    )
    later = _land(slack_kit, live, lake, "xoxp-emu-ada", since=first.high_water)
    # the parent's raw record changes (reply_count), and is no unit of replies
    assert {(r.resource, r.record_id) for r in later.records if r.written} == {
        ("replies", f"{SUPPORT}:{posted['ts']}"),
        ("replies", f"{SUPPORT}:{s8}"),
    }
    (record,) = build_source_records(
        later.records, slack_kit.texts, lake, run_id="run-1"
    ).records
    assert record.source_record_id == f"slack:{SUPPORT}:{posted['ts']}"
    assert record.thread_id == f"slack:{SUPPORT}:{s8}"


def test_a_token_lands_only_the_channels_its_person_may_read(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    result = _land(slack_kit, live_emulator, MemoryLake(), "xoxp-emu-jon")
    # public channels without joining them; private ones he is in; not the one he left
    assert _ids(result, "channels") == {GENERAL, SUPPORT, RELEASES, EXTERNAL, LEGACY}
    landed = _ids(result, "history", "replies", "channel_members")
    assert landed and not any(i.startswith((INCIDENT, ESCALATIONS, DM)) for i in landed)
    assert any(i.startswith(RELEASES) for i in _ids(result, "history"))


def test_an_ok_false_body_raises_api_body_error(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    with pytest.raises(APIBodyError) as caught:
        _land(slack_kit, live_emulator, MemoryLake(), "xoxp-emu-kim-public")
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
        auth=ApiAuth(auth_type="bearer", token="xoxp-emu-jon"),
    )
    config = config.model_copy(update={"params": {"channel": INCIDENT}})
    with pytest.raises(APIBodyError) as caught:
        list(APIDataSource(config=config).iter_batches())
    assert caught.value.code == "channel_not_found"


def test_source_records_carry_permalinks_containers_threads_and_person_keys(
    slack_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    landed = ada.result
    workspace = f"{ada.live.base_url}/slack"
    result = build_source_records(
        landed.records, slack_kit.texts, lake, base_url=workspace, run_id="run-1"
    )
    # Slack's own messages (a join, a leave, a conversion, archiving) are no text
    assert sorted(s.reason for s in result.skipped) == [
        f"excluded: subtype is {subtype!r}"
        for subtype in (
            "channel_archive",
            "channel_convert_to_private",
            "channel_join",
            "channel_leave",
        )
    ]
    records = {r.source_record_id: r for r in result.records}
    # a thread's parent is a history unit only; a broadcast reply is one unit
    assert len(records) == 14 + 6 == len(result.records)
    broadcast = records[f"slack:{SUPPORT}:{_ts(ada.live, 'S10')}"]
    assert broadcast.thread_id == f"slack:{SUPPORT}:{_ts(ada.live, 'S5')}"
    s1, s4 = _ts(ada.live, "S1"), _ts(ada.live, "S4")
    reply = records[f"slack:{SUPPORT}:{s4}"]
    assert reply.thread_id == f"slack:{SUPPORT}:{s1}"
    assert reply.author_id == RAJ
    assert reply.author_key == "raj.iyer@orchard-labs.example"
    assert reply.written_at == "2026-10-14T10:00:00.000000Z"
    assert reply.container == {"channel_id": SUPPORT}
    assert reply.source_uri == (
        f"{workspace}/archives/{SUPPORT}/p{s4.replace('.', '')}"
        f"?thread_ts={s1}&cid={SUPPORT}"
    )
    s5 = records[f"slack:{SUPPORT}:{_ts(ada.live, 'S8')}"]
    assert s5.thread_id == s5.source_record_id  # no replies: its own thread
    private = records[f"slack:{INCIDENT}:{_ts(ada.live, 'I4')}"]
    assert private.container == {"channel_id": INCIDENT}
    assert {r.container["channel_id"] for r in records.values()} == ANNS - {GENERAL}
    legacy = next(r for r in records.values() if r.container["channel_id"] == LEGACY)
    # a deactivated author keeps his messages and his person key
    assert legacy.author_key == "otto.klein@orchard-labs.example"

    # the permalink opens the message page, for a member's token only
    page = requests.get(
        private.source_uri or "",
        headers={"Authorization": "Bearer xoxp-emu-ada"},
        timeout=5,
    )
    assert page.status_code == 200 and "Hotfix 3.0.2" in page.text
    hidden = requests.get(
        private.source_uri or "",
        headers={"Authorization": "Bearer xoxp-emu-jon"},
        timeout=5,
    )
    assert hidden.status_code == 404 and "Hotfix" not in hidden.text


def test_source_records_land_through_the_push_resource_on_the_persons_agent(
    slack_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    landed = ada.result
    record = next(
        r
        for r in build_source_records(
            landed.records, slack_kit.texts, lake, run_id="run-1"
        ).records
        if r.author_id == ADA
    )
    model = slack_kit.manifest().require_ingestion_model()
    entities = (
        model.fetch_resource("source_records")
        .cast_document(record.model_dump(mode="json"))
        .entities
    )
    (agent,) = entities["Agent"]
    assert agent == {"agent_id": "ada.holm@orchard-labs.example"}
    (source,) = entities["SourceRecord"]
    assert source["channel_id"] == record.container["channel_id"]
    # when the message was written, not when it was read
    assert record.written_at is not None
    assert source["written_at"] == datetime.fromisoformat(record.written_at)
    assert source["written_at"] != source["retrieved_at"]
    assert "zone_key" not in source and "container" not in source
    ((source, target, props),) = entities[("SourceRecord", "Agent", "wasAttributedTo")]
    assert source["source_record_id"] == record.source_record_id
    assert target["agent_id"] == "ada.holm@orchard-labs.example"
    assert props == {"role": "author"}

    user = next(read_record(lake, r) for r in landed.records if r.resource == "users")
    (person,) = model.fetch_resource("users").cast_document(user).entities["Agent"]
    assert person["agent_id"] == person["email"] == user["profile"]["email"]
    assert person["label"] == user["profile"]["real_name"] == "Ada Holm"
    assert person["title"] == "Support lead"
    assert person["slack_id"] == user["id"]


def test_a_message_without_a_visible_author_writes_no_agent(slack_kit: Kit) -> None:
    record = {
        "source_record_id": "slack:C1:1.0",
        "author_id": "U1",
        "author_key": None,
        "subject": {"key": {"channel_id": "C1"}},
    }
    model = slack_kit.manifest().require_ingestion_model()
    cast = model.fetch_resource("source_records").cast_document(record).entities
    assert "Agent" not in cast
    assert ("SourceRecord", "Agent", "wasAttributedTo") not in cast


def test_every_message_is_posted_in_its_conversation_and_its_episode_knows_it(
    slack_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    landed = ada.result
    records = build_source_records(
        landed.records, slack_kit.texts, lake, run_id="run-1"
    ).records
    model = slack_kit.manifest().require_ingestion_model()
    resource = model.fetch_resource("source_records")
    assert {r.unit for r in records} == {"message", "reply"}
    posted_in: set[str] = set()
    for record in records:
        channel = record.container["channel_id"]
        assert record.subject is not None
        assert record.subject.model_dump() == {
            "vertex_type": "Channel",
            "key": {"channel_id": channel},
            "label": None,
        }
        cast = resource.cast_document(record.model_dump(mode="json")).entities
        ((source, target, _),) = cast[("SourceRecord", "Channel", "postedIn")]
        assert source["source_record_id"] == record.source_record_id
        assert target == {"channel_id": channel}
        # a reference to the conversation, never a write of it
        assert "Channel" not in cast
        posted_in.add(channel)
    assert posted_in <= ANNS and SUPPORT in posted_in
    # a record without a subject writes no edge
    bare = records[0].model_copy(update={"subject": None})
    cast = resource.cast_document(bare.model_dump(mode="json")).entities
    assert ("SourceRecord", "Channel", "postedIn") not in cast
    assert "SourceRecord" in cast

    by_id = {r.source_record_id: r for r in records}
    for episode in build_episodes(records, lake):
        (known,) = episode.known
        channel = by_id[episode.source_id].container["channel_id"]
        assert (known.vertex_type, known.key, known.role, known.label) == (
            "Channel",
            {"channel_id": channel},
            "subject",
            None,
        )


def test_episodes_carry_the_threads_earlier_messages(
    slack_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    landed = ada.result
    records = build_source_records(
        landed.records, slack_kit.texts, lake, run_id="run-1"
    ).records
    episodes = {e.source_id: e for e in build_episodes(records, lake, context_window=5)}
    s4 = episodes[f"slack:{SUPPORT}:{_ts(ada.live, 'S4')}"]
    assert s4.text.startswith("Correction: the sync worker runs build 3.0")
    assert [c.source_id for c in s4.context] == [
        f"slack:{SUPPORT}:{_ts(ada.live, m)}" for m in ("S1", "S2", "S3")
    ]
    assert s4.reference_time == "2026-10-14T10:00:00.000000Z"
    assert s4.metadata["author_key"] == "raj.iyer@orchard-labs.example"
    ambiguous = episodes[f"slack:{SUPPORT}:{_ts(ada.live, 'S8')}"]
    assert ambiguous.context == []
    edited = episodes[f"slack:{SUPPORT}:{_ts(ada.live, 'S9')}"]
    assert edited.text.endswith("linking the two.")


def _cast(kit: Kit, result: LandResult, lake: MemoryLake) -> dict[Any, list[Any]]:
    """Every entity the kit's resources cast from the landed records, by kind;
    vertices without their identity are dropped, as the writer drops them."""
    model = kit.manifest().require_ingestion_model()
    found: dict[Any, list[Any]] = {}
    for item in result.records:
        doc = landed_document(lake, item)
        entities = model.fetch_resource(item.resource).cast_document(doc)
        for kind, docs in entities.entities.items():
            found.setdefault(kind, []).extend(docs)
    return found


def test_slacks_access_data_is_cast_as_its_own_graph_elements(
    slack_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    result = ada.result
    cast = _cast(slack_kit, result, lake)
    accounts = {a["slack_id"]: a for a in cast["SlackAccount"]}
    assert len(accounts) == len(cast["SlackAccount"]) == 9  # one doc per account
    flags = [
        "deleted",
        "is_admin",
        "is_owner",
        "is_primary_owner",
        "is_restricted",
        "is_ultra_restricted",
        "is_bot",
        "is_app_user",
        "is_workflow_bot",
        "is_invited_user",
        "is_stranger",
    ]
    assert all(type(a[f]) is bool for a in accounts.values() for f in flags)
    assert {a["team_id"] for a in accounts.values()} == {SLACK_INSTALLATION}
    assert accounts["U0OTTOKLE"]["deleted"] is True
    assert accounts["U0NOAFISH"]["is_ultra_restricted"] is True
    assert (
        accounts["U0OOPSBOT"]["is_bot"] is True
        and accounts["U0OOPSBOT"]["email"] is None
    )
    channels = {c["channel_id"]: c for c in cast["Channel"] if "is_im" in c}
    assert set(channels) == ANNS
    assert channels[GENERAL]["is_general"] is True
    assert channels[LEGACY]["is_archived"] is True
    assert channels[ESCALATIONS]["is_private"] is True
    assert (channels[GROUP_DM]["is_mpim"], channels[GROUP_DM]["is_private"]) == (
        True,
        True,
    )
    member_of = {
        (a["slack_id"], c["channel_id"])
        for a, c, _ in cast[("SlackAccount", "Channel", "memberOf")]
    }
    assert ("U0TEOALVA", SUPPORT) in member_of and ("U0OOPSBOT", SUPPORT) in member_of
    assert not any(a == "U0OTTOKLE" for a, _ in member_of)  # deactivated: in none
    assert (JON, INCIDENT) not in member_of  # he left it
    assert (JON, RELEASES) not in member_of  # he reads it without joining
    assert {g["handle"] for g in cast["UserGroup"]} == {
        "support-team",
        "incident-responders",
    }
    in_group = {
        (a["slack_id"], g["usergroup_id"])
        for a, g, _ in cast[("SlackAccount", "UserGroup", "inGroup")]
    }
    assert ("U0LEAHNOV", "S0INCIDENT") in in_group
    account_of = {
        (a["slack_id"], p["agent_id"])
        for a, p, _ in cast[("SlackAccount", "Agent", "accountOf")]
    }
    assert (RAJ, "raj.iyer@orchard-labs.example") in account_of
    assert not any(a == "U0OOPSBOT" for a, _ in account_of)  # no email, no Agent


def test_a_bot_token_lands_only_its_conversations(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    with pytest.raises(APIBodyError) as caught:
        _land(slack_kit, live_emulator, MemoryLake(), "xoxb-emu-ops")
    # it is listed public channels it is not in; their history is not_in_channel,
    # so a bot ingests only once it is in every conversation
    assert caught.value.code == "not_in_channel"


def test_a_deactivated_token_lands_nothing(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    with pytest.raises(APIBodyError) as caught:
        _land(slack_kit, live_emulator, MemoryLake(), "xoxp-emu-otto")
    assert caught.value.code == "account_inactive"


def test_the_cli_lands_slack_with_no_authorization_output(
    live_emulator: LiveEmulator, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SLACK_SOURCE_TOKEN", "xoxp-emu-ada")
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
        ],
    )
    assert result.exit_code == 0, result.output
    rows = landed_records(
        index_config(FileLake(tmp_path / "lake"), SLACK_INSTALLATION, "slack"),
        installation=SLACK_INSTALLATION,
        kit="slack",
    )
    assert {"channel_members", "usergroups", "usergroup_members"} <= {
        r.resource for r in rows
    }
    assert sorted(p.name for p in tmp_path.iterdir()) == ["lake"]


# --- run stamps, presets, subtypes, one doc per identity ----------------------------

FLAGS_AND_STAMPS = {
    "SlackAccount": "slack_id",
    "Channel": "channel_id",
    "UserGroup": "usergroup_id",
}


def _world_at(start: str, **changes: Any) -> World:
    raw = load_world(WORLDS / "access.yaml").model_dump(mode="json")
    raw["start"] = start
    raw.update(changes)
    return World.model_validate(raw)


def test_a_membership_a_later_run_no_longer_lands_goes_stale(slack_kit: Kit) -> None:
    with serve(create_app(_world_at("2026-10-15T10:00:00Z"))) as live:
        lake = MemoryLake()
        first = _land(slack_kit, live, lake, "xoxp-emu-ada")
        live.emulator.set_time(datetime(2026, 10, 15, 18, 0, tzinfo=UTC))  # Jon left
        second = _land(slack_kit, live, lake, "xoxp-emu-ada")
    assert len({r.run_at for r in first.records}) == 1  # one stamp per run
    before, after = _cast(slack_kit, first, lake), _cast(slack_kit, second, lake)

    def incident(cast: dict[Any, list[Any]]) -> str:
        (channel,) = [c for c in cast["Channel"] if c["channel_id"] == INCIDENT]
        return channel["members_seen_at"]

    (stale,) = [
        props
        for account, channel, props in before[("SlackAccount", "Channel", "memberOf")]
        if (account["slack_id"], channel["channel_id"]) == (JON, INCIDENT)
    ]
    assert stale["seen_at"] == incident(before) == "2026-10-15T10:00:00.000000Z"
    assert incident(after) == "2026-10-15T18:00:00.000000Z" != stale["seen_at"]
    assert (JON, INCIDENT) not in {
        (a["slack_id"], c["channel_id"])
        for a, c, _ in after[("SlackAccount", "Channel", "memberOf")]
    }
    current = {
        p["seen_at"] for _, c, p in after[("SlackAccount", "Channel", "memberOf")]
    }
    assert current == {incident(after)}


def test_a_container_whose_list_is_empty_is_stamped(slack_kit: Kit) -> None:
    groups = load_world(WORLDS / "access.yaml").model_dump(mode="json")["user_groups"]
    groups.append(
        {"id": "S0EMPTY01", "handle": "nobody", "name": "Nobody", "members": []}
    )
    with serve(
        create_app(_world_at("2026-10-16T09:00:00Z", user_groups=groups))
    ) as live:
        lake = MemoryLake()
        result = _land(slack_kit, live, lake, "xoxp-emu-ada")
    cast = _cast(slack_kit, result, lake)
    (empty,) = [g for g in cast["UserGroup"] if g["usergroup_id"] == "S0EMPTY01"]
    assert empty["members_seen_at"] == "2026-10-16T09:00:00.000000Z"
    assert not any(
        g["usergroup_id"] == "S0EMPTY01"
        for _, g, _ in cast[("SlackAccount", "UserGroup", "inGroup")]
    )


def test_the_kit_lands_with_exactly_the_presets_documented_scopes(
    slack_kit: Kit, live_emulator: LiveEmulator
) -> None:
    import yaml

    presets = yaml.safe_load(
        (KITS / "slack" / "connections" / "presets.yaml").read_text()
    )
    describe = " ".join(presets["sources"][0]["describe"].split())
    listed = describe.split("Scopes: ", 1)[1].split(". ", 1)[0]
    scopes = [s.strip() for s in listed.split(",")]
    assert "users:read.email" in scopes and "im:history" in scopes
    token = live_emulator.emulator.issue("ada", scopes)
    result = _land(slack_kit, live_emulator, MemoryLake(), token.value)
    assert DM not in _ids(result, "channels") and GROUP_DM in _ids(result, "channels")


def test_only_slacks_system_subtypes_are_skipped(slack_kit: Kit) -> None:
    lake = MemoryLake()
    rows = [
        {
            "channel": SUPPORT,
            "ts": "1792141200.000001",
            "user": ADA,
            "text": "Hi.",
            "subtype": subtype,
        }
        for subtype in (
            "bot_message",
            "file_share",
            "me_message",
            "channel_join",
            "group_leave",
        )
    ]
    landed = []
    for index, row in enumerate(rows):
        row = {**row, "ts": f"17921412{index:02d}.000001"}
        data = canonical_bytes(row)
        digest = hashlib.sha256(data).hexdigest()
        rid = f"{SUPPORT}:{row['ts']}"
        (key,) = lake.put_batch(
            segment_prefix(SLACK_INSTALLATION, "slack", "history", "run-1"), [data]
        )
        landed.append(
            LandedRecord(
                installation=SLACK_INSTALLATION,
                kit="slack",
                resource="history",
                connector="slack_history",
                record_id=rid,
                lake_key=key,
                record_hash=digest,
                retrieved_at=datetime(2026, 10, 16, tzinfo=UTC),
                run_at=datetime(2026, 10, 16, tzinfo=UTC),
                written=True,
            )
        )
    result = build_source_records(landed, slack_kit.texts, lake, run_id="run-1")
    assert len(result.records) == 3
    assert sorted(s.reason for s in result.skipped) == [
        "excluded: subtype is 'channel_join'",
        "excluded: subtype is 'group_leave'",
    ]


def test_native_access_types_are_cast_once_per_identity_and_never_as_stubs(
    slack_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    cast = _cast(slack_kit, ada.result, lake)
    for kind, identity in FLAGS_AND_STAMPS.items():
        ids = [d[identity] for d in cast[kind]]
        assert len(ids) == len(set(ids)), kind
        assert all(set(d) - {identity} for d in cast[kind]), kind


def test_each_message_and_reply_record_has_its_conversation_as_container(
    slack_kit: Kit, ada: Landing
) -> None:
    assert slack_kit.content_resources == {"history", "replies"}
    lake = ada.lake
    landed = ada.result

    containers = record_containers(slack_kit, landed.records, lake)
    containers = {
        ref: c for ref, c in containers.items() if ref[0] in {"history", "replies"}
    }

    content = [r for r in landed.records if r.resource in {"history", "replies"}]
    assert content
    # system messages and a thread's parent among its replies are no text
    # unit, yet still have their conversation
    assert containers == {
        (r.resource, r.record_id): {"channel_id": r.record_id.split(":")[0]}
        for r in content
    }
    assert {c["channel_id"] for c in containers.values() if c} == ANNS - {GENERAL}


def test_each_conversation_and_membership_record_is_in_its_conversation(
    slack_kit: Kit, ada: Landing
) -> None:
    assert slack_kit.contained_resources == {
        "history",
        "replies",
        "channels",
        "channel_members",
    }
    lake = ada.lake
    landed = ada.result

    containers = record_containers(slack_kit, landed.records, lake)

    native = [
        r for r in landed.records if r.resource in {"channels", "channel_members"}
    ]
    assert {r.resource for r in native} == {"channels", "channel_members"}
    for r in native:
        channel = r.record_id.split(":")[0]
        assert containers[(r.resource, r.record_id)] == {"channel_id": channel}
    # people stay out: they have no container
    assert not any(ref[0] == "users" for ref in containers)
