"""RS256 JSON Web Tokens, for app authentication (an app signs a short-lived JWT
with its private key and trades it for an installation token).

Needs the ``emulator`` extra (``cryptography``).
"""

from __future__ import annotations

import base64
import json
from datetime import datetime
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

MAX_LIFETIME_S = 600
LEEWAY_S = 60


class JWTError(ValueError):
    """A token that is malformed, badly signed, or outside its validity."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def mint_rs256(private_key_pem: bytes, claims: dict[str, Any]) -> str:
    """Sign *claims* with an RSA private key (PEM)."""
    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise JWTError("not an RSA private key")
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    payload = _b64(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = f"{header}.{payload}".encode()
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64(signature)}"


def verify_rs256(
    token: str, public_key_pem: bytes, *, issuer: str, now: datetime
) -> dict[str, Any]:
    """Return the claims of *token* if it is a valid app JWT at *now*.

    Requires ``alg: RS256``, ``iss`` equal to *issuer*, ``iat`` not in the
    future (with leeway), ``exp`` in the future and at most
    ``MAX_LIFETIME_S`` after ``iat``.

    Raises:
        JWTError: Any check fails.
    """
    try:
        header_b64, payload_b64, signature_b64 = token.split(".")
        header = json.loads(_unb64(header_b64))
        claims = json.loads(_unb64(payload_b64))
        signature = _unb64(signature_b64)
    except ValueError as exc:
        raise JWTError("malformed token") from exc
    if header.get("alg") != "RS256":
        raise JWTError("alg must be RS256")
    key = serialization.load_pem_public_key(public_key_pem)
    if not isinstance(key, rsa.RSAPublicKey):
        raise JWTError("not an RSA public key")
    try:
        key.verify(
            signature,
            f"{header_b64}.{payload_b64}".encode(),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except InvalidSignature as exc:
        raise JWTError("bad signature") from exc
    if str(claims.get("iss")) != issuer:
        raise JWTError("wrong issuer")
    iat, exp = claims.get("iat"), claims.get("exp")
    if not isinstance(iat, int) or not isinstance(exp, int):
        raise JWTError("iat and exp must be integers")
    t = int(now.timestamp())
    if iat > t + LEEWAY_S:
        raise JWTError("issued in the future")
    if exp <= t:
        raise JWTError("expired")
    if exp - iat > MAX_LIFETIME_S:
        raise JWTError(f"lifetime exceeds {MAX_LIFETIME_S}s")
    return claims
