import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from gloss.store import Course, Slide  # noqa: E402


@pytest.fixture
def course(tmp_path):
    c = Course.create(tmp_path / "c.gloss", "Test course")
    c.replace_slides([Slide(p, f"slide {p}", b"img", []) for p in (1, 2, 3)])
    yield c
    c.close()


@pytest.fixture(autouse=True)
def fake_trash(tmp_path_factory, monkeypatch):
    """Nothing a test deletes may reach the real Trash: "trashed" paths move into a temp folder instead.
    Returns that folder, so a test can check what went there."""
    import shutil

    from gloss import folders
    bin_ = tmp_path_factory.mktemp("trash")

    def trash(p: Path) -> None:
        shutil.move(str(p), str(bin_ / p.name))
    monkeypatch.setattr(folders, "to_trash", trash)
    return bin_
