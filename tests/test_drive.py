"""Drive push against a fake Google Drive (in memory, no network)."""
import hashlib
import itertools
import json
import re

import httpx

from ace.canvas_client import CanvasClient
from ace.drive import DriveClient
from ace.drive_push import Pusher
from ace.storage import Store
from ace.sync import sync_all
from test_sync import FILES, make_canvas


class FakeDrive:
    def __init__(self):
        self.files: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.ids = itertools.count(1)
        self.uploads = 0

    def _matches(self, f: dict, q: str) -> bool:
        if "trashed = false" in q and f.get("trashed"):
            return False
        if m := re.search(r"name = '((?:[^'\\]|\\.)*)'", q):
            if f["name"] != re.sub(r"\\(.)", r"\1", m.group(1)):
                return False
        if m := re.search(r"'([^']+)' in parents", q):
            if m.group(1) not in f["parents"]:
                return False
        if m := re.search(r"mimeType (=|!=) '([^']+)'", q):
            if (f["mimeType"] == m.group(2)) != (m.group(1) == "="):
                return False
        if m := re.search(r"key='ace_id' and value='([^']+)'", q):
            if f.get("appProperties", {}).get("ace_id") != m.group(1):
                return False
        return True

    def _save(self, file_id: str | None, meta: dict, content: bytes) -> dict:
        f = self.files.get(file_id) or {"id": f"d{next(self.ids)}", "mimeType": "text/plain",
                                         "parents": [], "appProperties": {}}
        f.update({k: v for k, v in meta.items() if k in ("name", "parents", "appProperties")})
        f["md5Checksum"] = hashlib.md5(content).hexdigest()
        f["size"] = str(len(content))
        self.files[f["id"]] = f
        self.uploads += 1
        return f

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer tok"
        p, method = request.url.path, request.method
        if p == "/drive/v3/files" and method == "GET":
            q = request.url.params["q"]
            return httpx.Response(200, json={"files": [f for f in self.files.values() if self._matches(f, q)]})
        if p == "/drive/v3/files" and method == "POST":  # folder
            meta = json.loads(request.content)
            f = {"id": f"d{next(self.ids)}", "appProperties": {}, **meta}
            self.files[f["id"]] = f
            return httpx.Response(200, json={"id": f["id"]})
        if p.startswith("/upload/drive/v3/files") and method in ("POST", "PATCH"):
            sid = str(len(self.sessions))
            file_id = p.rsplit("/", 1)[1] if method == "PATCH" else None
            if file_id and file_id not in self.files:
                return httpx.Response(404)
            self.sessions[sid] = {"file_id": file_id, "meta": json.loads(request.content)}
            return httpx.Response(200, headers={"Location": f"https://upload.test/s/{sid}"})
        if p.startswith("/s/") and method == "PUT":
            s = self.sessions.pop(p.rsplit("/", 1)[1])
            return httpx.Response(200, json=self._save(s["file_id"], s["meta"], request.read()))
        return httpx.Response(404)

    def path_of(self, f: dict) -> str:
        parts = [f["name"]]
        while f["parents"] and f["parents"][0] in self.files:
            f = self.files[f["parents"][0]]
            parts.append(f["name"])
        return "/".join(reversed(parts))

    def paths(self) -> list[str]:
        return sorted(self.path_of(f) for f in self.files.values() if f["mimeType"] != "application/vnd.google-apps.folder")


