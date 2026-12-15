# The emulator

How do I test a kit without the provider?

The emulator serves Slack, Jira and a generic façade over one world file, so a
kit can be landed end to end, offline. It needs the `emulator` extra. The Slack
and Jira façades are test doubles of those vendors' public APIs; this project is
not affiliated with either vendor.

```bash title="Serve a world"
graflo-sources-emulator --world PATH [--host 127.0.0.1] [--port 8790]
```

In code, `create_app(world)` serves every façade over one world, read from a file
with `load_world(path)`. The package ships no world; a source checkout has two in
`test/worlds/` (`base.yaml`, `access.yaml`).

!!! warning
    Admin routes (`/_emu/…`) take no credential: never expose the emulator
    beyond a test network.

## Access

Each token belongs to a person and reads only what that person may, by the
provider's own rule.

- **Slack:** members read a conversation, full members also every public
  channel, guests only theirs, owners and admins nothing more, bots only where
  they are members, and deactivated accounts nothing. Membership changes,
  conversions to private and archiving follow the clock.
- **Jira:** browse the project (permission-scheme grants to products, groups,
  users, project roles, the lead, the reporter or assignee, or anyone), be in the
  issue's security level (a sub-task's is its parent's), and hold a restricted
  comment's group or role. Inactive accounts read nothing.

The test world `test/worlds/access.yaml` covers each of these cases.

## Routes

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

## Adding a façade

A façade is a class with a `name`, a `prefix`, a `router(emulator)` and a
`render_error(error)`; pass it to `create_app(world, facades=[...])`. Each
shipped façade has an OpenAPI excerpt in `test/openapi/`, and a drift test checks
that the routes and fields it serves are exactly those.

## In tests

```python title="conftest.py"
pytest_plugins = ["graflo_sources.emulator.pytest_plugin"]
```

gives the `emulator_client` (in process) and `live_emulator` (a free local port)
fixtures; override `emulator_world` with the world to serve.

## In Docker

The `Dockerfile` builds the emulator alone and serves the world mounted at
`/world.yaml`. Each kit's `sources/emulator/docker-compose.yaml` mounts
`EMULATOR_WORLD`:

```bash title="The emulator in Docker, from a source checkout"
EMULATOR_WORLD=$PWD/test/worlds/base.yaml \
    docker compose -f kits/example/sources/emulator/docker-compose.yaml up -d --build
```
