# Installation

graflo-sources needs Python 3.12 or later.

```bash
pip install graflo-sources
```

It installs GraFlo with its `bulk` extra (zstandard and DuckDB, for the lake and its index) and no
database driver. Two extras add the rest:

| Extra | Adds | For |
|---|---|---|
| `s3` | boto3, through `graflo[s3]` | `S3Lake` and `--lake s3://…` |
| `emulator` | FastAPI, uvicorn, httpx, cryptography | `graflo-sources-emulator` and the pytest fixtures |

```bash title="With the S3 lake and the emulator"
pip install "graflo-sources[s3,emulator]"
```

The installed package carries the [shipped kits](../sources/index.md);
`graflo-sources kits` lists them. `--kit` takes a shipped kit's name (`--kit slack`)
or any kit directory.

Check the installation:

```bash title="Check the installation"
graflo-sources --help
```

## Development

```bash title="A development checkout"
git clone https://github.com/growgraph/graflo-sources.git
cd graflo-sources
uv sync --group dev --extra emulator
uv run pytest
```

A source checkout takes GraFlo from a sibling `../graflo` checkout (editable);
`uv sync --no-sources` takes it from PyPI instead.
[Contributing](../contributing.md) covers the rest.
