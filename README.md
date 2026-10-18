# graflo-sources

Provider kits for [GraFlo](https://github.com/growgraph/graflo): what a SaaS API serves, declared
as data, plus the small runtime that lands its records and turns their text into episodes, and an
emulator of the APIs to test it all against.

```
kits/<provider>/          pack format 1.0: pack.yaml, manifests/, texts.yaml, access.yaml, connections/, sources/
graflo_sources/           lander, lake, SourceRecord records, episodes, access snapshots, CLI
graflo_sources/emulator/  provider façades over one fixture world (extra `emulator`)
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
   is read whole.
2. **Records.** `build_source_records()` reads the landed records back from the lake and emits one
   SourceRecord record per text unit declared in `texts.yaml`: `source_record_id`, `source_uri`
   (the provider permalink), `lake_key` and `lake_pointer`, `media_type`, `content_hash`,
   `retrieved_at`, `author_id`, `author_key`, `role`, `thread_id`, `zone_key`. The kit manifest lands them
   through its `source_records` push connector as `SourceRecord` and `wasAttributedTo`. A unit whose
   zone cannot be computed is skipped and reported, never emitted.
3. **Episodes.** `build_episodes()` reads each text from the lake, checks it against
   `content_hash`, and attaches up to `context_window` earlier units of the same thread and zone.
   Episodes have SchemaCast's shape: `text, source_id, reference_time, metadata, context`.
4. **Access.** `build_snapshot()` compiles one complete pull, through the kit's `access.yaml`, into
   an authorization snapshot: accounts, groups, base zones, `member` and `opens`, plus principals
   and `holds` for the accounts a caller maps to one. It states membership as of that pull.

```bash
export EXAMPLE_SOURCE_TOKEN=emu-ada
graflo-sources-emulator --port 8790 &
graflo-sources land --kit kits/example --base-url http://localhost:8790 \
    --token-env EXAMPLE_SOURCE_TOKEN --lake ./lake --installation T-LARK01 --index landed.jsonl
graflo-sources records --kit kits/example --lake ./lake --index landed.jsonl \
    --base-url http://localhost:8790 --out records.jsonl
graflo-sources episodes --lake ./lake --records records.jsonl --context-window 3
```

`land` appends to the index and prints the new high-water marks; resume with
`--since example_messages=<mark>`.

## `texts.yaml`

```yaml
version: "1"
provider: example                    # prefix of unit ids and zone keys
records:                             # how the lander names each resource's records
  messages: {id: [container, id]}
units:
  - name: message
    resource: messages
    path: null                       # or a list inside each record: one unit per item
    text: text
    unit_id: [container, id]         # -> example:C200:M1
    written_at: created_at
    author: author
    access_zone:                     # base zones the unit requires, all of them
      - {kind: channel, field: container}
    thread: [container, thread]      # a missing field makes the unit its own thread
    format: plain
    permalink: "{base_url}/archives/{container}/{id}"   # {ts|digits} keeps only digits
    metadata: [container]
    written_at_format: iso           # or epoch (Unix seconds); records carry ISO 8601 UTC
    skip_when_same: [id, thread]     # optional: an item with both equal is no unit of this kind
people:                              # optional: author id -> person key, as `author_key`
  resource: people
  id: id
  key: email
```

Paths are dot paths, resolved on the list item first, then on the record. A zone key is
`gf-zone/1|<provider>|<installation>|<kind>|<immutable id>`; a unit requiring several zones gets a
composite key only when a `zone_id` function is passed.

## `access.yaml`

```yaml
version: "1"
accounts: {resource: users, id: id, email: profile.email, label: real_name}
groups:
  - kind: team                       # one group per installation
    members: {resource: users, account: id, unless: [deleted, is_bot]}
  - kind: channel-members            # one group per value of `key` in a membership record
    key: channel
    members: {resource: channel_members, account: value}
zones:
  - kind: channel                    # the kind texts.yaml names in access_zone
    resource: channels
    id: id
    opened_by:                       # any of them opens the zone
      - {group: channel-members, key: id}
      - {group: team, unless: [is_private]}
```

Only declared groups open a zone. The snapshot is JSON Lines: a `snapshot` header (`provider`,
`installation`, `taken_at`), then one row per `principal`, `account`, `group`, `zone` (`key`,
`zone_id`, `kind`, `container_id`), `holds`, `member` and `opens` (`source`, `target`). Ids are
`<provider>|<installation>|account|<id>` and `<provider>|<installation>|<group kind>[|<key>]`;
zones are named by key. `zone_id` is filled only when a zone id function is passed.

## The Slack kit

`kits/slack/` reads `users.list`, `conversations.list` (public and private channels), and per
channel `conversations.members` and `conversations.history`, then `conversations.replies` per
thread. People are `Agent`s keyed by email, with `slack_id` (a secondary identity) written from the
messages they author; channels are `Channel`s; every message and reply is one SourceRecord
(`slack:<channel>:<ts>`), attributed to its author's `Agent`. Membership compiles into the
snapshot: a public channel is opened by the team and its members, a private one by its members.
DMs are not read. A message edited after it was landed is not read again: the watermark is on `ts`.

```bash
graflo-sources-emulator --world-name support &
export SLACK_SOURCE_TOKEN=xoxp-emu-ann
graflo-sources land --kit kits/slack --base-url http://localhost:8790/slack/api \
    --token-env SLACK_SOURCE_TOKEN --lake ./lake --installation T0KESTREL --index landed.jsonl \
    --authz authz.jsonl --holds-by-email
graflo-sources records --kit kits/slack --lake ./lake --index landed.jsonl \
    --base-url http://localhost:8790/slack --out records.jsonl
curl -H "Authorization: Bearer xoxp-emu-jonas" -d channel=C0SUPPORT1 \
    -d text="The Berlin pump stopped again." http://localhost:8790/slack/api/chat.postMessage
```

`--holds-by-email` links accounts to principals by email; use it only where the deployment attests
the provider's emails as verified. The token reads what its person may: a snapshot or a pull made
with a non-member's token has no private channel in it.

## The emulator

`create_app()` serves every façade over one world: `larkspur` by default, or `support`
(`load_world(name=...)`, `--world-name`), both fictional companies under
`graflo_sources/emulator/worlds/`. Each token belongs to a person and reads only what that person
may: private containers are visible to their members only.

| Route | Purpose |
|---|---|
| `/generic/v1/people`, `/containers`, `/messages` | The generic façade: offset and cursor paging, `since` on messages, `POST /messages` |
| `/slack/api/conversations.list`, `.history`, `.replies`, `.members`, `users.list` | The Slack façade: `ok`/`error` bodies, cursor at `response_metadata.next_cursor`, `oldest`/`latest`, Slack scopes |
| `POST /slack/api/chat.postMessage` | JSON or form; readable at once in `conversations.history` |
| `/slack/archives/<channel>/p<ts digits>`, `/slack/signin?token=` | The message page a permalink opens, for the header token or the cookie `signin` sets |
| `POST /_emu/clock` | `{"set": ISO}` or `{"advance_s": N}`; delivers the webhooks the clock passes |
| `PUT`/`DELETE /_emu/faults` | Inject 5xx, `429` with `Retry-After`, latency, a malformed body |
| `GET /_emu/writes` | Writes the façades accepted |
| `POST /_emu/webhooks`, `GET /_emu/deliveries` | Register a receiver; deliveries are HMAC-signed (`graflo_sources.emulator.signing.verify`) |
| `POST /_emu/tokens`, `POST /_emu/apps` | Mint a token for a person; register an app public key |
| `/oauth/authorize`, `/oauth/token`, `/oauth/revoke` | Auto-consent for `login_hint`; refresh rotates |
| `POST /apps/{app_id}/access_tokens` | Trade an RS256 app JWT for an installation token |

Admin routes take no credential: never expose the emulator beyond a test network.

A façade is a class with a `name`, a `prefix`, a `router(emulator)` and a `render_error(error)`;
pass it to `create_app(facades=[...])`. Each façade has an OpenAPI excerpt in `test/openapi/`, and
the drift test checks that the routes and fields it serves are exactly those.

In tests, add `pytest_plugins = ["graflo_sources.emulator.pytest_plugin"]` for the
`emulator_client` (in process) and `live_emulator` (a free local port) fixtures. The `Dockerfile`
builds the emulator alone; `kits/example/sources/emulator/docker-compose.yaml` starts it.

## Development

```bash
uv run pytest
uv run ty check graflo_sources test
```

## License

Apache-2.0.
