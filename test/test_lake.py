from __future__ import annotations

import io
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError

from graflo_sources.lake import (
    FileLake,
    Lake,
    LakeAccessError,
    LakeConflictError,
    MemoryLake,
    S3Lake,
)


def _error(status: int, code: str) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": code},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "S3",
    )


class FakeS3:
    """The three S3 calls a lake makes, over a dict; ``conditional`` mimics a
    server that honours ``If-None-Match``."""

    def __init__(self, *, conditional: bool = True) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.conditional = conditional
        self.puts: list[dict[str, Any]] = []
        self.race: bytes | None = None
        self.deny_read = False
        self.deny_write = False
        self.conflicts = 0  # 409s to answer before writing

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **extra: Any) -> dict:
        self.puts.append({"Key": Key, **extra})
        if self.deny_write:
            raise _error(403, "AccessDenied")
        if "IfNoneMatch" in extra and not self.conditional:
            raise _error(501, "NotImplemented")
        if self.conflicts:
            self.conflicts -= 1
            raise _error(409, "ConditionalRequestConflict")
        if self.race is not None:  # another writer got there between read and put
            self.objects[(Bucket, Key)], self.race = self.race, None
        if extra.get("IfNoneMatch") == "*" and (Bucket, Key) in self.objects:
            raise _error(412, "PreconditionFailed")
        self.objects[(Bucket, Key)] = Body
        return {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        if self.deny_read:
            raise _error(403, "AccessDenied")
        if (Bucket, Key) not in self.objects:
            raise _error(404, "NoSuchKey")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def head_object(self, *, Bucket: str, Key: str) -> dict:
        if self.deny_read:
            raise _error(403, "403")
        if (Bucket, Key) not in self.objects:
            raise _error(404, "404")
        return {}


@pytest.fixture(params=["file", "memory", "s3"])
def lake(request: pytest.FixtureRequest, tmp_path: Path) -> Lake:
    if request.param == "s3":
        return S3Lake(FakeS3(), "lakes", prefix="acme")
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


def test_an_s3_lake_keeps_keys_under_its_prefix_and_writes_conditionally() -> None:
    client = FakeS3()
    lake = S3Lake(client, "lakes", prefix="/acme/raw/")
    assert lake.put("lake/a.json", b"x") == "lake/a.json"
    assert client.objects == {("lakes", "acme/raw/lake/a.json"): b"x"}
    assert client.puts == [{"Key": "acme/raw/lake/a.json", "IfNoneMatch": "*"}]
    lake.put("lake/a.json", b"x")
    assert len(client.puts) == 1  # the same bytes: read, not written
    assert S3Lake(client, "lakes").exists("acme/raw/lake/a.json")


def test_an_s3_writer_that_loses_a_race_is_told_apart_by_its_bytes() -> None:
    client = FakeS3()
    lake = S3Lake(client, "lakes")
    client.race = b"theirs"
    with pytest.raises(LakeConflictError):
        lake.put("lake/a.json", b"mine")
    client.race = b"same"
    assert lake.put("lake/b.json", b"same") == "lake/b.json"


def test_a_server_without_conditional_writes_is_written_plainly() -> None:
    client = FakeS3(conditional=False)
    lake = S3Lake(client, "lakes")
    lake.put("lake/a.json", b"x")
    lake.put("lake/b.json", b"y")
    assert lake.get("lake/b.json") == b"y"
    assert [p.get("IfNoneMatch") for p in client.puts] == ["*", None, None]


def test_other_s3_errors_are_raised() -> None:
    class Broken(FakeS3):
        def get_object(self, *, Bucket: str, Key: str) -> dict:
            raise _error(400, "InvalidRequest")

    with pytest.raises(ClientError):
        S3Lake(Broken(), "lakes").put("lake/a.json", b"x")
    with pytest.raises(ValueError):
        S3Lake(FakeS3(), "")


def test_a_refused_read_is_unknown_and_the_conditional_put_decides() -> None:
    client = FakeS3()
    lake = S3Lake(client, "lakes")
    client.deny_read = True
    assert lake.put("lake/a.json", b"x") == "lake/a.json"  # absent after all
    with pytest.raises(LakeAccessError, match="cannot be read to compare"):
        lake.put("lake/a.json", b"x")  # present, but unreadable
    with pytest.raises(LakeAccessError, match="cannot tell whether it exists"):
        lake.exists("lake/a.json")
    with pytest.raises(LakeAccessError, match="read was refused"):
        lake.get("lake/a.json")
    client.deny_write = True
    with pytest.raises(LakeAccessError, match="write was refused"):
        lake.put("lake/b.json", b"y")


def test_an_unreadable_key_is_never_written_without_the_condition() -> None:
    client = FakeS3(conditional=False)
    client.deny_read = True
    with pytest.raises(LakeAccessError, match="could be overwritten"):
        S3Lake(client, "lakes").put("lake/a.json", b"x")
    assert client.objects == {}


def test_a_conditional_write_conflict_is_compared_once_more() -> None:
    client = FakeS3()
    lake = S3Lake(client, "lakes")
    client.conflicts = 1
    assert lake.put("lake/a.json", b"x") == "lake/a.json"  # absent: written on retry
    assert client.objects[("lakes", "lake/a.json")] == b"x"
    client.conflicts = 2
    with pytest.raises(LakeAccessError, match="kept conflicting"):
        lake.put("lake/b.json", b"y")

    class Raced(FakeS3):
        def put_object(
            self, *, Bucket: str, Key: str, Body: bytes, **extra: Any
        ) -> dict:
            self.objects[(Bucket, Key)] = b"theirs"
            raise _error(409, "ConditionalRequestConflict")

    with pytest.raises(LakeConflictError):
        S3Lake(Raced(), "lakes").put("lake/c.json", b"mine")


@pytest.mark.s3
def test_a_live_s3_lake_is_write_once() -> None:
    """Against a live S3 API: SeaweedFS on :8333 by default, or the LAKE_S3_* variables."""
    from graflo.connections.sources import S3GeneralizedConnConfig

    config = S3GeneralizedConnConfig(
        bucket=os.environ.get("LAKE_S3_BUCKET", "graflo-sources-test"),
        endpoint_url=os.environ.get("LAKE_S3_ENDPOINT_URL", "http://localhost:8333"),
        region=os.environ.get("LAKE_S3_REGION", "us-east-1"),
        aws_access_key_id=os.environ.get("LAKE_S3_ACCESS_KEY_ID", "any"),
        aws_secret_access_key=os.environ.get("LAKE_S3_SECRET_ACCESS_KEY", "any"),
    )
    lake = S3Lake.from_config(config, prefix=f"test-{uuid.uuid4().hex}")
    try:
        lake.client.create_bucket(Bucket=lake.bucket)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in (
            "BucketAlreadyOwnedByYou",
            "BucketAlreadyExists",
        ):
            raise
    assert not lake.exists("lake/a.json")
    assert lake.put("lake/a.json", b"one") == "lake/a.json"
    assert lake.put("lake/a.json", b"one") == "lake/a.json"
    with pytest.raises(LakeConflictError):
        lake.put("lake/a.json", b"two")
    assert lake.get("lake/a.json") == b"one" and lake.exists("lake/a.json")
    with pytest.raises(KeyError):
        lake.get("lake/none.json")
