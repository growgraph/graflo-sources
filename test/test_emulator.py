"""The emulator: auth, permissions, paging, faults, rate tiers, writes, webhooks, OAuth, apps."""

from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from graflo_sources.emulator.app import MALFORMED_BODY, create_app
from graflo_sources.emulator.jwt import mint_rs256
from graflo_sources.emulator.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, verify
from graflo_sources.emulator.state import Emulator, Faults, iso
from graflo_sources.emulator.world import World, load_world

WORLDS = Path(__file__).resolve().parent / "worlds"

PEOPLE = "/generic/v1/people"
CONTAINERS = "/generic/v1/containers"
MESSAGES = "/generic/v1/messages"
REDIRECT = "http://localhost:8000/oauth/callback"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_an_app_needs_a_world() -> None:
    with pytest.raises(TypeError, match="needs a world"):
        create_app()


def test_a_restored_emulator_serves_its_snapshot_again() -> None:
    emulator = Emulator(load_world(WORLDS / "base.yaml"))
    with TestClient(create_app(emulator=emulator)) as client:
        start = emulator.now()
        snapshot = emulator.snapshot()
        token = emulator.issue("ada", ["read"])
        emulator.set_faults(Faults(rate_limit_count=1))
        emulator.advance(3600)
        for _ in range(2):
            emulator.restore(snapshot)
            assert emulator.now() == start
            assert token.value not in emulator.tokens
            assert emulator.faults == Faults()
            assert client.get("/_emu/clock").json()["now"] == iso(start)
            emulator.advance(60)


# --- auth and scopes ----------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "status", "code"),
    [
        ({}, 401, "not_authed"),
        (bearer("nope"), 401, "invalid_auth"),
        (bearer("emu-dara-expired"), 401, "token_expired"),
        (bearer("emu-dara-people-only"), 403, "missing_scope"),
    ],
)
def test_requests_without_a_usable_token_fail_in_the_facade_error_shape(
    emulator_client: TestClient, headers: dict[str, str], status: int, code: str
) -> None:
    response = emulator_client.get(MESSAGES, headers=headers)
    assert response.status_code == status
    assert response.json() == {
        "error": {"code": code, "message": response.json()["error"]["message"]}
    }


def test_a_minted_token_expires_on_the_emulator_clock(
    emulator_client: TestClient,
) -> None:
    token = emulator_client.post(
        "/_emu/tokens", json={"person": "bruno", "scopes": ["people:read"], "ttl_s": 60}
    ).json()
    assert (
        emulator_client.get(PEOPLE, headers=bearer(token["token"])).status_code == 200
    )
    emulator_client.post("/_emu/clock", json={"advance_s": 61})
    response = emulator_client.get(PEOPLE, headers=bearer(token["token"]))
    assert response.json()["error"]["code"] == "token_expired"


# --- permission world -----------------------------------------------------------


