# Contributing

## Licensing your contribution

graflo-sources is released under the Apache License 2.0. Before we can merge
your first pull request, you need to accept the
[Growgraph Contributor License Agreement](https://github.com/growgraph/graflo-sources/blob/main/CLA.md)
(CLA). You do it once, and it covers all your future contributions to
Growgraph projects. You keep the copyright in your work, and everything you
contribute stays available under an open source license.

When you open a pull request, a bot checks whether you have accepted the CLA.
If you have not, it comments with a link. Read the agreement and reply on the
pull request with:

```
I have read the Growgraph CLA and I accept it.
```

The `cla` check then turns green. You can also sign the agreement on paper:
see its section 11.

**Contributing as part of your job?** Contributions written at work are
welcome. Many employers own what their employees write, though, so before you
contribute, either get your employer's permission or ask them to sign our
Corporate CLA (write to team@growgraph.dev). If you are not sure whether your
employer has a claim, ask them first.

Do not submit code you did not write without telling us its source and
license.

Every commit must be authored with an e-mail address linked to your GitHub
account; otherwise the check cannot match the commit to your acceptance.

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
uv run pytest -n auto              # one worker per core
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
