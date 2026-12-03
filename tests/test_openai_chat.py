"""ChatCompletionsProvider and compatible endpoints (DESIGN.md §6.3) against a fake SDK client: no network, no key.
Shapes per openai 3.59.0; DeepSeek's extra fields (reasoning_content, prompt_cache_hit_tokens) as documented."""

import asyncio
import json
import types

import httpx2
import openai
import pytest

from gloss.config import Config
from gloss.providers import ErrorKind, ProviderError, RunRequest
from gloss.providers.context import qa_session
from gloss.providers.endpoints import PRESETS, configured, endpoint_name, image_capable, provider_for, resolve
from gloss.providers.factory import configured_apis, make_provider
from gloss.providers.openai_chat import ChatCompletionsProvider


def chunk(content=None, finish=None, usage=None, reasoning=None, model="deepseek-flash"):
    delta = types.SimpleNamespace(content=content, reasoning_content=reasoning)
    choices = [] if usage is not None else [types.SimpleNamespace(delta=delta, finish_reason=finish)]
    return types.SimpleNamespace(model=model, choices=choices, usage=usage)


class FakeStream:
    def __init__(self, chunks):
        self.chunks, self.closed = chunks, False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True
        return False

    def __aiter__(self):
        async def gen():
            for c in self.chunks:
                yield c
        return gen()


class FakeClient:
    def __init__(self):
        self.requests, self.next, self.error = [], None, None
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    async def _create(self, **req):
        self.requests.append(req)
        if self.error:
            raise self.error
        return self.next


def deepseek_usage(hit=0, miss=100):
    return types.SimpleNamespace(prompt_tokens=hit + miss, completion_tokens=7, prompt_cache_hit_tokens=hit,
                                 prompt_cache_miss_tokens=miss, prompt_tokens_details=None,
                                 completion_tokens_details=types.SimpleNamespace(reasoning_tokens=3))


@pytest.fixture
def api():
    c = FakeClient()
    return ChatCompletionsProvider(PRESETS["deepseek"], client=c, name="deepseek_api"), c


def collect(p, req):
    async def go():
        return [e async for e in p.run(req)]
    return asyncio.run(go())


