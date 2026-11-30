"""Google Drive API client (just the bits ACE needs).

Uses plain httpx like the Canvas client so tests can swap in a fake Drive.
`token` is a function that returns a valid access token, so the caller can
refresh it whenever it expires (see google_auth.py).
"""
from __future__ import annotations

import hashlib
import mimetypes
import time
from pathlib import Path
from typing import Callable, Iterator

import httpx

API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
FOLDER = "application/vnd.google-apps.folder"
FIELDS = "id,name,md5Checksum,size,appProperties"
RETRY = {429, 500, 502, 503, 504}


def md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def quote(value: str) -> str:
    # strings in drive queries go in single quotes, so ' and \ need escaping
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


class DriveClient:
    def __init__(self, token: Callable[[], str], transport: httpx.BaseTransport | None = None):
        self._token = token
        self._http = httpx.Client(timeout=120, transport=transport)

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, url: str, headers: dict | None = None, retry: bool = True,
                 **kw) -> httpx.Response:
        tries = 5 if retry else 1
        for attempt in range(tries):
            resp = self._http.request(
                method, url, headers={"Authorization": f"Bearer {self._token()}", **(headers or {})}, **kw
            )
            # drive throttles with 429 or 403 "userRateLimitExceeded"
            limited = resp.status_code == 403 and "ateLimitExceeded" in resp.text
            if (resp.status_code in RETRY or limited) and attempt < tries - 1:
                time.sleep(2**attempt)
                continue
            break
        resp.raise_for_status()
        return resp

    def search(self, q: str) -> Iterator[dict]:
        params = {"q": q + " and trashed = false", "fields": f"nextPageToken,files({FIELDS})", "pageSize": 100}
        while True:
            data = self._request("GET", f"{API}/files", params=params).json()
            yield from data.get("files", [])
            if not data.get("nextPageToken"):
                return
            params["pageToken"] = data["nextPageToken"]

    def folder(self, name: str, parent: str) -> str:
        """Id of the folder `name` inside `parent`, created if it isn't there yet."""
        q = f"name = {quote(name)} and {quote(parent)} in parents and mimeType = '{FOLDER}'"
        for f in self.search(q):
            return f["id"]
        body = {"name": name, "mimeType": FOLDER, "parents": [parent]}
        return self._request("POST", f"{API}/files", json=body, params={"fields": "id"}).json()["id"]

    def find_by_ace_id(self, ace_id: str) -> dict | None:
        q = f"appProperties has {{ key='ace_id' and value={quote(ace_id)} }}"
        return next(self.search(q), None)

    def children(self, parent: str) -> list[dict]:
        return list(self.search(f"{quote(parent)} in parents and mimeType != '{FOLDER}'"))

    def upload(self, path: Path, name: str, parent: str, ace_id: str) -> dict:
        meta = {"name": name, "parents": [parent], "appProperties": {"ace_id": ace_id}}
        return self._send("POST", f"{UPLOAD}/files", meta, path)

    def update(self, file_id: str, path: Path) -> dict:
        # replaces the content but keeps the same file (and its link / share settings)
        return self._send("PATCH", f"{UPLOAD}/files/{file_id}", {}, path)

    def _send(self, method: str, url: str, meta: dict, path: Path) -> dict:
        # resumable upload: first call gives a session url, then the bytes go there
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        start = self._request(method, url, json=meta, headers={"X-Upload-Content-Type": mime},
                              params={"uploadType": "resumable", "fields": FIELDS})
        # no retry here, the file handle is already read. next push tries again
        with path.open("rb") as fh:
            chunks = iter(lambda: fh.read(1024 * 1024), b"")
            headers = {"Content-Type": mime, "Content-Length": str(path.stat().st_size)}
            return self._request("PUT", start.headers["Location"], content=chunks,
                                 headers=headers, retry=False).json()
