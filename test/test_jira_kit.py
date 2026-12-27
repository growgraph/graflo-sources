"""The Jira kit end to end: emulator -> core APIDataSource (JQL search, comments per
issue, groups, roles, grants and security levels) -> lake -> SourceRecord records,
episodes and Jira's native access data cast as graph elements."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import requests
from click.testing import CliRunner
from graflo.architecture.contract.bindings import APIConnector
from graflo.lake import FileLake, MemoryLake
from graflo.lake.text import read_text

from graflo_sources.cli import main
from graflo_sources.emulator.app import create_app
from graflo_sources.emulator.testing import LiveEmulator
from graflo_sources.emulator.testing import live_emulator as serve
from graflo_sources.emulator.world import World, load_world
from graflo_sources.episodes import build_episodes
from graflo_sources.index import index_config, landed_records
from graflo_sources.kit import Kit, check_kit, load_kit
from graflo_sources.lander import (
    ApiConnection,
    LandResult,
    land,
    landed_document,
    read_record,
)
from graflo_sources.records import build_source_records, record_containers

from .conftest import KITS, Landing

WORLDS = Path(__file__).resolve().parent / "worlds"

SITE = "T0ORCHARD"
ADA, RAJ, KIM, JON = (f"5f2a1c0e9b3d4a0017a1b00{n}" for n in (1, 2, 3, 4))
SUP, SEC = "10001", "10002"
STAFF = "10200"  # SUP's "Staff only" security level
ISSUE_RESOURCES = ["users", "projects", "issues", "comments"]
# Issues by their immutable ids: SUP-42, SUP-47, SUP-48 (at a security level), its
# sub-task SUP-49, SUP-50 (moved to SEC as SEC-8), SEC-7.
SUP42, SUP47, SUP48, SUP49, SUP50, SEC7 = (
    "10042",
    "10047",
    "10048",
    "10049",
    "10050",
    "10207",
)
PUBLIC = {"visibility_type": "", "visibility_id": ""}
OPEN = {"security_level_id": ""}


@pytest.fixture
def emulator_world() -> World:
    return load_world(WORLDS / "access.yaml")


@pytest.fixture
def jira_kit() -> Kit:
    return load_kit(KITS / "jira")


@pytest.fixture(scope="module")
def shared_ada() -> Iterator[Landing]:
    """The access world landed once as Ada, for the tests that only read it."""
    with serve(create_app(load_world(WORLDS / "access.yaml"))) as live:
        lake = MemoryLake()
        yield Landing.of(
            live, _land(load_kit(KITS / "jira"), live, lake, "jira-emu-ada"), lake
        )


@pytest.fixture
def ada(shared_ada: Landing) -> Landing:
    return shared_ada.copy()


def _land(
    kit: Kit, live: LiveEmulator, lake: MemoryLake, token: str, **kwargs: Any
) -> LandResult:
    return land(
        kit,
        ApiConnection(base_url=f"{live.base_url}/jira", token=token),
        lake,
        installation=SITE,
        clock=live.emulator.now,
        **kwargs,
    )


def _ids(result: LandResult, *resources: str, written: bool = False) -> set[str]:
    return {
        r.record_id
        for r in result.records
        if r.resource in resources and (r.written or not written)
    }


def test_the_jira_kit_checks_clean(jira_kit: Kit) -> None:
    assert check_kit(jira_kit) == []
    assert jira_kit.provider == "jira"


def test_a_site_admin_lands_issues_comments_roles_and_grants(ada: Landing) -> None:
    result = ada.result
    assert _ids(result, "issues") == {SUP42, SUP47, SUP48, SUP49, SUP50, SEC7}
    assert _ids(result, "projects") == {SUP, SEC}
    assert len(_ids(result, "users")) == 8
    # restricted comments are landed too: the ingesting account reads them all
    assert _ids(result, "comments") == {
        f"{SUP42}:10301",
        f"{SUP42}:10302",
        f"{SUP42}:10306",
        f"{SUP42}:10308",
        f"{SUP47}:10304",
        f"{SUP48}:10307",
        f"{SUP50}:10309",
        f"{SEC7}:10305",
    }
    assert f"{SEC}:10101" in _ids(result, "roles")
    actors = [
        read_record(ada.lake, r) for r in result.records if r.resource == "role_actors"
    ]
    assert {
        a["actorUser"]["accountId"]
        for a in actors
        if a and a["role"] == 10101 and "actorUser" in a
    } == {ADA}
    assert {
        a["actorGroup"]["name"]
        for a in actors
        if a and a["role"] == 10101 and "actorGroup" in a
    } == {"security-team"}
    grants = [
        read_record(ada.lake, r)
        for r in result.records
        if r.resource == "permission_grants"
    ]
    assert {
        (g["project"], g["holder"]["type"])
        for g in grants
        if g and g["permission"] == "BROWSE_PROJECTS"
    } == {(SUP, "applicationRole"), (SUP, "projectRole"), (SEC, "projectRole")}
    # comment rows carry the issue id and project id they were fetched with
    comment = next(
        read_record(ada.lake, r) for r in result.records if r.resource == "comments"
    )
    assert {"issue", "project"} <= set(comment)
    assert result.high_water == {"jira_issues": "2026-10-15T15:34:00.000+0000"}


def test_a_re_pull_from_the_watermark_lands_only_the_changed_issue(
    jira_kit: Kit, ada: Landing
) -> None:
    live, first, lake = ada.live, ada.result, ada.lake
    first_units = build_source_records(
        first.records, jira_kit.texts, lake, run_id="run-1"
    ).records
    live.emulator.advance(2 * 3600)  # past the correcting comment
    since = {"jira_issues": first.high_water["jira_issues"]}  # as printed
    held = set(lake.objects)
    again = _land(jira_kit, live, lake, "jira-emu-ada", since=since)
    # the search returns the issues updated since the mark's minute
    assert _ids(again, "issues") == {SUP42, SUP47}
    assert _ids(again, "issues", written=True) == {SUP42}
    assert _ids(again, "comments", written=True) == {f"{SUP42}:10303"}
    assert again.high_water == {"jira_issues": "2026-10-16T10:30:00.000+0000"}

    changed = [r for r in again.records if r.written]
    units = build_source_records(changed, jira_kit.texts, lake, run_id="run-1").records
    assert {u.source_record_id for u in units} == {
        "jira:10042#symptom",
        "jira:10042#site",
        "jira:10042#next-steps",
        "jira:10042:10303",
    }
    # an unchanged description keeps its texts; the comment is new
    before = {u.source_record_id: u.content_hash for u in first_units}
    assert all(
        u.content_hash == before[u.source_record_id]
        for u in units
        if "#" in u.source_record_id
    )
    assert "jira:10042:10303" not in before
    assert all(read_text(lake, u.text_ref) for u in units)
    assert set(lake.objects) > held


def test_the_printed_mark_resumes_as_a_jql_minute(
    jira_kit: Kit, live_emulator: LiveEmulator
) -> None:
    connector = next(
        c
        for c in jira_kit.manifest().require_bindings().connectors
        if c.name == "jira_issues"
    )
    assert isinstance(connector, APIConnector) and connector.watermark is not None
    assert connector.watermark.render("2026-10-15T15:34:00.000+0000") == {
        "jql": "updated >= '2026-10-15 15:34' ORDER BY updated ASC"
    }
    # the strict façade takes it: a raw Jira time in JQL would be a 400
    resumed = _land(
        jira_kit,
        live_emulator,
        MemoryLake(),
        "jira-emu-ada",
        since={"jira_issues": "2026-10-15T15:34:00.000+0000"},
        resources=["issues"],
    )
    assert _ids(resumed, "issues") == {SUP42, SUP47}  # not SEC-7 or SUP-48


def test_a_token_lands_only_the_projects_its_person_may_browse(
    jira_kit: Kit, live_emulator: LiveEmulator
) -> None:
    jon = _land(
        jira_kit,
        live_emulator,
        MemoryLake(),
        "jira-emu-jon",
        resources=ISSUE_RESOURCES,
    )
    assert _ids(jon, "issues") == {SUP42, SUP47}
    assert _ids(jon, "projects") == {SUP}
    assert not any(i.startswith((SEC7, SUP48)) for i in _ids(jon, "comments"))
    # comments restricted to a role or a group he is not in are not served to him
    assert _ids(jon, "comments") == {
        f"{SUP42}:10301",
        f"{SUP42}:10302",
        f"{SUP47}:10304",
    }
    raj = _land(
        jira_kit,
        live_emulator,
        MemoryLake(),
        "jira-emu-raj",
        resources=ISSUE_RESOURCES,
    )
    assert {SEC7, SUP48, SUP49, SUP50} <= _ids(raj, "issues")
    # roles and permission schemes are a site admin's to read
    with pytest.raises(requests.HTTPError) as caught:
        _land(
            jira_kit, live_emulator, MemoryLake(), "jira-emu-raj", resources=["roles"]
        )
    assert caught.value.response is not None
    assert caught.value.response.status_code == 404


def test_source_records_carry_sections_permalinks_containers_and_person_keys(
    jira_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    landed = ada.result
    site = f"{ada.live.base_url}/jira"
    result = build_source_records(
        landed.records, jira_kit.texts, lake, base_url=site, run_id="run-1"
    )
    # restricted text is emitted, under its native container
    assert result.skipped == []
    records = {r.source_record_id: r for r in result.records}
    assert {k: r.container for k, r in records.items()} == {
        "jira:10042#symptom": {"project_id": SUP, **OPEN, **PUBLIC},
        "jira:10042#site": {"project_id": SUP, **OPEN, **PUBLIC},
        "jira:10042#next-steps": {"project_id": SUP, **OPEN, **PUBLIC},
        "jira:10047#_top": {"project_id": SUP, **OPEN, **PUBLIC},
        "jira:10048#_top": {"project_id": SUP, "security_level_id": STAFF, **PUBLIC},
        # a sub-task is at its parent's level
        "jira:10049#_top": {"project_id": SUP, "security_level_id": STAFF, **PUBLIC},
        # moved to SEC, which has no security scheme
        "jira:10050#_top": {"project_id": SEC, **OPEN, **PUBLIC},
        "jira:10207#scope": {"project_id": SEC, **OPEN, **PUBLIC},
        "jira:10207#handling": {"project_id": SEC, **OPEN, **PUBLIC},
        "jira:10042:10301": {"project_id": SUP, **OPEN, **PUBLIC},
        "jira:10042:10302": {"project_id": SUP, **OPEN, **PUBLIC},
        # by the role's id, not its name
        "jira:10042:10306": {
            "project_id": SUP,
            **OPEN,
            "visibility_type": "role",
            "visibility_id": "10002",
        },
        # by the group's id, not its name
        "jira:10042:10308": {
            "project_id": SUP,
            **OPEN,
            "visibility_type": "group",
            "visibility_id": "3f1c0d7e-5a2b-4c11-9e00-000000000003",
        },
        "jira:10047:10304": {"project_id": SUP, **OPEN, **PUBLIC},
        "jira:10048:10307": {"project_id": SUP, "security_level_id": STAFF, **PUBLIC},
        "jira:10050:10309": {"project_id": SEC, **OPEN, **PUBLIC},
        "jira:10207:10305": {"project_id": SEC, **OPEN, **PUBLIC},
    }
    site_section = records["jira:10042#site"]
    assert site_section.media_type == "text/plain" and site_section.lake_pointer == ""
    assert lake.get(site_section.lake_key).decode() == (
        "Site\n\nOslo, clinic 2. The customer's IT team is the contact."
    )
    assert site_section.thread_id == "jira:10042"
    assert site_section.metadata == {"key": "SUP-42"}
    assert site_section.author_key == "jon.berg@orchard-labs.example"
    assert site_section.written_at == "2026-10-13T08:12:00.000+0000"  # fields.created
    assert site_section.source_uri == f"{site}/browse/SUP-42"
    comment = records["jira:10207:10305"]
    assert comment.thread_id == "jira:10207"
    assert comment.metadata == {"key": "SEC-7"}
    assert comment.author_key == "kim.sato@orchard-labs.example"
    assert comment.source_uri == f"{site}/browse/SEC-7?focusedCommentId=10305"

    # the permalink opens the issue page, for a reader of its project only
    page = requests.get(
        comment.source_uri or "",
        headers={"Authorization": "Bearer jira-emu-raj"},
        timeout=5,
    )
    assert page.status_code == 200 and 'id="comment-10305"' in page.text
    hidden = requests.get(
        comment.source_uri or "",
        headers={"Authorization": "Bearer jira-emu-jon"},
        timeout=5,
    )
    assert hidden.status_code == 404 and "Porto" not in hidden.text


def test_records_and_issues_land_on_the_persons_agent(
    jira_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    landed = ada.result
    model = jira_kit.manifest().require_ingestion_model()
    record = next(
        r
        for r in build_source_records(
            landed.records, jira_kit.texts, lake, run_id="run-1"
        ).records
        if r.source_record_id == "jira:10047:10304"
    )
    entities = (
        model.fetch_resource("source_records")
        .cast_document(record.model_dump(mode="json"))
        .entities
    )
    (agent,) = entities["Agent"]
    assert agent == {"agent_id": "ada.holm@orchard-labs.example"}
    ((source, target, props),) = entities[("SourceRecord", "Agent", "wasAttributedTo")]
    assert source["source_record_id"] == record.source_record_id
    assert target["agent_id"] == "ada.holm@orchard-labs.example"
    assert props == {"role": "author"}

    issue = next(
        read_record(lake, r)
        for r in landed.records
        if r.resource == "issues" and r.record_id == SUP47
    )
    cast = model.fetch_resource("issues").cast_document(issue).entities
    assert {
        "key": "SUP-47",
        "issue_id": "10047",
        "summary": "Oslo sync stops intermittently",
        "status": "Closed",
        "priority": "Medium",
        "issue_type": "Bug",
        "subtask": False,
        "created": datetime(2026, 10, 13, 14, 5, tzinfo=UTC),
        "updated": datetime(2026, 10, 15, 15, 34, tzinfo=UTC),
        "project_id": SUP,
        "security_level_id": None,
        "parent_id": None,
    } in cast["Issue"]
    ((_, project, _),) = cast[("Issue", "Project", "inProject")]
    assert project == {"project_id": SUP}
    ((_, reporter, _),) = cast[("Issue", "Agent", "reportedBy")]
    assert reporter == {"agent_id": "ada.holm@orchard-labs.example"}
    # the outward link, named by its type; SUP-42 holds the inward side and writes none
    ((frm, to, _),) = cast[("Issue", "Issue", "duplicates")]
    assert (frm["issue_id"], to) == (SUP47, {"issue_id": SUP42})
    assert [k for k in cast if isinstance(k, tuple) and k[1] == "Issue"] == [
        ("Issue", "Issue", "duplicates")
    ]
    target = next(
        read_record(lake, r)
        for r in landed.records
        if r.resource == "issues" and r.record_id == SUP42
    )
    held = model.fetch_resource("issues").cast_document(target).entities
    assert not [k for k in held if isinstance(k, tuple) and k[1] == "Issue"]
    assert {i["key"]: i["status"] for i in held["Issue"]} == {"SUP-42": "In Progress"}

    user = next(read_record(lake, r) for r in landed.records if r.resource == "users")
    (person,) = model.fetch_resource("users").cast_document(user).entities["Agent"]
    assert person["agent_id"] == person["email"] == user["emailAddress"]
    assert person["atlassian_id"] == user["accountId"]


def test_every_record_is_about_its_issue_and_its_episode_knows_it(
    jira_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    landed = ada.result
    records = build_source_records(
        landed.records, jira_kit.texts, lake, run_id="run-1"
    ).records
    model = jira_kit.manifest().require_ingestion_model()
    resource = model.fetch_resource("source_records")
    issues = {
        r.record_id: read_record(lake, r)["key"]
        for r in landed.records
        if r.resource == "issues"
    }
    assert records
    for record in records:
        issue = record.thread_id.removeprefix("jira:")
        assert record.subject is not None
        assert record.subject.model_dump() == {
            "vertex_type": "Issue",
            "key": {"issue_id": issue},
            "label": issues[issue],
        }
        cast = resource.cast_document(record.model_dump(mode="json")).entities
        ((source, target, _),) = cast[("SourceRecord", "Issue", "about")]
        assert source["source_record_id"] == record.source_record_id
        assert target == {"issue_id": issue}
        # a reference to the issue, never a write of it
        assert "Issue" not in cast
    # a record without a subject writes no edge
    bare = records[0].model_copy(update={"subject": None})
    cast = resource.cast_document(bare.model_dump(mode="json")).entities
    assert ("SourceRecord", "Issue", "about") not in cast
    assert "SourceRecord" in cast

    episodes = build_episodes(records, lake)
    assert len(episodes) == len(records)
    for episode in episodes:
        issue = episode.source_id.removeprefix("jira:").split(":")[0].split("#")[0]
        (known,) = episode.known
        assert (known.vertex_type, known.key, known.role, known.label) == (
            "Issue",
            {"issue_id": issue},
            "subject",
            issues[issue],
        )


def test_a_comments_author_is_not_its_issues_reporter(
    jira_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    records = build_source_records(
        ada.result.records, jira_kit.texts, lake, run_id="run-1"
    ).records
    comment = next(r for r in records if r.source_record_id == "jira:10047:10304")
    resource = jira_kit.manifest().require_ingestion_model()
    cast = (
        resource.fetch_resource("source_records")
        .cast_document(comment.model_dump(mode="json"))
        .entities
    )
    assert {k for k in cast if isinstance(k, tuple)} == {
        ("SourceRecord", "Agent", "wasAttributedTo"),
        ("SourceRecord", "Issue", "about"),
    }


def test_a_person_whose_email_is_hidden_reports_no_issue(jira_kit: Kit) -> None:
    issue = {
        "key": "SUP-1",
        "id": "1",
        "fields": {
            "reporter": {"accountId": "a1", "displayName": "Hidden"},
            "assignee": {"accountId": "a2", "emailAddress": "raj@orchard-labs.example"},
        },
    }
    model = jira_kit.manifest().require_ingestion_model()
    cast = model.fetch_resource("issues").cast_document(issue).entities
    assert ("Issue", "Agent", "reportedBy") not in cast
    ((_, assignee, _),) = cast[("Issue", "Agent", "assignedTo")]
    assert assignee == {"agent_id": "raj@orchard-labs.example"}


def test_a_link_type_the_kit_does_not_map_writes_no_edge(jira_kit: Kit) -> None:
    model = jira_kit.manifest().require_ingestion_model()
    issue = {
        "key": "SUP-1",
        "id": "1",
        "fields": {
            "issuelinks": [
                {
                    "type": {"outward": "causes"},
                    "outwardIssue": {"id": "2", "key": "SUP-2"},
                },
                {
                    "type": {"outward": "blocks"},
                    "outwardIssue": {"id": "3", "key": "SUP-3"},
                },
            ]
        },
    }
    cast = model.fetch_resource("issues").cast_document(issue).entities
    links = {k: v for k, v in cast.items() if isinstance(k, tuple) and k[1] == "Issue"}
    assert {
        k: [(s["issue_id"], t["issue_id"]) for s, t, _ in v] for k, v in links.items()
    } == {("Issue", "Issue", "blocks"): [("1", "3")]}


def test_episodes_carry_the_issues_earlier_text_and_the_later_correction(
    jira_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    live_emulator.emulator.advance(2 * 3600)
    landed = _land(jira_kit, live_emulator, lake, "jira-emu-ada")
    records = build_source_records(
        landed.records, jira_kit.texts, lake, run_id="run-1"
    ).records
    episodes = {e.source_id: e for e in build_episodes(records, lake, context_window=5)}
    correction = episodes["jira:10042:10303"]
    assert correction.text.startswith("Correction to my earlier comment")
    # the description, written when the issue was opened, in document order
    assert [c.source_id for c in correction.context] == [
        "jira:10042#symptom",
        "jira:10042#site",
        "jira:10042#next-steps",
        "jira:10042:10301",
        "jira:10042:10302",
    ]
    assert "build 3.1" in correction.context[3].text
    assert correction.metadata["thread_id"] == "jira:10042"
    assert correction.metadata["container.project_id"] == SUP
    # restricted comments of the thread are in other containers: never context
    joined = " ".join(c.text for c in correction.context)
    assert "approve a service credit" not in joined and "Leads only" not in joined
    restricted = episodes["jira:10042:10308"]
    assert restricted.context == []
    secret = episodes["jira:10207:10305"]
    assert [c.source_id for c in secret.context] == [
        "jira:10207#scope",
        "jira:10207#handling",
    ]


def _cast(kit: Kit, result: LandResult, lake: MemoryLake) -> dict[Any, list[Any]]:
    """Every entity the kit's resources cast from the landed records, by kind."""
    model = kit.manifest().require_ingestion_model()
    found: dict[Any, list[Any]] = {}
    for item in result.records:
        doc = landed_document(lake, item)
        entities = model.fetch_resource(item.resource).cast_document(doc)
        for kind, docs in entities.entities.items():
            found.setdefault(kind, []).extend(docs)
    return found