def test_request_shape_and_stream(api, tmp_path):
    p, c = api
    img = tmp_path / "page-2.png"
    img.write_bytes(b"\x89PNG")
    c.next = FakeStream([chunk(reasoning="thinking…"), chunk("Hel"), chunk("lo"), chunk(finish="stop"),
                         chunk(usage=deepseek_usage(hit=64, miss=36))])
    parts = qa_session(img, "opening", None, "question", [])
    evs = collect(p, RunRequest("", system="ROLE", parts=parts))
    assert [(e.kind, e.text) for e in evs if e.kind == "text_delta"] == [("text_delta", "Hel"), ("text_delta", "lo")]
    assert evs[-1].kind == "done" and evs[-1].text == "Hello"  # the thinking is not in the answer
    usage = next(e.data for e in evs if e.kind == "usage")
    assert usage["cache_read_tokens"] == 64 and usage["input_tokens"] == 100 and usage["reasoning_tokens"] == 3
    assert usage["reasoning_chars"] == len("thinking…")
    req = c.requests[0]
    assert req["model"] == "deepseek-flash" and req["stream"] and req["stream_options"] == {"include_usage": True}
    assert req["messages"][0] == {"role": "system", "content": "ROLE"}
    content = req["messages"][1]["content"]
    assert content[0]["type"] == "image_url" and content[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert [b["text"] for b in content[1:]] == ["opening", "question"]
    # only core fields: no official-only extras, no schema (not enforced unless configured)
    assert set(req) == {"model", "messages", "stream", "stream_options"}
    assert c.next.closed


def test_cached_tokens_openai_style(api):
    p, c = api
    u = types.SimpleNamespace(prompt_tokens=50, completion_tokens=5,
                              prompt_tokens_details=types.SimpleNamespace(cached_tokens=32), completion_tokens_details=None)
    c.next = FakeStream([chunk("x"), chunk(finish="stop"), chunk(usage=u)])
    assert next(e.data for e in collect(p, RunRequest("q")) if e.kind == "usage")["cache_read_tokens"] == 32


@pytest.mark.parametrize("finish, msg", [("length", "cut off"), ("content_filter", "content filter")])
def test_bad_finish(api, finish, msg):
    p, c = api
    c.next = FakeStream([chunk("partial", finish=finish)])
    e = collect(p, RunRequest("q"))[-1]
    assert e.kind == "error" and msg in e.text


def _status_error(cls, status, body=None):
    req = httpx2.Request("POST", "https://api.deepseek.com/chat/completions")
    return cls("boom", response=httpx2.Response(status, request=req), body=body)


@pytest.mark.parametrize("err, msg, kind", [
    (lambda: _status_error(openai.AuthenticationError, 401), "DEEPSEEK_API_KEY", ErrorKind.NOT_LOGGED_IN),
    (lambda: _status_error(openai.PermissionDeniedError, 403), "not permitted", ErrorKind.NOT_LOGGED_IN),
    (lambda: _status_error(openai.APIStatusError, 402, {"error": {"message": "Insufficient Balance"}}), "out of credit",
     ErrorKind.QUOTA_EXCEEDED),
    (lambda: _status_error(openai.RateLimitError, 429), "rate limited", ErrorKind.QUOTA_EXCEEDED),
    (lambda: _status_error(openai.InternalServerError, 503), "temporarily unavailable", ErrorKind.UNKNOWN),
    (lambda: _status_error(openai.BadRequestError, 400), "error (400)", ErrorKind.UNKNOWN),
    (lambda: openai.APIConnectionError(request=httpx2.Request("POST", "https://x")), "cannot reach", ErrorKind.UNKNOWN),
])
def test_errors(api, err, msg, kind):
    p, c = api
    c.error = err()
    e = collect(p, RunRequest("q"))[-1]
    assert e.kind == "error" and msg in e.text and e.error_kind == kind


def test_structured_output_only_when_the_endpoint_enforces_it():
    c = FakeClient()
    ep = resolve("glm", {"glm": {"structured_output": True}})
    p = ChatCompletionsProvider(ep, client=c)
    assert p.caps.supports_output_schema
    c.next = FakeStream([chunk('{"title": "T", "subtitle": null}'), chunk(finish="stop")])
    schema = {"type": "object", "properties": {"title": {"type": "string"}, "subtitle": {"type": "string"}},
              "required": ["title"]}
    e = collect(p, RunRequest("q", output_schema=schema))[-1]
    assert e.data == {"title": "T"}
    assert c.requests[0]["response_format"]["type"] == "json_schema"
    assert not ChatCompletionsProvider(PRESETS["glm"], client=FakeClient()).caps.supports_output_schema


def test_claude_alias_is_not_sent(api):
    p, c = api
    c.next = FakeStream([chunk("x"), chunk(finish="stop")])
    collect(p, RunRequest("q", model="sonnet"))
    assert c.requests[0]["model"] == "deepseek-flash"


def test_no_sessions(api):
    assert collect(api[0], RunRequest("q", session_id="x"))[-1].error_kind == ErrorKind.SESSION_INVALID


# --- endpoints ------------------------------------------------------------------------------------------

def test_presets_and_overrides():
    assert endpoint_name("deepseek_api") == "deepseek" and endpoint_name("compat:mine") == "mine"
    assert endpoint_name("claude") is None and provider_for("glm") == "glm_api" and provider_for("x") == "compat:x"
    q = resolve("qwen")
    assert q.missing() == ["base_url", "model"]  # region and model are the user's to choose
    q = resolve("qwen", {"qwen": {"base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
                                  "model": "qwen3-vl-plus"}})
    assert not q.missing() and q.key_env == "DASHSCOPE_API_KEY" and q.images()
    mine = resolve("mine", {"mine": {"base_url": "http://localhost:8000/v1", "key_env": "LOCAL_KEY", "model": "m"}})
    assert mine.protocol == "openai_chat"
    with pytest.raises(ValueError, match="unknown keys"):
        resolve("deepseek", {"deepseek": {"api_key": "sk-in-config"}})  # keys never live in config.toml
    with pytest.raises(ValueError, match="protocol"):
        resolve("deepseek", {"deepseek": {"protocol": "grpc"}})
    with pytest.raises(ValueError, match="no endpoint"):
        resolve("nope")


@pytest.mark.parametrize("endpoint, model, sees", [
    ("deepseek", "deepseek-flash", True), ("deepseek", "deepseek-v4-pro", False), ("deepseek", None, False),
    ("qwen", "qwen3-vl-plus", True), ("qwen", "qwen-vl-max", True), ("qwen", "qwen3-omni-flash", True),
    ("qwen", "qwen3.6-plus", True), ("qwen", "qwen3-coder-plus", False), ("qwen", "qwen-max", False),
    ("glm", "glm-5v-turbo", True), ("glm", "glm-4.6v", True), ("glm", "glm-4.5v", True), ("glm", "glm-5.1", False),
    ("glm", "glm-5-turbo", False), ("mine", "some-model", False),
])
def test_image_rule(endpoint, model, sees):
    assert image_capable(endpoint, model) is sees


def test_config_override_of_images():
    ep = resolve("deepseek", {"deepseek": {"model": "deepseek-v4-pro", "supports_images": True}})
    assert ep.images()


def test_key_bound_to_its_endpoint(monkeypatch):
    """The deepseek endpoint reads DEEPSEEK_API_KEY only, and sends it only to its own base URL."""
    for k in ("DEEPSEEK_API_KEY", "ZAI_API_KEY", "DASHSCOPE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://elsewhere.invalid")
    with pytest.raises(ProviderError, match="DEEPSEEK_API_KEY"):
        ChatCompletionsProvider(PRESETS["deepseek"])
    seen = {}
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kw: seen.update(kw) or object())
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    ChatCompletionsProvider(PRESETS["deepseek"])
    assert seen["api_key"] == "sk-ds" and seen["base_url"] == "https://api.deepseek.com"


