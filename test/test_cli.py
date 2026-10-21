"""The CLI runs land -> records -> episodes without a server."""

from __future__ import annotations

import json
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from graflo_sources.cli import main, open_lake
from graflo_sources.emulator.testing import LiveEmulator
from graflo_sources.lake import FileLake, S3Lake

from .conftest import INSTALLATION, KITS
from .test_lake import FakeS3


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_land_records_and_episodes_chain_through_files(
    live_emulator: LiveEmulator, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXAMPLE_SOURCE_TOKEN", "emu-bruno")
    runner = CliRunner()
    kit = str(KITS / "example")
    lake, index = tmp_path / "lake", tmp_path / "landed.jsonl"
    land = [
        "land",
        "--kit",
        kit,
        "--base-url",
        live_emulator.base_url,
        "--token-env",
        "EXAMPLE_SOURCE_TOKEN",
        "--lake",
        str(lake),
        "--installation",
        INSTALLATION,
        "--index",
        str(index),
    ]
    first = runner.invoke(main, land)
    assert first.exit_code == 0, first.output
    summary = json.loads(first.output)
    assert summary["written"] == summary["read"] > 0
    mark = summary["high_water"]["example_messages"]

    again = runner.invoke(main, [*land, "--since", f"example_messages={mark}"])
    assert json.loads(again.output)["written"] == 0

    records = tmp_path / "records.jsonl"
    result = runner.invoke(
        main,
        [
            "records",
            "--kit",
            kit,
            "--lake",
            str(lake),
            "--index",
            str(index),
            "--out",
            str(records),
        ],
    )
    assert result.exit_code == 0, result.output
    ids = [r["source_record_id"] for r in _lines(records)]
    assert ids and not any(i.startswith("example:C201:") for i in ids)

    episodes = tmp_path / "episodes.jsonl"
    result = runner.invoke(
        main,
        [
            "episodes",
            "--lake",
            str(lake),
            "--records",
            str(records),
            "--context-window",
            "2",
            "--out",
            str(episodes),
        ],
    )
    assert result.exit_code == 0, result.output
    built = {e["source_id"]: e for e in _lines(episodes)}
    assert [c["source_id"] for c in built["example:C200:M3"]["context"]] == [
        "example:C200:M1",
        "example:C200:M2",
    ]


def test_land_refuses_an_unset_token_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NO_SUCH_TOKEN", raising=False)
    result = CliRunner().invoke(
        main,
        [
            "land",
            "--kit",
            str(KITS / "example"),
            "--base-url",
            "http://127.0.0.1:9",
            "--token-env",
            "NO_SUCH_TOKEN",
            "--lake",
            str(tmp_path),
            "--installation",
            INSTALLATION,
            "--index",
            str(tmp_path / "i.jsonl"),
        ],
    )
    assert result.exit_code != 0
    assert "NO_SUCH_TOKEN is not set" in result.output


def test_check_passes_the_example_kit() -> None:
    assert (
        CliRunner().invoke(main, ["check", "--kit", str(KITS / "example")]).exit_code
        == 0
    )


def test_an_s3_url_opens_an_s3_lake_configured_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LAKE_S3_ENDPOINT_URL", "http://127.0.0.1:8333")
    monkeypatch.setenv("LAKE_S3_REGION", "us-east-1")
    monkeypatch.setenv("LAKE_S3_ACCESS_KEY_ID", "fixture")
    monkeypatch.setenv("LAKE_S3_SECRET_ACCESS_KEY", "fixture")
    lake = open_lake("s3://lakes/acme/raw")
    assert isinstance(lake, S3Lake)
    assert (lake.bucket, lake.prefix) == ("lakes", "acme/raw/")
    assert lake.client.meta.endpoint_url == "http://127.0.0.1:8333"
    assert isinstance(open_lake(str(tmp_path / "new")), FileLake)
    with pytest.raises(click.UsageError, match="no bucket"):
        open_lake("s3:///prefix")
    with pytest.raises(click.UsageError, match="does not exist"):
        open_lake(str(tmp_path / "absent"), must_exist=True)


def test_land_and_records_run_over_an_s3_lake(
    live_emulator: LiveEmulator, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeS3()
    monkeypatch.setattr(
        S3Lake,
        "from_config",
        classmethod(
            lambda cls, config, *, bucket=None, prefix="": cls(
                client, config.bucket or "", prefix
            )
        ),
    )
    monkeypatch.setenv("EXAMPLE_SOURCE_TOKEN", "emu-bruno")
    runner = CliRunner()
    index, records = tmp_path / "landed.jsonl", tmp_path / "records.jsonl"
    common = ["--kit", str(KITS / "example"), "--lake", "s3://lakes/acme"]
    landed = runner.invoke(
        main,
        [
            "land",
            *common,
            "--base-url",
            live_emulator.base_url,
            "--token-env",
            "EXAMPLE_SOURCE_TOKEN",
            "--installation",
            INSTALLATION,
            "--index",
            str(index),
        ],
    )
    assert landed.exit_code == 0, landed.output
    assert client.objects and all(
        bucket == "lakes" and key.startswith("acme/lake/")
        for bucket, key in client.objects
    )
    result = runner.invoke(
        main, ["records", *common, "--index", str(index), "--out", str(records)]
    )
    assert result.exit_code == 0, result.output
    assert _lines(records)


def _land_args(tmp_path: Path, kit: str, *extra: str) -> list[str]:
    return [
        "land",
        "--kit",
        str(KITS / kit),
        "--base-url",
        "http://127.0.0.1:9",
        "--lake",
        str(tmp_path / "lake"),
        "--installation",
        INSTALLATION,
        "--index",
        str(tmp_path / "i.jsonl"),
        *extra,
    ]


def test_land_refuses_an_unknown_resource(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        main, _land_args(tmp_path, "jira", "--resource", "isues")
    )
    assert result.exit_code == 2
    assert "no API resource isues" in result.output


def test_land_takes_no_authorization_options(tmp_path: Path) -> None:
    for option in ("--authz", "--holds-by-email"):
        result = CliRunner().invoke(main, [*_land_args(tmp_path, "jira"), option])
        assert result.exit_code == 2 and "No such option" in result.output
