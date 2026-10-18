"""``graflo-sources``: land, emit SourceRecord records, build episodes -- no server needed.

::

    graflo-sources land --kit kits/example --base-url http://localhost:8790 \\
        --token-env EXAMPLE_SOURCE_TOKEN --lake ./lake --installation T-LARK01 \\
        --index landed.jsonl [--since MARK | --since CONNECTOR=MARK ...]
    graflo-sources records --kit kits/example --lake ./lake --index landed.jsonl \\
        --base-url http://localhost:8790 --out records.jsonl
    graflo-sources episodes --lake ./lake --records records.jsonl \\
        --context-window 3 --out episodes.jsonl

``land`` appends to the index and prints the new high-water marks; pass them
back with ``--since`` on the next run. With ``--authz PATH`` it also writes
the pull's authorization snapshot.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, TextIO

import click
from pydantic import BaseModel

from .access import build_snapshot, principal_by_email
from .episodes import build_episodes
from .kit import check_kit, load_kit
from .lake import FileLake
from .lander import ApiConnection, LandedRecord, api_connectors, land
from .records import SourceRecordRecord, build_source_records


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


def _since(values: tuple[str, ...], connectors: list[str]) -> dict[str, str]:
    marks: dict[str, str] = {}
    for value in values:
        name, sep, mark = value.partition("=")
        if sep and name in connectors:
            marks[name] = mark
        else:
            marks.update({c: value for c in connectors})
    return marks


@click.group()
def main() -> None:
    """Land provider records and turn their text units into episodes."""


@main.command("check")
@click.option(
    "--kit",
    "kit_dir",
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
)
def check_command(kit_dir: Path) -> None:
    """Validate a kit; exit 1 on any problem."""
    problems = check_kit(load_kit(kit_dir))
    for problem in problems:
        click.echo(problem, err=True)
    sys.exit(1 if problems else 0)


@main.command("land")
@click.option(
    "--kit",
    "kit_dir",
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
)
@click.option("--base-url", required=True)
@click.option(
    "--token-env", default=None, help="Environment variable holding the bearer token."
)
@click.option(
    "--lake",
    "lake_dir",
    required=True,
    type=click.Path(file_okay=False, path_type=Path),
)
@click.option("--installation", required=True, help="Provider installation id.")
@click.option(
    "--index",
    "index",
    required=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="JSON Lines file the landed records are appended to.",
)
@click.option(
    "--since", multiple=True, help="Watermark to resume from: MARK or CONNECTOR=MARK."
)
@click.option("--manifest", "manifest_key", default=None, help="Kit manifest key.")
@click.option(
    "--authz",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write this pull's authorization snapshot (JSON Lines); needs access.yaml.",
)
@click.option(
    "--holds-by-email",
    is_flag=True,
    help="Link each account to a principal by its email; only for verified emails.",
)
def land_command(
    kit_dir: Path,
    base_url: str,
    token_env: str | None,
    lake_dir: Path,
    installation: str,
    index: Path,
    since: tuple[str, ...],
    manifest_key: str | None,
    authz: Path | None,
    holds_by_email: bool,
) -> None:
    """Read the kit's API connectors and land each record once."""
    kit = load_kit(kit_dir)
    token = None
    if token_env is not None:
        token = os.environ.get(token_env)
        if not token:
            raise click.UsageError(f"{token_env} is not set")
    if authz is not None and kit.access is None:
        raise click.UsageError(f"kit {kit.name!r} has no access.yaml")
    watermarked = [
        c.name or c.hash for _, c, _ in api_connectors(kit, manifest_key) if c.watermark
    ]
    lake = FileLake(lake_dir)
    result = land(
        kit,
        ApiConnection(base_url=base_url, token=token),
        lake,
        installation=installation,
        since=_since(since, watermarked),
        manifest_key=manifest_key,
    )
    if authz is not None and kit.access is not None:
        snapshot = build_snapshot(
            result.records,
            kit.access,
            lake,
            provider=kit.provider,
            principal_of=principal_by_email if holds_by_email else None,
        )
        authz.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_jsonl(authz)
    index.parent.mkdir(parents=True, exist_ok=True)
    with index.open("a", encoding="utf-8") as out:
        _write_jsonl(result.records, out)
    click.echo(
        json.dumps(
            {
                "read": len(result.records),
                "written": result.written,
                "high_water": result.high_water,
            },
            default=str,
        )
    )


@main.command("records")
@click.option(
    "--kit",
    "kit_dir",
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
)
@click.option(
    "--lake",
    "lake_dir",
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
)
@click.option(
    "--index",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option("--base-url", default=None, help="Fills {base_url} in permalinks.")
@click.option("--out", type=click.File("w"), default="-")
def records_command(
    kit_dir: Path, lake_dir: Path, index: Path, base_url: str | None, out: TextIO
) -> None:
    """Emit one SourceRecord record per text unit of the landed records."""
    kit = load_kit(kit_dir)
    landed = [LandedRecord.model_validate(row) for row in _read_jsonl(index)]
    result = build_source_records(
        landed, kit.texts, FileLake(lake_dir), base_url=base_url
    )
    _write_jsonl(result.records, out)
    for skipped in result.skipped:
        click.echo(
            f"skipped {skipped.unit} at {skipped.lake_key}{skipped.lake_pointer}: "
            f"{skipped.reason}",
            err=True,
        )


@main.command("episodes")
@click.option(
    "--lake",
    "lake_dir",
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
)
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
    lake_dir: Path, records_file: Path, context_window: int, out: TextIO
) -> None:
    """Build episodes from SourceRecord records, reading text from the lake."""
    records = [
        SourceRecordRecord.model_validate(row) for row in _read_jsonl(records_file)
    ]
    episodes = build_episodes(
        records, FileLake(lake_dir), context_window=context_window
    )
    _write_jsonl(episodes, out)
