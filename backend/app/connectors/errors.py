from __future__ import annotations

from typing import Any


class ConnectorError(Exception):
    """A connector request-level failure with a stable error code."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.data = data or {}


class AddressNotAllowed(ConnectorError):
    """The service address is outside the configured access boundary."""


class CredentialUnavailable(ConnectorError):
    """The credential is missing, revoked or cannot be decrypted.

    There is no fallback to plaintext and no anonymous degradation: the run
    refuses this connector instead of silently widening its access.
    """


class DiscoveryFailed(ConnectorError):
    """The MCP handshake or the tool discovery did not succeed."""
