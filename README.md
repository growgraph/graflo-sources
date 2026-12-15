# graflo-sources <img src="docs/assets/logo.png" alt="graflo-sources logo" height="32" width="32"/>

Provider kits for [GraFlo](https://github.com/growgraph/graflo): what a SaaS API serves, declared
as data, plus the small runtime that lands its records and turns their text into episodes, and an
emulator of the APIs to test it all against.

```
kits/<provider>/          pack format 1.0: pack.yaml, manifests/, texts.yaml, connections/, sources/
graflo_sources/           lander, lake, SourceRecord records, episodes, CLI
graflo_sources/emulator/  provider façades over one world file (extra `emulator`)
```

## Install

```bash
uv sync --group dev --extra emulator
```

## The pipeline

1. **Land.** `land()` runs a kit manifest's `APIConnector`s through GraFlo's `APIDataSource`
   (paging, retries, `ok: false` bodies, watermark, one request per parent record) and writes each
   record once to the lake, as canonical JSON, under
   `lake/<installation>/<kit>/<resource>/<record id>/<content hash>.json`. An unchanged record
   writes nothing; an edited one lands beside its earlier version. The result carries each
   connector's new high-water mark, never older than the `since` it resumed from; pass it back as
   `since` on the next run. A child connector's watermark applies to its own requests: its parent
   is read whole. Every landed record carries its run's start time, `run_at`, in the index (not in
   the lake); `landed_document(lake, landed)` is the record as a kit manifest casts it, plus
   `seen_at`, that time as ISO 8601 UTC.
2. **Index.** Each run is cast, as it goes, into a graph-tables store at
   `runs/<installation>/<kit>` beside the records (`graflo_sources.index`; `Lake.tables_root` says
   where a lake keeps it). Its manifest (`index.manifest.yaml`) uses the provenance aspect's
   types: an `Activity` of kind `land` per run, one of kind `read` per connector (`isPartOf` the
   run, with the watermark it resumed from and the one it reached), and a `SourceRecord` per
   landed record, keyed `<kit>:<resource>:<record id>`, holding its current version's lake key and
   hash. `wasGeneratedBy` names the read that wrote that version; reading a record unchanged moves
   only its `retrieved_at`. The run commits a version when it starts, one per connector read
   whole and one when it ends, and holds the store meanwhile. `land(..., resume=<run id>)`
   finishes a run that stopped part way: connectors it read whole are not read again, and their
   records come from the index. `since_last()` gives each connector's newest whole read's mark;
   `landed_records()` gives the record versions some runs wrote, or every current one.
3. **Records.** `build_source_records()` reads the landed records back from the lake and emits one
   SourceRecord record per text unit declared in `texts.yaml`: `source_record_id`, `source_uri`
   (the provider permalink), `lake_key` and `lake_pointer`, `media_type`, `content_hash`,
   `retrieved_at`, `written_at`, `author_id`, `author_key`, `role`, `thread_id`, `container`, `subject`. The kit
   manifest lands them through its `source_records` push connector as `SourceRecord` and
   `wasAttributedTo`. `subject` is the vertex the unit is about: `vertex_type`, `key` (identity
   field -> value) and `label`; `None` when the kit declares none or a key path does not resolve.
   A manifest reaches it as `subject.key.<field>`; a record without one writes no edge to it.
   `container` is the unit's native access container, name -> the provider's immutable id (a Slack
   conversation; a Jira project, security level and comment visibility), `""` where the provider
   states no restriction. A unit whose required id does not resolve is skipped and reported, never
   emitted. `record_containers()` gives each landed record of a content resource (one with a
   whole-record unit, `Kit.content_resources`) its unit's container, each record of a resource
   whose record spec declares a `container` that one, read on the record alone
   (`Kit.contained_resources`), or `None` where it does not resolve.
4. **Episodes.** `build_episodes()` reads each text from the lake, checks it against
   `content_hash`, and attaches up to `context_window` earlier units of the same thread and the same
   container. Episodes have SchemaCast's shape: `text, source_id, reference_time, metadata,
   context, known`; the container is in `metadata` as `container.<name>` keys. `known` lists the
   entities the text is known to concern (`vertex_type`, `key`, `role`, `label`; at most 8, no two
   with the same type and key): the record's subject, with role `subject`.

Kits ingest each provider's access data as it states it -- accounts, memberships, roles, grants,
security levels -- as graph elements of their manifests. They compute no access decision.

**Run stamps.** Writes only upsert, so a membership a later run no longer lands would linger. Each
membership-bearing edge carries `seen_at`, its run's time, and its container carries the same
run's time in a named field, written from the container's own record, so a container whose list
came back empty is stamped too. An edge holds only while its `seen_at` equals its container's
stamp. A stamp is current only for a run that lands the container's resource with its members'.

```bash
export EXAMPLE_SOURCE_TOKEN=emu-ada
graflo-sources-emulator --port 8790 &
graflo-sources land --kit kits/example --base-url http://localhost:8790 \
    --token-env EXAMPLE_SOURCE_TOKEN --lake ./lake --installation T-LARK01
