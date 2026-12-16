"""``graflo-sources``: land, emit SourceRecord records, build episodes -- no server needed.

::

    graflo-sources kits
    graflo-sources land --kit example --base-url http://localhost:8790 \\
        --token-env EXAMPLE_SOURCE_TOKEN --lake ./lake --installation T-LARK01 \\
        [--since last | --since MARK | --since CONNECTOR=MARK ...] [--resume RUN]
    graflo-sources runs --kit example --lake ./lake --installation T-LARK01
    graflo-sources records --kit example --lake ./lake --installation T-LARK01 \\
        (--run RUN ... | --all) --base-url http://localhost:8790 --out records.jsonl
    graflo-sources episodes --lake ./lake --records records.jsonl \\
        --context-window 3 --out episodes.jsonl

``kits`` lists the kits the package ships, one JSON line each; ``--kit`` takes
a shipped kit's name or any kit directory. ``land`` indexes the run in the lake
(:mod:`graflo_sources.index`) and prints its id and high-water marks;
``--since last`` resumes every connector from the mark its newest whole read
reached, and ``--resume`` finishes a run that stopped part way.
``records --run`` reads the record versions those runs wrote; ``--all`` reads
the current version of every record.

``--lake`` is a directory, or ``s3://<bucket>[/<prefix>]`` for an S3 lake; see
:data:`LAKE_HELP` for its environment.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, TextIO

import click
from graflo.lake import FileLake, Lake, S3Lake
from pydantic import BaseModel

from .episodes import build_episodes
from .index import (
    UnknownRunError,
    index_config,
    landed_records,
    list_runs,
    since_last,
)
from .kit import KitError, check_kit, load_kit, resolve_kit, shipped_kits
from .lander import ApiConnection, api_connectors, land
from .records import TextUnit, build_source_records


def _read_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def _write_jsonl(rows: Iterable[BaseModel], out: TextIO) -> int:
    count = 0
    for row in rows:
        out.write(row.model_dump_json() + "\n")
        count += 1
    return count


S3_ENV = {
    "endpoint_url": "LAKE_S3_ENDPOINT_URL",
    "region": "LAKE_S3_REGION",
    "aws_access_key_id": "LAKE_S3_ACCESS_KEY_ID",
    "aws_secret_access_key": "LAKE_S3_SECRET_ACCESS_KEY",
}

LAKE_HELP = (
    "A directory, or s3://BUCKET[/PREFIX]. An S3 lake reads LAKE_S3_ENDPOINT_URL, "
    "LAKE_S3_REGION, LAKE_S3_ACCESS_KEY_ID and LAKE_S3_SECRET_ACCESS_KEY; unset "
    "credentials fall back to boto3's own (AWS_*). It needs the s3 extra "
    "(graflo-sources[s3])."
)


def open_lake(value: str, *, must_exist: bool = False) -> Lake:
    """The lake *value* names: ``s3://bucket[/prefix]`` or a directory.

    Raises:
        click.UsageError: An S3 URL without a bucket, or, with *must_exist*, a
            directory that does not exist.
    """
    if value.startswith("s3://"):
        from graflo.connections.sources import S3ConnConfig

        bucket, _, prefix = value.removeprefix("s3://").partition("/")
        if not bucket:
            raise click.UsageError(f"no bucket in --lake {value!r}")
        env = {field: os.environ.get(name) or None for field, name in S3_ENV.items()}
        config = S3ConnConfig(
            bucket=bucket,
            endpoint_url=env["endpoint_url"],
            region=env["region"],
            aws_access_key_id=env["aws_access_key_id"],
            aws_secret_access_key=env["aws_secret_access_key"],
        )
        return S3Lake.from_config(config, prefix=prefix)
    root = Path(value)
    if root.exists() and not root.is_dir():
        raise click.UsageError(f"--lake {value!r} is not a directory")
    if must_exist and not root.is_dir():
        raise click.UsageError(f"--lake {value!r} does not exist")
    return FileLake(root)


LAST = "last"


def _since(
    values: tuple[str, ...], connectors: list[str], last: dict[str, str]
) -> dict[str, str]:
    if LAST in values:
        if len(values) > 1:
            raise click.UsageError(f"--since {LAST} takes no other --since")
        return last
    marks: dict[str, str] = {}
    for value in values:
        name, sep, mark = value.partition("=")
        if sep and name in connectors:
            marks[name] = mark
        else:
            marks.update({c: value for c in connectors})
    return marks


class KitParam(click.ParamType):
    """``--kit``: a kit directory, or the name of a shipped kit."""

    name = "kit"

    def convert(
        self, value: Any, param: click.Parameter | None, ctx: click.Context | None
    ) -> Path:
        if isinstance(value, Path):
            return value
        try:
            return resolve_kit(value)
        except KitError as exc:
            self.fail(str(exc), param, ctx)


kit_option = click.option(
    "--kit",
    "kit_dir",
    required=True,
    type=KitParam(),
    help="A kit directory, or the name of a shipped kit (see `graflo-sources kits`).",
)


@click.group()
def main() -> None:
    """Land provider records and turn their text units into episodes."""


@main.command("kits")
def kits_command() -> None:
    """List the kits the package ships, one JSON line each; pass a name as --kit."""
    _write_jsonl((kit.summary() for kit in shipped_kits()), sys.stdout)


@main.command("check")
@kit_option
def check_command(kit_dir: Path) -> None:
    """Validate a kit; exit 1 on any problem."""
    problems = check_kit(load_kit(kit_dir))
    for problem in problems:
        click.echo(problem, err=True)
    sys.exit(1 if problems else 0)


@main.command("land")
@kit_option
@click.option("--base-url", required=True)
@click.option(
    "--token-env", default=None, help="Environment variable holding the bearer token."
)
@click.option("--lake", "lake_url", required=True, help=LAKE_HELP)
@click.option("--installation", required=True, help="Provider installation id.")
@click.option(
    "--since",
    multiple=True,
    help=(
        "Watermark to resume from: MARK, CONNECTOR=MARK, or last (each "
        "connector's newest whole read in the index)."
    ),
)
@click.option("--resume", default=None, help="Finish the run with this id.")
@click.option("--manifest", "manifest_key", default=None, help="Kit manifest key.")
@click.option(
    "--resource",
    "resources",
    multiple=True,
    help="Land only this resource; repeat for several. All by default.",
)
def land_command(
    kit_dir: Path,
    base_url: str,
    token_env: str | None,
    lake_url: str,
    installation: str,
    since: tuple[str, ...],
    resume: str | None,
    manifest_key: str | None,
    resources: tuple[str, ...],
) -> None:
    """Read the kit's API connectors, land each record once and index the run."""
    kit = load_kit(kit_dir)
    token = None
    if token_env is not None:
        token = os.environ.get(token_env)
        if not token:
            raise click.UsageError(f"{token_env} is not set")
    connectors = api_connectors(kit, manifest_key)
    landable = {resource for resource, _, _ in connectors}
    unknown = sorted(set(resources) - landable)
    if unknown:
        raise click.UsageError(
            f"kit {kit.name!r} has no API resource {', '.join(unknown)}; "
            f"it has {', '.join(sorted(landable))}"
        )
    watermarked = [c.name or c.hash for _, c, _ in connectors if c.watermark]
    lake = open_lake(lake_url)
    index = index_config(lake, installation, kit.name)
    last = since_last(index) if LAST in since else {}
    try:
        result = land(
            kit,
            ApiConnection(base_url=base_url, token=token),
            lake,
            installation=installation,
            since=_since(since, watermarked, last),
            resources=resources or None,
            manifest_key=manifest_key,
            resume=resume,
        )
    except UnknownRunError as exc:
        raise click.UsageError(str(exc)) from None
    click.echo(
        json.dumps(
            {
                "run_id": result.run_id,
                "read": len(result.records),
                "written": result.written,
                "high_water": result.high_water,
            },
            default=str,
        )
    )


