"""External MCP connectors: configuration, personal authorization and testing."""

from .config import (
    AUTH_METHODS,
    AUTH_NONE,
    AUTH_PERSONAL_TOKEN,
    PROTOCOL_STREAMABLE_HTTP,
    RESERVED_NAMES,
    connector_config_from,
    qualified_tool_name,
    tool_prefix,
)
from .errors import (
    AddressNotAllowed,
    ConnectorError,
    CredentialUnavailable,
    DiscoveryFailed,
)
from .service import (
    STATUS_AVAILABLE,
    STATUS_AUTHORIZATION_REQUIRED,
    STATUS_DISABLED,
    STATUS_STALE,
    STATUS_UNTESTED,
    ConnectorSelection,
    ConnectorService,
)

__all__ = [
    "AUTH_METHODS",
    "AUTH_NONE",
    "AUTH_PERSONAL_TOKEN",
    "AddressNotAllowed",
    "ConnectorError",
    "ConnectorSelection",
    "ConnectorService",
    "CredentialUnavailable",
    "DiscoveryFailed",
    "PROTOCOL_STREAMABLE_HTTP",
    "RESERVED_NAMES",
    "STATUS_AUTHORIZATION_REQUIRED",
    "STATUS_AVAILABLE",
    "STATUS_DISABLED",
    "STATUS_STALE",
    "STATUS_UNTESTED",
    "connector_config_from",
    "qualified_tool_name",
    "tool_prefix",
]
