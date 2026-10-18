"""Drift guard: each façade serves exactly the routes and fields of its OpenAPI excerpt.

The excerpt for a provider façade comes from the vendor's published
description, or by hand from its method documentation where it publishes none
(Slack); the generic façade's is written by hand, so the mechanism itself is
tested.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from graflo_sources.emulator.app import create_app
from graflo_sources.emulator.facades.base import Facade
from graflo_sources.emulator.facades.generic import GenericFacade
from graflo_sources.emulator.facades.slack import SlackFacade
from graflo_sources.emulator.world import load_world

OPENAPI = Path(__file__).resolve().parent / "openapi"
TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "boolean": bool,
    "array": list,
    "object": dict,
    "null": type(None),
}


def _resolve(spec: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if ref is None:
        return schema
    node: Any = spec
    for part in ref.removeprefix("#/").split("/"):
        node = node[part]
    return node


def conforms(
    spec: dict[str, Any], schema: dict[str, Any], value: Any, where: str = "$"
) -> list[str]:
    """Problems of *value* against the subset of JSON Schema the excerpts use."""
    schema = _resolve(spec, schema)
    problems: list[str] = []
    declared = schema.get("type")
    if declared is not None:
        names = declared if isinstance(declared, list) else [declared]
        allowed = tuple(TYPES[n] for n in names)
        if not isinstance(value, allowed) or (
            isinstance(value, bool) and bool not in allowed
        ):
            return [f"{where}: expected {declared}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{where}: {value!r} not in {schema['enum']}")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        problems += [
            f"{where}: missing {k}"
            for k in schema.get("required", [])
            if k not in value
        ]
        if schema.get("additionalProperties") is False:
            problems += [
                f"{where}: undeclared {k}" for k in value if k not in properties
            ]
        for key, item in value.items():
            if key in properties:
                problems += conforms(spec, properties[key], item, f"{where}.{key}")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            problems += conforms(spec, schema["items"], item, f"{where}[{index}]")
    return problems


def served_routes(facade: Facade) -> set[tuple[str, str]]:
    """(method, path) of every route the façade serves, from the app's own description."""
    paths = create_app(load_world(), facades=[facade]).openapi()["paths"]
    return {
        (method, path)
        for path, operations in paths.items()
        if path.startswith(facade.prefix + "/")
        for method in operations
    }


FACADES = [(GenericFacade(), "generic.yaml"), (SlackFacade(), "slack.yaml")]


@pytest.mark.parametrize(
    ("facade", "excerpt"), FACADES, ids=lambda x: getattr(x, "name", x)
)
def test_a_facade_serves_exactly_the_routes_of_its_excerpt(
    facade: Facade, excerpt: str
) -> None:
    spec = yaml.safe_load((OPENAPI / excerpt).read_text())
    documented = {(m, p) for p, ops in spec["paths"].items() for m in ops}
    assert served_routes(facade) == documented


def test_generic_responses_conform_to_the_excerpt() -> None:
    spec = yaml.safe_load((OPENAPI / "generic.yaml").read_text())
    headers = {"Authorization": "Bearer emu-ada"}
    with TestClient(create_app(load_world())) as client:
        for path, ops in spec["paths"].items():
            if "get" in ops:
                body = client.get(path, headers=headers).json()
                schema = ops["get"]["responses"]["200"]["content"]["application/json"][
                    "schema"
                ]
                assert conforms(spec, schema, body) == [], path
        created = client.post(
            "/generic/v1/messages",
            json={"container": "C200", "text": "Hello."},
            headers=headers,
        )
        schema = spec["paths"]["/generic/v1/messages"]["post"]["responses"]["201"][
            "content"
        ]["application/json"]["schema"]
        assert conforms(spec, schema, created.json()) == []
        error = client.get("/generic/v1/people").json()
        assert conforms(spec, {"$ref": "#/components/schemas/Error"}, error) == []


def test_the_guard_catches_an_undeclared_field_and_a_missing_one() -> None:
    spec = yaml.safe_load((OPENAPI / "generic.yaml").read_text())
    person = {"$ref": "#/components/schemas/Person"}
    assert conforms(spec, person, {"id": "U1", "name": "A", "phone": "1"}) == [
        "$: undeclared phone"
    ]
    assert conforms(spec, person, {"id": "U1"}) == ["$: missing name"]
    assert conforms(spec, person, {"id": 1, "name": "A"}) == [
        "$.id: expected string, got int"
    ]


def _schema(
    spec: dict[str, Any], path: str, method: str, status: str
) -> dict[str, Any]:
    return spec["paths"][path][method]["responses"][status]["content"][
        "application/json"
    ]["schema"]


def test_slack_responses_conform_to_the_excerpt() -> None:
    spec = yaml.safe_load((OPENAPI / "slack.yaml").read_text())
    api = "/slack/api"
    ann = {"Authorization": "Bearer xoxp-emu-ann"}
    lena = {"Authorization": "Bearer xoxp-emu-lena"}
    with TestClient(create_app(load_world(name="support"))) as client:
        channels = client.get(
            f"{api}/conversations.list",
            params={"types": "public_channel,private_channel"},
            headers=ann,
        ).json()
        checks: list[tuple[str, dict[str, Any], dict[str, str]]] = [
            ("conversations.list", {"types": "public_channel,private_channel"}, ann),
            ("users.list", {}, ann),
            ("users.list", {}, lena),
        ]
        for channel in channels["channels"]:
            history = client.get(
                f"{api}/conversations.history",
                params={"channel": channel["id"]},
                headers=ann,
            ).json()
            checks.append(("conversations.history", {"channel": channel["id"]}, ann))
            checks.append(("conversations.members", {"channel": channel["id"]}, ann))
            checks.extend(
                (
                    "conversations.replies",
                    {"channel": channel["id"], "ts": m["ts"]},
                    ann,
                )
                for m in history["messages"]
                if "thread_ts" in m
            )
        for method, params, headers in checks:
            body = client.get(f"{api}/{method}", params=params, headers=headers).json()
            schema = _schema(spec, f"{api}/{method}", "get", "200")
            assert conforms(spec, schema, body) == [], (method, params)
        posted = client.post(
            f"{api}/chat.postMessage",
            json={"channel": "C0SUPPORT1", "text": "Checked."},
            headers=ann,
        ).json()
        schema = _schema(spec, f"{api}/chat.postMessage", "post", "200")
        assert conforms(spec, schema, posted) == []
        error = client.get(f"{api}/users.list").json()
        assert conforms(spec, {"$ref": "#/components/schemas/Error"}, error) == []
        page = client.get(
            f"/slack/archives/C0SUPPORT1/p{posted['ts'].replace('.', '')}", headers=ann
        )
        assert page.headers["content-type"].startswith("text/html")