@main.command("runs")
@kit_option
@click.option("--lake", "lake_url", required=True, help=LAKE_HELP)
@click.option("--installation", required=True, help="Provider installation id.")
def runs_command(kit_dir: Path, lake_url: str, installation: str) -> None:
    """List the kit's indexed runs for the installation, oldest first."""
    kit = load_kit(kit_dir)
    lake = open_lake(lake_url, must_exist=True)
    _write_jsonl(list_runs(index_config(lake, installation, kit.name)), sys.stdout)


@main.command("records")
@kit_option
@click.option("--lake", "lake_url", required=True, help=LAKE_HELP)
@click.option("--installation", required=True, help="Provider installation id.")
@click.option(
    "--run",
    "runs",
    multiple=True,
    help="The record versions this run wrote; repeat for several.",
)
@click.option(
    "--all", "every", is_flag=True, help="The current version of every record."
)
@click.option("--base-url", default=None, help="Fills {base_url} in permalinks.")
@click.option("--out", type=click.File("w"), default="-")
def records_command(
    kit_dir: Path,
    lake_url: str,
    installation: str,
    runs: tuple[str, ...],
    every: bool,
    base_url: str | None,
    out: TextIO,
) -> None:
    """Emit one SourceRecord record per text unit of the indexed records.

    The rendered text of HTML, Markdown and sectioned units is placed in the
    lake as part of the latest run named, or the latest run with ``--all``.
    """
    if every == bool(runs):
        raise click.UsageError("give --run RUN (one or more) or --all")
    kit = load_kit(kit_dir)
    lake = open_lake(lake_url, must_exist=True)
    config = index_config(lake, installation, kit.name)
    try:
        landed = landed_records(
            config,
            installation=installation,
            kit=kit.name,
            runs=None if every else runs,
        )
    except UnknownRunError as exc:
        raise click.UsageError(str(exc)) from None
    if not landed:
        return
    run_id = max(runs) if runs else max(run.run_id for run in list_runs(config))
    result = build_source_records(
        landed, kit.texts, lake, run_id=run_id, base_url=base_url
    )
    _write_jsonl(result.records, out)
    for skipped in result.skipped:
        click.echo(
            f"skipped {skipped.unit} at {skipped.lake_key}{skipped.lake_pointer}: "
            f"{skipped.reason}",
            err=True,
        )


@main.command("episodes")
@click.option("--lake", "lake_url", required=True, help=LAKE_HELP)
@click.option(
    "--records",
    "records_file",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--context-window", default=0, show_default=True, type=click.IntRange(min=0)
)
@click.option("--out", type=click.File("w"), default="-")
def episodes_command(
    lake_url: str, records_file: Path, context_window: int, out: TextIO
) -> None:
    """Build episodes from SourceRecord records, reading text from the lake."""
    records = [TextUnit.model_validate(row) for row in _read_jsonl(records_file)]
    episodes = build_episodes(
        records, open_lake(lake_url, must_exist=True), context_window=context_window
    )
    _write_jsonl(episodes, out)
