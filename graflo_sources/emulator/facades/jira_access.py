"""Jira Cloud's read rule over the fixture world.

``holds(P, h, I)`` for a holder ``h`` against the issue's project π:
``anyone`` always; ``applicationRole(a)`` when P is in a group granted ``a``
(no ``a``: any product); ``group(g)`` when P is in ``g``; ``user(u)`` when P is
``u``; ``projectRole(r)`` when P is an actor of ``r`` in π, groups expanded;
``projectLead`` the lead of π; ``reporter`` and ``assignee`` of the issue.

* ``Browse(P, I)``: P is active and a ``BROWSE_PROJECTS`` grant of π's scheme
  holds for P.
* ``ReadIssue(P, I)``: ``Browse(P, I)`` and, when the issue (a sub-task: its
  parent) has a security level, a member of that level holds for P.
* ``ReadComment(P, C)``: ``ReadIssue`` and, when the comment is restricted, P
  is in its group or an actor of its role in the issue's current project.

A project-level check holds when a grant holds without issue data, or holds
for one of the project's issues.
"""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict

from ..world import Holder, Project, World

#: Permission key -> (id, name, type) as ``/mypermissions`` reports them.
PERMISSIONS: dict[str, tuple[str, str, str]] = {
    "ADMINISTER": ("0", "Administer Jira", "GLOBAL"),
    "USER_PICKER": ("27", "Browse users and groups", "GLOBAL"),
    "BROWSE_PROJECTS": ("10", "Browse Projects", "PROJECT"),
    "CREATE_ISSUES": ("11", "Create Issues", "PROJECT"),
    "ADD_COMMENTS": ("15", "Add Comments", "PROJECT"),
    "ADMINISTER_PROJECTS": ("23", "Administer Projects", "PROJECT"),
    "SET_ISSUE_SECURITY": ("26", "Set Issue Security", "PROJECT"),
}
BROWSE = "BROWSE_PROJECTS"
PER_ISSUE = {"reporter", "assignee"}


class IssueFacts(BaseModel):
    """What the rule reads of an issue as it stands now."""

    model_config = ConfigDict(extra="forbid")

    project: str
    reporter: str | None = None
    assignee: str | None = None
    security: str | None = None


def is_active(world: World, person: str | None) -> bool:
    """Whether *person* has an active Atlassian account."""
    if person is None:
        return False
    found = world.person(person)
    return found.on("jira") and found.jira.active


def groups_of(world: World, person: str) -> set[str]:
    """Names of the groups *person* is in."""
    return {g.name for g in world.groups if person in g.members}


def has_product(world: World, person: str, key: str | None) -> bool:
    """Whether *person* has product access to *key*, or to any product."""
    mine = groups_of(world, person)
    return any(
        (not key or role.key == key) and mine & set(role.groups)
        for role in world.application_roles
    )


def role_actors(world: World, project: Project, role: int) -> set[str]:
    """The people who are actors of *role* in *project*, groups expanded."""
    found: set[str] = set()
    for actors in project.roles:
        if actors.role != role:
            continue
        found.update(actors.users)
        for name in actors.groups:
            group = world.group(name)
            found.update(group.members if group else [])
    return found


def holds(
    world: World,
    person: str,
    holder: Holder,
    project: Project,
    issue: IssueFacts | None,
) -> bool:
    """Whether *holder* names *person*, for *issue* or, without one, for the
    project as a whole (where a per-issue holder never holds)."""
    match holder.type:
        case "anyone":
            return True
        case "applicationRole":
            return has_product(world, person, holder.parameter)
        case "group":
            return holder.parameter in groups_of(world, person)
        case "user":
            return holder.parameter == person
        case "projectRole":
            return person in role_actors(world, project, int(holder.parameter or 0))
        case "projectLead":
            return project.lead == person
        case "reporter":
            return issue is not None and issue.reporter == person
        case "assignee":
            return issue is not None and issue.assignee == person
    return False


def has_permission(
    world: World,
    person: str | None,
    permission: str,
    project: Project,
    issue: IssueFacts | None = None,
) -> bool:
    """Whether *permission* holds for *person* on *issue*, or on *project*
    without issue data."""
    if not is_active(world, person):
        return False
    assert person is not None
    scheme = world.permission_scheme(project.permission_scheme)
    return scheme is not None and any(
        grant.permission == permission
        and holds(world, person, grant.holder, project, issue)
        for grant in scheme.grants
    )


def project_permission(
    world: World,
    person: str | None,
    permission: str,
    project: Project,
    issues: Iterable[IssueFacts] = (),
) -> bool:
    """Whether *permission* holds in *project*: without issue data, or for one
    of its *issues*."""
    if has_permission(world, person, permission, project):
        return True
    return any(
        has_permission(world, person, permission, project, issue)
        for issue in issues
        if issue.project == project.key
    )


def in_level(
    world: World, person: str, level_id: str, project: Project, issue: IssueFacts
) -> bool:
    """Whether a member of security level *level_id* holds for *person*."""
    level = world.security_level(level_id)
    return level is not None and any(
        holds(world, person, member.holder, project, issue) for member in level.members
    )


def can_read_issue(world: World, person: str | None, issue: IssueFacts) -> bool:
    """``ReadIssue``: browse the issue's project, and be in its security level."""
    project = world.project(issue.project)
    if project is None or not has_permission(world, person, BROWSE, project, issue):
        return False
    assert person is not None
    return issue.security is None or in_level(
        world, person, issue.security, project, issue
    )


def can_read_comment(
    world: World,
    person: str | None,
    issue: IssueFacts,
    visibility: tuple[str, str] | None,
) -> bool:
    """``ReadComment``: read the issue, and hold the comment's ``(type, name)``
    restriction, a group or a role in the issue's current project."""
    if not can_read_issue(world, person, issue):
        return False
    if visibility is None:
        return True
    assert person is not None
    kind, name = visibility
    if kind == "group":
        return name in groups_of(world, person)
    project = world.project(issue.project)
    role = world.role_def(name)
    return (
        project is not None
        and role is not None
        and person in role_actors(world, project, role.id)
    )


def has_global(world: World, person: str | None, permission: str) -> bool:
    """Whether the global *permission* is granted to one of *person*'s groups."""
    if not is_active(world, person):
        return False
    assert person is not None
    return bool(
        groups_of(world, person) & set(world.global_permissions.get(permission, []))
    )
