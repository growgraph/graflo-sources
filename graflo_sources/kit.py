"""A kit on disk: a pack-format directory plus the provider's ``texts.yaml``."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import yaml
from graflo.architecture.contract.bindings import APIConnector
from graflo.architecture.contract.manifest import GraphManifest
from pydantic import BaseModel, ConfigDict, Field

from .texts import TextsConfig, load_texts

PACK_FORMAT = "1.0"
TEXTS_FILE = "texts.yaml"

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
    title: str | None = None
    description: str | None = None


class KitSummary(BaseModel):
    """A kit as ``graflo-sources kits`` lists it.

    Attributes:
        name: Its pack id.
        title: Its ``pack.yaml`` title, if any.
        description: Its ``pack.yaml`` description, if any.
        version: Its pack version.
        provider: The prefix of its unit ids.
        units: The names of its text units, in ``texts.yaml`` order.
        path: The kit directory, absolute: the value for ``--kit``.
    """

    name: str
    title: str | None
    description: str | None
    version: str
    provider: str
    units: list[str]
    path: str


class Kit(BaseModel):
    """A loaded kit.

    Attributes:
        root: The kit directory.
        pack: Its ``pack.yaml``.
        manifests: Raw manifest mappings by pack key.
        texts: Its ``texts.yaml``.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    root: Path
    pack: PackInfo
    manifests: dict[str, dict[str, Any]]
    texts: TextsConfig

    @property
    def name(self) -> str:
        """The kit's name: its pack id."""
        return self.pack.id

    @property
    def provider(self) -> str:
        """The provider prefix of its unit ids."""
        return self.texts.provider

    @property
    def staleness(self) -> timedelta | None:
        """See :attr:`TextsConfig.staleness`."""
        return self.texts.staleness

    @property
    def content_resources(self) -> frozenset[str]:
        """See :attr:`TextsConfig.content_resources`."""
        return self.texts.content_resources

    @property
    def contained_resources(self) -> frozenset[str]:
        """See :attr:`TextsConfig.contained_resources`."""
        return self.texts.contained_resources

    def summary(self) -> KitSummary:
        """The kit as ``graflo-sources kits`` lists it."""
        return KitSummary(
            name=self.name,
            title=self.pack.title,
            description=self.pack.description,
            version=self.pack.version,
            provider=self.provider,
            units=[unit.name for unit in self.texts.units],
            path=str(self.root.resolve()),
        )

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
        pydantic.ValidationError: ``texts.yaml`` does not validate.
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
    return Kit(root=root, pack=pack, manifests=manifests, texts=load_texts(texts_path))


def _shipped_dirs() -> dict[str, Path]:
    """Each shipped kit's directory, by name, sorted.

    A shipped kit is a directory of :func:`kits_root` that holds a ``pack.yaml``.
    """
    return {
        path.name: path
        for path in sorted(kits_root().iterdir())
        if (path / "pack.yaml").is_file()
    }


def shipped_kits() -> list[Kit]:
    """Every kit the package ships, sorted by name.

    Raises:
        KitError: A shipped kit cannot be read.
    """
    return [load_kit(path) for path in _shipped_dirs().values()]


def resolve_kit(value: str | Path) -> Path:
    """The kit directory *value* names: a directory, or else a shipped kit's name.

    An existing directory wins over a shipped kit of the same name; only a bare
    name (no path separator) is looked up among the shipped kits.

    Raises:
        KitError: *value* is neither a directory nor a shipped kit's name.
    """
    path = Path(value)
    if path.is_dir():
        return path
    shipped = _shipped_dirs()
    if path.name == str(value) and str(value) in shipped:
        return shipped[str(value)]
    raise KitError(
        f"{str(value)!r} is neither a kit directory nor a shipped kit "
        f"({', '.join(shipped)})"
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


def _unconnected(bindings: Any) -> list[str]:
    """API connectors with no connection: none of their own, nor through a parent."""
    by_name = {
        c.name: c for c in bindings.connectors if isinstance(c, APIConnector) and c.name
    }
    problems: list[str] = []
    for connector in by_name.values():
        current: APIConnector | None = connector
        seen: set[str] = set()
        while (
            current is not None
            and bindings.get_conn_proxy_for_connector(current) is None
        ):
            if current.parent is None or current.parent.connector in seen:
                current = None
                break
            seen.add(current.parent.connector)
            current = by_name.get(current.parent.connector)
        if current is None:
            problems.append(
                f"API connector {connector.name!r} has no connector_connection"
            )
    return problems


def check_kit(kit: Kit) -> list[str]:
    """Every problem *kit* has; empty when it is acceptable.

    Checks that each manifest initializes with strict references, that every
    API connector has a ``connector_connection`` (a child may take its
    parent's), that every resource ``texts.yaml`` reads has an API connector, that mock sources exist and that no credential-shaped key
    carries a value.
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
        problems.extend(
            f"manifest {entry.key!r}: {problem}" for problem in _unconnected(bindings)
        )

    for unit in kit.texts.units:
        if unit.resource not in landable:
            problems.append(
                f"text unit {unit.name!r}: resource {unit.resource!r} has no API connector"
            )
    for unit in kit.texts.units:
        for join in unit.join:
            if join.resource not in landable:
                problems.append(
                    f"text unit {unit.name!r}: join resource {join.resource!r} "
                    "has no API connector"
                )
    for resource in kit.texts.records:
        if resource not in resources:
            problems.append(f"records: resource {resource!r} is not declared")
    if kit.texts.people is not None and kit.texts.people.resource not in landable:
        problems.append(
            f"people: resource {kit.texts.people.resource!r} has no API connector"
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
