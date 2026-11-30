from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_ENV_TEMPLATE = {
    "ANTHROPIC_AUTH_TOKEN": "{api_key}",
    "ANTHROPIC_BASE_URL": "{base_url}",
}


@dataclass(frozen=True, slots=True)
class ModelPreset:
    key: str
    label: str
    cli_program: str
    models_url: str
    base_url: str
    env_template: dict[str, str]
    supports_runtime: bool

    def payload(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "cli_program": self.cli_program,
            "models_url": self.models_url,
            "base_url": self.base_url,
            "env_template": dict(self.env_template),
            "supports_runtime": self.supports_runtime,
        }


PRESETS: tuple[ModelPreset, ...] = (
    ModelPreset(
        key="glm",
        label="GLM (智谱)",
        cli_program="claude",
        models_url="https://open.bigmodel.cn/api/paas/v4/models",
        base_url="https://open.bigmodel.cn/api/anthropic",
        env_template=dict(_ENV_TEMPLATE),
        supports_runtime=True,
    ),
    ModelPreset(
        key="kimi",
        label="Kimi Code",
        cli_program="claude",
        models_url="https://api.moonshot.cn/v1/models",
        base_url="https://api.moonshot.cn/anthropic",
        env_template=dict(_ENV_TEMPLATE),
        supports_runtime=True,
    ),
    ModelPreset(
        key="qwen",
        label="Qwen Code",
        cli_program="claude",
        models_url="https://dashscope.aliyuncs.com/compatible-mode/v1/models",
        base_url="https://token-plan.cn-beijing.maas.aliyuncs.com/apps/anthropic",
        env_template=dict(_ENV_TEMPLATE),
        supports_runtime=True,
    ),
    ModelPreset(
        key="qoder",
        label="Qoder CN",
        cli_program="qoder",
        models_url="",
        base_url="",
        env_template={},
        supports_runtime=False,
    ),
    ModelPreset(
        key="tianyi",
        label="天翼 Token Plan",
        cli_program="claude",
        # Pending live verification; deployment may override this per source.
        models_url="https://ai.ctaigw.cn/coding/v1/models",
        base_url="https://ai.ctaigw.cn/coding",
        env_template=dict(_ENV_TEMPLATE),
        supports_runtime=True,
    ),
)

_PRESET_BY_KEY = {preset.key: preset for preset in PRESETS}


def preset_for(key: str) -> ModelPreset | None:
    return _PRESET_BY_KEY.get(key)


def preset_keys() -> tuple[str, ...]:
    return tuple(_PRESET_BY_KEY)
