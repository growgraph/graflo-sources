"""An uploaded document: landed once, cut into sections, indexed as a run.

The file and each section's text land in the lake::

    lake/upload/document/<name>/<file hash>.md
    lake/upload/document/<name>/<anchor>/<section hash>.txt

The upload is a run in the index of installation ``upload`` and kit
``document`` (:mod:`graflo_sources.index`): one read by connector ``upload``,
the file as its landed record. Each section is a :class:`SectionRecord`, which
the document kit's ``source_records`` push resource lands as a ``SourceRecord``
keyed ``doc:<name>#<anchor>``, and an :class:`~graflo_sources.episodes.Episode`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field

from .documents import read_document
from .episodes import Episode
from .index import index_config, list_runs, make_run_id, open_run
from .kit import kits_root, load_kit
from .lake import Lake
from .lander import LAKE_PREFIX, LandedRecord, key_part
from .records import text_hash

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


class SectionRecord(BaseModel):
    """One section, as the document kit's ``source_records`` push resource takes it.

    Attributes:
        source_record_id: ``doc:<name>#<anchor>``.
        media_type: Of the section's text.
        content_hash: ``sha256:<hex>`` of the text, UTF-8.
        retrieved_at: When the document was uploaded.
        written_at: The document's edition date, ISO 8601 UTC; ``None`` when it
            declares none.
        lake_key: Where the section's text is.
        lake_pointer: ``""``: the object is the text.
        thread_id: The document's name.
        section_index: The section's place in the document.
    """

    model_config = ConfigDict(extra="forbid")

    source_record_id: str
    media_type: str = MEDIA_TYPE
    content_hash: str
    retrieved_at: datetime
    written_at: str | None
    lake_key: str
    lake_pointer: str = ""
    thread_id: str
    section_index: int = Field(ge=0)


class DocumentLanding(BaseModel):
    """What one upload landed.

    Attributes:
        run_id: The upload's run in the index.
        new: Whether the lake did not hold this file yet.
        records: One per section, in order.
        episodes: One per section, in order.
    """

    model_config = ConfigDict(extra="forbid")

    run_id: str
    new: bool
    records: list[SectionRecord]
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
        LakeConflictError: A key already holds different bytes.
    """
    now = clock or (lambda: datetime.now(UTC))
    run_at = now()
    doc = read_document(text, max_chars=max_chars)
    root = "/".join([LAKE_PREFIX, UPLOAD_INSTALLATION, DOCUMENT_KIT, key_part(name)])
    raw = text.encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    key = f"{root}/{digest}.md"
    new = not lake.exists(key)
    lake.put(key, raw)
    records: list[SectionRecord] = []
    episodes: list[Episode] = []
    for section in doc.sections:
        data = section.text.encode("utf-8")
        address = lake.put(
            f"{root}/{key_part(section.anchor)}/{hashlib.sha256(data).hexdigest()}.txt",
            data,
        )
        source_id = section_id(name, section.anchor)
        records.append(
            SectionRecord(
                source_record_id=source_id,
                content_hash=text_hash(section.text),
                retrieved_at=run_at,
                written_at=doc.written_at,
                lake_key=address,
                thread_id=name,
                section_index=section.index,
            )
        )
        episodes.append(
            Episode(
                text=section.text,
                source_id=source_id,
                reference_time=doc.written_at,
                metadata={
                    "thread_id": name,
                    "unit": SECTION_UNIT,
                    f"container.{DOCUMENT_KIT}": name,
                },
            )
        )
    config = index_config(lake, UPLOAD_INSTALLATION, DOCUMENT_KIT)
    taken = (run.run_id for run in list_runs(config))
    run_id = make_run_id(UPLOAD_INSTALLATION, DOCUMENT_KIT, run_at, taken)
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
    with open_run(config, run_id) as index:
        index.begin(run_at, kit_version=_kit_version(), manifest_key=DOCUMENT_KIT)
        index.read(
            UPLOAD_CONNECTOR,
            [landed],
            started_at=run_at,
            ended_at=run_at,
            since=None,
            high_water=None,
        )
        index.end(run_at)
    return DocumentLanding(run_id=run_id, new=new, records=records, episodes=episodes)
