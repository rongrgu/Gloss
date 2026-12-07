"""Environment check (DESIGN.md §10). Run with `gloss doctor` (or scripts/doctor.py)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .convert import find_soffice
from .config import Config, config_path
from .providers.adapters.codex import find_codex
from .providers.claude_cli import clean_env, find_claude
from .providers.endpoints import endpoint_name
from .providers.factory import provider_name

STATIC_DIR = Path(__file__).parent / "static"
PROMPTS = ["build-tree", "explain-slide", "qa-system", "qa-opening", "qa-rebuild", "align-transcript", "qa-retrieval"]


@dataclass
class Check:
    status: str  # ok | warn | fail
    name: str
    detail: str


def auth_status(claude: str) -> dict | None:
    """`claude auth status --json` with ANTHROPIC_API_KEY removed, as Gloss will call it. None if it can't be read."""
    try:
        p = subprocess.run([claude, "auth", "status", "--json"], capture_output=True, text=True,
                           env=clean_env(), timeout=20)
        return json.loads(p.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None


def codex_logged_in(codex: str) -> bool | None:
    """`codex login status` exits 0 when logged in (docs; not checked against a real codex). None if it can't run."""
    try:
        return subprocess.run([codex, "login", "status"], capture_output=True, text=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None


def live_test(claude: str, cfg: Config) -> Check:
    """Send a tiny prompt the way Gloss does (uses a little quota)."""
    args = [claude, "-p", "--restricted", "--tools", "Read", "--allowedTools", "Read", "--permission-prompts", "none",
            "--no-session-persistence", "--output-format", "json", "--model", cfg.model]
    try:
        p = subprocess.run(args, input="Reply with exactly: ok", capture_output=True, text=True, env=clean_env(),
                           cwd=cfg.workspace if cfg.workspace.exists() else None, timeout=120)
        out = json.loads(p.stdout)
    except subprocess.TimeoutExpired:
        return Check("fail", "test prompt", "claude did not answer within 120s")
    except (OSError, json.JSONDecodeError):
        return Check("fail", "test prompt", f"unexpected output: {(p.stderr or p.stdout).strip()[:200]}")
    if out.get("is_error"):
        return Check("fail", "test prompt", str(out.get("result"))[:200])
    return Check("ok", "test prompt", f"model {cfg.model} answered {str(out.get('result')).strip()[:40]!r}")


def provider_live_test(cfg: Config) -> Check:
    """One tiny request through Gloss's own provider code (any provider). Uses a little quota or money."""
    import asyncio

    from .providers import ErrorKind, ProviderError, RunRequest
    from .providers.factory import make_provider

    hints = {ErrorKind.NOT_INSTALLED: "not installed", ErrorKind.NOT_LOGGED_IN: "not logged in / key rejected",
             ErrorKind.QUOTA_EXCEEDED: "usage limit or credit exhausted"}
    try:
        p = make_provider(cfg)

        async def go():
            return [e async for e in p.run(RunRequest("Reply with exactly: ok", cwd=cfg.workspace))]
        evs = asyncio.run(go())
    except ProviderError as e:
        return Check("fail", "test prompt", str(e))
    last = evs[-1] if evs else None
    if last is None or last.kind != "done":
        kind = last.error_kind if last is not None else None
        return Check("fail", "test prompt", f"{hints.get(kind, 'failed')}: {(last.text if last else 'no output')[:200]}")
    return Check("ok", "test prompt", f"{p.name} answered {last.text.strip()[:40]!r}")


def sdk_check(module: str, extra: str) -> Check:
    try:
        mod = __import__(module)
        return Check("ok", f"{module} SDK", f"installed ({getattr(mod, '__version__', '?')})")
    except ImportError:
        return Check("fail", f"{module} SDK", f"missing: pip install 'glossr[{extra}]' (or uv sync --extra {extra})")


def key_check(var: str, provider: str) -> Check:
    # only whether it is set: the key itself is never printed
    return (Check("ok", "API key", f"{var} is set; calls are billed to it") if os.environ.get(var)
            else Check("fail", "API key", f'provider = "{provider}" needs {var}'))


def api_checks() -> list[Check]:
    return [sdk_check("anthropic", "anthropic"), key_check("ANTHROPIC_API_KEY", "anthropic_api")]


def codex_checks(cfg: Config, live: bool) -> list[Check]:
    """Codex CLI (DESIGN.md §6). Not verified against a real codex: `codex login status` output may differ."""
    codex = cfg.codex_bin or find_codex()
    if not codex:
        return [Check("fail", "codex", "not found on PATH. Install the Codex CLI and run `codex login`.")]
    try:
        ver = subprocess.run([codex, "--version"], capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError) as e:
        ver = f"(could not run: {e})"
    checks = [Check("ok", "codex", f"{codex}  {ver}")]
    try:
        st = subprocess.run([codex, "login", "status"], capture_output=True, text=True, timeout=20)
        first = (st.stdout or st.stderr).strip().splitlines()[:1]
        checks.append(Check("ok", "login", first[0] if first else "logged in") if st.returncode == 0
                      else Check("fail", "login", "not logged in. Run `codex login`."))
    except (OSError, subprocess.SubprocessError):
        checks.append(Check("warn", "login", "could not run `codex login status`; try `gloss doctor --live`"))
    if cfg.codex_auth != "api_key":
        for var in ("OPENAI_API_KEY", "CODEX_API_KEY"):
            if os.environ.get(var):
                checks.append(Check("warn", var, "is set in your shell. Gloss removes it when calling codex so your "
                                                 "Codex login is used (set [llm] codex_auth = \"api_key\" to bill the key)."))
    if live:
        checks.append(provider_live_test(cfg))
    return checks


def qwen_checks(cfg: Config, live: bool) -> list[Check]:
    """Qwen Code (DESIGN.md §6.3). There is no `qwen auth status`; `--live` sends a tiny request instead."""
    from .providers.adapters.qwen import QwenAdapter, auth_configured, find_qwen, qwen_settings, settings_model
    qwen = cfg.qwen_bin or find_qwen()
    if not qwen:
        return [Check("fail", "qwen", "not found on PATH. Install Qwen Code (npm install -g @qwen-code/qwen-code) "
                                      "and set up a model provider / API key in ~/.qwen/settings.json.")]
    try:
        ver = subprocess.run([qwen, "--version"], capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError) as e:
        ver = f"(could not run: {e})"
    checks = [Check("ok", "qwen", f"{qwen}  {ver}")]
    settings = qwen_settings()
    checks.append(Check("ok", "auth", "configured (~/.qwen/settings.json or environment); calls are billed to that key")
                  if auth_configured(settings) else
                  Check("fail", "auth", "no model provider or API key set up for Qwen Code (Qwen OAuth's free tier "
                                        "ended 2026-04-15). Configure ~/.qwen/settings.json, then `gloss doctor --live`."))
    model = (cfg.model if cfg.model.lower() not in ("haiku", "sonnet", "opus", "fable") else None) or settings_model(settings)
    sees = QwenAdapter(cfg.qwen_bin).caps.supports_images if cfg.images is None else cfg.images
    checks.append(Check("ok" if sees else "warn", "images",
                        f"model {model or '(qwen default)'} " + ("can see slide images" if sees else
                        "can't see images: Gloss sends the slides' extracted text only (formulas and figures drawn "
                        "as images are lost). Set [llm] images = true if it can.")))
    checks.append(Check("ok", "read-only", "plan mode + excluded tools + safe mode: no writes, no shell, no web, "
                                           "no reading outside the course folder (verified on qwen 0.28.0)"))
    if live:
        checks.append(provider_live_test(cfg))
    return checks


def endpoint_checks(cfg: Config, name: str, live: bool) -> list[Check]:
    """DeepSeek / Qwen / GLM APIs and other compatible endpoints (DESIGN.md §6.3)."""
    from .providers.endpoints import endpoint_name, image_capable, resolve
    try:
        ep = resolve(endpoint_name(name) or "", cfg.endpoints)
    except ValueError as e:
        return [Check("fail", "endpoint", str(e))]
    checks = [sdk_check("openai" if ep.protocol != "anthropic" else "anthropic",
                        "openai" if ep.protocol != "anthropic" else "api")]
    missing = ep.missing()
    checks.append(Check("fail", "endpoint", f"[llm.endpoints.{ep.name}] needs {', '.join(missing)} in config.toml")
                  if missing else Check("ok", "endpoint", f"{ep.protocol} at {ep.base_url}"))
    checks.append(key_check(ep.key_env, name) if ep.key_env else Check("fail", "API key", "no key_env set"))
    model = (cfg.model if cfg.model.lower() not in ("haiku", "sonnet", "opus", "fable") else None) or ep.model
    sees = cfg.images if cfg.images is not None else (
        ep.supports_images if ep.supports_images is not None else image_capable(ep.name, model))
    checks.append(Check("ok" if sees else "warn", "images", f"model {model or '(not set)'} " + (
        "can see slide images" if sees else "can't see images: Gloss sends the slides' extracted text only")))
    checks.append(Check("ok", "structured output", "enforced by the endpoint" if ep.structured_output else
                        "asked for in the prompt and checked by Gloss (not enforced by this endpoint)"))
    if live and not missing:
        checks.append(provider_live_test(cfg))
    return checks


def cli_checks(cfg: Config, live: bool) -> list[Check]:
    claude = cfg.claude_bin or find_claude()
    if not claude:
        return [Check("fail", "claude", "not found on PATH. Install Claude Code (https://claude.com/claude-code) "
                                        "and run `claude` once to log in.")]
    try:
        ver = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError) as e:
        ver = f"(could not run: {e})"
    checks = [Check("ok", "claude", f"{claude}  {ver}")]
    st = auth_status(claude)
    if st is None:
        checks.append(Check("warn", "login", "could not read `claude auth status`; try `gloss doctor --live`"))
    elif not st.get("loggedIn"):
        checks.append(Check("fail", "login", "not logged in. Run `claude` and use /login (or `claude auth login`)."))
    elif st.get("authMethod") != "claude.ai":
        checks.append(Check("warn", "login", f"logged in via {st.get('authMethod')}, not a Claude subscription; "
                                             "calls will be billed to that account"))
    else:
        sub = st.get("subscriptionType") or "subscription"
        hint = f" Pro has a smaller quota; model \"{cfg.model}\" may use it up fast — consider \"sonnet\" or \"haiku\"." \
            if sub == "pro" and "opus" in cfg.model.lower() else ""
        checks.append(Check("ok", "login", f"claude.ai ({sub}).{hint}"))
    if live:
        checks.append(live_test(claude, cfg))
    return checks


def run_checks(cfg: Config | None = None, live: bool = False) -> list[Check]:
    checks: list[Check] = []
    v = sys.version_info
    checks.append(Check("ok" if v >= (3, 11) else "fail", "python", f"{v.major}.{v.minor}.{v.micro}"
                        + ("" if v >= (3, 11) else " — Gloss needs 3.11+")))

    if cfg is None:
        try:
            cfg = Config.load()
            p = config_path()
            checks.append(Check("ok", "config", f"{p} (model {cfg.model}, language {cfg.language or 'follows the interface'})" if p.exists()
                                else f"defaults (model {cfg.model}); create {p} to change them"))
        except Exception as e:  # noqa: BLE001
            checks.append(Check("fail", "config", str(e)))
            cfg = Config()

    soffice = find_soffice()
    checks.append(Check("ok", "PowerPoint import", f"LibreOffice at {soffice}") if soffice else
                  Check("warn", "PowerPoint import", "LibreOffice not found: .pptx slides can't be imported (PDF "
                                                     "works). Install it from https://www.libreoffice.org "
                                                     "(Mac: brew install --cask libreoffice)."))

    if os.environ.get("ANTHROPIC_API_KEY"):
        checks.append(Check("warn", "ANTHROPIC_API_KEY",
                            "is set in your shell. Gloss removes it when calling claude so your subscription is used, "
                            "but other tools you run will bill that API key."))
    for var in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"):  # only whether it is set, never the value (§6.3)
        if os.environ.get(var):
            checks.append(Check("warn", var, "is set in your shell (often to run Claude Code on DeepSeek / Qwen "
                                             "models). Gloss removes it when calling claude, so Gloss's Claude is "
                                             "really Claude; other tools you run still follow it."))

    name = provider_name(cfg)
    if name is None:  # not set in config.toml: detect the installed CLI (§6.2)
        from .config import app_dir
        from .i18n import Prefs
        from .providers.factory import LABELS, choose_provider, join_names, label
        ch = choose_provider(cfg, Prefs(app_dir() / "prefs.json").provider)
        name = ch.name
        if ch.source == "none":
            checks.append(Check("fail", "AI", "none of Claude Code (`claude`), Codex (`codex`) or Qwen Code (`qwen`) "
                                              "is installed. Install one and log in / set up its key, or set a "
                                              "provider in config.toml."))
        elif ch.source == "pending":
            names = join_names([LABELS[n] for n in ch.available])
            checks.append(Check("ok", "AI", f"{names} are installed: choose one on Gloss's home page "
                                            f"({LABELS[ch.available[0]]} until you do)"))
        else:
            why = {"choice": "your choice in the app", "auto": "the only one installed"}[ch.source]
            checks.append(Check("ok", "AI", f"{label(name)} ({why})"))
        if name is None:
            name = "none"
    if name != "claude":
        # only matter for the claude CLI
        checks = [c for c in checks if c.name not in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN")]
    if name == "anthropic_api":
        checks += api_checks() + ([provider_live_test(cfg)] if live else [])
    elif name == "openai_api":
        checks += [sdk_check("openai", "openai"), key_check("OPENAI_API_KEY", "openai_api")]
        checks += [provider_live_test(cfg)] if live else []
    elif name == "codex":
        checks += codex_checks(cfg, live)
    elif name == "qwen":
        checks += qwen_checks(cfg, live)
    elif name and name != "none" and endpoint_name(name):
        checks += endpoint_checks(cfg, name, live)
    elif name == "claude":
        checks += cli_checks(cfg, live)

    missing = [p for p in PROMPTS if not (cfg.workspace / "prompts" / f"{p}.md").exists()]
    if not (cfg.workspace / "CLAUDE.md").exists() or missing:
        checks.append(Check("fail", "workspace", f"{cfg.workspace} is incomplete (missing: "
                                                 f"{', '.join(['CLAUDE.md'] * (not (cfg.workspace / 'CLAUDE.md').exists()) + missing)})"))
    else:
        checks.append(Check("ok", "workspace", str(cfg.workspace)))

    checks.append(Check("ok", "frontend", "built") if (STATIC_DIR / "index.html").exists()
                  else Check("fail", "frontend", "not built: cd frontend && npm install && npm run build"))
    checks.append(Check("ok", "library", f"new courses are saved in {cfg.library}"))
    return checks


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="gloss doctor", description="Check that Gloss can run here.")
    ap.add_argument("--live", action="store_true", help="also send a tiny test prompt (uses a little quota)")
    args = ap.parse_args(argv)
    marks = {"ok": "✓", "warn": "!", "fail": "✗"}
    checks = run_checks(live=args.live)
    for c in checks:
        print(f" {marks[c.status]} {c.name:<18} {c.detail}")
    fails = sum(c.status == "fail" for c in checks)
    print("\nAll good." if not fails else f"\n{fails} problem(s) to fix.")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
