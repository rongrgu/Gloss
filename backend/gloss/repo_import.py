"""A GitHub repository as lecture material (DESIGN.md §20).

Course projects often live in a repo: a handout README, docs, notebooks, PDFs and starter code with TODOs. Gloss
lays the files the student picks out as pages of one PDF and imports that as an ordinary lecture, so the mind map,
explanations, Q&A, quizzes, cheatsheets and the study profile all work on it unchanged.

Fetching: `git clone --depth 1` first, so a private repo works with the student's own git login; then GitHub's
zipball (public repos; or through `gh api` when the GitHub CLI is logged in)."""

from __future__ import annotations

import html
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path

import pymupdf
from markdown_it import MarkdownIt


class RepoError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


# --- links -------------------------------------------------------------------------------------------------

@dataclass
class RepoRef:
    owner: str
    repo: str
    ref: str | None = None  # branch, tag or commit from a /tree/<ref>/… link
    path: str = ""  # a subfolder from a /tree/<ref>/<path> link

    @property
    def name(self) -> str:
        return self.repo + (f" / {self.path}" if self.path else "")

    @property
    def clone_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}.git"


_GH = re.compile(r"^(?:https?://)?(?:www\.)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?(?:/(tree|blob)/([^/]+)(?:/(.*))?)?/?$")
_SSH = re.compile(r"^git@github\.com:([\w.-]+)/([\w.-]+?)(?:\.git)?$")


_OWNER = re.compile(r"^(?:https?://)?(?:www\.)?github\.com/(?:orgs/)?([\w.-]+)(?:/repositories)?/?$")
NOT_OWNERS = {"orgs", "settings", "explore", "topics", "marketplace", "notifications", "login", "features", "about"}


def parse_owner(url: str) -> str | None:
    """github.com/<org or user> (or github.com/orgs/<org>/repositories): the account, else None."""
    m = _OWNER.match(url.strip().split("#")[0].split("?")[0])
    return m[1] if m and m[1].lower() not in NOT_OWNERS else None


def parse_github(url: str) -> RepoRef:
    """github.com/o/r, …/r.git, …/tree/<ref>/<sub/folder>, …/blob/<ref>/<file> (its folder), git@github.com:o/r."""
    u = url.strip().split("#")[0].split("?")[0]
    if m := _SSH.match(u):
        return RepoRef(m[1], m[2])
    m = _GH.match(u)
    if not m:
        raise RepoError("not a GitHub repository link (expected https://github.com/<owner>/<repo>)")
    path = (m[5] or "").strip("/")
    if m[3] == "blob":  # a link to one file: take its folder
        path = path.rpartition("/")[0]
    return RepoRef(m[1], m[2], m[4], path)


# --- fetching ----------------------------------------------------------------------------------------------

CLONE_TIMEOUT = 180  # s
MAX_DOWNLOAD = 300 * 1024 * 1024
NO_PROMPT = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_ASKPASS": "", "SSH_ASKPASS": ""}


def fetch(ref: RepoRef, dest: Path) -> tuple[Path, str | None]:
    """Get the repo into `dest`. Returns (the folder to read, commit sha if known)."""
    errors = []
    if shutil.which("git"):
        try:
            return _clone(ref, dest)
        except RepoError as e:
            errors.append(str(e))
    try:
        return _zipball(ref, dest)
    except RepoError as e:
        errors.append(str(e))
    private = any("not found" in e.lower() or "authentication" in e.lower() or "403" in e or "404" in e for e in errors)
    hint = (" If the repository is private, sign in to GitHub on this computer first (run `gh auth login`, or "
            "clone it once with git in a terminal) and try again." if private else "")
    raise RepoError(f"could not get {ref.owner}/{ref.repo}: {errors[-1] if errors else 'unknown error'}.{hint}")


