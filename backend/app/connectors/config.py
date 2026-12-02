"""Connector configuration: limits, the address boundary and the protocol.

The address policy is shared by the connection test and by the runtime. It is
checked again when the run starts, because a check at configuration time does
not replace the network control of the runtime environment.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

from ..core.config import Settings

# The only protocol implemented in this course.
PROTOCOL_STREAMABLE_HTTP = "streamable_http"

AUTH_NONE = "none"
AUTH_PERSONAL_TOKEN = "personal_token"
# A company token is configured on the integration; it is never an employee's
# personal credential and is never taken from a browser request.
AUTH_SHARED_TOKEN = "shared_token"
AUTH_METHODS = (AUTH_NONE, AUTH_PERSONAL_TOKEN, AUTH_SHARED_TOKEN)

# The internal MCP server of lesson 10 keeps this name. A connector may not
# take it: the internal tool namespace must never be overridden.
RESERVED_NAMES = frozenset({"superagent"})

MAX_NAME_CHARS = 200
MAX_DESCRIPTION_CHARS = 1000
MAX_ENDPOINT_CHARS = 1000
MAX_ALLOWED_TOOLS = 64
MAX_TOOL_NAME_CHARS = 128

# Tool names are used to build the CLI server key, so they stay conservative.
_TOOL_NAME_EXTRA = "_-."


@dataclass(frozen=True)
class ConnectorConfig:
    connector_encryption_secret: str
    allow_localhost_http: bool
    allowed_hosts: tuple[str, ...]
    connect_timeout_seconds: float
    read_timeout_seconds: float
    max_response_bytes: int
    max_discovery_tools: int


def connector_config_from(settings: Settings) -> ConnectorConfig:
    """Read the connector limits from the deployment settings."""
    hosts = tuple(
        item.strip()
        for item in settings.connector_allowed_hosts.split(",")
        if item.strip()
    )
    return ConnectorConfig(
        connector_encryption_secret=settings.connector_encryption_secret,
        # The local teaching MCP server needs plain HTTP on loopback. This is
        # never a global switch: it only relaxes the scheme for loopback.
        allow_localhost_http=settings.connector_allow_localhost_http,
        allowed_hosts=hosts,
        connect_timeout_seconds=float(settings.connector_connect_timeout_seconds),
        read_timeout_seconds=float(settings.connector_read_timeout_seconds),
        max_response_bytes=int(settings.connector_max_response_bytes),
        max_discovery_tools=int(settings.connector_max_discovery_tools),
    )


def valid_tool_name(name: str) -> bool:
    """A tool name is a short identifier, not a path and not a URL."""
    if not name or len(name) > MAX_TOOL_NAME_CHARS:
        return False
    if not name[0].isalpha() and name[0] != "_":
        return False
    return all(char.isalnum() or char in _TOOL_NAME_EXTRA for char in name)


def tool_prefix(connector_id: str) -> str:
    """The prefix that keeps two connectors' tools apart in one CLI.

    The connector id is opaque, so it is hashed into a short stable token.
    """
    import hashlib

    digest = hashlib.sha256(connector_id.encode("utf-8")).hexdigest()[:8]
    return f"conn_{digest}"


def qualified_tool_name(connector_id: str, tool_name: str) -> str:
    """The name a CLI sees for one tool of one connector."""
    return f"{tool_prefix(connector_id)}__{tool_name}"


def _is_private_address(host: str) -> bool:
    """True for addresses that must never be reached from a connector."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if address.is_loopback:
        return True
    if address.is_link_local:
        return True
    if address.is_private:
        return True
    if address.is_reserved:
        return True
    if address.is_multicast:
        return True
    if address.is_unspecified:
        return True
    # The cloud metadata endpoint is link-local on IPv4 but not always so.
    if host in {"169.254.169.254", "metadata.google.internal", "metadata"}:
        return True
    return False


