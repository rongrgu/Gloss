"""OpenAI Chat Completions, for compatible endpoints (DESIGN.md §6.3): DeepSeek, Qwen (Model Studio), GLM,
and anything else that speaks the protocol (Kimi, a local vLLM / Ollama…) with no new code.

Names checked against the installed SDK (openai 3.59.0): `client.chat.completions.create(stream=True,
stream_options={"include_usage": True})` returns an AsyncStream (async context manager) of chunks;
`choices[0].delta.content`, `choices[0].finish_reason`, a final chunk with `usage` and no choices.
Fields the SDK doesn't type (DeepSeek's `reasoning_content`, `prompt_cache_hit_tokens`) are read with getattr.

Like the other API providers: no sessions (every Q&A turn sends the stored history, built by context.py with a
stable prefix, which these endpoints cache automatically), no tools, a system message first, then one user
message whose content is the context parts in order.
"""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from . import context
from .base import Capabilities, ErrorKind, Event, ProviderError, RunRequest
from .context import Part
from .endpoints import CLAUDE_ALIASES, Endpoint
from .schemas import from_strict, parse_json, to_strict

MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


def _get(obj: Any, *names: str) -> Any:
    """The first attribute (or dict key) that is set: SDK objects keep unknown fields as extras."""
    for n in names:
        v = obj.get(n) if isinstance(obj, dict) else getattr(obj, n, None)
        if v is not None:
            return v
    return None


def usage_dict(u: Any) -> dict[str, Any]:
    """Token counts in Gloss's terms. Cache hits: OpenAI's `prompt_tokens_details.cached_tokens` (Qwen, GLM) or
    DeepSeek's `prompt_cache_hit_tokens`."""
    details = _get(u, "prompt_tokens_details")
    out_details = _get(u, "completion_tokens_details")
    return {"input_tokens": _get(u, "prompt_tokens"), "output_tokens": _get(u, "completion_tokens"),
            "cache_read_tokens": _get(u, "prompt_cache_hit_tokens") if _get(u, "prompt_cache_hit_tokens") is not None
            else (_get(details, "cached_tokens") if details is not None else None),
            "cache_write_tokens": None,
            "reasoning_tokens": _get(out_details, "reasoning_tokens") if out_details is not None else None}


