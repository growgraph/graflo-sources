from __future__ import annotations

from pathlib import Path

import pytest

from graflo_sources.kit import Kit, load_kit

pytest_plugins = ["graflo_sources.emulator.pytest_plugin"]

KITS = Path(__file__).resolve().parent.parent / "kits"
INSTALLATION = "T-LARK01"


@pytest.fixture
def example_kit() -> Kit:
    return load_kit(KITS / "example")


SLACK_INSTALLATION = "T0KESTREL"


@pytest.fixture
def slack_kit() -> Kit:
    return load_kit(KITS / "slack")