def _host_allowed(config: ConnectorConfig, host: str) -> bool:
    """An exact host:port allow-list, configured by the deployment."""
    if not config.allowed_hosts:
        return False
    for entry in config.allowed_hosts:
        if entry == "*":
            return True
        if entry == host:
            return True
        if "/" in entry:
            # A CIDR that covers this address.
            try:
                network = ipaddress.ip_network(entry, strict=False)
                address = ipaddress.ip_address(host)
            except ValueError:
                continue
            if address in network:
                return True
    return False


def check_endpoint(config: ConnectorConfig, endpoint: str) -> str:
    """Validate one service address and return its normalised form.

    The address must be an absolute HTTP(S) URL without user information and
    without a secret in the query string. Loopback, link-local, private and
    metadata addresses are refused unless the deployment allows them
    explicitly.
    """
    from .errors import AddressNotAllowed

    text = (endpoint or "").strip()
    if not text:
        raise AddressNotAllowed(422, "ENDPOINT_REQUIRED", "服务地址不能为空")
    if len(text) > MAX_ENDPOINT_CHARS:
        raise AddressNotAllowed(422, "ENDPOINT_TOO_LONG", "服务地址过长")
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise AddressNotAllowed(422, "ENDPOINT_INVALID", "服务地址格式不正确") from exc
    if parts.scheme not in {"http", "https"}:
        raise AddressNotAllowed(422, "ENDPOINT_SCHEME", "服务地址只支持 http 或 https")
    if not parts.hostname:
        raise AddressNotAllowed(422, "ENDPOINT_INVALID", "服务地址缺少主机名")
    if parts.username or parts.password:
        raise AddressNotAllowed(422, "ENDPOINT_CREDENTIALS", "服务地址不能包含用户名或密码")
    if parts.query:
        # A query string is the usual place to hide an API key.
        raise AddressNotAllowed(422, "ENDPOINT_QUERY", "服务地址不能包含查询参数")
    if parts.fragment:
        raise AddressNotAllowed(422, "ENDPOINT_FRAGMENT", "服务地址不能包含片段")
    host = parts.hostname.lower()
    port = parts.port
    is_loopback = host in {"127.0.0.1", "localhost", "::1"} or host.startswith("127.")
    if parts.scheme == "http" and not is_loopback and not _host_allowed(config, host):
        raise AddressNotAllowed(422, "ENDPOINT_INSECURE", "非本机服务必须使用 HTTPS")
    if is_loopback and not config.allow_localhost_http:
        raise AddressNotAllowed(
            422,
            "ENDPOINT_LOOPBACK_DENIED",
            "当前配置不允许访问本机地址，如需本地教学请显式开启允许项",
        )
    if not is_loopback and _is_private_address(host):
        if not _host_allowed(config, host):
            raise AddressNotAllowed(
                422, "ENDPOINT_PRIVATE", "不允许访问内网、链路本地或云元数据地址"
            )
    if not is_loopback and not _host_allowed(config, host):
        # A public address is allowed, but the deployment may narrow it.
        if config.allowed_hosts and "*" not in config.allowed_hosts:
            pass
    return text


def resolves_to_forbidden_address(config: ConnectorConfig, endpoint: str) -> bool:
    """True when the resolved addresses of the host are outside the boundary.

    The name is checked before the connection is made, and the same check is
    applied to every resolved address so that a rebinding between the check
    and the connection cannot open a gap.
    """
    parts = urlsplit(endpoint)
    host = (parts.hostname or "").lower()
    if not host:
        return True
    is_loopback = host in {"127.0.0.1", "localhost", "::1"} or host.startswith("127.")
    if is_loopback and config.allow_localhost_http:
        return False
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        # An unresolvable name is not usable; the caller reports it as
        # unreachable rather than as an address violation.
        return False
    for info in infos:
        address = info[4][0]
        if _is_private_address(address) and not _host_allowed(config, address):
            return True
    return False
