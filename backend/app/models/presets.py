from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# The CLI list is global and finite. A relay API such as 天翼 Token Plan is a
# model provider, never a CLI engine, so it must not appear in this tuple.
@dataclass(frozen=True, slots=True)
class CliEngineSeed:
    key: str
    label: str
    program: str
    install_command: str
    version_command: str
    config_home_env: str
    config_dir: str
    headless_template: str
    output_format: str
    supports_resume: bool
    adapter: str
    # Non-interactive arguments. The prompt itself travels on stdin so that it
    # never appears in a process listing or a log line.
    headless_args: tuple[str, ...] = ()
    min_node_version: str = ""


CLI_ENGINE_SEEDS: tuple[CliEngineSeed, ...] = (
    CliEngineSeed(
        key="local",
        label="Local (mock)",
        program="python",
        install_command="",
        version_command="python --version",
        config_home_env="",
        config_dir="",
        headless_template="python -m app.runtime.mock_cli",
        output_format="mock-json",
        supports_resume=True,
        adapter="mock",
        headless_args=("-m", "app.runtime.mock_cli"),
    ),
    CliEngineSeed(
        key="claude",
        label="Claude Code",
        program="claude",
        install_command=(
            "npm install -g @anthropic-ai/claude-code@latest --no-fund --no-audit"
        ),
        version_command="claude --version",
        config_home_env="CLAUDE_CONFIG_DIR",
        config_dir="claude",
        headless_template='claude -p "<prompt>" --output-format=stream-json --verbose',
        output_format="stream-json",
        supports_resume=True,
        adapter="claude",
        headless_args=("-p", "--output-format=stream-json", "--verbose"),
    ),
    CliEngineSeed(
        key="kimi",
        label="Kimi Code",
        program="kimi",
        install_command="npm install -g @moonshot-ai/kimi-code",
        version_command="kimi --version",
        config_home_env="KIMI_CODE_HOME",
        config_dir=".kimi",
        headless_template='kimi -p "<prompt>"',
        output_format="text",
        supports_resume=True,
        adapter="kimi",
        headless_args=("-p",),
        min_node_version="22.19.0",
    ),
    CliEngineSeed(
        key="zcode",
        label="ZCode (GLM CLI)",
        program="zcode",
        install_command="npm install -g @clid/zcode",
        version_command="zcode --version",
        config_home_env="HOME",
        config_dir=".zcode",
        headless_template='zcode --prompt "<prompt>" --mode yolo',
        output_format="text",
        supports_resume=False,
        adapter="zcode",
        headless_args=("--prompt", "--mode", "yolo"),
    ),
    CliEngineSeed(
        key="qwen",
        label="Qwen Code",
        program="qwen",
        install_command="npm install -g @qwen-code/qwen-code@latest",
        version_command="qwen --version",
        config_home_env="QWEN_CONFIG_DIR",
        config_dir=".qwen",
        headless_template='qwen -p "<prompt>" --output-format stream-json',
        output_format="stream-json",
        supports_resume=False,
        adapter="qwen",
        headless_args=("-p", "--output-format", "stream-json"),
        min_node_version="22",
    ),
    CliEngineSeed(
        key="qoder",
        label="Qoder CN",
        program="qodercn",
        install_command=(
            "curl -fsSL https://static.qoder.com.cn/qoder-cli-cn/install.sh | bash"
        ),
        version_command="qodercn --version",
        config_home_env="QODERCN_CONFIG_DIR",
        config_dir=".qoder-cn",
        headless_template='qodercn -p "<prompt>" --output-format stream-json',
        output_format="stream-json",
        supports_resume=True,
        adapter="qoder",
        headless_args=("-p", "--output-format", "stream-json"),
        min_node_version="20.18.1",
    ),
)

_SEED_BY_KEY = {seed.key: seed for seed in CLI_ENGINE_SEEDS}
CLI_KEYS: tuple[str, ...] = tuple(_SEED_BY_KEY)


def cli_seed(key: str) -> CliEngineSeed | None:
    return _SEED_BY_KEY.get(key)


# 天翼 Token Plan: relay provider with a static model list. Its /models
# endpoint is intentionally not used for discovery.
TIANYI_BASE_URL = "https://ai.ctaigw.cn/coding"
TIANYI_OPENAI_BASE_URL = "https://ai.ctaigw.cn/coding/v1"
TIANYI_MODELS: tuple[str, ...] = (
    "MiniMax-M3",
    "kimi-k2.6",
    "GLM-5.1",
    "GLM-5.2",
    "deepseek-v4-flash-0731-new",
    "deepseek-v4-pro-0813",
    "ctyun-smart-router",
)


@dataclass(frozen=True, slots=True)
class ProviderPreset:
    key: str
    label: str
    kind: str
    vendor: str
    protocol: str
    base_url: str
    models_url: str
    model_source: str
    cli_key: str
    models: tuple[str, ...] = field(default=())


PROVIDER_PRESETS: dict[str, ProviderPreset] = {
    "tianyi": ProviderPreset(
        key="tianyi",
        label="天翼 Token Plan",
        kind="relay",
        vendor="ctyun",
        protocol="anthropic",
        base_url=TIANYI_BASE_URL,
        models_url="",
        model_source="static",
        cli_key="claude",
        models=TIANYI_MODELS,
    ),
    "glm": ProviderPreset(
        key="glm",
        label="智谱 BigModel Coding Plan",
        kind="official",
        vendor="bigmodel",
        protocol="anthropic",
        base_url="https://open.bigmodel.cn/api/anthropic",
        models_url="https://open.bigmodel.cn/api/paas/v4/models",
        model_source="auto",
        cli_key="zcode",
    ),
    "kimi": ProviderPreset(
        key="kimi",
        label="Kimi 官方",
        kind="official",
        vendor="moonshot",
        protocol="kimi",
        base_url="https://api.moonshot.cn/anthropic",
        models_url="https://api.moonshot.cn/v1/models",
        model_source="auto",
        cli_key="kimi",
    ),
    "qwen": ProviderPreset(
        key="qwen",
        label="通义千问官方",
        kind="official",
        vendor="alibaba",
        protocol="openai",
        base_url="https://token-plan.cn-beijing.maas.aliyuncs.com/apps/anthropic",
        models_url="https://dashscope.aliyuncs.com/compatible-mode/v1/models",
        model_source="auto",
        cli_key="qwen",
    ),
    "qoder": ProviderPreset(
        key="qoder",
        label="Qoder CN 官方",
        kind="official",
        vendor="qoder",
        protocol="openai",
        base_url="",
        models_url="",
        model_source="static",
        cli_key="qoder",
    ),
}


def static_models_for(
    *, base_url: str, vendor: str, protocol: str = "anthropic"
) -> list[dict[str, Any]]:
    """Return a bounded static catalog; only 天翼 has a vendor-published list."""
    if "ai.ctaigw.cn" not in base_url and vendor.lower() != "ctyun":
        return []
    normalized = base_url.rstrip("/")
    result: list[dict[str, Any]] = []
    for call_name in TIANYI_MODELS:
        result.append(
            {
                "call_name": call_name,
                "call_id": "",
                "display_name": call_name,
                "context_size": None,
                "capabilities": {},
                "available": True,
                "protocol": (
                    "openai" if normalized.endswith("/v1") else "anthropic"
                )
                if protocol == "anthropic" and normalized.endswith("/v1")
                else protocol,
            }
        )
    return result


def is_tianyi_url(base_url: str) -> bool:
    return "ai.ctaigw.cn" in (base_url or "").lower()
