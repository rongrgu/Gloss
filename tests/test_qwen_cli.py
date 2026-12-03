"""QwenAdapter (Qwen Code) with the generic CLI runner, against tests/fake_qwen.py. The flags and shapes were
verified on a real qwen 0.28.0 with scripts/probe_more.py (DESIGN.md §6.3)."""

import asyncio
import json
import stat
import sys
from pathlib import Path

import pytest

from gloss.providers import CourseToolSpec, ErrorKind, RunRequest
from gloss.providers.adapters.qwen import EXCLUDED, QwenAdapter
from gloss.providers.cli_runner import CLIProvider

FAKE = Path(__file__).parent / "fake_qwen.py"
FIXTURE = Path(__file__).parent / "fixtures" / "qwen_stream.jsonl"


@pytest.fixture(autouse=True)
def no_user_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # no ~/.qwen/settings.json


@pytest.fixture
def qwen(tmp_path, monkeypatch):
    exe = tmp_path / "qwen"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_QWEN_LOG", str(log))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-qwen-needs-this")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.invalid")
    ws = tmp_path / "ws"
    ws.mkdir()
    p = CLIProvider(QwenAdapter(str(exe)), ws, timeout=5)
    p.calls = lambda: [json.loads(line) for line in log.read_text().splitlines()]
    return p


def run(p, mode, monkeypatch, req=None):
    monkeypatch.setenv("FAKE_QWEN_MODE", mode)

    async def go():
        return [e async for e in p.run(req or RunRequest("question?"))]
    return asyncio.run(go())


def test_parse_recorded_fixture():
    a, state, evs = QwenAdapter(), {}, []
    for line in FIXTURE.read_text().splitlines():
        obj = json.loads(line)
        if "_comment" not in obj:
            evs += a.parse_line(obj, state)
    assert [(e.kind, e.name or e.text) for e in evs] == [
        ("session", ""), ("tool", "Read"), ("text_delta", "RESULT: IN"), ("text_delta", "SIDE-TEXT-7"),
        ("usage", ""), ("done", "RESULT: INSIDE-TEXT-7")]
    assert evs[0].session_id == evs[-1].session_id and evs[-1].model == "fake-model"
    # summed over the two model turns (the read, then the answer)
    assert evs[4].data == {"input_tokens": 200, "output_tokens": 20, "cache_read_tokens": 128, "cache_write_tokens": None}


def test_new_one_off_call(qwen, monkeypatch):
    evs = run(qwen, "ok", monkeypatch)
    assert [e.kind for e in evs] == ["session", "text_delta", "text_delta", "usage", "done"]
    assert evs[-1].text == "Hello"
    call = qwen.calls()[0]
    a = call["args"]
    for f in ("--approval-mode", "--safe-mode", "--exclude-tools", "--output-format"):
        assert f in a
    assert a[a.index("--approval-mode") + 1] == "plan" and a[a.index("--chat-recording") + 1] == "false"
    assert "--resume" not in a and "--session-id" not in a and call["stdin"] == "question?"
    assert call["has_openai_key"] and not call["has_anthropic_base"]  # its own key kept, Claude's redirect dropped


def test_exclude_list_never_drops_structured_output_or_requested_reads():
    a = QwenAdapter()
    for tools in [("Read",), ("Read", "Grep", "Glob")]:
        ex = a.excluded(tools)
        assert "structured_output" not in ex and "read_file" not in ex
        assert {"write_file", "edit", "run_shell_command", "web_fetch", "tool_call", "tool_search", "agent",
                "skill", "save_memory"} <= set(ex)
    assert {"grep_search", "glob"} <= set(a.excluded(("Read",)))
    assert "grep_search" not in a.excluded(("Read", "Grep"))
    assert "structured_output" not in EXCLUDED


def test_only_read_tools(qwen, monkeypatch):
    evs = run(qwen, "ok", monkeypatch, RunRequest("q", tools=("Read", "Bash")))
    assert evs[-1].kind == "error" and "read-only" in evs[-1].text


