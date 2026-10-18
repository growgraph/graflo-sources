"""A kit on disk: a pack-format directory plus the provider's ``texts.yaml``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from graflo.architecture.contract.bindings import APIConnector
from graflo.architecture.contract.manifest import GraphManifest
from pydantic import BaseModel, ConfigDict, Field

from .access import AccessConfig, load_access
from .texts import TextsConfig, load_texts

PACK_FORMAT = "1.0"
TEXTS_FILE = "texts.yaml"
ACCESS_FILE = "access.yaml"

_SECRET_KEY_SUFFIXES = ("password", "secret", "token", "api_key", "secret_access_key")


class KitError(ValueError):
    """A kit directory that cannot be read."""


def kits_root() -> Path:
    """The directory holding the shipped kits, one subdirectory per provider.

    The installed package carries them in ``graflo_sources/kits``; a source
    checkout keeps them at the repository root.
    """
    packaged = Path(__file__).resolve().parent / "kits"
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parent.parent / "kits"


class ManifestEntry(BaseModel):
    """A manifest listed in ``pack.yaml``."""

    model_config = ConfigDict(extra="ignore")

    key: str
    path: str


class SourceEntry(BaseModel):
    """A mock source listed in ``pack.yaml``."""

    model_config = ConfigDict(extra="ignore")

    key: str
    compose_file: str


class PackInfo(BaseModel):
    """The fields of ``pack.yaml`` this library reads; the pack format owns the rest."""

    model_config = ConfigDict(extra="ignore")

    pack_format: str
    id: str = Field(min_length=1)
    version: str
    manifests: list[ManifestEntry] = Field(min_length=1)
    sources: list[SourceEntry] = Field(default_factory=list)
    connections: str | None = None


class Kit(BaseModel):
    """A loaded kit.

    Attributes:
        root: The kit directory.
        pack: Its ``pack.yaml``.
        manifests: Raw manifest mappings by pack key.
        texts: Its ``texts.yaml``.
        access: Its ``access.yaml``; ``None`` when the kit compiles no access.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    root: Path
    pack: PackInfo
    manifests: dict[str, dict[str, Any]]
    texts: TextsConfig
    access: AccessConfig | None = None

    @property
    def name(self) -> str:
        """The kit's name: its pack id."""
        return self.pack.id

    @property
    def provider(self) -> str:
        """The provider prefix of its unit ids and zone keys."""
        return self.texts.provider

    def manifest(self, key: str | None = None) -> GraphManifest:
        """The initialized manifest *key*; the first listed one by default.

        Raises:
            KitError: No manifest has that key.
        """
        key = key or self.pack.manifests[0].key
        if key not in self.manifests:
            raise KitError(f"kit {self.name!r} has no manifest {key!r}")
        manifest = GraphManifest.from_config(self.manifests[key])
        manifest.finish_init(strict_references=True)
        return manifest


def _read_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def _inside(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise KitError(f"path {relative!r} escapes the kit directory")
    return path


def load_kit(root: str | Path) -> Kit:
    """Read the kit at *root*.

    Raises:
        KitError: ``pack.yaml``, a listed manifest or ``texts.yaml`` is missing
            or malformed.
        pydantic.ValidationError: ``texts.yaml`` or ``access.yaml`` does not
            validate.
    """
    root = Path(root)
    descriptor = root / "pack.yaml"
    if not descriptor.is_file():
        raise KitError(f"no pack.yaml in {root}")
    pack = PackInfo.model_validate(_read_yaml(descriptor) or {})
    if pack.pack_format != PACK_FORMAT:
        raise KitError(f"pack_format {pack.pack_format!r} is not {PACK_FORMAT!r}")
    manifests: dict[str, dict[str, Any]] = {}
    for entry in pack.manifests:
        path = _inside(root, entry.path)
        if not path.is_file():
            raise KitError(f"manifest {entry.key!r}: no file at {entry.path}")
        data = _read_yaml(path)
        if not isinstance(data, dict):
            raise KitError(f"manifest {entry.key!r}: {entry.path} is not a mapping")
        manifests[entry.key] = data
    texts_path = root / TEXTS_FILE
    if not texts_path.is_file():
        raise KitError(f"no {TEXTS_FILE} in {root}")
    access_path = root / ACCESS_FILE
    return Kit(
        root=root,
        pack=pack,
        manifests=manifests,
        texts=load_texts(texts_path),
        access=load_access(access_path) if access_path.is_file() else None,
    )


def _secret_keys(value: Any, where: str) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            here = f"{where}.{key}"
            if (
                isinstance(key, str)
                and key.lower().endswith(_SECRET_KEY_SUFFIXES)
                and item not in (None, "")
            ):
                found.append(here)
            found.extend(_secret_keys(item, here))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(_secret_keys(item, f"{where}[{index}]"))
    return found


def check_kit(kit: Kit) -> list[str]:
    """Every problem *kit* has; empty when it is acceptable.

    Checks that each manifest initializes with strict references, that every
    resource ``texts.yaml`` and ``access.yaml`` read has an API connector, that
    mock sources exist and that no credential-shaped key carries a value.
    """
    problems: list[str] = []
    resources: set[str] = set()
    landable: set[str] = set()
    for entry in kit.pack.manifests:
        try:
            manifest = kit.manifest(entry.key)
        except Exception as exc:  # noqa: BLE001 -- any failure is a rejected kit
            problems.append(f"manifest {entry.key!r}: {type(exc).__name__}: {exc}")
            continue
        model = manifest.require_ingestion_model()
        bindings = manifest.require_bindings()
        for resource in model.resources:
            resources.add(resource.name)
            if any(
                isinstance(c, APIConnector)
                for c in bindings.get_connectors_for_resource(resource.name)
            ):
                landable.add(resource.name)
        problems.extend(
            _secret_keys(kit.manifests[entry.key], f"manifest[{entry.key}]")
        )

    for unit in kit.texts.units:
        if unit.resource not in landable:
            problems.append(
                f"text unit {unit.name!r}: resource {unit.resource!r} has no API connector"
            )
    for resource in kit.texts.records:
        if resource not in resources:
            problems.append(f"records: resource {resource!r} is not declared")
    if kit.texts.people is not None and kit.texts.people.resource not in landable:
        problems.append(
            f"people: resource {kit.texts.people.resource!r} has no API connector"
        )
    if kit.access is not None:
        problems.extend(
            f"access: resource {resource!r} has no API connector"
            for resource in sorted(kit.access.resources() - landable)
        )

    for source in kit.pack.sources:
        try:
            if not _inside(kit.root, source.compose_file).is_file():
                problems.append(
                    f"source {source.key!r}: no compose file at {source.compose_file}"
                )
        except KitError as exc:
            problems.append(f"source {source.key!r}: {exc}")

    if kit.pack.connections is not None:
        try:
            presets = _read_yaml(_inside(kit.root, kit.pack.connections))
            problems.extend(_secret_keys(presets, "connections"))
        except (KitError, OSError) as exc:
            problems.append(f"connections: {exc}")
    return problems
