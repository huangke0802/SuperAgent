from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from ..core.config import settings


def _fernet() -> Fernet:
    secret = settings.model_api_key_secret
    if not secret:
        # Stable fallback that never hard-codes a key in source or examples.
        secret = f"{settings.db_password}{settings.service_name}"
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_api_key(value: str) -> str:
    """Return a Fernet token. Plaintext never reaches logs or responses."""
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_api_key(value: str) -> str:
    """Decrypt a stored key. Callers must treat failure as an empty config."""
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError) as exc:
        raise ValueError("stored model key cannot be decrypted") from exc


def mask_api_key(value: str) -> str:
    """Show at most the first and last four characters: c200****181f."""
    if not value:
        return ""
    prefix = value[:4].ljust(4, "*")
    suffix = value[-4:].rjust(4, "*")
    return f"{prefix}****{suffix}"
