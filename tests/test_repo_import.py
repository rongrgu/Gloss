"""A GitHub repository as a lecture (repo_import.py, DESIGN.md §20). Fetching is replaced by a local folder."""

import shutil
import subprocess
from pathlib import Path

import pymupdf
import pytest
from make_pdfs import make_deck
from test_server import env, sse  # noqa: F401  (fixture)

from gloss import repo_import
from gloss.repo_import import RepoError, RepoRef, parse_github, render, scan


@pytest.mark.parametrize("url, want", [
    ("https://github.com/cmu-ds/p2-raft", RepoRef("cmu-ds", "p2-raft")),
    ("github.com/cmu-ds/p2-raft.git", RepoRef("cmu-ds", "p2-raft")),
    ("https://github.com/cmu-ds/p2-raft/", RepoRef("cmu-ds", "p2-raft")),
    ("https://github.com/cmu-ds/labs/tree/main/src/raft", RepoRef("cmu-ds", "labs", "main", "src/raft")),
    ("https://github.com/cmu-ds/labs/tree/v2", RepoRef("cmu-ds", "labs", "v2", "")),
    ("https://github.com/cmu-ds/labs/blob/main/src/raft/raft.go", RepoRef("cmu-ds", "labs", "main", "src/raft")),
    ("git@github.com:cmu-ds/labs.git", RepoRef("cmu-ds", "labs")),
    ("https://github.com/cmu-ds/labs?tab=readme#setup", RepoRef("cmu-ds", "labs")),
])
def test_parse(url, want):
    assert parse_github(url) == want


@pytest.mark.parametrize("url", ["https://gitlab.com/a/b", "https://github.com/onlyowner", "not a link", ""])
def test_parse_rejects(url):
    with pytest.raises(RepoError):
        parse_github(url)


