"""PowerPoint slides → PDF, so they can be ingested like any other deck (DESIGN.md §5.1).

Rendering .pptx faithfully needs an office suite; Gloss uses LibreOffice in headless mode (free, every platform).
Keynote / PowerPoint automation was tried and rejected: they open windows and can stall on a dialog."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SLIDE_SUFFIXES = (".pptx", ".ppt", ".odp")
TIMEOUT = 300  # s; a long deck with many images takes a while on the first run


class ConvertError(Exception):
    pass


def find_soffice() -> str | None:
    for name in ("soffice", "libreoffice"):
        if p := shutil.which(name):
            return p
    candidates = {
        "darwin": ["/Applications/LibreOffice.app/Contents/MacOS/soffice",
                   str(Path.home() / "Applications/LibreOffice.app/Contents/MacOS/soffice")],
        "win32": [os.path.expandvars(r"%ProgramFiles%\LibreOffice\program\soffice.exe"),
                  os.path.expandvars(r"%ProgramFiles(x86)%\LibreOffice\program\soffice.exe")],
    }.get(sys.platform, ["/usr/bin/soffice", "/usr/lib/libreoffice/program/soffice", "/opt/libreoffice/program/soffice"])
    return next((c for c in candidates if Path(c).is_file()), None)


INSTALL_HINT = ("Importing PowerPoint needs LibreOffice (free) to turn the slides into a PDF: install it from "
                "https://www.libreoffice.org (on a Mac: brew install --cask libreoffice) and try again. Or save the "
                "slides as PDF in PowerPoint / Keynote (File → Export → PDF) and import that.")


def to_pdf(data: bytes, suffix: str, soffice: str | None = None) -> bytes:
    """Convert slides (`suffix` like ".pptx") to PDF bytes."""
    soffice = soffice or find_soffice()
    if not soffice:
        raise ConvertError(INSTALL_HINT)
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / f"slides{suffix}"
        src.write_bytes(data)
        out = Path(tmp) / "out"
        # Its own profile, so a LibreOffice window the user has open doesn't swallow the request.
        profile = (Path(tmp) / "profile").as_uri()
        cmd = [soffice, f"-env:UserInstallation={profile}", "--headless", "--norestore",
               "--convert-to", "pdf", "--outdir", str(out), str(src)]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
        except subprocess.TimeoutExpired as e:
            raise ConvertError(f"LibreOffice took longer than {TIMEOUT}s to convert the slides") from e
        except OSError as e:
            raise ConvertError(f"could not run LibreOffice: {e}") from e
        pdf = out / "slides.pdf"
        if not pdf.is_file() or pdf.stat().st_size == 0:
            msg = (p.stderr or p.stdout).strip()[:300]
            raise ConvertError("LibreOffice could not convert these slides" + (f": {msg}" if msg else ""))
        return pdf.read_bytes()
