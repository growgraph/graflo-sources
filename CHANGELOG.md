# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Kits** in pack format 1.0 under `kits/<provider>/`, each with a `texts.yaml`; `kits/example/`
  reads the emulator's generic façade.
- **Lander** (`graflo_sources.lander.land`): reads a kit's API connectors through GraFlo's
  `APIDataSource`, resumes from a watermark, returns the new high-water marks, and writes each raw
  record once to a write-once `Lake` (`FileLake`, `MemoryLake`).
- **SourceRecord records** (`graflo_sources.records.build_source_records`): one per text unit, with
  lake address and JSON pointer, content hash, author and role, thread and access-zone key; units
  without a zone are skipped, never emitted.
- **Episodes** (`graflo_sources.episodes.build_episodes`): text read from the lake and checked
  against its hash, with the thread's earlier units of the same zone as context.
- **CLI** `graflo-sources check | land | records | episodes`.
- **Emulator** (`emulator` extra, `graflo-sources-emulator`): one fixture world behind a generic
  façade, a controlled clock, per-token permissions, scopes and expiry, tiered `429`s with rate
  headers, fault knobs, a recording write side, OAuth authorize/token/refresh/revoke, RS256 app JWTs,
  signed webhooks on clock advance; pytest fixtures and a container image.
- **Slack kit** (`kits/slack/`): people as `Agent`s keyed by email, channels, and every message as
  one SourceRecord, read channels -> history -> replies through dependent connectors; `access.yaml`
  compiles channel membership.
- **Slack façade** (`/slack`): `conversations.list|history|replies|members`, `users.list`,
  `chat.postMessage`, Slack scopes and `ok: false` errors, and a message page at each permalink;
  the `support` world (`--world-name support`).
- **Access snapshots** (`graflo_sources.access.build_snapshot`, `land --authz`): accounts, groups,
  base zones, `member`, `opens`, and principals with `holds` when mapped.
- `texts.yaml`: `people` (an author's person key, `author_key`), `written_at_format: epoch`,
  `skip_when_same`, and `{path|digits}` in permalinks.
- The lander reads child connectors (`parent`) and never moves a watermark back.
