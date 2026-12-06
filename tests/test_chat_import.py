"""Importing earlier study chats into the study profile (DESIGN.md §18)."""

import io
import json
import sqlite3
import zipfile

import pytest
from test_profile import app  # noqa: F401  (fixture)
from test_course_tools import library  # noqa: F401  (fixture)
from test_server import sse

from gloss.chat_import import (ChatImportError, Conversation, clean, findings, parse, pick, quote_ok, chunks,
                               _norm)
from gloss.profile import ProfileStore

CLAUDE_AI = [{
    "uuid": "u1", "name": "Attention questions", "created_at": "2026-10-01T09:00:00Z",
    "chat_messages": [
        {"sender": "human", "text": "为什么 attention 要除以 sqrt(d)？我不太懂方差那部分", "content": []},
        {"sender": "assistant", "text": "", "content": [{"type": "text", "text": "因为点积的方差随 d 增长。"}]},
        {"sender": "human", "text": "", "content": [{"type": "text", "text": "哦懂了，所以是为了让 softmax 不饱和"}]},
    ]}, {"uuid": "u2", "name": "", "chat_messages": []}]

CHATGPT = [{
    "title": "Bayes", "create_time": 1759309200.0, "current_node": "n3",
    "mapping": {
        "root": {"id": "root", "message": None, "parent": None, "children": ["n1"]},
        "n1": {"id": "n1", "parent": "root", "children": ["n2"], "message": {
            "author": {"role": "system"}, "content": {"content_type": "text", "parts": ["sys"]}}},
        "n2": {"id": "n2", "parent": "n1", "children": ["n3", "x"], "message": {
            "author": {"role": "user"}, "content": {"content_type": "text", "parts": ["What is a prior?"]}}},
        "x": {"id": "x", "parent": "n2", "children": [], "message": {
            "author": {"role": "assistant"}, "content": {"content_type": "text", "parts": ["abandoned branch"]}}},
        "n3": {"id": "n3", "parent": "n2", "children": [], "message": {
            "author": {"role": "assistant"}, "content": {"content_type": "text", "parts": ["Belief before data."]}}},
    }}]

# The structure of a real Claude Code session (~/.claude/projects/<project>/<id>.jsonl), contents made up.
CLAUDE_CODE = [
    {"type": "permission-mode", "permissionMode": "auto"},
    {"type": "user", "message": {"role": "user", "content": "<command-name>/clear</command-name>"}},
    {"type": "user", "isMeta": True, "message": {"role": "user", "content": [{"type": "text", "text": "meta"}]}},
    {"type": "user", "message": {"role": "user", "content": "explain positional encoding<system-reminder>x</system-reminder>"},
     "timestamp": "2026-10-02T10:00:00Z"},
    {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "hmm"}]}},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {}}]}},
    {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "file"}]}},
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "It adds sin/cos of the position."}]}},
    {"type": "ai-title", "aiTitle": "Positional encoding", "sessionId": "s"},
]


def jsonl(lines):
    return "\n".join(json.dumps(x) for x in lines).encode()


def test_parse_claude_ai_export_and_zip():
    src, convs = parse(json.dumps(CLAUDE_AI).encode(), "conversations.json")
    assert src == "claude.ai" and len(convs) == 1  # the empty one is skipped
    (c,) = convs
    assert c.id == "c0" and c.title == "Attention questions"
    assert [r for r, _ in c.messages] == ["user", "assistant", "user"] and c.messages[1][1].startswith("因为")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("export/users.json", "[]")
        z.writestr("export/conversations.json", json.dumps(CLAUDE_AI))
    assert parse(buf.getvalue(), "data.zip")[1][0].title == "Attention questions"


def test_parse_chatgpt_follows_the_current_branch():
    src, (c,) = parse(json.dumps(CHATGPT).encode(), "conversations.json")
    assert src == "chatgpt" and c.title == "Bayes" and c.created_at.startswith("2025-10-01")
    assert c.messages == [("user", "What is a prior?"), ("assistant", "Belief before data.")]


def test_parse_claude_code_session():
    src, (c,) = parse(jsonl(CLAUDE_CODE), "abc.jsonl")
    assert src == "claude-code" and c.title == "Positional encoding"
    assert c.messages == [("user", "explain positional encoding"), ("assistant", "It adds sin/cos of the position.")]


