from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# The name of the injected environment variable. Config files reference this
# name instead of carrying a key where the CLI supports an env reference.
API_KEY_ENV = "SUPERAGENT_API_KEY"


def _string(value: Any) -> str:
    return str(value or "").strip()


def _toml_string(value: Any) -> str:
    text = _string(value)
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )


def _model(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "call_name": _string(item.get("call_name")),
        "call_id": _string(item.get("call_id")),
        "display_name": _string(item.get("display_name")) or _string(item.get("call_name")),
        "context_size": item.get("context_size"),
        "capabilities": dict(item.get("capabilities") or {}),
    }


def render_cli_config(
    cli_key: str,
    *,
    base_url: str,
    selected: dict[str, Any],
    models: list[dict[str, Any]],
    api_key: str = "",
    protocol: str = "anthropic",
) -> dict[Path, str]:
    """Return relative config paths and content for one CLI engine."""
    selected_model = _model(selected)
    call_name = selected_model["call_name"]
    all_models = [_model(item) for item in models]
    if cli_key == "claude":
        settings = {
            "env": {
                # Claude settings.json has no api_key_env option; the renderer
                # writes the key into a 0600 file and also injects it by env-file.
                "ANTHROPIC_AUTH_TOKEN": api_key or "${" + API_KEY_ENV + "}",
                "ANTHROPIC_BASE_URL": base_url,
                "ANTHROPIC_MODEL": call_name,
            },
            "modelAliases": {
                item["display_name"]: item["call_name"] for item in all_models
            },
        }
        return {Path("settings.json"): json.dumps(settings, ensure_ascii=False, indent=2)}
    if cli_key == "kimi":
        lines = [
            "[provider]",
            f'api_key_env = "{API_KEY_ENV}"',
            f'base_url = "{_toml_string(base_url)}"',
            f'protocol = "{_toml_string(protocol)}"',
            "",
        ]
        for item in all_models:
            caps = ", ".join(
                f'"{_toml_string(name)}"' for name in sorted(item["capabilities"])
            )
            lines.extend(
                [
                    "[[models]]",
                    f'call_name = "{_toml_string(item["call_name"])}"',
                    f'call_id = "{_toml_string(item["call_id"])}"',
                    f'context_size = {item["context_size"] or 0}',
                    f"capabilities = [{caps}]",
                    "",
                ]
            )
        lines.extend([f'default_model = "{_toml_string(call_name)}"', ""])
        return {Path("config.toml"): "\n".join(lines)}
    if cli_key == "zcode":
        # ZCode has no api_key_env option: keep the key in a 0600 file and also
        # inject it through the Docker env-file for any child process.
        provider = {
            "base_url": base_url,
            "protocol": "anthropic-messages",
            "apiKey": api_key,
            "models": [
                {
                    "name": item["call_name"],
                    "id": item["call_id"],
                    "display_name": item["display_name"],
                }
                for item in all_models
            ],
        }
        cli = {"default_model": call_name, "mode": "yolo"}
        return {
            Path(".zcode/v2/provider_config.json"): json.dumps(
                provider, ensure_ascii=False, indent=2
            ),
            Path(".zcode/cli/config.json"): json.dumps(cli, ensure_ascii=False, indent=2),
        }
    if cli_key in {"qwen", "qoder"}:
        settings = {
            "modelProviders": [
                {
                    "name": "superagent",
                    "baseUrl": base_url,
                    "apiKey": api_key or "${" + API_KEY_ENV + "}",
                    "protocol": protocol,
                    "models": [
                        {
                            "name": item["call_name"],
                            "id": item["call_id"],
                            "displayName": item["display_name"],
                            "contextSize": item["context_size"],
                            "capabilities": item["capabilities"],
                        }
                        for item in all_models
                    ],
                }
            ],
            "model": call_name,
        }
        return {Path("settings.json"): json.dumps(settings, ensure_ascii=False, indent=2)}
    return {}


def write_cli_config(
    config_home: Path,
    files: dict[Path, str],
    *,
    secret_in_file: bool = False,
) -> list[Path]:
    """Write rendered files inside one session-owned home with tight modes."""
    config_home.mkdir(parents=True, exist_ok=True)
    config_home.chmod(0o700)
    written: list[Path] = []
    for relative, content in files.items():
        # The renderer controls every path; still refuse traversal.
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("invalid config path")
        target = config_home / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.parent.chmod(0o700)
        target.write_text(content, encoding="utf-8")
        target.chmod(0o600 if secret_in_file else 0o640)
        written.append(target)
    return written