graflo-sources records --kit kits/example --lake ./lake --installation T-LARK01 \
    --run <run id> --base-url http://localhost:8790 --out records.jsonl
graflo-sources episodes --lake ./lake --records records.jsonl --context-window 3
```

`land` prints the run id and the new high-water marks. `--since last` resumes every connector
from its newest whole read in the index (`--since example_messages=<mark>` names one), and
`--resume <run id>` finishes a run that stopped part way. `runs` lists the indexed runs;
`records --run <run id>` emits the units of the record versions that run wrote (repeat `--run`
for several), `--all` those of every current version.

## `texts.yaml`

```yaml
version: "1"
provider: example                    # prefix of unit ids
records:                             # how the lander names each resource's records
  messages: {id: [container, id]}
  containers: {id: [id], container: {container_id: id}}   # optional: a record's own container
units:
  - name: message
    resource: messages
    path: null                       # or a list inside each record: one unit per item
    text: text
    unit_id: [container, id]         # -> example:C200:M1
    written_at: created_at
    author: author
    container:                       # name -> path of an immutable native id
      container_id: container
      level_id: {path: security.id, none_without: security}   # "" where security is null
      visibility: {path: visibility.type, none_without: visibility, none_when: unset}   # or absent
    thread: [container, thread]      # a missing field makes the unit its own thread
    format: plain                    # or markdown, html: rendered to plain text
    split: null                      # or headings: one unit per section, <unit id>#<anchor>
    max_chars: null                  # cut a longer section between paragraphs
    permalink: "{base_url}/archives/{container}/{id}"   # {ts|digits} keeps only digits
    metadata: [container]
    written_at_format: iso           # or epoch (Unix seconds); records carry ISO 8601 UTC
    skip_when_same: [id, thread]     # optional: an item with both equal is no unit of this kind
    skip_if: {subtype: [channel_join]}   # optional: path -> values that make an item no unit
    join:                            # optional: other landed records paths read, in order
      - {resource: containers, by: container}
      - {name: role, resource: roles, by: visibility.value, match: name, when: {visibility.type: role}}
    subject: {type: Container, key: {container_id: container}, label: name}   # optional
people:                              # optional: author id -> person key, as `author_key`
  resource: people
  id: id
  key: email
staleness: P1D                       # optional: how far landed access data may lag the provider
```

Paths are dot paths, resolved on the list item first, then on the record, then on each `join`ed
record, then as `<join name>.<path>`. A join finds the latest landed record of its resource whose id
(or value at `match`) is the value at `by`; it applies only where its `when` holds, and one that
applies but finds no record skips the unit. A container path may be a list, tried in order. A
container id is a scalar, not empty, not `-` and not padded; `none_without` makes it `""` where
that path holds null or nothing, and required where it holds a restriction. An absent key skips the
unit, unless `none_when: unset` says the provider leaves the key out for no restriction. A unit
landed several times (re-pulled, edited, moved) is emitted once, as read last. A `subject` names
the record the unit is about: a vertex type, identity field -> path, and an optional label path;
where a key path holds no scalar the record has no subject, and is still emitted.

### Formats and sections

A `plain` unit without `split` or `max_chars` points into its landed record (`lake_pointer`). Any
other unit is rendered to plain text first: HTML block elements become paragraphs and `<br>` a line
break, script and style are dropped, entities unescaped; Markdown loses heading markers, emphasis and
link syntax, and keeps code blocks verbatim. `split: headings` starts a section at every heading
(Markdown `#`, HTML `h1`-`h6`), the heading as its first line; `max_chars` cuts a longer section
between paragraphs (a longer paragraph stays whole). A section is `<unit id>#<anchor>`: its
heading lower-cased with other characters as `-` (`#next-steps`), `~<k>` for the k-th section under
the same heading, `_top` for text before the first heading, and `.<n>` for the second and later
pieces `max_chars` cuts. An anchor does not move when sections are added above it; a section whose
heading is renamed gets a new id, and one that disappears is no longer emitted, while the records
emitted for it before remain. A text that fails to render skips its unit, with the reason.