def setup(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    canvas = CanvasClient("https://canvas.test", "tok", transport=make_canvas(files_tab_hidden=False))
    sync_all(canvas, store, tmp_path / "courses")
    fake = FakeDrive()
    drive = DriveClient(lambda: "tok", transport=httpx.MockTransport(fake.handler))
    return store, canvas, fake, drive


def push(store, drive, tmp_path, **kw):
    return Pusher(store, drive, tmp_path / "courses").push(**kw)


def test_first_push_mirrors_course_folders(tmp_path):
    store, _, fake, drive = setup(tmp_path)
    stats = push(store, drive, tmp_path)
    assert "ACE/CMPUT 201/files/notes.txt" in fake.paths()      # real name, not "10_notes.txt"
    assert "ACE/CMPUT 201/assignments/Lab 1.md" in fake.paths()
    assert len(stats.uploaded) == len(fake.paths()) and not stats.failed


def test_second_push_uploads_nothing(tmp_path):
    store, canvas, fake, drive = setup(tmp_path)
    push(store, drive, tmp_path)
    before = fake.uploads
    sync_all(canvas, store, tmp_path / "courses")  # rewrites the module .md files with same content
    stats = push(store, drive, tmp_path)
    assert fake.uploads == before
    assert stats.uploaded == [] and stats.updated == [] and stats.unchanged > 0


def test_lost_database_does_not_duplicate(tmp_path):
    store, _, fake, drive = setup(tmp_path)
    push(store, drive, tmp_path)
    paths = fake.paths()
    store.conn.execute("DELETE FROM drive_files")  # e.g. new laptop, fresh db
    stats = push(store, drive, tmp_path)
    assert fake.paths() == paths
    assert stats.uploaded == [] and stats.already == len(paths)


def test_changed_file_is_updated_in_place(tmp_path):
    store, _, fake, drive = setup(tmp_path)
    push(store, drive, tmp_path)
    count = len(fake.files)
    (tmp_path / "courses" / "CMPUT 201" / "files" / "10_notes.txt").write_text("v2 of the notes")
    stats = push(store, drive, tmp_path)
    assert stats.updated == ["CMPUT 201/files/notes.txt"]
    assert len(fake.files) == count


def test_same_file_uploaded_twice_by_prof(tmp_path):
    store, _, fake, drive = setup(tmp_path)
    push(store, drive, tmp_path, only_files=True)
    # prof re-uploads the exact same notes as a new canvas file
    copy = tmp_path / "courses" / "CMPUT 201" / "files" / "99_notes.txt"
    copy.write_bytes((tmp_path / "courses" / "CMPUT 201" / "files" / "10_notes.txt").read_bytes())
    store.conn.execute("INSERT INTO documents(id, course_id, kind, title, local_path) VALUES "
                       "('file:99', 1, 'file', 'notes.txt', ?)", (str(copy),))
    stats = push(store, drive, tmp_path, only_files=True)
    assert stats.uploaded == [] and stats.already == 1
    assert fake.paths().count("ACE/CMPUT 201/files/notes.txt") == 1


def test_new_prof_upload_gets_pushed(tmp_path):
    store, canvas, fake, drive = setup(tmp_path)
    push(store, drive, tmp_path)
    FILES[13] = {"id": 13, "display_name": "lecture 5.pdf", "url": "https://canvas.test/dl/13", "size": 9, "updated_at": "b"}
    try:
        canvas = CanvasClient("https://canvas.test", "tok", transport=make_canvas_with_new_file())
        sync_all(canvas, store, tmp_path / "courses")
        stats = push(store, drive, tmp_path, only_files=True)
    finally:
        del FILES[13]
    assert stats.uploaded == ["CMPUT 201/files/lecture 5.pdf"]


def make_canvas_with_new_file():
    inner = make_canvas(files_tab_hidden=False)

    def handler(request):
        if request.url.path == "/dl/13":
            return httpx.Response(200, content=b"new slides")
        return inner.handle_request(request)
    return httpx.MockTransport(handler)


def test_trashed_or_deleted_file_comes_back_with_recheck(tmp_path):
    store, _, fake, drive = setup(tmp_path)
    push(store, drive, tmp_path, only_files=True)
    notes = next(f for f in fake.files.values() if f["name"] == "notes.txt")
    notes["trashed"] = True
    assert push(store, drive, tmp_path, only_files=True).uploaded == []  # trusts the local record
    assert push(store, drive, tmp_path, only_files=True, recheck=True).uploaded == ["CMPUT 201/files/notes.txt"]


def test_quotes_in_names(tmp_path):
    fake = FakeDrive()
    drive = DriveClient(lambda: "tok", transport=httpx.MockTransport(fake.handler))
    first = drive.folder("Bob's \\ notes", "root")
    assert drive.folder("Bob's \\ notes", "root") == first
