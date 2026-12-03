"""Pick the LLMProvider from config (DESIGN.md §6)."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from dataclasses import dataclass

from ..config import Config
from .base import Capabilities, ErrorKind, Event, LLMProvider, ProviderError, RunRequest
from .cli_runner import CLIProvider

PROVIDERS = ("claude", "codex", "qwen", "anthropic_api", "openai_api", "deepseek_api", "qwen_api", "glm_api",
             "compat:<name>")
ALIASES = {"claude_cli": "claude"}  # the name before the CLI adapters
CLAUDE_ALIASES = {"haiku", "sonnet", "opus", "fable"}


def non_claude(model: str | None) -> str | None:
    """codex has its own default model; a Claude alias left over from the default config means "no choice"."""
    return None if not model or model.strip().lower() in CLAUDE_ALIASES else model


CLIS = ("claude", "codex", "qwen")  # detection order; the first is the default while a choice is pending
LABELS = {"claude": "Claude Code", "codex": "Codex", "qwen": "Qwen Code", "anthropic_api": "Anthropic API",
          "openai_api": "OpenAI API", "deepseek_api": "DeepSeek API", "qwen_api": "Qwen API", "glm_api": "GLM API"}


def join_names(names: list[str]) -> str:
    """"A and B", "A, B and C"."""
    return " and ".join(names) if len(names) < 3 else ", ".join(names[:-1]) + " and " + names[-1]


def label(name: str) -> str:
    if name.startswith("compat:"):
        return name.removeprefix("compat:")
    return LABELS.get(name, name)


def provider_name(config: Config) -> str | None:
    """The provider set in config.toml, or None to detect it (§6.2)."""
    return ALIASES.get(config.provider, config.provider) if config.provider else None


def installed_clis(config: Config) -> list[str]:
    from .adapters.claude import find_claude
    from .adapters.codex import find_codex
    from .adapters.qwen import find_qwen
    found = {"claude": config.claude_bin or find_claude(), "codex": config.codex_bin or find_codex(),
             "qwen": config.qwen_bin or find_qwen()}
    return [n for n in CLIS if found[n]]


def configured_apis(config: Config) -> list[str]:
    """Endpoint providers ready to switch to from the home page: required fields set and the key present.
    API providers are never picked automatically (§6.2): they need a key and cost money per call."""
    from .endpoints import configured, provider_for
    return [provider_for(ep.name) for ep in configured(config.endpoints)]


@dataclass
class Choice:
    """Which provider runs, and why: config (set in config.toml) / choice (picked in the app) /
    auto (the only CLI installed) / pending (both installed, not picked yet: claude meanwhile) / none."""
    name: str | None
    source: str
    available: list[str]

    @property
    def needs_choice(self) -> bool:
        return self.source == "pending"


def choose_provider(config: Config, picked: str | None = None) -> Choice:
    configured = provider_name(config)
    available = installed_clis(config)
    if configured:
        return Choice(configured, "config", available)
    if picked in available or (picked and picked in configured_apis(config)):
        return Choice(picked, "choice", available)
    if len(available) == 1:
        return Choice(available[0], "auto", available)
    if available:
        return Choice(available[0], "pending", available)
    return Choice(None, "none", available)


class MissingProvider:
    """No CLI is installed (and config.toml names no provider): every call says so."""
    name = "none"
    caps = Capabilities(supports_output_schema=True, supports_image_flag=False, supports_append_system_prompt=True,
                        streams_text_deltas=True)
    supports_tools = True
    model = None

    async def run(self, req: RunRequest) -> AsyncIterator[Event]:
        yield Event("error", error_kind=ErrorKind.NOT_INSTALLED,
                    text="No AI is set up: neither Claude Code (`claude`), Codex (`codex`) nor Qwen Code (`qwen`) "
                         "is installed. Install one, log in, and restart Gloss.")


class BrokenProvider:
    """The provider config.toml names can't be set up (no key, an incomplete endpoint, a missing SDK): Gloss still
    starts, and every call reports why (the home page shows it too)."""
    caps = Capabilities(supports_output_schema=True, supports_image_flag=False, supports_append_system_prompt=True,
                        streams_text_deltas=True)
    supports_tools = True
    model = None

    def __init__(self, name: str, error: ProviderError):
        self.name, self.error = name, error

    async def run(self, req: RunRequest) -> AsyncIterator[Event]:
        yield Event("error", error_kind=self.error.kind, text=str(self.error))


def make_provider_or_broken(config: Config, name: str | None = None) -> LLMProvider:
    try:
        return make_provider(config, name)
    except ProviderError as e:
        return BrokenProvider(name or provider_name(config) or "none", e)


def make_provider(config: Config, name: str | None = None) -> LLMProvider:
    provider = _make(config, name or provider_name(config) or choose_provider(config).name)
    if config.images is not None and hasattr(provider, "caps"):  # `[llm] images` overrides the guess (§6.3)
        provider.caps = dataclasses.replace(provider.caps, supports_images=config.images)
    return provider


def _make(config: Config, name: str | None) -> LLMProvider:
    if name is None:
        return MissingProvider()
    if name == "claude":
        from .adapters.claude import ClaudeAdapter
        return CLIProvider(ClaudeAdapter(config.claude_bin), config.workspace, model=config.model, timeout=config.timeout)
    if name == "codex":
        from .adapters.codex import CodexAdapter
        return CLIProvider(CodexAdapter(config.codex_bin, use_api_key=config.codex_auth == "api_key"),
                           config.workspace, model=non_claude(config.model), timeout=config.timeout)
    if name == "qwen":
        from .adapters.qwen import QwenAdapter
        model = non_claude(config.model)
        return CLIProvider(QwenAdapter(config.qwen_bin, model=model), config.workspace, model=model,
                           timeout=config.timeout)
    if name == "anthropic_api":
        from .anthropic_api import AnthropicAPIProvider
        return AnthropicAPIProvider(config.model, timeout=config.timeout)
    if name == "openai_api":
        from .openai_api import OpenAIAPIProvider
        return OpenAIAPIProvider(config.model, timeout=config.timeout)
    from .endpoints import endpoint_name, resolve
    ep_name = endpoint_name(name)
    if ep_name is None:
        raise ValueError(f"unknown provider {name!r} ({' | '.join(PROVIDERS)})")
    return endpoint_provider(resolve(ep_name, config.endpoints), name, non_claude(config.model), config.timeout)


def endpoint_provider(ep, name: str, model: str | None, timeout: float) -> LLMProvider:
    """One compatible endpoint (§6.3) through the provider for its protocol; only core fields are sent."""
    model = model or ep.model
    if ep.missing() or not model:
        missing = [m for m in ep.missing() if m != "model"] + ([] if model else ["model"])
        raise ProviderError(f"[llm.endpoints.{ep.name}] needs {', '.join(missing)} in config.toml "
                            "(see config.example.toml)", ErrorKind.NOT_LOGGED_IN)
    from .endpoints import image_capable
    images = ep.supports_images if ep.supports_images is not None else image_capable(ep.name, model)
    common = dict(base_url=ep.base_url, key_env=ep.key_env, compat=True, name=name, label=ep.label or ep.name,
                  supports_images=images, supports_output_schema=ep.structured_output)
    if ep.protocol == "anthropic":
        from .anthropic_api import AnthropicAPIProvider
        return AnthropicAPIProvider(model, timeout=timeout, **common)
    if ep.protocol == "openai_responses":
        from .openai_api import OpenAIAPIProvider
        return OpenAIAPIProvider(model, timeout=timeout, max_output_tokens=ep.max_output_tokens, **common)
    from dataclasses import replace

    from .openai_chat import ChatCompletionsProvider
    return ChatCompletionsProvider(replace(ep, model=model, supports_images=images), timeout=timeout, name=name)
