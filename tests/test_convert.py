"""PowerPoint → PDF through LibreOffice (convert.py), with a stand-in `soffice` script."""

import stat
import sys
from pathlib import Path

import pytest
from make_pdfs import make_deck

from gloss import convert
from gloss.convert import ConvertError, to_pdf


def fake_soffice(tmp: Path, body: str) -> str:
    """A script that takes soffice's arguments; `body` runs with $OUT (the --outdir) and $SRC set."""
    s = tmp / "soffice"
    s.write_text(f"""#!{sys.executable}
import sys, pathlib, shutil
args = sys.argv[1:]
OUT = pathlib.Path(args[args.index('--outdir') + 1]); SRC = pathlib.Path(args[-1])
assert '--headless' in args and args[args.index('--convert-to') + 1] == 'pdf'
assert any(a.startswith('-env:UserInstallation=file:') for a in args)
OUT.mkdir(parents=True, exist_ok=True)
{body}
""")
    s.chmod(s.stat().st_mode | stat.S_IEXEC)
    return str(s)


def test_converts(tmp_path):
    pdf = tmp_path / "deck.pdf"
    pdf.write_bytes(make_deck())
    soffice = fake_soffice(tmp_path, f"assert SRC.read_bytes() == b'PPTX'\nshutil.copy({str(pdf)!r}, OUT / (SRC.stem + '.pdf'))")
    assert to_pdf(b"PPTX", ".pptx", soffice) == pdf.read_bytes()


def test_failure_carries_the_message(tmp_path):
    soffice = fake_soffice(tmp_path, "print('Error: source file could not be loaded', file=sys.stderr)")
    with pytest.raises(ConvertError, match="could not be loaded"):
        to_pdf(b"PPTX", ".pptx", soffice)


def test_no_libreoffice(monkeypatch):
    monkeypatch.setattr(convert, "find_soffice", lambda: None)
    with pytest.raises(ConvertError, match="LibreOffice"):
        to_pdf(b"PPTX", ".pptx")


def test_server_imports_pptx(env, monkeypatch, tmp_path):  # noqa: F811
    client, _, _ = env
    pdf = tmp_path / "deck.pdf"
    pdf.write_bytes(make_deck())
    soffice = fake_soffice(tmp_path, f"shutil.copy({str(pdf)!r}, OUT / (SRC.stem + '.pdf'))")
    monkeypatch.setattr(convert, "find_soffice", lambda: soffice)
    r = client.post("/api/courses/import", files={"file": ("Lecture 3.pptx", b"PPTX", "application/octet-stream")})
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["title"] == "Lecture 3" and c["slide_count"] == 3 and c["path"].endswith("Lecture 3.gls")


def test_server_pptx_without_libreoffice(env, monkeypatch):  # noqa: F811
    client, _, tmp = env
    monkeypatch.setattr(convert, "find_soffice", lambda: None)
    r = client.post("/api/courses/import", files={"file": ("x.pptx", b"PPTX", "application/octet-stream")})
    assert r.status_code == 422 and "LibreOffice" in r.json()["detail"]
    assert not list((tmp / "lib").glob("*.gls"))


from test_server import env  # noqa: E402,F401  (fixture)
