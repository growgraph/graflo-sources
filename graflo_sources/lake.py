"""The lake: immutable, addressable storage for landed records and unit texts.

A key is written once. Writing the same bytes again is a no-op; writing
different bytes under an existing key is refused. Beside the keys, a lake
hosts graph-tables stores (:meth:`Lake.tables_root`), such as the index of
what each run landed.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import weakref
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from graflo.connections.sources import FilesConnConfig, S3ConnConfig


class LakeConflictError(RuntimeError):
    """A key already holds a different payload."""


@runtime_checkable
class Lake(Protocol):
    """Write-once object storage, addressed by key."""

    def put(self, key: str, data: bytes) -> str:
        """Store *data* under *key* and return its address.

        Raises:
            LakeConflictError: *key* already holds different bytes.
        """
        ...

    def get(self, address: str) -> bytes:
        """Return the bytes at *address*.

        Raises:
            KeyError: Nothing is stored there.
        """
        ...

    def exists(self, key: str) -> bool:
        """Whether *key* holds a payload."""
        ...

    def tables_root(self, path: str) -> str | Path | FilesConnConfig:
        """Where the graph-tables store at *path* in this lake lives.

        *path* is a key prefix the lake's records do not use.
        """
        ...


def _check_key(key: str) -> PurePosixPath:
    """A relative key of non-empty segments, none ``.`` or ``..``."""
    if not key or any(s in {"", ".", ".."} for s in key.split("/")):
        raise ValueError(f"invalid lake key: {key!r}")
    return PurePosixPath(key)


class FileLake:
    """A lake in a local directory; the address of a payload is its key."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        return self.root.joinpath(*_check_key(key).parts)

    def put(self, key: str, data: bytes) -> str:
        """Store *data* under *key* once; see :class:`Lake`."""
        target = self._path(key)
        if target.exists():
            if target.read_bytes() != data:
                raise LakeConflictError(f"lake key {key!r} holds a different payload")
            return key
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".put-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            try:
                # A hard link fails if the key appeared meanwhile: never overwrite.
                os.link(tmp, target)
            except FileExistsError:
                if target.read_bytes() != data:
                    raise LakeConflictError(
                        f"lake key {key!r} holds a different payload"
                    ) from None
        finally:
            os.unlink(tmp)
        return key

    def get(self, address: str) -> bytes:
        """Return the bytes at *address*; see :class:`Lake`."""
        target = self._path(address)
        if not target.is_file():
            raise KeyError(address)
        return target.read_bytes()

    def exists(self, key: str) -> bool:
        """Whether *key* holds a payload."""
        return self._path(key).is_file()

    def tables_root(self, path: str) -> Path:
        """The directory under the lake's root; see :class:`Lake`."""
        return self._path(path).absolute()


class MemoryLake:
    """A lake in a dict, for tests and dry runs.

    Its graph-tables stores live in a temporary directory of its own, removed
    with the lake.
    """

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self._tables: Path | None = None

    def put(self, key: str, data: bytes) -> str:
        """Store *data* under *key* once; see :class:`Lake`."""
        _check_key(key)
        held = self.objects.get(key)
        if held is not None and held != data:
            raise LakeConflictError(f"lake key {key!r} holds a different payload")
        self.objects[key] = data
        return key

    def get(self, address: str) -> bytes:
        """Return the bytes at *address*; see :class:`Lake`."""
        return self.objects[address]

    def exists(self, key: str) -> bool:
        """Whether *key* holds a payload."""
        return key in self.objects

    def tables_root(self, path: str) -> Path:
        """A directory of the lake's own; see :class:`Lake`."""
        if self._tables is None:
            self._tables = Path(tempfile.mkdtemp(prefix="memory-lake-"))
            weakref.finalize(self, shutil.rmtree, self._tables, True)
        return self._tables.joinpath(*_check_key(path).parts)


class LakeAccessError(RuntimeError):
    """The lake refused a read or write, so write-once cannot be decided."""


class _Unknown:
    """A key the lake would not let us read: it may or may not exist."""


_UNKNOWN = _Unknown()


