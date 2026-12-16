from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

import pytest
from graflo.lake import MemoryLake

from graflo_sources.emulator.testing import LiveEmulator
from graflo_sources.emulator.world import World, load_world
from graflo_sources.kit import Kit, load_kit
from graflo_sources.lander import LandResult

pytest_plugins = ["graflo_sources.emulator.pytest_plugin"]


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


class Landing(NamedTuple):
    """One landing a module's tests share; a test reads it through :meth:`copy`."""

    live: LiveEmulator
    result: LandResult
    lake: MemoryLake

    def copy(self) -> Landing:
        """The same landing over a lake of its own, so a test's writes stay its own."""
        lake = MemoryLake()
        lake.objects = dict(self.lake.objects)
        return self._replace(lake=lake)
