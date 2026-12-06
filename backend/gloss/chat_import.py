"""Import earlier study chats from other AI apps into a course's study profile (DESIGN.md §18).

Parsing (no model): Claude.ai and ChatGPT data exports (`conversations.json`, or the zip holding it), a Claude
Code session (`.jsonl`), or plain text. Then one model call reads the chat next to the course's lecture
outlines and returns what was studied, where the student was stuck and what they understood. Every claim
must quote the student verbatim (checked here); the claims become `chat` evidence for the study profile's
usual update (§15.4.2 A).
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .course_tools import Scope
from .jobs import Job

if TYPE_CHECKING:
    from .profile import Profiler

MAX_UPLOAD = 200 * 1024 * 1024
CHUNK = 50_000  # characters of chat in one model call; longer chats are read in order, chunk by chunk
MIN_BUBBLES = 3  # PDF: fewer student bubbles than this and the speakers are taken as unknown
EDGE = 3  # PDF: lines at the top / bottom of a page that may be a header or footer
MAX_CHUNKS = 20  # about 1M characters; beyond that, choose fewer conversations
USER_MAX = 2000
ASSISTANT_MAX = 800  # assistant replies are cut to this when the chat does not fit in one chunk
MIN_QUOTE = 4
PAGE_LINES = 40  # pages listed by their first line when a lecture has no mind map


class ChatImportError(ValueError):
    pass


@dataclass
class Conversation:
    id: str
    title: str
    created_at: str | None = None
    # (role, text); role is "user", "assistant" or "text" (plain text: speakers unknown)
    messages: list[tuple[str, str]] = field(default_factory=list)

    @property
    def chars(self) -> int:
        return sum(len(t) for _, t in self.messages)

    def summary(self) -> dict[str, Any]:  # noqa: D102 — the preview of one conversation
        first = next((t for r, t in self.messages if r in ("user", "text")), "")
        return {"id": self.id, "title": self.title, "created_at": self.created_at,
                "messages": len(self.messages), "chars": self.chars, "preview": " ".join(first.split())[:160],
                "keys": student_keys(self)}


# --- parsing -------------------------------------------------------------------------------------

def parse(data: bytes, filename: str = "") -> tuple[str, list[Conversation]]:
    """(source, conversations). Raises ChatImportError when nothing usable is found."""
    if len(data) > MAX_UPLOAD:
        raise ChatImportError("file too large (over 200 MB)")
    name = filename.lower()
    if name.endswith(".zip") or data[:4] == b"PK\x03\x04":
        return _parse_zip(data)
    if name.endswith(".pdf") or data[:5] == b"%PDF-":
        return "pdf", [_parse_pdf(data, filename)]
    text = data.decode("utf-8-sig", errors="replace")
    stripped = text.strip()
    if not stripped:
        raise ChatImportError("the file is empty")
    if stripped[0] in "[{":
        try:
            return _parse_json(json.loads(stripped))
        except json.JSONDecodeError:
            pass  # maybe JSON lines
        lines = _json_lines(stripped)
        if lines is not None:
            return "claude-code", [_parse_claude_code(lines, Path(filename).stem or "Claude Code session")]
        if name.endswith((".json", ".jsonl")):
            raise ChatImportError("not a chat export Gloss knows (unreadable JSON)")
    return "text", [_plain(stripped, filename)]


def _parse_zip(data: bytes) -> tuple[str, list[Conversation]]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ChatImportError("not a readable zip file") from e
    names = sorted((n for n in z.namelist() if n.rsplit("/", 1)[-1] == "conversations.json"), key=len)
    if not names:
        raise ChatImportError("no conversations.json in this zip (export it from Claude.ai or ChatGPT)")
    try:
        return _parse_json(json.loads(z.read(names[0]).decode("utf-8-sig", errors="replace")))
    except json.JSONDecodeError as e:
        raise ChatImportError("conversations.json is not valid JSON") from e


def _parse_json(obj: Any) -> tuple[str, list[Conversation]]:
    if isinstance(obj, dict):
        obj = obj.get("conversations", [obj])
    if not isinstance(obj, list):
        raise ChatImportError("not a chat export Gloss knows")
    out: list[Conversation] = []
    source = None
    for i, c in enumerate(obj):
        if not isinstance(c, dict):
            continue
        if "chat_messages" in c:
            conv, source = _claude_ai(c, f"c{i}"), source or "claude.ai"
        elif "mapping" in c:
            conv, source = _chatgpt(c, f"c{i}"), source or "chatgpt"
        else:
            continue
        if conv.messages:
            out.append(conv)
    if not out:
        raise ChatImportError("no conversations with text found (supported: Claude.ai and ChatGPT exports, "
                              "Claude Code .jsonl sessions, plain text)")
    return source or "unknown", out


def _claude_ai(c: dict, cid: str) -> Conversation:
    msgs = []
    for m in c.get("chat_messages") or []:
        if not isinstance(m, dict):
            continue
        text = m.get("text") or ""
        if not text.strip():
            text = "\n".join(b.get("text", "") for b in m.get("content") or []
                             if isinstance(b, dict) and b.get("type") == "text")
        role = {"human": "user", "assistant": "assistant"}.get(m.get("sender"))
        if role and text.strip():
            msgs.append((role, text.strip()))
    return Conversation(cid, (c.get("name") or "").strip() or "Untitled", c.get("created_at"), msgs)


def _chatgpt(c: dict, cid: str) -> Conversation:
    mapping = c.get("mapping") or {}
    node = c.get("current_node")
    if node not in mapping:  # no pointer: the last node without children
        leaves = [k for k, v in mapping.items() if isinstance(v, dict) and not v.get("children")]
        node = leaves[-1] if leaves else None
    chain, seen = [], set()
    while node in mapping and node not in seen:
        seen.add(node)
        chain.append(mapping[node])
        node = mapping[node].get("parent")
    msgs = []
    for n in reversed(chain):
        m = n.get("message") or {}
        role = (m.get("author") or {}).get("role")
        content = m.get("content") or {}
        if role not in ("user", "assistant") or content.get("content_type") not in ("text", "multimodal_text", None):
            continue
        if (m.get("metadata") or {}).get("is_visually_hidden_from_conversation"):
            continue
        text = "\n".join(p for p in content.get("parts") or [] if isinstance(p, str)).strip()
        if text:
            msgs.append((role, text))
    created = c.get("create_time")
    if isinstance(created, (int, float)):
        from datetime import datetime, timezone
        created = datetime.fromtimestamp(created, timezone.utc).isoformat(timespec="seconds")
    return Conversation(cid, (c.get("title") or "").strip() or "Untitled", created, msgs)


def _parse_pdf(data: bytes, filename: str) -> Conversation:
    """A chat printed to PDF (e.g. a shared Claude.ai page).

    Speakers: chat apps print the student's messages as bubbles on the right (a filled box that ends at the
    right margin, narrower than the page), the AI's replies from the left margin. Lines inside such a box
    are the student's. With fewer than MIN_BUBBLES of them the PDF is taken as one block of text (speakers
    unknown). Lines at the top or bottom of most pages that repeat (the page's URL, the date, "3/234") are
    headers and footers: dropped; only the first and last EDGE lines of a page are candidates."""
    import pymupdf

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001 — pymupdf raises several types
        raise ChatImportError("not a readable PDF") from e
    pages: list[list[tuple[int | None, str]]] = []  # per page: (bubble id or None, line)
    with doc:
        title = (doc.metadata or {}).get("title") or ""
        bubble_id = 0
        for page in doc:
            w = page.rect.width
            boxes = []
            for d in page.get_drawings():
                r = d["rect"]
                if d.get("fill") and r.x0 > w * 0.3 and r.x1 > w - 70 and r.width < w * 0.65 and r.height > 8:
                    bubble_id += 1
                    boxes.append((bubble_id, r))
            lines = []
            for block in page.get_text("dict", sort=True)["blocks"]:
                for ln in block.get("lines", []):
                    text = "".join(sp["text"] for sp in ln["spans"]).strip()
                    if not text:
                        continue
                    r = pymupdf.Rect(ln["bbox"])
                    box = next((i for i, b in boxes if b.intersects(r) and r.x0 >= b.x0 - 2 and r.x1 <= b.x1 + 2), None)
                    lines.append((box, text))
            pages.append(lines)
    key = lambda ln: re.sub(r"\d+", "#", ln)  # noqa: E731 — "3/234" and "4/234" are the same footer
    edges = [set(range(min(EDGE, len(ls)))) | set(range(max(0, len(ls) - EDGE), len(ls))) for ls in pages]
    counts: dict[str, int] = {}
    for lines, edge in zip(pages, edges):
        for k in {key(lines[i][1]) for i in edge}:
            counts[k] = counts.get(k, 0) + 1
    repeated = {k for k, n in counts.items() if len(pages) >= 3 and n >= len(pages) / 2}
    kept = [(box, t) for lines, edge in zip(pages, edges) for i, (box, t) in enumerate(lines)
            if not (i in edge and key(t) in repeated)]
    if not kept:
        raise ChatImportError("this PDF has no text (a scan?); print the chat to PDF again, or paste it")
    name = title.strip() or Path(filename).stem or "PDF"
    if len({b for b, _ in kept if b is not None}) < MIN_BUBBLES:
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(t for _, t in kept)).strip()
        return Conversation("c0", name, None, [("text", text)])
    msgs: list[tuple[str, str]] = []
    last = object()
    for box, t in kept:
        role = "user" if box is not None else "assistant"
        if msgs and msgs[-1][0] == role and (role == "assistant" or box == last):
            msgs[-1] = (role, msgs[-1][1] + "\n" + t)
        else:
            msgs.append((role, t))
        last = box
    return Conversation("c0", name, None, msgs)


def _json_lines(text: str) -> list[dict] | None:
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            return None
        if isinstance(o, dict):
            out.append(o)
    return out or None


_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def _parse_claude_code(lines: list[dict], fallback: str) -> Conversation:
    msgs, title, created = [], None, None
    for o in lines:
        if o.get("type") == "ai-title" and o.get("aiTitle"):
            title = o["aiTitle"]
        if o.get("isMeta") or o.get("isSidechain"):
            continue
        m = o.get("message") or {}
        if o.get("type") == "user" and isinstance(m.get("content"), str):
            text = _REMINDER.sub("", m["content"]).strip()
            if not text or text.startswith(("<command-", "<local-command", "Caveat:")) or \
                    text.startswith("This session is being continued from a previous conversation"):
                continue
            created = created or o.get("timestamp")
            msgs.append(("user", text))
        elif o.get("type") == "assistant" and isinstance(m.get("content"), list):
            text = "\n".join(b.get("text", "") for b in m["content"] if isinstance(b, dict) and b.get("type") == "text")
            if text.strip():
                msgs.append(("assistant", text.strip()))
    if not msgs:
        raise ChatImportError("no chat messages in this .jsonl (expected a Claude Code session)")
    return Conversation("c0", title or fallback, created, msgs)


def _plain(text: str, filename: str) -> Conversation:
    first = next((ln.strip("# ").strip() for ln in text.splitlines() if ln.strip()), "")
    title = Path(filename).stem if filename else first[:60] or "Pasted chat"
    return Conversation("c0", title, None, [("text", text)])


def pick(convs: list[Conversation], ids: list[str] | None) -> list[Conversation]:
    if not ids:
        return convs
    want = set(ids)
    out = [c for c in convs if c.id in want]
    if not out:
        raise ChatImportError("none of the selected conversations are in this file")
    return out


# --- the prompt ----------------------------------------------------------------------------------

def chunks(convs: list[Conversation], size: int | None = None) -> tuple[list[str], bool]:
    """The chats as prompt text, split into chunks of about `size` characters at message (or, for one long
    text, paragraph) boundaries. Assistant replies are cut short only when it doesn't all fit in one chunk.
    Returns the chunks and whether replies were cut."""
    size = size or CHUNK
    def blocks(cap: int | None) -> list[str]:
        out = []
        for c in convs:
            out.append(f"### 对话：{c.title}" + (f"（{c.created_at[:10]}）" if c.created_at else ""))
            for role, text in c.messages:
                if role == "user":
                    out.append("学生：" + _cut(text, USER_MAX))
                elif role == "assistant":
                    out.append("AI：" + (_cut(text, cap) if cap else text))
                else:  # plain text / PDF: one long block, split by paragraphs
                    out += _pieces(text, size)
        return out

    full = blocks(None)
    if sum(len(b) + 2 for b in full) <= size:
        return ["\n\n".join(full)], False
    out, cur, n = [], [], 0
    for b in blocks(ASSISTANT_MAX):
        if cur and n + len(b) > size:
            head = [cur.pop()] if cur[-1].startswith("### 对话：") else []  # a title stays with its messages
            if cur:
                out.append("\n\n".join(cur))
            cur, n = head, sum(len(h) + 2 for h in head)
        cur.append(b)
        n += len(b) + 2
    if cur:
        out.append("\n\n".join(cur))
    return out, True


def _pieces(text: str, size: int) -> list[str]:
    """A long text in pieces of at most `size` characters, split between paragraphs, else lines, else anywhere."""
    if len(text) <= size:
        return [text]
    out, cur = [], ""
    for para in re.split(r"(\n\s*\n)", text):
        while len(para) > size:  # one huge paragraph: cut at a line break if there is one
            cut = para.rfind("\n", 0, size)
            cut = cut if cut > size // 2 else size
            if cur:
                out.append(cur)
                cur = ""
            out.append(para[:cut])
            para = para[cut:]
        if len(cur) + len(para) > size:
            out.append(cur)
            cur = ""
        cur += para
    if cur.strip():
        out.append(cur)
    return [p.strip() for p in out if p.strip()]


def _cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + "…"


def student_text(convs: list[Conversation]) -> str:
    """What quotes are checked against: the student's own messages (all text when speakers are unknown)."""
    return "\n".join(t for c in convs for r, t in c.messages if r in ("user", "text"))


KEY_MIN = 8  # characters (normalized) for a line to identify a chat
MATCH_MIN = 0.3  # this share of the new chat's lines already imported: probably the same chat (or continued)


def _key(line: str) -> str | None:
    import hashlib
    n = _norm(re.sub(r"^(学生|AI)：", "", line.strip()))
    return hashlib.sha1(n.encode()).hexdigest()[:12] if len(n) >= KEY_MIN else None


def student_keys(conv: Conversation) -> list[str]:
    """Fingerprints of the lines the student wrote, to recognize the same chat imported again (§18.10)."""
    keys = {_key(ln) for r, t in conv.messages if r in ("user", "text") for ln in t.splitlines()}
    keys.discard(None)
    return sorted(keys)


def overlap(keys: list[str], transcript: str) -> float:
    """The share of `keys` (a new chat's student lines) found among the lines of an earlier import."""
    if not keys:
        return 0.0
    old = {_key(ln) for ln in transcript.splitlines()}
    return sum(k in old for k in keys) / len(keys)


def lectures_text(scope: Scope) -> tuple[str, dict[str, tuple[str, int]]]:
    """Each lecture of the course with its topics and pages, and label -> (course_id, slide count)."""
    lines, labels = [], {}
    for lec in scope.lectures:
        r = lec.reader
        n = r.slide_count()
        if r.course_id:
            labels[lec.label] = (r.course_id, n)
        lines.append(f"## {lec.label} · {r.title}（{n} 页）")
        tree = r.tree()
        if tree and tree.get("children"):
            for t in tree["children"]:
                ps = t.get("slides") or []
                span = f"第 {min(ps)}–{max(ps)} 页" if ps else ""
                lines.append(f"- {t.get('title', '')}（{span}）{t.get('summary', '')}".rstrip())
        else:
            for page, text, _ in r.texts()[:PAGE_LINES]:
                first = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
                if first:
                    lines.append(f"- 第 {page} 页：{first[:80]}")
    return "\n".join(lines) or "（这门课还没有讲次。lecture 和 page 一律填 null。）", labels


# --- the output ----------------------------------------------------------------------------------

_WHERE = {"lecture": {"type": ["string", "null"]}, "page": {"type": ["integer", "null"]},
          "context": {"type": ["string", "null"]}}
_OBJ = lambda props, req: {"type": "object", "properties": props, "required": req}  # noqa: E731
IMPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "studied": {"type": "array", "items": _OBJ(
            {"topic": {"type": "string"}, "lecture": {"type": ["string", "null"]},
             "pages": {"type": "array", "items": {"type": "integer"}}}, ["topic", "lecture", "pages"])},
        "weak": {"type": "array", "items": _OBJ(
            {"concept": {"type": "string"}, "why": {"type": "string"}, "quote": {"type": "string"}, **_WHERE},
            ["concept", "why", "quote", "context", "lecture", "page"])},
        "understood": {"type": "array", "items": _OBJ(
            {"concept": {"type": "string"}, "quote": {"type": "string"}, **_WHERE},
            ["concept", "quote", "context", "lecture", "page"])},
        "open": {"type": "array", "items": _OBJ(
            {"question": {"type": "string"}, "quote": {"type": "string"}, **_WHERE},
            ["question", "quote", "context", "lecture", "page"])},
    },
    "required": ["summary", "studied", "weak", "understood", "open"],
}
CLAIMS = (("weak", "concept"), ("understood", "concept"), ("open", "question"))