def test_private_containers_are_visible_to_members_only(
    emulator_client: TestClient,
) -> None:
    def ids(token: str) -> set[str]:
        return {
            c["id"]
            for c in emulator_client.get(CONTAINERS, headers=bearer(token)).json()[
                "items"
            ]
        }

    assert ids("emu-ada") == {"C200", "C201", "C202"}
    assert ids("emu-bruno") == {"C200", "C202"}
    response = emulator_client.get(
        MESSAGES, params={"container": "C201"}, headers=bearer("emu-bruno")
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "channel_not_found"


def test_a_hidden_email_is_left_out(emulator_client: TestClient) -> None:
    people = {
        p["id"]: p
        for p in emulator_client.get(PEOPLE, headers=bearer("emu-ada")).json()["items"]
    }
    assert "email" not in people["U102"]
    assert people["U100"]["email"].endswith("@larkspur.example")


# --- clock and paging -------------------------------------------------------------


def test_messages_appear_as_the_clock_passes_them(emulator_client: TestClient) -> None:
    def count() -> int:
        return len(
            emulator_client.get(MESSAGES, headers=bearer("emu-ada")).json()["items"]
        )

    assert count() == 6
    emulator_client.post("/_emu/clock", json={"set": "2026-03-02T09:40:00Z"})
    assert count() == 7
    response = emulator_client.post("/_emu/clock", json={"set": "2026-03-02T09:00:00Z"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "clock_backwards"


def test_since_is_exclusive_on_the_change_time(emulator_client: TestClient) -> None:
    items = emulator_client.get(
        MESSAGES, params={"since": "2026-03-02T08:20:00Z"}, headers=bearer("emu-ada")
    ).json()["items"]
    assert [m["id"] for m in items] == ["M4", "M5", "M6"]
    bad = emulator_client.get(
        MESSAGES, params={"since": "yesterday"}, headers=bearer("emu-ada")
    )
    assert bad.json()["error"]["code"] == "invalid_since"


def test_cursor_paging_walks_every_message_once(emulator_client: TestClient) -> None:
    seen: list[str] = []
    cursor = None
    while True:
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        body = emulator_client.get(
            MESSAGES, params=params, headers=bearer("emu-ada")
        ).json()
        seen += [m["id"] for m in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == ["M1", "M2", "M3", "M4", "M5", "M6"]
    bad = emulator_client.get(
        MESSAGES, params={"cursor": "!!"}, headers=bearer("emu-ada")
    )
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_cursor"


def test_offset_paging_reports_total_and_offset(emulator_client: TestClient) -> None:
    body = emulator_client.get(
        PEOPLE, params={"offset": 3, "limit": 2}, headers=bearer("emu-ada")
    ).json()
    assert body["total"] == 4 and body["offset"] == 3 and len(body["items"]) == 1


# --- faults and rate tiers ---------------------------------------------------------


def test_injected_faults_are_consumed_in_order(emulator_client: TestClient) -> None:
    emulator_client.put(
        "/_emu/faults",
        json={"error_count": 1, "error_status": 502, "malformed_count": 1},
    )
    assert emulator_client.get(PEOPLE, headers=bearer("emu-ada")).status_code == 502
    malformed = emulator_client.get(PEOPLE, headers=bearer("emu-ada"))
    assert malformed.status_code == 200 and malformed.content == MALFORMED_BODY
    assert emulator_client.get(PEOPLE, headers=bearer("emu-ada")).json()["total"] == 4


def test_an_injected_429_names_its_wait(emulator_client: TestClient) -> None:
    emulator_client.put(
        "/_emu/faults", json={"rate_limit_count": 1, "retry_after_s": 7}
    )
    response = emulator_client.get(PEOPLE, headers=bearer("emu-ada"))
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "7"
    assert emulator_client.get(PEOPLE, headers=bearer("emu-ada")).status_code == 200


def test_latency_is_added_to_facade_requests(emulator_client: TestClient) -> None:
    emulator_client.put("/_emu/faults", json={"latency_ms": 150})
    started = time.monotonic()
    emulator_client.get(PEOPLE, headers=bearer("emu-ada"))
    assert time.monotonic() - started >= 0.15
    assert emulator_client.delete("/_emu/faults").json()["latency_ms"] == 0


def test_an_exhausted_tier_answers_429_with_rate_headers() -> None:
    world = load_world(WORLDS / "base.yaml")
    world = World.model_validate(
        {**world.model_dump(), "rate_tiers": {"read": {"limit": 2, "window_s": 60}}}
    )
    with TestClient(create_app(world)) as client:
        first = client.get(PEOPLE, headers=bearer("emu-ada"))
        assert first.headers["X-RateLimit-Limit"] == "2"
        assert first.headers["X-RateLimit-Remaining"] == "1"
        client.get(PEOPLE, headers=bearer("emu-ada"))
        third = client.get(PEOPLE, headers=bearer("emu-ada"))
        assert third.status_code == 429
        assert third.headers["X-RateLimit-Remaining"] == "0"
        assert 1 <= int(third.headers["Retry-After"]) <= 60
        # Tiers are counted per token.
        assert client.get(PEOPLE, headers=bearer("emu-bruno")).status_code == 200


# --- the recording write side ---------------------------------------------------------


def test_a_posted_message_is_recorded_and_readable(emulator_client: TestClient) -> None:
    response = emulator_client.post(
        MESSAGES,
        json={
            "container": "C201",
            "text": "Rollback window confirmed.",
            "thread": "M4",
        },
        headers=bearer("emu-ada"),
    )
    assert response.status_code == 201
    item = response.json()["item"]
    assert item["id"] == "W1" and item["author"] == "U100" and item["thread"] == "M4"
    (write,) = emulator_client.get("/_emu/writes").json()
    assert (
        write["person"] == "ada"
        and write["result_id"] == "W1"
        and write["facade"] == "generic"
    )
    ids = [
        m["id"]
        for m in emulator_client.get(MESSAGES, headers=bearer("emu-ada")).json()[
            "items"
        ]
    ]
    assert ids[-1] == "W1"
    chen = [
        m["id"]
        for m in emulator_client.get(MESSAGES, headers=bearer("emu-chen")).json()[
            "items"
        ]
    ]
    assert "W1" in chen
    bruno = [
        m["id"]
        for m in emulator_client.get(MESSAGES, headers=bearer("emu-bruno")).json()[
            "items"
        ]
    ]
    assert "W1" not in bruno


@pytest.mark.parametrize(
    ("token", "body", "status", "code"),
    [
        ("emu-bruno", {"container": "C200", "text": "x"}, 403, "missing_scope"),
        ("emu-ada", {"container": "C999", "text": "x"}, 404, "channel_not_found"),
        ("emu-ada", {"container": "C200", "text": "  "}, 400, "no_text"),
        (
            "emu-ada",
            {"container": "C200", "text": "x", "thread": "M4"},
            404,
            "thread_not_found",
        ),
        ("emu-ada", {"container": "C200"}, 400, "invalid_arguments"),
    ],
)
def test_a_refused_write_is_not_recorded(
    emulator_client: TestClient, token: str, body: dict, status: int, code: str
) -> None:
    response = emulator_client.post(MESSAGES, json=body, headers=bearer(token))
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert emulator_client.get("/_emu/writes").json() == []


# --- webhooks ---------------------------------------------------------------


def test_clock_advance_delivers_signed_events() -> None:
    received: list[tuple[str, bytes, dict[str, str]]] = []

    def deliver(url: str, body: bytes, headers: dict[str, str]) -> int:
        received.append((url, body, headers))
        return 200

    with TestClient(
        create_app(load_world(WORLDS / "base.yaml"), deliver=deliver)
    ) as client:
        client.post(
            "/_emu/webhooks",
            json={"url": "http://receiver.test/hook", "secret": "s3cr3t"},
        )
        client.post(
            "/_emu/webhooks",
            json={
                "url": "http://other.test/hook",
                "secret": "x",
                "events": ["message.updated"],
            },
        )
        moved = client.post("/_emu/clock", json={"advance_s": 3600}).json()
        events = [(d["url"], d["event"], d["status"]) for d in moved["deliveries"]]
        assert events == [
            ("http://receiver.test/hook", "message.updated", 200),
            ("http://other.test/hook", "message.updated", 200),
            ("http://receiver.test/hook", "message.created", 200),
            ("http://receiver.test/hook", "message.created", 200),
        ]
        _, body, headers = received[0]
        assert verify(
            "s3cr3t", headers[TIMESTAMP_HEADER], body, headers[SIGNATURE_HEADER]
        )
        assert not verify(
            "wrong", headers[TIMESTAMP_HEADER], body, headers[SIGNATURE_HEADER]
        )
        assert not verify(
            "s3cr3t", headers[TIMESTAMP_HEADER], body + b" ", headers[SIGNATURE_HEADER]
        )
        client.post(
            MESSAGES,
            json={"container": "C200", "text": "Posted live."},
            headers=bearer("emu-ada"),
        )
        assert received[-1][0] == "http://receiver.test/hook"
        assert b"Posted live." in received[-1][1]
        assert len(client.get("/_emu/deliveries").json()) == 5


def test_a_dead_receiver_is_recorded_not_raised() -> None:
    def deliver(url: str, body: bytes, headers: dict[str, str]) -> int:
        raise ConnectionError("refused")

    with TestClient(
        create_app(load_world(WORLDS / "base.yaml"), deliver=deliver)
    ) as client:
        client.post("/_emu/webhooks", json={"url": "http://down.test/", "secret": "s"})
        moved = client.post("/_emu/clock", json={"advance_s": 3600})
        assert moved.status_code == 200
        assert all(
            d["error"].startswith("ConnectionError") for d in moved.json()["deliveries"]
        )


# --- OAuth -------------------------------------------------------------------


def _authorize(client: TestClient, **overrides: str):
    params = {
        "client_id": "larkspur-sync",
        "redirect_uri": REDIRECT,
        "scope": "people:read messages:read",
        "state": "xyz",
        "login_hint": "bruno",
        **overrides,
    }
    return client.get("/oauth/authorize", params=params, follow_redirects=False)


def _token(client: TestClient, **form: str):
    return client.post(
        "/oauth/token",
        content="&".join(f"{k}={v}" for k, v in form.items()),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


def test_the_oauth_flow_issues_refreshes_rotates_and_revokes(
    emulator_client: TestClient,
) -> None:
    redirect = _authorize(emulator_client)
    assert redirect.status_code == 302
    query = parse_qs(urlparse(redirect.headers["location"]).query)
    assert query["state"] == ["xyz"]
    code = query["code"][0]
    client_auth = {"client_id": "larkspur-sync", "client_secret": "emu-client-secret"}

    pair = _token(
        emulator_client,
        grant_type="authorization_code",
        code=code,
        redirect_uri=REDIRECT,
        **client_auth,
    ).json()
    assert pair["token_type"] == "bearer" and pair["expires_in"] == 3600
    assert (
        emulator_client.get(PEOPLE, headers=bearer(pair["access_token"])).status_code
        == 200
    )
    reused = _token(
        emulator_client,
        grant_type="authorization_code",
        code=code,
        redirect_uri=REDIRECT,
        **client_auth,
    )
    assert reused.status_code == 400 and reused.json()["error"] == "invalid_grant"

    emulator_client.post("/_emu/clock", json={"advance_s": 3601})
    expired = emulator_client.get(PEOPLE, headers=bearer(pair["access_token"]))
    assert expired.json()["error"]["code"] == "token_expired"

    fresh = _token(
        emulator_client,
        grant_type="refresh_token",
        refresh_token=pair["refresh_token"],
        **client_auth,
    ).json()
    assert fresh["refresh_token"] != pair["refresh_token"]
    assert (
        emulator_client.get(PEOPLE, headers=bearer(fresh["access_token"])).status_code
        == 200
    )
    rotated = _token(
        emulator_client,
        grant_type="refresh_token",
        refresh_token=pair["refresh_token"],
        **client_auth,
    )
    assert rotated.json()["error"] == "invalid_grant"

    emulator_client.post(
        "/oauth/revoke",
        content=f"token={fresh['access_token']}",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    revoked = emulator_client.get(PEOPLE, headers=bearer(fresh["access_token"]))
    assert revoked.json()["error"]["code"] == "token_revoked"


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"client_id": "nobody"}, "invalid_client"),
        ({"redirect_uri": "http://evil.test/cb"}, "invalid_request"),
        ({"login_hint": "stranger"}, "invalid_request"),
        ({"scope": "admin:all"}, "invalid_scope"),
    ],
)
def test_authorize_refuses_bad_requests(
    emulator_client: TestClient, overrides: dict, error: str
) -> None:
    response = _authorize(emulator_client, **overrides)
    assert response.json()["error"] == error


def test_the_token_endpoint_refuses_a_bad_client_secret(
    emulator_client: TestClient,
) -> None:
    response = _token(
        emulator_client,
        grant_type="refresh_token",
        refresh_token="x",
        client_id="larkspur-sync",
        client_secret="wrong",
    )
    assert response.status_code == 401 and response.json()["error"] == "invalid_client"


def test_an_oauth_token_reads_only_what_its_person_may(
    emulator_client: TestClient,
) -> None:
    code = parse_qs(
        urlparse(
            _authorize(emulator_client, scope="containers:read").headers["location"]
        ).query
    )["code"][0]
    pair = _token(
        emulator_client,
        grant_type="authorization_code",
        code=code,
        redirect_uri=REDIRECT,
        client_id="larkspur-sync",
        client_secret="emu-client-secret",
    ).json()
    ids = {
        c["id"]
        for c in emulator_client.get(
            CONTAINERS, headers=bearer(pair["access_token"])
        ).json()["items"]
    }
    assert ids == {"C200", "C202"}


# --- apps (RS256 JWT) -----------------------------------------------------------


@pytest.fixture(scope="module")
def app_key() -> tuple[bytes, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public = (
        key.public_key()
        .public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        .decode()
    )
    return private, public


def test_an_app_jwt_buys_an_installation_token_that_reads_public_containers(
    emulator_client: TestClient, app_key: tuple[bytes, str]
) -> None:
    private, public = app_key
    emulator_client.post(
        "/_emu/apps",
        json={
            "app_id": "4242",
            "public_key_pem": public,
            "scopes": ["containers:read"],
        },
    )
    now = int(load_world(WORLDS / "base.yaml").start.timestamp())
    jwt = mint_rs256(private, {"iss": "4242", "iat": now - 30, "exp": now + 540})
    minted = emulator_client.post("/apps/4242/access_tokens", headers=bearer(jwt))
    assert minted.status_code == 201
    ids = {
        c["id"]
        for c in emulator_client.get(
            CONTAINERS, headers=bearer(minted.json()["token"])
        ).json()["items"]
    }
    assert ids == {"C200", "C202"}


@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        ({"iss": "9999", "iat": -30, "exp": 540}, "wrong issuer"),
        ({"iss": "4242", "iat": -700, "exp": -10}, "expired"),
        ({"iss": "4242", "iat": -30, "exp": 3600}, "lifetime"),
        ({"iss": "4242", "iat": 600, "exp": 900}, "future"),
    ],
)
def test_a_bad_app_jwt_is_refused(
    emulator_client: TestClient, app_key: tuple[bytes, str], claims: dict, reason: str
) -> None:
    private, public = app_key
    emulator_client.post(
        "/_emu/apps", json={"app_id": "4242", "public_key_pem": public}
    )
    now = int(load_world(WORLDS / "base.yaml").start.timestamp())
    shifted = {**claims, "iat": now + claims["iat"], "exp": now + claims["exp"]}
    response = emulator_client.post(
        "/apps/4242/access_tokens", headers=bearer(mint_rs256(private, shifted))
    )
    assert response.status_code == 401
    assert reason in response.json()["error"]["message"]


def test_a_jwt_signed_by_another_key_is_refused(
    emulator_client: TestClient, app_key: tuple[bytes, str]
) -> None:
    _, public = app_key
    other = rsa.generate_private_key(
        public_exponent=65537, key_size=2048
    ).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    emulator_client.post(
        "/_emu/apps", json={"app_id": "4242", "public_key_pem": public}
    )
    now = int(load_world(WORLDS / "base.yaml").start.timestamp())
    response = emulator_client.post(
        "/apps/4242/access_tokens",
        headers=bearer(mint_rs256(other, {"iss": "4242", "iat": now, "exp": now + 60})),
    )
    assert response.json()["error"]["message"] == "bad signature"


# --- the world file -------------------------------------------------------------


def test_a_world_with_dangling_references_is_refused() -> None:
    raw = load_world(WORLDS / "base.yaml").model_dump()
    raw["messages"][0]["container"] = "C999"
    raw["containers"][0]["members"].append("ghost")
    with pytest.raises(
        ValueError, match="unknown container C999.*|unknown member ghost"
    ):
        World.model_validate(raw)


def test_world_times_must_carry_a_zone() -> None:
    raw = load_world(WORLDS / "base.yaml").model_dump()
    raw["start"] = "2026-03-02T09:00:00"
    with pytest.raises(ValueError, match="zone"):
        World.model_validate(raw)
