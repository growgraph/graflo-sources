"""Drift guard: each façade serves exactly the routes and fields of its OpenAPI excerpt.

The excerpt for a provider façade comes from the vendor's published
description, or by hand from its method documentation where it publishes none
(Slack); Jira's is cut from Atlassian's OpenAPI description; the generic façade's is written by hand, so the mechanism itself is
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
from graflo_sources.emulator.facades.jira import JiraFacade
from graflo_sources.emulator.facades.slack import SlackFacade
from graflo_sources.emulator.world import load_world

WORLDS = Path(__file__).resolve().parent / "worlds"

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
    paths = create_app(load_world(WORLDS / "base.yaml"), facades=[facade]).openapi()[
        "paths"
    ]
    return {
        (method, path)
        for path, operations in paths.items()
        if path.startswith(facade.prefix + "/")
        for method in operations
    }


FACADES = [
    (GenericFacade(), "generic.yaml"),
    (SlackFacade(), "slack.yaml"),
    (JiraFacade(), "jira.yaml"),
]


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
    with TestClient(create_app(load_world(WORLDS / "base.yaml"))) as client:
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
    ada = {"Authorization": "Bearer xoxp-emu-ada"}
    leah = {"Authorization": "Bearer xoxp-emu-leah"}
    raj = {"Authorization": "Bearer xoxp-emu-raj"}
    with TestClient(create_app(load_world(WORLDS / "access.yaml"))) as client:
        every = {"types": "public_channel,private_channel,mpim,im"}
        channels = client.get(
            f"{api}/conversations.list", params=every, headers=ada
        ).json()
        groups = client.get(f"{api}/usergroups.list", headers=ada).json()
        checks: list[tuple[str, dict[str, Any], dict[str, str]]] = [
            ("conversations.list", every, ada),
            ("users.conversations", every, ada),
            ("users.conversations", every, raj),
            ("users.list", {}, ada),
            ("users.list", {}, leah),
            ("usergroups.list", {"include_users": True, "include_count": True}, ada),
            ("usergroups.list", {}, ada),
        ]
        checks += [
            ("usergroups.users.list", {"usergroup": g["id"]}, ada)
            for g in groups["usergroups"]
        ]
        for channel in channels["channels"]:
            history = client.get(
                f"{api}/conversations.history",
                params={"channel": channel["id"]},
                headers=ada,
            ).json()
            checks.append(("conversations.history", {"channel": channel["id"]}, ada))
            checks.append(("conversations.info", {"channel": channel["id"]}, ada))
            checks.append(("conversations.members", {"channel": channel["id"]}, ada))
            checks.extend(
                (
                    "conversations.replies",
                    {"channel": channel["id"], "ts": m["ts"]},
                    ada,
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
            headers=ada,
        ).json()
        schema = _schema(spec, f"{api}/chat.postMessage", "post", "200")
        assert conforms(spec, schema, posted) == []
        error = client.get(f"{api}/users.list").json()
        assert conforms(spec, {"$ref": "#/components/schemas/Error"}, error) == []
        page = client.get(
            f"/slack/archives/C0SUPPORT1/p{posted['ts'].replace('.', '')}", headers=ada
        )
        assert page.headers["content-type"].startswith("text/html")


def test_jira_responses_conform_to_the_excerpt() -> None:
    spec = yaml.safe_load((OPENAPI / "jira.yaml").read_text())
    api = "/jira/rest/api/3"
    ada = {"Authorization": "Bearer jira-emu-ada"}
    jon = {"Authorization": "Bearer jira-emu-jon"}
    every = "summary,status,issuetype,priority,project,reporter,assignee,created,updated,issuelinks,description,security,parent"
    search = {
        "jql": "updated >= '1970-01-01'",
        "fields": every,
        "expand": "renderedFields",
    }
    with TestClient(create_app(load_world(WORLDS / "access.yaml"))) as client:
        client.post("/_emu/clock", json={"set": "2026-10-16T11:00:00Z"})
        checks: list[tuple[str, str, dict[str, Any], dict[str, str]]] = [
            ("/search/jql", "/search/jql", search, ada),
            ("/search/jql", "/search/jql", {**search, "maxResults": 1}, jon),
            ("/search/jql", "/search/jql", {"jql": "project = SUP"}, ada),
            ("/users/search", "/users/search", {}, ada),
            ("/project/search", "/project/search", {"maxResults": 1}, ada),
            ("/project/search", "/project/search", {"expand": "lead"}, ada),
            ("/issue/{issueIdOrKey}", "/issue/SUP-49", {}, ada),
            (
                "/issue/{issueIdOrKey}",
                "/issue/SUP-50",
                {"expand": "renderedFields"},
                ada,
            ),
            ("/issue/{issueIdOrKey}/changelog", "/issue/SEC-8/changelog", {}, ada),
            ("/issue/{issueIdOrKey}/changelog", "/issue/SUP-42/changelog", {}, ada),
            ("/applicationrole", "/applicationrole", {}, ada),
            ("/group/bulk", "/group/bulk", {}, ada),
            (
                "/group/member",
                "/group/member",
                {"groupname": "support-agents", "includeInactiveUsers": True},
                ada,
            ),
            ("/role", "/role", {}, ada),
            ("/project/{projectIdOrKey}/role", "/project/SUP/role", {}, ada),
            ("/project/{projectIdOrKey}/role/{id}", "/project/SUP/role/10100", {}, ada),
            ("/permissionscheme", "/permissionscheme", {"expand": "permissions"}, ada),
            (
                "/project/{projectKeyOrId}/issuesecuritylevelscheme",
                "/project/SUP/issuesecuritylevelscheme",
                {},
                ada,
            ),
            ("/issuesecurityschemes", "/issuesecurityschemes", {}, ada),
            ("/issuesecurityschemes/project", "/issuesecurityschemes/project", {}, ada),
            ("/issuesecurityschemes/{id}", "/issuesecurityschemes/10300", {}, ada),
            (
                "/issuesecurityschemes/{issueSecuritySchemeId}/members",
                "/issuesecurityschemes/10300/members",
                {},
                ada,
            ),
            ("/securitylevel/{id}", "/securitylevel/10200", {}, jon),
            (
                "/mypermissions",
                "/mypermissions",
                {"permissions": "BROWSE_PROJECTS,ADMINISTER", "projectKey": "SUP"},
                ada,
            ),
            (
                "/project/{projectIdOrKey}/roledetails",
                "/project/SEC/roledetails",
                {},
                ada,
            ),
            (
                "/project/{projectIdOrKey}/role/{id}",
                "/project/10002/role/10101",
                {},
                ada,
            ),
            (
                "/project/{projectKeyOrId}/permissionscheme",
                "/project/SEC/permissionscheme",
                {"expand": "permissions"},
                ada,
            ),
            (
                "/project/{projectKeyOrId}/permissionscheme",
                "/project/SUP/permissionscheme",
                {},
                ada,
            ),
        ]
        checks += [
            (
                "/issue/{issueIdOrKey}/comment",
                f"/issue/{key}/comment",
                {"expand": "renderedBody"},
                ada,
            )
            for key in ("SUP-42", "SUP-47", "SUP-48", "SEC-7", "SEC-8")
        ]
        for template, path, params, headers in checks:
            response = client.get(f"{api}{path}", params=params, headers=headers)
            assert response.status_code == 200, (path, response.text)
            schema = _schema(spec, f"{api}{template}", "get", "200")
            assert conforms(spec, schema, response.json()) == [], (path, params)
        checked = client.post(
            f"{api}/permissions/check",
            json={
                "accountId": "5f2a1c0e9b3d4a0017a1b004",
                "globalPermissions": ["ADMINISTER"],
                "projectPermissions": [
                    {
                        "permissions": ["BROWSE_PROJECTS"],
                        "projects": [10001],
                        "issues": [10042],
                    }
                ],
            },
            headers=ada,
        )
        schema = _schema(spec, f"{api}/permissions/check", "post", "200")
        assert conforms(spec, schema, checked.json()) == []
        permissions = client.get(
            f"{api}/mypermissions",
            params={"permissions": "BROWSE_PROJECTS"},
            headers=ada,
        ).json()["permissions"]
        user_permission = {"$ref": "#/components/schemas/UserPermission"}
        assert all(
            conforms(spec, user_permission, v) == [] for v in permissions.values()
        )
        errors = [
            (
                "ErrorCollection",
                client.get(f"{api}/issue/SEC-7/comment", headers=jon),
            ),
            ("ErrorCollection", client.get(f"{api}/role", headers=jon)),
            ("ErrorCollection", client.get(f"{api}/search/jql", headers=ada)),
            ("GatewayError", client.get(f"{api}/users/search")),
        ]
        for name, response in errors:
            ref = {"$ref": f"#/components/schemas/{name}"}
            assert conforms(spec, ref, response.json()) == [], name
        page = client.get("/jira/browse/SUP-42", headers=ada)
        assert page.headers["content-type"].startswith("text/html")
