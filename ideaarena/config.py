"""Configuration loading, env key parsing, and secret redaction."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.yaml"

# Defense-in-depth: redact common key shapes even if we did not load them.
_SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"sk-or-v1-[0-9A-Za-z_\-]{10,}"),
    re.compile(r"sk-[0-9A-Za-z_\-]{16,}"),
    re.compile(r"gsk_[0-9A-Za-z]{16,}"),
    re.compile(r"tvly-[0-9A-Za-z_\-]{10,}"),
]


@dataclass
class Limits:
    max_tokens_per_call: int = 1400
    max_calls_per_run: int = 60
    request_timeout_seconds: float = 60.0
    max_json_retries: int = 2
    max_rounds: int = 3
    stop_gain_threshold: float = 0.05
    default_retry_after_seconds: float = 30.0
    max_retry_after_seconds: float = 300.0
    max_scout_results: int = 5


@dataclass
class ProviderConfig:
    name: str
    key_env: str
    base_url: str = ""
    models_url: str = ""
    timeout_seconds: float = 45.0


@dataclass
class RoleConfig:
    name: str
    provider: str
    prefer: list[str] = field(default_factory=list)


@dataclass
class Config:
    limits: Limits
    providers: dict[str, ProviderConfig]
    roles: dict[str, RoleConfig]


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
    with open(cfg_path, "r", encoding="utf-8") as fh:
        raw: dict[str, Any] = yaml.safe_load(fh) or {}

    limits_raw = raw.get("limits") or {}
    known_limits = set(Limits.__dataclass_fields__)
    limits = Limits(**{k: v for k, v in limits_raw.items() if k in known_limits})

    providers: dict[str, ProviderConfig] = {}
    for name, p in (raw.get("providers") or {}).items():
        providers[name] = ProviderConfig(
            name=name,
            key_env=str(p.get("key_env", f"{name.upper()}_KEYS")),
            base_url=str(p.get("base_url", "")).rstrip("/"),
            models_url=str(p.get("models_url", "")),
            timeout_seconds=float(p.get("timeout_seconds", limits.request_timeout_seconds)),
        )

    roles: dict[str, RoleConfig] = {}
    for name, r in (raw.get("roles") or {}).items():
        prefer = r.get("prefer") or []
        roles[name] = RoleConfig(
            name=name,
            provider=str(r.get("provider", "")),
            prefer=[str(x) for x in prefer],
        )
    return Config(limits=limits, providers=providers, roles=roles)


def load_keys(config: Config, env: dict[str, str] | None = None) -> dict[str, list[str]]:
    """Read comma-separated provider keys from env. Never log the values."""
    env = os.environ if env is None else env
    result: dict[str, list[str]] = {}
    for name, provider in config.providers.items():
        raw = env.get(provider.key_env, "") or ""
        result[name] = [k.strip() for k in raw.split(",") if k.strip()]
    return result


def load_tavily_keys(env: dict[str, str] | None = None) -> list[str]:
    env = os.environ if env is None else env
    raw = env.get("TAVILY_KEYS", "") or ""
    return [k.strip() for k in raw.split(",") if k.strip()]


class Redactor:
    """Replace known secret values (and common key shapes) with [redacted]."""

    def __init__(self, secrets: list[str] | None = None):
        self._secrets = sorted({s for s in (secrets or []) if s and len(s) >= 4}, key=len, reverse=True)

    def __call__(self, text: Any) -> str:
        out = str(text)
        for secret in self._secrets:
            out = out.replace(secret, "[redacted]")
        for pattern in _SECRET_PATTERNS:
            out = pattern.sub("[redacted]", out)
        return out
