from __future__ import annotations

from pathlib import Path

import pytest

from graflo_sources.emulator.world import World, load_world
from graflo_sources.kit import Kit, load_kit

pytest_plugins = ["graflo_sources.emulator.pytest_plugin"]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-s3",
        action="store_true",
        help="Run the tests marked s3, against a live S3 API (LAKE_S3_* variables).",
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    if config.getoption("--run-s3"):
        return
    skip = pytest.mark.skip(reason="needs a live S3 API; pass --run-s3")
    for item in items:
        if item.get_closest_marker("s3") is not None:
            item.add_marker(skip)


KITS = Path(__file__).resolve().parent.parent / "kits"
WORLDS = Path(__file__).resolve().parent / "worlds"
INSTALLATION = "T-LARK01"


@pytest.fixture
def emulator_world() -> World:
    return load_world(WORLDS / "base.yaml")


@pytest.fixture
def example_kit() -> Kit:
    return load_kit(KITS / "example")


SLACK_INSTALLATION = "T0ORCHARD"


@pytest.fixture
def slack_kit() -> Kit:
    return load_kit(KITS / "slack")