def test_configured_lists_only_ready_endpoints(monkeypatch):
    for k in ("DEEPSEEK_API_KEY", "ZAI_API_KEY", "DASHSCOPE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "x")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "x")  # key but no base_url / model: not ready
    assert [e.name for e in configured()] == ["deepseek"]
    over = {"qwen": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen3-vl-plus"}}
    assert configured_apis(Config(endpoints=over)) == ["deepseek_api", "qwen_api"]


def test_factory_builds_each_protocol(monkeypatch, tmp_path):
    import anthropic
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    seen = []
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kw: seen.append(kw) or object())
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: seen.append(kw) or object())
    p = make_provider(Config(provider="deepseek_api", workspace=tmp_path))
    assert isinstance(p, ChatCompletionsProvider) and p.name == "deepseek_api" and p.model == "deepseek-flash"
    assert p.caps.supports_images and not p.caps.supports_tools and not p.caps.supports_sessions
    over = {"deepseek": {"protocol": "anthropic", "base_url": "https://api.deepseek.com/anthropic"}}
    p = make_provider(Config(provider="deepseek_api", endpoints=over, workspace=tmp_path))
    assert p.compat and p.name == "deepseek_api" and seen[-1]["base_url"] == "https://api.deepseek.com/anthropic"
    body = p.build_request(qa_session(tmp_path / "x.png", "o", None, "q", []) [1:], "SYS", None)
    assert "cache_control" not in json.dumps(body) and "betas" not in body and "fallbacks" not in body
    over = {"deepseek": {"protocol": "openai_responses"}}
    p = make_provider(Config(provider="deepseek_api", endpoints=over, workspace=tmp_path, model="deepseek-v4-pro"))
    body = p.build_request(qa_session(tmp_path / "x.png", "o", None, "q", [])[1:], "SYS", None)
    assert body["model"] == "deepseek-v4-pro" and "store" not in body and "max_output_tokens" not in body
    assert "prompt_cache_breakpoint" not in json.dumps(body) and not p.caps.supports_images
    with pytest.raises(ProviderError, match="base_url, model"):
        make_provider(Config(provider="qwen_api", workspace=tmp_path))
    assert not make_provider(Config(provider="deepseek_api", workspace=tmp_path, images=False)).caps.supports_images


def test_config_reads_endpoints(tmp_path):
    f = tmp_path / "config.toml"
    f.write_text('[llm]\nprovider = "compat:local"\nimages = false\n[llm.endpoints.local]\n'
                 'base_url = "http://127.0.0.1:8000/v1"\nkey_env = "LOCAL_KEY"\nmodel = "m"\n')
    c = Config.load(f)
    assert c.provider == "compat:local" and c.images is False and c.endpoints["local"]["model"] == "m"
    f.write_text('[llm.endpoints.deepseek]\napi_key = "sk-oops"\n')
    with pytest.raises(ValueError, match="unknown keys"):
        Config.load(f)
