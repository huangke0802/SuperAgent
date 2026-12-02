"""Declarative definitions of company-wide integrations and built-in connectors.

The definitions mirror the Java version's two-page delivery: an administrator
configures the company's application once, and an employee authorizes it
separately on the Connectors page. No provider secret is ever stored here.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FieldOption:
    value: str
    label: str


@dataclass(frozen=True)
class FieldDef:
    key: str
    label: str
    secret: bool = False
    options: tuple[FieldOption, ...] = ()
    default: str | None = None


@dataclass(frozen=True)
class Definition:
    key: str
    name: str
    callback_path: str | None
    fields: tuple[FieldDef, ...]
    kind: str
    auth_method: str
    usage: str
    description: str
    token_env: str | None = None
    site: bool = False
    needs_account: bool = False
    enabled_by_default: bool = False


OAUTH_FIELDS = (
    FieldDef("clientId", "Client ID"),
    FieldDef("clientSecret", "Client Secret", secret=True),
)

DEFINITIONS: tuple[Definition, ...] = (
    Definition(
        key="github",
        name="GitHub",
        callback_path="/api/v1/oauth/github/callback",
        fields=OAUTH_FIELDS,
        kind="github",
        auth_method="oauth",
        usage="Agent 工具",
        description="员工授权 GitHub 时使用的 OAuth 应用。",
    ),
    Definition(
        key="gitee",
        name="Gitee（码云）",
        callback_path="/api/v1/oauth/gitee/callback",
        fields=OAUTH_FIELDS,
        kind="gitee",
        auth_method="oauth",
        usage="Agent 工具",
        description="员工授权 Gitee（码云）时使用的 OAuth 应用。",
    ),
    Definition(
        key="feishu",
        name="飞书 / Lark",
        callback_path="/api/v1/oauth/feishu-docs/callback",
        fields=(
            FieldDef(
                "domain",
                "版本",
                options=(
                    FieldOption("feishu", "飞书（中国版，open.feishu.cn）"),
                    FieldOption("lark", "Lark（国际版，open.larksuite.com）"),
                ),
                default="feishu",
            ),
            FieldDef("appId", "App ID"),
            FieldDef("appSecret", "App Secret", secret=True),
        ),
        kind="feishu",
        auth_method="oauth",
        usage="Agent 工具",
        description="公司的飞书应用：消息送达每位员工的 SuperAgent，文档由员工本人授权。",
    ),
    Definition(
        key="dingtalk",
        name="钉钉",
        callback_path=None,
        fields=(
            FieldDef("clientId", "Client ID（AppKey）"),
            FieldDef("clientSecret", "Client Secret（AppSecret）", secret=True),
        ),
        kind="dingtalk",
        auth_method="shared_token",
        usage="消息 → SuperAgent",
        description="公司一个钉钉应用，把消息交给每位员工的 SuperAgent（Stream 模式）。",
    ),
    Definition(
        key="notion",
        name="Notion",
        callback_path="/api/v1/oauth/notion/callback",
        fields=OAUTH_FIELDS,
        kind="notion",
        auth_method="oauth",
        usage="Agent 工具",
        description="公司创建一个 Notion 公开集成，员工授权后选择允许 Agent 使用的页面。",
    ),
    Definition(
        key="atlassian",
        name="Atlassian（Jira Cloud）",
        callback_path="/api/v1/oauth/atlassian/callback",
        fields=OAUTH_FIELDS,
        kind="atlassian",
        auth_method="oauth",
        usage="Agent 工具",
        description="公司注册一个 Atlassian OAuth 应用，员工用本人账号授权 Jira Cloud。",
    ),
    Definition(
        key="confluence",
        name="Confluence",
        callback_path=None,
        fields=(FieldDef("url", "站点地址"),),
        kind="confluence",
        auth_method="personal_token",
        usage="Agent 工具",
        description="公司 Confluence 的地址；员工在连接页用自己的令牌授权。",
        site=True,
        needs_account=True,
    ),
)

DEFINITIONS_BY_KEY: dict[str, Definition] = {item.key: item for item in DEFINITIONS}

SUPERAGENT_DEFINITION = Definition(
    key="superagent",
    name="SuperAgent",
    callback_path=None,
    fields=(),
    kind="builtin",
    auth_method="none",
    usage="SuperAgent 自带工具",
    description="SuperAgent 自带工具：会话、文件、Skill、自动化和 Agent。始终可用，不可修改或删除。",
    enabled_by_default=True,
)

GITLAB_DEFINITION = Definition(
    key="gitlab",
    name="GitLab",
    callback_path=None,
    fields=(),
    kind="mcp",
    auth_method="personal_token",
    usage="Agent 工具",
    description="员工用自己的 GitLab 身份读写分支、创建 Merge Request 和评论。",
    token_env="GITLAB_PERSONAL_ACCESS_TOKEN",
    needs_account=True,
)

BUILTIN_CONNECTOR_DEFINITIONS: dict[str, Definition] = {
    "sys_superagent": SUPERAGENT_DEFINITION,
    "sys_gitlab": GITLAB_DEFINITION,
}

SYSTEM_CONNECTOR_PREFIX = "sys_"


def system_connector_id(key: str) -> str:
    return f"{SYSTEM_CONNECTOR_PREFIX}{key}"


def system_definition_for(connector_id: str) -> Definition | None:
    """The definition behind a system connector, or None for a custom one."""
    if connector_id in BUILTIN_CONNECTOR_DEFINITIONS:
        return BUILTIN_CONNECTOR_DEFINITIONS[connector_id]
    if not connector_id.startswith(SYSTEM_CONNECTOR_PREFIX):
        return None
    key = connector_id[len(SYSTEM_CONNECTOR_PREFIX) :]
    return DEFINITIONS_BY_KEY.get(key)


def is_system_connector(connector_id: str) -> bool:
    return connector_id.startswith(SYSTEM_CONNECTOR_PREFIX)


def field_options(definition: Definition) -> dict[str, list[dict[str, str]]]:
    return {
        item.key: [{"value": option.value, "label": option.label} for option in item.options]
        for item in definition.fields
        if item.options
    }


def field_labels(definition: Definition) -> dict[str, str]:
    return {item.key: item.label for item in definition.fields}


def secret_fields(definition: Definition) -> tuple[str, ...]:
    return tuple(item.key for item in definition.fields if item.secret)


__all__ = [
    "BUILTIN_CONNECTOR_DEFINITIONS",
    "DEFINITIONS",
    "DEFINITIONS_BY_KEY",
    "Definition",
    "FieldDef",
    "FieldOption",
    "SUPERAGENT_DEFINITION",
    "field_labels",
    "field_options",
    "is_system_connector",
    "secret_fields",
    "system_connector_id",
    "system_definition_for",
]