def test_parse_plain_text_and_errors():
    src, (c,) = parse("# Notes\nI was confused by Bayes".encode(), "")
    assert src == "text" and c.messages[0][0] == "text" and c.title == "Notes"
    for bad, name in ((b"", ""), (b"{\"a\": 1}", "x.json"), (b"PK\x03\x04junk", "x.zip"), (b"[1, 2]", "x.json")):
        with pytest.raises(ChatImportError):
            parse(bad, name)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("other.json", "[]")
    with pytest.raises(ChatImportError, match="conversations.json"):
        parse(buf.getvalue(), "x.zip")


def test_pick_and_chunks():
    convs = [Conversation("c0", "a", None, [("user", "q" * 50), ("assistant", "A" * 3000)]),
             Conversation("c1", "b", None, [("user", "r" * 800), ("assistant", "B" * 100)])]
    assert [c.id for c in pick(convs, ["c1"])] == ["c1"] and pick(convs, None) == convs
    with pytest.raises(ChatImportError):
        pick(convs, ["c9"])
    (full,), cut = chunks(convs, size=10_000)  # fits: nothing is cut
    assert not cut and "A" * 3000 in full and "学生：" + "q" * 50 in full
    parts, cut = chunks(convs, size=1000)  # doesn't: replies cut to 800, split at message boundaries, in order
    assert cut and len(parts) == 2 and len(parts[0]) <= 1000
    assert "A" * 800 + "…" in parts[0] and "A" * 801 not in parts[0]
    assert parts[1].startswith("### 对话：b\n\n学生：" + "r" * 800) and parts[1].endswith("B" * 100)


def test_chunks_split_one_long_text_by_paragraphs():
    paras = [f"para {i} " + "x" * 300 for i in range(20)]
    (text,), _ = chunks([Conversation("c0", "t", None, [("text", "\n\n".join(paras))])], size=100_000)
    assert "para 19" in text
    parts, cut = chunks([Conversation("c0", "t", None, [("text", "\n\n".join(paras))])], size=1000)
    assert all(len(p) <= 1000 + 20 for p in parts)  # a title may ride along
    joined = "\n\n".join(parts)
    assert all(p in joined for p in paras)  # nothing lost, no paragraph cut in two
    huge, _ = chunks([Conversation("c0", "t", None, [("text", "y" * 2500)])], size=1000)
    assert [len(p) for p in huge] == [len("### 对话：t") + 2 + 1000, 1000, 500]


def test_parse_pdf_drops_headers_and_footers(tmp_path):
    import pymupdf
    doc = pymupdf.open()
    for i in range(1, 5):
        page = doc.new_page()
        page.insert_text((40, 40), "claude.ai/share/abc  12/6/26, 3:00 PM")
        for j in range(8):  # body lines; one repeats on every page (modulo digits) but is not at an edge
            page.insert_text((40, 120 + 20 * j), f"Why is the mask -inf? question {i}" if j == 4 else f"line {i}.{j} " + "ab"[j % 2] * (i + j))
        page.insert_text((40, 800), f"{i}/4")
    doc.set_metadata({"title": "Attention chat"})
    src, (c,) = parse(doc.tobytes(), "chat.pdf")
    assert src == "pdf" and c.title == "Attention chat" and c.messages[0][0] == "text"
    text = c.messages[0][1]
    assert text.count("Why is the mask -inf?") == 4 and "line 2.0" in text and "line 3.7" in text and "claude.ai/share" not in text and "/4" not in text
    blank = pymupdf.open()
    blank.new_page()
    with pytest.raises(ChatImportError, match="no text"):
        parse(blank.tobytes(), "scan.pdf")
    with pytest.raises(ChatImportError, match="not a readable PDF"):
        parse(b"%PDF-1.4 junk", "x.pdf")


def test_quotes_must_be_the_students_words():
    hay = _norm("为什么 attention 要除以 sqrt(d)？我不太懂方差那部分\nWhat is a PRIOR?")
    assert quote_ok("我不太懂方差那部分", hay)
    assert quote_ok("“what is a   prior”", hay)
    assert quote_ok("为什么 attention…方差那部分", hay)
    assert not quote_ok("我完全不懂", hay) and not quote_ok("懂", hay) and not quote_ok(None, hay)
    assert not quote_ok("为什么 attention…编造的", hay)


