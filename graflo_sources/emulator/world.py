"""The fixture world: people, containers, a timeline of texts, tokens and apps.

One world feeds every façade. Each person has a handle per façade and is an
account on the façades they have a handle for; their Slack and Jira account
flags say what kind of account it is. Containers are public or private
channels, DMs (``im``) and group DMs (``mpim``); their membership changes as
the clock passes the container's events. Projects hold issues; who reads them
follows the Jira site's groups, application roles, project roles, permission
schemes and issue security schemes. Times are UTC; a message, issue, comment,
edit or event becomes visible once the clock reaches it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DEFAULT_WORLD = "larkspur.yaml"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("times must carry a zone")
    return value.astimezone(UTC)


class Installation(_Model):
    """The tenant or site every façade serves."""

    id: str = Field(min_length=1)
    name: str


SlackRole = Literal[
    "primary_owner", "owner", "admin", "member", "guest", "single_channel_guest"
]


class SlackAccount(_Model):
    """A person's Slack account.

    Attributes:
        role: The workspace role: owners and admins hold no read right through
            it; ``guest`` and ``single_channel_guest`` read only the channels
            they are in.
        bot: A bot user; it reads only the conversations it is in.
        app_user: An app's user.
        workflow_bot: A workflow's bot user.
        invited: Invited, not yet signed in.
        stranger: A user of another workspace, seen through a shared channel.
        deleted: Deactivated: in no conversation, its token refused, its
            messages kept.
    """

    role: SlackRole = "member"
    bot: bool = False
    app_user: bool = False
    workflow_bot: bool = False
    invited: bool = False
    stranger: bool = False
    deleted: bool = False

    @property
    def guest(self) -> bool:
        """Whether the account is a guest of either kind."""
        return self.role in ("guest", "single_channel_guest")

    @property
    def full_member(self) -> bool:
        """Whether the account reads public channels without joining them."""
        return not (
            self.guest
            or self.bot
            or self.workflow_bot
            or self.app_user
            or self.invited
            or self.stranger
            or self.deleted
        )


class JiraAccount(_Model):
    """A person's Atlassian account.

    Attributes:
        account_type: ``atlassian`` (a person), ``app`` or ``customer``.
        app_type: For an app account, ``service`` or ``agent``.
        active: An inactive account keeps its groups and roles and reads nothing.
        guest: A guest account.
    """

    account_type: Literal["atlassian", "app", "customer"] = "atlassian"
    app_type: Literal["service", "agent"] | None = None
    active: bool = True
    guest: bool = False

    @model_validator(mode="after")
    def _app_type_for_apps(self) -> JiraAccount:
        if (self.app_type is None) == (self.account_type == "app"):
            raise ValueError("app_type is set for an app account, and only for one")
        return self


class Person(_Model):
    """A fixture user.

    Attributes:
        key: World-internal key, used by containers, messages and tokens.
        name: Display name.
        email: Email address; a reserved example domain.
        email_hidden: Façades omit the email, as providers do on request.
        handles: The person's id per façade; a person is an account on the
            façades named here.
        slack: Their Slack account flags.
        jira: Their Atlassian account flags.
    """

    key: str = Field(min_length=1)
    name: str
    email: str | None = None
    email_hidden: bool = False
    handles: dict[str, str] = Field(default_factory=dict)
    slack: SlackAccount = Field(default_factory=SlackAccount)
    jira: JiraAccount = Field(default_factory=JiraAccount)

    def on(self, facade: str) -> bool:
        """Whether the person has an account on *facade*."""
        return facade in self.handles


class ContainerEvent(_Model):
    """A change to a container: someone joins or leaves it, makes it private,
    or archives it."""

    at: datetime
    person: str
    action: Literal["join", "leave", "convert_to_private", "archive"]

    @field_validator("at")
    @classmethod
    def _at_utc(cls, value: datetime) -> datetime:
        return _utc(value)


class Container(_Model):
    """A channel, DM, group DM, project or space.

    Attributes:
        kind: ``channel``, ``im`` (a DM) or ``mpim`` (a group DM) on Slack;
            DMs and group DMs are private.
        visibility: ``private`` containers are read by their members only.
        members: Its members at the world's start, before its events.
        general: The workspace's general channel.
        events: Joins, leaves, a conversion to private and archiving, in time
            order.
    """

    id: str = Field(min_length=1)
    kind: str = "channel"
    name: str
    visibility: Literal["public", "private"] = "public"
    members: list[str] = Field(default_factory=list)
    general: bool = False
    events: list[ContainerEvent] = Field(default_factory=list)

    @model_validator(mode="after")
    def _dms_are_private(self) -> Container:
        if self.kind in ("im", "mpim") and self.visibility != "private":
            raise ValueError(f"{self.id}: a {self.kind} is private")
        if any(e.action == "convert_to_private" for e in self.events) and (
            self.visibility != "public"
        ):
            raise ValueError(f"{self.id}: only a public channel is made private")
        return self

    def members_at(self, now: datetime) -> list[str]:
        """Its members once the events up to *now* have applied, in join order."""
        members = list(self.members)
        for event in self.events:
            if event.at > now:
                continue
            if event.action == "join" and event.person not in members:
                members.append(event.person)
            elif event.action == "leave" and event.person in members:
                members.remove(event.person)
        return members

    def private_at(self, now: datetime) -> bool:
        """Whether it is private at *now*."""
        return self.visibility == "private" or any(
            e.action == "convert_to_private" and e.at <= now for e in self.events
        )

    def archived_at(self, now: datetime) -> bool:
        """Whether it is archived at *now*."""
        return any(e.action == "archive" and e.at <= now for e in self.events)


class Edit(_Model):
    """A later version of a message's text."""

    at: datetime
    text: str

    @field_validator("at")
    @classmethod
    def _at_utc(cls, value: datetime) -> datetime:
        return _utc(value)


