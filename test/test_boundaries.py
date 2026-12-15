"""Import boundaries: the emulator stands alone; the library imports only what it declares."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from importlib.metadata import packages_distributions, requires
from pathlib import Path

import graflo_sources

PACKAGE = Path(graflo_sources.__file__).resolve().parent


def _loaded_after(statement: str) -> set[str]:
    code = f"import sys; {statement}; print('\\n'.join(sorted(sys.modules)))"
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    return {name.split(".")[0] for name in out.stdout.split()}


def test_the_emulator_imports_no_graflo() -> None:
    loaded = _loaded_after(
        "import graflo_sources.emulator.app, graflo_sources.emulator.pytest_plugin"
    )
    assert "graflo" not in loaded


def _declared_distributions() -> set[str]:
    """Runtime and extra dependencies, normalized."""
    names = (
        re.split(r"[\s<>=!~;\[]", req, maxsplit=1)[0]
        for req in requires("graflo-sources") or []
    )
    return {re.sub(r"[-_.]+", "-", name).lower() for name in names}


def _top_level_imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_every_module_imports_only_the_stdlib_or_a_declared_dependency() -> None:
    declared = _declared_distributions()
    providers = packages_distributions()
    # The pytest plugin is loaded by pytest, so pytest is always there.
    allowed = {"graflo_sources", "__future__", "pytest", *sys.stdlib_module_names}
    for path in PACKAGE.rglob("*.py"):
        for name in _top_level_imports(path) - allowed:
            # An editable install may not report its import name; it is then the distribution name.
            dists = {
                re.sub(r"[-_.]+", "-", d).lower() for d in providers.get(name, [name])
            }
            assert dists & declared, f"{path}: imports undeclared {name}"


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
