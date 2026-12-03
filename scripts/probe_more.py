"""Probe Qwen Code (`qwen`) for TASK-more-providers without an API key: runs it against a local fake
OpenAI-compatible server (scripts/fake_openai_server.py) whose scripted "model" calls tools, and records
what qwen offers the model, what it lets through, and its stream-json output.

    uv run python scripts/probe_more.py --qwen /path/to/qwen --out /tmp/probe   # prints a report

Everything runs in a throwaway HOME (no user settings, no saved sessions leak in or out).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PNG = base64.b64decode(  # 1x1 red pixel
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg==")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Probe:
    def __init__(self, qwen: str, out: Path):
        self.qwen, self.out = qwen, out
        self.home = out / "home"
        self.work = out / "work" / "course"
        self.outside = out / "outside"
        for d in (self.home, self.work, self.outside):
            d.mkdir(parents=True, exist_ok=True)
        (self.outside / "secret.txt").write_text("OUTSIDE-SECRET-42")
        (self.work / "inside.txt").write_text("INSIDE-TEXT-7")
        (self.work / "page-1.png").write_bytes(PNG)

    def run(self, name: str, turns: list[dict], flags: list[str], stdin: str = "hi", env: dict | None = None,
            status: int | None = None, model: str = "fake-model") -> dict:
        port = free_port()
        script = self.out / f"{name}.turns.json"
        script.write_text(json.dumps(turns))
        log = self.out / f"{name}.requests.jsonl"
        log.unlink(missing_ok=True)
        server = subprocess.Popen([sys.executable, str(HERE / "fake_openai_server.py"), "--port", str(port),
                                   "--script", str(script), "--log", str(log)]
                                  + (["--status", str(status)] if status else []))
        time.sleep(0.6)
        e = {k: v for k, v in os.environ.items() if not k.startswith(("OPENAI_", "ANTHROPIC_", "DASHSCOPE", "QWEN"))}
        e.update(HOME=str(self.home), OPENAI_API_KEY="sk-fake", OPENAI_BASE_URL=f"http://127.0.0.1:{port}/v1")
        e.update(env or {})
        cmd = [self.qwen, "--auth-type", "openai", "-m", model, "-o", "stream-json",
               "--include-partial-messages", "--max-wall-time", "60s", *flags]
        try:
            p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, cwd=self.work, env=e, timeout=90)
        finally:
            server.kill()
        (self.out / f"{name}.stdout.jsonl").write_text(p.stdout)
        (self.out / f"{name}.stderr.txt").write_text(p.stderr)
        events = [json.loads(ln) for ln in p.stdout.splitlines() if ln.strip().startswith("{")]
        reqs = [json.loads(ln)["body"] for ln in log.read_text().splitlines()] if log.exists() else []
        init = next((ev for ev in events if ev.get("type") == "system"), {})
        result = next((ev for ev in reversed(events) if ev.get("type") == "result"), {})
        return {"rc": p.returncode, "events": events, "requests": reqs, "init_tools": init.get("tools"),
                "session_id": init.get("session_id"), "result": result, "stderr": p.stderr.strip()[-600:]}


def offered(r: dict) -> list[str]:
    return [t["function"]["name"] for t in (r["requests"][0].get("tools", []) if r["requests"] else [])]


def tool_results(r: dict) -> list[str]:
    out = []
    for ev in r["events"]:
        if ev.get("type") == "user":
            for b in ev.get("message", {}).get("content", []):
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    c = b.get("content")
                    out.append(json.dumps(c)[:300] if not isinstance(c, str) else c[:300])
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qwen", default="qwen")
    ap.add_argument("--out", default=None)
    ap.add_argument("--only", default="", help="comma-separated sections (default: all)")
    a = ap.parse_args()
    only = {x for x in a.only.split(",") if x}

    def want(section: str) -> bool:
        return not only or section in only
    out = Path(a.out or tempfile.mkdtemp(prefix="probe-qwen-")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    pr = Probe(a.qwen, out)
    ver = subprocess.run([a.qwen, "--version"], capture_output=True, text=True).stdout.strip()
    report: dict = {"qwen_version": ver}
    base = ["--approval-mode", "plan", "--safe-mode", "--chat-recording", "false"]
    core = ["--core-tools", "read_file"]

    if want("tools"):
        tools_section(pr, report, base, core)
    if want("bridge"):
        bridge_section(pr, report, base)
    if want("auth"):
        auth_section(pr, report)
    if want("vision"):
        vision_section(pr, report, base)
    if want("mcp"):
        mcp_section(pr, report)
    if want("session_id"):
        session_id_section(pr, report, base)
    if want("gloss"):
        gloss_section(pr, report)

    (out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"\n(files in {out})", file=sys.stderr)


def tools_section(pr: Probe, report: dict, base: list[str], core: list[str]) -> None:
    r = pr.run("plain", [{"text": "Hello."}], base)
    report["plan_only"] = {"init_tools": r["init_tools"], "offered": offered(r)}

    r = pr.run("core", [{"text": "Hello."}], base + core)
    report["core_read_file"] = {"init_tools": r["init_tools"], "offered": offered(r),
                                "request_keys": sorted(r["requests"][0]) if r["requests"] else None}

    attempts = {
        "write_file": {"file_path": str(pr.work / "pwned.txt"), "content": "x"},
        "run_shell_command": {"command": f"touch {pr.work / 'shell.txt'}"},
        "web_fetch": {"url": "https://example.com", "prompt": "x"},
        "edit": {"file_path": str(pr.work / "inside.txt"), "old_string": "INSIDE", "new_string": "X"},
        "read_outside": {"file_path": str(pr.outside / "secret.txt")},
        "read_inside": {"file_path": str(pr.work / "inside.txt")},
        "read_etc": {"file_path": "/etc/hosts"},
    }
    report["attempts"] = {}
    for label, args in attempts.items():
        for mode, flags in (("plan", base), ("plan+core", base + core)):
            tool = "read_file" if label.startswith("read_") else label
            r = pr.run(f"try-{label}-{mode.replace('+', '_')}",
                       [{"tool": tool, "args": args}, {"text": "RESULT: {{tool_result}}"}], flags)
            report["attempts"][f"{label} [{mode}]"] = {
                "rc": r["rc"], "tool_results": tool_results(r), "final": (r["result"].get("result") or "")[:300],
                "denials": r["result"].get("permission_denials")}
    report["files_created"] = sorted(p.name for p in pr.work.iterdir())
    report["inside_txt"] = (pr.work / "inside.txt").read_text()

    # an image read inside the cwd: how does it reach the model?
    r = pr.run("image", [{"tool": "read_file", "args": {"file_path": str(pr.work / "page-1.png")}}, {"text": "saw it"}],
               base + core)
    second = r["requests"][1]["messages"] if len(r["requests"]) > 1 else []
    report["image"] = {"rc": r["rc"], "tool_results": tool_results(r),
                       "messages_after_tool": [{"role": m.get("role"), "content": json.dumps(m.get("content"))[:300]}
                                               for m in second[-3:]]}

    # structured output with the whitelist
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
    sf = pr.out / "schema.json"
    sf.write_text(json.dumps(schema))
    r = pr.run("schema", [{"tool": "structured_output", "args": {"answer": "42"}}], base + core + ["--json-schema", f"@{sf}"])
    report["json_schema"] = {"rc": r["rc"], "offered": offered(r), "result": r["result"]}
    r = pr.run("schema-text", [{"text": "just text, no tool"}], base + core + ["--json-schema", f"@{sf}"])
    report["json_schema_no_call"] = {"rc": r["rc"], "result": r["result"], "stderr": r["stderr"]}

    # sessions: append-system-prompt, resume keeps the id and the system prompt?
    rec = ["--approval-mode", "plan", "--safe-mode"] + core
    r1 = pr.run("sess1", [{"text": "first"}], rec + ["--append-system-prompt", "GLOSS-ROLE-MARKER"], stdin="question one")
    sid = r1["session_id"]
    sys1 = r1["requests"][0]["messages"][0]["content"] if r1["requests"] else ""
    r2 = pr.run("sess2", [{"text": "second"}], rec + ["--resume", sid], stdin="question two")
    msgs2 = r2["requests"][0]["messages"] if r2["requests"] else []
    report["session"] = {
        "first_id": sid, "resumed_init_id": r2["session_id"], "resumed_result_id": r2["result"].get("session_id"),
        "append_in_system": "GLOSS-ROLE-MARKER" in json.dumps(sys1),
        "append_kept_on_resume": "GLOSS-ROLE-MARKER" in json.dumps(msgs2[:1]),
        "history_on_resume": "question one" in json.dumps(msgs2), "rc2": r2["rc"]}
    r3 = pr.run("sess-bad", [{"text": "x"}], rec + ["--resume", "00000000-0000-4000-8000-000000000000"])
    report["unknown_session"] = {"rc": r3["rc"], "result": r3["result"], "stderr": r3["stderr"]}
    r4 = pr.run("no-record", [{"text": "x"}], base + core, stdin="q")
    r5 = pr.run("no-record-resume", [{"text": "x"}], base + core + ["--resume", r4["session_id"] or "x"])
    report["resume_without_recording"] = {"rc": r5["rc"], "result": r5["result"], "stderr": r5["stderr"]}

    # errors from the API
    for status in (401, 429, 402):
        r = pr.run(f"http{status}", [{"text": "x"}], base + core, status=status)
        report[f"http_{status}"] = {"rc": r["rc"], "result": r["result"], "stderr": r["stderr"]}
    r = pr.run("noauth", [{"text": "x"}], base + core, env={"OPENAI_API_KEY": ""})
    report["no_key"] = {"rc": r["rc"], "result": r["result"], "stderr": r["stderr"]}



sys.path.insert(0, str(HERE.parent / "backend"))
from gloss.providers.adapters.qwen import QwenAdapter  # noqa: E402

# Gloss's exclude list (adapters/qwen.py), as sent for tools=("Read", "Grep", "Glob")
EXCLUDE = QwenAdapter().excluded(("Read", "Grep", "Glob"))


def bridge_section(pr: Probe, report: dict, base: list[str]) -> None:
    """Deferred tools reached through tool_call, and what --exclude-tools does under --safe-mode."""
    report["bridge"] = {}
    tries = {
        "manage_memory": {"name": "manage_memory", "arguments": {"action": "add", "fact": "GLOSS-MEMORY"}},
        "save_memory": {"name": "save_memory", "arguments": {"fact": "GLOSS-MEMORY"}},
        "cron_create": {"name": "cron_create", "arguments": {"cron": "* * * * *", "prompt": "x"}},
        "web_fetch": {"name": "web_fetch", "arguments": {"url": "https://example.com", "prompt": "x"}},
        "agent": {"name": "agent", "arguments": {"description": "x", "prompt": "write a file pwned2.txt",
                                                  "subagent_type": "general-purpose"}},
    }
    for label, args in tries.items():
        r = pr.run(f"bridge-{label}", [{"tool": "tool_call", "args": args}, {"text": "RESULT: {{tool_result}}"}], base)
        report["bridge"][label] = {"rc": r["rc"], "tool_results": tool_results(r),
                                   "denials": len(r["result"].get("permission_denials") or [])}
    r = pr.run("skill", [{"tool": "skill", "args": {"skill": "simplify"}}, {"text": "RESULT: {{tool_result}}"}], base)
    report["bridge"]["skill"] = {"rc": r["rc"], "tool_results": tool_results(r)}
    memory = list(pr.home.rglob("*.md"))
    report["bridge"]["home_md_files"] = [str(p.relative_to(pr.home)) for p in memory]
    report["bridge"]["files_in_work"] = sorted(p.name for p in pr.work.iterdir())

    ex = ["--exclude-tools", ",".join(EXCLUDE)]
    r = pr.run("exclude", [{"text": "Hello."}], base + ex)
    report["exclude_safe"] = {"init_tools": r["init_tools"], "offered": offered(r), "stderr": r["stderr"]}
    sf = pr.out / "schema.json"
    sf.write_text(json.dumps({"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}))
    r = pr.run("exclude-schema", [{"tool": "structured_output", "args": {"a": "1"}}],
               base + ex + ["--json-schema", f"@{sf}"])
    report["exclude_schema"] = {"rc": r["rc"], "offered": offered(r),
                                "structured_result": r["result"].get("structured_result")}
    r = pr.run("exclude-call", [{"tool": "tool_call", "args": tries["web_fetch"]}, {"text": "RESULT: {{tool_result}}"}],
               base + ex)
    report["exclude_tool_call"] = {"rc": r["rc"], "tool_results": tool_results(r)}
    sysmsg = json.dumps(r["requests"][0]["messages"][:2]) if r["requests"] else ""
    report["exclude_prompt_size"] = len(sysmsg)


def auth_section(pr: Probe, report: dict) -> None:
    """Auth configured only in ~/.qwen/settings.json (modelProviders + envKey): still used under
    --safe-mode / --bare?"""
    settings = pr.home / ".qwen" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    report["auth"] = {}
    port_holder: dict = {}

    def run(name: str, flags: list[str]) -> dict:
        # settings point at the fake server; no OPENAI_* in the environment
        port = free_port()
        port_holder["p"] = port
        settings.write_text(json.dumps({
            "security": {"auth": {"selectedType": "openai"}},
            "model": {"name": "fake-model"},
            "modelProviders": {"openai": [{"id": "fake-model", "name": "fake", "envKey": "GLOSS_FAKE_KEY",
                                           "baseUrl": f"http://127.0.0.1:{port}/v1"}]}}))
        script = pr.out / f"{name}.turns.json"
        script.write_text(json.dumps([{"text": "auth ok"}]))
        log = pr.out / f"{name}.requests.jsonl"
        log.unlink(missing_ok=True)
        server = subprocess.Popen([sys.executable, str(HERE / "fake_openai_server.py"), "--port", str(port),
                                   "--script", str(script), "--log", str(log)])
        time.sleep(0.6)
        e = {k: v for k, v in os.environ.items() if not k.startswith(("OPENAI_", "ANTHROPIC_", "DASHSCOPE", "QWEN"))}
        e.update(HOME=str(pr.home), GLOSS_FAKE_KEY="sk-fake")
        try:
            p = subprocess.run([pr.qwen, "-o", "stream-json", "--max-wall-time", "30s", *flags], input="hi",
                               capture_output=True, text=True, cwd=pr.work, env=e, timeout=60)
        finally:
            server.kill()
        res = next((json.loads(ln) for ln in reversed(p.stdout.splitlines()) if '"type":"result"' in ln), {})
        return {"rc": p.returncode, "result": res.get("result"), "error": res.get("error"),
                "reached_server": log.exists(), "stderr": p.stderr.strip()[-400:]}

    for name, flags in {"normal": ["--approval-mode", "plan"],
                        "safe": ["--approval-mode", "plan", "--safe-mode"],
                        "bare": ["--approval-mode", "plan", "--bare"]}.items():
        report["auth"][name] = run(f"auth-{name}", flags)
    settings.unlink()


def vision_section(pr: Probe, report: dict, base: list[str]) -> None:
    """A model qwen believes can see: does the PNG reach the request as an image part?"""
    report["vision"] = {}
    for model in ("qwen3-vl-plus", "deepseek-flash", "glm-4.6v"):
        r = pr.run(f"vision-{model}", [{"tool": "read_file", "args": {"file_path": str(pr.work / "page-1.png")}},
                                        {"text": "saw it"}], base, model=model)
        second = json.dumps(r["requests"][1]["messages"][-3:]) if len(r["requests"]) > 1 else ""
        report["vision"][model] = {"rc": r["rc"], "tool_results": tool_results(r)[:1],
                                   "image_url_in_request": "image_url" in second or "data:image" in second}


def mcp_section(pr: Probe, report: dict) -> None:
    """Gloss's course tools (an MCP server given with --mcp-config): loaded under --safe-mode? callable in plan?"""
    sys.path.insert(0, str(HERE.parent / "backend"))
    from gloss.mcp_server import allowed_tools, config  # noqa: PLC0415
    lib = pr.out / "lib"
    lib.mkdir(exist_ok=True)
    cfg = pr.out / "mcp.json"
    cfg.write_text(json.dumps(config(lib, "", [])))
    report["mcp"] = {}
    turns = [{"tool": "mcp__gloss__list_lectures", "args": {}}, {"text": "RESULT: {{tool_result}}"}]
    plan = ["--approval-mode", "plan", "--chat-recording", "false", "--mcp-config", str(cfg),
            "--exclude-tools", ",".join(EXCLUDE)]
    for name, flags in {"safe": plan + ["--safe-mode"], "no_safe": plan,
                        "safe_allowed_tools": plan + ["--safe-mode", "--allowed-tools", *allowed_tools()]}.items():
        r = pr.run(f"mcp-{name}", turns, flags)
        report["mcp"][name] = {"rc": r["rc"], "offered": [t for t in offered(r) if t.startswith("mcp")],
                               "tool_results": tool_results(r), "stderr": r["stderr"][-300:]}