The rendered text is stored in the lake, once, beside the raw record, which stays as landed:
`<record directory>/units/<unit name>/<unit id>/<section>/<text hash>.txt` (`<section>` is `0` for an
unsplit text, the anchor otherwise). The record points at that object with `lake_pointer: ""`, `media_type: text/plain`
and `content_hash` over exactly that text; `build_episodes()` checks it as for any unit. An unchanged
body re-pulled lands on the keys it has.

### Documents

`read_document(text, max_chars=...)` (`graflo_sources.documents`) cuts a Markdown document into
sections as `split: headings` does and returns its edition date as `written_at`, for every section
record and as each episode's `reference_time`. The date comes from YAML front-matter (first line
`---`, closed by `---` or `...`), key `date` or `edition`, never both: an ISO 8601 date (start of that
day, UTC) or a datetime with a UTC offset, written as `YYYY-MM-DDTHH:MM:SS.ffffffZ`. Without it,
`written_at` is `None` (unknown). The front-matter is never part of a section; a malformed one, or a
date that does not parse, raises `DocumentError`.

`land_document(lake, name, text, max_chars=...)` (`graflo_sources.upload`) lands an uploaded
document: the file under `lake/upload/document/<name>/`, each section beside it, and one run in the
index of installation `upload`, kit `document`. It returns the run id, whether the file was new, one
`SectionRecord` per section and the sections' episodes. The document kit (`kits/document/`) has no
API connector: compose it into a manifest, and its push resource `source_records` casts the section
records as `SourceRecord`s.

## The Slack kit

`kits/slack/` reads `users.list`, `conversations.list` (public and private channels, group DMs and
DMs, archived ones too), per conversation `conversations.members` and `conversations.history`, then
`conversations.replies` per thread, and `usergroups.list` with `usergroups.users.list`. People are
`Agent`s keyed by email; each user is a `SlackAccount` (`slack_id`, `team_id`, `email`, and the flags
`deleted`, `is_admin`, `is_owner`, `is_primary_owner`, `is_restricted`, `is_ultra_restricted`,
`is_bot`, `is_app_user`, `is_workflow_bot`, `is_invited_user`, `is_stranger`) with `accountOf` to its
Agent; conversations are `Channel`s (`channel_id`, `name`, `is_private`, `is_im`, `is_mpim`,
`is_archived`, `is_general`); current members are `memberOf` edges, user group members `inGroup`.
Every message and reply is one SourceRecord (`slack:<channel>:<ts>`, `channel_id` its container),
attributed to its author's `Agent` and `postedIn` its `Channel`; Slack's own messages (joins, leaves, conversions) are skipped. A
message edited after it was landed is not read again: the watermark is on `ts`. The token reads what
its user may, so the landing covers exactly that user's visibility: another user's DM is never
landed. A bot token fails on a public channel it is not in (`not_in_channel`). Stamps:
`memberOf{seen_at}` with `Channel.members_seen_at`, `inGroup{seen_at}` with
`UserGroup.members_seen_at`.

```bash
graflo-sources-emulator --world test/worlds/access.yaml &
export SLACK_SOURCE_TOKEN=xoxp-emu-ada
graflo-sources land --kit kits/slack --base-url http://localhost:8790/slack/api \
    --token-env SLACK_SOURCE_TOKEN --lake ./lake --installation T0ORCHARD
graflo-sources records --kit kits/slack --lake ./lake --installation T0ORCHARD --all \
    --base-url http://localhost:8790/slack --out records.jsonl
curl -H "Authorization: Bearer xoxp-emu-jon" -d channel=C0SUPPORT1 \
    -d text="The Oslo sync stopped again." http://localhost:8790/slack/api/chat.postMessage
```

## The Jira kit

`kits/jira/` reads Jira Cloud's REST API v3: `users/search`, `project/search` (with its lead), issues
by JQL search (`search/jql`, paged by `nextPageToken`, fields plus `renderedFields`), per issue its
comments (`issue/{id}/comment`, `renderedBody`), and the site's access data: `group/bulk` and
`group/member` (inactive members too), `applicationrole`, `role`, per project its roles and their
actors (`roledetails`, `role/{id}`) and its permission scheme, `permissionscheme`, and the issue
security schemes (`issuesecurityschemes`, `.../project`, `.../{id}`, `.../{id}/members`).

