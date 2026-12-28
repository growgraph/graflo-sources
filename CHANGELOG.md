# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.4.0] - 2026-12-28

### Changed

- **Breaking:** needs graflo 2.3.1 (`graflo[bulk]>=2.3.1,<3`).
- **Breaking:** texts are read by graflo: import `read_text`, `read_texts` and `text_hash` from
  `graflo.lake.text` and pass a unit's `TextUnit.text_ref`; `IntegrityError` is its
  `TextIntegrityError`, and `paths.resolve_pointer` is gone.
- The Jira kit finds an issue's reporter and assignee by email, `Agent`'s key, no longer by
  accountId; one whose email is hidden writes no edge.
- **Breaking:** the Jira kit reads permission grants with their projects only: the
  `permission_schemes` resource and its connector are gone, and so are the grants of a scheme no
  project uses.
- The Slack and Jira kits' message and comment rows name their author's `Agent` by its key only. The
  users rows define it; Slack's now gives it `slack_id`.
- The Slack and Jira kits' resources write only the edges their steps state (`infer_edges: false`).
  Resources landed for their text or to drive another request have an empty pipeline.

### Fixed

- The Jira kit recorded a comment's author as the reporter and the assignee of its issue. A graph
  filled by 0.3.0 keeps those edges until it is filled again from empty.
- A Slack message whose author has no visible email writes no keyless `Agent`.
- A watermarked connector that declares `values` or a `parent` resumes from its watermark; the
  watermark is applied to the connector, so every request it makes carries it.

### Added

- Contributor License Agreement (`CLA.md`) with a `cla` check on pull requests (accepting once,
  in any Growgraph repository, covers this one), and pre-commit in CI.
- `Emulator.snapshot()` and `Emulator.restore()`: save the emulator's state and put it back in
  place, on a running server too.
- The Jira kit's `Issue` says whether it is a `subtask`, so a `parent_id` that names an epic is told
  apart.

## [0.3.0] - 2026-12-16

### Changed

- **Breaking:** needs graflo 2.1.1 (`graflo[bulk]>=2.1.1,<3`).
- **Breaking:** the lake is graflo's: `graflo_sources.lake` is gone; import `Lake`, `FileLake`,
  `MemoryLake`, `S3Lake`, `SegmentWriter` and the lake errors from `graflo.lake`.
- **Breaking:** the run index is graflo's lake index (`graflo.lake.index`) with this package's
  columns (`index_manifest()`); `index.manifest.yaml` is gone and a read names its run in
  `isPartOf` only. Indexes written by 0.2 are rebuilt by landing again.
- **Breaking:** the lake is segmented. A run writes a resource's records in segments
  (`lake/<installation>/<kit>/<resource>/<run id>/<hash>.zst`, one zstd frame per record), and a
  record's `lake_key` is an opaque address; lakes written by 0.2 are re-landed.
- **Breaking:** `Lake.put` and `Lake.exists` are replaced by `put_batch(prefix, payloads)`;
  `Lake.get_many` reads each segment once. A frame that fails its checksum raises
  `LakeCorruptionError`.
- **Breaking:** whether a record version is new is answered by the run index (`IndexRun.held`);
  `lander.lake_key()` is gone, and `LandedRecord` no longer carries the record (`read_record`,
  `read_landed`).
- **Breaking:** `SourceRecordRecord` is `TextUnit`, and an upload's sections are `TextUnit`s
  (`SectionRecord` is gone); `written_at` and `author_id` may be `None`.
- **Breaking:** `build_source_records()` takes `run_id`: rendered texts land in segments of the
  resource's `units` folder and are indexed as the run's `render` activity, so an unchanged text
  keeps its address and is not written again.

### Added

- `place_texts()`, `landed_documents()`, `read_landed()` and `episodes.read_texts()`.

## [0.2.0] - 2026-12-15

First release on PyPI.

### Changed

- Depends on `graflo[bulk]` instead of `graflo[all,bulk]`: no database driver is installed.
  `S3Lake` and `--lake s3://…` need the new `s3` extra (`graflo-sources[s3]`).
- **Breaking:** `land()` indexes each run in the lake, as a graflo graph-tables store at
  `runs/<installation>/<kit>` (`graflo_sources.index`), and returns its `run_id`; the CLI's
  `--index` file is gone: `records` takes `--installation` and `--run RUN` or `--all`.
