"""Copies the synced course folders into Google Drive without making duplicates.

Drive ends up looking like the local data/courses folder:

    ACE/
      CMPUT 201/
        files/        lecture slides etc. (original names)
        assignments/  the .md notes
        ...

How a file is matched so it's never uploaded twice:
  1. drive_files table: same md5 as last push -> nothing changed, skip (no API calls)
  2. a Drive file tagged with this Canvas id (appProperties ace_id) -> update it in place
     if the content changed. works even if the local db was deleted
  3. a file in the same Drive folder with the same content (md5) -> already there,
     e.g. the prof uploaded the same pdf twice
  4. otherwise upload it
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .drive import DriveClient, md5
from .storage import Store

log = logging.getLogger(__name__)


@dataclass
class PushStats:
    uploaded: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    already: int = 0     # was in drive already, now tracked
    unchanged: int = 0   # skipped without asking drive

    def summary(self) -> str:
        return (f"{len(self.uploaded)} uploaded, {len(self.updated)} updated, "
                f"{self.already + self.unchanged} already in Drive"
                + (f", {len(self.failed)} failed" if self.failed else ""))


class Pusher:
    def __init__(self, store: Store, drive: DriveClient, courses_dir: Path, root: str = "ACE"):
        self.store = store
        self.drive = drive
        self.courses_dir = courses_dir
        self.root = root
        self._folders: dict[tuple[str, ...], str] = {}
        self._children: dict[str, list[dict]] = {}

    def folder(self, parts: tuple[str, ...]) -> str:
        if parts not in self._folders:
            if not parts:
                self._folders[parts] = self.drive.folder(self.root, "root")
            else:
                self._folders[parts] = self.drive.folder(parts[-1], self.folder(parts[:-1]))
        return self._folders[parts]

    def children(self, folder_id: str) -> list[dict]:
        if folder_id not in self._children:
            self._children[folder_id] = self.drive.children(folder_id)
        return self._children[folder_id]

    def push(self, only_files: bool = False, recheck: bool = False) -> PushStats:
        stats = PushStats()
        for doc in self.store.drive_candidates(["file"] if only_files else None):
            path = Path(doc["local_path"])
            if not path.exists():
                continue
            digest = md5(path)
            if doc["drive_md5"] == digest and not recheck:
                stats.unchanged += 1
                continue
            folders, name = self._place(doc, path)
            label = "/".join((*folders, name))
            try:
                self._push_one(doc, path, digest, folders, name, label, stats)
            except httpx.HTTPError as exc:
                log.warning("  could not upload %s: %s", label, exc)
                stats.failed.append(label)
        return stats

    def _push_one(self, doc, path, digest, folders, name, label, stats) -> None:
        parent = self.folder(folders)
        found = self.drive.find_by_ace_id(doc["id"])
        if found is None:
            found = next((f for f in self.children(parent) if f.get("md5Checksum") == digest), None)
        if found and found.get("md5Checksum") == digest:
            stats.already += 1
        elif found:
            found = self.drive.update(found["id"], path)
            stats.updated.append(label)
            log.info("  updated  %s", label)
        else:
            found = self.drive.upload(path, name, parent, doc["id"])
            self.children(parent).append(found)
            stats.uploaded.append(label)
            log.info("  uploaded %s", label)
        self.store.set_drive_file(doc["id"], found["id"], digest)
        self.store.commit()  # save as we go so a crash halfway doesn't lose track

    def _place(self, doc: dict, path: Path) -> tuple[tuple[str, ...], str]:
        """Drive folders + file name, mirroring the local courses folder."""
        try:
            parts = path.relative_to(self.courses_dir).parts
        except ValueError:
            parts = (doc["course"] or "other", path.name)
        # local files are saved as "<canvas id>_<name>", drive gets the real name
        name = doc["title"] if doc["kind"] == "file" else parts[-1]
        return tuple(parts[:-1]), name
