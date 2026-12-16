# Documents

How do I land an uploaded Markdown document section by section?

## Reading a document

`read_document(text, max_chars=...)` (`graflo_sources.documents`) cuts a Markdown
document into sections as [`split: headings`](../guides/texts.md#formats-and-sections)
does, and returns its edition date as `written_at`, for every section record and
as each episode's `reference_time`.

The date comes from YAML front-matter (first line `---`, closed by `---` or
`...`), key `date` or `edition`, never both:

- an ISO 8601 date: the start of that day, UTC;
- or a datetime with a UTC offset, written as `YYYY-MM-DDTHH:MM:SS.ffffffZ`.

Without it, `written_at` is `None` (unknown). The front-matter is never part of a
section; a malformed one, or a date that does not parse, raises `DocumentError`.

```markdown title="returns.md: an edition date in the front-matter"
---
edition: 2026-03-02
---

# Returns

Parcels come back through the depot that sent them.
```

## Landing a document

`land_document(lake, name, text, max_chars=...)` (`graflo_sources.upload`) lands
an uploaded document:

- the file in a segment of its run, unless the index already holds that version;
- each section's text as a rendered text, which keeps its address while unchanged;
- one run in the index of installation `upload`, kit `document`.

It returns the run id, whether the file was new, one `TextUnit` per section and
the sections' episodes.

The document kit (`kits/document/`) has no API connector. Compose it into a
manifest, and its push resource `source_records` casts the section records as
`SourceRecord`s.