def test_clean_keeps_backed_claims_and_fixes_places():
    labels = {"L1": ("cid1", 3)}
    data = {"summary": " s ", "studied": [{"topic": "QKV", "lecture": "l1", "pages": [1, 9]},
                                          {"topic": "x", "lecture": "L7", "pages": [1]}],
            "weak": [{"concept": "√d", "why": "asked twice", "quote": "我不太懂方差那部分", "lecture": "L1", "page": 2},
                     {"concept": "made up", "why": "", "quote": "never said", "lecture": "L1", "page": 1}],
            "understood": [{"concept": "softmax", "quote": "所以是为了让 softmax 不饱和", "lecture": "L1", "page": 9}],
            "open": [{"question": "q?", "quote": "我不太懂方差", "lecture": "L5", "page": 1}]}
    out, dropped = clean(data, "我不太懂方差那部分\n哦懂了，所以是为了让 softmax 不饱和", labels)
    assert dropped == 1 and out["summary"] == "s"
    assert out["studied"] == [{"topic": "QKV", "lecture": "L1", "pages": [1]}, {"topic": "x", "lecture": None, "pages": []}]
    assert out["weak"] == [{"concept": "√d", "quote": "我不太懂方差那部分", "lecture": "L1", "page": 2, "context": None,
                            "why": "asked twice"}]
    assert out["understood"][0]["page"] is None and out["understood"][0]["lecture"] == "L1"
    assert out["open"][0]["lecture"] is None
    fs = findings([out], "I1", labels)
    assert [(f["handle"], f["kind"]) for f in fs] == [("F1", "weak"), ("F2", "open"), ("F3", "understood")]
    assert fs[0]["evidence"] == [{"kind": "chat", "lecture": "cid1", "page": 2, "ref": "I1", "polarity": 1,
                                  "note": "asked twice — “我不太懂方差那部分”"}]
    assert fs[2]["evidence"][0]["polarity"] == -1 and fs[1]["evidence"][0]["lecture"] is None


def test_v1_profile_migrates(tmp_path):
    conn = sqlite3.connect(tmp_path / "study.glossp")
    from gloss.profile import _v0_to_v1
    _v0_to_v1(conn)
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('schema_version', '1')")
    conn.commit()
    conn.close()
    st = ProfileStore(tmp_path)
    assert st.imports() == []  # read-only: no migration, no error
    iid = st.add_import(title="t", source="text", conversations=1, summary="s", data={}, transcript="x", model=None)
    assert iid == "I1" and st.imports()[0]["title"] == "t"


# --- the whole job, through the API ---

def test_api_import_fills_profile_then_delete(app):  # noqa: F811
    client, provider, root, cid = app
    files = {"file": ("conversations.json", json.dumps(CLAUDE_AI).encode(), "application/json")}
    pv = client.post("/api/library/chat-import/preview", files=files).json()
    assert pv["source"] == "claude.ai" and pv["conversations"][0]["id"] == "c0" and pv["conversations"][0]["messages"] == 3

    # root and group folders can't hold a profile
    assert client.post("/api/library/chat-import", files=files, data={"folder": ""}).status_code == 422
    assert client.post("/api/library/chat-import", files=files, data={"folder": "CMU"}).status_code == 422
    assert client.post("/api/library/chat-import", data={"folder": "CMU/ML"}).status_code == 422

    result = {"summary": "Studied scaled dot-product attention.",
              "studied": [{"topic": "Scaling", "lecture": "L1", "pages": [1]}],
              "weak": [{"concept": "Variance of QK", "why": "said so", "quote": "我不太懂方差那部分", "lecture": "L1",
                        "page": 1}],
              "understood": [{"concept": "softmax saturation", "quote": "为了让 softmax 不饱和", "lecture": None,
                              "page": None}],
              "open": []}
    provider.structured = [result, {"ops": [{"op": "add", "concept": "Variance of QK", "summary": "why √d",
                                             "evidence": ["F1"]}]}]
    r = client.post("/api/library/chat-import", files=files, data={"folder": "CMU/ML", "ids": '["c0"]'})
    assert r.status_code == 200, r.text
    evs = sse(client, r.json()["job"]["id"])
    done = evs[-1]
    assert done["type"] == "done", evs
    assert done["import"]["id"] == "I1" and done["import"]["found"] == 2 and done["profile"]["changes"][0]["op"] == "add"
    read, upd = provider.calls[-2].prompt, provider.calls[-1].prompt
    assert "## L1 · Attention（3 页）" in read and "- 缩放点积（第 1–2 页）QKV" in read and "## L2 · Transformers" in read
    assert "学生：为什么 attention 要除以 sqrt(d)？" in read and "AI：因为点积的方差" in read
    assert "## 新证据：学生之前在别的 AI 应用里学习的对话" in upd
    assert "- F1 [weak] Variance of QK：said so（第 1 页、said so — “我不太懂方差那部分”）" in upd
    assert "- F2 [understood] softmax saturation：（“为了让 softmax 不饱和”）" in upd

    prof = client.get("/api/library/profile", params={"folder": "CMU/ML"}).json()
    (w,) = prof["weak_points"]
    assert w["evidence"][0] | {"id": 0, "created_at": ""} == {
        "id": 0, "kind": "chat", "lecture": cid, "page": 1, "ref": "I1", "polarity": 1, "created_at": "",
        "note": "said so — “我不太懂方差那部分”"}
    (imp,) = prof["imports"]
    assert imp["id"] == "I1" and imp["source"] == "claude.ai" and imp["summary"].startswith("Studied")
    assert "transcript" not in imp and prof["revisions"][0]["trigger"] == "import"

    # the weak point now reaches explanations, like any other (§15.5)
    from gloss.profile import Profiler  # noqa: F401
    assert client.get("/api/library", params={"path": "CMU/ML"}).json()["has_study"]

    # deleting the import takes its evidence with it, and the weak point only it supported
    prof = client.delete("/api/library/profile/imports/I1", params={"folder": "CMU/ML"}).json()
    assert prof["imports"] == [] and prof["weak_points"] == []
    assert client.delete("/api/library/profile/imports/I1", params={"folder": "CMU/ML"}).status_code == 404


