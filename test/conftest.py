from __future__ import annotations

import shutil
from pathlib import Path
from typing import NamedTuple

import pytest
from graflo.lake import MemoryLake

from graflo_sources.emulator.state import EmulatorSnapshot
from graflo_sources.emulator.testing import LiveEmulator
from graflo_sources.emulator.world import World, load_world
from graflo_sources.index import RUNS_PREFIX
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
    """One landing a module's tests share; a test reads it through :meth:`copy`.

    A module builds it in a fixture named ``shared_ada``; the tests that use
    it run on one xdist worker (``--dist loadgroup``), so it is landed once.
    """

    live: LiveEmulator
    result: LandResult
    lake: MemoryLake
    state: EmulatorSnapshot

    @classmethod
    def of(cls, live: LiveEmulator, result: LandResult, lake: MemoryLake) -> Landing:
        """*result*, landed into *lake* from *live*, with the emulator as it left it."""
        return cls(live, result, lake, live.emulator.snapshot())

    def copy(self) -> Landing:
        """The landing as it ended, over a lake and run index of its own, the emulator put back.

        A test may move the clock, post or land again: no other test sees it.
        """
        self.live.emulator.restore(self.state)
        lake = MemoryLake()
        lake.objects = dict(self.lake.objects)
        index = self.lake.tables_root(RUNS_PREFIX)
        if index.exists():
            shutil.copytree(index, lake.tables_root(RUNS_PREFIX))
        return self._replace(lake=lake)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Run a module's tests on a shared landing on one worker, so it lands once."""
    for item in items:
        if isinstance(item, pytest.Function) and "shared_ada" in item.fixturenames:
            item.add_marker(pytest.mark.xdist_group(item.module.__name__))
