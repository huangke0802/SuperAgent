"""Tool discovery over the real MCP protocol.

The connection test performs the MCP handshake and `tools/list` and nothing
else. No business tool is ever called from this module: a test must not
create a pull request, push a branch or modify a document.

The client is the maintained MCP Python SDK. Its version is recorded with the
result so a protocol mismatch can be explained later.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from .config import ConnectorConfig
from .errors import DiscoveryFailed

# The statuses a test can end in. They are stable, code-like strings.
STATUS_AVAILABLE = "available"
STATUS_AUTHORIZATION_REQUIRED = "authorization_required"
STATUS_UNREACHABLE = "unreachable"
STATUS_PROTOCOL_ERROR = "protocol_error"


@dataclass(frozen=True)
class DiscoveredTool:
    """The safe summary of one discovered tool."""

    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DiscoveryResult:
    """What one connection test observed."""

    status: str
    error_category: str | None = None
    error_message: str | None = None
    tools: tuple[DiscoveredTool, ...] = ()
    sdk_version: str | None = None
    protocol_version: str | None = None
    server_name: str | None = None
    server_version: str | None = None


async def probe_reachable(endpoint: str, config: ConnectorConfig) -> str | None:
    """Check transport reachability before the MCP handshake.

    The SDK converts a transport failure into its own `MCPError` inside an
    ExceptionGroup, which cannot tell a dead server from a protocol error. A
    plain HTTP probe keeps the two categories separate. Returns None when the
    transport is reachable (even if the endpoint answers with an error).
    """
    import httpx2

    try:
        async with httpx2.AsyncClient(
            timeout=httpx2.Timeout(
                config.connect_timeout_seconds, read=config.read_timeout_seconds
            ),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            await client.get(endpoint)
    except (httpx2.ConnectError, httpx2.ConnectTimeout):
        return "unreachable"
    except httpx2.TimeoutException:
        return "timeout"
    except httpx2.TransportError:
        return "transport_error"
    except Exception:  # noqa: BLE001 - an unexpected probe failure is not fatal
        return None
    return None


def _sdk_version() -> str | None:
    try:
        from importlib.metadata import version

        return version("mcp")
    except Exception:  # noqa: BLE001 - the version is only informative
        return None


def _safe_schema(schema: Any) -> dict[str, Any]:
    """Keep the input schema small and free of anything that is not a shape."""
    if not isinstance(schema, dict):
        return {}
    result: dict[str, Any] = {}
    properties = schema.get("properties")
    if isinstance(properties, dict):
        result["properties"] = {
            str(key): {
                "type": value.get("type"),
                "description": str(value.get("description"))[:300],
            }
            for key, value in properties.items()
            if isinstance(value, dict)
        }
    required = schema.get("required")
    if isinstance(required, list):
        result["required"] = [str(item) for item in required][:32]
    if schema.get("type"):
        result["type"] = str(schema["type"])
    return result


def _safe_description(description: Any) -> str:
    if not description:
        return ""
    return str(description)[:500]


async def _discover(
    endpoint: str,
    token: str | None,
    config: ConnectorConfig,
) -> DiscoveryResult:
    """Run the handshake and the tool listing against one endpoint."""
    import httpx2
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    timeout = httpx2.Timeout(config.connect_timeout_seconds, read=config.read_timeout_seconds)
    try:
        async with httpx2.AsyncClient(
            headers=headers,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        ) as http_client:
            async with streamable_http_client(
                endpoint,
                http_client=http_client,
                terminate_on_close=True,
                max_sse_event_size=config.max_response_bytes,
            ) as (read_stream, write_stream):
                async with ClientSession(
                    read_stream,
                    write_stream,
                    read_timeout_seconds=config.read_timeout_seconds,
                ) as session:
                    initialized = await session.initialize()
                    listing = await session.list_tools()
    except Exception as exc:  # noqa: BLE001 - every failure has one safe category
        return _classify(exc, config)

    tools: list[DiscoveredTool] = []
    for tool in listing.tools[: config.max_discovery_tools]:
        tools.append(
            DiscoveredTool(
                name=str(tool.name),
                description=_safe_description(tool.description),
                input_schema=_safe_schema(tool.input_schema),
            )
        )
    server_info = getattr(initialized, "server_info", None)
    return DiscoveryResult(
        status=STATUS_AVAILABLE,
        tools=tuple(tools),
        sdk_version=_sdk_version(),
        protocol_version=str(getattr(initialized, "protocol_version", "") or "") or None,
        server_name=str(getattr(server_info, "name", "") or "") or None,
        server_version=str(getattr(server_info, "version", "") or "") or None,
    )


def _classify(exc: Exception, config: ConnectorConfig) -> DiscoveryResult:
    """Map a failure onto one stable, safe category.

    The third party's response body is never echoed: only a code-like
    category and a short own message are kept.
    """
    import httpx2

    # The MCP SDK runs its transports in an anyio TaskGroup, so a network
    # failure reaches here wrapped in an ExceptionGroup. Look at the real
    # cause before deciding that this was a protocol error.
    if isinstance(exc, BaseExceptionGroup):
        for child in exc.exceptions:
            classified = _classify(child, config)  # type: ignore[arg-type]
            if classified.status == STATUS_UNREACHABLE or classified.error_category not in (
                None,
                "protocol_error",
            ):
                return classified
        if exc.exceptions:
            return _classify(exc.exceptions[0], config)  # type: ignore[arg-type]

    name = type(exc).__name__
    message = str(exc)[:200]
    if isinstance(exc, httpx2.HTTPStatusError):
        status = exc.response.status_code
        if status in (401, 403):
            return DiscoveryResult(
                status=STATUS_AUTHORIZATION_REQUIRED,
                error_category="authorization_rejected",
                error_message="服务拒绝了当前凭据，请重新授权",
            )
        return DiscoveryResult(
            status=STATUS_PROTOCOL_ERROR,
            error_category=f"http_{status}",
            error_message="服务返回了异常状态，连接未建立",
        )
    if isinstance(exc, (httpx2.ConnectError, httpx2.ConnectTimeout)):
        return DiscoveryResult(
            status=STATUS_UNREACHABLE,
            error_category="unreachable",
            error_message="无法连接到该服务地址",
        )
    if isinstance(exc, httpx2.TimeoutException):
        return DiscoveryResult(
            status=STATUS_UNREACHABLE,
            error_category="timeout",
            error_message="连接该服务地址超时",
        )
    if isinstance(exc, httpx2.TransportError):
        return DiscoveryResult(
            status=STATUS_UNREACHABLE,
            error_category="transport_error",
            error_message="网络访问该服务地址失败",
        )
    if isinstance(exc, DiscoveryFailed):
        return DiscoveryResult(
            status=STATUS_PROTOCOL_ERROR,
            error_category="protocol_error",
            error_message=exc.message,
        )
    return DiscoveryResult(
        status=STATUS_PROTOCOL_ERROR,
        error_category="protocol_error",
        error_message=f"协议握手失败（{name}）",
    )


async def discover_tools(
    endpoint: str,
    token: str | None,
    config: ConnectorConfig,
) -> DiscoveryResult:
    """Discover the tools of one endpoint. Never calls a tool."""
    try:
        result = await _discover(endpoint, token, config)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - never leak a raw traceback
        result = _classify(exc, config)
    if result.status == STATUS_PROTOCOL_ERROR:
        # The SDK's own MCPError hides the transport cause. Probe the address
        # so that a dead server is not reported as a protocol problem.
        cause = await probe_reachable(endpoint, config)
        if cause in ("unreachable", "timeout", "transport_error"):
            messages = {
                "unreachable": "无法连接到该服务地址",
                "timeout": "连接该服务地址超时",
                "transport_error": "网络访问该服务地址失败",
            }
            return DiscoveryResult(
                status=STATUS_UNREACHABLE,
                error_category=cause,
                error_message=messages[cause],
            )
    if result.status == STATUS_AVAILABLE and not result.protocol_version:
        result = DiscoveryResult(
            status=result.status,
            error_category=result.error_category,
            error_message=result.error_message,
            tools=result.tools,
            sdk_version=result.sdk_version,
            protocol_version=None,
            server_name=result.server_name,
            server_version=result.server_version,
        )
    return result


def tool_summaries(tools: tuple[DiscoveredTool, ...]) -> list[dict[str, Any]]:
    """The stored form of a discovery: names, descriptions and schemas."""
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.input_schema,
        }
        for tool in tools
    ]
