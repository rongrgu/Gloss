"""Which LLM runs when config.toml doesn't say (DESIGN.md §6.2): detect claude / codex, ask when both."""

import json
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from test_server import sse

from gloss.config import REPO_ROOT, Config
from gloss.doctor import run_checks
from gloss.providers.factory import choose_provider
from gloss.server import create_app


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("GLOSS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))  # nothing found unless the config names a binary
    w = tmp_path / "ws"
    (w / "prompts").mkdir(parents=True)
    src = REPO_ROOT / "claude_workspace"
    for p in [src / "CLAUDE.md", *(src / "prompts").glob("*.md")]:
        (w / p.relative_to(src)).write_text(p.read_text())
    return w


def cfg(ws, **kw):
    return Config(workspace=ws, library=ws.parent / "lib", **kw)


def test_choose_provider(ws):
    both = dict(claude_bin="/x/claude", codex_bin="/x/codex")
    assert vars(choose_provider(cfg(ws, provider="openai_api", **both))) == {
        "name": "openai_api", "source": "config", "available": ["claude", "codex"]}
    assert choose_provider(cfg(ws, provider="claude_cli")).name == "claude"  # the old name
    assert (lambda c: (c.name, c.source, c.needs_choice))(choose_provider(cfg(ws, **both))) == ("claude", "pending", True)
    assert (lambda c: (c.name, c.source))(choose_provider(cfg(ws, **both), "codex")) == ("codex", "choice")
    assert (lambda c: (c.name, c.source))(choose_provider(cfg(ws, codex_bin="/x/codex"))) == ("codex", "auto")
    assert (lambda c: (c.name, c.source))(choose_provider(cfg(ws, codex_bin="/x/codex"), "claude")) == ("codex", "auto")
    assert (lambda c: (c.name, c.source))(choose_provider(cfg(ws))) == (None, "none")


def test_both_installed_ask_then_remember(ws):
    c = cfg(ws, claude_bin="/x/claude", codex_bin="/x/codex")
    with TestClient(create_app(c)) as client:
        p = client.get("/api/prefs").json()
        assert (p["provider"], p["provider_source"], p["needs_choice"], p["available"]) == \
            ("claude", "pending", True, ["claude", "codex"])
        assert client.put("/api/prefs", json={"provider": "gemini"}).status_code == 422
        p = client.put("/api/prefs", json={"provider": "codex"}).json()
        assert (p["provider"], p["provider_source"], p["needs_choice"]) == ("codex", "choice", False)
        assert client.app.state.tutor.provider.name == "codex"
        h = client.get("/api/health").json()
        assert h["provider"] == "codex" and h["version"]
    assert json.loads((ws.parent / "home" / "prefs.json").read_text()) == {"provider": "codex"}
    with TestClient(create_app(c)) as client:  # remembered across restarts
        assert client.get("/api/prefs").json()["provider_source"] == "choice"
    checks = {x.name: x for x in run_checks(c)}
    assert "Codex (your choice in the app)" in checks["AI"].detail


def test_config_pins_the_provider(ws):
    with TestClient(create_app(cfg(ws, provider="claude", claude_bin="/x/claude", codex_bin="/x/codex"))) as client:
        p = client.get("/api/prefs").json()
        assert (p["provider"], p["provider_source"], p["needs_choice"]) == ("claude", "config", False)
        assert client.put("/api/prefs", json={"provider": "codex"}).status_code == 409


def test_none_installed(ws):
    from make_pdfs import make_deck
    c = cfg(ws)
    with TestClient(create_app(c)) as client:
        p = client.get("/api/prefs").json()
        assert (p["provider"], p["provider_source"], p["available"]) == (None, "none", [])
        course = client.post("/api/courses/import", files={"file": ("l.pdf", make_deck(), "application/pdf")}).json()
        job = client.post(f"/api/courses/{course['id']}/slides/1/explanation").json()["job"]
        err = sse(client, job["id"])[-1]
        assert err["type"] == "error" and "neither Claude Code" in err["message"]
    checks = {x.name: x for x in run_checks(c)}
    assert checks["AI"].status == "fail" and "none of" in checks["AI"].detail


def test_only_one_installed_needs_no_choice(ws):
    with TestClient(create_app(cfg(ws, codex_bin="/x/codex"))) as client:
        p = client.get("/api/prefs").json()
        assert (p["provider"], p["provider_source"], p["needs_choice"]) == ("codex", "auto", False)


def test_version_flag():
    out = subprocess.run([sys.executable, "-m", "gloss", "--version"], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.startswith("gloss ")


def test_three_clis_and_a_configured_api(ws, monkeypatch):
    """qwen is detected like claude / codex; a configured endpoint (key set) is offered but never picked by itself."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    monkeypatch.delenv("ZAI_API_KEY", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    c = cfg(ws, claude_bin="/x/claude", codex_bin="/x/codex", qwen_bin="/x/qwen")
    with TestClient(create_app(c)) as client:
        p = client.get("/api/prefs").json()
        assert p["available"] == ["claude", "codex", "qwen"] and p["needs_choice"] and p["apis"] == ["deepseek_api"]
        assert p["labels"]["qwen"] == "Qwen Code" and p["labels"]["deepseek_api"] == "DeepSeek API"
        assert client.put("/api/prefs", json={"provider": "glm_api"}).status_code == 422  # no key
        p = client.put("/api/prefs", json={"provider": "deepseek_api"}).json()
        assert (p["provider"], p["provider_source"], p["logged_in"], p["sees_images"]) == \
            ("deepseek_api", "choice", True, True)
        assert client.app.state.tutor.provider.name == "deepseek_api"
    with TestClient(create_app(c)) as client:  # remembered
        assert client.get("/api/prefs").json()["provider"] == "deepseek_api"
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    with TestClient(create_app(c)) as client:  # key gone: back to asking
        assert client.get("/api/prefs").json()["needs_choice"]


def test_misconfigured_provider_still_starts(ws, monkeypatch):
    from make_pdfs import make_deck
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    with TestClient(create_app(cfg(ws, provider="qwen_api"))) as client:
        assert client.get("/api/prefs").json()["provider"] == "qwen_api"
        course = client.post("/api/courses/import", files={"file": ("l.pdf", make_deck(), "application/pdf")}).json()
        job = client.post(f"/api/courses/{course['id']}/slides/1/explanation").json()["job"]
        err = sse(client, job["id"])[-1]
        assert err["type"] == "error" and "base_url" in err["message"]
