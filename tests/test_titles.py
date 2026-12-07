"""PDF metadata titles that name nothing ("Slide 1" from PowerPoint…) never become the lecture's title; renaming a
lecture renames its title too."""

import sqlite3

import pytest
from make_pdfs import make_deck
from test_server import env  # noqa: F401  (fixture)

from gloss.folders import peek
from gloss.store import junk_title


@pytest.mark.parametrize("t", ["Slide 1", "slide1", "幻灯片 1", "PowerPoint Presentation", "PowerPoint 演示文稿",
                               "Presentation1", "Microsoft PowerPoint - Lecture3.pptx", "Microsoft Word - notes.docx",
                               "lec3.pptx", "Untitled", "无标题", "1", "  ", "Title"])
def test_junk(t):
    assert junk_title(t)


@pytest.mark.parametrize("t", ["Android", "Slides for Lecture 3", "Distributed Systems: Naming", "P2P-Systems",
                               "Lecture 1", "注意力机制", "Slide Rules of Thumb", "Presentation Skills"])
def test_real(t):
    assert not junk_title(t)


def test_import_ignores_slide_1(env):  # noqa: F811
    client, _, _ = env
    r = client.post("/api/courses/import", files={"file": ("Android.pdf", make_deck(title="Slide 1"), "application/pdf")})
    assert r.json()["title"] == "Android"
    r = client.post("/api/courses/import", files={"file": ("x.pdf", make_deck(title="Naming"), "application/pdf")})
    assert r.json()["title"] == "Naming"  # a real metadata title still wins


def test_older_import_shows_the_file_name(env):  # noqa: F811
    client, _, tmp = env
    client.post("/api/courses/import", files={"file": ("Android.pdf", make_deck(), "application/pdf")})
    f = tmp / "lib/Android.gls"
    conn = sqlite3.connect(f)
    conn.execute("UPDATE meta SET value = 'Slide 1' WHERE key = 'title'")
    conn.commit()
    conn.close()
    assert peek(f)["title"] == "Android"


def test_rename_renames_the_title(env):  # noqa: F811
    client, _, tmp = env
    c = client.post("/api/courses/import", files={"file": ("Android.pdf", make_deck(title="Naming"), "application/pdf")}).json()
    r = client.post("/api/library/rename", json={"path": "Android.gls", "name": "Android Security"})
    assert r.status_code == 200 and r.json()["path"] == "Android Security.gls"
    [lec] = client.get("/api/library").json()["lectures"]
    assert lec["title"] == "Android Security"
    reopened = client.post("/api/courses/open", json={"path": str(tmp / "lib/Android Security.gls")}).json()
    assert reopened["title"] == "Android Security" and reopened["id"] == c["id"]
