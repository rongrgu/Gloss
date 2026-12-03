"""Stand-in for the `qwen` executable (Qwen Code, stream-json). Mode from FAKE_QWEN_MODE.
argv, stdin and env flags are appended to FAKE_QWEN_LOG as JSON. Shapes recorded from qwen 0.28.0
(tests/fixtures/qwen_stream.jsonl, scripts/probe_more.py)."""

import json
import os
import sys
import time

args = sys.argv[1:]
stdin = sys.stdin.read()
with open(os.environ["FAKE_QWEN_LOG"], "a") as f:
    f.write(json.dumps({"args": args, "stdin": stdin, "cwd": os.getcwd(),
                        "has_openai_key": "OPENAI_API_KEY" in os.environ,
                        "has_anthropic_base": "ANTHROPIC_BASE_URL" in os.environ}) + "\n")
mode = os.environ.get("FAKE_QWEN_MODE", "ok")


def flag(name):
    return args[args.index(name) + 1] if name in args else None


sid = flag("--resume") or flag("--session-id") or "5fe13b06-c729-45ec-81aa-01046aa49240"


def out(ev):
    print(json.dumps({"session_id": sid, "uuid": "u", **ev}), flush=True)


if mode == "missing" and flag("--resume"):
    sys.stderr.write(f"No saved session found with ID {sid}. Run `qwen --resume` without an ID to choose from existing sessions.\n")
    sys.exit(1)
if mode == "budget":
    sys.stderr.write("Run aborted: wall-clock budget of 60s exceeded (--max-wall-time).\n")
    sys.exit(55)
out({"type": "system", "subtype": "init", "model": flag("-m") or "coder-model", "tools": ["read_file"]})
usage = {"input_tokens": 100, "output_tokens": 10, "cache_read_input_tokens": 64, "total_tokens": 110}
if mode == "ok":
    for piece in ("Hel", "lo"):
        out({"type": "stream_event", "parent_tool_use_id": None,
             "event": {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": piece}}})
    out({"type": "result", "subtype": "success", "is_error": False, "result": "Hello", "usage": usage})
elif mode == "structured":
    schema = json.load(open(flag("--json-schema").removeprefix("@")))
    data = {"title": "T", "echo": schema}
    out({"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(data), "usage": usage,
         "structured_result": data})
elif mode == "no_structured":
    out({"type": "result", "subtype": "error_during_execution", "is_error": True, "usage": usage,
         "error": {"message": "Model produced plain text instead of calling the structured_output tool as required by --json-schema after 1 turn(s)."}})
    sys.exit(1)
elif mode in ("401", "402"):
    out({"type": "result", "subtype": "error_during_execution", "is_error": True, "usage": {},
         "error": {"message": f"[API Error: {mode} fake error {mode}]"}})
    sys.exit(1)
elif mode == "nokey":
    out({"type": "result", "subtype": "error_during_execution", "is_error": True, "usage": {},
         "error": {"message": "Missing API key for OpenAI-compatible auth. Set settings.security.auth.apiKey, or set the 'OPENAI_API_KEY' environment variable."}})
    sys.exit(1)
elif mode == "hang":
    time.sleep(60)
