"""An S3 client over a dict, for the lakes the tests build."""

from __future__ import annotations

import io
from typing import Any

from botocore.exceptions import ClientError


def _error(status: int, code: str) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": code},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "S3",
    )


class FakeS3:
    """The S3 calls a lake makes: conditional puts, ranged gets, deletes."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **extra: Any) -> dict:
        if extra.get("IfNoneMatch") == "*" and (Bucket, Key) in self.objects:
            raise _error(412, "PreconditionFailed")
        self.objects[(Bucket, Key)] = Body
        return {}

    def get_object(self, *, Bucket: str, Key: str, **extra: Any) -> dict:
        if (Bucket, Key) not in self.objects:
            raise _error(404, "NoSuchKey")
        data = self.objects[(Bucket, Key)]
        if "Range" in extra:
            first, _, last = extra["Range"].removeprefix("bytes=").partition("-")
            data = data[int(first) : int(last) + 1]
        return {"Body": io.BytesIO(data)}

    def delete_object(self, *, Bucket: str, Key: str) -> dict:
        self.objects.pop((Bucket, Key), None)
        return {}
