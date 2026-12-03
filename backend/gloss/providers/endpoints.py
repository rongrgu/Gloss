"""Compatible endpoints (DESIGN.md §6.3): other companies' models over a protocol Gloss already speaks.

DeepSeek, Alibaba Model Studio (Qwen) and Zhipu (GLM) all serve OpenAI Chat Completions (and some also
OpenAI Responses / Anthropic Messages), so they reuse the existing providers instead of new code:

    openai_chat       -> ChatCompletionsProvider (openai_chat.py)
    openai_responses  -> OpenAIAPIProvider(compat=True)
    anthropic         -> AnthropicAPIProvider(compat=True)

An endpoint binds its key to its base URL: the key is read only from `key_env` and only ever sent to
`base_url`. Keys never live in config.toml, only the name of the variable that holds them.

Presets are defaults; `[llm.endpoints.<name>]` in config.toml overrides any field or defines a new endpoint
(`provider = "compat:<name>"`).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, fields, replace
from typing import Any, Literal

Protocol = Literal["openai_chat", "openai_responses", "anthropic"]
PROTOCOLS = ("openai_chat", "openai_responses", "anthropic")
CLAUDE_ALIASES = {"haiku", "sonnet", "opus", "fable"}  # config values meant for Claude: ignored by these endpoints


@dataclass(frozen=True)
class Endpoint:
    name: str  # "deepseek" / "qwen" / "glm" / a user-defined name
    protocol: Protocol
    base_url: str
    key_env: str  # the key is read only from this environment variable
    model: str | None
    label: str = ""  # shown in the app: "DeepSeek API"
    supports_images: bool | None = None  # None: decided by the model name (image_capable)
    # The endpoint really enforces a JSON schema on the answer. Off unless verified: Gloss then asks for JSON in
    # the prompt and checks it (Tutor._stream), which works everywhere.
    structured_output: bool = False
    max_output_tokens: int | None = None  # None: the endpoint's own default
    prompt_cache: Literal["explicit", "auto", "none"] = "auto"  # auto: the endpoint caches identical prefixes

    def missing(self) -> list[str]:
        """Required fields that are still empty."""
        return [f for f in ("base_url", "key_env", "model") if not getattr(self, f)]

    def key(self) -> str | None:
        return os.environ.get(self.key_env) if self.key_env else None

    def images(self) -> bool:
        return self.supports_images if self.supports_images is not None else image_capable(self.name, self.model)


PRESETS: dict[str, Endpoint] = {
    # https://api-docs.deepseek.com. Only deepseek-flash (V4.1 Flash) takes images; the others answer 400.
    "deepseek": Endpoint("deepseek", "openai_chat", "https://api.deepseek.com", "DEEPSEEK_API_KEY", "deepseek-flash",
                         label="DeepSeek API"),
    # Model Studio / 百炼: the base URL depends on the region and account, and model names change fast, so
    # both must be set in config.toml (examples in config.example.toml).
    "qwen": Endpoint("qwen", "openai_chat", "", "DASHSCOPE_API_KEY", None, label="Qwen API"),
    # Z.ai (international). China (BigModel) is https://open.bigmodel.cn/api/paas/v4 with a separate account.
    # The general pay-as-you-go endpoint, not the Coding Plan one (…/api/coding/paas/v4).
    "glm": Endpoint("glm", "openai_chat", "https://api.z.ai/api/paas/v4", "ZAI_API_KEY", "glm-5v-turbo",
                    label="GLM API"),
}
# provider name in config.toml -> endpoint name
PROVIDER_ENDPOINTS = {"deepseek_api": "deepseek", "qwen_api": "qwen", "glm_api": "glm"}
COMPAT_PREFIX = "compat:"


def endpoint_name(provider: str) -> str | None:
    """The endpoint a provider name refers to, or None if it isn't an endpoint provider."""
    if provider in PROVIDER_ENDPOINTS:
        return PROVIDER_ENDPOINTS[provider]
    if provider.startswith(COMPAT_PREFIX):
        return provider[len(COMPAT_PREFIX):] or None
    return None


def provider_for(endpoint: str) -> str:
    """The provider name that uses an endpoint: deepseek -> deepseek_api, mine -> compat:mine."""
    for p, e in PROVIDER_ENDPOINTS.items():
        if e == endpoint:
            return p
    return COMPAT_PREFIX + endpoint


ENDPOINT_KEYS = {f.name for f in fields(Endpoint)} - {"name"}


def resolve(name: str, overrides: dict[str, dict[str, Any]] | None = None) -> Endpoint:
    """A preset with its `[llm.endpoints.<name>]` overrides applied, or a user-defined endpoint."""
    over = dict((overrides or {}).get(name) or {})
    bad = set(over) - ENDPOINT_KEYS
    if bad:
        raise ValueError(f"unknown keys in [llm.endpoints.{name}]: {sorted(bad)} (use {', '.join(sorted(ENDPOINT_KEYS))})")
    if "protocol" in over and over["protocol"] not in PROTOCOLS:
        raise ValueError(f"[llm.endpoints.{name}] protocol must be one of {', '.join(PROTOCOLS)}")
    if name in PRESETS:
        ep = PRESETS[name]
    elif over:
        ep = Endpoint(name, over.get("protocol", "openai_chat"), "", "", None, label=name)
    else:
        raise ValueError(f"no endpoint {name!r}: add [llm.endpoints.{name}] to config.toml "
                         f"(presets: {', '.join(PRESETS)})")
    over = {k: (v if v != "" else None) if k in ("model", "supports_images", "max_output_tokens") else v
            for k, v in over.items()}
    return replace(ep, **over)


def configured(overrides: dict[str, dict[str, Any]] | None = None) -> list[Endpoint]:
    """Endpoints ready to use: every required field set and the key present (the home page's "switch to")."""
    names = list(PRESETS) + [n for n in (overrides or {}) if n not in PRESETS]
    out = []
    for n in names:
        try:
            ep = resolve(n, overrides)
        except ValueError:
            continue
        if not ep.missing() and ep.key():
            out.append(ep)
    return out


# --- which models can see images --------------------------------------------------------------------------

def image_capable(endpoint: str, model: str | None) -> bool:
    """Best guess from the model name; config `supports_images` overrides it. Unknown models: False (the slide
    text is always there; a wrongly sent image is a 400 error on most of these endpoints)."""
    m = (model or "").strip().lower()
    if not m:
        return False
    if m.startswith("deepseek"):
        # only V4.1 Flash, plus any "vision" model DeepSeek may add
        return m == "deepseek-flash" or "vision" in m or "-vl" in m
    if m.startswith("glm"):
        # a "v" right after the version: glm-5v-turbo, glm-4.6v, glm-4.5v; glm-5.x text models can't see
        return bool(re.match(r"glm-[0-9.]+v", m)) or m.startswith("glm-5.3-flash")
    if m.startswith(("qwen", "qvq")) or endpoint == "qwen":
        # VL / Omni / QVQ models, and the multimodal Qwen 3.5+ plus / max lines (as Qwen Code's own table)
        return bool(re.search(r"(^|-)vl(-|$)|vl-|omni|^qvq", m)) or bool(
            re.match(r"qwen3\.[5-9]-(plus|flash|max)|qwen4-max|qwen3-vl", m))
    if m.startswith(("gpt-", "claude-", "gemini-")) or re.match(r"o\d", m):
        return True
    return False
