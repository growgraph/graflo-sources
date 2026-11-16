"""A document's front-matter edition date, and its sections without the front-matter."""

from __future__ import annotations

import pytest

from graflo_sources.documents import (
    DocumentError,
    edition_date,
    front_matter,
    read_document,
)

BODY = """\
# SD-150

Fault E-31 is an isolation fault.

## Fault E-31 isolation fault

Check the insulation monitor.
"""


def _with(front: str) -> str:
    return f"---\n{front}\n---\n{BODY}"


def test_every_section_takes_the_edition_date_as_written_at() -> None:
    doc = read_document(_with("title: Service manual\nedition: 2026-10-12"))

    assert doc.written_at == "2026-10-12T00:00:00.000000Z"
    assert [(s.anchor, s.index) for s in doc.sections] == [
        ("sd-150", 0),
        ("fault-e-31-isolation-fault", 1),
    ]


def test_front_matter_never_reaches_a_section() -> None:
    doc = read_document(_with("title: Service manual\ndate: 2026-10-12"))

    assert doc.sections == read_document(BODY).sections
    assert not any("Service manual" in s.text or "2026" in s.text for s in doc.sections)


def test_a_document_without_front_matter_has_no_written_at() -> None:
    doc = read_document(BODY)

    assert doc.written_at is None
    assert len(doc.sections) == 2


def test_front_matter_without_a_date_key_leaves_written_at_unknown() -> None:
    assert read_document(_with("title: Service manual")).written_at is None
    assert read_document(_with("")).written_at is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-10-12", "2026-10-12T00:00:00.000000Z"),
        ("'2026-10-12'", "2026-10-12T00:00:00.000000Z"),
        ("2026-10-12T09:30:00Z", "2026-10-12T09:30:00.000000Z"),
        ("2026-10-12T09:30:00+02:00", "2026-10-12T07:30:00.000000Z"),
        ("'2026-10-12T09:30:00.250+02:00'", "2026-10-12T07:30:00.250000Z"),
    ],
)
def test_a_date_or_datetime_is_written_in_utc(value: str, expected: str) -> None:
    assert edition_date(front_matter(_with(f"date: {value}"))[0]) == expected


@pytest.mark.parametrize(
    ("front", "message"),
    [
        ("date: 12/10/2026", "not an ISO 8601"),
        ("date: 2026-13-45", "not valid YAML"),
        ("edition: next week", "not an ISO 8601"),
        ("edition:", "not an ISO 8601"),
        ("date: 2026-10-12T09:30:00", "without a UTC offset"),
        ("date: 2026-10-12\nedition: 2026-10-12", "both 'date' and 'edition'"),
        ("- date\n- edition", "must be a YAML mapping"),
        ("date: [2026", "not valid YAML"),
    ],
)
def test_a_malformed_front_matter_or_date_is_refused(front: str, message: str) -> None:
    with pytest.raises(DocumentError, match=message):
        read_document(_with(front))


def test_an_unclosed_opening_rule_is_no_front_matter() -> None:
    text = "---\n\n# Notes\n\nNo front-matter here.\n"

    assert front_matter(text) == ({}, text)
    assert read_document(text).written_at is None


def test_front_matter_closes_on_dots_and_tolerates_crlf_and_a_bom() -> None:
    text = "\ufeff---\r\nedition: 2026-10-12\r\n...\r\n# SD-150\r\n\r\nText.\r\n"

    doc = read_document(text)

    assert doc.written_at == "2026-10-12T00:00:00.000000Z"
    assert [s.text for s in doc.sections] == ["SD-150\n\nText."]
