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
from graflo_sources.emulator.world import load_world, packaged_worlds

API = "/slack/api"
SUPPORT, INCIDENT = "C0SUPPORT1", "C0INCP2001"
BOTH = {"types": "public_channel,private_channel"}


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
    assert {c["id"]: c["is_private"] for c in ann} == {SUPPORT: False, INCIDENT: True}
    assert [c["id"] for c in jonas] == [SUPPORT]
    public = _get(client, "conversations.list", "xoxp-emu-ann")["channels"]
    assert [c["id"] for c in public] == [SUPPORT]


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
    assert len(seen) == 5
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
    assert len(stamps(oldest=s7)) == 2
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