class Message(_Model):
    """A text on the timeline.

    Attributes:
        id: Message id, unique in the world.
        container: Container id.
        author: Person key.
        at: When it was posted.
        text: Its text when posted.
        thread: Id of the message it replies to.
        broadcast: A reply also sent to the channel.
        edits: Later versions, in time order.
        deleted_at: When it was deleted; it is gone from then on.
    """

    id: str = Field(min_length=1)
    container: str
    author: str
    at: datetime
    text: str
    thread: str | None = None
    broadcast: bool = False
    edits: list[Edit] = Field(default_factory=list)
    deleted_at: datetime | None = None

    @field_validator("at", "deleted_at")
    @classmethod
    def _at_utc(cls, value: datetime | None) -> datetime | None:
        return _utc(value) if value is not None else None

    @model_validator(mode="after")
    def _broadcast_is_a_reply(self) -> Message:
        if self.broadcast and self.thread is None:
            raise ValueError(f"{self.id}: only a reply is broadcast")
        if self.deleted_at is not None and self.deleted_at < self.at:
            raise ValueError(f"{self.id}: deleted before it was posted")
        return self


LinkType = Literal["Duplicate", "Blocks", "Relates", "Cloners"]

HolderType = Literal[
    "anyone",
    "applicationRole",
    "group",
    "user",
    "projectRole",
    "projectLead",
    "reporter",
    "assignee",
]
_PARAMETER_REQUIRED = {"group", "user", "projectRole"}
_PARAMETER_REFUSED = {"anyone", "projectLead", "reporter", "assignee"}


class Holder(_Model):
    """Who a permission grant or a security level member names.

    Attributes:
        type: The holder type, as Jira names it.
        parameter: A group's name, a person's key, a project role's id, or an
            application's key (``applicationRole`` without one is any logged-in
            user with product access).
    """

    type: HolderType
    parameter: str | None = None

    @model_validator(mode="after")
    def _parameter(self) -> Holder:
        if self.type in _PARAMETER_REQUIRED and not self.parameter:
            raise ValueError(f"a {self.type} holder names its parameter")
        if self.type in _PARAMETER_REFUSED and self.parameter is not None:
            raise ValueError(f"a {self.type} holder takes no parameter")
        return self


