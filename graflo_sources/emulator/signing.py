"""Webhook signatures: HMAC-SHA256 over ``v1:<timestamp>:<body>``.

A delivery carries ``X-Emulator-Timestamp`` and ``X-Emulator-Signature:
v1=<hex>``. A receiver recomputes the digest with the shared secret and
compares in constant time.
"""

from __future__ import annotations

import hashlib
import hmac

SIGNATURE_HEADER = "X-Emulator-Signature"
TIMESTAMP_HEADER = "X-Emulator-Timestamp"


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """The signature header value for *body* sent at *timestamp*."""
    base = b"v1:" + timestamp.encode() + b":" + body
    return "v1=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()


def verify(secret: str, timestamp: str, body: bytes, signature: str) -> bool:
    """Whether *signature* is the one *secret* gives for *body* at *timestamp*."""
    return hmac.compare_digest(sign(secret, timestamp, body), signature)