def make_repo(root: Path) -> Path:
    (root / "src/raft").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "node_modules/x").mkdir(parents=True)
    (root / "README.md").write_text("# Project 2: Raft\n\n实现 leader election。\n\n![diagram](docs/fig.png)\n"
                                    "![remote](https://example.com/x.png)\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
    (root / "LICENSE").write_text("MIT")
    (root / "go.sum").write_text("x")
    (root / "CMakeLists.txt").write_text("project(raft)")
    (root / "datasets").mkdir()
    (root / "datasets/words.txt").write_text("apple\nbanana\n")
    (root / "docs/handout.pdf").write_bytes(make_deck())
    (root / "docs/notes.md").write_text("## Timeouts\nwhy randomized?")
    (root / "src/raft/raft.go").write_text("package raft\n\nfunc (rf *Raft) Start() {\n\t// TODO: your code here\n}\n")
    (root / "src/raft/util.go").write_text("package raft\n\nfunc min(a, b int) int { return a }\n")
    (root / "src/raft/raft_test.go").write_text("package raft\n// TODO flaky\n")
    (root / "node_modules/x/index.js").write_text("// TODO")
    (root / "lab.ipynb").write_text('{"cells": [{"cell_type": "markdown", "source": ["# Q1\\n", "Explain RPC"]},'
                                    ' {"cell_type": "code", "source": "def rpc():\\n    pass"}]}')
    (root / "data.json").write_text("{" + '"k": 1,' * 60000 + '"z": 0}')  # too big to read
    return root


def test_scan_order_and_defaults(tmp_path):
    files = {f.path: f for f in scan(make_repo(tmp_path))}
    order = list(files)
    assert order[0] == "README.md"
    assert set(order) == {"README.md", "CMakeLists.txt", "lab.ipynb", "datasets/words.txt", "docs/handout.pdf", "docs/notes.md", "src/raft/raft.go",
                          "src/raft/raft_test.go", "src/raft/util.go"}
    assert order.index("docs/notes.md") < order.index("src/raft/raft.go")  # folders after the root's own files
    picked = {p for p, f in files.items() if f.selected}
    assert picked == {"README.md", "lab.ipynb", "docs/handout.pdf", "docs/notes.md", "src/raft/raft.go"}
    assert files["src/raft/raft.go"].todo and not files["src/raft/raft_test.go"].todo
    assert files["CMakeLists.txt"].kind == "code"  # a .txt that is build config, not a doc
    assert files["datasets/words.txt"].kind == "doc" and not files["datasets/words.txt"].selected  # data


def test_render(tmp_path):
    root = make_repo(tmp_path)
    pdf = render(root, ["README.md", "docs/handout.pdf", "src/raft/raft.go", "lab.ipynb"], "p2-raft")
    doc = pymupdf.open("pdf", pdf)
    text = [p.get_text() for p in doc]
    assert doc.metadata["title"] == "p2-raft"
    assert text[0].startswith("README.md") and "实现 leader election" in text[0] and "[remote]" in text[0]
    assert "Attention" in text[1] and "Multi-head attention" in text[3]  # the PDF's 3 pages, as they are
    assert text[4].startswith("src/raft/raft.go") and "TODO: your code here" in text[4]
    assert "Explain RPC" in text[5] and "def rpc" in text[5]
    with pytest.raises(RepoError):
        render(root, ["../outside.md"], "x")


def test_render_too_many_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(repo_import, "MAX_PAGES", 2)
    with pytest.raises(RepoError, match="more than 2 pages"):
        render(make_repo(tmp_path), ["docs/handout.pdf"], "x")


def test_clone_a_local_repo(tmp_path, monkeypatch):
    """The real `git clone` path, against a local repository instead of github.com."""
    if not shutil.which("git"):
        pytest.skip("no git")
    src = make_repo(tmp_path / "src")
    git = ["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)
    monkeypatch.setattr(RepoRef, "clone_url", property(lambda self: src.as_uri()))
    root, sha = repo_import.fetch(RepoRef("o", "r"), tmp_path / "dest")
    assert (root / "README.md").exists() and not (root / ".git").exists() and len(sha) == 40


def test_api_fetch_and_import(env, monkeypatch, tmp_path):  # noqa: F811
    client, provider, lib = env
    repo = make_repo(tmp_path / "gh")

    def fake_fetch(ref, dest):
        shutil.copytree(repo, dest / "r")
        return dest / "r", "abc123"
    monkeypatch.setattr(repo_import, "fetch", fake_fetch)
    r = client.post("/api/courses/repo/fetch", json={"url": "https://github.com/cmu-ds/labs/tree/main/src/raft"})
    assert r.status_code == 200, r.text
    listing = r.json()
    assert listing["title"] == "labs / src/raft" and listing["commit"] == "abc123"
    assert [f["path"] for f in listing["files"]] == ["raft.go", "raft_test.go", "util.go"]

    r = client.post("/api/courses/repo/fetch", json={"url": "https://github.com/cmu-ds/p2-raft"})
    token = r.json()["token"]
    client.post("/api/library/folders", json={"parent": "", "name": "DS"})
    r = client.post("/api/courses/repo/import", json={"token": token, "folder": "DS",
                                                      "files": ["README.md", "src/raft/raft.go"]})
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["title"] == "p2-raft" and c["slide_count"] == 2 and c["path"].endswith("DS/p2-raft.gls")
    # used once: the temp copy is gone
    assert client.post("/api/courses/repo/import", json={"token": token, "files": ["README.md"]}).status_code == 410

    # explanations know it's a project repo
    provider.reply = "讲解"
    r = client.post(f"/api/courses/{c['id']}/slides/2/explanation")
    assert r.status_code == 200, r.text
    sse(client, r.json()["job"]["id"])
    prompt = provider.calls[-1].prompt
    assert "GitHub 仓库（https://github.com/cmu-ds/p2-raft）" in prompt and "不要直接写出作业的完整答案" in prompt


def test_api_rejects_unlisted_files(env, monkeypatch, tmp_path):  # noqa: F811
    client, _, _ = env
    repo = make_repo(tmp_path / "gh")

    def fake_fetch(ref, dest):
        shutil.copytree(repo, dest / "r")
        return dest / "r", None
    monkeypatch.setattr(repo_import, "fetch", fake_fetch)
    token = client.post("/api/courses/repo/fetch", json={"url": "github.com/a/b"}).json()["token"]
    assert client.post("/api/courses/repo/import", json={"token": token, "files": ["go.sum"]}).status_code == 422


def test_api_bad_link(env):  # noqa: F811
    client, _, _ = env
    r = client.post("/api/courses/repo/fetch", json={"url": "https://gitlab.com/a/b"})
    assert r.status_code == 422 and "GitHub" in r.json()["detail"]



def test_owner_links():
    from gloss.repo_import import _natural, parse_owner
    assert parse_owner("https://github.com/CMU-Heinz-95702") == "CMU-Heinz-95702"
    assert parse_owner("github.com/orgs/CMU-Heinz-95702/repositories") == "CMU-Heinz-95702"
    assert parse_owner("https://github.com/a/b") is None and parse_owner("https://github.com/settings") is None
    names = ["Project-1", "lab10-JMS", "Lab-3-Cloud", "Lab1-Raft", "lab9-MapReduce", "Project3", "Lab2"]
    assert sorted(names, key=_natural) == ["Lab1-Raft", "Lab2", "Lab-3-Cloud", "lab9-MapReduce", "lab10-JMS",
                                           "Project-1", "Project3"]


def test_api_owner_listing_marks_imported(env, monkeypatch, tmp_path):  # noqa: F811
    client, _, _ = env
    repo = make_repo(tmp_path / "gh")

    def fake_fetch(ref, dest):
        shutil.copytree(repo, dest / "r")
        return dest / "r", None
    monkeypatch.setattr(repo_import, "fetch", fake_fetch)
    monkeypatch.setattr(repo_import, "list_repos", lambda owner: [
        {"name": n, "description": None, "private": False, "archived": False, "fork": False, "created_at": "",
         "updated_at": "", "size": 1, "html_url": f"https://github.com/{owner}/{n}"} for n in ("lab1", "lab2")])
    client.post("/api/library/folders", json={"parent": "", "name": "DS"})
    token = client.post("/api/courses/repo/fetch", json={"url": "https://github.com/Course/lab1"}).json()["token"]
    assert client.post("/api/courses/repo/import", json={"token": token, "folder": "DS", "files": ["README.md"]}).status_code == 200
    r = client.post("/api/courses/repo/fetch", json={"url": "https://github.com/Course", "folder": "DS"}).json()
    assert r["kind"] == "owner" and r["owner"] == "Course"
    assert [(x["name"], x["imported"]) for x in r["repos"]] == [("lab1", True), ("lab2", False)]
