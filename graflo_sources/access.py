"""Authorization snapshots: who may open which base zone, compiled from one pull.

A kit's ``access.yaml`` says where its provider's accounts, groups and zones
are in the landed records. :func:`build_snapshot` compiles the records of one
complete pull into the authorization graph's vocabulary: accounts, groups, base
zones, ``member`` (account -> group) and ``opens`` (group -> zone), plus
principals and ``holds`` for the accounts a caller maps to a principal.

The snapshot states membership as of that pull: a membership missing from it
is gone. Only what the kit declares opens a zone, so a provider construct the
kit does not name (a user group) never grants anything.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .lake import Lake
from .paths import get_path
from .zones import ZoneId, base_zone_key

if TYPE_CHECKING:
    from .lander import LandedRecord

SNAPSHOT_VERSION = "1"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _no_separator(value: str) -> str:
    if "|" in value:
        raise ValueError("a kind cannot contain '|'")
    return value


class AccountSpec(_Model):
    """Where the provider's accounts are.

    Attributes:
        resource: Resource whose landed records are the accounts.
        id: Path of the provider's account id.
        email: Path of the account's email, if the provider exposes one.
        label: Path of a display name.
    """

    resource: str = Field(min_length=1)
    id: str = Field(default="id", min_length=1)
    email: str | None = None
    label: str | None = None


class MembersSpec(_Model):
    """Where a group's memberships are: one landed record per member.

    Attributes:
        resource: Resource whose landed records are the memberships.
        account: Path of the member's account id.
        unless: Paths of flags; a record with any of them set is no member.
    """

    resource: str = Field(min_length=1)
    account: str = Field(min_length=1)
    unless: list[str] = Field(default_factory=list)


class GroupSpec(_Model):
    """A kind of group the provider grants by.

    Attributes:
        kind: The group kind (``team``, ``channel-members``).
        key: Path, in a membership record, of the group it belongs to;
            ``None`` makes one group of this kind per installation.
        members: Where its memberships are.
    """

    kind: str = Field(min_length=1)
    key: str | None = None
    members: MembersSpec

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        return _no_separator(value)


class OpenerSpec(_Model):
    """A group that opens a zone.

    Attributes:
        group: The group kind.
        key: Path, in the zone record, of the group that opens it; required
            when the group kind has a ``key``, refused otherwise.
        unless: Paths of flags in the zone record; with any set, this group
            does not open the zone.
    """

    group: str = Field(min_length=1)
    key: str | None = None
    unless: list[str] = Field(default_factory=list)


class ZoneSpec(_Model):
    """A kind of base zone.

    Attributes:
        kind: The container kind in the zone key; the same kind ``texts.yaml``
            names in ``access_zone``.
        resource: Resource whose landed records are the containers.
        id: Path of the provider's immutable container id.
        opened_by: The groups that open each zone (any of them).
    """

    kind: str = Field(min_length=1)
    resource: str = Field(min_length=1)
    id: str = Field(default="id", min_length=1)
    opened_by: list[OpenerSpec] = Field(min_length=1)

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        return _no_separator(value)


class AccessConfig(_Model):
    """The parsed ``access.yaml`` of one kit."""

    version: Literal["1"] = "1"
    accounts: AccountSpec
    groups: list[GroupSpec] = Field(default_factory=list)
    zones: list[ZoneSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _openers_name_groups(self) -> AccessConfig:
        groups = {g.kind: g for g in self.groups}
        if len(groups) != len(self.groups):
            raise ValueError("group kinds must be unique")
        problems: list[str] = []
        for zone in self.zones:
            for opener in zone.opened_by:
                group = groups.get(opener.group)
                if group is None:
                    problems.append(f"zone {zone.kind}: unknown group {opener.group!r}")
                elif (group.key is None) != (opener.key is None):
                    problems.append(
                        f"zone {zone.kind}: group {opener.group!r} "
                        + ("needs" if group.key else "takes no")
                        + " key"
                    )
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def resources(self) -> set[str]:
        """Every resource the file reads."""
        found = {self.accounts.resource}
        found.update(g.members.resource for g in self.groups)
        found.update(z.resource for z in self.zones)
        return found


def load_access(path: str | Path) -> AccessConfig:
    """Read and validate an ``access.yaml`` file."""
    with open(path, encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}
    return AccessConfig.model_validate(raw)


# --- the snapshot ---------------------------------------------------------------


class SnapshotAccount(_Model):
    """An identity in one provider installation."""

    id: str
    provider_id: str
    email: str | None = None
    label: str | None = None


class SnapshotGroup(_Model):
    """A set of accounts the provider grants by."""

    id: str
    kind: str


class SnapshotZone(_Model):
    """A base zone; ``zone_id`` is set when a zone id function was given."""

    key: str
    zone_id: int | None = None
    kind: str
    container_id: str


class SnapshotPrincipal(_Model):
    """Someone who reads."""

    id: str
    kind: Literal["human", "agent", "service"] = "human"
    status: Literal["active", "disabled"] = "active"


class Link(_Model):
    """A ``holds``, ``member`` or ``opens`` edge, by id (zones by key)."""

    source: str
    target: str


class AuthzSnapshot(_Model):
    """One pull's authorization data for one provider installation.

    Attributes:
        provider: The kit's provider prefix.
        installation: The installation read.
        taken_at: When the newest record it was built from was read.
        principals: Principals the caller mapped accounts to.
        accounts: Every account seen, in memberships too.
        groups: Every group with a member or opening a zone.
        zones: Base zones.
        holds: Account -> principal.
        member: Account -> group.
        opens: Group -> zone key.
    """

    version: Literal["1"] = SNAPSHOT_VERSION
    provider: str
    installation: str
    taken_at: datetime | None = None
    principals: list[SnapshotPrincipal] = Field(default_factory=list)
    accounts: list[SnapshotAccount] = Field(default_factory=list)
    groups: list[SnapshotGroup] = Field(default_factory=list)
    zones: list[SnapshotZone] = Field(default_factory=list)
    holds: list[Link] = Field(default_factory=list)
    member: list[Link] = Field(default_factory=list)
    opens: list[Link] = Field(default_factory=list)

    def open_zones(self, account_id: str) -> set[str]:
        """Keys of the zones *account_id* may open through its groups."""
        groups = {link.target for link in self.member if link.source == account_id}
        return {link.target for link in self.opens if link.source in groups}

    def lines(self) -> list[dict[str, Any]]:
        """The snapshot as JSON Lines rows: a header, then one row per element."""
        rows: list[dict[str, Any]] = [
            {
                "type": "snapshot",
                **self.model_dump(
                    mode="json",
                    include={"version", "provider", "installation", "taken_at"},
                ),
            }
        ]
        for kind, items in (
            ("principal", self.principals),
            ("account", self.accounts),
            ("group", self.groups),
            ("zone", self.zones),
            ("holds", self.holds),
            ("member", self.member),
            ("opens", self.opens),
        ):
            rows.extend(
                {"type": kind, **item.model_dump(mode="json")} for item in items
            )
        return rows

    def write_jsonl(self, path: str | Path) -> None:
        """Write :meth:`lines` to *path*, one JSON object per line."""
        with open(path, "w", encoding="utf-8") as out:
            out.writelines(
                json.dumps(row, sort_keys=True) + "\n" for row in self.lines()
            )


PrincipalOf = Callable[[SnapshotAccount], str | None]


def principal_by_email(account: SnapshotAccount) -> str | None:
    """The account's email as its principal id.

    Use it only when the deployment attests the provider's emails as verified;
    an email a user can set must never link an account to a principal.
    """
    return account.email


def _flag(record: dict[str, Any], paths: list[str]) -> bool:
    return any(bool(get_path(record, path)) for path in paths)


def _scalar(record: dict[str, Any], path: str) -> str | None:
    value = get_path(record, path)
    if value is None or isinstance(value, (dict, list)) or value == "":
        return None
    return str(value)


def build_snapshot(
    landed: Iterable[LandedRecord],
    access: AccessConfig,
    lake: Lake,
    *,
    provider: str,
    zone_id: ZoneId | None = None,
    principal_of: PrincipalOf | None = None,
) -> AuthzSnapshot:
    """Compile the landed records of one complete pull into a snapshot.

    Args:
        landed: The records one pull landed, as :func:`~graflo_sources.lander.land`
            returns them; a record landed in several versions counts as read last.
        access: The kit's ``access.yaml``.
        lake: The lake they were landed in.
        provider: The kit's provider prefix, as in zone keys.
        zone_id: Maps a zone key to its id; ids are left unset without it.
        principal_of: Maps an account to its principal id, or ``None`` for an
            unmapped account; no principals or ``holds`` without it.

    Raises:
        ValueError: The records come from several installations, or none.
    """
    latest: dict[tuple[str, str], tuple[LandedRecord, dict[str, Any]]] = {}
    wanted = access.resources()
    installations: set[str] = set()
    for item in landed:
        if item.resource not in wanted:
            continue
        installations.add(item.installation)
        held = latest.get((item.resource, item.record_id))
        if held is None or item.retrieved_at >= held[0].retrieved_at:
            latest[(item.resource, item.record_id)] = (
                item,
                json.loads(lake.get(item.lake_key)),
            )
    if len(installations) != 1:
        raise ValueError(
            f"a snapshot covers one installation; records name {sorted(installations)}"
        )
    (installation,) = installations

    def records(resource: str) -> list[dict[str, Any]]:
        return [
            record
            for (res, _), (_, record) in sorted(latest.items())
            if res == resource
        ]

    def account_id(pid: str) -> str:
        return f"{provider}|{installation}|account|{pid}"

    def group_id(kind: str, key: str | None) -> str:
        parts = [provider, installation, kind, *([key] if key is not None else [])]
        return "|".join(parts)

    accounts: dict[str, SnapshotAccount] = {}
    spec = access.accounts
    for record in records(spec.resource):
        pid = _scalar(record, spec.id)
        if pid is None:
            continue
        accounts[pid] = SnapshotAccount(
            id=account_id(pid),
            provider_id=pid,
            email=_scalar(record, spec.email) if spec.email else None,
            label=_scalar(record, spec.label) if spec.label else None,
        )

    groups: dict[str, SnapshotGroup] = {}
    member: set[tuple[str, str]] = set()
    for group in access.groups:
        for record in records(group.members.resource):
            if _flag(record, group.members.unless):
                continue
            pid = _scalar(record, group.members.account)
            key = _scalar(record, group.key) if group.key else None
            if pid is None or (group.key is not None and key is None):
                continue
            gid = group_id(group.kind, key)
            groups.setdefault(gid, SnapshotGroup(id=gid, kind=group.kind))
            accounts.setdefault(
                pid, SnapshotAccount(id=account_id(pid), provider_id=pid)
            )
            member.add((account_id(pid), gid))

    zones: dict[str, SnapshotZone] = {}
    opens: set[tuple[str, str]] = set()
    for zone in access.zones:
        for record in records(zone.resource):
            container = _scalar(record, zone.id)
            if container is None:
                continue
            key = base_zone_key(provider, installation, zone.kind, container)
            zones[key] = SnapshotZone(
                key=key,
                zone_id=zone_id(key) if zone_id is not None else None,
                kind=zone.kind,
                container_id=container,
            )
            for opener in zone.opened_by:
                if _flag(record, opener.unless):
                    continue
                instance = _scalar(record, opener.key) if opener.key else None
                if opener.key is not None and instance is None:
                    continue
                gid = group_id(opener.group, instance)
                groups.setdefault(gid, SnapshotGroup(id=gid, kind=opener.group))
                opens.add((gid, key))

    principals: dict[str, SnapshotPrincipal] = {}
    holds: set[tuple[str, str]] = set()
    if principal_of is not None:
        for account in accounts.values():
            principal = principal_of(account)
            if principal:
                principals.setdefault(principal, SnapshotPrincipal(id=principal))
                holds.add((account.id, principal))

    taken = [item.retrieved_at for item, _ in latest.values()]
    principal_rows: list[SnapshotPrincipal] = [
        principals[k] for k in sorted(principals)
    ]
    account_rows: list[SnapshotAccount] = sorted(accounts.values(), key=lambda a: a.id)
    group_rows: list[SnapshotGroup] = [groups[k] for k in sorted(groups)]
    zone_rows: list[SnapshotZone] = [zones[k] for k in sorted(zones)]
    return AuthzSnapshot(
        provider=provider,
        installation=installation,
        taken_at=max(taken) if taken else None,
        principals=principal_rows,
        accounts=account_rows,
        groups=group_rows,
        zones=zone_rows,
        holds=[Link(source=s, target=t) for s, t in sorted(holds)],
        member=[Link(source=s, target=t) for s, t in sorted(member)],
        opens=[Link(source=s, target=t) for s, t in sorted(opens)],
    )
