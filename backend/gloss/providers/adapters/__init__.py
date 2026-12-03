"""CLI adapters by name (DESIGN.md §6)."""

from .claude import ClaudeAdapter
from .codex import CodexAdapter
from .qwen import QwenAdapter

ADAPTERS = {"claude": ClaudeAdapter, "codex": CodexAdapter, "qwen": QwenAdapter}

__all__ = ["ADAPTERS", "ClaudeAdapter", "CodexAdapter", "QwenAdapter"]
