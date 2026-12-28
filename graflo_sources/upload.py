"""An uploaded document: landed once, cut into sections, indexed as a run.

The file lands in a segment of the upload's run
(:func:`~graflo_sources.lander.segment_prefix`) unless the index already holds
its version; each section's text is placed as a rendered text
(:func:`~graflo_sources.records.place_texts`), so an unchanged section keeps its
address. The upload is a run in the index of
installation ``upload`` and kit ``document`` (:mod:`graflo_sources.index`): one
read by connector ``upload``, the file as its landed record. Each section is a
:class:`~graflo_sources.records.TextUnit` of unit ``section``, keyed
``doc:<name>#<anchor>`` and contained in ``{document: <name>}``, which the
document kit's ``source_records`` push resource lands as a ``SourceRecord``,
and an :class:`~graflo_sources.episodes.Episode`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime

from graflo.lake import Lake
from graflo.lake.text import text_hash
from pydantic import BaseModel, ConfigDict

from .documents import read_document
from .episodes import Episode, build_episodes
from .index import index_config, list_runs, make_run_id, open_run
from .kit import kits_root, load_kit
from .lander import LandedRecord, segment_prefix
from .records import TextUnit, place_texts

#: The installation, kit and connector an upload is indexed under.
UPLOAD_INSTALLATION = "upload"
DOCUMENT_KIT = "document"
UPLOAD_CONNECTOR = "upload"
#: The resource the file is landed as, and the unit its sections are.
DOCUMENT_RESOURCE = "document"
SECTION_UNIT = "section"
#: The provider prefix of a section's id.
DOCUMENT_PROVIDER = "doc"
MEDIA_TYPE = "text/plain"


class DocumentLanding(BaseModel):
    """What one upload landed.

    Attributes:
        run_id: The upload's run in the index.
        new: Whether the lake did not hold this file yet.
        records: One text unit per section, in order.
        episodes: One per section, in order, read back from the lake.
    """

    model_config = ConfigDict(extra="forbid")

    run_id: str
    new: bool
    records: list[TextUnit]
    episodes: list[Episode]


def _kit_version() -> str:
    return load_kit(kits_root() / DOCUMENT_KIT).pack.version


def section_id(name: str, anchor: str) -> str:
    """The id of section *anchor* of document *name*."""
    return f"{DOCUMENT_PROVIDER}:{name}#{anchor}"


def land_document(
    lake: Lake,
    name: str,
    text: str,
    *,
    max_chars: int | None = None,
    clock: Callable[[], datetime] | None = None,
) -> DocumentLanding:
    """Land document *name* and its sections, and index the upload as a run.

    Args:
        lake: Where the file and the sections' texts land.
        name: The document's name; one upload under the same name is a revision.
        text: The document, Markdown with optional front-matter
            (:func:`graflo_sources.documents.read_document`).
        max_chars: Cut a longer section between blocks.
        clock: The upload's time; UTC now by default.

    Raises:
        DocumentError: The front-matter is malformed.
        LakeConflictError: A segment's key holds other bytes.
    """
    now = clock or (lambda: datetime.now(UTC))
    run_at = now()
    doc = read_document(text, max_chars=max_chars)
    raw = text.encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    config = index_config(lake, UPLOAD_INSTALLATION, DOCUMENT_KIT)
    taken = (run.run_id for run in list_runs(config))
    run_id = make_run_id(UPLOAD_INSTALLATION, DOCUMENT_KIT, run_at, taken)
    with open_run(config, run_id) as index:
        held = index.held(DOCUMENT_KIT, DOCUMENT_RESOURCE, name)
        if held is not None and held[0] == digest:
            new, key = False, held[1]
        else:
            new = True
            prefix = segment_prefix(
                UPLOAD_INSTALLATION, DOCUMENT_KIT, DOCUMENT_RESOURCE, run_id
            )
            (key,) = lake.put_batch(prefix, [raw])
        landed = LandedRecord(
            installation=UPLOAD_INSTALLATION,
            kit=DOCUMENT_KIT,
            resource=DOCUMENT_RESOURCE,
            connector=UPLOAD_CONNECTOR,
            record_id=name,
            lake_key=key,
            record_hash=digest,
            retrieved_at=run_at,
            run_at=run_at,
            written=new,
        )
        index.begin(run_at, kit_version=_kit_version(), manifest_key=DOCUMENT_KIT)
        index.read(
            UPLOAD_CONNECTOR,
            [landed],
            started_at=run_at,
            ended_at=run_at,
            since=None,
            high_water=None,
        )
        pending = [
            (
                TextUnit(
                    source_record_id=section_id(name, section.anchor),
                    source_uri=None,
                    lake_key="",
                    lake_pointer="",
                    media_type=MEDIA_TYPE,
                    content_hash=text_hash(section.text),
                    retrieved_at=run_at,
                    written_at=doc.written_at,
                    author_id=None,
                    thread_id=name,
                    container={DOCUMENT_KIT: name},
                    section_index=section.index,
                    unit=SECTION_UNIT,
                    resource=DOCUMENT_RESOURCE,
                ),
                section.text,
            )
            for section in doc.sections
        ]
        records = place_texts(
            index,
            lake,
            UPLOAD_INSTALLATION,
            DOCUMENT_KIT,
            pending,
            clock=lambda: run_at,
        )
        index.end(run_at)
    return DocumentLanding(
        run_id=run_id,
        new=new,
        records=records,
        episodes=build_episodes(records, lake),
    )
