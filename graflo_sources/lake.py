"""The lake: immutable, addressable storage for landed records.

A key is written once. Writing the same bytes again is a no-op; writing
different bytes under an existing key is refused.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path, PurePosixPath
from typing import Protocol, runtime_checkable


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


class MemoryLake:
    """A lake in a dict, for tests and dry runs."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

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
