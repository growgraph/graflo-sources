# Writing a kit

How do I declare a new provider?

A kit is a directory in pack format 1.0. It holds no code: the provider's
records, their access data and their text are all declared.

```text title="A kit directory"
kits/<provider>/
├── pack.yaml                  # the kit, and where its parts are
├── manifests/
│   └── <key>.manifest.yaml    # schema, resources, bindings
├── texts.yaml                 # which text is a unit
├── connections/
│   └── presets.yaml           # presets, no credentials
└── sources/emulator/
    └── docker-compose.yaml    # a mock source
```

`kits/example/` is the template: the emulator's generic façade read end to end.

## `pack.yaml`

```yaml title="kits/example/pack.yaml"
pack_format: "1.0"
id: example                       # the kit's name
version: "0.1.0"
manifests:
-   key: example
    path: manifests/example.manifest.yaml
sources:
-   key: emulator
    kind: http
    compose_file: sources/emulator/docker-compose.yaml
connections: connections/presets.yaml
```

The library reads `pack_format`, `id`, `version`, `manifests`, `sources` and
`connections`; the pack format owns every other field.

## The manifest

A GraFlo manifest whose bindings read the provider:

- one `APIConnector` per resource, with its `path`, `pagination`, `retries` and,
  for an incremental resource, a `watermark` (`field` in the record, `param` in
  the request);
- a push connector `source_records`, bound to the resource that casts the
  [emitted records](../guides/pipeline.md#3-records) as `SourceRecord`;
- `connector_connection` naming a `conn_proxy` for every API connector (a child
  connector may take its parent's).

```yaml title="manifests/example.manifest.yaml (bindings)"
bindings:
    connectors:
    -   name: example_messages
        resource_name: messages
        path: /generic/v1/messages
        params: {limit: 50}
        pagination:
            request: {strategy: cursor, cursor_param: cursor}
            response: {records_path: items, cursor_path: next_cursor}
        watermark: {field: updated_at, param: since}
    -   name: source_records
        kind: push
    resource_connector:
    -   {resource: source_records, connector: source_records}
    connector_connection:
    -   {connector: example_messages, conn_proxy: example_source}
```

Manifests initialize with strict references: every name a resource uses must be
declared.

## Connections

`connections/presets.yaml` names each `conn_proxy` with its defaults and the
environment prefix its credentials come from. It holds no credential: the token
arrives at runtime (`--token-env` on the CLI).

```yaml title="connections/presets.yaml"
version: "1.0"
sources:
-   proxy: example_source
    kind: api
    env_prefix: EXAMPLE_SOURCE_
    defaults: {base_url: http://localhost:8790, auth_type: bearer}
```

## Text

[`texts.yaml`](../guides/texts.md) names the text units: which resource, which field, the
unit id, author, thread, container and subject.

## Checking a kit

```bash title="Validate a kit"
graflo-sources check --kit kits/<provider>
```

`check` exits 1 and prints every problem:

- a manifest that does not initialize with strict references;
- an API connector without a `connector_connection`;
- a resource `texts.yaml` reads (as a unit, a join or `people`) with no API
  connector, or a `records` entry for an undeclared resource;
- a missing mock source;
- a credential-shaped key (`password`, `secret`, `token`, `api_key`, …) that
  carries a value.
