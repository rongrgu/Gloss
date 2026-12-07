"""Deleting a lecture imported by mistake, and a whole course folder (§9.1, §13.2): to the Trash, never for good."""

from make_pdfs import make_deck
from test_server import env  # noqa: F401  (fixture)


def import_into(client, folder, name):
    r = client.post("/api/courses/import", data={"folder": folder},
                    files={"file": (name, make_deck(), "application/pdf")})
    assert r.status_code == 200, r.text
    return r.json()


def test_delete_lecture_goes_to_trash(env, fake_trash):  # noqa: F811
    client, _, tmp = env
    assert client.post("/api/library/folders", json={"parent": "", "name": "ML"}).status_code == 200
    c = import_into(client, "ML", "lec1.pdf")
    import_into(client, "ML", "lec2.pdf")
    assert client.get(f"/api/courses/{c['id']}").status_code == 200  # open
    r = client.delete("/api/library/lectures", params={"path": "ML/lec1.gls"})
    assert r.status_code == 200, r.text
    assert not (tmp / "lib/ML/lec1.gls").exists() and (fake_trash / "lec1.gls").exists()
    assert not list((tmp / "lib/ML").glob("lec1.gls-*"))
    assert [x["path"] for x in client.get("/api/library", params={"path": "ML"}).json()["lectures"]] == ["ML/lec2.gls"]
    assert all(not x["path"].endswith("lec1.gls") for x in client.get("/api/recent").json())
    assert client.get(f"/api/courses/{c['id']}").status_code == 404  # closed


def test_delete_lecture_rejects_other_files(env):  # noqa: F811
    client, _, tmp = env
    client.post("/api/library/folders", json={"parent": "", "name": "ML"})
    (tmp / "lib/ML/quizzes.glossq").write_bytes(b"x")
    assert client.delete("/api/library/lectures", params={"path": "ML/quizzes.glossq"}).status_code == 422
    assert client.delete("/api/library/lectures", params={"path": "ML/none.gls"}).status_code == 404


def test_folder_with_content_needs_everything(env, fake_trash):  # noqa: F811
    client, _, tmp = env
    client.post("/api/library/folders", json={"parent": "", "name": "ML"})
    client.post("/api/library/folders", json={"parent": "ML", "name": "Week 1"})
    import_into(client, "ML", "lec1.pdf")
    import_into(client, "ML/Week 1", "lec2.pdf")
    (tmp / "lib/ML/quizzes.glossq").write_bytes(b"x")
    (tmp / "lib/ML/.exams").mkdir()
    (tmp / "lib/ML/.exams/e1.pdf").write_bytes(b"x")
    assert client.get("/api/library/folders/contents", params={"path": "ML"}).json() == \
        {"lectures": 2, "folders": 1, "files": 2}

    assert client.delete("/api/library/folders", params={"path": "ML"}).status_code == 409  # not confirmed
    assert (tmp / "lib/ML/lec1.gls").exists()
    r = client.delete("/api/library/folders", params={"path": "ML", "everything": "true"})
    assert r.status_code == 200, r.text
    assert not (tmp / "lib/ML").exists() and (fake_trash / "ML/Week 1/lec2.gls").exists()
    assert client.get("/api/recent").json() == []


def test_empty_folder_deleted_for_good(env, fake_trash):  # noqa: F811
    client, _, tmp = env
    client.post("/api/library/folders", json={"parent": "", "name": "Empty"})
    (tmp / "lib/Empty/.DS_Store").write_bytes(b"x")
    assert client.delete("/api/library/folders", params={"path": "Empty"}).status_code == 200
    assert not (tmp / "lib/Empty").exists() and not list(fake_trash.iterdir())


def test_cannot_delete_the_library(env):  # noqa: F811
    client, _, _ = env
    assert client.delete("/api/library/folders", params={"path": "", "everything": "true"}).status_code == 422
