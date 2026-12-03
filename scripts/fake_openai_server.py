"""A tiny OpenAI-compatible Chat Completions server for probing CLIs without an API key (scripts/probe_more.py).

It logs every request body (one JSON per line) to --log and answers from a script: --script is a JSON file
with a list of turns; each turn is either {"text": "..."} or {"tool": name, "args": {...}}. The n-th request
gets the n-th turn (the last one repeats). A text turn echoes the last tool result back, cut to 300 chars,
after `{{tool_result}}` in its text, so the caller can see what the tool returned. --status N answers every
request with that HTTP error instead.

    python scripts/fake_openai_server.py --port 8899 --script turns.json --log requests.jsonl
"""

from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def last_tool_result(body: dict) -> str:
    for m in reversed(body.get("messages", [])):
        if m.get("role") == "tool":
            c = m.get("content")
            if isinstance(c, list):
                c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
            return str(c)[:300]
    return ""


def make_handler(turns: list[dict], log_path: str, status: int | None = None):
    state = {"n": 0}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def do_GET(self):
            if self.path.rstrip("/").endswith("/models"):
                return self._json({"object": "list", "data": [{"id": "fake-model", "object": "model"}]})
            self.send_error(404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
            with open(log_path, "a") as f:
                f.write(json.dumps({"path": self.path, "body": body}) + "\n")
            if status:  # an API error, shaped like OpenAI's
                data = json.dumps({"error": {"message": f"fake error {status}", "type": "fake",
                                             "code": "insufficient_quota" if status == 429 else None}}).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            turn = turns[min(state["n"], len(turns) - 1)]
            state["n"] += 1
            if "text" in turn:
                msg = {"role": "assistant", "content": turn["text"].replace("{{tool_result}}", last_tool_result(body))}
            else:
                msg = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": f"call_{state['n']}", "type": "function",
                    "function": {"name": turn["tool"], "arguments": json.dumps(turn["args"])}}]}
            usage = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110,
                     "prompt_tokens_details": {"cached_tokens": 64}}
            if body.get("stream"):
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                base = {"id": "c1", "object": "chat.completion.chunk", "created": int(time.time()), "model": body.get("model")}
                if msg.get("tool_calls"):
                    tc = msg["tool_calls"][0]
                    delta = {"role": "assistant", "tool_calls": [{"index": 0, **tc}]}
                    chunks = [{**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                              {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}]
                else:
                    text = msg["content"]
                    half = len(text) // 2
                    chunks = [{**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": text[:half]}, "finish_reason": None}]},
                              {**base, "choices": [{"index": 0, "delta": {"content": text[half:]}, "finish_reason": None}]},
                              {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
                chunks.append({**base, "choices": [], "usage": usage})
                for c in chunks:
                    self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                return
            self._json({"id": "c1", "object": "chat.completion", "created": int(time.time()), "model": body.get("model"),
                        "choices": [{"index": 0, "message": msg,
                                     "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
                        "usage": usage})

        def _json(self, obj):
            data = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return H


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--script", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--status", type=int, default=None, help="answer every request with this HTTP error")
    a = ap.parse_args()
    turns = json.loads(open(a.script).read())
    ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(turns, a.log, a.status)).serve_forever()


if __name__ == "__main__":
    main()