def _written(docs: list[dict[str, Any]], identity: str) -> list[dict[str, Any]]:
    """The vertex docs that carry their identity: the ones the writer writes."""
    return [d for d in docs if d.get(identity) is not None and len(d) > 1]


def test_jiras_access_data_is_cast_as_its_own_graph_elements(
    jira_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    result = ada.result
    cast = _cast(jira_kit, result, lake)
    accounts = {a["account_id"]: a for a in cast["JiraAccount"]}
    assert len(accounts) == len(cast["JiraAccount"]) == 8
    assert all(
        type(a["active"]) is bool and a["account_type"] for a in accounts.values()
    )
    assert accounts["5f2a1c0e9b3d4a0017a1b006"]["active"] is False
    app = accounts["712020:5e0c2b9a-orchard-sync"]
    assert (app["account_type"], app["app_type"]) == ("app", "service")
    assert accounts["5f2a1c0e9b3d4a0017a1b007"]["email"] is None  # hidden

    groups = {g["group_id"]: g["name"] for g in cast["Group"] if "name" in g}
    assert len(groups) == 5 and "support-leads" in groups.values()
    member_of = {
        (a["account_id"], groups[g["group_id"]])
        for a, g, _ in cast[("JiraAccount", "Group", "memberOf")]
    }
    assert ("5f2a1c0e9b3d4a0017a1b006", "support-agents") in member_of  # inactive too
    ((group, product, _),) = cast[("Group", "ApplicationRole", "grantsApp")]
    assert (groups[group["group_id"]], product["key"]) == (
        "jira-software-users",
        "jira-software",
    )

    roles = {r["role_id"]: r["name"] for r in _written(cast["ProjectRole"], "role_id")}
    assert len(roles) == len(_written(cast["ProjectRole"], "role_id")) == 4
    actors = {
        (kind, endpoint, roles[role["role_id"]], props["project_id"])
        for kind, edge in (("user", "JiraAccount"), ("group", "Group"))
        for source, role, props in cast[(edge, "ProjectRole", "roleActor")]
        for endpoint in [source.get("account_id") or source.get("group_id")]
    }
    assert (
        "user",
        "712020:5e0c2b9a-orchard-sync",
        "atlassian-addons-project-access",
        SUP,
    ) in actors
    assert ("group", "3f1c0d7e-5a2b-4c11-9e00-000000000004", "Security", SEC) in actors

    grants = {g["grant_id"]: g for g in _written(cast["PermissionGrant"], "grant_id")}
    assert len(grants) == len(_written(cast["PermissionGrant"], "grant_id")) == 10
    assert grants[10100] == {
        "grant_id": 10100,
        "permission": "BROWSE_PROJECTS",
        "holder_type": "applicationRole",
        "parameter": None,  # any logged-in user with product access
    }
    assert grants[10200]["parameter"] == "10101"
    grant_in = {
        (g["grant_id"], p["project_id"])
        for g, p, _ in cast[("PermissionGrant", "Project", "grantIn")]
    }
    assert (10100, SUP) in grant_in and (10200, SEC) in grant_in and len(grant_in) == 10

    (level,) = _written(cast["SecurityLevel"], "level_id")
    assert (level["level_id"], level["name"]) == (STAFF, "Staff only")
    level_of = [
        (lv["level_id"], p["project_id"])
        for lv, p, _ in cast[("SecurityLevel", "Project", "levelOf")]
    ]
    assert level_of == [(STAFF, SUP)]
    holders = {
        m["member_id"]: (m["holder_type"], m["parameter"]) for m in cast["LevelMember"]
    }
    assert holders == {
        10400: ("projectRole", "10002"),
        10401: ("group", "3f1c0d7e-5a2b-4c11-9e00-000000000003"),
    }
    member_in = {
        (m["member_id"], lv["level_id"])
        for m, lv, _ in cast[("LevelMember", "SecurityLevel", "memberIn")]
    }
    assert member_in == {(10400, STAFF), (10401, STAFF)}
    projects = {p["project_id"]: p for p in _written(cast["Project"], "key")}
    assert {k: p["lead_account_id"] for k, p in projects.items()} == {
        SUP: ADA,
        SEC: RAJ,
    }
    issues = {i["issue_id"]: i for i in cast["Issue"] if "key" in i}
    assert (
        issues[SUP49]["security_level_id"] == STAFF
        and issues[SUP49]["parent_id"] == SUP48
        and issues[SUP49]["subtask"]
    )
    assert issues[SUP50]["project_id"] == SEC and issues[SUP50]["key"] == "SEC-8"


def test_restricted_records_land_with_their_container_fields(
    jira_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    landed = ada.result
    model = jira_kit.manifest().require_ingestion_model()
    record = next(
        r
        for r in build_source_records(
            landed.records, jira_kit.texts, lake, run_id="run-1"
        ).records
        if r.source_record_id == "jira:10042:10306"
    )
    entities = (
        model.fetch_resource("source_records")
        .cast_document(record.model_dump(mode="json"))
        .entities
    )
    (source,) = entities["SourceRecord"]
    assert {
        k: source[k]
        for k in ("project_id", "security_level_id", "visibility_type", "visibility_id")
    } == {
        "project_id": SUP,
        "security_level_id": None,
        "visibility_type": "role",
        "visibility_id": "10002",
    }
    assert record.written_at is not None
    assert source["written_at"] == datetime.fromisoformat(record.written_at)
    assert "zone_key" not in source


def test_an_inactive_token_lands_nothing(
    jira_kit: Kit, live_emulator: LiveEmulator
) -> None:
    with pytest.raises(requests.HTTPError) as caught:
        _land(
            jira_kit,
            live_emulator,
            MemoryLake(),
            "jira-emu-otto",
            resources=ISSUE_RESOURCES,
        )
    assert caught.value.response is not None
    assert caught.value.response.status_code == 401


def test_the_cli_lands_jira_and_emits_its_records(
    live_emulator: LiveEmulator, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JIRA_SOURCE_TOKEN", "jira-emu-ada")
    runner = CliRunner()
    landed = runner.invoke(
        main,
        [
            "land",
            "--kit",
            str(KITS / "jira"),
            "--base-url",
            f"{live_emulator.base_url}/jira",
            "--token-env",
            "JIRA_SOURCE_TOKEN",
            "--lake",
            str(tmp_path / "lake"),
            "--installation",
            SITE,
        ],
    )
    assert landed.exit_code == 0, landed.output

    out = tmp_path / "records.jsonl"
    result = runner.invoke(
        main,
        [
            "records",
            "--kit",
            str(KITS / "jira"),
            "--lake",
            str(tmp_path / "lake"),
            "--installation",
            SITE,
            "--all",
            "--base-url",
            f"{live_emulator.base_url}/jira",
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    rows = {
        row["source_record_id"]: row
        for row in (json.loads(line) for line in out.read_text().splitlines())
    }
    assert "jira:10042#next-steps" in rows and "jira:10207:10305" in rows
    assert rows["jira:10048:10307"]["container"]["security_level_id"] == STAFF


def test_the_cli_lands_only_the_resources_named(
    live_emulator: LiveEmulator, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JIRA_SOURCE_TOKEN", "jira-emu-jon")  # no site admin
    names = [arg for resource in ISSUE_RESOURCES for arg in ("--resource", resource)]
    result = CliRunner().invoke(
        main,
        [
            "land",
            "--kit",
            str(KITS / "jira"),
            "--base-url",
            f"{live_emulator.base_url}/jira",
            "--token-env",
            "JIRA_SOURCE_TOKEN",
            "--lake",
            str(tmp_path / "lake"),
            "--installation",
            SITE,
            *names,
        ],
    )
    assert result.exit_code == 0, result.output
    rows = landed_records(
        index_config(FileLake(tmp_path / "lake"), SITE, "jira"),
        installation=SITE,
        kit="jira",
    )
    assert {r.resource for r in rows} == set(ISSUE_RESOURCES)
    assert {r.record_id for r in rows if r.resource == "issues"} == {SUP42, SUP47}


def test_a_moved_issue_keeps_its_ids(jira_kit: Kit) -> None:
    raw = load_world(WORLDS / "access.yaml").model_dump(mode="json")
    sup47 = next(i for i in raw["issues"] if i["key"] == "SUP-47")
    sup47["edits"].append(
        {"at": "2026-10-16T12:00:00Z", "key": "SEC-9", "project": "SEC"}
    )
    sup47["summary"] = "Oslo sync stops now and then"
    with serve(create_app(World.model_validate(raw))) as live:
        lake = MemoryLake()
        before = _land(jira_kit, live, lake, "jira-emu-ada")
        units = build_source_records(
            before.records, jira_kit.texts, lake, run_id="run-1"
        ).records
        live.emulator.advance(4 * 3600)
        after = _land(jira_kit, live, lake, "jira-emu-ada")
        moved = build_source_records(
            after.records, jira_kit.texts, lake, run_id="run-1"
        ).records
    assert _ids(after, "issues") == _ids(before, "issues")
    old = {u.source_record_id: u for u in units if u.thread_id == "jira:10047"}
    new = {u.source_record_id: u for u in moved if u.thread_id == "jira:10047"}
    assert set(new) == set(old) == {"jira:10047#_top", "jira:10047:10304"}
    assert {u.metadata["key"] for u in old.values()} == {"SUP-47"}
    assert {u.metadata["key"] for u in new.values()} == {"SEC-9"}
    # its container follows the project; SEC has no security scheme
    assert {u.container["project_id"] for u in old.values()} == {SUP}
    assert {
        (u.container["project_id"], u.container["security_level_id"])
        for u in new.values()
    } == {(SEC, "")}
    issue = next(
        read_record(lake, r)
        for r in after.records
        if r.resource == "issues" and r.record_id == SUP47
    )
    cast = jira_kit.manifest().require_ingestion_model().fetch_resource("issues")
    (vertex,) = [v for v in cast.cast_document(issue).entities["Issue"] if "key" in v]
    assert (vertex["issue_id"], vertex["key"], vertex["project_id"]) == (
        SUP47,
        "SEC-9",
        SEC,
    )


# --- run stamps, re-landing, one doc per identity ------------------------------------

NATIVE = {
    "JiraAccount": "account_id",
    "Group": "group_id",
    "ApplicationRole": "key",
    "ProjectRole": "role_id",
    "PermissionGrant": "grant_id",
    "SecurityLevel": "level_id",
    "LevelMember": "member_id",
    "Project": "project_id",
}
STAMPED = {
    ("JiraAccount", "Group", "memberOf"),
    ("Group", "ApplicationRole", "grantsApp"),
    ("JiraAccount", "ProjectRole", "roleActor"),
    ("Group", "ProjectRole", "roleActor"),
    ("PermissionGrant", "Project", "grantIn"),
    ("SecurityLevel", "Project", "levelOf"),
    ("LevelMember", "SecurityLevel", "memberIn"),
}


def test_every_access_edge_and_its_container_carry_the_runs_stamp(
    jira_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    result = ada.result
    cast = _cast(jira_kit, result, lake)
    stamp = "2026-10-16T09:00:00.000000Z"
    for kind in STAMPED:
        assert cast[kind] and {p["seen_at"] for _, _, p in cast[kind]} == {stamp}, kind
    fields = {
        "Group": ["members_seen_at"],
        "ApplicationRole": ["groups_seen_at"],
        "SecurityLevel": ["members_seen_at"],
        "Project": ["actors_seen_at", "grants_seen_at", "levels_seen_at"],
    }
    for kind, names in fields.items():
        docs = [d for d in cast[kind] if len(d) > 1]
        assert docs and all(d[n] == stamp for d in docs for n in names), kind
    # SEC uses no security scheme: stamped all the same, so no old levelOf holds
    (sec,) = [p for p in cast["Project"] if p["project_id"] == SEC]
    assert sec["levels_seen_at"] == stamp
    assert all(
        p["project_id"] != SEC
        for _, p, _ in cast[("SecurityLevel", "Project", "levelOf")]
    )


def test_native_access_types_are_cast_once_per_identity_and_never_as_stubs(
    jira_kit: Kit, ada: Landing
) -> None:
    lake = ada.lake
    cast = _cast(jira_kit, ada.result, lake)
    for kind, identity in NATIVE.items():
        ids = [d[identity] for d in cast[kind]]
        assert len(ids) == len(set(ids)), kind
        assert all(set(d) - {identity} for d in cast[kind]), kind


def test_a_moved_or_re_levelled_issue_re_lands_with_its_new_container(
    jira_kit: Kit,
) -> None:
    raw = load_world(WORLDS / "access.yaml").model_dump(mode="json")
    sup47 = next(i for i in raw["issues"] if i["key"] == "SUP-47")
    sup47["edits"].append(
        {"at": "2026-10-16T12:00:00Z", "key": "SEC-9", "project": "SEC"}
    )
    sup42 = next(i for i in raw["issues"] if i["key"] == "SUP-42")
    sup42["edits"].append({"at": "2026-10-16T12:00:00Z", "security": STAFF})
    with serve(create_app(World.model_validate(raw))) as live:
        lake = MemoryLake()
        before = _land(jira_kit, live, lake, "jira-emu-ada")
        live.emulator.advance(4 * 3600)
        after = _land(jira_kit, live, lake, "jira-emu-ada")
    combined = [*before.records, *after.records]
    for order in (combined, list(reversed(combined))):
        records = {
            r.source_record_id: r
            for r in build_source_records(
                order, jira_kit.texts, lake, run_id="run-1"
            ).records
        }
        assert records["jira:10047:10304"].container["project_id"] == SEC
        assert records["jira:10047#_top"].container["project_id"] == SEC
        assert records["jira:10042#site"].container["security_level_id"] == STAFF
        assert records["jira:10042:10301"].container["security_level_id"] == STAFF


def test_each_issue_comment_and_project_record_has_its_container(
    jira_kit: Kit, ada: Landing
) -> None:
    assert jira_kit.content_resources == {"issues", "comments"}
    assert jira_kit.contained_resources == {"issues", "comments", "projects"}
    lake = ada.lake
    landed = ada.result
    containers = record_containers(jira_kit, landed.records, lake)

    assert set(containers) == {
        (r.resource, r.record_id)
        for r in landed.records
        if r.resource in {"issues", "comments", "projects"}
    }
    # a project is in itself
    assert containers[("projects", SUP)] == {"project_id": SUP}
    assert containers[("projects", SEC)] == {"project_id": SEC}
    assert containers[("issues", SUP42)] == {"project_id": SUP, **OPEN, **PUBLIC}
    # a sub-task is at its parent's level
    assert containers[("issues", SUP49)] == {
        "project_id": SUP,
        "security_level_id": STAFF,
        **PUBLIC,
    }
    # a comment reads its project and level through its issue, its role by id
    assert containers[("comments", f"{SUP48}:10307")] == {
        "project_id": SUP,
        "security_level_id": STAFF,
        **PUBLIC,
    }
    assert containers[("comments", f"{SUP42}:10306")] == {
        "project_id": SUP,
        **OPEN,
        "visibility_type": "role",
        "visibility_id": "10002",
    }
    # each agrees with the SourceRecords built from the same record
    built = build_source_records(
        landed.records, jira_kit.texts, lake, run_id="run-1"
    ).records
    for record in built:
        issue, _, rest = record.source_record_id.removeprefix("jira:").partition(":")
        ref = (
            ("comments", f"{issue}:{rest}") if rest else ("issues", issue.split("#")[0])
        )
        assert containers[ref] == record.container, record.source_record_id


def test_a_comment_whose_issue_was_not_landed_has_no_container(
    jira_kit: Kit, live_emulator: LiveEmulator
) -> None:
    lake = MemoryLake()
    landed = _land(
        jira_kit, live_emulator, lake, "jira-emu-ada", resources=["comments"]
    )
    comments = [r for r in landed.records if r.resource == "comments"]
    assert comments

    containers = record_containers(jira_kit, comments, lake)

    assert containers == {("comments", r.record_id): None for r in comments}
