"""The Jira Cloud façade: the REST v3 operations a Jira kit reads, and the issue page.

Under ``/jira`` (the site root; the API is under ``/rest/api/3``):

* ``GET /rest/api/3/search/jql`` -- a bounded JQL subset (``project``, ``key``,
  ``status``, ``created``, ``updated``; ``AND``; ``ORDER BY``), paged by
  ``nextPageToken``, which the last page leaves out. ``fields`` selects
  fields (``id`` only by default) and ``expand=renderedFields`` adds them
  rendered, the description as HTML. Issues of projects the caller may not
  browse are never returned.
* ``GET /rest/api/3/issue/{issueIdOrKey}/comment`` -- ``startAt`` and
  ``maxResults`` paging, ``expand=renderedBody``; a hidden issue answers 404
  as an absent one does.
* ``GET /rest/api/3/issue/{issueIdOrKey}`` and ``.../changelog`` -- one issue,
  by its id or any key it had, and its change history (a move shows as
  ``project`` and ``Key`` items).
* ``GET /rest/api/3/users/search`` -- every account, a bare list paged by
  ``startAt``; needs ``read:jira-user``.
* ``GET /rest/api/3/project/search`` -- the projects the caller may browse, or
  every project for a site admin.
* ``GET /rest/api/3/applicationrole``, ``/group/bulk``, ``/group/member``,
  ``/role`` -- products and their groups, groups and their members (inactive
  ones with ``includeInactiveUsers``), project role definitions.
* ``GET /rest/api/3/project/{projectIdOrKey}/role[/{id}]``, ``.../roledetails``
  and ``/project/{projectKeyOrId}/permissionscheme`` -- a project's roles, their
  user and group actors, and its permission grants.
* ``GET /rest/api/3/issuesecurityschemes``, ``.../project``, ``.../{id}``,
  ``.../{issueSecuritySchemeId}/members``,
  ``/project/{projectKeyOrId}/issuesecuritylevelscheme`` and
  ``/securitylevel/{id}`` -- issue security schemes, which projects use them,
  their levels and level members.
* ``GET /rest/api/3/mypermissions`` and ``POST /rest/api/3/permissions/check``
  -- the caller's (or, for an admin, anyone's) permissions, by the same rule
  every read follows.
* ``GET /projects/{projectIdOrKey}/issues`` -- the project page: the issues of
  the project the caller may read, by key, each linking to its issue page; a
  project the caller may not browse answers as an absent one does.
* ``GET /browse/{issueIdOrKey}`` -- the issue page, as HTML.
* ``GET /`` -- the home page: the projects whose page the caller opens, each
  with the number of its issues the caller reads.
* ``GET /signin?token=`` -- sets the cookie, then opens ``next`` (a project or
  issue page) or the home page.

The pages read the token in the ``Authorization`` header or the
``emu_jira_token`` cookie, which ``GET /signin?token=`` sets.
Each page lists the reader's projects in a sidebar (``pages.shell``).

Every read is filtered by the caller as :mod:`.jira_access` states: browse the
project, be in the issue's security level, hold a restricted comment's group
or role. Administration routes need *Administer Jira* (a group in the world's
``ADMINISTER`` global permission), or *Administer Projects* where Jira allows
it; the group routes *Browse users and groups* (``USER_PICKER``).

Every operation but the page needs ``read:jira-work``. A missing, unknown or
expired token, a missing scope, or an inactive account is HTTP 401 from the
gateway (``{"code": 401, "message": ...}``); Jira's own errors are
``{"errorMessages": [...], "errors": {}}`` with their status. Times are
``2026-10-13T08:12:00.000+0000``; JQL dates are UTC.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from ..errors import EmulatorError
from ..state import Emulator, Token
from ..world import Holder, Issue, LinkType, Person, Project, SecurityScheme, World
from . import pages
from .base import guarded
from .generic import decode_cursor, encode_cursor
from .jira_access import (
    BROWSE,
    PERMISSIONS,
    IssueFacts,
    can_read_comment,
    can_read_issue,
    has_global,
    has_permission,
    is_active,
    project_permission,
)

API = "/rest/api/3"
TOKEN_COOKIE = "emu_jira_token"
WORK, USERS = "read:jira-work", "read:jira-user"
MAX_ISSUES = 100
MAX_COMMENTS = 5000
MAX_USERS = 1000
MAX_PROJECTS = 100
GATEWAY_CODES = {"not_authed", "invalid_auth", "token_revoked", "token_expired"}
NOT_VISIBLE = "Issue does not exist or you do not have permission to see it."
UNBOUNDED = (
    "Unbounded JQL queries are not allowed here. "
    "Please add a search restriction to your query."
)
DATE_FORMATS = ("%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%Y-%m-%d", "%Y/%m/%d")
LINK_TYPES: dict[str, tuple[str, str, str]] = {
    # name: (id, inward, outward)
    "Duplicate": ("10002", "is duplicated by", "duplicates"),
    "Blocks": ("10000", "is blocked by", "blocks"),
    "Relates": ("10003", "relates to", "relates to"),
    "Cloners": ("10001", "is cloned by", "clones"),
}
STATUSES: dict[str, tuple[str, str, str]] = {
    # name: (id, category key, category name)
    "Open": ("1", "new", "To Do"),
    "In Progress": ("3", "indeterminate", "In Progress"),
    "Closed": ("6", "done", "Done"),
}
FIELDS = (
    "summary",
    "status",
    "issuetype",
    "priority",
    "project",
    "reporter",
    "assignee",
    "created",
    "updated",
    "description",
    "issuelinks",
    "security",
    "parent",
)
ADMIN_ONLY = (
    "You are not authorized to perform this action. "
    "Administrator privileges are required."
)
_MONTHS = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]


def jira_time(t: datetime) -> str:
    """*t* as Jira writes a time: UTC, milliseconds, ``+0000``."""
    t = t.astimezone(UTC)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}+0000"


def rendered_time(t: datetime) -> str:
    """*t* as ``renderedFields`` shows it: ``13/Oct/26 8:12 AM``."""
    t = t.astimezone(UTC)
    hour = t.hour % 12 or 12
    half = "AM" if t.hour < 12 else "PM"
    return f"{t.day:02d}/{_MONTHS[t.month - 1]}/{t:%y} {hour}:{t:%M} {half}"


# --- light markup: paragraphs and '#' headings -----------------------------------


def _markup(text: str) -> list[tuple[int | None, str]]:
    """``(heading level or None, text)`` per block of the world's light markup."""
    found: list[tuple[int | None, str]] = []
    for chunk in re.split(r"\n\s*\n", text.strip()):
        lines = [line.strip() for line in chunk.splitlines() if line.strip()]
        while lines and re.match(r"^#{1,6} ", lines[0]):
            marks, _, title = lines.pop(0).partition(" ")
            found.append((len(marks), title.strip()))
        if lines:
            found.append((None, " ".join(lines)))
    return found


def markup_html(text: str) -> str:
    """The markup as Jira renders a field: one element per block."""
    parts = [
        f"<h{level}>{html.escape(body)}</h{level}>"
        if level
        else f"<p>{html.escape(body)}</p>"
        for level, body in _markup(text)
    ]
    return "\n\n".join(parts)


def markup_adf(text: str) -> dict[str, Any]:
    """The markup as an Atlassian Document Format document."""
    content: list[dict[str, Any]] = []
    for level, body in _markup(text):
        node: dict[str, Any] = {
            "type": "heading" if level else "paragraph",
            "content": [{"type": "text", "text": body}],
        }
        if level:
            node["attrs"] = {"level": level}
        content.append(node)
    return {"type": "doc", "version": 1, "content": content}


# --- the issue as it stands now --------------------------------------------------


class CommentView(BaseModel):
    """A comment as it stands at the current clock."""

    model_config = ConfigDict(extra="forbid")

    id: str
    author: str
    body: str
    created: datetime
    updated: datetime
    visibility: tuple[str, str] | None = None


class LinkView(BaseModel):
    """A link as one of its issues shows it."""

    model_config = ConfigDict(extra="forbid")

    id: str
    type: LinkType
    direction: str  # "outward" or "inward"
    other: str
    at: datetime


class IssueView(BaseModel):
    """An issue as it stands at the current clock."""

    model_config = ConfigDict(extra="forbid")

    issue: Issue
    key: str
    keys: list[str]
    project: str
    security: str | None
    parent: str | None
    summary: str
    status: str
    priority: str
    assignee: str | None
    description: str
    comments: list[CommentView]
    links: list[LinkView]
    updated: datetime

    def facts(self) -> IssueFacts:
        """What the read rule reads of the issue."""
        return IssueFacts(
            project=self.project,
            reporter=self.issue.reporter,
            assignee=self.assignee,
            security=self.security,
        )


def _links(world: World) -> list[tuple[str, Issue, int]]:
    """``(link id, source issue, index)`` of every link in the world, numbered in order."""
    found: list[tuple[str, Issue, int]] = []
    for issue in world.issues:
        for index, _ in enumerate(issue.links):
            found.append((str(20001 + len(found)), issue, index))
    return found