def test_api_import_retries_invented_quotes_and_falls_back_to_pending(app):  # noqa: F811
    client, provider, root, cid = app
    bad = {"summary": "s", "studied": [], "understood": [], "open": [],
           "weak": [{"concept": "c", "why": "w", "quote": "something never said", "lecture": None, "page": None}]}
    good = {**bad, "weak": [{**bad["weak"][0], "quote": "I was confused by Bayes"}]}
    provider.structured = [bad, good, RuntimeError("update failed")]
    r = client.post("/api/library/chat-import", data={"text": "I was confused by Bayes rule", "folder": "CMU/Stats"})
    evs = sse(client, r.json()["job"]["id"])
    assert evs[-1]["type"] == "done", evs
    assert "quote 不是学生的原话" in provider.calls[1].prompt
    assert any(e.get("phase") == "profile_failed" for e in evs)
    prof = client.get("/api/library/profile", params={"folder": "CMU/Stats"}).json()
    assert prof["weak_points"] == [] and prof["pending"][0]["kind"] == "chat" and prof["pending"][0]["ref"] == "I1"
    assert prof["imports"][0]["source"] == "text"


def test_api_long_chat_is_read_in_parallel_parts_with_a_cheap_model(app, monkeypatch):  # noqa: F811
    import gloss.chat_import as ci
    client, provider, root, cid = app
    monkeypatch.setattr(ci, "CHUNK", 400)
    provider.name = "claude"  # no [llm.models] import: haiku reads, the digest model updates the profile
    text = "\n\n".join(f"Paragraph {i}: " + ("I do not get the mask" if i == 1 else "now I see why -inf") + " " + "z" * 300
                       for i in range(3))
    pv = client.post("/api/library/chat-import/preview", data={"text": text}).json()
    assert pv["chunk"] == 400 and pv["model"] == "haiku"
    first = {"summary": "Stuck on masking.", "studied": [{"topic": "Masking", "lecture": "L1", "pages": [1]}],
             "weak": [{"concept": "Mask value", "why": "said so", "quote": "I do not get the mask", "context": None,
                       "lecture": None, "page": None}], "understood": [], "open": []}
    second = {"summary": "Understood masking.", "studied": [{"topic": "Masking again", "lecture": "L1", "pages": [3]}],
              "weak": [], "open": [],
              "understood": [{"concept": "Mask value", "quote": "now I see why -inf", "context": "why -inf, not 0?",
                              "lecture": None, "page": None}]}
    empty = {"summary": "", "studied": [], "weak": [], "understood": [], "open": []}
    merged = {"summary": "Stuck on masking, then understood it.",
              "studied": [{"topic": "Masking", "lecture": "L1", "pages": [1, 3]}, {"topic": "bad", "lecture": "L9", "pages": [1]}]}
    provider.structured = [first, second, empty, merged, {"ops": [{"op": "add", "concept": "Mask value",
                                                                   "evidence": ["F1", "F2"]}]}]
    evs = sse(client, client.post("/api/library/chat-import", data={"text": text, "folder": "CMU/ML"}).json()["job"]["id"])
    done = evs[-1]
    assert done["type"] == "done", evs
    assert [(e["part"], e["parts"]) for e in evs if e.get("phase") == "read"] == [(0, 3), (1, 3), (2, 3), (3, 3)]
    assert any(e.get("phase") == "merge" for e in evs) and not any(e["type"] == "delta" for e in evs)
    reads, merge, update = provider.calls[-5:-2], provider.calls[-2], provider.calls[-1]
    assert [c.model for c in reads + [merge]] == ["haiku"] * 4 and update.model is None
    assert "这是第 2 部分" in reads[1].prompt and "Paragraph 1" in reads[1].prompt and "Paragraph 1" not in reads[0].prompt
    assert "### 第 1 部分\n\n概况：Stuck on masking." in merge.prompt and "- Masking again（L1，第 3 页）" in merge.prompt
    imp = done["import"]
    assert imp["parts"] == 3 and imp["found"] == 2 and imp["summary"] == "Stuck on masking, then understood it."
    assert imp["studied"] == [{"topic": "Masking", "lecture": "L1", "pages": [1, 3]}, {"topic": "bad", "lecture": None, "pages": []}]
    assert "- F1 [weak] Mask value" in update.prompt and "- F2 [understood] Mask value" in update.prompt
    assert "“now I see why -inf”（why -inf, not 0?）" in update.prompt
    prof = client.get("/api/library/profile", params={"folder": "CMU/ML"}).json()
    assert prof["weak_points"][0]["status"] == "improving"  # stuck, then understood, in the same chat