class ChatCompletionsProvider:
    caps = Capabilities(supports_output_schema=False, supports_image_flag=True, supports_append_system_prompt=True,
                        streams_text_deltas=True, supports_tools=False, supports_sessions=False)
    supports_tools = False

    def __init__(self, endpoint: Endpoint, model: str | None = None, timeout: float = 600, client: Any = None,
                 name: str | None = None):
        import dataclasses
        self.endpoint = endpoint
        self.name = name or f"compat:{endpoint.name}"
        self.label = endpoint.label or endpoint.name
        self.model = (model or endpoint.model or "").strip()
        if not self.model:
            raise ProviderError(f"[llm.endpoints.{endpoint.name}] needs a model")
        self.caps = dataclasses.replace(self.caps, supports_output_schema=endpoint.structured_output,
                                        supports_images=endpoint.images())
        if client is None:
            try:
                import openai
            except ImportError as e:
                raise ProviderError("this provider needs the openai SDK: pip install 'glossr[openai]'") from e
            if endpoint.missing():
                raise ProviderError(f"[llm.endpoints.{endpoint.name}] needs {', '.join(endpoint.missing())} "
                                    "(see config.example.toml)")
            key = endpoint.key()
            if not key:
                raise ProviderError(f"{self.label} needs {endpoint.key_env} to be set", ErrorKind.NOT_LOGGED_IN)
            # The key goes only to this endpoint's base_url (never OPENAI_BASE_URL or another endpoint's).
            client = openai.AsyncOpenAI(api_key=key, base_url=endpoint.base_url, timeout=timeout)
        self.client = client

    def build_request(self, parts: list[Part], system: str | None, json_schema: dict | None,
                      model: str | None = None) -> dict[str, Any]:
        content: list[dict[str, Any]] = []
        for part in parts:
            if part.image is not None:
                p = Path(part.image)
                media = MEDIA_TYPES.get(p.suffix.lower())
                if media is None:
                    raise ProviderError(f"unsupported image type: {p.name}")
                data = base64.standard_b64encode(p.read_bytes()).decode()
                content.append({"type": "image_url", "image_url": {"url": f"data:{media};base64,{data}"}})
            else:
                content.append({"type": "text", "text": part.text or ""})
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": content})
        if model and model.strip().lower() in CLAUDE_ALIASES:  # left over from a Claude config: use the endpoint's
            model = None
        req: dict[str, Any] = {"model": (model or "").strip() or self.model, "messages": messages, "stream": True,
                               "stream_options": {"include_usage": True}}
        if self.endpoint.max_output_tokens:
            req["max_tokens"] = self.endpoint.max_output_tokens
        if json_schema is not None:  # only when the endpoint says it enforces it (Endpoint.structured_output)
            req["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "gloss_output", "strict": True, "schema": to_strict(json_schema)}}
        return req

    async def run(self, req: RunRequest) -> AsyncIterator[Event]:
        if req.session_id is not None:
            yield Event("error", text="the API has no sessions", error_kind=ErrorKind.SESSION_INVALID)
            return
        parts = req.parts if req.parts is not None else context.text_only(req.prompt, req.images)
        try:
            body = self.build_request(parts, req.system, req.output_schema, req.model)
        except ProviderError as e:
            yield Event("error", text=str(e), error_kind=e.kind)
            return
        import openai

        def fail(text: str, kind: ErrorKind = ErrorKind.UNKNOWN) -> Event:
            return Event("error", text=text, error_kind=kind)

        text, finish, usage, model, reasoning_chars = "", None, None, None, 0
        try:
            stream = await self.client.chat.completions.create(**body)
            async with stream:
                async for chunk in stream:
                    model = _get(chunk, "model") or model
                    if _get(chunk, "usage") is not None:
                        usage = chunk.usage
                    for choice in _get(chunk, "choices") or []:
                        delta = _get(choice, "delta")
                        if delta is not None:
                            # thinking (DeepSeek / GLM `reasoning_content`) is not part of the answer: counted only
                            r = _get(delta, "reasoning_content", "reasoning")
                            if isinstance(r, str):
                                reasoning_chars += len(r)
                            piece = _get(delta, "content")
                            if piece:
                                text += piece
                                yield Event("text_delta", text=piece)
                        finish = _get(choice, "finish_reason") or finish
        except openai.AuthenticationError:
            yield fail(f"{self.label}: invalid API key (401), check {self.endpoint.key_env}", ErrorKind.NOT_LOGGED_IN)
            return
        except openai.PermissionDeniedError as e:
            yield fail(f"{self.label}: API key not permitted (403): {e.message}", ErrorKind.NOT_LOGGED_IN)
            return
        except openai.RateLimitError as e:
            body_text = str(getattr(e, "body", "") or e.message).lower()
            if getattr(e, "code", None) == "insufficient_quota" or "balance" in body_text or "quota" in body_text:
                yield fail(f"{self.label}: the account is out of credit", ErrorKind.QUOTA_EXCEEDED)
            else:
                yield fail(f"{self.label}: rate limited (429); try again shortly", ErrorKind.QUOTA_EXCEEDED)
            return
        except openai.APIStatusError as e:
            if e.status_code == 402:  # DeepSeek: Insufficient Balance
                yield fail(f"{self.label}: the account is out of credit (402)", ErrorKind.QUOTA_EXCEEDED)
            elif e.status_code >= 500:
                yield fail(f"{self.label} temporarily unavailable ({e.status_code}); try again shortly")
            else:
                yield fail(f"{self.label} error ({e.status_code}): {e.message}")
            return
        except openai.APIConnectionError:
            yield fail(f"cannot reach {self.label} ({self.endpoint.base_url}); check your network")
            return

        if usage is not None:
            data = usage_dict(usage)
            if reasoning_chars:
                data["reasoning_chars"] = reasoning_chars
            yield Event("usage", data=data)
        if finish == "length":
            yield fail(f"{self.label}: the answer was cut off (max tokens reached)")
            return
        if finish == "content_filter":
            yield fail(f"{self.label} declined this request (content filter)")
            return
        data = None
        if req.output_schema is not None:
            try:
                data = from_strict(parse_json(text), req.output_schema)
            except ValueError:
                yield fail(f"structured output was not valid JSON: {text[:200]}")
                return
        yield Event("done", text=text, model=model or self.model, data=data)
