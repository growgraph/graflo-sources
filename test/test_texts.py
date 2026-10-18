from __future__ import annotations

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
    "access_zone": [{"kind": "channel", "field": "container"}],
}


def test_a_minimal_file_validates() -> None:
    texts = TextsConfig.model_validate({"provider": "example", "units": [UNIT]})
    assert texts.units[0].media_type == "text/plain"
    assert texts.record_spec("anything").id == ["id"]


def test_duplicate_unit_names_are_refused() -> None:
    with pytest.raises(ValidationError, match="duplicate"):
        TextsConfig.model_validate({"provider": "example", "units": [UNIT, UNIT]})


@pytest.mark.parametrize("provider", ["Example", "1x", "a b", ""])
def test_a_provider_prefix_is_a_lowercase_slug(provider: str) -> None:
    with pytest.raises(ValidationError):
        TextsConfig.model_validate({"provider": provider})


def test_unknown_keys_are_refused() -> None:
    with pytest.raises(ValidationError):
        TextsConfig.model_validate(
            {"provider": "example", "units": [{**UNIT, "scope": "x"}]}
        )


def test_a_unit_needs_a_zone() -> None:
    with pytest.raises(ValidationError):
        TextsConfig.model_validate(
            {"provider": "example", "units": [{**UNIT, "access_zone": []}]}
        )


def test_a_zone_kind_cannot_carry_the_key_separator() -> None:
    bad = {**UNIT, "access_zone": [{"kind": "a|b", "field": "c"}]}
    with pytest.raises(ValidationError):
        TextsConfig.model_validate({"provider": "example", "units": [bad]})


def test_only_plain_text_is_accepted_for_now() -> None:
    with pytest.raises(ValidationError):
        TextsConfig.model_validate(
            {"provider": "example", "units": [{**UNIT, "format": "html"}]}
        )
