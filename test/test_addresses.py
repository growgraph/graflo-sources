from __future__ import annotations

import re
from pathlib import Path

import graflo_sources

#: String handling of a lake address: splitting, slicing or prefix tests.
_PARSED = re.compile(
    r"lake_key\)?\s*\.\s*(r?split|r?partition|startswith|endswith|removeprefix|removesuffix)"
    r"|lake_key\s*\["
)


def test_no_module_parses_a_lake_address() -> None:
    package = Path(graflo_sources.__file__).parent
    parsing = [
        f"{path.relative_to(package)}:{number}"
        for path in sorted(package.rglob("*.py"))
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if _PARSED.search(line)
    ]
    assert parsing == []
