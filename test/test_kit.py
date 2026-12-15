from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from graflo.architecture.evolution.aspects.provenance.vocabulary import (
    attributed_to_edge,
    source_record_vertex,
)

from graflo_sources.kit import KitError, check_kit, kits_root, load_kit, resolve_kit

from .conftest import KITS


@pytest.fixture
def kit_copy(tmp_path: Path) -> Path:
    target = tmp_path / "example"
    shutil.copytree(KITS / "example", target)
    return target


def _edit_yaml(path: Path, edit) -> None:
    data = yaml.safe_load(path.read_text())
    edit(data)
    path.write_text(yaml.safe_dump(data))


def test_every_kit_in_the_repository_checks_clean() -> None:
    kits = [p for p in KITS.iterdir() if (p / "pack.yaml").is_file()]
    assert kits
    for root in kits:
        assert check_kit(load_kit(root)) == [], root.name


@pytest.mark.parametrize("name", ["example", "slack"])
def test_the_source_record_carries_the_provenance_aspect_fields(name: str) -> None:
    schema = load_kit(KITS / name).manifest().require_schema()
    vertices = {v.name: v for v in schema.core_schema.vertex_config.vertices}
    core = source_record_vertex()
    kit_vertex = vertices[core.name]
    assert set(core.identity) == set(kit_vertex.identity)
    assert {f.name for f in core.properties} <= {f.name for f in kit_vertex.properties}
    edge = attributed_to_edge()
    edges = {
        (e.source, e.target, e.relation): e
        for e in schema.core_schema.edge_config.edges
    }
    kit_edge = edges[(edge.source, edge.target, edge.relation)]
    assert {f.name for f in kit_edge.properties} >= {"role"}


@pytest.mark.parametrize("name", ["slack", "jira"])
def test_the_access_kits_state_a_staleness_window(name: str) -> None:
    assert load_kit(KITS / name).staleness == timedelta(days=1)


def test_a_missing_descriptor_is_a_kit_error(tmp_path: Path) -> None:
    with pytest.raises(KitError, match="pack.yaml"):
        load_kit(tmp_path)


def test_another_pack_format_is_refused(kit_copy: Path) -> None:
    _edit_yaml(kit_copy / "pack.yaml", lambda d: d.update(pack_format="2.0"))
    with pytest.raises(KitError, match="pack_format"):
        load_kit(kit_copy)


def test_a_missing_texts_file_is_a_kit_error(kit_copy: Path) -> None:
    (kit_copy / "texts.yaml").unlink()
    with pytest.raises(KitError, match="texts.yaml"):
        load_kit(kit_copy)


def test_a_manifest_path_cannot_leave_the_kit(kit_copy: Path) -> None:
    def escape(d: dict) -> None:
        d["manifests"][0]["path"] = "../../outside.yaml"

    _edit_yaml(kit_copy / "pack.yaml", escape)
    with pytest.raises(KitError, match="escapes"):
        load_kit(kit_copy)


def test_a_text_unit_on_a_resource_without_api_connector_is_reported(
    kit_copy: Path,
) -> None:
    def retarget(d: dict) -> None:
        d["units"][0]["resource"] = "source_records"

    _edit_yaml(kit_copy / "texts.yaml", retarget)
    problems = check_kit(load_kit(kit_copy))
    assert any("has no API connector" in p for p in problems)


def test_a_manifest_naming_an_undeclared_vertex_is_reported(kit_copy: Path) -> None:
    path = kit_copy / "manifests" / "example.manifest.yaml"
    _edit_yaml(
        path,
        lambda d: d["ingestion_model"]["resources"][0]["pipeline"].append(
            {"vertex": "Ghost"}
        ),
    )
    problems = check_kit(load_kit(kit_copy))
    assert any(p.startswith("manifest 'example'") for p in problems)


def test_a_credential_in_the_presets_is_reported(kit_copy: Path) -> None:
    path = kit_copy / "connections" / "presets.yaml"
    _edit_yaml(path, lambda d: d["sources"][0]["defaults"].update(token="abc"))
    problems = check_kit(load_kit(kit_copy))
    assert any("token" in p for p in problems)


def test_a_missing_compose_file_is_reported(kit_copy: Path) -> None:
    (kit_copy / "sources" / "emulator" / "docker-compose.yaml").unlink()
    problems = check_kit(load_kit(kit_copy))
    assert any("no compose file" in p for p in problems)


def test_kits_root_finds_the_shipped_kits() -> None:
    assert (kits_root() / "example" / "pack.yaml").is_file()


def test_people_on_a_resource_without_api_connector_are_reported(
    tmp_path: Path,
) -> None:
    root = tmp_path / "slack"
    shutil.copytree(KITS / "slack", root)
    _edit_yaml(root / "texts.yaml", lambda d: d["people"].update(resource="ghosts"))
    problems = check_kit(load_kit(root))
    assert "people: resource 'ghosts' has no API connector" in problems


def test_an_api_connector_without_a_connection_is_reported(tmp_path: Path) -> None:
    root = tmp_path / "jira"
    shutil.copytree(KITS / "jira", root)
    manifest = root / "manifests" / "jira.manifest.yaml"

    def drop(names: set[str]):
        def edit(data: dict) -> None:
            bindings = data["bindings"]
            bindings["connector_connection"] = [
                c
                for c in bindings["connector_connection"]
                if c["connector"] not in names
            ]

        return edit

    # a child without its own connection takes its parent's
    _edit_yaml(manifest, drop({"jira_comments", "jira_role_actors"}))
    assert check_kit(load_kit(root)) == []
    # a parent without one leaves it and its children unconnected
    _edit_yaml(manifest, drop({"jira_issues"}))
    assert check_kit(load_kit(root)) == [
        "manifest 'jira': API connector 'jira_issues' has no connector_connection",
        "manifest 'jira': API connector 'jira_comments' has no connector_connection",
    ]


def test_a_join_on_a_resource_without_api_connector_is_reported(tmp_path: Path) -> None:
    root = tmp_path / "jira"
    shutil.copytree(KITS / "jira", root)

    def edit(data: dict) -> None:
        data["units"][1]["join"][1]["resource"] = "tickets"

    _edit_yaml(root / "texts.yaml", edit)
    assert check_kit(load_kit(root)) == [
        "text unit 'comment': join resource 'tickets' has no API connector"
    ]


def test_a_shipped_kit_name_resolves_to_its_packaged_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert resolve_kit("slack") == kits_root() / "slack"


def test_a_directory_wins_over_a_shipped_kit_of_the_same_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "slack").mkdir()
    assert resolve_kit("slack") == Path("slack")


def test_an_unknown_kit_name_is_refused_with_the_shipped_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(KitError, match="document, example, jira, slack"):
        resolve_kit("teams")


def test_only_a_bare_name_is_looked_up_among_the_shipped_kits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(KitError):
        resolve_kit("nowhere/slack")