class S3Lake:
    """A lake in an S3 bucket, under an optional key prefix; the address is the key.

    A put first reads the key: the same bytes are a no-op, different bytes a
    :class:`LakeConflictError`. A new key is written with ``If-None-Match: *``,
    so a writer racing on it is caught by the server's ``412`` and compared; a
    ``409 ConditionalRequestConflict`` (a concurrent conditional write) is
    compared once more. A read refused with ``403`` leaves the key unknown,
    not absent: the conditional put decides, and a key that exists but cannot
    be read raises :class:`LakeAccessError`, as does a refused put. A server
    that answers the condition with ``501 Not Implemented`` is written to
    without it (never over an unreadable key); there, two writers racing on
    one new key are not told apart. A server that ignores ``If-None-Match``
    is not detected: it is as safe as its read before the put.

    :meth:`from_config` needs boto3: install ``graflo-sources[s3]``.

    Args:
        client: A boto3 S3 client (or one with its ``put_object``,
            ``get_object`` and ``head_object``).
        bucket: The bucket.
        prefix: Prepended to every key, as a folder: ``lakes/acme`` holds key
            ``lake/x`` at ``lakes/acme/lake/x``.
    """

    def __init__(
        self,
        client: Any,
        bucket: str,
        prefix: str = "",
        *,
        config: S3ConnConfig | None = None,
    ) -> None:
        if not bucket:
            raise ValueError("an S3 lake needs a bucket")
        self.client = client
        self.bucket = bucket
        self.prefix = prefix.strip("/") + "/" if prefix.strip("/") else ""
        self.conditional = True
        self.config = config

    @classmethod
    def from_config(
        cls,
        config: S3ConnConfig,
        *,
        bucket: str | None = None,
        prefix: str = "",
    ) -> S3Lake:
        """An S3 lake over GraFlo's S3 connection config; *bucket* overrides its default.

        Raises:
            ValueError: No bucket is given or configured.
        """
        from graflo.object_storage.s3_client import boto3_s3_client

        return cls(
            boto3_s3_client(config),
            bucket or config.bucket or "",
            prefix,
            config=config,
        )

    def tables_root(self, path: str) -> FilesConnConfig:
        """The ``s3://`` root under the lake's prefix, with its endpoint and keys.

        A lake built on a bare client gives no endpoint or keys: the store
        then reads boto3's own.
        """
        from graflo.connections.sources import FilesConnConfig

        root = f"s3://{self.bucket}/{self._object(path)}"
        config = self.config
        if config is None:
            return FilesConnConfig(root=root)
        return FilesConnConfig(
            root=root,
            endpoint_url=config.endpoint_url,
            region=config.region,
            access_key_id=config.aws_access_key_id,
            secret_access_key=config.aws_secret_access_key,
        )

    def _object(self, key: str) -> str:
        return self.prefix + str(_check_key(key))

    def _probe(self, key: str) -> bytes | None | _Unknown:
        """The bytes at *key*, ``None`` when absent, unknown when refused."""
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self._object(key))
        except Exception as exc:
            if _missing(exc):
                return None
            if _s3_status(exc) == 403:
                return _UNKNOWN
            raise
        return response["Body"].read()

    def _compare(self, key: str, data: bytes, held: bytes | None | _Unknown) -> str:
        if isinstance(held, bytes):
            if held != data:
                raise LakeConflictError(f"lake key {key!r} holds a different payload")
            return key
        if held is None:
            raise LakeAccessError(
                f"lake key {key!r}: the server refused the write but holds nothing"
            )
        raise LakeAccessError(
            f"lake key {key!r} exists and cannot be read to compare (access denied)"
        )

    def _write(self, key: str, data: bytes, *, readable: bool, retried: bool) -> str:
        extra: dict[str, str] = {"IfNoneMatch": "*"} if self.conditional else {}
        try:
            self.client.put_object(
                Bucket=self.bucket, Key=self._object(key), Body=data, **extra
            )
        except Exception as exc:
            status, code = _s3_status(exc), _s3_code(exc)
            if status == 412 or code == "PreconditionFailed":
                return self._compare(key, data, self._probe(key))
            if status == 409 or code == "ConditionalRequestConflict":
                held = self._probe(key)
                if held is None and not retried:
                    return self._write(key, data, readable=readable, retried=True)
                if held is None:
                    raise LakeAccessError(
                        f"lake key {key!r}: concurrent writes kept conflicting"
                    ) from None
                return self._compare(key, data, held)
            if self.conditional and (status == 501 or code == "NotImplemented"):
                if not readable:
                    raise LakeAccessError(
                        f"lake key {key!r}: the server takes no conditional write "
                        "and the key cannot be read, so it could be overwritten"
                    ) from None
                self.conditional = False
                return self._write(key, data, readable=readable, retried=retried)
            if status == 403:
                raise LakeAccessError(
                    f"lake key {key!r}: the write was refused (access denied)"
                ) from None
            raise
        return key

    def put(self, key: str, data: bytes) -> str:
        """Store *data* under *key* once; see :class:`Lake`.

        Raises:
            LakeConflictError: *key* holds different bytes.
            LakeAccessError: The lake refused the write, or holds the key and
                refused to show it.
        """
        held = self._probe(key)
        if isinstance(held, bytes):
            return self._compare(key, data, held)
        return self._write(key, data, readable=held is None, retried=False)

    def get(self, address: str) -> bytes:
        """Return the bytes at *address*; see :class:`Lake`.

        Raises:
            LakeAccessError: The read was refused.
        """
        held = self._probe(address)
        if held is None:
            raise KeyError(address)
        if isinstance(held, _Unknown):
            raise LakeAccessError(f"lake key {address!r}: the read was refused")
        return held

    def exists(self, key: str) -> bool:
        """Whether *key* holds a payload.

        Raises:
            LakeAccessError: The lake refused to say (``403``); it is not
                reported absent.
        """
        try:
            self.client.head_object(Bucket=self.bucket, Key=self._object(key))
        except Exception as exc:
            if _missing(exc):
                return False
            if _s3_status(exc) == 403:
                raise LakeAccessError(
                    f"lake key {key!r}: cannot tell whether it exists (access denied)"
                ) from None
            raise
        return True


def _missing(exc: BaseException) -> bool:
    return _s3_status(exc) == 404 or _s3_code(exc) in ("NoSuchKey", "NotFound", "404")


def _s3_error(exc: BaseException) -> dict[str, Any]:
    response = getattr(exc, "response", None)
    return response if isinstance(response, dict) else {}


def _s3_status(exc: BaseException) -> int | None:
    status = _s3_error(exc).get("ResponseMetadata", {}).get("HTTPStatusCode")
    return status if isinstance(status, int) else None


def _s3_code(exc: BaseException) -> str | None:
    code = _s3_error(exc).get("Error", {}).get("Code")
    return str(code) if code is not None else None