def issue_view(world: World, issue: Issue, now: datetime) -> IssueView | None:
    """*issue* at *now*, or ``None`` before it was created.

    A move gives the issue its target project's default security level; a
    sub-task has its parent's level and moves with it.
    """
    if issue.created > now:
        return None
    summary, status, priority = issue.summary, issue.status, issue.priority
    assignee, description = issue.assignee, issue.description
    key, project, keys = issue.key, issue.project, [issue.key]
    security = issue.security
    changes = [issue.created]
    for edit in issue.edits:
        if edit.at > now:
            continue
        changes.append(edit.at)
        if edit.key is not None and edit.project is not None:
            key, project = edit.key, edit.project
            keys.append(key)
            target = world.project(project)
            scheme = world.security_scheme(target.security_scheme if target else None)
            security = scheme.default_level if scheme else None
        summary = edit.summary or summary
        status = edit.status or status
        priority = edit.priority or priority
        assignee = None if "assignee" in edit.unset else edit.assignee or assignee
        if edit.security is not None:
            security = edit.security
        if "security" in edit.unset:
            security = None
        description = edit.description if edit.description is not None else description
    comments: list[CommentView] = []
    for comment in issue.comments:
        if comment.at > now:
            continue
        body, updated = comment.body, comment.at
        for edit in comment.edits:
            if edit.at <= now:
                body, updated = edit.body, edit.at
        comments.append(
            CommentView(
                id=comment.id,
                author=comment.author,
                body=body,
                created=comment.at,
                updated=updated,
                visibility=(comment.visibility.type, comment.visibility.value)
                if comment.visibility
                else None,
            )
        )
        changes.append(updated)
    links: list[LinkView] = []
    for link_id, source, index in _links(world):
        link = source.links[index]
        if link.at > now or issue.key not in (source.key, link.to):
            continue
        outward = source.key == issue.key
        links.append(
            LinkView(
                id=link_id,
                type=link.type,
                direction="outward" if outward else "inward",
                other=link.to if outward else source.key,
                at=link.at,
            )
        )
        changes.append(link.at)
    parent = world.issue(issue.parent) if issue.parent else None
    if parent is not None:
        parent_view = issue_view(world, parent, now)
        security = parent_view.security if parent_view else None
        for edit in parent.edits:
            if edit.at <= now and edit.key is not None and edit.project is not None:
                key, project = edit.subtasks[issue.key], edit.project
                keys.append(key)
                changes.append(edit.at)
    return IssueView(
        issue=issue,
        key=key,
        keys=keys,
        project=project,
        security=security,
        parent=parent.id if parent else None,
        summary=summary,
        status=status,
        priority=priority,
        assignee=assignee,
        description=description,
        comments=comments,
        links=links,
        updated=max(changes),
    )


# --- JQL -------------------------------------------------------------------------

_TOKEN = re.compile(
    r"\s*(?:(?P<str>'[^']*'|\"[^\"]*\")|(?P<op>>=|<=|!=|=|>|<)|(?P<punct>[(),])"
    r"|(?P<word>[^\s'\"(),=<>!]+))"
)


class JqlClause(BaseModel):
    """One ``field op value`` restriction; ``in`` holds a list."""

    model_config = ConfigDict(extra="forbid")

    field: str
    op: str
    values: list[str]


class Jql(BaseModel):
    """A parsed JQL query: restrictions (all of them) and the sort."""

    model_config = ConfigDict(extra="forbid")

    clauses: list[JqlClause]
    order: list[tuple[str, bool]]  # (field, descending)


def _jql_error(message: str) -> EmulatorError:
    return EmulatorError(400, "invalid_jql", message)


def _tokens(text: str) -> list[str]:
    tokens: list[str] = []
    position = 0
    while position < len(text):
        if text[position:].strip() == "":
            break
        match = _TOKEN.match(text, position)
        if match is None:
            at = len(text) - len(text[position:].lstrip())
            raise _jql_error(
                f"Error in the JQL Query: The character '{text[at]}' "
                f"is a reserved JQL character (line 1, character {at + 1})."
            )
        tokens.append(match.group(match.lastgroup or "word"))
        position = match.end()
    return tokens


def _unquote(token: str) -> str:
    return token[1:-1] if token[:1] in "'\"" else token


JQL_FIELDS = {"project", "key", "issuekey", "status", "created", "updated"}
DATE_FIELDS = {"created", "updated"}


def parse_jql(text: str) -> Jql:
    """Parse the JQL subset the façade answers.

    Raises:
        EmulatorError: 400 for a syntax error, an unknown field or an
            unbounded query, with Jira's message.
    """
    tokens = _tokens(text)
    clauses: list[JqlClause] = []
    order: list[tuple[str, bool]] = []
    index = 0

    def take() -> str:
        nonlocal index
        if index >= len(tokens):
            raise _jql_error("Error in the JQL Query: Expecting more input.")
        index += 1
        return tokens[index - 1]

    while index < len(tokens):
        word = tokens[index]
        if word.lower() == "order":
            index += 1
            if take().lower() != "by":
                raise _jql_error(
                    "Error in the JQL Query: Expecting 'by' after 'order'."
                )
            while True:
                field = take().lower()
                if field not in JQL_FIELDS:
                    raise _jql_error(f"Not able to sort using field '{field}'.")
                descending = False
                if index < len(tokens) and tokens[index].lower() in ("asc", "desc"):
                    descending = take().lower() == "desc"
                order.append(("key" if field == "issuekey" else field, descending))
                if index < len(tokens) and tokens[index] == ",":
                    index += 1
                    continue
                break
            if index < len(tokens):
                raise _jql_error(
                    f"Error in the JQL Query: Expecting end of query, got '{tokens[index]}'."
                )
            break
        if clauses:
            if word.lower() != "and":
                raise _jql_error(
                    f"Error in the JQL Query: Expecting 'AND' or 'ORDER BY', got '{word}'."
                )
            index += 1
        field = _unquote(take()).lower()
        if field not in JQL_FIELDS:
            raise _jql_error(
                f"Field '{field}' does not exist or you do not have permission to view it."
            )
        op = take().lower()
        if op == "in":
            if take() != "(":
                raise _jql_error("Error in the JQL Query: Expecting '(' after 'in'.")
            values: list[str] = []
            while True:
                values.append(_unquote(take()))
                closing = take()
                if closing == ")":
                    break
                if closing != ",":
                    raise _jql_error("Error in the JQL Query: Expecting ',' or ')'.")
        elif op in {"=", "!=", ">", ">=", "<", "<="}:
            values = [_unquote(take())]
        else:
            raise _jql_error(
                f"Error in the JQL Query: Expecting an operator, got '{op}'."
            )
        clauses.append(
            JqlClause(
                field="key" if field == "issuekey" else field, op=op, values=values
            )
        )
    if not clauses:
        raise _jql_error(UNBOUNDED)
    return Jql(clauses=clauses, order=order or [("key", True)])


def jql_date(field: str, value: str) -> datetime:
    """The UTC time a JQL date value stands for.

    Raises:
        EmulatorError: 400 with Jira's message for any other form.
    """
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    raise _jql_error(
        f"Date value '{value}' for field '{field}' is invalid. Valid formats "
        "include: 'yyyy/MM/dd HH:mm', 'yyyy-MM-dd HH:mm', 'yyyy/MM/dd', "
        "'yyyy-MM-dd', or a period format e.g. '-5d', '4w 2d'."
    )


def _check_clause(clause: JqlClause) -> None:
    """Refuse a clause as Jira would before running the query.

    Raises:
        EmulatorError: 400 for an operator the field does not take or a bad date.
    """
    if clause.field in DATE_FIELDS:
        if clause.op == "in":
            raise _jql_error(
                f"The operator '{clause.op}' is not supported by the "
                f"'{clause.field}' field."
            )
        jql_date(clause.field, clause.values[0])
    elif clause.op not in ("=", "!=", "in"):
        raise _jql_error(
            f"The operator '{clause.op}' is not supported by the '{clause.field}' field."
        )


def _compare(left: Any, op: str, right: Any) -> bool:
    return {
        "=": left == right,
        "!=": left != right,
        ">": left > right,
        ">=": left >= right,
        "<": left < right,
        "<=": left <= right,
    }[op]


def _key_number(key: str) -> tuple[str, int]:
    project, _, number = key.partition("-")
    return project, int(number)


# --- the façade --------------------------------------------------------------------


class ProjectPermissionsCheck(BaseModel):
    """One ``projectPermissions`` entry: permissions over projects and issues."""

    model_config = ConfigDict(extra="forbid")

    permissions: list[str]
    projects: list[int | None] = Field(default_factory=list)
    issues: list[int | None] = Field(default_factory=list)


class PermissionsCheck(BaseModel):
    """Body of ``POST /permissions/check``."""

    model_config = ConfigDict(extra="forbid")

    accountId: str | None = None
    globalPermissions: list[str | None] = Field(default_factory=list)
    projectPermissions: list[ProjectPermissionsCheck] = Field(default_factory=list)


