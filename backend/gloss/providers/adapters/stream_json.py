"""The stream-json event format shared by `claude -p` and Qwen Code (`qwen`), DESIGN.md §2.1 / §6.3.

Both print one JSON object per line: `system` (init: session id, model), `stream_event` (Anthropic-style
message_start / content_block_delta, with --include-partial-messages), `assistant` (whole messages, with
tool_use blocks), `result` (the end: usage, the answer or the error). Lines from subagents carry a
`parent_tool_use_id` and are skipped. Subclasses say what differs: which tools to show, where the error
text and the structured result are.
"""

from __future__ import annotations

from ..base import ErrorKind, Event, RunRequest


class StreamJsonParser:
    name = "stream-json"
    session_subtypes: tuple[str, ...] = ("init",)

    # --- what differs per CLI ---

    def tool_name(self, name: str) -> str | None:
        """The name to report a tool call under, or None to not report it."""
        return name

    def error_text(self, obj: dict) -> tuple[str, str]:
        """(message for the user, text to classify) from an `is_error` result."""
        errors = " ".join(obj.get("errors") or [])
        text = obj.get("result") or errors
        return text, f"{text} {errors}"

    def structured(self, obj: dict):
        return obj.get("structured_output")

    def classify_error(self, text: str, returncode: int | None, req: RunRequest | None,
                       status: int | None = None) -> ErrorKind:
        return ErrorKind.UNKNOWN

    # --- shared ---

    def parse_line(self, obj: dict, state: dict) -> list[Event]:
        kind = obj.get("type")
        out: list[Event] = []
        if kind == "system" and obj.get("subtype") in self.session_subtypes:
            state["model"] = obj.get("model")
            if obj.get("session_id"):
                out.append(Event("session", session_id=obj["session_id"], raw=obj))
        elif kind == "stream_event" and obj.get("parent_tool_use_id") is None:
            e = obj.get("event", {})
            if e.get("type") == "message_start" and state.get("text"):
                # A new assistant message after one that had text (a preamble before a tool call):
                # close the old one so the consumer starts over with the next delta.
                out.append(Event("text_final", text=state["text"]))
                state["text"] = ""
            elif e.get("type") == "content_block_delta" and e.get("delta", {}).get("type") == "text_delta":
                state["text"] = state.get("text", "") + e["delta"]["text"]
                out.append(Event("text_delta", text=e["delta"]["text"]))
        elif kind == "assistant" and obj.get("parent_tool_use_id") is None:
            for block in obj.get("message", {}).get("content", []):
                if block.get("type") != "tool_use":
                    continue
                name = self.tool_name(block.get("name", ""))
                if name:
                    out.append(Event("tool", name=name, data=block.get("input") or {}, raw=obj))
        elif kind == "result":
            u = obj.get("usage") or {}
            if u:
                out.append(Event("usage", data={
                    "input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens"),
                    "cache_read_tokens": u.get("cache_read_input_tokens"),
                    "cache_write_tokens": u.get("cache_creation_input_tokens")}))
            if obj.get("is_error"):
                text, classify = self.error_text(obj)
                out.append(Event("error", error_kind=self.classify_error(classify, None, None,
                                                                            obj.get("api_error_status")),
                                 text=f"{self.name} error ({obj.get('api_error_status') or obj.get('subtype')}): {text}",
                                 raw=obj))
            else:
                out.append(Event("done", text=obj.get("result") or "", session_id=obj.get("session_id"),
                                 model=state.get("model"), cost_usd=obj.get("total_cost_usd"),
                                 data=self.structured(obj), raw=obj))
        return out
