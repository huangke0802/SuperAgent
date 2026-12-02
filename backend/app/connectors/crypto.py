"""Credential encryption for external connectors.

The connector secret is a dedicated deployment key. It is never the database
password, never stored in the repository and never logged. Without it the
credential cannot be saved or used: there is no plaintext fallback.
"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from ..core.config import settings
from .errors import CredentialUnavailable


def _fernet() -> Fernet:
    """Build the cipher from the dedicated deployment secret.

    A missing secret is an error, not a reason to fall back to something
    weaker: the caller must refuse the credential instead.
    """
    secret = settings.connector_encryption_secret
    if not secret.strip():
        raise CredentialUnavailable(
            503,
            "CREDENTIAL_KEY_MISSING",
            "服务端未配置凭据加密密钥，无法保存或使用个人令牌",
        )
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_token(value: str) -> str:
    """Return the ciphertext of one personal token."""
    if not value:
        raise CredentialUnavailable(422, "CREDENTIAL_EMPTY", "个人令牌不能为空")
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_token(value: str) -> str:
    """Decrypt a stored token. A failure is a safe error, never a fallback."""
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError) as exc:
        raise CredentialUnavailable(
            503,
            "CREDENTIAL_UNDECRYPTABLE",
            "已保存的个人令牌无法解密，请重新授权",
        ) from exc


def account_hint(value: str) -> str:
    """A short, non-reversible hint for the page: `gho_****1234`.

    The hint never contains a reversible part of the token: only the length
    and the last four characters are shown.
    """
    text = value.strip()
    if not text:
        return ""
    if len(text) <= 8:
        return f"{'*' * len(text)}"
    prefix = text[:3]
    return f"{prefix}****{text[-4:]}"