def _norm(s: str) -> str:
    s = s.casefold()
    s = re.sub(r"[\"'“”‘’「」『』`*_]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def quote_ok(quote: Any, haystack_norm: str, lines: set[str] | None = None) -> bool:
    """The quote is the student's own words: every piece between ellipses appears in what they wrote.
    A quote shorter than MIN_QUOTE (an answer like "b" or "33") only counts as a whole line the student
    wrote, and only when `lines` is given (the caller passes it when the claim says what was asked)."""
    if not isinstance(quote, str):
        return False
    pieces = [_norm(p) for p in re.split(r"…+|\.{3,}", quote)]
    pieces = [p for p in pieces if p]
    if not pieces:
        return False
    if sum(len(p) for p in pieces) < MIN_QUOTE:
        return lines is not None and len(pieces) == 1 and pieces[0] in lines
    return all(p in haystack_norm for p in pieces)


def problems(data: Any) -> list[str]:
    if not isinstance(data, dict):
        return ["输出必须是一个对象"]
    probs = [f"缺少 {k}" for k in ("studied", "weak", "understood", "open") if not isinstance(data.get(k), list)]
    if not isinstance(data.get("summary"), str):
        probs.append("缺少 summary")
    return probs


def clean(data: dict, student: str, labels: dict[str, tuple[str, int]]) -> tuple[dict, int]:
    """Keep claims backed by a verbatim quote; drop bad lecture / page references (the claim stays).
    Returns the cleaned data and how many claims were dropped for their quote."""
    hay = _norm(student)
    lines = {_norm(ln) for ln in student.splitlines() if ln.strip()}

    def where(item: dict) -> dict:
        lab = str(item.get("lecture") or "").strip().upper()
        lec = labels.get(lab)
        page = item.get("page")
        ok_page = lec is not None and isinstance(page, int) and not isinstance(page, bool) and 1 <= page <= lec[1]
        return {"lecture": lab if lec else None, "page": page if ok_page else None}

    out: dict[str, Any] = {"summary": str(data.get("summary") or "").strip(), "studied": []}
    for s in data.get("studied") or []:
        if not isinstance(s, dict) or not str(s.get("topic", "")).strip():
            continue
        lab = str(s.get("lecture") or "").strip().upper()
        lec = labels.get(lab)
        pages = sorted({p for p in s.get("pages") or [] if isinstance(p, int) and lec and 1 <= p <= lec[1]})
        out["studied"].append({"topic": str(s["topic"]).strip(), "lecture": lab if lec else None, "pages": pages})
    dropped, rejected = 0, []
    for sec, key in CLAIMS:
        out[sec] = []
        for item in data.get(sec) or []:
            if not isinstance(item, dict) or not str(item.get(key, "")).strip():
                continue
            ctx = item.get("context")
            if not quote_ok(item.get("quote"), hay, lines if isinstance(ctx, str) and ctx.strip() else None):
                dropped += 1
                rejected.append(str(item.get("quote"))[:200])
                continue
            kept = {key: str(item[key]).strip(), "quote": str(item["quote"]).strip(), **where(item)}
            kept["context"] = ctx.strip() if isinstance(ctx, str) and ctx.strip() else None
            if sec == "weak":
                kept["why"] = str(item.get("why") or "").strip()
            out[sec].append(kept)
    out["rejected"] = rejected  # quotes not found in what the student wrote (kept for diagnosis, §18.10)
    return out, dropped


def findings(parts: list[dict], import_id: str, labels: dict[str, tuple[str, int]]) -> list[dict[str, Any]]:
    """Claims as evidence bundles F1… for the profile update (one evidence row each), in the order of the
    chat: part by part, and within a part what the student found hard before what they understood."""
    out = []
    for data in parts:
        for kind, key, pol in (("weak", "concept", 1), ("open", "question", 1), ("understood", "concept", -1)):
            for item in data.get(kind, []):
                why = item.get("why", "")
                ctx = item.get("context")
                said = f"“{item['quote'][:120]}”" + (f"（{ctx[:120]}）" if ctx else "")
                note = (f"{why} — " if why else "") + said
                ev = {"kind": "chat", "lecture": labels[item["lecture"]][0] if item["lecture"] else None,
                      "page": item["page"], "ref": import_id, "polarity": pol, "note": note[:300]}
                out.append({"handle": f"F{len(out) + 1}", "kind": kind, "text": item[key], "why": why,
                            "known": None, "evidence": [ev]})
    return out


MERGE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "studied": IMPORT_SCHEMA["properties"]["studied"],
    },
    "required": ["summary", "studied"],
}