class JiraGroup(_Model):
    """A site group; its name may change, its id does not."""

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    members: list[str] = Field(default_factory=list)


class ApplicationRole(_Model):
    """Product access, granted to the members of its groups (by name)."""

    key: str = Field(min_length=1)
    name: str
    groups: list[str] = Field(default_factory=list)
    default_groups: list[str] = Field(default_factory=list)


class ProjectRoleDef(_Model):
    """A project role: defined for the site, its actors set per project."""

    id: int = Field(gt=0)
    name: str = Field(min_length=1)


class RoleActors(_Model):
    """The actors of one project role in one project: people and groups (by name)."""

    role: int
    users: list[str] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list)


class Grant(_Model):
    """One permission granted to one holder."""

    id: int = Field(gt=0)
    permission: str = Field(min_length=1)
    holder: Holder


class PermissionScheme(_Model):
    """A permission scheme; projects use one each."""

    id: int = Field(gt=0)
    name: str
    grants: list[Grant] = Field(default_factory=list)


class LevelMember(_Model):
    """One holder that may see issues at a security level."""

    id: int = Field(gt=0)
    holder: Holder


class SecurityLevel(_Model):
    """An issue security level: an issue at it is visible to its members only."""

    id: str = Field(pattern=r"^\d+$")
    name: str = Field(min_length=1)
    description: str = ""
    members: list[LevelMember] = Field(default_factory=list)


class SecurityScheme(_Model):
    """An issue security scheme and its levels; ``default_level`` is the level a
    moved issue takes in a project using it."""

    id: int = Field(gt=0)
    name: str
    default_level: str | None = None
    levels: list[SecurityLevel] = Field(default_factory=list)


class Project(_Model):
    """An issue tracker project.

    Attributes:
        id: Immutable numeric id, as text.
        key: Issue key prefix (``SUP``).
        name: Display name.
        lead: Person key of the project lead.
        permission_scheme: Id of its permission scheme.
        security_scheme: Id of its issue security scheme; ``None`` for none.
        roles: Actors per project role.
    """

    id: str = Field(pattern=r"^\d+$")
    key: str = Field(pattern=r"^[A-Z][A-Z0-9]*$")
    name: str
    lead: str | None = None
    permission_scheme: int
    security_scheme: int | None = None
    roles: list[RoleActors] = Field(default_factory=list)


class CommentEdit(_Model):
    """A later version of a comment's body."""

    at: datetime
    body: str

    @field_validator("at")
    @classmethod
    def _at_utc(cls, value: datetime) -> datetime:
        return _utc(value)


class CommentVisibility(_Model):
    """A comment restricted to one group or one project role, by name."""

    type: Literal["group", "role"]
    value: str = Field(min_length=1)


class Comment(_Model):
    """A comment on an issue; the body is light markup (see :class:`Issue`).

    Attributes:
        visibility: The group or role it is restricted to; ``None`` shows it to
            every reader of the issue.
    """

    id: str = Field(pattern=r"^\d+$")
    author: str
    at: datetime
    body: str
    visibility: CommentVisibility | None = None
    edits: list[CommentEdit] = Field(default_factory=list)

    @field_validator("at")
    @classmethod
    def _at_utc(cls, value: datetime) -> datetime:
        return _utc(value)


class IssueLink(_Model):
    """An outward link from an issue: it ``type``s (duplicates, blocks) ``to``."""

    type: LinkType
    to: str
    at: datetime

    @field_validator("at")
    @classmethod
    def _at_utc(cls, value: datetime) -> datetime:
        return _utc(value)