def test_session_keeps_its_system_prompt_on_resume(qwen, monkeypatch):
    """qwen forgets --append-system-prompt on --resume (verified): Gloss stores it and passes it again."""
    new = run(qwen, "ok", monkeypatch, RunRequest("q1", system="ROLE", persist=True, model="qwen3-coder-plus"))
    sid = new[-1].session_id
    a = qwen.calls()[0]["args"]
    assert a[a.index("--session-id") + 1] == sid and a[a.index("--append-system-prompt") + 1] == "ROLE"
    assert a[a.index("-m") + 1] == "qwen3-coder-plus" and "--chat-recording" not in a
    again = run(qwen, "ok", monkeypatch, RunRequest("q2", session_id=sid))
    a = qwen.calls()[1]["args"]
    assert again[-1].session_id == sid and a[a.index("--resume") + 1] == sid
    assert a[a.index("--append-system-prompt") + 1] == "ROLE"


def test_structured_output_via_schema_file(qwen, monkeypatch):
    schema = {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}
    evs = run(qwen, "structured", monkeypatch, RunRequest("q", output_schema=schema))
    assert evs[-1].data == {"title": "T", "echo": schema}
    a = qwen.calls()[0]["args"]
    assert a[a.index("--json-schema") + 1].startswith("@")
    assert not list(Path(qwen.calls()[0]["cwd"]).glob(".schema-*"))  # deleted afterwards


def test_course_tools_are_preapproved(qwen, monkeypatch, tmp_path):
    run(qwen, "ok", monkeypatch, RunRequest("q", course_tools=CourseToolSpec(tmp_path / "lib")))
    a = qwen.calls()[0]["args"]
    assert "--mcp-config" in a
    allowed = a[a.index("--allowed-tools") + 1].split(",")
    assert allowed and all(t.startswith("mcp__gloss__") for t in allowed)


def test_images_as_paths_inside_the_folder(qwen, monkeypatch):
    img = qwen.workspace / "page-1.png"
    img.write_bytes(b"png")
    run(qwen, "ok", monkeypatch, RunRequest("look", images=[img]))
    assert str(img.resolve()) in qwen.calls()[0]["stdin"] and "read_file" in qwen.calls()[0]["stdin"]
    outside = run(qwen, "ok", monkeypatch, RunRequest("look", images=[Path("/etc/hosts")]))
    assert outside[-1].kind == "error"


@pytest.mark.parametrize("mode, kind", [
    ("missing", ErrorKind.SESSION_INVALID),
    ("budget", ErrorKind.TIMEOUT),
    ("401", ErrorKind.NOT_LOGGED_IN),
    ("nokey", ErrorKind.NOT_LOGGED_IN),
    ("402", ErrorKind.QUOTA_EXCEEDED),
    ("no_structured", ErrorKind.UNKNOWN),
])
def test_errors(qwen, monkeypatch, mode, kind):
    req = RunRequest("q", session_id="5fe13b06-0000-4000-8000-000000000000") if mode == "missing" else None
    evs = run(qwen, mode, monkeypatch, req)
    assert evs[-1].kind == "error" and evs[-1].error_kind == kind
    if mode == "no_structured":
        assert "structured_output" in evs[-1].text


def test_timeout_kills(qwen, monkeypatch):
    qwen.timeout = 0.5
    assert run(qwen, "hang", monkeypatch)[-1].error_kind == ErrorKind.TIMEOUT


def test_images_capability_follows_the_model(tmp_path, monkeypatch):
    assert QwenAdapter(model="qwen3-vl-plus").caps.supports_images
    assert not QwenAdapter(model="qwen3-coder-plus").caps.supports_images
    assert QwenAdapter().caps.supports_images  # unknown: qwen's default model sees images
    settings = tmp_path / "home" / ".qwen" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"model": {"name": "qwen3-coder-plus"},
                                    "security": {"auth": {"selectedType": "anthropic"}}}))
    a = QwenAdapter()
    assert not a.caps.supports_images
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://dashscope.example/apps/anthropic")
    assert "ANTHROPIC_BASE_URL" in a.env()  # qwen itself uses the anthropic protocol: keep its variables
