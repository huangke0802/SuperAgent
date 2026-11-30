from __future__ import annotations

import hashlib
import hmac
import secrets

SESSION_COOKIE_NAME = "sa_session"
CSRF_HEADER = "X-Requested-With"
CSRF_HEADER_VALUE = "SuperAgent"

PBKDF2_ITERATIONS = 240_000
_HASH_ALGORITHM = "pbkdf2_sha256"
_SALT_BYTES = 16
_MAX_ITERATIONS = 1_000_000


def hash_password(password: str) -> str:
    """Return a self-describing PBKDF2 hash; never log the input or result."""
    salt = secrets.token_bytes(_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return f"{_HASH_ALGORITHM}${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Compare in constant time; malformed stored values simply do not match."""
    try:
        algorithm, iterations_text, salt_hex, digest_hex = stored.split("$")
        iterations = int(iterations_text)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (AttributeError, ValueError):
        return False
    if algorithm != _HASH_ALGORITHM or not salt or not expected:
        return False
    if iterations < 200_000 or iterations > _MAX_ITERATIONS:
        return False
    candidate = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    )
    return hmac.compare_digest(candidate, expected)


def new_session_token() -> str:
    """Opaque high-entropy bearer token; only its hash is persisted."""
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
