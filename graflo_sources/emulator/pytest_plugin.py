"""Pytest fixtures for the emulator.

Enable with ``pytest_plugins = ["graflo_sources.emulator.pytest_plugin"]`` in a
``conftest.py`` and override ``emulator_world`` with the world to serve; each
test gets a fresh one.

* ``emulator_app`` -- the app over ``emulator_world``.
* ``emulator_client`` -- a ``TestClient`` over it, in process.
* ``live_emulator`` -- the same app on a free local port, for clients that
  need a real socket (``requests``-based readers).
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from .app import create_app
from .testing import LiveEmulator
from .testing import live_emulator as _serve
from .world import World


@pytest.fixture
def emulator_world() -> World:
    """The world to serve; a ``conftest.py`` overrides it (``load_world(path)``)."""
    raise pytest.UsageError("override the emulator_world fixture with a World")


@pytest.fixture
def emulator_app(emulator_world: World) -> FastAPI:
    """The emulator app over ``emulator_world``."""
    return create_app(emulator_world)


@pytest.fixture
def emulator_client(emulator_app: FastAPI) -> Iterator[TestClient]:
    """An in-process client of ``emulator_app``."""
    with TestClient(emulator_app) as client:
        yield client


@pytest.fixture
def live_emulator(emulator_app: FastAPI) -> Iterator[LiveEmulator]:
    """``emulator_app`` served on a free local port."""
    with _serve(emulator_app) as live:
        yield live
