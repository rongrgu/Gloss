"""Keys and base URLs never cross providers (DESIGN.md §6.3): CLI environments drop variables that would
redirect them, and the official API providers pass their base URL explicitly instead of following
ANTHROPIC_BASE_URL / OPENAI_BASE_URL."""

import anthropic
import openai

from gloss.providers.adapters.claude import ClaudeAdapter
from gloss.providers.adapters.codex import CodexAdapter
from gloss.providers.anthropic_api import AnthropicAPIProvider
from gloss.providers.openai_api import OpenAIAPIProvider


def test_claude_env_drops_redirects(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("UNRELATED", "kept")
    env = ClaudeAdapter().env()
    assert not {"ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"} & set(env)
    assert env["UNRELATED"] == "kept"


def test_codex_env_drops_base_url(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.deepseek.com")
    assert "OPENAI_BASE_URL" not in CodexAdapter().env()
    assert "OPENAI_BASE_URL" not in CodexAdapter(use_api_key=True).env()


def test_anthropic_api_ignores_base_url_env(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic")
    seen = {}
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: seen.update(kw) or object())
    AnthropicAPIProvider("sonnet")
    assert seen["base_url"] == "https://api.anthropic.com" and seen["api_key"] == "sk-ant"


def test_openai_api_ignores_base_url_env(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oa")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.deepseek.com")
    seen = {}
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kw: seen.update(kw) or object())
    OpenAIAPIProvider(None)
    assert seen["base_url"] == "https://api.openai.com/v1" and seen["api_key"] == "sk-oa"