class IssueEdit(_Model):
    """A later change to an issue's fields; unset fields keep their value.

    A ``key`` and ``project`` together move the issue to another project; its
    id stays, its earlier keys still find it, and it takes the target project's
    default security level. Its sub-tasks move with it, to the keys
    ``subtasks`` names. ``security`` sets a level; ``unset`` clears the
    assignee or the level.
    """

    at: datetime
    by: str | None = None
    key: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9]*-\d+$")
    project: str | None = None
    subtasks: dict[str, str] = Field(default_factory=dict)
    summary: str | None = None
    status: str | None = None
    priority: str | None = None
    assignee: str | None = None
    security: str | None = None
    unset: list[Literal["assignee", "security"]] = Field(default_factory=list)
    description: str | None = None

    @field_validator("at")
    @classmethod
    def _at_utc(cls, value: datetime) -> datetime:
        return _utc(value)


class Issue(_Model):
    """An issue in a project.

    The description and comment bodies are light markup: paragraphs between
    blank lines, ``# `` and ``## `` lines as headings.

    Attributes:
        id: Immutable numeric id, as text.
        key: ``<project key>-<number>``.
        project: The project key.
        reporter: Person key.
        assignee: Person key, or ``None``.
        security: Id of a level of its project's security scheme, or ``None``.
        parent: Key of the issue a sub-task belongs to; a sub-task takes its
            parent's security level and sets none of its own.
        created: When it was opened.
        edits: Later changes, in time order.
        comments: Its comments, in time order.
        links: Its outward links.
    """

    id: str = Field(pattern=r"^\d+$")
    key: str = Field(pattern=r"^[A-Z][A-Z0-9]*-\d+$")
    project: str
    summary: str
    status: str = "Open"
    issuetype: str = "Task"
    priority: str = "Medium"
    reporter: str
    assignee: str | None = None
    created: datetime
    security: str | None = None
    parent: str | None = None
    description: str = ""
    edits: list[IssueEdit] = Field(default_factory=list)
    comments: list[Comment] = Field(default_factory=list)
    links: list[IssueLink] = Field(default_factory=list)

    @field_validator("created")
    @classmethod
    def _created_utc(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def _sub_task_inherits(self) -> Issue:
        if self.parent is not None and self.security is not None:
            raise ValueError(f"{self.key}: a sub-task takes its parent's level")
        return self


class TokenGrant(_Model):
    """A pre-issued access token for a person."""

    token: str = Field(min_length=1)
    person: str
    scopes: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None


class OAuthClient(_Model):
    """A registered OAuth client; ``client_secret`` is fixture data."""

    client_id: str
    client_secret: str
    redirect_uris: list[str] = Field(min_length=1)
    scopes: list[str] = Field(default_factory=list)


class RateTier(_Model):
    """Requests allowed per token in a window of wall-clock seconds."""

    limit: int = Field(gt=0)
    window_s: int = Field(gt=0)


class UserGroup(_Model):
    """A Slack user group: a mention handle; it grants no read right."""

    id: str = Field(min_length=1)
    handle: str = Field(min_length=1)
    name: str
    members: list[str] = Field(default_factory=list)
    channels: list[str] = Field(default_factory=list)


class World(_Model):
    """The whole fixture world.

    Attributes:
        user_groups: Slack user groups.
        groups: Jira site groups.
        application_roles: Jira products and the groups granted each.
        project_roles: Jira project role definitions.
        permission_schemes: Jira permission schemes.
        security_schemes: Jira issue security schemes.
        global_permissions: Jira global permission key -> group names
            (``ADMINISTER``, ``USER_PICKER``).
    """

    installation: Installation
    start: datetime
    people: list[Person]
    containers: list[Container]
    messages: list[Message] = Field(default_factory=list)
    user_groups: list[UserGroup] = Field(default_factory=list)
    groups: list[JiraGroup] = Field(default_factory=list)
    application_roles: list[ApplicationRole] = Field(default_factory=list)
    project_roles: list[ProjectRoleDef] = Field(default_factory=list)
    permission_schemes: list[PermissionScheme] = Field(default_factory=list)
    security_schemes: list[SecurityScheme] = Field(default_factory=list)
    global_permissions: dict[str, list[str]] = Field(default_factory=dict)
    projects: list[Project] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    tokens: list[TokenGrant] = Field(default_factory=list)
    oauth_clients: list[OAuthClient] = Field(default_factory=list)
    access_ttl_s: int = Field(default=3600, gt=0)
    rate_tiers: dict[str, RateTier] = Field(
        default_factory=lambda: {
            "read": RateTier(limit=600, window_s=60),
            "write": RateTier(limit=60, window_s=60),
        }
    )

    @field_validator("start")
    @classmethod
    def _start_utc(cls, value: datetime) -> datetime:
        return _utc(value)

    @model_validator(mode="after")
    def _references(self) -> World:
        people = {p.key for p in self.people}
        containers = {c.id for c in self.containers}
        messages = {m.id for m in self.messages}
        problems: list[str] = []
        if len(people) != len(self.people):
            problems.append("duplicate person keys")
        if len(messages) != len(self.messages):
            problems.append("duplicate message ids")
        for c in self.containers:
            problems += [
                f"{c.id}: unknown member {m}" for m in c.members if m not in people
            ]
            problems += [
                f"{c.id}: unknown person {e.person} in an event"
                for e in c.events
                if e.person not in people
            ]
        for m in self.messages:
            if m.container not in containers:
                problems.append(f"{m.id}: unknown container {m.container}")
            if m.author not in people:
                problems.append(f"{m.id}: unknown author {m.author}")
            if m.thread is not None and m.thread not in messages:
                problems.append(f"{m.id}: unknown thread {m.thread}")
        for g in self.user_groups:
            problems += [
                f"user group {g.handle}: unknown member {m}"
                for m in g.members
                if m not in people
            ]
            problems += [
                f"user group {g.handle}: unknown channel {c}"
                for c in g.channels
                if c not in containers
            ]
            problems += [
                f"user group {g.handle}: guest {m} cannot be in a user group"
                for m in g.members
                if m in people and self.person(m).slack.guest
            ]
        for t in self.tokens:
            if t.person not in people:
                problems.append(f"token for unknown person {t.person}")
        problems += self._site_problems(people)
        problems += self._tracker_problems(people)
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _holder_problems(
        self, where: str, holder: Holder, people: set[str]
    ) -> list[str]:
        known: dict[str, set[str]] = {
            "group": {g.name for g in self.groups},
            "user": people,
            "projectRole": {str(r.id) for r in self.project_roles},
            "applicationRole": {a.key for a in self.application_roles},
        }
        if holder.parameter is None or holder.type not in known:
            return []
        if holder.parameter in known[holder.type]:
            return []
        return [f"{where}: unknown {holder.type} {holder.parameter}"]

    def _site_problems(self, people: set[str]) -> list[str]:
        problems: list[str] = []
        groups = {g.name for g in self.groups}
        if len(groups) != len(self.groups) or len({g.id for g in self.groups}) != len(
            self.groups
        ):
            problems.append("duplicate group names or ids")
        for g in self.groups:
            problems += [
                f"group {g.name}: unknown member {m}"
                for m in g.members
                if m not in people
            ]
        for a in self.application_roles:
            problems += [
                f"application role {a.key}: unknown group {g}"
                for g in [*a.groups, *a.default_groups]
                if g not in groups
            ]
        for permission, names in self.global_permissions.items():
            problems += [
                f"global permission {permission}: unknown group {g}"
                for g in names
                if g not in groups
            ]
        for scheme in self.permission_schemes:
            problems += [
                problem
                for grant in scheme.grants
                for problem in self._holder_problems(
                    f"permission scheme {scheme.id} grant {grant.id}",
                    grant.holder,
                    people,
                )
            ]
        for security in self.security_schemes:
            levels = {level.id for level in security.levels}
            if (
                security.default_level is not None
                and security.default_level not in levels
            ):
                problems.append(
                    f"security scheme {security.id}: unknown default level "
                    f"{security.default_level}"
                )
            problems += [
                problem
                for level in security.levels
                for member in level.members
                for problem in self._holder_problems(
                    f"security level {level.id} member {member.id}",
                    member.holder,
                    people,
                )
            ]
        level_ids = [lvl.id for s in self.security_schemes for lvl in s.levels]
        if len(set(level_ids)) != len(level_ids):
            problems.append("duplicate security level ids")
        grant_ids = [g.id for s in self.permission_schemes for g in s.grants]
        if len(set(grant_ids)) != len(grant_ids):
            problems.append("duplicate permission grant ids")
        member_ids = [
            m.id for s in self.security_schemes for lvl in s.levels for m in lvl.members
        ]
        if len(set(member_ids)) != len(member_ids):
            problems.append("duplicate security level member ids")
        return problems

    def _tracker_problems(self, people: set[str]) -> list[str]:
        problems: list[str] = []
        projects = {p.key: p for p in self.projects}
        issues = {i.key: i for i in self.issues}
        if len(projects) != len(self.projects) or len(
            {p.id for p in self.projects}
        ) != len(self.projects):
            problems.append("duplicate project keys or ids")
        if len(issues) != len(self.issues) or len({i.id for i in self.issues}) != len(
            self.issues
        ):
            problems.append("duplicate issue keys or ids")
        comment_ids = [c.id for i in self.issues for c in i.comments]
        if len(set(comment_ids)) != len(comment_ids):
            problems.append("duplicate comment ids")
        schemes = {s.id for s in self.permission_schemes}
        security = {s.id: s for s in self.security_schemes}
        roles = {r.id: r.name for r in self.project_roles}
        groups = {g.name for g in self.groups}
        for p in self.projects:
            if p.permission_scheme not in schemes:
                problems.append(
                    f"{p.key}: unknown permission scheme {p.permission_scheme}"
                )
            if p.security_scheme is not None and p.security_scheme not in security:
                problems.append(f"{p.key}: unknown security scheme {p.security_scheme}")
            if p.lead is not None and p.lead not in people:
                problems.append(f"{p.key}: unknown lead {p.lead}")
            for actors in p.roles:
                if actors.role not in roles:
                    problems.append(f"{p.key}: unknown role {actors.role}")
                problems += [
                    f"{p.key}: unknown role actor {u}"
                    for u in actors.users
                    if u not in people
                ]
                problems += [
                    f"{p.key}: unknown role actor group {g}"
                    for g in actors.groups
                    if g not in groups
                ]
        for i in self.issues:
            project = projects.get(i.project)
            if project is None:
                problems.append(f"{i.key}: unknown project {i.project}")
            elif not i.key.startswith(f"{i.project}-"):
                problems.append(f"{i.key}: key does not start with {i.project}-")
            elif i.security is not None and i.security not in self._levels_of(project):
                problems.append(f"{i.key}: unknown security level {i.security}")
            if i.parent is not None:
                parent = issues.get(i.parent)
                if parent is None:
                    problems.append(f"{i.key}: unknown parent {i.parent}")
                elif parent.project != i.project or parent.parent is not None:
                    problems.append(
                        f"{i.key}: parent {i.parent} is no issue of its project"
                    )
            subtasks = sorted(s.key for s in self.issues if s.parent == i.key)
            for edit in i.edits:
                if i.parent is not None and (
                    edit.security is not None
                    or "security" in edit.unset
                    or edit.key is not None
                ):
                    problems.append(
                        f"{i.key}: a sub-task moves and takes levels with its parent"
                    )
                if (
                    edit.security is not None
                    and self.security_level(edit.security) is None
                ):
                    problems.append(f"{i.key}: unknown security level {edit.security}")
                if edit.key is not None and sorted(edit.subtasks) != subtasks:
                    problems.append(
                        f"{i.key}: a move names a new key for each sub-task"
                    )
                if (edit.key is None) != (edit.project is None):
                    problems.append(f"{i.key}: a move names both key and project")
                elif edit.project is not None and edit.key is not None:
                    if edit.project not in projects:
                        problems.append(
                            f"{i.key}: moved to unknown project {edit.project}"
                        )
                    elif not edit.key.startswith(f"{edit.project}-"):
                        problems.append(
                            f"{i.key}: moved key {edit.key} is not in {edit.project}"
                        )
            for c in i.comments:
                if c.visibility is None:
                    continue
                names = groups if c.visibility.type == "group" else set(roles.values())
                if c.visibility.value not in names:
                    problems.append(
                        f"{i.key}: comment {c.id} restricted to unknown "
                        f"{c.visibility.type} {c.visibility.value}"
                    )
            named = [i.reporter, i.assignee, *(e.assignee for e in i.edits)]
            named += [e.by for e in i.edits]
            named += [c.author for c in i.comments]
            problems += [
                f"{i.key}: unknown person {n}"
                for n in named
                if n is not None and n not in people
            ]
            problems += [
                f"{i.key}: link to unknown issue {link.to}"
                for link in i.links
                if link.to not in issues
            ]
        return problems

    def _levels_of(self, project: Project) -> set[str]:
        scheme = self.security_scheme(project.security_scheme)
        return {level.id for level in scheme.levels} if scheme else set()

    def project(self, ref: str) -> Project | None:
        """The project with id or key *ref*, if any."""
        return next((p for p in self.projects if ref in (p.id, p.key)), None)

    def issue(self, ref: str) -> Issue | None:
        """The issue with id or key *ref*, if any."""
        return next((i for i in self.issues if ref in (i.id, i.key)), None)

    def person(self, key: str) -> Person:
        """The person with *key*."""
        return next(p for p in self.people if p.key == key)

    def container(self, container_id: str) -> Container | None:
        """The container with *container_id*, if any."""
        return next((c for c in self.containers if c.id == container_id), None)

    def group(self, name: str) -> JiraGroup | None:
        """The Jira group named *name*, if any."""
        return next((g for g in self.groups if g.name == name), None)

    def permission_scheme(self, scheme_id: int) -> PermissionScheme | None:
        """The permission scheme *scheme_id*, if any."""
        return next((s for s in self.permission_schemes if s.id == scheme_id), None)

    def security_scheme(self, scheme_id: int | None) -> SecurityScheme | None:
        """The issue security scheme *scheme_id*, if any."""
        return next((s for s in self.security_schemes if s.id == scheme_id), None)

    def security_level(self, level_id: str | None) -> SecurityLevel | None:
        """The security level *level_id*, in any scheme, if any."""
        return next(
            (
                level
                for scheme in self.security_schemes
                for level in scheme.levels
                if level.id == level_id
            ),
            None,
        )

    def role_def(self, ref: int | str) -> ProjectRoleDef | None:
        """The project role with id or name *ref*, if any."""
        return next(
            (r for r in self.project_roles if ref in (r.id, r.name, str(r.id))), None
        )


def packaged_worlds() -> list[str]:
    """Names of the worlds shipped with the emulator."""
    folder = resources.files("graflo_sources.emulator").joinpath("worlds")
    return sorted(
        item.name.removesuffix(".yaml")
        for item in folder.iterdir()
        if item.name.endswith(".yaml")
    )


def load_world(path: str | Path | None = None, *, name: str | None = None) -> World:
    """Read a world file, or the packaged world *name*; ``larkspur`` by default.

    Raises:
        ValueError: Both *path* and *name* are given, or no packaged world has
            that name.
    """
    if path is not None and name is not None:
        raise ValueError("pass a world path or a packaged world name, not both")
    if path is not None:
        text = Path(path).read_text(encoding="utf-8")
    else:
        name = name or DEFAULT_WORLD.removesuffix(".yaml")
        if name not in packaged_worlds():
            raise ValueError(
                f"no packaged world {name!r}; have {', '.join(packaged_worlds())}"
            )
        text = (
            resources.files("graflo_sources.emulator")
            .joinpath("worlds", f"{name}.yaml")
            .read_text(encoding="utf-8")
        )
    return World.model_validate(yaml.safe_load(text))
