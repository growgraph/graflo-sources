"""The Slack façade: envelopes, scopes, visibility, paging, windows, posting, the message page."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from graflo_sources.emulator.app import create_app
from graflo_sources.emulator.facades.slack import (
    TOKEN_COOKIE,
    parse_ts,
    permalink_ts,
    slack_ts,
)
from graflo_sources.emulator.state import Faults
from graflo_sources.emulator.world import World, load_world, packaged_worlds

API = "/slack/api"
SUPPORT, INCIDENT = "C0SUPPORT1", "C0INCP2001"
GENERAL, RELEASES, ESCALATIONS = "C0GENERAL1", "C0RELEASE1", "C0ESCALAT1"
EXTERNAL, LEGACY, DM, GROUP_DM = "C0EXTBRK01", "C0P100OLD1", "D0RAVIMEI1", "G0ARMMPIM1"
BOTH = {"types": "public_channel,private_channel"}
EVERY = {"types": "public_channel,private_channel,mpim,im"}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(load_world(name="support"))) as c:
        yield c


def _get(client: TestClient, method: str, token: str, **params: Any) -> dict[str, Any]:
    response = client.get(f"{API}/{method}", params=params, headers=bearer(token))
    assert response.status_code == 200, response.text
    return response.json()


def _ts(client: TestClient, message_id: str) -> str:
    emulator = client.app.state.emulator  # type: ignore[attr-defined]
    (view,) = [m for m in emulator.messages() if m.id == message_id]
    return slack_ts(view.created_at)


def test_the_support_world_is_packaged() -> None:
    assert {"larkspur", "support"} <= set(packaged_worlds())
    with pytest.raises(ValueError, match="no packaged world"):
        load_world(name="nowhere")


def test_ts_round_trips_and_permalinks_carry_its_digits() -> None:
    t = parse_ts("1792141200.000123", "invalid_ts_oldest")
    assert slack_ts(t) == "1792141200.000123"
    assert permalink_ts("p1792141200000123") == "1792141200.000123"
    assert permalink_ts("1792141200000123") is None


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({}, "not_authed"),
        (bearer("xoxp-nope"), "invalid_auth"),
    ],
)
def test_auth_failures_are_ok_false_with_http_200(
    client: TestClient, headers: dict[str, str], code: str
) -> None:
    response = client.get(f"{API}/users.list", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"ok": False, "error": code}


def test_a_missing_scope_names_the_scope_needed(client: TestClient) -> None:
    body = _get(client, "conversations.list", "xoxp-emu-mei-public", **BOTH)
    assert body == {"ok": False, "error": "missing_scope", "needed": "groups:read"}
    assert _get(client, "conversations.list", "xoxp-emu-mei-public")["ok"] is True


def test_a_private_channel_is_listed_to_its_members_only(client: TestClient) -> None:
    ann = _get(client, "conversations.list", "xoxp-emu-ann", **BOTH)["channels"]
    jonas = _get(client, "conversations.list", "xoxp-emu-jonas", **BOTH)["channels"]
    assert {c["id"]: c["is_private"] for c in ann} == {
        GENERAL: False,
        SUPPORT: False,
        INCIDENT: True,
        RELEASES: False,
        ESCALATIONS: True,
        EXTERNAL: True,
        LEGACY: False,
    }
    # Jonas left the incident channel; the escalations channel was made private
    assert [c["id"] for c in jonas] == [GENERAL, SUPPORT, RELEASES, EXTERNAL, LEGACY]
    public = _get(client, "conversations.list", "xoxp-emu-ann")["channels"]
    assert [c["id"] for c in public] == [GENERAL, SUPPORT, RELEASES, LEGACY]


def test_a_channel_the_token_cannot_see_is_not_found(client: TestClient) -> None:
    for method, extra in (
        ("conversations.history", {}),
        ("conversations.members", {}),
        ("conversations.replies", {"ts": "1792141200.000000"}),
    ):
        body = _get(client, method, "xoxp-emu-jonas", channel=INCIDENT, **extra)
        assert body == {"ok": False, "error": "channel_not_found"}, method
    unknown = _get(client, "conversations.history", "xoxp-emu-ann", channel="C0NOPE")
    assert unknown["error"] == "channel_not_found"


def test_history_is_top_level_newest_first_and_pages_by_cursor(
    client: TestClient,
) -> None:
    seen: list[dict[str, Any]] = []
    cursor = ""
    while True:
        body = _get(
            client,
            "conversations.history",
            "xoxp-emu-ann",
            channel=SUPPORT,
            limit=2,
            cursor=cursor,
        )
        seen.extend(body["messages"])
        cursor = body["response_metadata"]["next_cursor"]
        assert body["has_more"] is bool(cursor)
        if not cursor:
            break
    assert (
        len(seen) == 6
    )  # with the reply also sent to the channel; not the deleted one
    broadcast = next(m for m in seen if m.get("subtype") == "thread_broadcast")
    assert broadcast["thread_ts"] == _ts(client, "S5")
    assert "Wrong channel" not in {m["text"] for m in seen}
    stamps = [m["ts"] for m in seen]
    assert stamps == sorted(stamps, reverse=True)
    parent = next(m for m in seen if m["ts"] == _ts(client, "S1"))
    assert parent["thread_ts"] == parent["ts"]
    assert parent["reply_count"] == 3
    assert parent["reply_users"] == ["U0ANNBECK", "U0RAVIMEN"]
    assert parent["latest_reply"] == _ts(client, "S4")
    alone = next(m for m in seen if m["ts"] == _ts(client, "S8"))
    assert "thread_ts" not in alone and "reply_count" not in alone
    edited = next(m for m in seen if m["ts"] == _ts(client, "S9"))
    assert edited["edited"]["ts"] > edited["ts"]


def test_oldest_and_latest_are_exclusive_unless_inclusive(client: TestClient) -> None:
    s7, s8 = _ts(client, "S7"), _ts(client, "S8")

    def stamps(**window: Any) -> list[str]:
        body = _get(
            client, "conversations.history", "xoxp-emu-ann", channel=SUPPORT, **window
        )
        return [m["ts"] for m in body["messages"]]

    assert stamps(oldest=s7, latest=s8) == []
    assert stamps(oldest=s7, latest=s8, inclusive=True) == [s8, s7]
    assert len(stamps(oldest=s7)) == 3
    bad = _get(
        client, "conversations.history", "xoxp-emu-ann", channel=SUPPORT, oldest="x"
    )
    assert bad == {"ok": False, "error": "invalid_ts_oldest"}


def test_replies_return_the_parent_then_replies_in_the_window(
    client: TestClient,
) -> None:
    s1, s3 = _ts(client, "S1"), _ts(client, "S3")
    whole = _get(
        client, "conversations.replies", "xoxp-emu-ann", channel=SUPPORT, ts=s1
    )["messages"]
    assert [m["ts"] for m in whole] == [
        _ts(client, m) for m in ("S1", "S2", "S3", "S4")
    ]
    assert all(m["thread_ts"] == s1 for m in whole)
    assert whole[1]["parent_user_id"] == "U0JONASWB"
    by_reply = _get(
        client, "conversations.replies", "xoxp-emu-ann", channel=SUPPORT, ts=s3
    )["messages"]
    assert by_reply == whole
    late = _get(
        client,
        "conversations.replies",
        "xoxp-emu-ann",
        channel=SUPPORT,
        ts=s1,
        oldest=s3,
    )["messages"]
    assert [m["ts"] for m in late] == [s1, _ts(client, "S4")]
    missing = _get(
        client, "conversations.replies", "xoxp-emu-ann", channel=SUPPORT, ts="1.0"
    )
    assert missing["error"] == "thread_not_found"


def test_members_and_users_carry_ids_and_emails_by_scope(client: TestClient) -> None:
    members = _get(client, "conversations.members", "xoxp-emu-ann", channel=INCIDENT)
    assert members["members"] == ["U0ANNBECK", "U0RAVIMEN", "U0MEITANA"]
    with_email = _get(client, "users.list", "xoxp-emu-ann")["members"]
    assert with_email[0]["profile"]["email"] == "ann.becker@kestrel-pumps.example"
    assert all("email" not in m["profile"] for m in with_email if m["is_bot"])
    without = _get(client, "users.list", "xoxp-emu-lena")["members"]
    assert all("email" not in m["profile"] for m in without)


def test_a_posted_message_is_readable_past_every_earlier_ts(
    client: TestClient,
) -> None:
    before = _get(client, "conversations.history", "xoxp-emu-ann", channel=SUPPORT)
    newest = before["messages"][0]["ts"]
    response = client.post(
        f"{API}/chat.postMessage",
        data={"channel": "#support", "text": "Berlin pump restarted."},
        headers=bearer("xoxp-emu-jonas"),
    )
    posted = response.json()
    assert posted["ok"] is True and posted["channel"] == SUPPORT
    assert posted["message"]["user"] == "U0JONASWB"
    after = _get(
        client, "conversations.history", "xoxp-emu-ann", channel=SUPPORT, oldest=newest
    )
    assert [m["ts"] for m in after["messages"]] == [posted["ts"]]
    writes = client.get("/_emu/writes").json()
    assert writes[-1]["route"] == "POST chat.postMessage"

    reply = client.post(
        f"{API}/chat.postMessage",
        json={"channel": SUPPORT, "text": "Confirmed.", "thread_ts": posted["ts"]},
        headers=bearer("xoxp-emu-ann"),
    ).json()
    assert reply["message"]["thread_ts"] == posted["ts"]
    assert reply["ts"] > posted["ts"]


@pytest.mark.parametrize(
    ("token", "body", "code"),
    [
        ("xoxp-emu-lena", {"channel": SUPPORT, "text": "hi"}, "missing_scope"),
        ("xoxp-emu-jonas", {"channel": INCIDENT, "text": "hi"}, "channel_not_found"),
        ("xoxp-emu-ann", {"channel": SUPPORT, "text": " "}, "no_text"),
        (
            "xoxp-emu-ann",
            {"channel": SUPPORT, "text": "hi", "thread_ts": "1.0"},
            "thread_not_found",
        ),
    ],
)
def test_a_refused_post_is_ok_false_and_not_recorded(
    client: TestClient, token: str, body: dict[str, str], code: str
) -> None:
    response = client.post(f"{API}/chat.postMessage", json=body, headers=bearer(token))
    assert response.status_code == 200
    assert response.json()["error"] == code
    assert client.get("/_emu/writes").json() == []


def test_posting_where_the_person_is_no_member_is_not_in_channel() -> None:
    world = load_world(name="support")
    support = world.container(SUPPORT)
    assert support is not None
    support.members.remove("jonas")
    with TestClient(create_app(world)) as client:
        response = client.post(
            f"{API}/chat.postMessage",
            json={"channel": SUPPORT, "text": "hi"},
            headers=bearer("xoxp-emu-jonas"),
        )
        assert response.json() == {"ok": False, "error": "not_in_channel"}


def test_ratelimited_is_http_429_with_retry_after(client: TestClient) -> None:
    client.app.state.emulator.set_faults(  # type: ignore[attr-defined]
        Faults(rate_limit_count=1, retry_after_s=7)
    )
    response = client.get(f"{API}/users.list", headers=bearer("xoxp-emu-ann"))
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "7"
    assert response.json() == {"ok": False, "error": "ratelimited"}


def test_the_message_page_shows_the_thread_to_a_reader_of_the_channel(
    client: TestClient,
) -> None:
    i2 = _ts(client, "I2")
    page = f"/slack/archives/{INCIDENT}/p{i2.replace('.', '')}"
    shown = client.get(page, headers=bearer("xoxp-emu-ravi"))
    assert shown.status_code == 200
    assert "text/html" in shown.headers["content-type"]
    assert "#incident-p200" in shown.text and "pressure sensor debounce" in shown.text
    assert "Opening this channel" in shown.text  # the thread's parent
    assert client.get(page).status_code == 401
    hidden = client.get(page, headers=bearer("xoxp-emu-jonas"))
    assert hidden.status_code == 404 and "debounce" not in hidden.text
    assert (
        client.get(f"/slack/archives/{INCIDENT}/p1", headers=bearer("xoxp-emu-ann"))
    ).status_code == 404


def test_signin_sets_the_cookie_the_page_reads(client: TestClient) -> None:
    page = f"/slack/archives/{SUPPORT}/p{_ts(client, 'S5').replace('.', '')}"
    response = client.get(
        "/slack/signin",
        params={"token": "xoxp-emu-jonas", "next": page},
        follow_redirects=False,
    )
    assert response.status_code == 303 and response.headers["location"] == page
    assert TOKEN_COOKIE in response.cookies
    shown = client.get(page)
    assert shown.status_code == 200 and "Berlin pump is down again" in shown.text
    assert client.get("/slack/signin", params={"token": "xoxp-nope"}).status_code == 401


def test_the_slack_facade_serves_over_the_default_world_too() -> None:
    with TestClient(create_app()) as client:
        body = _get(client, "conversations.list", "emu-ada")
        assert body == {
            "ok": False,
            "error": "missing_scope",
            "needed": "channels:read",
        }


# --- Slack's own access rules ---------------------------------------------------


def _ids(client: TestClient, token: str, **params: Any) -> list[str]:
    body = _get(client, "conversations.list", token, **params)
    assert body["ok"] is True, body
    return [c["id"] for c in body["channels"]]


def _history(client: TestClient, token: str, channel: str) -> dict[str, Any]:
    return _get(client, "conversations.history", token, channel=channel)


def _client_at(start: str) -> TestClient:
    raw = load_world(name="support").model_dump(mode="json")
    raw["start"] = start
    return TestClient(create_app(World.model_validate(raw)))


def test_users_carry_their_role_flags_and_only_slack_accounts_are_listed(
    client: TestClient,
) -> None:
    users = {
        m["name"]: m for m in _get(client, "users.list", "xoxp-emu-ann")["members"]
    }
    assert set(users) == {
        "ann",
        "ravi",
        "mei",
        "jonas",
        "lena",
        "olaf",
        "tomas",
        "nora",
        "opsbot",
    }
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
    assert all(type(u[f]) is bool for u in users.values() for f in flags)
    on = {name: {f for f in flags if u[f]} for name, u in users.items()}
    assert on == {
        "ann": {"is_admin", "is_owner", "is_primary_owner"},
        "ravi": set(),
        "mei": set(),
        "jonas": set(),
        "lena": {"is_admin"},
        "olaf": {"deleted"},
        "tomas": {"is_restricted"},
        "nora": {"is_restricted", "is_ultra_restricted"},
        "opsbot": {"is_bot"},
    }
    assert {u["team_id"] for u in users.values()} == {"T0KESTREL"}


def test_a_deactivated_accounts_token_is_account_inactive(client: TestClient) -> None:
    for method, params in (
        ("users.list", {}),
        ("conversations.list", {}),
        ("conversations.history", {"channel": LEGACY}),
    ):
        body = _get(client, method, "xoxp-emu-olaf", **params)
        assert body == {"ok": False, "error": "account_inactive"}, method


def test_a_deactivated_author_is_in_no_conversation_and_their_messages_stay(
    client: TestClient,
) -> None:
    members = _get(client, "conversations.members", "xoxp-emu-ann", channel=LEGACY)
    assert members["members"] == ["U0ANNBECK", "U0RAVIMEN"]
    texts = [m["text"] for m in _history(client, "xoxp-emu-ann", LEGACY)["messages"]]
    assert "P-100 support ends this month; new tickets go to #support." in texts


def test_a_full_member_reads_a_public_channel_without_joining(
    client: TestClient,
) -> None:
    info = _get(client, "conversations.info", "xoxp-emu-jonas", channel=RELEASES)
    assert info["channel"]["is_member"] is False
    (message,) = _history(client, "xoxp-emu-jonas", RELEASES)["messages"]
    assert message["text"].startswith("Release notes for Juniper")


def test_guests_read_only_their_channels(client: TestClient) -> None:
    assert _ids(client, "xoxp-emu-tomas", **EVERY) == [SUPPORT]
    assert _ids(client, "xoxp-emu-nora", **EVERY) == [EXTERNAL]
    for channel in (RELEASES, GENERAL, INCIDENT):
        body = _history(client, "xoxp-emu-tomas", channel)
        assert body == {"ok": False, "error": "channel_not_found"}, channel
    assert len(_history(client, "xoxp-emu-tomas", SUPPORT)["messages"]) >= 5


def test_owners_and_admins_read_nothing_through_their_role(
    client: TestClient,
) -> None:
    assert _history(client, "xoxp-emu-lena", INCIDENT) == {
        "ok": False,
        "error": "channel_not_found",
    }
    assert _history(client, "xoxp-emu-ann", DM) == {
        "ok": False,
        "error": "channel_not_found",
    }
    assert DM not in _ids(client, "xoxp-emu-ann", **EVERY)
    dm = _history(client, "xoxp-emu-ravi", DM)["messages"]
    assert [m["text"] for m in dm][-1].startswith("Can you double-check")


def test_a_user_group_grants_no_channel(client: TestClient) -> None:
    groups = _get(
        client,
        "usergroups.list",
        "xoxp-emu-ann",
        include_users=True,
        include_count=True,
    )["usergroups"]
    responders = next(g for g in groups if g["handle"] == "incident-responders")
    assert "U0LENAHOF" in responders["users"]
    assert responders["prefs"]["channels"] == [INCIDENT]
    assert responders["user_count"] == 4
    users = _get(
        client, "usergroups.users.list", "xoxp-emu-ann", usergroup=responders["id"]
    )
    assert users["users"] == responders["users"]
    assert _history(client, "xoxp-emu-lena", INCIDENT)["error"] == "channel_not_found"
    unknown = _get(client, "usergroups.users.list", "xoxp-emu-ann", usergroup="S0NOPE")
    assert unknown == {"ok": False, "error": "no_such_subteam"}
    missing = _get(client, "usergroups.list", "xoxp-emu-mei-public")
    assert missing["error"] == "missing_scope"


def test_a_bot_reads_only_the_conversations_it_is_in(client: TestClient) -> None:
    listed = _get(client, "conversations.list", "xoxb-emu-ops", **BOTH)["channels"]
    assert {c["id"]: c["is_member"] for c in listed} == {
        GENERAL: False,
        SUPPORT: True,
        RELEASES: False,
        LEGACY: False,
    }
    assert _history(client, "xoxb-emu-ops", SUPPORT)["ok"] is True
    assert _history(client, "xoxb-emu-ops", RELEASES) == {
        "ok": False,
        "error": "not_in_channel",
    }
    assert _history(client, "xoxb-emu-ops", INCIDENT) == {
        "ok": False,
        "error": "channel_not_found",
    }


def test_conversation_types_need_their_own_scope_and_dms_their_membership(
    client: TestClient,
) -> None:
    ravi = _get(client, "conversations.list", "xoxp-emu-ravi", types="im,mpim")
    kinds = {
        c["id"]: (c["is_im"], c["is_mpim"], c["is_private"]) for c in ravi["channels"]
    }
    assert kinds == {DM: (True, False, True), GROUP_DM: (False, True, True)}
    (dm,) = [c for c in ravi["channels"] if c["is_im"]]
    assert dm["user"] == "U0MEITANA" and "name" not in dm
    assert _ids(client, "xoxp-emu-ann", types="im,mpim") == [GROUP_DM]
    refused = _get(client, "conversations.list", "xoxp-emu-mei-public", types="im")
    assert refused == {"ok": False, "error": "missing_scope", "needed": "im:read"}
    bad = _get(client, "conversations.list", "xoxp-emu-ann", types="dm")
    assert bad["error"] == "invalid_types"


def test_an_archived_channel_stays_readable_and_takes_no_post(
    client: TestClient,
) -> None:
    info = _get(client, "conversations.info", "xoxp-emu-ann", channel=LEGACY)
    assert info["channel"]["is_archived"] is True
    assert LEGACY not in _ids(client, "xoxp-emu-ann", exclude_archived=True)
    subtypes = [
        m.get("subtype") for m in _history(client, "xoxp-emu-ann", LEGACY)["messages"]
    ]
    assert "channel_archive" in subtypes
    posted = client.post(
        f"{API}/chat.postMessage",
        json={"channel": LEGACY, "text": "Still here?"},
        headers=bearer("xoxp-emu-ann"),
    )
    assert posted.json() == {"ok": False, "error": "is_archived"}


def test_the_general_channel_is_flagged(client: TestClient) -> None:
    info = _get(client, "conversations.info", "xoxp-emu-mei", channel=GENERAL)
    assert info["channel"]["is_general"] is True
    other = _get(client, "conversations.info", "xoxp-emu-mei", channel=SUPPORT)
    assert other["channel"]["is_general"] is False
    hidden = _get(client, "conversations.info", "xoxp-emu-jonas", channel=INCIDENT)
    assert hidden == {"ok": False, "error": "channel_not_found"}


def test_users_conversations_lists_a_users_memberships_the_caller_may_see(
    client: TestClient,
) -> None:
    mine = _get(client, "users.conversations", "xoxp-emu-ravi", **EVERY)
    assert {c["id"] for c in mine["channels"]} == {
        GENERAL,
        SUPPORT,
        INCIDENT,
        RELEASES,
        ESCALATIONS,
        LEGACY,
        DM,
        GROUP_DM,
    }
    seen = _get(
        client, "users.conversations", "xoxp-emu-ann", user="U0RAVIMEN", **EVERY
    )
    # Ann shares neither Ravi's DM with Mei nor any guest-only channel
    assert {c["id"] for c in seen["channels"]} == {
        GENERAL,
        SUPPORT,
        INCIDENT,
        RELEASES,
        ESCALATIONS,
        LEGACY,
        GROUP_DM,
    }
    unknown = _get(client, "users.conversations", "xoxp-emu-ann", user="U0NOPE")
    assert unknown["error"] == "user_not_found"


def test_a_conversion_to_private_closes_the_whole_history_to_non_members() -> None:
    with _client_at("2026-10-15T11:00:00Z") as before:
        (message,) = _history(before, "xoxp-emu-jonas", ESCALATIONS)["messages"]
        assert message["text"].startswith("Brookmere asked for a call")
        before.post("/_emu/clock", json={"set": "2026-10-15T14:00:00Z"})
        assert _history(before, "xoxp-emu-jonas", ESCALATIONS) == {
            "ok": False,
            "error": "channel_not_found",
        }
        member = _history(before, "xoxp-emu-ravi", ESCALATIONS)["messages"]
        assert [m.get("subtype") for m in member] == [
            None,
            "channel_convert_to_private",
            None,
        ]
        info = _get(before, "conversations.info", "xoxp-emu-ravi", channel=ESCALATIONS)
        assert info["channel"]["is_private"] is True


def test_a_member_who_leaves_a_private_channel_loses_its_history() -> None:
    with _client_at("2026-10-15T10:00:00Z") as during:
        assert _history(during, "xoxp-emu-jonas", INCIDENT)["ok"] is True
        members = _get(
            during, "conversations.members", "xoxp-emu-ann", channel=INCIDENT
        )
        assert "U0JONASWB" in members["members"]
        during.post("/_emu/clock", json={"set": "2026-10-15T18:00:00Z"})
        assert _history(during, "xoxp-emu-jonas", INCIDENT) == {
            "ok": False,
            "error": "channel_not_found",
        }
        members = _get(
            during, "conversations.members", "xoxp-emu-ann", channel=INCIDENT
        )
        assert "U0JONASWB" not in members["members"]
        events = [
            (m["subtype"], m["user"])
            for m in _history(during, "xoxp-emu-ann", INCIDENT)["messages"]
            if "subtype" in m
        ]
        assert events == [("channel_leave", "U0JONASWB"), ("channel_join", "U0JONASWB")]


def test_an_app_installation_reads_no_channel_it_is_not_in(client: TestClient) -> None:
    emulator = client.app.state.emulator  # type: ignore[attr-defined]
    token = emulator.issue(
        None, ["channels:read", "channels:history"], kind="installation"
    ).value
    assert SUPPORT in _ids(client, token)
    assert _history(client, token, SUPPORT) == {"ok": False, "error": "not_in_channel"}


@pytest.mark.parametrize("flag", ["app_user", "invited", "stranger", "workflow_bot"])
def test_only_full_members_read_public_channels_without_joining(flag: str) -> None:
    raw = load_world(name="support").model_dump(mode="json")
    jonas = next(p for p in raw["people"] if p["key"] == "jonas")
    jonas["slack"][flag] = True
    with TestClient(create_app(World.model_validate(raw))) as client:
        assert _history(client, "xoxp-emu-jonas", RELEASES)["ok"] is False
        assert _history(client, "xoxp-emu-jonas", SUPPORT)["ok"] is True  # a member


def test_a_guest_cannot_be_in_a_user_group() -> None:
    raw = load_world(name="support").model_dump(mode="json")
    raw["user_groups"][0]["members"].append("tomas")
    with pytest.raises(ValueError, match="guest tomas cannot be in a user group"):
        World.model_validate(raw)


def test_a_deleted_message_is_gone_and_a_broadcast_is_in_its_thread(
    client: TestClient,
) -> None:
    texts = [m["text"] for m in _history(client, "xoxp-emu-ann", SUPPORT)["messages"]]
    assert "Wrong channel, sorry." not in texts
    thread = _get(
        client,
        "conversations.replies",
        "xoxp-emu-ann",
        channel=SUPPORT,
        ts=_ts(client, "S5"),
    )["messages"]
    assert [m.get("subtype") for m in thread] == [None, None, "thread_broadcast"]
    with _client_at("2026-10-15T11:05:30Z") as before:
        texts = [
            m["text"] for m in _history(before, "xoxp-emu-ann", SUPPORT)["messages"]
        ]
        assert "Wrong channel, sorry." in texts


def test_the_channel_page_shows_the_conversation_to_its_readers(
    client: TestClient,
) -> None:
    page = f"/slack/archives/{INCIDENT}"
    shown = client.get(page, headers=bearer("xoxp-emu-ravi"))
    assert shown.status_code == 200 and "text/html" in shown.headers["content-type"]
    assert "<h1>#incident-p200</h1>" in shown.text
    opening = shown.text.index("Opening this channel")
    reply = shown.text.index("pressure sensor debounce")
    assert opening < reply  # the reply is folded under its parent
    assert '<ol class="replies">' in shown.text[opening:reply]
    i2 = _ts(client, "I2")
    assert f'href="/slack/archives/{INCIDENT}/p{i2.replace(".", "")}"' in shown.text
    assert client.get(page).status_code == 401
    hidden = client.get(page, headers=bearer("xoxp-emu-jonas"))
    assert hidden.status_code == 404 and "debounce" not in hidden.text
    absent = client.get("/slack/archives/C0NOPE", headers=bearer("xoxp-emu-ann"))
    assert absent.status_code == 404 and absent.text == hidden.text


def test_a_guest_opens_only_their_channel_pages(client: TestClient) -> None:
    support = client.get(f"/slack/archives/{SUPPORT}", headers=bearer("xoxp-emu-tomas"))
    assert support.status_code == 200 and "Berlin pump is down again" in support.text
    incident = client.get(
        f"/slack/archives/{INCIDENT}", headers=bearer("xoxp-emu-tomas")
    )
    assert incident.status_code == 404 and "debounce" not in incident.text


def test_signin_opens_the_channel_page(client: TestClient) -> None:
    page = f"/slack/archives/{SUPPORT}"
    response = client.get(
        "/slack/signin",
        params={"token": "xoxp-emu-jonas", "next": page},
        follow_redirects=False,
    )
    assert response.status_code == 303 and response.headers["location"] == page
    assert "Berlin pump is down again" in client.get(page).text
