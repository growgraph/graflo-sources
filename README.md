# graflo-sources <img src="docs/assets/logo.png" alt="graflo-sources logo" height="32" width="32"/>

Provider kits for [GraFlo](https://github.com/growgraph/graflo): what a SaaS API serves, declared
as data, plus the small runtime that lands its records and turns their text into episodes, and an
emulator of the APIs to test it all against.

![Python](https://img.shields.io/badge/python-%3E=3.12-blue?logo=python)
[![PyPI version](https://badge.fury.io/py/graflo-sources.svg)](https://pypi.org/project/graflo-sources/)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![tests](https://github.com/growgraph/graflo-sources/actions/workflows/tests.yml/badge.svg)](https://github.com/growgraph/graflo-sources/actions/workflows/tests.yml)

## Documentation

Full documentation is at [growgraph.github.io/graflo-sources](https://growgraph.github.io/graflo-sources).

Maintained by [GrowGraph](https://growgraph.dev).

## Sources in the package

| Kit | Lands | Text units |
|---|---|---|
| [`slack`](https://growgraph.github.io/graflo-sources/sources/slack/) | Conversations, members, user groups, accounts | Messages and replies |
| [`jira`](https://growgraph.github.io/graflo-sources/sources/jira/) | Projects, issues, links, groups, roles, grants, security levels | Description sections and comments |
| [`document`](https://growgraph.github.io/graflo-sources/sources/documents/) | An uploaded Markdown document | Its sections |
| [`example`](https://growgraph.github.io/graflo-sources/sources/example/) | The emulator's generic façade: the template for a new kit | Messages |

`graflo-sources kits` lists them; `--kit` takes a shipped kit's name (`--kit slack`) or any kit
directory.

## Features

- **Kits as data**: GraFlo manifests for a provider's records and access data, and a `texts.yaml`
  naming the text units inside them. A new provider is a new kit, not new code.
- **An immutable lake**: every record version lands once, in compressed segments, in a directory
  or an S3 bucket; each run is indexed beside the records, so a stopped run resumes and the next
  starts from the last mark.
- **Source records and episodes**: one record per text unit, with permalink, author, thread,
  native access container and subject; episodes add earlier units of the thread as context.
- **An emulator**: Slack, Jira and a generic façade over one world file, with each provider's own
  access rules, paging, faults, a clock and signed webhooks.

## Installation

```bash
pip install graflo-sources                    # directory lake, kits, CLI
pip install "graflo-sources[s3,emulator]"     # plus the S3 lake and the emulator
```

## Quick start

From a source checkout (it holds the test worlds), with `uv sync --extra emulator`:

```bash
uv run graflo-sources-emulator --world test/worlds/base.yaml --port 8790 &
export EXAMPLE_SOURCE_TOKEN=emu-ada
uv run graflo-sources land --kit example --base-url http://localhost:8790 \
    --token-env EXAMPLE_SOURCE_TOKEN --lake ./lake --installation T-LARK01
uv run graflo-sources records --kit example --lake ./lake --installation T-LARK01 \
    --all --base-url http://localhost:8790 --out records.jsonl
uv run graflo-sources episodes --lake ./lake --records records.jsonl --context-window 3
```

## Layout

```
kits/<provider>/          pack format 1.0: pack.yaml, manifests/, texts.yaml, connections/, sources/
graflo_sources/           lander, run index, SourceRecord records, episodes, CLI
graflo_sources/emulator/  provider façades over one world file (extra `emulator`)
```

## Development

```bash
uv sync --group dev --extra emulator   # GraFlo from ../graflo; add --no-sources for PyPI
uv run pytest -n auto                  # one worker per core
uv run ty check graflo_sources test
```

See [Contributing](https://growgraph.github.io/graflo-sources/contributing/).
Contributors accept the
[Contributor License Agreement](https://github.com/growgraph/graflo-sources/blob/main/CLA.md)
once, by commenting on their first pull request.

## License

Apache-2.0.
