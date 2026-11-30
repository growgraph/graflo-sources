from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError

from graflo_sources.texts import TextsConfig

UNIT = {
    "name": "message",
    "resource": "messages",
    "text": "text",
    "unit_id": ["id"],
    "written_at": "at",
    "author": "author",
    "container": {"channel_id": "container"},
}


def test_a_minimal_file_validates() -> None:
    texts = TextsConfig.model_validate({"provider": "example", "units": [UNIT]})
    assert texts.units[0].media_type == "text/plain"
    assert texts.record_spec("anything").id == ["id"]


def test_duplicate_unit_names_are_refused() -> None:
    with pytest.raises(ValidationError, match="duplicate"):
        TextsConfig.model_validate({"provider": "example", "units": [UNIT, UNIT]})


def test_a_staleness_window_is_a_positive_iso_duration() -> None:
    texts = TextsConfig.model_validate({"provider": "example", "staleness": "PT6H"})
    assert texts.staleness == timedelta(hours=6)
    assert TextsConfig.model_validate({"provider": "example"}).staleness is None
    for bad in ("PT0S", "-PT1H", "soon"):
        with pytest.raises(ValidationError):
            TextsConfig.model_validate({"provider": "example", "staleness": bad})


@pytest.mark.parametrize("provider", ["Example", "1x", "a b", ""])
def test_a_provider_prefix_is_a_lowercase_slug(provider: str) -> None:
    with pytest.raises(ValidationError):
        TextsConfig.model_validate({"provider": provider})


def test_unknown_keys_are_refused() -> None:
    with pytest.raises(ValidationError):
        TextsConfig.model_validate(
            {"provider": "example", "units": [{**UNIT, "scope": "x"}]}
        )


@pytest.mark.parametrize(
    "container",
    [None, {}, {"Channel": "c"}, {"channel_id": ""}, {"channel_id": {"path": []}}],
)
def test_a_unit_needs_a_container_of_snake_case_names_and_paths(
    container: dict | None,
) -> None:
    unit = {k: v for k, v in UNIT.items() if k != "container"}
    if container is not None:
        unit["container"] = container
    with pytest.raises(ValidationError):
        TextsConfig.model_validate({"provider": "example", "units": [unit]})


def test_a_container_path_is_a_path_a_list_or_one_with_none_without() -> None:
    unit = {
        **UNIT,
        "container": {
            "project_id": "project.id",
            "level_id": {"path": "security.id", "none_without": "security"},
            "visibility_id": ["role.id", "visibility.identifier"],
        },
    }
    (spec,) = TextsConfig.model_validate({"provider": "example", "units": [unit]}).units
    assert {k: (v.paths, v.none_without) for k, v in spec.container.items()} == {
        "project_id": (["project.id"], None),
        "level_id": (["security.id"], "security"),
        "visibility_id": (["role.id", "visibility.identifier"], None),
    }


def test_join_names_are_unique() -> None:
    join = {"name": "a", "resource": "r", "by": "x"}
    with pytest.raises(ValidationError, match="join names"):
        TextsConfig.model_validate(
            {"provider": "example", "units": [{**UNIT, "join": [join, join]}]}
        )


@pytest.mark.parametrize(
    "extra",
    [{"format": "rtf"}, {"split": "paragraphs"}, {"max_chars": 0}],
)
def test_unknown_formats_and_splits_are_refused(extra: dict) -> None:
    with pytest.raises(ValidationError):
        TextsConfig.model_validate(
            {"provider": "example", "units": [{**UNIT, **extra}]}
        )


def test_html_and_markdown_units_are_rendered_and_point_at_plain_text() -> None:
    texts = TextsConfig.model_validate(
        {
            "provider": "example",
            "units": [
                {**UNIT, "name": "plain"},
                {**UNIT, "name": "html", "format": "html"},
                {**UNIT, "name": "split", "split": "headings", "max_chars": 500},
            ],
        }
    )
    plain, html, split = texts.units
    assert not plain.rendered and not plain.sectioned
    assert html.rendered and not html.sectioned
    assert split.rendered and split.sectioned
    assert {u.media_type for u in texts.units} == {"text/plain"}


def test_a_unit_declares_its_subject_by_type_key_paths_and_label() -> None:
    subject = {"type": "Issue", "key": {"issue_id": "id"}, "label": "key"}
    (spec,) = TextsConfig.model_validate(
        {"provider": "example", "units": [{**UNIT, "subject": subject}]}
    ).units
    assert spec.subject is not None
    assert (spec.subject.type, spec.subject.key, spec.subject.label) == (
        "Issue",
        {"issue_id": "id"},
        "key",
    )
    (bare,) = TextsConfig.model_validate({"provider": "example", "units": [UNIT]}).units
    assert bare.subject is None


@pytest.mark.parametrize(
    "subject",
    [
        {"type": "", "key": {"issue_id": "id"}},
        {"type": "Issue", "key": {}},
        {"type": "Issue"},
        {"type": "Issue", "key": {"issue_id": ""}},
        {"type": "Issue", "key": {"": "id"}},
        {"type": "Issue", "key": {"issue_id": "id"}, "role": "subject"},
    ],
)
def test_a_subject_needs_a_type_and_a_non_empty_key(subject: dict) -> None:
    with pytest.raises(ValidationError):
        TextsConfig.model_validate(
            {"provider": "example", "units": [{**UNIT, "subject": subject}]}
        )
