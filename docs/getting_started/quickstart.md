# Quick start

How do I land a provider's records and turn their text into episodes?

This page runs the example kit against the emulator's generic façade. It needs a
source checkout, which holds the kits and the test worlds, and the `emulator`
extra:

```bash title="Get the kits and the test worlds"
git clone https://github.com/growgraph/graflo-sources.git
cd graflo-sources
uv sync --extra emulator
```

## 1. Start the emulator

```bash title="Serve the base world on :8790"
uv run graflo-sources-emulator --world test/worlds/base.yaml --port 8790 &
```

The world is a fictional freight company, installation `T-LARK01`. Every token
belongs to one of its people and reads what that person may: `emu-ada` is Ada.

## 2. Land

```bash title="Land the example kit as Ada"
export EXAMPLE_SOURCE_TOKEN=emu-ada
uv run graflo-sources land --kit example --base-url http://localhost:8790 \
    --token-env EXAMPLE_SOURCE_TOKEN --lake ./lake --installation T-LARK01
```

`land` reads every connector of the kit's manifest, writes each record once to
`./lake`, and prints the run id and each connector's new high-water mark. Run it
again with `--since last` and only what changed is read.

## 3. Emit source records

```bash title="One source record per message"
uv run graflo-sources records --kit example --lake ./lake \
    --installation T-LARK01 --run <run id> \
    --base-url http://localhost:8790 --out records.jsonl
```

One JSON line per text unit: its id, permalink, lake key and hash, author,
thread, container and subject. The kit's manifest casts these as
`SourceRecord` vertices.

## 4. Build episodes

```bash title="Episodes with three earlier messages of context"
uv run graflo-sources episodes --lake ./lake --records records.jsonl \
    --context-window 3 --out episodes.jsonl
```

Each episode holds a unit's text, read back from the lake and checked against
its hash, with up to three earlier units of the same thread as context.

## Next

- [The pipeline](../guides/pipeline.md): what each step writes, and how runs resume.
- [Writing a kit](../sources/writing_a_kit.md): a kit for another provider.
- [The sources in the package](../sources/index.md): Slack, Jira Cloud, Markdown documents.