def test_api_reimport_replaces_the_earlier_one(app):  # noqa: F811
    """Same chat = same content (not the same title); replacing is the student's choice (§18.10)."""
    client, provider, root, cid = app
    claim = lambda q: {"summary": "s", "studied": [], "understood": [], "open": [],  # noqa: E731
                       "weak": [{"concept": "c", "why": "w", "quote": q, "context": None, "lecture": None, "page": None}]}
    provider.structured = [claim("confused by Bayes"), {"ops": [{"op": "add", "concept": "Bayes", "evidence": ["F1"]}]}]
    sse(client, client.post("/api/library/chat-import", data={"text": "I was confused by Bayes rule",
                                                             "folder": "CMU/Stats"}).json()["job"]["id"])
    provider.structured = [claim("I was confused"), {"ops": [{"op": "add", "concept": "Bayes rule", "evidence": ["F1"]}]}]
    assert client.post("/api/library/chat-import", data={"text": "x", "folder": "CMU/Stats", "replace": '["I9"]'}).status_code == 422
    evs = sse(client, client.post("/api/library/chat-import", data={"text": "I was confused by Bayes rule",
                                                                   "folder": "CMU/Stats", "replace": '["I1"]'}).json()["job"]["id"])
    assert evs[-1]["import"]["replaced"] == ["I1"]
    prof = client.get("/api/library/profile", params={"folder": "CMU/Stats"}).json()
    assert [i["id"] for i in prof["imports"]] == ["I2"]
    # the old import's weak point is gone with it (W1 had nothing else); the new one stands alone
    assert [(w["id"], w["concept"], [e["ref"] for e in w["evidence"]]) for w in prof["weak_points"]] == [("W2", "Bayes rule", ["I2"])]
    assert "W1" not in provider.calls[-1].prompt  # the update never saw the replaced weak point

    # matching is by content: the same chat continued matches, a different chat with the same title doesn't
    keys = lambda text: client.post("/api/library/chat-import/preview", data={"text": text}).json()["conversations"][0]["keys"]  # noqa: E731
    match = lambda text: client.post("/api/library/chat-import/match",  # noqa: E731
                                     json={"folder": "CMU/Stats", "keys": keys(text)}).json()["matches"]
    assert [(m["id"], m["overlap"]) for m in match("I was confused by Bayes rule\nand then priors made sense")] == [("I2", 0.5)]
    assert match("A totally different chat\nabout likelihoods") == []