People are `Agent`s keyed by email with `atlassian_id` (the accountId, secondary identity
`atlassian`); each account is a `JiraAccount` (`account_id`, `account_type`, `app_type`, `active`,
`guest`, `email`) with `accountOf`. `Project`s (`project_id`, `key`, `name`, `lead_account_id`) and
`Issue`s (keyed by the immutable issue id, the key as the `issue_key` identity; summary, status,
priority, type, times, `project_id`, `security_level_id`, `parent_id`) carry `inProject`,
`reportedBy`, `assignedTo` and outward links named by link type (`duplicates`, `blocks`, `clones`,
`relatesTo`). The access data is `Group` (`group_id`, `name`) with `memberOf`, `ApplicationRole`
(`key`, `name`) with `grantsApp` from its groups, `ProjectRole` (`role_id`, `name`) with
`roleActor{project_id}` from users and groups, `PermissionGrant` (`grant_id`, `permission`,
`holder_type`, `parameter`: the holder's group id, role id, account id or product key) with
`grantIn` per project, `SecurityLevel` (`level_id`, `name`) with `levelOf` per project, and
`LevelMember` (`member_id`, `holder_type`, `parameter`) with `memberIn`. Stamps: `memberOf` with
`Group.members_seen_at`, `grantsApp` with `ApplicationRole.groups_seen_at`, `roleActor` with
`Project.actors_seen_at`, `grantIn` with `Project.grants_seen_at`, `levelOf` with
`Project.levels_seen_at`, `memberIn` with `SecurityLevel.members_seen_at`; every edge's is
`seen_at`.

Each description section and each comment is one SourceRecord in the issue's thread
(`jira:<issue id>#<anchor>`, `jira:<issue id>:<comment id>`, the key in `metadata`), rendered from
HTML, with the browse URL as permalink, `about` its `Issue`; ids do not change when an issue moves. A description is
written as of the issue's `created`, its sections in document order. Its container is
`project_id`, `security_level_id` (a sub-task's is its parent's), `visibility_type` (`group`,
`role`) and `visibility_id` (the group's id, or the role's id found by name among the roles), `""`
for none. Secured issues and restricted comments are landed like any other: the ingesting account
must read every project, level, group and role the site restricts by. The access routes need an
administrator's token; another token lands with `--resource users --resource projects --resource
issues --resource comments`.

```bash
export JIRA_SOURCE_TOKEN=jira-emu-ada
graflo-sources land --kit kits/jira --base-url http://localhost:8790/jira \
    --token-env JIRA_SOURCE_TOKEN --lake ./lake --installation T0ORCHARD
graflo-sources records --kit kits/jira --lake ./lake --installation T0ORCHARD --all \
    --base-url http://localhost:8790/jira --out records.jsonl
```

Issues resume by JQL (`updated >= '<mark>'`): pass the printed mark back with `--since
jira_issues=<mark>`; the watermark renders it as JQL's `yyyy-MM-dd HH:mm` in UTC. Jira reads JQL
dates in the pulling account's profile time zone, so set that account's time zone to UTC: in any
other zone a resume skips or re-reads updates by the offset.

## The S3 lake

`S3Lake(client, bucket, prefix)` (or `S3Lake.from_config(S3ConnConfig)`) is a lake in a
bucket; the address is the key, as for `FileLake`. A put reads the key first: the same bytes are a
no-op, different bytes `LakeConflictError`. A new key is written with `If-None-Match: *`, so a
racing writer gets the server's `412` (and a `409` is compared once more); a server answering `501`
to the condition is written to without it, never over a key it would not let us read. A read
refused with `403` leaves the key unknown, not absent: the conditional put decides, and a key that
exists but cannot be read, or a refused put, raises `LakeAccessError`. A server that ignores
`If-None-Match` is not detected. On the CLI, `--lake s3://BUCKET[/PREFIX]` reads `LAKE_S3_ENDPOINT_URL`,
`LAKE_S3_REGION`, `LAKE_S3_ACCESS_KEY_ID` and `LAKE_S3_SECRET_ACCESS_KEY` (unset credentials fall
back to boto3's `AWS_*`); the run index is a graph-tables store under the same prefix, with the
same endpoint and keys. `uv run pytest --run-s3` adds the live test, against SeaweedFS on
`localhost:8333` by default.

## The emulator

`create_app(world)` serves every façade over one world, read from a file with
`load_world(path)` (`graflo-sources-emulator --world PATH`); the package ships none. Each token
belongs to a person and reads only what that person
may, by the provider's own rule. Slack: members read a conversation, full members also every public
channel, guests only theirs, owners and admins nothing more, bots only where they are members, and
deactivated accounts nothing; membership changes, conversions to private and archiving follow the
clock. Jira: browse the project (permission-scheme grants to products, groups, users, project roles,
the lead, the reporter or assignee, or anyone), be in the issue's security level (a sub-task's is its
parent's), and hold a restricted comment's group or role; inactive accounts read nothing. The test
world `test/worlds/access.yaml` covers each of these cases.

| Route | Purpose |
|---|---|
| `/generic/v1/people`, `/containers`, `/messages` | The generic façade: offset and cursor paging, `since` on messages, `POST /messages` |
| `/slack/api/conversations.list`, `.info`, `.history`, `.replies`, `.members`, `users.list`, `users.conversations`, `usergroups.list`, `usergroups.users.list` | The Slack façade: `ok`/`error` bodies, cursor at `response_metadata.next_cursor`, `oldest`/`latest`, Slack scopes per conversation type, `channel_join`/`channel_leave` messages |
| `POST /slack/api/chat.postMessage` | JSON or form; readable at once in `conversations.history` |
| `/slack/archives/<channel>/p<ts digits>`, `/slack/signin?token=` | The message page a permalink opens, for the header token or the cookie `signin` sets |
| `/slack/archives/<channel>` | The conversation page: its messages by day, threads folded, each linking to its permalink |
| `/slack/` | The home page: the conversations the signed-in reader opens; `signin` without `next` lands here |
| `/jira/rest/api/3/search/jql`, `issue/{key}`, `issue/{key}/comment`, `issue/{key}/changelog`, `users/search`, `project/search` | The Jira façade: bounded JQL, `nextPageToken` and `startAt` paging, `renderedFields`/`renderedBody`, OAuth scopes, gateway 401s and `errorMessages` bodies; a hidden issue answers 404 |
| `/jira/rest/api/3/applicationrole`, `group/bulk`, `group/member`, `role`, `project/{id}/role[/{id}]`, `roledetails`, `permissionscheme`, `issuesecurityschemes...`, `securitylevel/{id}` | Products, groups, roles and their actors, grants, security schemes, levels and members, for administrators |
| `/jira/rest/api/3/mypermissions`, `POST permissions/check` | The caller's, or for an administrator anyone's, permissions by the rule every read follows |
| `/jira/browse/<key>`, `/jira/signin?token=` | The issue page: description, the comments the caller reads (a restricted one marked with its group or role) and the issue's fields; for the header token or the cookie `signin` sets |
| `/jira/projects/<key>/issues` | The project page: the issues the caller reads, with status, assignee and security level |
| `/jira/` | The home page: the projects the signed-in reader opens, with how many of their issues they read; `signin` without `next` lands here |
| `POST /_emu/clock` | `{"set": ISO}` or `{"advance_s": N}`; delivers the webhooks the clock passes |
| `PUT`/`DELETE /_emu/faults` | Inject 5xx, `429` with `Retry-After`, latency, a malformed body |
| `GET /_emu/writes` | Writes the façades accepted |
| `POST /_emu/webhooks`, `GET /_emu/deliveries` | Register a receiver; deliveries are HMAC-signed (`graflo_sources.emulator.signing.verify`) |
| `POST /_emu/tokens`, `POST /_emu/apps` | Mint a token for a person; register an app public key |
| `/oauth/authorize`, `/oauth/token`, `/oauth/revoke` | Auto-consent for `login_hint`; refresh rotates |
| `POST /apps/{app_id}/access_tokens` | Trade an RS256 app JWT for an installation token |

Admin routes take no credential: never expose the emulator beyond a test network.

A façade is a class with a `name`, a `prefix`, a `router(emulator)` and a `render_error(error)`;
pass it to `create_app(world, facades=[...])`. Each façade has an OpenAPI excerpt in `test/openapi/`, and
the drift test checks that the routes and fields it serves are exactly those.

In tests, add `pytest_plugins = ["graflo_sources.emulator.pytest_plugin"]` for the
`emulator_client` (in process) and `live_emulator` (a free local port) fixtures, and override
`emulator_world` with the world to serve. The `Dockerfile` builds the emulator alone and serves the
world mounted at `/world.yaml`; each kit's `sources/emulator/docker-compose.yaml` mounts
`EMULATOR_WORLD`.

## Development

```bash
uv run pytest                      # --run-s3 adds the live S3 lake test
uv run ty check graflo_sources test
```

## License

Apache-2.0.
