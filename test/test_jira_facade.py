"""The Jira façade: gateway and Jira errors, scopes, JQL, paging, visibility, the issue page."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from graflo_sources.emulator.app import create_app
from graflo_sources.emulator.facades.jira import (
    TOKEN_COOKIE,
    jira_time,
    markup_html,
    parse_jql,
    rendered_time,
)
from graflo_sources.emulator.state import Faults
from graflo_sources.emulator.world import World, load_world

WORLDS = Path(__file__).resolve().parent / "worlds"

API = "/jira/rest/api/3"
ALL = "updated >= '1970-01-01' ORDER BY updated ASC"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(load_world(WORLDS / "access.yaml"))) as c:
        yield c


def _get(client: TestClient, path: str, token: str, **params: Any) -> Any:
    response = client.get(f"{API}{path}", params=params, headers=bearer(token))
    assert response.status_code == 200, response.text
    return response.json()


def _keys(client: TestClient, token: str, jql: str = ALL, **params: Any) -> list[str]:
    body = _get(client, "/search/jql", token, jql=jql, **params)
    return [i["key"] for i in body["issues"]]


def test_times_are_written_as_jira_writes_them() -> None:
    t = datetime(2026, 10, 13, 20, 5, 7, 123456, tzinfo=UTC)
    assert jira_time(t) == "2026-10-13T20:05:07.123+0000"
    assert rendered_time(t) == "13/Oct/26 8:05 PM"
    assert markup_html("# Site\nOslo\n\nHall 2 & 3") == (
        "<h1>Site</h1>\n\n<p>Oslo</p>\n\n<p>Hall 2 &amp; 3</p>"
    )


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        ({}, "Unauthorized"),
        (bearer("jira-nope"), "Unauthorized"),
        (bearer("xoxp-emu-ada"), "Unauthorized; scope does not match"),
    ],
)
def test_token_problems_are_the_gateways_401(
    client: TestClient, headers: dict[str, str], message: str
) -> None:
    response = client.get(f"{API}/project/search", headers=headers)
    assert response.status_code == 401
    assert response.json() == {"code": 401, "message": message}


def test_people_need_read_jira_user(client: TestClient) -> None:
    refused = client.get(f"{API}/users/search", headers=bearer("jira-emu-leah-work"))
    assert refused.status_code == 401
    people = _get(client, "/users/search", "jira-emu-ada")
    assert {p["accountId"] for p in people} >= {"5f2a1c0e9b3d4a0017a1b001"}
    ada = next(p for p in people if p["displayName"] == "Ada Holm")
    assert ada["emailAddress"] == "ada.holm@orchard-labs.example"
    assert ada["active"] is True and ada["accountType"] == "atlassian"


def test_people_page_by_start_at(client: TestClient) -> None:
    first = _get(client, "/users/search", "jira-emu-ada", startAt=0, maxResults=3)
    rest = _get(client, "/users/search", "jira-emu-ada", startAt=3, maxResults=3)
    assert len(first) == 3 and len(rest) == 3
    assert len(_get(client, "/users/search", "jira-emu-ada", startAt=6)) == 2
    assert _get(client, "/users/search", "jira-emu-ada", startAt=8) == []


def test_jql_must_be_bounded_and_well_formed(client: TestClient) -> None:
    for jql, message in (
        ("order by key desc", "Unbounded JQL queries are not allowed here"),
        ("", "Unbounded JQL queries are not allowed here"),
        ("colour = red", "Field 'colour' does not exist"),
        ("updated >= '2026-10-15T15:34:00.000+0000'", "Date value"),
        ("project = NOPE", "The value 'NOPE' does not exist for the field 'project'"),
        # every clause is checked, even one no issue reaches
        ("key = NOPE-1 AND updated >= 'garbage'", "Date value 'garbage'"),
        ("updated in ('2026-10-14')", "The operator 'in' is not supported"),
        ("status > Open", "The operator '>' is not supported"),
        ("key = SUP-42 ! x", "Error in the JQL Query: The character '!'"),
    ):
        response = client.get(
            f"{API}/search/jql", params={"jql": jql}, headers=bearer("jira-emu-ada")
        )
        assert response.status_code == 400, jql
        body = response.json()
        assert body["errors"] == {} and body["errorMessages"][0].startswith(message), (
            jql
        )


def test_the_parser_reads_clauses_in_lists_and_the_sort() -> None:
    query = parse_jql(
        "project in (SUP, 'SEC') AND updated > \"2026-10-14 08:00\" ORDER BY created DESC, key"
    )
    assert [(c.field, c.op, c.values) for c in query.clauses] == [
        ("project", "in", ["SUP", "SEC"]),
        ("updated", ">", ["2026-10-14 08:00"]),
    ]
    assert query.order == [("created", True), ("key", False)]


def test_a_restricted_project_is_hidden_from_a_non_member(client: TestClient) -> None:
    assert set(_keys(client, "jira-emu-raj")) == {
        "SUP-42",
        "SUP-47",
        "SUP-48",
        "SUP-49",
        "SEC-7",
        "SEC-8",
    }
    assert set(_keys(client, "jira-emu-jon")) == {"SUP-42", "SUP-47"}
    hidden = client.get(
        f"{API}/search/jql",
        params={"jql": "project = SEC"},
        headers=bearer("jira-emu-jon"),
    )
    assert hidden.status_code == 400  # as for a project that does not exist
    projects = _get(client, "/project/search", "jira-emu-jon")
    assert [p["key"] for p in projects["values"]] == ["SUP"]
    assert projects["total"] == 1 and projects["isLast"] is True


def test_updated_selects_and_orders_by_the_latest_change(client: TestClient) -> None:
    jql = "updated >= '2026-10-14 09:00' ORDER BY updated ASC"
    assert _keys(client, "jira-emu-ada", jql) == [
        "SEC-8",
        "SUP-49",
        "SUP-48",
        "SUP-42",
        "SUP-47",
    ]
    assert _keys(client, "jira-emu-ada", "updated > '2026-10-15 15:34'") == []
    assert _keys(client, "jira-emu-ada", "key = SUP-42") == ["SUP-42"]


def test_search_pages_by_next_page_token_left_out_on_the_last_page(
    client: TestClient,
) -> None:
    seen: list[str] = []
    token: str | None = None
    while True:
        params: dict[str, Any] = {"jql": ALL, "maxResults": 2}
        if token is not None:
            params["nextPageToken"] = token
        body = _get(client, "/search/jql", "jira-emu-ada", **params)
        seen.extend(i["key"] for i in body["issues"])
        token = body.get("nextPageToken")
        assert body["isLast"] is (token is None)
        if token is None:
            break
    assert seen == ["SEC-7", "SEC-8", "SUP-49", "SUP-48", "SUP-42", "SUP-47"]


def test_fields_default_to_ids_and_rendered_fields_carry_html(
    client: TestClient,
) -> None:
    bare = _get(client, "/search/jql", "jira-emu-ada", jql="key = SUP-42")
    (issue,) = bare["issues"]
    assert issue["fields"] == {} and "renderedFields" not in issue
    full = _get(
        client,
        "/search/jql",
        "jira-emu-ada",
        jql="key = SUP-42",
        fields="summary,status,assignee,description,updated,issuelinks",
        expand="renderedFields",
    )
    (issue,) = full["issues"]
    fields, rendered = issue["fields"], issue["renderedFields"]
    assert fields["status"]["name"] == "In Progress"
    assert fields["assignee"]["displayName"] == "Raj Iyer"
    assert fields["description"]["type"] == "doc"
    assert fields["updated"] == "2026-10-15T15:34:00.000+0000"  # the duplicate's link
    assert rendered["description"].startswith("<h1>Symptom</h1>")
    assert rendered["summary"] is None
    (link,) = fields["issuelinks"]
    assert link["type"]["name"] == "Duplicate"
    assert link["inwardIssue"]["key"] == "SUP-47"


def test_comments_page_by_start_at_and_render_their_body(client: TestClient) -> None:
    first = _get(
        client,
        "/issue/SUP-42/comment",
        "jira-emu-jon",
        startAt=0,
        maxResults=1,
        expand="renderedBody",
    )
    assert first["total"] == 2 and first["startAt"] == 0
    (comment,) = first["comments"]
    assert comment["id"] == "10301" and "build 3.1" in comment["renderedBody"]
    assert comment["body"]["type"] == "doc"
    rest = _get(client, "/issue/SUP-42/comment", "jira-emu-jon", startAt=1)
    assert [c["id"] for c in rest["comments"]] == ["10302"]
    assert "renderedBody" not in rest["comments"][0]


def test_a_later_comment_appears_and_moves_updated_as_the_clock_passes(
    client: TestClient,
) -> None:
    client.post("/_emu/clock", json={"set": "2026-10-16T11:00:00Z"})
    body = _get(client, "/issue/SUP-42/comment", "jira-emu-jon")
    assert [c["id"] for c in body["comments"]] == ["10301", "10302", "10303"]
    assert _keys(client, "jira-emu-ada", "updated >= '2026-10-16 10:00'") == ["SUP-42"]


def test_a_hidden_issue_answers_like_an_absent_one(client: TestClient) -> None:
    hidden = client.get(f"{API}/issue/SEC-7/comment", headers=bearer("jira-emu-jon"))
    absent = client.get(f"{API}/issue/SUP-999/comment", headers=bearer("jira-emu-jon"))
    assert hidden.status_code == absent.status_code == 404
    assert (
        hidden.json()
        == absent.json()
        == {
            "errorMessages": [
                "Issue does not exist or you do not have permission to see it."
            ],
            "errors": {},
        }
    )
    assert _get(client, "/issue/10207/comment", "jira-emu-raj")["total"] == 1


def test_roles_and_permission_schemes_are_for_site_admins(client: TestClient) -> None:
    roles = _get(client, "/project/SEC/roledetails", "jira-emu-ada")
    assert {r["id"]: r["name"] for r in roles} == {
        10002: "Administrators",
        10003: "atlassian-addons-project-access",
        10100: "Agents",
        10101: "Security",
    }
    role = _get(client, "/project/10002/role/10101", "jira-emu-ada")
    assert [(a["type"], a["displayName"]) for a in role["actors"]] == [
        ("atlassian-user-role-actor", "Ada Holm"),
        ("atlassian-group-role-actor", "security-team"),
    ]
    assert role["actors"][1]["actorGroup"]["groupId"].endswith("000000000004")
    scheme = _get(
        client, "/project/SEC/permissionscheme", "jira-emu-ada", expand="permissions"
    )
    browse = [g for g in scheme["permissions"] if g["permission"] == "BROWSE_PROJECTS"]
    assert [g["holder"] for g in browse] == [
        {
            "type": "projectRole",
            "parameter": "10101",
            "value": "10101",
            "expand": "projectRole",
        }
    ]
    open_scheme = _get(
        client, "/project/SUP/permissionscheme", "jira-emu-ada", expand="all"
    )
    assert {g["holder"]["type"] for g in open_scheme["permissions"]} >= {
        "applicationRole"
    }
    assert "permissions" not in _get(
        client, "/project/SUP/permissionscheme", "jira-emu-ada"
    )

    for path in ("/project/SUP/roledetails", "/project/SUP/role/10100"):
        refused = client.get(f"{API}{path}", headers=bearer("jira-emu-raj"))
        assert refused.status_code == 404, path
    forbidden = client.get(
        f"{API}/project/SUP/permissionscheme", headers=bearer("jira-emu-raj")
    )
    assert forbidden.status_code == 403
    hidden = client.get(
        f"{API}/project/SEC/permissionscheme", headers=bearer("jira-emu-jon")
    )
    assert hidden.status_code == 404
    unknown = client.get(f"{API}/project/SUP/role/999", headers=bearer("jira-emu-ada"))
    assert unknown.status_code == 404 and unknown.json()["errorMessages"]


def test_rate_limits_and_faults_keep_their_status(client: TestClient) -> None:
    client.put(
        "/_emu/faults", json=Faults(rate_limit_count=1, retry_after_s=2).model_dump()
    )
    limited = client.get(f"{API}/project/search", headers=bearer("jira-emu-ada"))
    assert limited.status_code == 429 and limited.headers["Retry-After"] == "2"
    client.put(
        "/_emu/faults", json=Faults(error_count=1, error_status=503).model_dump()
    )
    failed = client.get(f"{API}/project/search", headers=bearer("jira-emu-ada"))
    assert failed.status_code == 503 and "errorMessages" in failed.json()
    assert (
        client.get(f"{API}/project/search", headers=bearer("jira-emu-ada")).status_code
        == 200
    )


def test_the_issue_page_shows_the_issue_to_a_reader_of_its_project(
    client: TestClient,
) -> None:
    page = client.get("/jira/browse/SEC-7", headers=bearer("jira-emu-raj"))
    assert page.status_code == 200 and page.headers["content-type"].startswith(
        "text/html"
    )
    assert "Porto tenant" in page.text and 'id="comment-10305"' in page.text
    hidden = client.get("/jira/browse/SEC-7", headers=bearer("jira-emu-jon"))
    assert hidden.status_code == 404 and "Porto" not in hidden.text
    absent = client.get("/jira/browse/SUP-999", headers=bearer("jira-emu-jon"))
    assert absent.status_code == 404 and absent.text == hidden.text
    anonymous = client.get("/jira/browse/SUP-42")
    assert anonymous.status_code == 401
    focused = client.get(
        "/jira/browse/SUP-42",
        params={"focusedCommentId": "10301"},
        headers=bearer("jira-emu-jon"),
    )
    assert focused.status_code == 200 and 'id="comment-10301"' in focused.text


def test_signin_sets_the_cookie_the_page_reads(client: TestClient) -> None:
    response = client.get(
        "/jira/signin",
        params={"token": "jira-emu-raj", "next": "/jira/browse/SEC-7"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/jira/browse/SEC-7"
    assert client.cookies.get(TOKEN_COOKIE) == "jira-emu-raj"
    assert "Porto tenant" in client.get("/jira/browse/SEC-7").text
    refused = client.get("/jira/signin", params={"token": "nope"})
    assert refused.status_code == 401


def test_a_world_with_a_dangling_tracker_reference_is_refused() -> None:
    raw = load_world(WORLDS / "access.yaml").model_dump(mode="json")
    raw["issues"][0]["comments"][0]["author"] = "nobody"
    raw["issues"][1]["links"][0]["to"] = "SUP-1000"
    raw["projects"][1]["permission_scheme"] = 4242
    with pytest.raises(ValueError) as caught:
        World.model_validate(raw)
    text = str(caught.value)
    assert "unknown person nobody" in text
    assert "link to unknown issue SUP-1000" in text
    assert "unknown permission scheme 4242" in text


def test_a_security_level_hides_an_issue_in_an_open_project(client: TestClient) -> None:
    bare = {"jql": "key = SUP-48", "fields": "security"}
    (issue,) = _get(client, "/search/jql", "jira-emu-raj", **bare)["issues"]
    assert issue["fields"]["security"]["name"] == "Staff only"
    assert _get(client, "/search/jql", "jira-emu-jon", **bare)["issues"] == []
    hidden = client.get(f"{API}/issue/SUP-48/comment", headers=bearer("jira-emu-jon"))
    assert hidden.status_code == 404
    (open_issue,) = _get(
        client, "/search/jql", "jira-emu-jon", jql="key = SUP-42", fields="security"
    )["issues"]
    assert open_issue["fields"]["security"] is None
    page = client.get("/jira/browse/SUP-48", headers=bearer("jira-emu-jon"))
    assert page.status_code == 404


def test_a_restricted_comment_is_shown_to_its_role_only(client: TestClient) -> None:
    ada = _get(client, "/issue/SUP-42/comment", "jira-emu-ada")["comments"]
    (restricted,) = [c for c in ada if c["id"] == "10306"]
    assert restricted["visibility"] == {
        "type": "role",
        "value": "Administrators",
        "identifier": "Administrators",
    }
    raj = _get(client, "/issue/SUP-42/comment", "jira-emu-raj")
    assert "10306" not in {c["id"] for c in raj["comments"]} and raj["total"] == 3
    assert (
        "approve a service credit"
        not in client.get("/jira/browse/SUP-42", headers=bearer("jira-emu-raj")).text
    )


# --- Jira's own access rules ----------------------------------------------------

ACCOUNT = {
    "ada": "5f2a1c0e9b3d4a0017a1b001",
    "raj": "5f2a1c0e9b3d4a0017a1b002",
    "kim": "5f2a1c0e9b3d4a0017a1b003",
    "jon": "5f2a1c0e9b3d4a0017a1b004",
    "leah": "5f2a1c0e9b3d4a0017a1b005",
    "otto": "5f2a1c0e9b3d4a0017a1b006",
    "pavel": "5f2a1c0e9b3d4a0017a1b007",
    "sync": "712020:5e0c2b9a-orchard-sync",
}
TOKENS = {
    "ada": "jira-emu-ada",
    "raj": "jira-emu-raj",
    "kim": "jira-emu-kim",
    "jon": "jira-emu-jon",
    "leah": "jira-emu-leah-work",
    "pavel": "jira-emu-pavel",
    "sync": "jira-emu-sync",
}
SUPPORT_LEADS = "3f1c0d7e-5a2b-4c11-9e00-000000000003"
ISSUE_IDS = [10042, 10047, 10048, 10049, 10050, 10207]


def _post(client: TestClient, path: str, token: str, body: dict[str, Any]) -> Any:
    return client.post(f"{API}{path}", json=body, headers=bearer(token))


def test_accounts_carry_type_activity_and_a_hidden_email_is_left_out(
    client: TestClient,
) -> None:
    people = {p["accountId"]: p for p in _get(client, "/users/search", "jira-emu-ada")}
    assert set(people) == set(ACCOUNT.values())
    assert people[ACCOUNT["otto"]]["active"] is False
    app = people[ACCOUNT["sync"]]
    assert (app["accountType"], app["appType"]) == ("app", "service")
    assert "emailAddress" not in people[ACCOUNT["pavel"]]
    assert all(
        type(p["active"]) is bool and type(p["guest"]) is bool for p in people.values()
    )


def test_an_inactive_accounts_token_is_refused_at_the_gateway(
    client: TestClient,
) -> None:
    response = client.get(
        f"{API}/search/jql", params={"jql": ALL}, headers=bearer("jira-emu-otto")
    )
    assert response.status_code == 401
    assert response.json() == {"code": 401, "message": "Unauthorized"}
    page = client.get("/jira/browse/SUP-42", headers=bearer("jira-emu-otto"))
    assert page.status_code == 401


def test_groups_and_their_members_inactive_ones_on_request(client: TestClient) -> None:
    groups = _get(client, "/group/bulk", "jira-emu-ada")
    assert [g["name"] for g in groups["values"]] == [
        "jira-software-users",
        "jira-admins",
        "support-leads",
        "security-team",
        "support-agents",
    ]
    agents = groups["values"][4]["groupId"]
    active = _get(client, "/group/member", "jira-emu-jon", groupId=agents)
    assert [u["displayName"] for u in active["values"]] == [
        "Jon Berg",
        "Leah Novak",
    ]
    every = _get(
        client,
        "/group/member",
        "jira-emu-ada",
        groupId=agents,
        includeInactiveUsers=True,
    )
    assert {u["displayName"]: u["active"] for u in every["values"]} == {
        "Jon Berg": True,
        "Leah Novak": True,
        "Otto Klein": False,
    }
    by_name = _get(client, "/group/member", "jira-emu-ada", groupname="support-leads")
    assert by_name["total"] == 2
    # browsing users and groups is a global permission an app account lacks
    refused = client.get(f"{API}/group/bulk", headers=bearer("jira-emu-sync"))
    assert refused.status_code == 403
    unknown = client.get(
        f"{API}/group/member",
        params={"groupId": "nope"},
        headers=bearer("jira-emu-ada"),
    )
    assert unknown.status_code == 404


def test_application_roles_roles_and_schemes_need_administer_jira(
    client: TestClient,
) -> None:
    (software,) = _get(client, "/applicationrole", "jira-emu-ada")
    assert software["key"] == "jira-software"
    assert [g["name"] for g in software["groupDetails"]] == ["jira-software-users"]
    roles = _get(client, "/role", "jira-emu-ada")
    assert {r["id"]: r["name"] for r in roles}[
        10003
    ] == "atlassian-addons-project-access"
    schemes = _get(client, "/permissionscheme", "jira-emu-ada", expand="permissions")
    assert [s["id"] for s in schemes["permissionSchemes"]] == [10000, 10001]
    for path in (
        "/applicationrole",
        "/role",
        "/permissionscheme",
        "/issuesecurityschemes",
    ):
        refused = client.get(f"{API}{path}", headers=bearer("jira-emu-raj"))
        assert refused.status_code == 403, path


def test_role_actors_are_users_and_groups_per_project(client: TestClient) -> None:
    links = _get(client, "/project/SUP/role", "jira-emu-ada")
    assert links["Agents"].endswith("/project/SUP/role/10100")
    agents = _get(client, "/project/SUP/role/10100", "jira-emu-ada")
    assert [(a["type"], a["displayName"]) for a in agents["actors"]] == [
        ("atlassian-user-role-actor", "Ada Holm"),
        ("atlassian-user-role-actor", "Otto Klein"),
        ("atlassian-user-role-actor", "Raj Iyer"),
        ("atlassian-group-role-actor", "support-agents"),
    ]
    active = _get(
        client, "/project/SUP/role/10100", "jira-emu-ada", excludeInactiveUsers=True
    )
    assert "Otto Klein" not in {a["displayName"] for a in active["actors"]}
    addons = _get(client, "/project/SUP/role/10003", "jira-emu-ada")
    assert [a["actorUser"]["accountId"] for a in addons["actors"]] == [ACCOUNT["sync"]]
    assert _get(client, "/project/SEC/role/10003", "jira-emu-ada")["actors"] == []


def test_grant_holders_carry_their_stable_ids(client: TestClient) -> None:
    scheme = _get(client, "/project/SUP/permissionscheme", "jira-emu-ada", expand="all")
    browse = [
        g["holder"]
        for g in scheme["permissions"]
        if g["permission"] == "BROWSE_PROJECTS"
    ]
    assert browse == [
        {"type": "applicationRole", "expand": "applicationRole"},
        {
            "type": "projectRole",
            "parameter": "10003",
            "value": "10003",
            "expand": "projectRole",
        },
    ]


def test_security_schemes_levels_and_members(client: TestClient) -> None:
    (scheme,) = _get(client, "/issuesecurityschemes", "jira-emu-ada")[
        "issueSecuritySchemes"
    ]
    assert scheme["id"] == 10300 and "levels" not in scheme
    mapping = _get(client, "/issuesecurityschemes/project", "jira-emu-ada")
    assert mapping["values"] == [
        {"issueSecuritySchemeId": "10300", "projectId": "10001"}
    ]
    full = _get(client, "/issuesecurityschemes/10300", "jira-emu-ada")
    assert [lv["name"] for lv in full["levels"]] == ["Staff only"]
    members = _get(client, "/issuesecurityschemes/10300/members", "jira-emu-ada")
    assert [m["holder"] for m in members["values"]] == [
        {
            "type": "projectRole",
            "parameter": "10002",
            "value": "10002",
            "expand": "projectRole",
        },
        {
            "type": "group",
            "parameter": "support-leads",
            "value": SUPPORT_LEADS,
            "expand": "group",
        },
    ]
    assert {m["issueSecurityLevelId"] for m in members["values"]} == {10200}
    project = _get(client, "/project/SUP/issuesecuritylevelscheme", "jira-emu-ada")
    assert project["id"] == 10300
    none = client.get(
        f"{API}/project/SEC/issuesecuritylevelscheme", headers=bearer("jira-emu-ada")
    )
    assert none.status_code == 404
    level = _get(client, "/securitylevel/10200", "jira-emu-jon")
    assert (level["name"], level["issueSecuritySchemeId"]) == ("Staff only", "10300")


def test_a_level_is_read_by_its_members_and_a_sub_task_takes_its_parents(
    client: TestClient,
) -> None:
    bare = {"jql": "project = SUP", "fields": "security,parent"}
    # Kim browses SUP but is in neither the Administrators role nor support-leads
    assert set(_keys(client, "jira-emu-kim", **bare)) == {"SUP-42", "SUP-47"}
    issues = {
        i["key"]: i["fields"]
        for i in _get(client, "/search/jql", "jira-emu-raj", **bare)["issues"]
    }
    assert issues["SUP-49"]["security"]["id"] == "10200"
    assert issues["SUP-49"]["parent"]["key"] == "SUP-48"
    assert "parent" not in issues["SUP-48"]
    assert (
        client.get(f"{API}/issue/SUP-49", headers=bearer("jira-emu-kim")).status_code
        == 404
    )


def test_a_moved_issue_keeps_its_id_answers_its_old_key_and_logs_the_move(
    client: TestClient,
) -> None:
    moved = _get(client, "/issue/SUP-50", "jira-emu-raj", fields="project,security")
    assert (moved["id"], moved["key"]) == ("10050", "SEC-8")
    assert moved["fields"]["project"]["key"] == "SEC"
    assert moved["fields"]["security"] is None
    log = _get(client, "/issue/SEC-8/changelog", "jira-emu-raj")
    (entry,) = log["values"]
    assert entry["author"]["displayName"] == "Raj Iyer"
    assert [(i["field"], i["fromString"], i["toString"]) for i in entry["items"]] == [
        ("project", "Support", "Security response"),
        ("Key", "SUP-50", "SEC-8"),
    ]
    # its reporter does not browse the project it moved to
    assert (
        client.get(f"{API}/issue/SUP-50", headers=bearer("jira-emu-jon")).status_code
        == 404
    )
    status = _get(client, "/issue/SUP-42/changelog", "jira-emu-jon")["values"]
    assert [i["field"] for i in status[0]["items"]] == ["status", "assignee"]


def test_a_group_restricted_comment_is_shown_to_that_group_only(
    client: TestClient,
) -> None:
    raj = _get(client, "/issue/SUP-42/comment", "jira-emu-raj")["comments"]
    (leads,) = [c for c in raj if c["id"] == "10308"]
    assert leads["visibility"] == {
        "type": "group",
        "value": "support-leads",
        "identifier": SUPPORT_LEADS,
    }
    for token in ("jira-emu-kim", "jira-emu-jon"):
        body = _get(client, "/issue/SUP-42/comment", token)
        assert {c["id"] for c in body["comments"]} == {"10301", "10302"}, token


def test_the_app_account_browses_through_the_add_ons_role_only(
    client: TestClient,
) -> None:
    assert set(_keys(client, "jira-emu-sync")) == {"SUP-42", "SUP-47"}
    projects = _get(client, "/project/search", "jira-emu-sync")
    assert [p["key"] for p in projects["values"]] == ["SUP"]


def test_my_permissions_reports_the_read_rule(client: TestClient) -> None:
    def have(token: str, permissions: str, **context: str) -> dict[str, bool]:
        body = _get(client, "/mypermissions", token, permissions=permissions, **context)
        return {k: v["havePermission"] for k, v in body["permissions"].items()}

    assert have("jira-emu-jon", "BROWSE_PROJECTS,ADMINISTER") == {
        "BROWSE_PROJECTS": True,
        "ADMINISTER": False,
    }
    assert have("jira-emu-ada", "ADMINISTER,ADMINISTER_PROJECTS", projectKey="SEC") == {
        "ADMINISTER": True,
        "ADMINISTER_PROJECTS": True,
    }
    assert have("jira-emu-raj", "BROWSE_PROJECTS", commentId="10308") == {
        "BROWSE_PROJECTS": True
    }
    assert have("jira-emu-kim", "BROWSE_PROJECTS", commentId="10306") == {
        "BROWSE_PROJECTS": False
    }
    hidden = client.get(
        f"{API}/mypermissions",
        params={"permissions": "BROWSE_PROJECTS", "issueKey": "SUP-48"},
        headers=bearer("jira-emu-jon"),
    )
    assert hidden.status_code == 404
    for params in (
        {},
        {"permissions": "NOPE"},
        {"permissions": "ADD_COMMENTS", "commentId": "10301"},
    ):
        bad = client.get(
            f"{API}/mypermissions", params=params, headers=bearer("jira-emu-ada")
        )
        assert bad.status_code == 400, params


def test_the_permissions_check_agrees_with_every_read(client: TestClient) -> None:
    for person, token in TOKENS.items():
        visible = {
            int(i["id"]) for i in _get(client, "/search/jql", token, jql=ALL)["issues"]
        }
        projects = {
            int(p["id"]) for p in _get(client, "/project/search", token)["values"]
        }
        body = {
            "accountId": ACCOUNT[person],
            "projectPermissions": [
                {
                    "permissions": ["BROWSE_PROJECTS"],
                    "projects": [10001, 10002],
                    "issues": ISSUE_IDS,
                }
            ],
        }
        checked = _post(client, "/permissions/check", "jira-emu-ada", body).json()
        (grant,) = checked["projectPermissions"]
        assert set(grant["issues"]) == visible, person
        if person != "ada":  # an admin lists every project, browsable or not
            assert set(grant["projects"]) == projects, person
    otto = _post(
        client,
        "/permissions/check",
        "jira-emu-ada",
        {
            "accountId": ACCOUNT["otto"],
            "globalPermissions": ["USER_PICKER"],
            "projectPermissions": [
                {
                    "permissions": ["BROWSE_PROJECTS"],
                    "projects": [10001],
                    "issues": ISSUE_IDS,
                }
            ],
        },
    ).json()
    assert otto == {
        "globalPermissions": [],
        "projectPermissions": [
            {"permission": "BROWSE_PROJECTS", "projects": [], "issues": []}
        ],
    }
    others = _post(
        client, "/permissions/check", "jira-emu-raj", {"accountId": ACCOUNT["kim"]}
    )
    assert others.status_code == 403
    mine = _post(
        client,
        "/permissions/check",
        "jira-emu-raj",
        {"globalPermissions": ["ADMINISTER"]},
    )
    assert mine.json() == {"globalPermissions": [], "projectPermissions": []}


def test_per_issue_holders_open_issues_to_their_reporter_and_assignee() -> None:
    raw = load_world(WORLDS / "access.yaml").model_dump(mode="json")
    sec = next(s for s in raw["permission_schemes"] if s["id"] == 10001)
    sec["grants"].append(
        {"id": 10299, "permission": "BROWSE_PROJECTS", "holder": {"type": "reporter"}}
    )
    level = raw["security_schemes"][0]["levels"][0]
    level["members"].append({"id": 10499, "holder": {"type": "assignee"}})
    sup48 = next(i for i in raw["issues"] if i["key"] == "SUP-48")
    sup48["assignee"] = "kim"
    with TestClient(create_app(World.model_validate(raw))) as client:
        # Jon reported SUP-50, now SEC-8: he reads it, and not SEC-7
        assert set(_keys(client, "jira-emu-jon", "project = SEC")) == {"SEC-8"}
        projects = _get(client, "/project/search", "jira-emu-jon")
        assert {p["key"] for p in projects["values"]} == {"SUP", "SEC"}
        # Kim is assigned SUP-48, not its sub-task, which is assigned to Raj
        assert {"SUP-48"} == set(_keys(client, "jira-emu-kim", "project = SUP")) - {
            "SUP-42",
            "SUP-47",
        }
        checked = _post(
            client,
            "/permissions/check",
            "jira-emu-ada",
            {
                "accountId": ACCOUNT["kim"],
                "projectPermissions": [
                    {
                        "permissions": ["BROWSE_PROJECTS"],
                        "projects": [],
                        "issues": ISSUE_IDS,
                    }
                ],
            },
        ).json()
        assert set(checked["projectPermissions"][0]["issues"]) == {
            10042,
            10047,
            10048,
            10050,
            10207,
        }


def _client_with(edit: Any) -> TestClient:
    raw = load_world(WORLDS / "access.yaml").model_dump(mode="json")
    edit(raw)
    return TestClient(create_app(World.model_validate(raw)))


def test_a_parent_moves_its_sub_tasks_with_it() -> None:
    def move(raw: dict[str, Any]) -> None:
        sup48 = next(i for i in raw["issues"] if i["key"] == "SUP-48")
        sup48["edits"].append(
            {
                "at": "2026-10-16T08:00:00Z",
                "key": "SEC-9",
                "project": "SEC",
                "subtasks": {"SUP-49": "SEC-10"},
            }
        )

    with _client_with(move) as client:
        sub = _get(
            client, "/issue/SUP-49", "jira-emu-raj", fields="project,security,updated"
        )
        assert sub["key"] == "SEC-10" and sub["fields"]["project"]["key"] == "SEC"
        assert sub["fields"]["security"] is None  # SEC has no security scheme
        assert sub["fields"]["updated"] == "2026-10-16T08:00:00.000+0000"
        # a Security member who is not in SUP's level now reads both
        assert {"SEC-9", "SEC-10"} <= set(_keys(client, "jira-emu-kim"))

    def without_subtasks(raw: dict[str, Any]) -> None:
        move(raw)
        sup48 = next(i for i in raw["issues"] if i["key"] == "SUP-48")
        sup48["edits"][-1]["subtasks"] = {}

    with pytest.raises(ValueError, match="new key for each sub-task"):
        _client_with(without_subtasks)


def test_an_edit_sets_a_level_and_unassigns() -> None:
    def secure(raw: dict[str, Any]) -> None:
        sup42 = next(i for i in raw["issues"] if i["key"] == "SUP-42")
        sup42["edits"].append(
            {
                "at": "2026-10-16T08:00:00Z",
                "by": "ada",
                "security": "10200",
                "unset": ["assignee"],
            }
        )

    with _client_with(secure) as client:
        issue = _get(
            client, "/issue/SUP-42", "jira-emu-raj", fields="security,assignee"
        )
        assert issue["fields"]["security"]["id"] == "10200"
        assert issue["fields"]["assignee"] is None
        assert "SUP-42" not in _keys(client, "jira-emu-kim")
        log = _get(client, "/issue/SUP-42/changelog", "jira-emu-raj")["values"]
        assert [(i["field"], i["toString"]) for i in log[-1]["items"]] == [
            ("security", "Staff only"),
            ("assignee", None),
        ]


def test_the_people_search_needs_browse_users_and_groups(client: TestClient) -> None:
    assert _get(client, "/users/search", "jira-emu-sync") == []
    assert len(_get(client, "/users/search", "jira-emu-pavel")) == 8


def test_the_project_page_lists_the_issues_the_caller_reads(client: TestClient) -> None:
    staff = client.get("/jira/projects/SUP/issues", headers=bearer("jira-emu-raj"))
    assert staff.status_code == 200 and staff.headers["content-type"].startswith(
        "text/html"
    )
    assert '<a href="/jira/browse/SUP-42">SUP-42</a>' in staff.text
    assert "SUP-48" in staff.text and "Staff only" in staff.text
    assert staff.text.index(">SUP-42<") < staff.text.index(">SUP-48<")
    outsider = client.get("/jira/projects/SUP/issues", headers=bearer("jira-emu-jon"))
    assert outsider.status_code == 200
    assert ">SUP-42<" in outsider.text and "SUP-48" not in outsider.text
    assert client.get("/jira/projects/SUP/issues").status_code == 401


def test_a_project_the_caller_may_not_browse_answers_as_an_absent_one(
    client: TestClient,
) -> None:
    member = client.get("/jira/projects/SEC/issues", headers=bearer("jira-emu-raj"))
    assert member.status_code == 200 and ">SEC-7<" in member.text
    hidden = client.get("/jira/projects/SEC/issues", headers=bearer("jira-emu-jon"))
    absent = client.get("/jira/projects/NOPE/issues", headers=bearer("jira-emu-jon"))
    assert hidden.status_code == absent.status_code == 404
    assert hidden.text == absent.text and "SEC-7" not in hidden.text


def test_signin_opens_the_project_page(client: TestClient) -> None:
    response = client.get(
        "/jira/signin",
        params={"token": "jira-emu-raj", "next": "/jira/projects/SEC/issues"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/jira/projects/SEC/issues"
    assert ">SEC-7<" in client.get("/jira/projects/SEC/issues").text


def test_the_home_page_lists_the_projects_the_reader_opens(client: TestClient) -> None:
    raj = client.get("/jira/", headers=bearer("jira-emu-raj"))
    jon = client.get("/jira/", headers=bearer("jira-emu-jon"))
    assert raj.status_code == jon.status_code == 200
    assert '<a href="/jira/projects/SEC/issues">SEC</a>' in raj.text
    assert '<a href="/jira/projects/SUP/issues">SUP</a>' in jon.text
    assert "/jira/projects/SEC/" not in jon.text
    assert client.get("/jira/").status_code == 401


def test_signin_without_a_page_opens_the_home_page(client: TestClient) -> None:
    for extra in ({}, {"next": "https://elsewhere.example/"}):
        response = client.get(
            "/jira/signin",
            params={"token": "jira-emu-jon", **extra},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/jira/"
    assert ">SUP<" in client.get("/jira/").text


def test_the_issue_page_marks_a_restricted_comment(client: TestClient) -> None:
    page = client.get("/jira/browse/SUP-42", headers=bearer("jira-emu-ada")).text
    restricted = page[page.index('id="comment-10306"') :]
    restricted = restricted[: restricted.index("</li>")]
    assert "Restricted to Administrators" in restricted
    assert '<li class="cmt restricted" id="comment-10306">' in page
    assert '<li class="cmt" id="comment-10301">' in page
    assert "Assignee</dt><dd>" in page and "Raj Iyer" in page


def test_the_project_page_shows_assignees_and_the_readers_projects(
    client: TestClient,
) -> None:
    raj = client.get("/jira/projects/SUP/issues", headers=bearer("jira-emu-raj")).text
    row = raj[raj.index(">SUP-42<") :]
    assert "Raj Iyer" in row[: row.index("</tr>")]
    side = raj[raj.index('<nav class="side"') : raj.index("</nav>")]
    assert 'href="/jira/projects/SUP/issues" aria-current="page"' in side
    assert 'href="/jira/projects/SEC/issues"' in side
    jon = client.get("/jira/projects/SUP/issues", headers=bearer("jira-emu-jon")).text
    assert "/jira/projects/SEC/issues" not in jon