def test_deleting_an_import_keeps_what_the_student_set(tmp_path):
    st = ProfileStore(tmp_path)
    iid = st.add_import(title="t", source="text", conversations=1, summary="", data={}, transcript="", model=None)
    ev = {"kind": "chat", "lecture": None, "page": None, "ref": iid, "polarity": 1, "note": ""}
    with st.change("import") as ed:
        for c in ("a", "b", "c"):
            ed.attach(ed.add(c, ""), ev)
        ed.attach("W3", {**ev, "kind": "quiz", "ref": "q1"})
        ed.set_status("W2", "resolved", pin=True)
    st.delete_import(iid)
    assert [(w["id"], len(w["evidence"])) for w in st.weak_points()] == [("W2", 0), ("W3", 1)]


def test_too_long_is_refused(app, monkeypatch):  # noqa: F811
    import gloss.chat_import as ci
    client, provider, root, cid = app
    monkeypatch.setattr(ci, "CHUNK", 100)
    r = client.post("/api/library/chat-import", data={"text": "x " * 3000, "folder": "CMU/ML"})
    assert r.status_code == 422 and "too long" in r.text


def test_understood_in_a_chat_moves_one_step(tmp_path):
    from gloss.profile import ProfileStore, apply_ops
    st = ProfileStore(tmp_path)
    bad = {"kind": "chat", "lecture": None, "page": None, "ref": "I1", "polarity": 1, "note": "stuck"}
    good = {**bad, "polarity": -1, "note": "got it"}
    with st.change("import") as ed:
        apply_ops(ed, [{"op": "add", "concept": "mask", "evidence": ["F1", "F2"]}], {"F1": [bad], "F2": [good]}, {})
    assert st.weak_points()[0]["status"] == "improving"
    with st.change("import") as ed:  # two more "understood" in one import: still one step (improving -> resolved)
        apply_ops(ed, [{"op": "attach", "id": "W1", "evidence": ["F1", "F2"]}],
                  {"F1": [{**good, "ref": "I2"}], "F2": [{**good, "ref": "I2", "note": "again"}]}, {})
    assert st.weak_points()[0]["status"] == "resolved"


def test_parse_pdf_finds_the_students_bubbles():
    """Chat apps print the student's messages as boxes on the right (seen in a real Claude.ai print)."""
    import pymupdf
    doc = pymupdf.open()
    for i in range(1, 4):
        page = doc.new_page()  # 612 wide
        page.insert_text((46, 30), "claude.ai/chat/abc")
        for j in range(3):  # a real page is full: the edges are other text
            page.insert_text((46, 50 + 15 * j), f"intro {i}-{j} " + "x" * (i * 3 + j))
            page.insert_text((46, 700 + 15 * j), f"outro {i}-{j} " + "y" * (i * 3 + j))
        page.insert_text((46, 100), f"Claude explains topic {i}.")
        page.insert_text((46, 115), "More explanation here.")
        page.draw_rect(pymupdf.Rect(356, 140, 569, 190), color=None, fill=(1, 1, 1))
        page.insert_text((369, 155), f"student question {i}")
        page.insert_text((369, 175), "second line")
        page.insert_text((46, 220), f"Claude answers {i}.")
        page.insert_text((280, 780), f"{i}/3")
    src, (c,) = parse(doc.tobytes(), "chat.pdf")
    assert src == "pdf"
    assert c.messages[1:3] == [("user", "student question 1\nsecond line"),
                               ("assistant", "Claude answers 1.\n" + "\n".join(f"outro 1-{j} " + "y" * (3 + j) for j in range(3))
                                + "\n" + "\n".join(f"intro 2-{j} " + "x" * (6 + j) for j in range(3))
                                + "\nClaude explains topic 2.\nMore explanation here.")]
    assert c.messages[0][1].endswith("Claude explains topic 1.\nMore explanation here.")
    assert sum(r == "user" for r, _ in c.messages) == 3 and not any("claude.ai/chat" in t for _, t in c.messages)


def test_short_answers_count_only_as_whole_lines_with_context():
    student = "c\na\nb\n33， 20\nI think the answer is b"
    item = lambda q, ctx: {"concept": "x", "why": "", "quote": q, "context": ctx, "lecture": None, "page": None}  # noqa: E731
    data = {"summary": "", "studied": [], "understood": [], "open": [],
            "weak": [item("b", "Q3: which key signs?"), item("b", None), item("d", "Q4"), item("33， 20", None),
                     item("33,20", "DH values")]}
    out, dropped = clean(data, student, {})
    assert [x["quote"] for x in out["weak"]] == ["b", "33， 20"] and dropped == 3
    assert out["rejected"] == ["b", "d", "33,20"]