def _page_bean(
    base: str, path: str, rows: list[Any], start: int, size: int
) -> dict[str, Any]:
    """A ``PageBean``: ``startAt``/``maxResults`` paging with ``isLast``."""
    page = rows[start : start + size]
    last = start + size >= len(rows)
    body: dict[str, Any] = {
        "self": f"{base}{API}{path}?startAt={start}&maxResults={size}",
        "maxResults": size,
        "startAt": start,
        "total": len(rows),
        "isLast": last,
        "values": page,
    }
    if not last:
        body["nextPage"] = f"{base}{API}{path}?startAt={start + size}&maxResults={size}"
    return body


class JiraFacade:
    """The Jira Cloud façade, under ``/jira``."""

    name = "jira"
    prefix = "/jira"

    # --- permissions ------------------------------------------------------------

    @staticmethod
    def is_admin(emulator: Emulator, token: Token) -> bool:
        """Whether *token*'s person holds *Administer Jira*."""
        return has_global(emulator.world, token.person, "ADMINISTER")

    def views(self, emulator: Emulator) -> list[IssueView]:
        """Every issue as it stands now."""
        world, now = emulator.world, emulator.now()
        found = [issue_view(world, issue, now) for issue in world.issues]
        return [v for v in found if v is not None]

    def can_browse(self, emulator: Emulator, token: Token, project: Project) -> bool:
        """Whether *token*'s person has *Browse projects* in *project*: without
        issue data, or for one of its issues."""
        facts = [v.facts() for v in self.views(emulator)]
        return project_permission(emulator.world, token.person, BROWSE, project, facts)

    def administers(self, emulator: Emulator, token: Token, project: Project) -> bool:
        """Whether *token*'s person administers Jira or *project*."""
        return self.is_admin(emulator, token) or has_permission(
            emulator.world, token.person, "ADMINISTER_PROJECTS", project
        )

    def visible_project(self, emulator: Emulator, token: Token, ref: str) -> Project:
        """The project *ref* names, if the caller may browse or administer it.

        Raises:
            EmulatorError: 404, as Jira answers for a project it hides.
        """
        project = emulator.world.project(ref)
        if project is None or not (
            self.can_browse(emulator, token, project)
            or self.administers(emulator, token, project)
        ):
            raise EmulatorError(
                404, "not_found", f"No project could be found with key '{ref}'."
            )
        return project

    def administered_project(
        self, emulator: Emulator, token: Token, ref: str
    ) -> Project:
        """The project *ref* names, if the caller administers it.

        Raises:
            EmulatorError: 404 otherwise, as Jira answers a non-admin.
        """
        project = self.visible_project(emulator, token, ref)
        if not self.administers(emulator, token, project):
            raise EmulatorError(
                404, "not_found", f"No project could be found with key '{ref}'."
            )
        return project

    def require_admin(self, emulator: Emulator, token: Token) -> None:
        """Refuse a caller without *Administer Jira*.

        Raises:
            EmulatorError: 403, as Jira answers.
        """
        if not self.is_admin(emulator, token):
            raise EmulatorError(403, "forbidden", ADMIN_ONLY)

    @staticmethod
    def readable_comments(
        world: World, person: str | None, view: IssueView
    ) -> list[CommentView]:
        """The issue's comments *person* may read."""
        facts = view.facts()
        return [
            c
            for c in view.comments
            if can_read_comment(world, person, facts, c.visibility)
        ]

    def visible_issues(self, emulator: Emulator, token: Token) -> list[IssueView]:
        """Issues as they stand now that the caller may read."""
        world = emulator.world
        return [
            v
            for v in self.views(emulator)
            if can_read_issue(world, token.person, v.facts())
        ]

    def visible_issue(self, emulator: Emulator, token: Token, ref: str) -> IssueView:
        """The issue *ref* names, by its id or any key it had, as it stands now.

        Raises:
            EmulatorError: 404 for an absent and a hidden issue alike.
        """
        view = next(
            (
                v
                for v in self.visible_issues(emulator, token)
                if ref == v.issue.id or ref in v.keys
            ),
            None,
        )
        if view is None:
            raise EmulatorError(404, "issue_not_found", NOT_VISIBLE)
        return view

    # --- wire shapes ---------------------------------------------------------------

    def account_id(self, emulator: Emulator, person: str) -> str:
        """The person's Atlassian account id."""
        return emulator.world.person(person).handles.get(self.name, person)

    def person_of(self, emulator: Emulator, account_id: str) -> str | None:
        """The person whose account id is *account_id*, if any."""
        return next(
            (
                p.key
                for p in emulator.world.people
                if p.on(self.name) and self.account_id(emulator, p.key) == account_id
            ),
            None,
        )

    def user(self, emulator: Emulator, base: str, person: Person) -> dict[str, Any]:
        """A user bean; a hidden email is left out, as profile visibility does."""
        account = self.account_id(emulator, person.key)
        item: dict[str, Any] = {
            "self": f"{base}{API}/user?accountId={account}",
            "accountId": account,
            "accountType": person.jira.account_type,
            "displayName": person.name,
            "active": person.jira.active,
            "guest": person.jira.guest,
            "timeZone": "UTC",
        }
        if person.jira.app_type is not None:
            item["appType"] = person.jira.app_type
        if person.email and not person.email_hidden:
            item["emailAddress"] = person.email
        return item

    def user_details(
        self, emulator: Emulator, base: str, person: Person
    ) -> dict[str, Any]:
        """The shorter ``UserDetails`` bean: no ``guest``, no ``appType``."""
        item = self.user(emulator, base, person)
        item.pop("guest", None)
        item.pop("appType", None)
        return item

    def person_ref(
        self, emulator: Emulator, base: str, person: str | None
    ) -> dict[str, Any] | None:
        """The ``UserDetails`` of *person*, or ``None``."""
        if person is None:
            return None
        return self.user_details(emulator, base, emulator.world.person(person))

    def project_bean(
        self,
        emulator: Emulator,
        base: str,
        project: Project,
        lead: bool = False,
    ) -> dict[str, Any]:
        """A project, as search results and issue fields name it; with its
        ``lead`` when asked for and it has one."""
        item: dict[str, Any] = {
            "self": f"{base}{API}/project/{project.id}",
            "id": project.id,
            "key": project.key,
            "name": project.name,
            "projectTypeKey": "software",
            "simplified": False,
            "style": "classic",
            "isPrivate": False,
        }
        if lead and project.lead is not None:
            item["lead"] = self.person_ref(emulator, base, project.lead)
        return item

    @staticmethod
    def status_bean(base: str, name: str) -> dict[str, Any]:
        status_id, category, category_name = STATUSES.get(
            name, ("10000", "indeterminate", "In Progress")
        )
        return {
            "self": f"{base}{API}/status/{status_id}",
            "id": status_id,
            "name": name,
            "statusCategory": {"key": category, "name": category_name},
        }

    @staticmethod
    def named_bean(base: str, kind: str, name: str) -> dict[str, Any]:
        """An issue type or priority, with an id taken from its name."""
        ident = str(10000 + sum(ord(c) for c in name))
        return {"self": f"{base}{API}/{kind}/{ident}", "id": ident, "name": name}

    def fields(
        self, emulator: Emulator, base: str, view: IssueView, viewer: Token
    ) -> dict[str, Any]:
        """Every field the façade serves, by name; ``parent`` only for a sub-task."""
        world = emulator.world
        project = world.project(view.project)
        assert project is not None
        links: list[dict[str, Any]] = []
        for link in view.links:
            other = world.issue(link.other)
            if other is None:
                continue
            other_view = issue_view(world, other, emulator.now())
            if other_view is None or not can_read_issue(
                world, viewer.person, other_view.facts()
            ):
                continue
            type_id, inward, outward = LINK_TYPES[link.type]
            links.append(
                {
                    "id": link.id,
                    "self": f"{base}{API}/issueLink/{link.id}",
                    "type": {
                        "id": type_id,
                        "name": link.type,
                        "inward": inward,
                        "outward": outward,
                        "self": f"{base}{API}/issueLinkType/{type_id}",
                    },
                    f"{link.direction}Issue": {
                        "id": other.id,
                        "key": other_view.key,
                        "self": f"{base}{API}/issue/{other.id}",
                        "fields": {
                            "summary": other_view.summary,
                            "status": self.status_bean(base, other_view.status),
                        },
                    },
                }
            )
        every: dict[str, Any] = {
            "summary": view.summary,
            "status": self.status_bean(base, view.status),
            "issuetype": self.named_bean(base, "issuetype", view.issue.issuetype)
            | {"subtask": view.issue.parent is not None},
            "priority": self.named_bean(base, "priority", view.priority),
            "project": self.project_bean(emulator, base, project),
            "reporter": self.person_ref(emulator, base, view.issue.reporter),
            "assignee": self.person_ref(emulator, base, view.assignee),
            "created": jira_time(view.issue.created),
            "updated": jira_time(view.updated),
            "description": markup_adf(view.description) if view.description else None,
            "issuelinks": links,
            "security": self.security_bean(world, base, view.security),
        }
        parent = world.issue(view.parent) if view.parent else None
        parent_view = issue_view(world, parent, emulator.now()) if parent else None
        if parent is not None and parent_view is not None:
            every["parent"] = {
                "id": parent.id,
                "key": parent_view.key,
                "self": f"{base}{API}/issue/{parent.id}",
                "fields": {
                    "summary": parent_view.summary,
                    "status": self.status_bean(base, parent_view.status),
                },
            }
        return every

    @staticmethod
    def level_bean(
        base: str, scheme: SecurityScheme, level_id: str
    ) -> dict[str, Any] | None:
        """A security level of *scheme*, as ``/securitylevel`` and schemes show it."""
        level = next((lvl for lvl in scheme.levels if lvl.id == level_id), None)
        if level is None:
            return None
        return {
            "self": f"{base}{API}/securitylevel/{level.id}",
            "id": level.id,
            "name": level.name,
            "description": level.description,
            "isDefault": scheme.default_level == level.id,
            "issueSecuritySchemeId": str(scheme.id),
        }

    @staticmethod
    def security_bean(
        world: World, base: str, level_id: str | None
    ) -> dict[str, Any] | None:
        """An issue's security level, or ``None`` for none."""
        level = world.security_level(level_id)
        if level is None:
            return None
        return {
            "self": f"{base}{API}/securitylevel/{level.id}",
            "id": level.id,
            "name": level.name,
            "description": level.description,
        }

    @staticmethod
    def rendered(view: IssueView, names: list[str]) -> dict[str, Any]:
        """``renderedFields`` for *names*: HTML and display times, else ``None``."""
        values: dict[str, Any] = {
            "description": markup_html(view.description) if view.description else None,
            "created": rendered_time(view.issue.created),
            "updated": rendered_time(view.updated),
        }
        return {name: values.get(name) for name in names}

    @staticmethod
    def selected(requested: list[str] | None, default: str = "id") -> list[str]:
        """The field names a ``fields`` parameter selects, in serving order."""
        items = [
            part.strip()
            for value in (requested or [default])
            for part in value.split(",")
            if part.strip()
        ]
        chosen: set[str] = set()
        for item in items:
            if item in ("*all", "*navigable"):
                chosen.update(FIELDS)
            elif item.startswith("-"):
                chosen.discard(item[1:])
            elif item in FIELDS:
                chosen.add(item)
        return [name for name in FIELDS if name in chosen]

    def issue_bean(
        self,
        emulator: Emulator,
        base: str,
        view: IssueView,
        token: Token,
        names: list[str],
        render: bool,
    ) -> dict[str, Any]:
        """An issue as search and ``GET /issue`` return it."""
        every = self.fields(emulator, base, view, token)
        item: dict[str, Any] = {
            "expand": "renderedFields,names,schema,operations,editmeta,"
            "changelog,versionedRepresentations",
            "id": view.issue.id,
            "self": f"{base}{API}/issue/{view.issue.id}",
            "key": view.key,
            "fields": {name: every[name] for name in names if name in every},
        }
        if render:
            item["renderedFields"] = self.rendered(view, names)
        return item

    def visibility_bean(
        self, emulator: Emulator, visibility: tuple[str, str]
    ) -> dict[str, Any]:
        """A comment's ``visibility``: ``identifier`` is a group's id, a role's name."""
        kind, name = visibility
        group = emulator.world.group(name) if kind == "group" else None
        return {
            "type": kind,
            "value": name,
            "identifier": group.id if group is not None else name,
        }

    def comment(
        self,
        emulator: Emulator,
        base: str,
        issue: Issue,
        view: CommentView,
        rendered: bool,
    ) -> dict[str, Any]:
        """A comment bean, with ``renderedBody`` when asked for."""
        author = self.person_ref(emulator, base, view.author)
        item: dict[str, Any] = {
            "self": f"{base}{API}/issue/{issue.id}/comment/{view.id}",
            "id": view.id,
            "author": author,
            "body": markup_adf(view.body),
            "updateAuthor": author,
            "created": jira_time(view.created),
            "updated": jira_time(view.updated),
            "jsdPublic": True,
        }
        if rendered:
            item["renderedBody"] = markup_html(view.body)
        if view.visibility is not None:
            item["visibility"] = self.visibility_bean(emulator, view.visibility)
        return item

    def holder_bean(self, emulator: Emulator, holder: Holder) -> dict[str, Any]:
        """A permission holder as Jira returns it: ``value`` is the stable id
        (a group's id, a role's id, an account id, an application's key)."""
        item: dict[str, Any] = {"type": holder.type}
        parameter = holder.parameter
        if holder.type == "group" and parameter is not None:
            group = emulator.world.group(parameter)
            item.update(parameter=parameter, value=group.id if group else parameter)
        elif holder.type == "user" and parameter is not None:
            account = self.account_id(emulator, parameter)
            item.update(parameter=account, value=account)
        elif parameter is not None:
            item.update(parameter=parameter, value=parameter)
        if holder.type in ("group", "user", "projectRole", "applicationRole"):
            item["expand"] = holder.type
        return item

    def changelog(
        self, emulator: Emulator, base: str, view: IssueView
    ) -> list[dict[str, Any]]:
        """The issue's change history up to now, oldest first."""
        world, now = emulator.world, emulator.now()
        issue = view.issue
        key, project = issue.key, issue.project
        status, priority, summary = issue.status, issue.priority, issue.summary
        assignee, security = issue.assignee, issue.security
        histories: list[dict[str, Any]] = []
        for index, edit in enumerate(issue.edits):
            if edit.at > now:
                break
            items: list[dict[str, Any]] = []
            if edit.key is not None and edit.project is not None:
                old, new = world.project(project), world.project(edit.project)
                assert old is not None and new is not None
                items.append(
                    {
                        "field": "project",
                        "fieldtype": "jira",
                        "fieldId": "project",
                        "from": old.id,
                        "fromString": old.name,
                        "to": new.id,
                        "toString": new.name,
                    }
                )
                items.append(
                    {
                        "field": "Key",
                        "fieldtype": "jira",
                        "from": None,
                        "fromString": key,
                        "to": None,
                        "toString": edit.key,
                    }
                )
                scheme = world.security_scheme(new.security_scheme)
                level = scheme.default_level if scheme else None
                if level != security and issue.parent is None:
                    before, after = (
                        world.security_level(security),
                        world.security_level(level),
                    )
                    items.append(
                        {
                            "field": "security",
                            "fieldtype": "jira",
                            "fieldId": "security",
                            "from": security,
                            "fromString": before.name if before else None,
                            "to": level,
                            "toString": after.name if after else None,
                        }
                    )
                    security = level
                key, project = edit.key, edit.project
            for field, old_value, new_value in (
                ("status", status, edit.status),
                ("priority", priority, edit.priority),
                ("summary", summary, edit.summary),
            ):
                if new_value is not None and new_value != old_value:
                    items.append(
                        {
                            "field": field,
                            "fieldtype": "jira",
                            "fieldId": field,
                            "from": None,
                            "fromString": old_value,
                            "to": None,
                            "toString": new_value,
                        }
                    )
            if edit.security is not None or "security" in edit.unset:
                level = None if "security" in edit.unset else edit.security
                if level != security:
                    before = world.security_level(security)
                    after = world.security_level(level)
                    items.append(
                        {
                            "field": "security",
                            "fieldtype": "jira",
                            "fieldId": "security",
                            "from": security,
                            "fromString": before.name if before else None,
                            "to": level,
                            "toString": after.name if after else None,
                        }
                    )
                    security = level
            if "assignee" in edit.unset and assignee is not None:
                items.append(
                    {
                        "field": "assignee",
                        "fieldtype": "jira",
                        "fieldId": "assignee",
                        "from": self.account_id(emulator, assignee),
                        "fromString": world.person(assignee).name,
                        "to": None,
                        "toString": None,
                    }
                )
            elif edit.assignee is not None and edit.assignee != assignee:
                items.append(
                    {
                        "field": "assignee",
                        "fieldtype": "jira",
                        "fieldId": "assignee",
                        "from": self.account_id(emulator, assignee)
                        if assignee
                        else None,
                        "fromString": world.person(assignee).name if assignee else None,
                        "to": self.account_id(emulator, edit.assignee),
                        "toString": world.person(edit.assignee).name,
                    }
                )
            status = edit.status or status
            priority = edit.priority or priority
            summary = edit.summary or summary
            assignee = None if "assignee" in edit.unset else edit.assignee or assignee
            if not items:
                continue
            entry: dict[str, Any] = {
                "id": f"{issue.id}{index + 1:03d}",
                "created": jira_time(edit.at),
                "items": items,
            }
            if edit.by is not None:
                entry["author"] = self.person_ref(emulator, base, edit.by)
            histories.append(entry)
        return histories

    def render_error(self, error: EmulatorError) -> JSONResponse:
        """The gateway's 401 for a token problem; Jira's error collection otherwise."""
        headers = dict(error.headers)
        if error.code == "missing_scope":
            headers.pop("X-Needed-Scope", None)
            return JSONResponse(
                {"code": 401, "message": "Unauthorized; scope does not match"},
                status_code=401,
                headers=headers,
            )
        if error.code in GATEWAY_CODES:
            return JSONResponse(
                {"code": 401, "message": "Unauthorized"},
                status_code=401,
                headers=headers,
            )
        return JSONResponse(
            {"errorMessages": [error.message], "errors": {}},
            status_code=error.status,
            headers=headers,
        )

    # --- search --------------------------------------------------------------------

    def search(self, emulator: Emulator, token: Token, query: Jql) -> list[IssueView]:
        """The visible issues *query* matches, in its order.

        Raises:
            EmulatorError: 400 for any clause Jira refuses, whether or not an
                issue reaches it.
        """
        world = emulator.world
        found = self.visible_issues(emulator, token)
        for clause in query.clauses:
            _check_clause(clause)
            if clause.field == "project":
                for value in clause.values:
                    project = world.project(value)
                    if project is None or not self.can_browse(emulator, token, project):
                        raise _jql_error(
                            f"The value '{value}' does not exist for the field 'project'."
                        )
        for clause in query.clauses:
            found = [v for v in found if self._matches(v, clause, world)]
        for field, descending in reversed(query.order):
            found.sort(key=lambda v, f=field: self._sort_key(v, f), reverse=descending)
        return found

    @staticmethod
    def _matches(view: IssueView, clause: JqlClause, world: World) -> bool:
        if clause.field in DATE_FIELDS:
            value = view.issue.created if clause.field == "created" else view.updated
            return _compare(value, clause.op, jql_date(clause.field, clause.values[0]))
        if clause.field == "project":
            project = world.project(view.project)
            assert project is not None
            names = {project.key.lower(), project.id, project.name.lower()}
            hit = any(v.lower() in names for v in clause.values)
        elif clause.field == "key":
            known = {k.lower() for k in view.keys} | {view.issue.id}
            hit = bool(known & {v.lower() for v in clause.values})
        else:
            hit = view.status.lower() in {v.lower() for v in clause.values}
        return hit if clause.op in ("=", "in") else not hit

    @staticmethod
    def _sort_key(view: IssueView, field: str) -> Any:
        if field == "updated":
            return view.updated
        if field == "created":
            return view.issue.created
        if field == "status":
            return view.status
        if field == "project":
            return view.project
        return _key_number(view.key)

    # --- permission schemes ----------------------------------------------------------

    def scheme(
        self, emulator: Emulator, base: str, project: Project, expand: bool
    ) -> dict[str, Any]:
        """The project's permission scheme, with its grants when expanded."""
        return self.scheme_bean(emulator, base, project.permission_scheme, expand)

    def scheme_bean(
        self, emulator: Emulator, base: str, scheme_id: int, expand: bool
    ) -> dict[str, Any]:
        """Permission scheme *scheme_id*, with its grants when expanded."""
        scheme = emulator.world.permission_scheme(scheme_id)
        assert scheme is not None
        body: dict[str, Any] = {
            "expand": "permissions,user,group,projectRole,field,all",
            "id": scheme.id,
            "self": f"{base}{API}/permissionscheme/{scheme.id}",
            "name": scheme.name,
            "description": "",
        }
        if expand:
            body["permissions"] = [
                {
                    "id": grant.id,
                    "self": f"{base}{API}/permissionscheme/{scheme.id}/permission/"
                    f"{grant.id}",
                    "holder": self.holder_bean(emulator, grant.holder),
                    "permission": grant.permission,
                }
                for grant in scheme.grants
            ]
        return body

    def security_scheme_bean(
        self, base: str, scheme: SecurityScheme, levels: bool
    ) -> dict[str, Any]:
        """An issue security scheme, with its levels when asked for."""
        body: dict[str, Any] = {
            "self": f"{base}{API}/issuesecurityschemes/{scheme.id}",
            "id": scheme.id,
            "name": scheme.name,
            "description": "",
        }
        if scheme.default_level is not None:
            body["defaultSecurityLevelId"] = int(scheme.default_level)
        if levels:
            body["levels"] = [
                self.level_bean(base, scheme, level.id) for level in scheme.levels
            ]
        return body

    def my_permissions(
        self,
        emulator: Emulator,
        person: str | None,
        keys: list[str],
        project: Project | None,
        issue: IssueView | None,
        comment: CommentView | None,
    ) -> dict[str, Any]:
        """``/mypermissions`` for *person* in the context given: a project
        permission holds globally when it holds in any project."""
        world = emulator.world
        facts = [v.facts() for v in self.views(emulator)]
        found: dict[str, Any] = {}
        for key in keys:
            ident, name, kind = PERMISSIONS[key]
            if kind == "GLOBAL":
                have = has_global(world, person, key)
            elif comment is not None and issue is not None:
                have = can_read_comment(
                    world, person, issue.facts(), comment.visibility
                )
            elif issue is not None:
                project_of = world.project(issue.project)
                assert project_of is not None
                have = can_read_issue(world, person, issue.facts()) and (
                    key == BROWSE
                    or has_permission(world, person, key, project_of, issue.facts())
                )
            elif project is not None:
                have = project_permission(world, person, key, project, facts)
            else:
                have = any(
                    project_permission(world, person, key, p, facts)
                    for p in world.projects
                )
            found[key] = {
                "id": ident,
                "key": key,
                "name": name,
                "type": kind,
                "description": name,
                "havePermission": have,
            }
        return {"permissions": found}

    def check_permissions(
        self, emulator: Emulator, person: str | None, body: PermissionsCheck
    ) -> dict[str, Any]:
        """``POST /permissions/check`` for *person*: per project permission, the
        projects and the readable issues it holds in."""
        world = emulator.world
        views = self.views(emulator)
        facts = [v.facts() for v in views]
        granted = [
            key
            for key in body.globalPermissions
            if key is not None and has_global(world, person, key)
        ]
        results: list[dict[str, Any]] = []
        for entry in body.projectPermissions:
            for key in entry.permissions:
                if not key:
                    continue
                projects = [
                    int(p.id)
                    for ident in entry.projects
                    if ident is not None
                    and (p := world.project(str(ident))) is not None
                    and project_permission(world, person, key, p, facts)
                ]
                issues: list[int] = []
                for ident in entry.issues:
                    view = next((v for v in views if v.issue.id == str(ident)), None)
                    if view is None or not can_read_issue(world, person, view.facts()):
                        continue
                    project_of = world.project(view.project)
                    assert project_of is not None
                    if key == BROWSE or has_permission(
                        world, person, key, project_of, view.facts()
                    ):
                        issues.append(int(view.issue.id))
                results.append(
                    {"permission": key, "projects": projects, "issues": issues}
                )
        return {"globalPermissions": granted, "projectPermissions": results}

    # --- routes --------------------------------------------------------------------

    def _active(self, emulator: Emulator, scope: str) -> Callable[..., Token]:
        """A dependency admitting *scope* for an active account only."""
        admit = guarded(emulator, scope, "read")

        def dependency(token: Token = Depends(admit)) -> Token:
            if token.person is not None and not is_active(emulator.world, token.person):
                raise EmulatorError(401, "invalid_auth", "the account is inactive")
            return token

        return dependency

    def _authenticate(self, emulator: Emulator, authorization: str | None) -> Token:
        token = emulator.authenticate(authorization, WORK)
        if token.person is not None and not is_active(emulator.world, token.person):
            raise EmulatorError(401, "invalid_auth", "the account is inactive")
        return token

    def router(self, emulator: Emulator) -> APIRouter:
        """The façade's routes."""
        router = APIRouter(prefix=self.prefix)
        work = self._active(emulator, WORK)
        people = self._active(emulator, USERS)
        world = emulator.world

        def site(request: Request) -> str:
            return str(request.base_url).rstrip("/") + self.prefix

        @router.get(f"{API}/search/jql")
        def search_jql(
            request: Request,
            jql: str = "",
            nextPageToken: str | None = None,
            maxResults: int = Query(default=50, ge=0),
            fields: list[str] | None = Query(default=None),
            expand: str = "",
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            base = site(request)
            found = self.search(emulator, token, parse_jql(jql))
            start = decode_cursor(nextPageToken)
            size = min(maxResults or 50, MAX_ISSUES)
            page = found[start : start + size]
            names = self.selected(fields)
            render = "renderedFields" in {e.strip() for e in expand.split(",")}
            body: dict[str, Any] = {
                "issues": [
                    self.issue_bean(emulator, base, view, token, names, render)
                    for view in page
                ]
            }
            if start + size < len(found):
                body["nextPageToken"] = encode_cursor(start + size)
            body["isLast"] = "nextPageToken" not in body
            return body

        @router.get(f"{API}/issue/{{issueIdOrKey}}")
        def get_issue(
            request: Request,
            issueIdOrKey: str,
            fields: list[str] | None = Query(default=None),
            expand: str = "",
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            view = self.visible_issue(emulator, token, issueIdOrKey)
            render = "renderedFields" in {e.strip() for e in expand.split(",")}
            return self.issue_bean(
                emulator,
                site(request),
                view,
                token,
                self.selected(fields, "*all"),
                render,
            )

        @router.get(f"{API}/issue/{{issueIdOrKey}}/changelog")
        def issue_changelog(
            request: Request,
            issueIdOrKey: str,
            startAt: int = Query(default=0, ge=0),
            maxResults: int = Query(default=100, ge=0),
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            view = self.visible_issue(emulator, token, issueIdOrKey)
            base = site(request)
            rows = self.changelog(emulator, base, view)
            return _page_bean(
                base,
                f"/issue/{view.key}/changelog",
                rows,
                startAt,
                min(maxResults or 100, MAX_COMMENTS),
            )

        @router.get(f"{API}/issue/{{issueIdOrKey}}/comment")
        def issue_comments(
            request: Request,
            issueIdOrKey: str,
            startAt: int = Query(default=0, ge=0),
            maxResults: int = Query(default=100, ge=0),
            orderBy: str | None = None,
            expand: str = "",
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            view = self.visible_issue(emulator, token, issueIdOrKey)
            if orderBy not in (None, "created", "+created", "-created"):
                raise EmulatorError(
                    400,
                    "invalid_order",
                    f"Field '{orderBy}' cannot be used for ordering.",
                )
            comments = sorted(
                self.readable_comments(world, token.person, view),
                key=lambda c: (c.created, c.id),
                reverse=orderBy == "-created",
            )
            size = min(maxResults or 100, MAX_COMMENTS)
            rendered = "renderedBody" in {e.strip() for e in expand.split(",")}
            return {
                "startAt": startAt,
                "maxResults": size,
                "total": len(comments),
                "comments": [
                    self.comment(emulator, site(request), view.issue, c, rendered)
                    for c in comments[startAt : startAt + size]
                ],
            }

        @router.get(f"{API}/users/search")
        def users_search(
            request: Request,
            startAt: int = Query(default=0, ge=0),
            maxResults: int = Query(default=50, ge=0),
            token: Token = Depends(people),
        ) -> list[dict[str, Any]]:
            if not (
                self.is_admin(emulator, token)
                or has_global(world, token.person, "USER_PICKER")
            ):
                return []  # Jira answers an empty search without the permission
            size = min(maxResults or 50, MAX_USERS)
            base = site(request)
            accounts = [p for p in world.people if p.on(self.name)]
            return [
                self.user(emulator, base, p) for p in accounts[startAt : startAt + size]
            ]

        @router.get(f"{API}/project/search")
        def project_search(
            request: Request,
            startAt: int = Query(default=0, ge=0),
            maxResults: int = Query(default=50, ge=0, le=MAX_PROJECTS),
            orderBy: str = "key",
            expand: str = "",
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            base = site(request)
            admin = self.is_admin(emulator, token)
            found = [
                p
                for p in world.projects
                if admin or self.can_browse(emulator, token, p)
            ]
            field = orderBy.lstrip("+-")
            if field not in ("key", "name"):
                raise EmulatorError(
                    400, "invalid_order", f"Invalid orderBy value: '{orderBy}'."
                )
            found.sort(key=lambda p: getattr(p, field), reverse=orderBy.startswith("-"))
            return _page_bean(
                base,
                "/project/search",
                [
                    self.project_bean(
                        emulator,
                        base,
                        p,
                        "lead" in {e.strip() for e in expand.split(",")},
                    )
                    for p in found
                ],
                startAt,
                maxResults or 50,
            )

        @router.get(f"{API}/applicationrole")
        def application_roles(
            request: Request, token: Token = Depends(work)
        ) -> list[dict[str, Any]]:
            self.require_admin(emulator, token)
            base = site(request)

            def details(names: list[str]) -> list[dict[str, Any]]:
                found = [g for n in names if (g := world.group(n)) is not None]
                return [
                    {
                        "groupId": g.id,
                        "name": g.name,
                        "self": f"{base}{API}/group?groupId={g.id}",
                    }
                    for g in found
                ]

            rows: list[dict[str, Any]] = []
            for role in world.application_roles:
                users = {
                    m
                    for n in role.groups
                    if (g := world.group(n)) is not None
                    for m in g.members
                    if is_active(world, m)
                }
                rows.append(
                    {
                        "key": role.key,
                        "name": role.name,
                        "groups": list(role.groups),
                        "groupDetails": details(role.groups),
                        "defaultGroups": list(role.default_groups),
                        "defaultGroupsDetails": details(role.default_groups),
                        "selectedByDefault": False,
                        "defined": False,
                        "numberOfSeats": 100,
                        "remainingSeats": 100 - len(users),
                        "userCount": len(users),
                        "userCountDescription": "users",
                        "hasUnlimitedSeats": False,
                        "platform": False,
                    }
                )
            return rows

        @router.get(f"{API}/group/bulk")
        def group_bulk(
            request: Request,
            startAt: int = Query(default=0, ge=0),
            maxResults: int = Query(default=50, ge=0),
            groupId: list[str] | None = Query(default=None),
            groupName: list[str] | None = Query(default=None),
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            if not (
                self.is_admin(emulator, token)
                or has_global(world, token.person, "USER_PICKER")
            ):
                raise EmulatorError(
                    403,
                    "forbidden",
                    "Browse users and groups permission is required to view groups.",
                )
            found = [
                {"groupId": g.id, "name": g.name}
                for g in world.groups
                if (not groupId or g.id in groupId)
                and (not groupName or g.name in groupName)
            ]
            return _page_bean(
                site(request), "/group/bulk", found, startAt, maxResults or 50
            )

        @router.get(f"{API}/group/member")
        def group_member(
            request: Request,
            groupname: str | None = None,
            groupId: str | None = None,
            includeInactiveUsers: bool = False,
            startAt: int = Query(default=0, ge=0),
            maxResults: int = Query(default=50, ge=0),
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            if not (
                self.is_admin(emulator, token)
                or has_global(world, token.person, "USER_PICKER")
            ):
                raise EmulatorError(
                    403, "forbidden", "Only Jira administrators can view group members."
                )
            if groupname is None and groupId is None:
                raise EmulatorError(400, "no_group", "You must specify a group name.")
            group = next(
                (
                    g
                    for g in world.groups
                    if (groupId is None or g.id == groupId)
                    and (groupname is None or g.name == groupname)
                ),
                None,
            )
            if group is None:
                raise EmulatorError(404, "group_not_found", "The group was not found.")
            base = site(request)
            members = sorted(
                (world.person(m) for m in group.members),
                key=lambda p: p.name,
            )
            rows = [
                self.user_details(emulator, base, p)
                for p in members
                if includeInactiveUsers or p.jira.active
            ]
            return _page_bean(base, "/group/member", rows, startAt, maxResults or 50)

        @router.get(f"{API}/role")
        def project_roles(
            request: Request, token: Token = Depends(work)
        ) -> list[dict[str, Any]]:
            self.require_admin(emulator, token)
            base = site(request)
            return [
                {
                    "self": f"{base}{API}/role/{role.id}",
                    "name": role.name,
                    "id": role.id,
                    "description": "",
                    "actors": [],
                }
                for role in world.project_roles
            ]

        @router.get(f"{API}/project/{{projectIdOrKey}}/role")
        def project_role_links(
            request: Request,
            projectIdOrKey: str,
            token: Token = Depends(work),
        ) -> dict[str, str]:
            project = self.administered_project(emulator, token, projectIdOrKey)
            base = site(request)
            return {
                role.name: f"{base}{API}/project/{project.key}/role/{role.id}"
                for role in world.project_roles
            }

        @router.get(f"{API}/project/{{projectIdOrKey}}/roledetails")
        def role_details(
            request: Request,
            projectIdOrKey: str,
            token: Token = Depends(work),
        ) -> list[dict[str, Any]]:
            project = self.administered_project(emulator, token, projectIdOrKey)
            base = site(request)
            return [
                {
                    "self": f"{base}{API}/project/{project.id}/role/{role.id}",
                    "name": role.name,
                    "id": role.id,
                    "description": "",
                    "admin": False,
                    "default": False,
                    "roleConfigurable": True,
                    "translatedName": role.name,
                }
                for role in world.project_roles
            ]

        @router.get(f"{API}/project/{{projectIdOrKey}}/role/{{id}}")
        def project_role(
            request: Request,
            projectIdOrKey: str,
            id: int,
            excludeInactiveUsers: bool = False,
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            project = self.administered_project(emulator, token, projectIdOrKey)
            role = world.role_def(id)
            if role is None:
                raise EmulatorError(
                    404, "role_not_found", f"Could not find project role with id {id}."
                )
            actors = next((a for a in project.roles if a.role == id), None)
            users = sorted(
                (world.person(m) for m in (actors.users if actors else [])),
                key=lambda p: p.name,
            )
            groups = [
                g for n in (actors.groups if actors else []) if (g := world.group(n))
            ]
            rows: list[dict[str, Any]] = [
                {
                    "id": 30000 + index,
                    "displayName": person.name,
                    "type": "atlassian-user-role-actor",
                    "actorUser": {"accountId": self.account_id(emulator, person.key)},
                }
                for index, person in enumerate(users)
                if not (excludeInactiveUsers and not person.jira.active)
            ]
            rows += [
                {
                    "id": 31000 + index,
                    "displayName": group.name,
                    "name": group.name,
                    "type": "atlassian-group-role-actor",
                    "actorGroup": {
                        "displayName": group.name,
                        "groupId": group.id,
                        "name": group.name,
                    },
                }
                for index, group in enumerate(groups)
            ]
            base = site(request)
            return {
                "self": f"{base}{API}/project/{project.id}/role/{role.id}",
                "name": role.name,
                "id": role.id,
                "description": "",
                "actors": rows,
                "admin": False,
                "default": False,
                "roleConfigurable": True,
                "translatedName": role.name,
            }

        @router.get(f"{API}/permissionscheme")
        def permission_schemes(
            request: Request, expand: str = "", token: Token = Depends(work)
        ) -> dict[str, Any]:
            self.require_admin(emulator, token)
            return {
                "permissionSchemes": [
                    self.scheme_bean(
                        emulator, site(request), s.id, bool(expand.strip())
                    )
                    for s in world.permission_schemes
                ]
            }

        @router.get(f"{API}/project/{{projectKeyOrId}}/permissionscheme")
        def permission_scheme(
            request: Request,
            projectKeyOrId: str,
            expand: str = "",
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            project = self.visible_project(emulator, token, projectKeyOrId)
            if not self.administers(emulator, token, project):
                raise EmulatorError(
                    403,
                    "forbidden",
                    "You don't have permission to view this project's permission scheme.",
                )
            return self.scheme(emulator, site(request), project, bool(expand.strip()))

        @router.get(f"{API}/project/{{projectKeyOrId}}/issuesecuritylevelscheme")
        def project_security_scheme(
            request: Request,
            projectKeyOrId: str,
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            project = self.visible_project(emulator, token, projectKeyOrId)
            if not self.administers(emulator, token, project):
                raise EmulatorError(
                    403,
                    "forbidden",
                    "You don't have permission to administer the project.",
                )
            scheme = world.security_scheme(project.security_scheme)
            if scheme is None:
                raise EmulatorError(
                    404,
                    "no_security_scheme",
                    "The project does not use an issue security scheme.",
                )
            return self.security_scheme_bean(site(request), scheme, levels=True)

        @router.get(f"{API}/issuesecurityschemes")
        def security_schemes(
            request: Request, token: Token = Depends(work)
        ) -> dict[str, Any]:
            self.require_admin(emulator, token)
            base = site(request)
            return {
                "issueSecuritySchemes": [
                    self.security_scheme_bean(base, s, levels=False)
                    for s in world.security_schemes
                ]
            }

        @router.get(f"{API}/issuesecurityschemes/project")
        def security_scheme_projects(
            request: Request,
            startAt: int = Query(default=0, ge=0),
            maxResults: int = Query(default=50, ge=0),
            issueSecuritySchemeId: list[str] | None = Query(default=None),
            projectId: list[str] | None = Query(default=None),
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            self.require_admin(emulator, token)
            rows = [
                {"issueSecuritySchemeId": str(p.security_scheme), "projectId": p.id}
                for p in world.projects
                if p.security_scheme is not None
                and (
                    not issueSecuritySchemeId
                    or str(p.security_scheme) in issueSecuritySchemeId
                )
                and (not projectId or p.id in projectId)
            ]
            return _page_bean(
                site(request),
                "/issuesecurityschemes/project",
                rows,
                startAt,
                maxResults or 50,
            )

        @router.get(f"{API}/issuesecurityschemes/{{id}}")
        def security_scheme(
            request: Request, id: int, token: Token = Depends(work)
        ) -> dict[str, Any]:
            scheme = world.security_scheme(id)
            users = [p for p in world.projects if p.security_scheme == id]
            if scheme is None or not (
                self.is_admin(emulator, token)
                or any(self.administers(emulator, token, p) for p in users)
            ):
                raise EmulatorError(
                    404, "not_found", f"Issue security scheme with id {id} not found."
                )
            return self.security_scheme_bean(site(request), scheme, levels=True)

        @router.get(f"{API}/issuesecurityschemes/{{issueSecuritySchemeId}}/members")
        def security_level_members(
            request: Request,
            issueSecuritySchemeId: int,
            startAt: int = Query(default=0, ge=0),
            maxResults: int = Query(default=50, ge=0),
            issueSecurityLevelId: list[str] | None = Query(default=None),
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            self.require_admin(emulator, token)
            scheme = world.security_scheme(issueSecuritySchemeId)
            if scheme is None:
                raise EmulatorError(
                    404, "not_found", "No issue security level members were found."
                )
            rows = [
                {
                    "id": member.id,
                    "issueSecurityLevelId": int(level.id),
                    "holder": self.holder_bean(emulator, member.holder),
                }
                for level in scheme.levels
                if not issueSecurityLevelId or level.id in issueSecurityLevelId
                for member in level.members
            ]
            return _page_bean(
                site(request),
                f"/issuesecurityschemes/{scheme.id}/members",
                rows,
                startAt,
                maxResults or 50,
            )

        @router.get(f"{API}/securitylevel/{{id}}")
        def security_level(
            request: Request, id: str, token: Token = Depends(work)
        ) -> dict[str, Any]:
            scheme = next(
                (
                    s
                    for s in world.security_schemes
                    if any(lv.id == id for lv in s.levels)
                ),
                None,
            )
            bean = self.level_bean(site(request), scheme, id) if scheme else None
            if bean is None:
                raise EmulatorError(
                    404, "not_found", f"Issue security level with id {id} not found."
                )
            return bean

        @router.get(f"{API}/mypermissions")
        def my_permissions(
            permissions: str = "",
            projectKey: str | None = None,
            projectId: str | None = None,
            issueKey: str | None = None,
            issueId: str | None = None,
            commentId: str | None = None,
            token: Token = Depends(work),
        ) -> dict[str, Any]:
            keys = [k.strip() for k in permissions.split(",") if k.strip()]
            if not keys or any(k not in PERMISSIONS for k in keys):
                raise EmulatorError(
                    400,
                    "invalid_permissions",
                    "The permissions parameter is empty or names an unknown permission.",
                )
            if commentId is not None and keys != [BROWSE]:
                raise EmulatorError(
                    400,
                    "invalid_permissions",
                    "Only BROWSE_PROJECTS is supported with commentId.",
                )
            project: Project | None = None
            ref = projectKey or projectId
            if ref is not None:
                project = self.visible_project(emulator, token, ref)
            issue: IssueView | None = None
            ref = issueKey or issueId
            comment: CommentView | None = None
            if ref is not None:
                issue = self.visible_issue(emulator, token, ref)
            if commentId is not None:
                owner = issue or next(
                    (
                        v
                        for v in self.visible_issues(emulator, token)
                        if any(c.id == commentId for c in v.comments)
                    ),
                    None,
                )
                comment = next(
                    (c for c in (owner.comments if owner else []) if c.id == commentId),
                    None,
                )
                if owner is None or comment is None:
                    raise EmulatorError(404, "comment_not_found", NOT_VISIBLE)
                issue = owner
            return self.my_permissions(
                emulator, token.person, keys, project, issue, comment
            )

        @router.post(f"{API}/permissions/check")
        def permissions_check(
            body: PermissionsCheck, token: Token = Depends(work)
        ) -> dict[str, Any]:
            person = token.person
            if body.accountId is not None:
                other = self.person_of(emulator, body.accountId)
                if other != token.person:
                    if not self.is_admin(emulator, token):
                        raise EmulatorError(
                            403,
                            "forbidden",
                            "Only Jira administrators can perform this operation.",
                        )
                    person = other
            unknown = [
                k
                for k in body.globalPermissions
                if k is not None and PERMISSIONS.get(k, ("", "", ""))[2] != "GLOBAL"
            ]
            unknown += [
                k
                for e in body.projectPermissions
                for k in e.permissions
                if k and PERMISSIONS.get(k, ("", "", ""))[2] != "PROJECT"
            ]
            if unknown:
                raise EmulatorError(
                    400, "invalid_permissions", f"Unrecognized permission {unknown[0]}"
                )
            return self.check_permissions(emulator, person, body)

        @router.get("/", response_class=HTMLResponse)
        def home_page(
            request: Request,
            authorization: str | None = Header(default=None),
        ) -> HTMLResponse:
            if authorization is None and TOKEN_COOKIE in request.cookies:
                authorization = f"Bearer {request.cookies[TOKEN_COOKIE]}"
            try:
                token = self._authenticate(emulator, authorization)
            except EmulatorError as error:
                return _error_page(error)
            return HTMLResponse(self._render_home(emulator, token))

        @router.get("/projects/{projectIdOrKey}/issues", response_class=HTMLResponse)
        def project_issues(
            request: Request,
            projectIdOrKey: str,
            authorization: str | None = Header(default=None),
        ) -> HTMLResponse:
            if authorization is None and TOKEN_COOKIE in request.cookies:
                authorization = f"Bearer {request.cookies[TOKEN_COOKIE]}"
            try:
                token = self._authenticate(emulator, authorization)
                project = self.visible_project(emulator, token, projectIdOrKey)
            except EmulatorError as error:
                return _error_page(error)
            return HTMLResponse(self._render_project(emulator, project, token))

        @router.get("/browse/{issueIdOrKey}", response_class=HTMLResponse)
        def browse(
            request: Request,
            issueIdOrKey: str,
            authorization: str | None = Header(default=None),
        ) -> HTMLResponse:
            if authorization is None and TOKEN_COOKIE in request.cookies:
                authorization = f"Bearer {request.cookies[TOKEN_COOKIE]}"
            try:
                token = self._authenticate(emulator, authorization)
                view = self.visible_issue(emulator, token, issueIdOrKey)
            except EmulatorError as error:
                return _error_page(error)
            return HTMLResponse(self._render_issue(emulator, view, token))

        @router.get("/signin", response_class=HTMLResponse)
        def signin(
            token: str, next_page: str | None = Query(default=None, alias="next")
        ) -> Response:
            try:
                self._authenticate(emulator, f"Bearer {token}")
            except EmulatorError as error:
                return _error_page(error)
            if next_page is None or not next_page.startswith(
                (self.prefix + "/browse/", self.prefix + "/projects/")
            ):
                next_page = self.prefix + "/"
            reply = RedirectResponse(next_page, status_code=303)
            reply.set_cookie(TOKEN_COOKIE, token, httponly=True, samesite="lax")
            return reply

        return router

    def _page(
        self,
        emulator: Emulator,
        token: Token,
        title: str,
        *,
        current: str | None,
        header: str,
        content: str,
    ) -> str:
        """A page in the site shell: the projects the reader opens in the sidebar."""
        world = emulator.world
        projects = [
            pages.NavItem(
                href=f"{self.prefix}/projects/{p.key}/issues",
                label=p.name,
                current=p.key == current,
                note=p.key,
            )
            for p in sorted(world.projects, key=lambda p: p.key)
            if self.can_browse(emulator, token, p)
            or self.administers(emulator, token, p)
        ]
        return pages.shell(
            title,
            look="tracker",
            world=world,
            reader=token.person,
            sidebar=pages.nav([("Projects", projects)]),
            header=header,
            content=content,
        )

    def _render_home(self, emulator: Emulator, token: Token) -> str:
        """The projects whose page *token* opens, by key, each with the number of
        its issues the caller reads and a link to its project page."""
        world = emulator.world
        read: dict[str, int] = {}
        for view in self.visible_issues(emulator, token):
            read[view.project] = read.get(view.project, 0) + 1
        rows = "".join(
            f'<tr><td><a href="{self.prefix}/projects/{html.escape(p.key)}/issues">'
            f"{html.escape(p.key)}</a></td>"
            f"<td>{html.escape(p.name)}</td><td>{read.get(p.key, 0)}</td></tr>"
            for p in sorted(world.projects, key=lambda p: p.key)
            if self.can_browse(emulator, token, p)
            or self.administers(emulator, token, p)
        )
        header = (
            "<h1>Projects</h1>"
            f'<p class="where">{html.escape(world.installation.name)}</p>'
        )
        content = (
            "<table><thead><tr><th>Key</th><th>Project</th><th>Issues</th></tr>"
            f"</thead><tbody>{rows}</tbody></table>"
        )
        return self._page(
            emulator,
            token,
            world.installation.name,
            current=None,
            header=header,
            content=content,
        )

    def _render_project(
        self, emulator: Emulator, project: Project, token: Token
    ) -> str:
        """The issues of *project* the caller reads, by number: key, summary,
        status, assignee and security level."""
        world = emulator.world
        views = sorted(
            (
                v
                for v in self.visible_issues(emulator, token)
                if v.project == project.key
            ),
            key=lambda v: (int(v.key.rsplit("-", 1)[1]), v.key),
        )
        rows = "".join(
            f'<tr><td><a href="{self.prefix}/browse/{html.escape(v.key)}">'
            f"{html.escape(v.key)}</a></td>"
            f"<td>{html.escape(v.summary)}</td>"
            f"<td>{_status(v.status)}</td>"
            f"<td>{_person(world, v.assignee)}</td>"
            f"<td>{_level(world, v.security)}</td></tr>"
            for v in views
        )
        title = f"{project.name} ({project.key})"
        header = (
            f'<p class="crumbs"><a href="{self.prefix}/">Projects</a></p>'
            f"<h1>{html.escape(project.name)}</h1>"
            f'<p class="where">{len(views)} issue{"" if len(views) == 1 else "s"}</p>'
        )
        content = (
            "<table><thead><tr><th>Key</th><th>Summary</th><th>Status</th>"
            "<th>Assignee</th><th>Security</th></tr></thead>"
            f"<tbody>{rows}</tbody></table>"
        )
        return self._page(
            emulator,
            token,
            title,
            current=project.key,
            header=header,
            content=content,
        )

    def _render_issue(self, emulator: Emulator, view: IssueView, token: Token) -> str:
        """The issue: description and the comments the caller reads, a restricted
        one marked with its group or role; its fields beside them."""
        world = emulator.world
        comments = "".join(
            _comment_item(world, c)
            for c in self.readable_comments(world, token.person, view)
        )
        project = world.project(view.project)
        name = project.name if project is not None else view.project
        title = f"[{view.key}] {view.summary}"
        header = (
            f'<p class="crumbs"><a href="{self.prefix}/">Projects</a> / '
            f'<a href="{self.prefix}/projects/{html.escape(view.project)}/issues">'
            f"{html.escape(name)}</a> / {html.escape(view.key)}</p>"
            f"<h1>{html.escape(view.summary)}</h1>"
        )
        fields = (
            ("Status", _status(view.status)),
            ("Assignee", _person(world, view.assignee)),
            ("Reporter", _person(world, view.issue.reporter)),
            ("Type", html.escape(view.issue.issuetype)),
            ("Priority", html.escape(view.priority)),
            (
                "Security level",
                _level(world, view.security) or '<span class="none">None</span>',
            ),
            ("Created", pages.stamp(view.issue.created)),
            ("Updated", pages.stamp(view.updated)),
        )
        details = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in fields)
        content = (
            '<div class="issue"><div>'
            "<h2>Description</h2>"
            f'<section class="description">{markup_html(view.description)}</section>'
            f'<h2>Comments</h2><ol class="comments">{comments}</ol></div>'
            f'<aside><dl class="fields">{details}</dl></aside></div>'
        )
        return self._page(
            emulator,
            token,
            title,
            current=view.project,
            header=header,
            content=content,
        )


def _comment_item(world: World, comment: CommentView) -> str:
    """One comment: avatar, author, time; a restricted one names its group or role."""
    author = world.person(comment.author).name
    restricted = ""
    if comment.visibility is not None:
        restricted = (
            f'<span class="restricted-to">{pages.LOCK}'
            f"Restricted to {html.escape(comment.visibility[1])}</span>"
        )
    edited = " (edited)" if comment.updated != comment.created else ""
    return (
        f'<li class="cmt{" restricted" if restricted else ""}" '
        f'id="comment-{comment.id}">{pages.avatar(world, comment.author)}<div>'
        f"<div><b>{html.escape(author)}</b>{pages.stamp(comment.created)}"
        f"{edited}{restricted}</div>{markup_html(comment.body)}</div></li>"
    )


def _status(name: str) -> str:
    """A status as a lozenge, coloured by its category."""
    category = STATUSES.get(name, ("", "indeterminate", ""))[1]
    return f'<span class="st {category}">{html.escape(name)}</span>'


def _person(world: World, key: str | None) -> str:
    """A person with their avatar; ``Unassigned`` for none."""
    if key is None:
        return '<span class="none">Unassigned</span>'
    return pages.person(world, key)


def _level(world: World, level_id: str | None) -> str:
    """An issue security level's name with a lock; empty for none."""
    level = world.security_level(level_id)
    if level is None:
        return ""
    return f'<span class="person">{pages.LOCK}{html.escape(level.name)}</span>'


def _error_page(error: EmulatorError) -> HTMLResponse:
    if error.code in GATEWAY_CODES or error.code == "missing_scope":
        status, text = 401, "You are not signed in."
    elif error.status == 429:
        status, text = 429, "Too many requests."
    else:
        status, text = 404, NOT_VISIBLE
    return HTMLResponse(
        pages.plain("Not available", text),
        status_code=status,
        headers={k: v for k, v in error.headers.items() if k == "Retry-After"},
    )
