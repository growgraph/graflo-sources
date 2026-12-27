# The pipeline

What do land, index, records and episodes write, and how does a run resume?

## 1. Land

`land()` (`graflo_sources.lander`) runs a kit manifest's `APIConnector`s through
GraFlo's `APIDataSource` (paging, retries, `ok: false` bodies, watermark, one
request per parent record) and writes each record version once to the lake, as
canonical JSON, in segments:

```text title="Where a run's records live"
lake/<installation>/<kit>/<resource>/<run id>/<segment hash>.zst
```

A segment holds up to 1000 records or 8 MiB, one zstd frame per record, and is
named by the hash of its bytes. A record's address, `lake_key`, is the segment key
and `#<offset>+<length>`. Treat it as opaque: keep it, read it back with
`Lake.get`, or with `Lake.get_many`, which reads each segment once.

Whether a version is new is answered by the run index: an unchanged record writes
nothing and keeps its address; an edited one lands in this run's segment, and its
earlier version stays where it was. The result carries each connector's new high-water mark, never older
than the `since` it resumed from; pass it back as `since` on the next run. A
child connector's watermark applies to its own requests: its parent is read
whole.

Every landed record carries its run's start time, `run_at`, in the index (not in
the lake). `landed_document(lake, landed)` is the record as a kit manifest casts
it, plus `seen_at`, that time as ISO 8601 UTC.

## 2. Index

Each run is cast, as it goes, into GraFlo's lake index (`graflo.lake.index`) at
`runs/<installation>/<kit>` beside the records (`graflo_sources.index`;
`Lake.tables_root` says where a lake keeps it). It uses the provenance aspect's
types, with this package's columns added (`index_manifest()`):

| Element | Holds |
|---|---|
| `Activity` of kind `land` | One per run |
| `Activity` of kind `read` | One per connector, `isPartOf` the run, with the watermark it resumed from and the one it reached |
| `Activity` of kind `render` | The rendering of the run's text units (§3), `isPartOf` the run |
| `SourceRecord` | One per landed record, keyed `<kit>:<resource>:<record id>`, with its current version's lake key and hash; one per rendered text, keyed `<kit>:<resource>/units:<unit id>` |
| `wasGeneratedBy` | The read or render that wrote that version |

Reading a record unchanged moves only its `retrieved_at`. The run commits a
version when it starts, one per connector read whole and one when it ends, and
holds the store meanwhile.

- `land(..., resume=<run id>)` finishes a run that stopped part way: connectors
  it read whole are not read again, and their records come from the index.
- `since_last()` gives each connector's newest whole read's mark.
- `landed_records()` gives the record versions some runs wrote, or every current one;
  `read_records()` the records one read read. Neither lists rendered texts.

## 3. Records

`build_source_records(landed, texts, lake, run_id=...)` (`graflo_sources.records`)
reads the landed records of one installation and kit back from the lake and emits
one source record per text unit declared in [`texts.yaml`](texts.md). The texts
it renders are placed as part of run `run_id`:

| Field | Holds |
|---|---|
| `source_record_id` | The unit id |
| `source_uri` | The provider permalink |
| `lake_key`, `lake_pointer` | Where the text is in the lake |
| `media_type`, `content_hash` | What that text is, and its hash |
| `retrieved_at`, `written_at` | When it was read, and when it was written |
| `author_id`, `author_key`, `role` | Who wrote it |
| `thread_id` | The thread it belongs to |
| `container` | Its native access container: name → the provider's immutable id, `""` where the provider states no restriction |
| `subject` | The vertex it is about: `vertex_type`, `key` (identity field → value) and `label`; `None` when the kit declares none or a key path does not resolve |

The kit manifest lands them through its `source_records` push connector as
`SourceRecord` and `wasAttributedTo`. A manifest reaches the subject as
`subject.key.<field>`; a record without one writes no edge to it. A unit whose
required id does not resolve is skipped and reported, never emitted.

`record_containers()` gives each landed record its container:

- a record of a content resource (one with a whole-record unit,
  `Kit.content_resources`) gets its unit's container;
- a record of a resource whose record spec declares a `container` gets that one,
  read on the record alone (`Kit.contained_resources`);
- otherwise, or where it does not resolve, `None`.

## 4. Episodes

`build_episodes()` (`graflo_sources.episodes`) reads each text from the lake,
checks it against `content_hash` (`graflo.lake.text`), and attaches up to `context_window` earlier
units of the same thread and the same container. An episode is
`text, source_id, reference_time, metadata, context, known`:

- the container is in `metadata` as `container.<name>` keys, so every value
  stays a scalar;
- `known` lists the entities the text is known to concern (`vertex_type`, `key`,
  `role`, `label`; at most 8, no two with the same type and key): the record's
  subject, with role `subject`.

## Access data

Kits ingest each provider's access data as it states it (accounts,
memberships, roles, grants, security levels) as graph elements of their
manifests. They compute no access decision.

**Run stamps.** Writes only upsert, so a membership a later run no longer lands
would linger. Each membership-bearing edge carries `seen_at`, its run's time,
and its container carries the same run's time in a named field, written from the
container's own record, so a container whose list came back empty is stamped
too. An edge holds only while its `seen_at` equals its container's stamp. A
stamp is current only for a run that lands the container's resource with its
members'.

## On the command line

```bash title="The four steps, and resuming"
# Land: prints the run id and the new high-water marks
graflo-sources land --kit example --base-url http://localhost:8790 \
    --token-env EXAMPLE_SOURCE_TOKEN --lake ./lake --installation T-LARK01

# The next run reads only what changed since the last whole read
graflo-sources land --kit example --base-url http://localhost:8790 \
    --token-env EXAMPLE_SOURCE_TOKEN --lake ./lake --installation T-LARK01 --since last

# The indexed runs
graflo-sources runs --kit example --lake ./lake --installation T-LARK01

# Source records of what one run wrote
graflo-sources records --kit example --lake ./lake --installation T-LARK01 \
    --run <run id> --base-url http://localhost:8790 --out records.jsonl

# Episodes, each with up to three earlier units of its thread
graflo-sources episodes --lake ./lake --records records.jsonl --context-window 3
```

- `land` prints the run id and the new high-water marks. `--since last` resumes
  every connector from its newest whole read in the index
  (`--since example_messages=<mark>` names one), and `--resume <run id>` finishes
  a run that stopped part way.
- `runs` lists the indexed runs.
- `records --run <run id>` emits the units of the record versions that run wrote
  (repeat `--run` for several); `--all` those of every current version.
- `check --kit DIR` validates a kit and exits 1 on any problem.

`--lake` is a directory, or `s3://BUCKET[/PREFIX]` for [an S3 lake](s3_lake.md).
