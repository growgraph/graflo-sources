# Contributing

## Setup

```bash title="Set up a checkout"
git clone https://github.com/growgraph/graflo-sources.git
cd graflo-sources
uv sync --group dev --extra emulator
uv run pre-commit install
```

A source checkout takes GraFlo from a sibling `../graflo` checkout (editable).
Without one, add `--no-sources` to `uv sync` and `uv run` to use the release on
PyPI.

## Before a pull request

```bash title="Checks a pull request must pass"
uv run pytest -n auto              # one worker per core; --run-s3 adds the live S3 lake test
uv run ty check graflo_sources test
uv run pre-commit run --all-files
```

## Code

- Type hints on every function; Google-style docstrings on public names. The
  [Python API](reference/python/lander.md) is generated from them, so a new
  module is documented by its docstrings alone.
- A provider belongs in a kit, as data: the library knows no provider by name.
- The emulator imports no GraFlo, and the library imports only what
  `pyproject.toml` declares; `test/test_boundaries.py` checks both.
- Kits ingest access data as the provider states it and compute no access
  decision.
- Add tests with every change and a line to `CHANGELOG.md` under
  `[Unreleased]`.

## Docs

The site is built with [ProperDocs](https://pypi.org/project/properdocs/):

```bash title="Build and preview the docs"
uv sync --group docs
uv run properdocs serve
uv run properdocs build --strict
```

Guides live in `docs/guides/`; the API reference is generated at build time and
is never committed.

## Reporting a problem

Open an issue with the Python, graflo and graflo-sources versions, the kit, the
smallest input that shows the problem, and what you expected instead.