def parts_text(parts: list[dict]) -> str:
    blocks = []
    for i, d in enumerate(parts, 1):
        topics = "\n".join(f"- {x['topic']}（{x['lecture'] or 'null'}"
                           + (f"，第 {'、'.join(map(str, x['pages']))} 页" if x["pages"] else "") + "）"
                           for x in d["studied"])
        blocks.append(f"### 第 {i} 部分\n\n概况：{d['summary'] or '（无）'}\n\n学过的主题：\n{topics or '（无）'}")
    return "\n\n".join(blocks)


# --- the job -------------------------------------------------------------------------------------

# Claude providers where "haiku" names the cheap model; reading a chat uses it unless [llm.models] import is set.
CHEAP = {"claude": "haiku", "anthropic_api": "haiku"}
PARALLEL = 4  # parts of a long chat read at the same time


class ChatImporter:
    def __init__(self, profiler: Profiler, library: Path, model: str | None = None, read_model: str | None = None):
        self.profiler = profiler
        self.library = library
        self.model = model  # the profile update (the digest model)
        self.read_model = read_model  # reading the chat ([llm.models] import); None: CHEAP for the provider

    def reader_model(self) -> str | None:
        return self.read_model or CHEAP.get(getattr(self.profiler.tutor.provider, "name", ""))

    def start(self, folder: str, source: str, convs: list[Conversation], replace: list[str] | None = None) -> Job:
        from .profile import ProfileStore

        tutor = self.profiler.tutor
        d = self.profiler.folders.folder(folder)
        if d.resolve() == self.profiler.folders.root.resolve():
            raise ChatImportError("choose a course folder, not the library root")
        if self.profiler.folders.kind(d) == "group":
            raise ChatImportError("choose a course folder (this folder holds other folders)")
        replace = list(dict.fromkeys(replace or []))
        missing = set(replace) - {i["id"] for i in ProfileStore(d).imports()}
        if missing:
            raise ChatImportError(f"no import {', '.join(sorted(missing))} to replace in this folder")
        parts, cut = chunks(convs)
        if len(parts) > MAX_CHUNKS:
            raise ChatImportError(f"too long: about {len(parts)} parts of {CHUNK // 1000}k characters "
                                  f"(at most {MAX_CHUNKS}); choose fewer conversations")
        model = self.reader_model()

        async def read(job: Job, i: int, text: str, outline: str, student: str, labels: dict) -> tuple[dict, int]:
            n = len(parts)
            part = ("（以下是完整的对话。）" if n == 1 else
                    f"（对话很长，分成 {n} 部分分别读。这是第 {i} 部分，只根据这一部分判断。）") \
                + ("（AI 的回答被截短了。）" if cut else "")
            feedback = ""
            for _attempt in range(2):
                prompt = tutor.prompts.render("import-chat", language=tutor.language, folder=d.name, lectures=outline,
                                              chat=text, part=part, feedback=feedback)
                done = await tutor._stream(job, prompt, [], None, tutor.prompts.role(), json_schema=IMPORT_SCHEMA,
                                           cwd=tutor.workspace, model=model)
                probs = problems(done.data)
                if not probs:
                    data, dropped = clean(done.data, student, labels)
                    if dropped and not any(data[s] for s, _ in CLAIMS):
                        probs = [f"{dropped} 条结论的 quote 不是学生的原话（必须逐字从「学生：」后面复制）"]
                if not probs:
                    return data, dropped
                feedback = "## 上一次的结果有问题，请修正后重新输出\n\n" + "\n".join(f"- {p}" for p in probs)
            raise ValueError(f"The model's answer was malformed twice (part {i} of {n}); try again")

        async def run(job: Job) -> None:
            import asyncio

            with Scope(self.library, folder) as scope:
                outline, labels = lectures_text(scope)
            student = student_text(convs)
            n = len(parts)
            gate = asyncio.Semaphore(PARALLEL)
            finished = 0

            async def one(i: int, text: str) -> tuple[dict, int]:
                nonlocal finished
                async with gate:
                    out = await read(_Quiet(job), i, text, outline, student, labels)
                finished += 1
                job.emit({"type": "phase", "phase": "read", "part": finished, "parts": n})
                return out

            job.emit({"type": "phase", "phase": "read", "part": 0, "parts": n})
            results = await asyncio.gather(*(one(i, t) for i, t in enumerate(parts, 1)))
            datas = [r[0] for r in results]
            dropped = sum(r[1] for r in results)
            summary, studied = datas[0]["summary"], datas[0]["studied"]
            if n > 1:  # one short call merges the parts' summaries and topics
                job.emit({"type": "phase", "phase": "merge"})
                done = await tutor._stream(
                    _Quiet(job), tutor.prompts.render("import-merge", language=tutor.language, lectures=outline,
                                                      parts=parts_text(datas)),
                    [], None, tutor.prompts.role(), json_schema=MERGE_SCHEMA, cwd=tutor.workspace, model=model)
                merged = done.data if isinstance(done.data, dict) else {}
                summary = str(merged.get("summary") or "").strip() or " ".join(x["summary"] for x in datas)
                studied = clean({"studied": merged.get("studied") or []}, "", labels)[0]["studied"] \
                    or [x for dd in datas for x in dd["studied"]]
            data = {"summary": summary, "studied": studied,
                    **{sec: [x for dd in datas for x in dd[sec]] for sec, _ in CLAIMS},
                    "rejected": [q for dd in datas for q in dd.get("rejected", [])]}
            title = convs[0].title if len(convs) == 1 else f"{convs[0].title} (+{len(convs) - 1})"
            store = ProfileStore(d)
            for old in replace:  # the chat was read: now drop the earlier import of it (and what only it supported)
                store.delete_import(old, trigger="import")
            iid = store.add_import(title=title, source=source, conversations=len(convs), summary=summary,
                                   data={**data, "dropped": dropped, "parts": n, "replaced": replace},
                                   transcript="\n\n".join(parts), model=model)
            found = findings(datas, iid, labels)
            job.emit({"type": "phase", "phase": "profile"})
            profile = None
            try:
                profile = await self.profiler.update(job, d, "import", found, source="chat")
            except Exception as e:  # noqa: BLE001 — the import is saved; its evidence waits for "organize"
                with store.change("import") as ed:
                    for f in found:
                        for ev in f["evidence"]:
                            if ev["polarity"] > 0:
                                ed.add_pending({**ev, "note": f"{f['text']} — {ev['note']}"[:300]})
                job.emit({"type": "phase", "phase": "profile_failed", "message": str(e)})
            job.emit({"type": "done", "import": {"id": iid, "title": title, "summary": summary, "studied": studied,
                                                 "found": len(found), "dropped": dropped, "parts": n,
                                                 "model": model, "replaced": replace},
                      "profile": profile})

        jid = self.profiler.job_id(folder)
        return tutor.jobs.submit(jid, "chat_import", jid, run, {"folder": folder})


class _Quiet:
    """A job view for calls running side by side: their streamed text would interleave, so only phases and
    usage pass through."""

    def __init__(self, job: Job):
        self.job = job

    def emit(self, ev: dict) -> None:
        if ev.get("type") not in ("delta", "reset", "tool"):
            self.job.emit(ev)

    def __getattr__(self, name: str):
        return getattr(self.job, name)
