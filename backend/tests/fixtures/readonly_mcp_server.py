"""A local, read-only MCP server for the connector tests.

It is a real MCP service: the SDK client performs the handshake and the tool
listing against it, and the Mock CLI calls its tools over the protocol. It is
not a chat stub that returns a prepared answer.

The documents are fixed sample material with stable source ids. Nothing here
reads or writes anything outside the process.
"""

from __future__ import annotations

import os
from typing import Any

from mcp.server.mcpserver import MCPServer

# The fixed sample corpus. The source ids are stable so that a test can check
# the exact text that came back.
SAMPLE_DOCUMENTS: dict[str, dict[str, Any]] = {
    "DOC-001": {
        "title": "会员有效状态需求",
        "source_id": "course-sample/membership-validity.md",
        "summary": "会员状态分为有效、过期与未开通三种，过期会员不可使用权益。",
        "body": (
            "# 会员有效状态\n\n"
            "会员状态分为三种：有效、过期、未开通。\n"
            "有效会员可以使用全部权益；过期会员保留历史记录但不可使用权益；"
            "未开通用户没有任何权益记录。\n\n"
            "状态由开通时间和到期时间共同决定。测试样例数据，仅用于教学演示。"
        ),
    },
    "DOC-002": {
        "title": "会员到期判定规则",
        "source_id": "course-sample/membership-expiry.md",
        "summary": "到期判定使用当前时间与到期时间比较，到期时刻之后即视为过期。",
        "body": (
            "# 会员到期判定\n\n"
            "判定规则：比较当前时间与会员到期时间。\n"
            "当前时间早于到期时间时会员有效，等于或晚于到期时间时会员过期。\n\n"
            "测试样例数据，仅用于教学演示。"
        ),
    },
    "DOC-003": {
        "title": "会员权益清单",
        "source_id": "course-sample/membership-benefits.md",
        "summary": "权益包含内容会员、功能会员与活动权益三类。",
        "body": (
            "# 会员权益清单\n\n"
            "权益分为三类：内容会员、功能会员、活动权益。\n"
            "内容会员提供专属资料，功能会员提供工具能力，活动权益在限定时间内有效。\n\n"
            "测试样例数据，仅用于教学演示。"
        ),
    },
}


def _matches(document: dict[str, Any], keyword: str) -> bool:
    needle = keyword.strip().lower()
    if not needle:
        return True
    haystack = (
        f"{document['title']} {document['summary']} {document['body']}"
    ).lower()
    return needle in haystack


def build_server(name: str = "course-readonly") -> MCPServer:
    """Build the read-only MCP server with its two tools."""
    server = MCPServer(name)

    @server.tool()
    def search_documents(keyword: str = "") -> list[dict[str, Any]]:
        """Search the sample documents. Returns matching ids, titles and sources."""
        return [
            {
                "source_id": document["source_id"],
                "title": document["title"],
                "summary": document["summary"],
            }
            for document in SAMPLE_DOCUMENTS.values()
            if _matches(document, keyword)
        ]

    @server.tool()
    def read_document(source_id: str) -> dict[str, Any]:
        """Read one sample document by its source id. Returns the full body."""
        for document in SAMPLE_DOCUMENTS.values():
            if document["source_id"] == source_id:
                return {
                    "source_id": document["source_id"],
                    "title": document["title"],
                    "body": document["body"],
                    "summary": document["summary"],
                }
        return {
            "source_id": source_id,
            "title": "",
            "body": "",
            "summary": "未找到该来源编号对应的资料",
        }

    return server


def main() -> None:
    """Run the server on the loopback interface for the local tests."""
    port = int(os.environ.get("CONNECTOR_TEST_MCP_PORT", "8765"))
    server = build_server()
    server.run(
        transport="streamable-http",
        host="127.0.0.1",
        port=port,
        streamable_http_path="/mcp",
    )


if __name__ == "__main__":
    main()