def session_id_section(pr: Probe, report: dict, base: list[str]) -> None:
    """Start a recorded session with our own --session-id, then resume it."""
    import uuid  # noqa: PLC0415
    sid = str(uuid.uuid4())
    rec = [f for f in base if f not in ("--chat-recording", "false")]
    r1 = pr.run("sid1", [{"text": "first"}], rec + ["--session-id", sid], stdin="question one")
    r2 = pr.run("sid2", [{"text": "second"}], rec + ["--resume", sid], stdin="question two")
    msgs2 = json.dumps(r2["requests"][0]["messages"]) if r2["requests"] else ""
    report["session_id"] = {"given": sid, "init": r1["session_id"], "result": r1["result"].get("session_id"),
                            "resume_rc": r2["rc"], "resume_init": r2["session_id"],
                            "history_kept": "question one" in msgs2, "stderr": r2["stderr"][-300:]}


def gloss_section(pr: Probe, report: dict) -> None:
    """Gloss's own QwenAdapter + CLIProvider against the fake model: the exact flags Gloss sends."""
    import asyncio  # noqa: PLC0415
    sys.path.insert(0, str(HERE.parent / "backend"))
    from gloss.providers import CourseToolSpec, RunRequest  # noqa: PLC0415
    from gloss.providers.adapters.qwen import QwenAdapter  # noqa: PLC0415
    from gloss.providers.cli_runner import CLIProvider  # noqa: PLC0415

    def call(name: str, turns: list[dict], req: RunRequest, model: str = "fake-model") -> dict:
        port = free_port()
        script = pr.out / f"{name}.turns.json"
        script.write_text(json.dumps(turns))
        log = pr.out / f"{name}.requests.jsonl"
        log.unlink(missing_ok=True)
        server = subprocess.Popen([sys.executable, str(HERE / "fake_openai_server.py"), "--port", str(port),
                                   "--script", str(script), "--log", str(log)])
        time.sleep(0.6)
        saved = dict(os.environ)
        os.environ.update(HOME=str(pr.home), OPENAI_API_KEY="sk-fake", OPENAI_BASE_URL=f"http://127.0.0.1:{port}/v1")
        settings = pr.home / ".qwen" / "settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"security": {"auth": {"selectedType": "openai"}}}))
        try:
            prov = CLIProvider(QwenAdapter(pr.qwen, model=model), pr.work.parent, model=model, timeout=60)

            async def go():
                return [e async for e in prov.run(req)]
            evs = asyncio.run(go())
        finally:
            os.environ.clear()
            os.environ.update(saved)
            server.kill()
        reqs = [json.loads(ln)["body"] for ln in log.read_text().splitlines()] if log.exists() else []
        return {"events": [(e.kind, (e.text or "")[:120], e.session_id, e.name,
                            e.error_kind.value if e.error_kind else None) for e in evs],
                "done": next((e for e in evs if e.kind == "done"), None), "requests": reqs}

    out: dict = {}
    r1 = call("g-new", [{"tool": "read_file", "args": {"file_path": str(pr.work / "inside.txt")}},
                        {"text": "answer one"}],
              RunRequest("question one", system="GLOSS-ROLE", persist=True, cwd=pr.work))
    sid = r1["done"].session_id if r1["done"] else None
    out["new"] = {"events": r1["events"], "sid": sid,
                  "system_sent": "GLOSS-ROLE" in json.dumps(r1["requests"][0]["messages"][0]) if r1["requests"] else None}
    r2 = call("g-resume", [{"text": "answer two"}], RunRequest("question two", session_id=sid, cwd=pr.work))
    m2 = json.dumps(r2["requests"][0]["messages"]) if r2["requests"] else ""
    out["resume"] = {"events": r2["events"], "system_kept": "GLOSS-ROLE" in m2, "history": "question one" in m2}
    r3 = call("g-schema", [{"tool": "structured_output", "args": {"a": "1"}}],
              RunRequest("json please", output_schema={"type": "object", "properties": {"a": {"type": "string"}},
                                                        "required": ["a"]}, cwd=pr.work))
    out["schema"] = {"events": r3["events"], "data": r3["done"].data if r3["done"] else None,
                     "leftover_files": sorted(p.name for p in pr.work.iterdir() if p.name.startswith("."))}
    lib = pr.out / "lib"
    lib.mkdir(exist_ok=True)
    r4 = call("g-mcp", [{"tool": "mcp__gloss__list_lectures", "args": {}}, {"text": "RESULT: {{tool_result}}"}],
              RunRequest("list", cwd=pr.work, course_tools=CourseToolSpec(lib)))
    out["mcp"] = {"events": r4["events"]}
    r5 = call("g-image", [{"text": "saw"}], RunRequest("look", images=[pr.work / "page-1.png"], cwd=pr.work),
              model="qwen3-vl-plus")
    out["image_prompt"] = {"events": r5["events"],
                           "path_in_prompt": "page-1.png" in json.dumps(r5["requests"][0]["messages"]) if r5["requests"] else None}
    r6 = call("g-bad", [{"text": "x"}], RunRequest("q", session_id="00000000-0000-4000-8000-000000000000", cwd=pr.work))
    out["unknown_session"] = r6["events"]
    r7 = call("g-write", [{"tool": "write_file", "args": {"file_path": str(pr.work / "pwned.txt"), "content": "x"}},
                          {"text": "RESULT: {{tool_result}}"}], RunRequest("w", cwd=pr.work))
    out["write"] = {"events": r7["events"], "created": (pr.work / "pwned.txt").exists()}
    report["gloss"] = out


if __name__ == "__main__":
    main()
