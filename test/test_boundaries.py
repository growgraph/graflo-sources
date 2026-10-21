"""Import boundaries: the emulator stands alone; the library never imports SchemaCast or the server."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import graflo_sources

PACKAGE = Path(graflo_sources.__file__).resolve().parent


def _loaded_after(statement: str) -> set[str]:
    code = f"import sys; {statement}; print('\\n'.join(sorted(sys.modules)))"
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    return {name.split(".")[0] for name in out.stdout.split()}


def test_the_emulator_imports_neither_graflo_nor_the_server() -> None:
    loaded = _loaded_after(
        "import graflo_sources.emulator.app, graflo_sources.emulator.pytest_plugin"
    )
    assert "graflo" not in loaded
    assert "graflo_server" not in loaded


def test_no_module_imports_schemacast_or_the_server() -> None:
    for path in PACKAGE.rglob("*.py"):
        text = path.read_text()
        for name in ("schemacast", "graflo_server"):
            assert f"import {name}" not in text and f"from {name}" not in text, path


def test_access_stays_native_no_zone_concept_in_the_package_or_kits() -> None:
    roots = [PACKAGE, PACKAGE.parent / "kits"]
    for root in roots:
        for path in root.rglob("*"):
            if path.suffix not in {".py", ".yaml"}:
                continue
            for number, line in enumerate(path.read_text().splitlines(), 1):
                lowered = line.lower().replace("astimezone", "").replace("timezone", "")
                lowered = lowered.replace("time zone", "").replace("without a zone", "")
                lowered = lowered.replace("carry a zone", "")
                assert "zone" not in lowered, f"{path}:{number}: {line.strip()}"