- **Breaking:** a lake implements `tables_root(path)`, where its graph-tables stores live.
- **Breaking:** the Slack and Jira kits list a secondary identity's properties under `properties`,
  not `fields`.
- Requires graflo 1.32.1 or newer: its provenance aspect has `Activity`, and one graph-tables run
  may ingest several resources.

### Added

- The `s3` extra.
- `graflo-sources kits` lists the shipped kits, one JSON line each (`name`, `title`, `description`,
  `version`, `provider`, `units`, `path`); `kit.shipped_kits()` returns them loaded, and
  `Kit.summary()` gives the listed row.
- `--kit` takes a shipped kit's name (`--kit slack`) as well as a kit directory; a directory wins
  over a shipped kit of the same name. `kit.resolve_kit()` does the same in Python.
- Documentation at <https://growgraph.github.io/graflo-sources>.
- `land(..., resume=<run id>)` and `graflo-sources land --resume` finish a run that stopped part
  way, past the connectors it read whole; `land --since last` resumes from the index's marks.
- `graflo-sources runs` lists a kit's indexed runs for an installation.
- **Document kit** (`kits/document/`) and `graflo_sources.upload.land_document`: an uploaded
  Markdown document landed section by section, indexed as one run, its sections cast as
  `SourceRecord`s through the kit's push resource.
- The Slack, Jira and example kits' `SourceRecord` declares `section_index`.

- **Staleness window:** `texts.yaml` may state `staleness` (an ISO 8601 duration, `Kit.staleness`),
  how far the landed access data may lag the provider; the Slack and Jira kits state one day.
- **Document edition date** (`graflo_sources.documents.read_document`): a Markdown document's sections
  without its front-matter, and its front-matter `date` or `edition` as every section's `written_at`
  (ISO 8601 UTC); `None` when it declares none, `DocumentError` when malformed.
- **When a record was written:** the Slack, Jira and example kits' `SourceRecord` declares
  `written_at` and lands it from each record's `written_at`, beside `retrieved_at`.
- **Job titles:** a world person's optional `title` is served as the Slack profile's `title`; the
  Slack kit lands it on `Agent` (with the display name as `label`) and on `SlackAccount` (with
  `real_name`).
- **Emulator pages:** `GET /slack/archives/{channel}` shows a conversation, threads folded, each
  message linking to its permalink; `GET /jira/projects/{key}/issues` lists the project's issues
  the caller reads. Each answers as its API read does for a caller who may not read it.
- **Emulator page layout:** every Slack and Jira page shows a sidebar of the reader's conversations or
  projects and people with initials avatars; Slack messages are grouped by day with replies under
  their parent, a DM is titled by its members and a mention by the person's name; the Jira project
  page shows status and assignee, and the issue page marks a restricted comment and lists the
  issue's fields. Every value comes from the world.
- **Emulator home pages:** `GET /slack/` lists the conversations the signed-in reader opens and
  `GET /jira/` their projects, each linking to its page; `signin` without a `next` page lands there.
- **Kit field semantics**: Jira issue, project and application-role keys are grounded as
  `skos:notation`, and the names of issues (`summary`), projects, groups, roles, security
  levels, Slack channels and user groups as `schema:name`; a Slack user group's handle is a
  notation.
- **Kits** in pack format 1.0 under `kits/<provider>/`, each with a `texts.yaml`; `kits/example/`
  reads the emulator's generic façade.
- **Lander** (`graflo_sources.lander.land`): reads a kit's API connectors through GraFlo's
  `APIDataSource`, resumes from a watermark, returns the new high-water marks, and writes each raw
  record once to a write-once `Lake` (`FileLake`, `MemoryLake`).
- **SourceRecord records** (`graflo_sources.records.build_source_records`): one per text unit, with
  lake address and JSON pointer, content hash, author and role, thread and native `container`
  (provider ids, `""` for no restriction); a unit without its container is skipped, never emitted.
- **Record containers** (`graflo_sources.records.record_containers`): the native container of each
  landed record of a content resource (`Kit.content_resources`), keyed by `(resource, record id)`;
  `None` where it does not resolve.
