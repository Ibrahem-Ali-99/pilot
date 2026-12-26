"""Password storage with the standard library's scrypt. Parameters are one of the OWASP Password Storage Cheat Sheet's listed scrypt
options (N=2^15, r=8, p=3; about 32 MiB per hash), chosen to fit the API container's memory limit."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

N, R, P, MAXMEM = 2 ** 15, 8, 3, 64 * 1024 * 1024
MIN_LENGTH, MAX_LENGTH = 15, 128          # no MFA, so 15 is the minimum; no composition rules


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=MAXMEM, dklen=32)


def hash_password(password: str) -> str:
    if not MIN_LENGTH <= len(password) <= MAX_LENGTH: raise ValueError(f"password must be {MIN_LENGTH} to {MAX_LENGTH} characters")
    salt = secrets.token_bytes(16)
    return "$".join(["scrypt", str(N), str(R), str(P), base64.b64encode(salt).decode(), base64.b64encode(_scrypt(password, salt, N, R, P)).decode()])


def verify(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, want = stored.split("$")
        if kind != "scrypt" or len(password) > MAX_LENGTH: return False
        return hmac.compare_digest(_scrypt(password, base64.b64decode(salt), int(n), int(r), int(p)), base64.b64decode(want))
    except (ValueError, TypeError):
        return False
