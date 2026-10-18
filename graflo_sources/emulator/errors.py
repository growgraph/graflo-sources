"""The one error type the emulator raises; each façade renders it in its own shape."""

from __future__ import annotations


class EmulatorError(Exception):
    """A request the emulator refuses.

    Attributes:
        status: HTTP status.
        code: Machine-readable error code (``missing_scope``, ``token_expired``).
        message: Human-readable text.
        headers: Extra response headers (``Retry-After``, ``WWW-Authenticate``).
    """

    def __init__(
        self,
        status: int,
        code: str,
        message: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message or code
        self.headers = dict(headers or {})


class MalformedBody(Exception):
    """A fault knob asked for this response to carry a body that is not JSON."""