- **Native record containers**: a `records:` entry in `texts.yaml` may declare a `container`, read
  on the record alone; `record_containers` covers those resources too (`Kit.contained_resources`).
  The Slack kit's conversations and memberships, and the Jira kit's projects, declare theirs.
- **Episodes** (`graflo_sources.episodes.build_episodes`): text read from the lake and checked
  against its hash, with the thread's earlier units of the same container as context.
- **CLI** `graflo-sources check | land | records | episodes`.
- **Emulator** (`emulator` extra, `graflo-sources-emulator`): one world file behind a generic
  façade, a controlled clock, per-token permissions, scopes and expiry, tiered `429`s with rate
  headers, fault knobs, a recording write side, OAuth authorize/token/refresh/revoke, RS256 app JWTs,
  signed webhooks on clock advance; pytest fixtures and a container image.
- **Slack kit** (`kits/slack/`): people as `Agent`s keyed by email, `SlackAccount`s with their role
  flags, conversations of every kind, `memberOf` and `inGroup`, and every message as one
  SourceRecord in its conversation, read channels -> history -> replies through dependent
  connectors.
- **Slack façade** (`/slack`): `conversations.list|info|history|replies|members`, `users.list`,
  `users.conversations`, `usergroups.list|users.list`, `chat.postMessage`, Slack scopes and
  `ok: false` errors, and a message page at each permalink; reads follow Slack's rule for members,
  guests, owners, admins, bots and deactivated accounts.
- `texts.yaml`: `people` (an author's person key, `author_key`), `written_at_format: epoch`,
  `skip_when_same`, and `{path|digits}` in permalinks.
- The lander reads child connectors (`parent`) and never moves a watermark back.
- `texts.yaml`: `format: markdown | html`, rendered to plain text stored in the lake beside the
  record; `split: headings` and `max_chars` make each section its own unit (`<unit id>#<anchor>`,
  named by its heading).
- **Jira kit** (`kits/jira/`) and **Jira façade** (`/jira`): users, projects, JQL issue search,
  comments; descriptions and comments as SourceRecords keyed by issue id, secured and restricted ones
  included, under their project, security level and visibility; Jira's access data (accounts,
  groups, products, project roles and actors, permission grants, security levels and members) as
  graph elements. Issues carry summary, status, priority,
  type, times, project, level and parent; outward links are edges named by link type; a printed
  watermark resumes as given.
- Jira façade: `issue/{key}` (old keys resolve), `changelog`, `applicationrole`, `group/bulk`,
  `group/member`, `role`, `project/{key}/role`, `permissionscheme`, issue security schemes, levels
  and members, `mypermissions` and `permissions/check`; every read follows Jira's browse, security
  level and comment visibility rule, and inactive accounts are refused.
- **S3 lake** (`graflo_sources.lake.S3Lake`): write-once over S3 with conditional puts; the CLI
  takes `--lake s3://BUCKET[/PREFIX]`.
- `graflo-sources land --resource NAME`: land only the named resources; an unknown name is refused.
- `texts.yaml`: `container` on units (paths, fallbacks, `none_without`, `none_when`), `skip_if`,
  and `join`s by record id or by another field, named and conditional; a unit they exclude, or whose
  text fails to render, is skipped with its reason.
- Run stamps: landed records carry `run_at`; `lander.landed_document()` adds it as `seen_at`; kit
  membership edges carry `seen_at` and their containers a `*_seen_at` stamp of the same run.
- `build_source_records()` emits each unit once, as read last.
- `S3Lake`: a `403` read is unknown, not absent; `409` is compared again; `LakeAccessError`.
- Jira kit: an account or author without a visible email writes no `Agent` and no edge to one,
  and is not reported as a keyless document.
- `texts.yaml`: a unit declares its `subject` (vertex type, key paths, label); records carry it,
  and episodes carry it as a `known` entity with role `subject`. The Slack and Jira kits write
  `SourceRecord -postedIn-> Channel` and `SourceRecord -about-> Issue`.

### Changed

- Requires Python 3.12 or newer.
- The emulator ships no world: `load_world(path)`, `create_app(world)` and
  `graflo-sources-emulator --world PATH` take a world file; `--world-name` is removed.