def _clone(ref: RepoRef, dest: Path) -> tuple[Path, str | None]:
    out = dest / "clone"
    cmd = ["git", "clone", "--quiet", "--depth", "1", "--single-branch", "--no-tags"]
    if ref.ref:
        cmd += ["--branch", ref.ref]
    cmd += [ref.clone_url, str(out)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=CLONE_TIMEOUT, env={**os.environ, **NO_PROMPT})
    except subprocess.TimeoutExpired as e:
        raise RepoError(f"git clone took longer than {CLONE_TIMEOUT}s") from e
    if p.returncode != 0:
        shutil.rmtree(out, ignore_errors=True)
        msg = (p.stderr or p.stdout).strip().splitlines()
        raise RepoError("git clone failed: " + (msg[-1] if msg else f"exit {p.returncode}"))
    sha = subprocess.run(["git", "-C", str(out), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    shutil.rmtree(out / ".git", ignore_errors=True)
    return out, sha or None


def _zipball(ref: RepoRef, dest: Path) -> tuple[Path, str | None]:
    api = f"repos/{ref.owner}/{ref.repo}/zipball" + (f"/{ref.ref}" if ref.ref else "")
    data = None
    try:
        req = urllib.request.Request(f"https://api.github.com/{api}", headers={"User-Agent": "gloss"})
        with urllib.request.urlopen(req, timeout=CLONE_TIMEOUT) as r:
            data = r.read(MAX_DOWNLOAD + 1)
    except urllib.error.HTTPError as e:
        if e.code not in (403, 404) or not shutil.which("gh"):
            raise RepoError(f"download failed: HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RepoError(f"download failed: {e}") from e
    if data is None:  # 404 / 403: maybe private; the GitHub CLI may be logged in
        p = subprocess.run(["gh", "api", api], capture_output=True, timeout=CLONE_TIMEOUT)
        if p.returncode != 0:
            raise RepoError("repository not found (HTTP 404)")
        data = p.stdout
    if len(data) > MAX_DOWNLOAD:
        raise RepoError("repository is too large to download (over 300 MB)")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            out = dest / "zip"
            for info in z.infolist():
                target = (out / info.filename).resolve()
                if not target.is_relative_to(out.resolve()):
                    continue  # no writing outside the folder
                z.extract(info, out)
    except zipfile.BadZipFile as e:
        raise RepoError("the download is not a zip archive") from e
    tops = [p for p in out.iterdir() if p.is_dir()]
    root = tops[0] if len(tops) == 1 else out
    sha = root.name.rsplit("-", 1)[-1] if len(tops) == 1 else None  # owner-repo-<sha>
    return root, sha


# --- every repository of an organisation or user ----------------------------------------------------------

MAX_REPOS = 500
REPO_FIELDS = ("name", "description", "private", "archived", "fork", "created_at", "updated_at", "size", "html_url")


def list_repos(owner: str) -> list[dict]:
    """The account's repositories in natural name order (lab1, lab2 … lab10; creation dates don't follow the
    course: repos are often made ahead of time). With the GitHub CLI logged in, private ones the student can see
    are included."""
    repos = _gh_repos(owner) if shutil.which("gh") else None
    if repos is None:
        repos = _api_repos(owner)
    out = [{k: r.get(k) for k in REPO_FIELDS} for r in repos[:MAX_REPOS]]
    out.sort(key=lambda r: _natural(r.get("name") or ""))
    return out


def _natural(name: str) -> list:
    """lab1, Lab-2, lab10, Project-1, project3-python: case and separators ignored, numbers by value."""
    key = re.sub(r"[^a-z0-9]", "", name.lower())
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", key)]


def _gh_repos(owner: str) -> list[dict] | None:
    for path in (f"/orgs/{owner}/repos", f"/users/{owner}/repos"):
        try:
            p = subprocess.run(["gh", "api", "--paginate", f"{path}?per_page=100", "--jq", ".[]"],
                               capture_output=True, text=True, timeout=CLONE_TIMEOUT, env={**os.environ, **NO_PROMPT})
        except (OSError, subprocess.SubprocessError):
            return None
        if p.returncode == 0:
            return [json.loads(line) for line in p.stdout.splitlines() if line.strip()]
    return None  # not logged in, or no such account: let the plain API say which


def _api_repos(owner: str) -> list[dict]:
    last = None
    for path in (f"orgs/{owner}/repos", f"users/{owner}/repos"):
        out: list[dict] = []
        try:
            for page in range(1, MAX_REPOS // 100 + 1):
                req = urllib.request.Request(f"https://api.github.com/{path}?per_page=100&page={page}",
                                             headers={"User-Agent": "gloss", "Accept": "application/vnd.github+json"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    batch = json.loads(r.read())
                out += batch
                if len(batch) < 100:
                    return out
            return out
        except urllib.error.HTTPError as e:
            last = e
            if e.code != 404:
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            raise RepoError(f"could not list the repositories of {owner}: {e}") from e
    if isinstance(last, urllib.error.HTTPError) and last.code == 403:
        raise RepoError("GitHub's rate limit for anonymous requests was reached; sign in with `gh auth login` "
                        "or try again in an hour")
    raise RepoError(f"no GitHub organisation or user named {owner}", 404)


# --- choosing files ----------------------------------------------------------------------------------------

SKIP_DIRS = {".git", "node_modules", "vendor", "venv", ".venv", "env", "__pycache__", "build", "dist", "target",
             "out", ".idea", ".vscode", ".gradle", "bin", "obj", ".mypy_cache", ".pytest_cache", "site-packages",
             ".next", "coverage", ".tox", ".github"}
DOC = {".md", ".markdown", ".txt", ".rst"}
CODE = {".go", ".py", ".java", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".rs", ".js", ".mjs", ".ts",
        ".tsx", ".jsx", ".scala", ".kt", ".rb", ".sh", ".bash", ".sql", ".proto", ".hs", ".ml", ".mli", ".swift",
        ".cs", ".m", ".lua", ".r", ".jl", ".ex", ".exs", ".erl", ".clj", ".php", ".pl", ".s", ".asm", ".v", ".sv",
        ".vhd", ".tla", ".pml", ".thrift", ".yaml", ".yml", ".toml", ".json", ".xml", ".gradle", ".cmake", ".mk"}
CODE_NAMES = {"Makefile", "Dockerfile", "CMakeLists.txt", "go.mod", "Cargo.toml", "pom.xml", "build.gradle"}
SKIP_NAMES = {"LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING", "CODE_OF_CONDUCT.md", "CONTRIBUTING.md",
              "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "go.sum", "Cargo.lock", "poetry.lock", "uv.lock"}
TEXT_MAX = 300 * 1024  # bytes; bigger text files are data, not reading
TXT_DOC_MAX = 20 * 1024  # a .txt bigger than this is listed but not picked by default
DATA_DIRS = {"data", "dataset", "datasets", "input", "inputs", "output", "outputs", "samples", "sample",
             "fixtures", "testdata", "test-data", "logs"}
PDF_MAX = 40 * 1024 * 1024
TODO = re.compile(r"\b(TODO|FIXME|YOUR CODE|Your code here|your code here|Implement me|NotImplementedError|"
                  r"unimplemented!|panic\(\"unimplemented|throw new UnsupportedOperationException)\b|你的代码|在这里实现")
TEST = re.compile(r"(^|/)(tests?|spec|__tests__)/|(_test\.go|_test\.py|\.test\.[jt]sx?|\.spec\.[jt]sx?|Test\.java)$|"
                  r"(^|/)test_[^/]*\.py$")


@dataclass
class RepoFile:
    path: str  # relative to the chosen folder, '/' separators
    kind: str  # doc | pdf | notebook | code
    size: int
    selected: bool  # picked by default
    todo: bool = False  # starter code with something left for the student


def scan(root: Path) -> list[RepoFile]:
    """Readable files in reading order: each folder's README first, then its other files, then subfolders."""
    out: list[RepoFile] = []

    def walk(d: Path) -> None:
        try:
            entries = sorted(d.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        files = [e for e in entries if e.is_file() and not e.is_symlink()]
        files.sort(key=lambda p: (not p.name.lower().startswith("readme"), p.name.lower()))
        for f in files:
            if item := _classify(root, f):
                out.append(item)
        for sub in entries:
            if sub.is_dir() and not sub.is_symlink() and sub.name not in SKIP_DIRS and not sub.name.startswith("."):
                walk(sub)
    walk(root)
    return out


def _classify(root: Path, f: Path) -> RepoFile | None:
    name, suf = f.name, f.suffix.lower()
    if name in SKIP_NAMES or name.startswith("."):
        return None
    rel = f.relative_to(root).as_posix()
    size = f.stat().st_size
    if suf == ".pdf":
        return RepoFile(rel, "pdf", size, size <= PDF_MAX) if size <= PDF_MAX else None
    if size > TEXT_MAX or size == 0:
        return None
    if (suf in DOC and name not in CODE_NAMES) or name.upper().startswith("README"):
        # a .txt under data/ or a big one is a dataset (word lists, logs, inputs), not something to read
        data = suf == ".txt" and not name.upper().startswith("README") and (
            size > TXT_DOC_MAX or any(part.lower() in DATA_DIRS for part in Path(rel).parts[:-1]))
        return RepoFile(rel, "doc", size, not data)
    if suf == ".ipynb":
        return RepoFile(rel, "notebook", size, True)
    if suf in CODE or name in CODE_NAMES:
        try:
            text = f.read_text(errors="replace")
        except OSError:
            return None
        todo = bool(TODO.search(text)) and not TEST.search(rel)
        return RepoFile(rel, "code", size, todo, todo)
    return None


# --- laying files out as pages -----------------------------------------------------------------------------

PAGE = pymupdf.paper_rect("letter")
MARGIN = 54  # pt
MAX_PAGES = 400
CSS = """
body { font-family: sans-serif; font-size: 10.5pt; line-height: 1.4; }
h1 { font-size: 18pt; } h2 { font-size: 14.5pt; } h3 { font-size: 12.5pt; } h4 { font-size: 11pt; }
pre, code { font-family: monospace; font-size: 8.6pt; }
pre { white-space: pre-wrap; background-color: #f5f5f5; padding: 4pt; }
.path { font-family: monospace; font-size: 8.5pt; color: #777; border-bottom: 1px solid #ccc; }
.cell { font-family: monospace; font-size: 7.5pt; color: #999; }
table { border-collapse: collapse; } td, th { border: 1px solid #aaa; padding: 2pt 4pt; }
blockquote { color: #555; }
"""
_md = MarkdownIt("commonmark", {"html": False}).enable("table").enable("strikethrough")
_REMOTE_IMG = re.compile(r'<img src="(?:https?:)?//[^"]*" alt="([^"]*)"[^>]*>')


def _md_html(text: str) -> str:
    # remote images can't be fetched while laying out: keep their alt text
    return _REMOTE_IMG.sub(lambda m: f"<em>[{m[1] or 'image'}]</em>", _md.render(text))


def _notebook_html(raw: str) -> str:
    try:
        nb = json.loads(raw)
    except json.JSONDecodeError:
        return "<pre>" + html.escape(raw) + "</pre>"
    parts = []
    for i, cell in enumerate(nb.get("cells") or [], 1):
        src = cell.get("source") or ""
        src = "".join(src) if isinstance(src, list) else str(src)
        if not src.strip():
            continue
        if cell.get("cell_type") == "markdown":
            parts.append(_md_html(src))
        else:
            parts.append(f'<p class="cell">[{i}]</p><pre>{html.escape(src)}</pre>')
    return "\n".join(parts)


def _story_pdf(body: str, base: Path) -> pymupdf.Document:
    buf = io.BytesIO()
    w = pymupdf.DocumentWriter(buf)
    story = pymupdf.Story(body, user_css=CSS, archive=pymupdf.Archive(str(base)))
    where = PAGE + (MARGIN, MARGIN, -MARGIN, -MARGIN)
    more, n = True, 0
    while more:
        dev = w.begin_page(PAGE)
        more, _ = story.place(where)
        story.draw(dev)
        w.end_page()
        n += 1
        if n > MAX_PAGES:
            break
    w.close()
    return pymupdf.open("pdf", buf.getvalue())


def render(root: Path, paths: list[str], title: str) -> bytes:
    """The chosen files, in the given order, as one PDF. Each text file starts on a new page under its path."""
    doc = pymupdf.open()
    for rel in paths:
        f = (root / rel).resolve()
        if not f.is_relative_to(root.resolve()) or not f.is_file():
            raise RepoError(f"no such file in the repository: {rel}")
        if f.suffix.lower() == ".pdf":
            try:
                with pymupdf.open(f) as src:
                    doc.insert_pdf(src)
            except Exception as e:  # noqa: BLE001 — a broken PDF in a repo shouldn't stop the rest
                raise RepoError(f"{rel} is not a readable PDF: {e}") from e
        else:
            raw = f.read_text(errors="replace")
            suf = f.suffix.lower()
            body = (_notebook_html(raw) if suf == ".ipynb"
                    else _md_html(raw) if suf in (".md", ".markdown") or (f.name.upper().startswith("README") and suf == "")
                    else "<pre>" + html.escape(raw.expandtabs(4)) + "</pre>")
            with _story_pdf(f'<p class="path">{html.escape(rel)}</p>' + body, f.parent) as part:
                doc.insert_pdf(part)
        if doc.page_count > MAX_PAGES:
            raise RepoError(f"the chosen files make more than {MAX_PAGES} pages; pick fewer files")
    if doc.page_count == 0:
        raise RepoError("no files chosen")
    doc.set_metadata({"title": title})
    data = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return data


# --- a fetched repo waiting for the student to pick files --------------------------------------------------

TTL = 30 * 60  # s


@dataclass
class Fetched:
    token: str
    url: str
    title: str
    commit: str | None
    dir: Path  # temp folder to delete
    root: Path  # the folder whose files are listed
    files: list[RepoFile]
    at: float


class RepoCache:
    def __init__(self) -> None:
        self._items: dict[str, Fetched] = {}

    def fetch(self, url: str) -> Fetched:
        self.expire()
        ref = parse_github(url)
        tmp = Path(tempfile.mkdtemp(prefix="gloss-repo-"))
        try:
            top, commit = fetch(ref, tmp)
            top = top.resolve()
            root = (top / ref.path).resolve()
            if not root.is_relative_to(top) or not root.is_dir():
                raise RepoError(f"folder {ref.path} is not in the repository")
            files = scan(root)
            if not files:
                raise RepoError("found nothing to read in this repository (no README, docs, notebooks, PDFs or code)")
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        item = Fetched(uuid.uuid4().hex, url.strip(), ref.name, commit, tmp, root, files, time.time())
        self._items[item.token] = item
        return item

    def get(self, token: str) -> Fetched:
        self.expire()
        if token not in self._items:
            raise RepoError("this repository listing has expired; read the link again", 410)
        return self._items[token]

    def drop(self, token: str) -> None:
        if item := self._items.pop(token, None):
            shutil.rmtree(item.dir, ignore_errors=True)

    def expire(self) -> None:
        for t in [t for t, it in self._items.items() if time.time() - it.at > TTL]:
            self.drop(t)

    def clear(self) -> None:
        for t in list(self._items):
            self.drop(t)


def listing(item: Fetched) -> dict:
    return {"token": item.token, "url": item.url, "title": item.title, "commit": item.commit,
            "files": [asdict(f) for f in item.files]}
