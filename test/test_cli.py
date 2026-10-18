"""The CLI runs land -> records -> episodes without a server."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from graflo_sources.cli import main
from graflo_sources.emulator.testing import LiveEmulator

from .conftest import INSTALLATION, KITS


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
