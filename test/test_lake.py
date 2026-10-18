from __future__ import annotations

from pathlib import Path

import pytest

from graflo_sources.lake import FileLake, Lake, LakeConflictError, MemoryLake


@pytest.fixture(params=["file", "memory"])
def lake(request: pytest.FixtureRequest, tmp_path: Path) -> Lake:
    return FileLake(tmp_path) if request.param == "file" else MemoryLake()


def test_a_payload_reads_back_from_its_address(lake: Lake) -> None:
    address = lake.put("lake/a/b.json", b"{}")
    assert lake.get(address) == b"{}"
    assert lake.exists("lake/a/b.json")


def test_the_same_payload_twice_is_a_no_op(lake: Lake) -> None:
    first = lake.put("lake/a/b.json", b"one")
    assert lake.put("lake/a/b.json", b"one") == first


def test_a_different_payload_under_a_key_is_refused(lake: Lake) -> None:
    lake.put("lake/a/b.json", b"one")
    with pytest.raises(LakeConflictError):
        lake.put("lake/a/b.json", b"two")
    assert lake.get("lake/a/b.json") == b"one"


@pytest.mark.parametrize("key", ["", "/abs", "lake/../x", "lake//x", "lake/x/"])
def test_keys_that_escape_or_are_empty_are_refused(lake: Lake, key: str) -> None:
    with pytest.raises(ValueError):
        lake.put(key, b"x")


def test_an_absent_address_raises_key_error(lake: Lake) -> None:
    with pytest.raises(KeyError):
        lake.get("lake/none.json")


def test_a_file_lake_leaves_no_temporary_files(tmp_path: Path) -> None:
    lake = FileLake(tmp_path)
    lake.put("lake/a.json", b"x")
    lake.put("lake/a.json", b"x")
    assert sorted(p.name for p in (tmp_path / "lake").iterdir()) == ["a.json"]
