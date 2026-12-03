"""Qwen Code (`qwen`) adapter, DESIGN.md §6.3. Flags and behaviour verified against qwen 0.28.0 with
scripts/probe_more.py (a real qwen driven by a local fake model that tries every tool; no API key needed).

Read-only, in three layers (all verified):
1. `--approval-mode plan`. In a non-interactive run anything that would need approval is refused, which
   covers write_file / edit / run_shell_command / web_fetch / skill, and read_file *outside the working
   folder* (the workspace is the cwd; /etc/hosts and a sibling folder were both refused).
2. `--exclude-tools` with every built-in tool except read_file / grep_search / glob (and structured_output,
   which --json-schema needs and must never be excluded). Excluding tool_search / tool_call removes the
   deferred-tool bridge, so the rest must be listed one by one (EXCLUDED, from 0.28.0's ToolNames). A tool a
   newer qwen adds is still behind layer 1.
3. `--safe-mode`: no hooks, extensions, skills, user MCP servers or QWEN.md / AGENTS.md memory. Auth from
   ~/.qwen/settings.json (modelProviders + envKey) still works (verified; `--bare` breaks it).
   `--safe-mode` ignores `--core-tools`, hence the exclude list rather than a whitelist.

Other verified behaviour:
- stream-json like Claude's; the session event is `system/init` (not session_start as the docs say).
- `--append-system-prompt` is NOT kept on `--resume`: it is stored per session and passed again.
- `--session-id <uuid>` names a new session; `--resume <id>` keeps the id. `--chat-recording false` = one-off.
- `--json-schema @file` -> `structured_result` in the result; plain text instead is an error result (exit 1)
  whose message is in `error.message`.
- Unknown session: exit 1, stderr "No saved session found with ID …".
- Images: read_file attaches a PNG as an image part only if qwen thinks the model can see (its own name table).
- Gloss's course tools: `--mcp-config` works under --safe-mode, but plan mode blocks MCP tools unless they are
  pre-approved with `--allowed-tools` (only ours are listed).
- A 429 is retried until the run's time limit.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from pathlib import Path

from ..base import Capabilities, ErrorKind, ProviderError, RunRequest
from ..cli_runner import Prepared
from ..endpoints import image_capable
from .stream_json import StreamJsonParser

BASE_FLAGS = ["--output-format", "stream-json", "--include-partial-messages", "--approval-mode", "plan", "--safe-mode"]
# Gloss's read-only tool names -> qwen's
TOOL_MAP = {"Read": "read_file", "Grep": "grep_search", "Glob": "glob"}
TOOL_BACK = {v: k for k, v in TOOL_MAP.items()}
NEVER_EXCLUDE = {"structured_output"}
# Every built-in tool in qwen 0.28.0 (ToolNames) that isn't one of TOOL_MAP's.
EXCLUDED = [
    "exec", "edit", "write_file", "zoom_image", "run_shell_command", "todo_write", "save_memory", "manage_memory",
    "search_memory", "agent", "skill", "exit_plan_mode", "enter_plan_mode", "web_fetch", "web_search", "image_gen",
    "list_directory", "lsp", "ask_user_question", "cron_create", "cron_list", "cron_delete", "autofix_pr",
    "loop_wakeup", "create_sub_session", "list_agents", "task_stop", "task_create", "task_update", "task_list",
    "team_create", "team_delete", "team_plan_approval", "request_shutdown", "send_message", "monitor",
    "notebook_edit", "tool_call", "tool_search", "read_mcp_resource", "advisor", "enter_worktree", "exit_worktree",
    "workflow", "artifact", "record_artifact", "record_source", "report_findings", "get_goal", "update_goal",
    "propose_goal", "display_image", "omni_downsample_image", "omni_downscale_video", "omni_downsample_audio",
    "omni_extract_keyframes", "omni_extract_audio", "omni_clip_video", "omni_convert_image",
    "omni_transcribe_audio", "omni_clip_image", "omni_clip_audio", "omni_caption_image", "omni_caption_audio",
    "omni_ocr_image", "omni_understand_video_segments", "omni_recall_media_memory",
]
SYSTEM_DIR = ".qwen-system"  # in the working folder: the system prompt of each session, for --resume


def find_qwen() -> str | None:
    return shutil.which("qwen") or shutil.which("qwen.cmd")


def qwen_settings() -> dict:
    """~/.qwen/settings.json, or {} (never printed: it may hold keys)."""
    try:
        return json.loads((Path.home() / ".qwen" / "settings.json").read_text())
    except (OSError, ValueError):
        return {}


def settings_model(settings: dict) -> str | None:
    m = settings.get("model")
    return (m.get("name") if isinstance(m, dict) else m) or None


def auth_configured(settings: dict | None = None) -> bool:
    """Is some auth set up? No `qwen auth status` exists (`qwen auth` was removed), so: the settings choose an
    auth type or list model providers, or one of the environment variables qwen reads is set."""
    s = qwen_settings() if settings is None else settings
    auth = (s.get("security") or {}).get("auth") or {}
    if auth.get("selectedType") or s.get("modelProviders"):
        return True
    return any(os.environ.get(v) for v in ("OPENAI_API_KEY", "DASHSCOPE_API_KEY", "BAILIAN_CODING_PLAN_API_KEY"))


class QwenAdapter(StreamJsonParser):
    name = "qwen"
    caps = Capabilities(supports_output_schema=True, supports_image_flag=False, supports_append_system_prompt=True,
                        streams_text_deltas=True)

    def __init__(self, qwen_bin: str | None = None, model: str | None = None):
        import dataclasses
        self.qwen_bin = qwen_bin
        settings = qwen_settings()
        # The model that will run: Gloss's config, else the one chosen in qwen's settings. Unknown: qwen's default
        # (coder-model) sees images.
        effective = model or settings_model(settings)
        images = image_capable("qwen", effective) if effective else True
        self.caps = dataclasses.replace(self.caps, supports_images=images)
        self._anthropic_auth = self._uses_anthropic(settings)

    @staticmethod
    def _uses_anthropic(settings: dict) -> bool:
        auth = (settings.get("security") or {}).get("auth") or {}
        return auth.get("selectedType") == "anthropic" or "anthropic" in (settings.get("modelProviders") or {})

    def find(self) -> str | None:
        return self.qwen_bin or find_qwen()

    def env(self) -> dict[str, str]:
        """Qwen Code runs on the user's own key, so keys stay. Only Anthropic variables meant for Claude Code are
        dropped, unless qwen itself is set up with the anthropic protocol."""
        env = dict(os.environ)
        if not self._anthropic_auth:
            for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"):
                env.pop(k, None)
        return env

    def runtime_instructions_filename(self) -> str:
        return "QWEN.md"  # not read: --safe-mode skips it; the role goes in --append-system-prompt

    def excluded(self, tools: tuple[str, ...]) -> list[str]:
        unused = [q for g, q in TOOL_MAP.items() if g not in tools]
        return [t for t in EXCLUDED + unused if t not in NEVER_EXCLUDE]

    def build_cmd(self, req: RunRequest, exe: str, session_id: str | None = None, system: str | None = None,
                  schema_file: Path | None = None, mcp_config: Path | None = None) -> list[str]:
        tools = tuple(req.tools)
        if not tools or set(tools) - set(TOOL_MAP):
            raise ProviderError(f"only read-only tools are allowed, got {tools}")
        args = [exe, *BASE_FLAGS, "--exclude-tools", ",".join(self.excluded(tools))]
        if mcp_config is not None:  # course tools (§13.4): pre-approved, or plan mode refuses them
            from ...mcp_server import allowed_tools
            args += ["--mcp-config", str(mcp_config), "--allowed-tools", ",".join(allowed_tools())]
        if req.model:
            args += ["-m", req.model]
        if req.session_id:
            args += ["--resume", req.session_id]
        elif session_id:
            args += ["--session-id", session_id]
        else:
            args += ["--chat-recording", "false"]
        if system:
            args += ["--append-system-prompt", system]
        if schema_file is not None:
            args += ["--json-schema", f"@{schema_file}"]
        return args

    def prepare(self, req: RunRequest, exe: str, cwd: Path) -> Prepared:
        cleanup: list[Path] = []
        sysdir = cwd / SYSTEM_DIR
        session_id, system = None, req.system
        if req.session_id:
            # qwen forgets --append-system-prompt on resume: pass the one the session started with
            f = sysdir / f"{_safe(req.session_id)}.md"
            system = f.read_text() if f.exists() else None
        elif req.persist:
            session_id = str(uuid.uuid4())
            if system:
                sysdir.mkdir(exist_ok=True)
                (sysdir / f"{session_id}.md").write_text(system)
        schema_file = mcp_config = None
        if req.output_schema is not None:
            schema_file = cwd / f".schema-{uuid.uuid4().hex[:8]}.json"
            schema_file.write_text(json.dumps(req.output_schema))
            cleanup.append(schema_file)
        if req.course_tools is not None:
            from ...mcp_server import config
            ct = req.course_tools
            mcp_config = cwd / f".mcp-{uuid.uuid4().hex[:8]}.json"
            mcp_config.write_text(json.dumps(config(ct.library, ct.folder, list(ct.only))))
            cleanup.append(mcp_config)
        cmd = self.build_cmd(req, exe, session_id, system, schema_file, mcp_config)
        return Prepared(cmd, self.stdin(req, cwd), cleanup)

    @staticmethod
    def stdin(req: RunRequest, cwd: Path) -> str:
        """Images as paths for read_file, which can only reach the working folder."""
        if not req.images:
            return req.prompt
        paths = []
        for img in req.images:
            p = Path(img).resolve()
            if not p.is_relative_to(cwd.resolve()):
                raise ProviderError(f"image outside the working folder (read_file cannot reach it): {p}")
            paths.append(str(p))
        return (req.prompt + "\n\n<attached_images>\n"
                + "Use the read_file tool to view each of these images (absolute paths) before answering:\n"
                + "\n".join(paths) + "\n</attached_images>")

    # --- parsing (stream_json.py) ---

    def tool_name(self, name: str) -> str | None:
        if name in TOOL_BACK:
            return TOOL_BACK[name]  # shown like Claude's Read / Grep / Glob
        return name if name.startswith("mcp__gloss__") else None

    def error_text(self, obj: dict) -> tuple[str, str]:
        err = obj.get("error") or {}
        text = (err.get("message") if isinstance(err, dict) else str(err)) or obj.get("result") or "unknown error"
        return text, text

    def structured(self, obj: dict):
        return obj.get("structured_result")

    def classify_error(self, text: str, returncode: int | None, req: RunRequest | None,
                       status: int | None = None) -> ErrorKind:
        if "No saved session found" in text:
            return ErrorKind.SESSION_INVALID
        if returncode == 55 or "wall-clock budget" in text:
            return ErrorKind.TIMEOUT
        if status in (401, 403) or re.search(r"API Error: 40[13]\b|Missing API key|No auth type|invalid api key|"
                                             r"unauthori[sz]ed|authentication", text, re.I):
            return ErrorKind.NOT_LOGGED_IN
        if status in (402, 429) or re.search(r"API Error: 4(02|29)\b|quota|insufficient|balance|rate limit|"
                                             r"usage limit", text, re.I):
            return ErrorKind.QUOTA_EXCEEDED
        return ErrorKind.UNKNOWN


def _safe(sid: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", sid)
