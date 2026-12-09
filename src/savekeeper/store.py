"""Where the backups live: folders under DATA_DIR and a small SQLite database that describes them.

DATA_DIR/
  current/<Title> [<title id>]/<save folder>/...        the newest copy of each save folder, as plain files
  archive/<Title> [<title id>]/<save folder>/<when>.zip  every version that is kept, the newest included
  savekeeper.db                                          what was seen and what is kept
  status.json                                            what the service did last
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS titles (
    title_id   TEXT PRIMARY KEY,
    name       TEXT,
    source     TEXT,
    checked_at TEXT
);
CREATE TABLE IF NOT EXISTS save_sets (
    key         TEXT PRIMARY KEY,
    title_id    TEXT,
    kind        TEXT NOT NULL,
    remote_path TEXT NOT NULL,
    dir         TEXT NOT NULL,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    set_key TEXT NOT NULL,
    relpath TEXT NOT NULL,
    size    INTEGER NOT NULL,
    mtime   TEXT NOT NULL,
    sha256  TEXT NOT NULL,
    PRIMARY KEY (set_key, relpath)
);
CREATE TABLE IF NOT EXISTS versions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    set_key     TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    label       TEXT NOT NULL,
    reason      TEXT NOT NULL,
    manifest    TEXT NOT NULL,
    files       INTEGER NOT NULL,
    bytes       INTEGER NOT NULL,
    archive     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS versions_by_set ON versions (set_key, captured_at);
"""

MANIFEST_NAME = "_savekeeper.json"


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text)


def safe_name(text: str) -> str:
    """A title as a folder name that works on Linux, on Unraid's shares and from Windows."""
    text = unicodedata.normalize("NFC", text)
    for mark in ("™", "®", "©"):
        text = text.replace(mark, "")
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", text)
    text = " ".join(text.split()).strip(" .")
    return text[:80].rstrip(" .") or "unnamed"


def slug(path: str) -> str:
    """An extra folder's path as one folder name: "/switch/JKSV" -> "switch-JKSV"."""
    return safe_name(path.strip("/").replace("/", "-")) or "root"


@dataclass(frozen=True)
class SaveSet:
    """One save folder on the console."""

    key: str  # "040074a01bf12000/lfs-save", "donor/0400c3f00006e000", "extra/switch-JKSV"
    title_id: str | None
    kind: str  # the folder's name ("save", "lfs-save", "saves"), "donor-saves" or "extra"
    remote_path: str


@dataclass(frozen=True)
class FileRow:
    relpath: str
    size: int
    mtime: str
    sha256: str


@dataclass(frozen=True)
class Version:
    id: int
    set_key: str
    captured_at: datetime
    label: str
    reason: str
    manifest: str
    files: int
    bytes: int
    archive: str  # relative to DATA_DIR/archive


@dataclass(frozen=True)
class SetRow:
    key: str
    title_id: str | None
    kind: str
    remote_path: str
    dir: str
    first_seen: datetime
    last_seen: datetime


class Store:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir)
        self.current_root = self.root / "current"
        self.archive_root = self.root / "archive"
        self.staging_root = self.root / ".staging"
        for folder in (self.root, self.current_root, self.archive_root, self.staging_root):
            folder.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "savekeeper.db", timeout=30)
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ titles

    def title_name(self, title_id: str) -> str | None:
        row = self.db.execute("SELECT name FROM titles WHERE title_id = ?", (title_id,)).fetchone()
        return row[0] if row and row[0] else None

    def title_source(self, title_id: str) -> str | None:
        row = self.db.execute("SELECT source FROM titles WHERE title_id = ?", (title_id,)).fetchone()
        return row[0] if row and row[0] else None

    def titles(self) -> dict[str, str]:
        return {tid: name for tid, name in self.db.execute("SELECT title_id, name FROM titles WHERE name IS NOT NULL")}

    def title_checked(self, title_id: str) -> datetime | None:
        row = self.db.execute("SELECT checked_at FROM titles WHERE title_id = ?", (title_id,)).fetchone()
        return parse_iso(row[0]) if row and row[0] else None

    def set_title(self, title_id: str, name: str, source: str) -> None:
        self.db.execute(
            "INSERT INTO titles (title_id, name, source, checked_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(title_id) DO UPDATE SET name = excluded.name, source = excluded.source",
            (title_id, name, source, iso(now_utc())),
        )
        self.db.commit()

    def mark_checked(self, title_ids: set[str], moment: datetime) -> None:
        for title_id in title_ids:
            self.db.execute(
                "INSERT INTO titles (title_id, checked_at) VALUES (?, ?) "
                "ON CONFLICT(title_id) DO UPDATE SET checked_at = excluded.checked_at",
                (title_id, iso(moment)),
            )
        self.db.commit()

    # ------------------------------------------------------------------ save sets and their folders

    def dir_for(self, save_set: SaveSet) -> str:
        """The set's folder under current/ and archive/, with forward slashes."""
        if save_set.title_id is None:
            return "_extra/" + save_set.key.split("/", 1)[1]
        name = self.title_name(save_set.title_id)
        title = f"{safe_name(name)} [{save_set.title_id}]" if name else f"[{save_set.title_id}]"
        return f"{title}/{save_set.kind}"

    def register(self, save_set: SaveSet, moment: datetime) -> str:
        """Note the set as seen; move its folders if its title's name changed. Returns its folder."""
        wanted = self.dir_for(save_set)
        row = self.db.execute("SELECT dir FROM save_sets WHERE key = ?", (save_set.key,)).fetchone()
        if row is None:
            self.db.execute(
                "INSERT INTO save_sets (key, title_id, kind, remote_path, dir, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (save_set.key, save_set.title_id, save_set.kind, save_set.remote_path, wanted, iso(moment), iso(moment)),
            )
        else:
            if row[0] != wanted:
                self._relocate(save_set.key, row[0], wanted)
            self.db.execute(
                "UPDATE save_sets SET dir = ?, remote_path = ?, last_seen = ? WHERE key = ?",
                (wanted, save_set.remote_path, iso(moment), save_set.key),
            )
        self.db.commit()
        return wanted

    def _relocate(self, key: str, old: str, new: str) -> None:
        for root in (self.current_root, self.archive_root):
            source, target = root / old, root / new
            if source.exists() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(source, target)
                self._remove_empty_parents(source.parent, root)
        for version_id, archive in self.db.execute("SELECT id, archive FROM versions WHERE set_key = ?", (key,)).fetchall():
            if archive.startswith(old + "/"):
                self.db.execute("UPDATE versions SET archive = ? WHERE id = ?", (new + archive[len(old) :], version_id))

    @staticmethod
    def _remove_empty_parents(folder: Path, stop: Path) -> None:
        while folder != stop and folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent

    def sets(self) -> list[SetRow]:
        rows = self.db.execute(
            "SELECT key, title_id, kind, remote_path, dir, first_seen, last_seen FROM save_sets ORDER BY dir"
        ).fetchall()
        return [SetRow(r[0], r[1], r[2], r[3], r[4], parse_iso(r[5]), parse_iso(r[6])) for r in rows]

    def set_row(self, key: str) -> SetRow | None:
        return next((row for row in self.sets() if row.key == key), None)

    def current_path(self, set_dir: str) -> Path:
        return self.current_root / set_dir

    def archive_path(self, relative: str) -> Path:
        return self.archive_root / relative

    def new_staging(self) -> Path:
        return Path(tempfile.mkdtemp(dir=self.staging_root))

    # ------------------------------------------------------------------ files last seen on the console

    def files(self, set_key: str) -> dict[str, FileRow]:
        rows = self.db.execute("SELECT relpath, size, mtime, sha256 FROM files WHERE set_key = ?", (set_key,))
        return {r[0]: FileRow(*r) for r in rows}

    def replace_files(self, set_key: str, rows: list[FileRow]) -> None:
        self.db.execute("DELETE FROM files WHERE set_key = ?", (set_key,))
        self.db.executemany(
            "INSERT INTO files (set_key, relpath, size, mtime, sha256) VALUES (?, ?, ?, ?, ?)",
            [(set_key, r.relpath, r.size, r.mtime, r.sha256) for r in rows],
        )
        self.db.commit()

    # ------------------------------------------------------------------ versions

    def versions(self, set_key: str) -> list[Version]:
        """Newest first."""
        rows = self.db.execute(
            "SELECT id, set_key, captured_at, label, reason, manifest, files, bytes, archive FROM versions "
            "WHERE set_key = ? ORDER BY captured_at DESC, id DESC",
            (set_key,),
        ).fetchall()
        return [Version(r[0], r[1], parse_iso(r[2]), r[3], r[4], r[5], r[6], r[7], r[8]) for r in rows]

    def latest_version(self, set_key: str) -> Version | None:
        versions = self.versions(set_key)
        return versions[0] if versions else None

    def unique_label(self, set_dir: str, moment: datetime) -> str:
        base = moment.astimezone().strftime("%Y-%m-%d_%H-%M-%S")
        label, n = base, 2
        while (self.archive_root / set_dir / f"{label}.zip").exists():
            label, n = f"{base}-{n}", n + 1
        return label

    def add_version(
        self, set_key: str, moment: datetime, label: str, reason: str, manifest: str, files: int, size: int, archive: str
    ) -> int:
        cursor = self.db.execute(
            "INSERT INTO versions (set_key, captured_at, label, reason, manifest, files, bytes, archive) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (set_key, iso(moment), label, reason, manifest, files, size, archive),
        )
        self.db.commit()
        return int(cursor.lastrowid)

    def delete_version(self, version: Version) -> None:
        path = self.archive_path(version.archive)
        if path.exists():
            path.unlink()
            self._remove_empty_parents(path.parent, self.archive_root)
        self.db.execute("DELETE FROM versions WHERE id = ?", (version.id,))
        self.db.commit()

    # ------------------------------------------------------------------ status file

    def write_status(self, status: dict) -> None:
        target = self.root / "status.json"
        temporary = target.with_suffix(".json.part")
        temporary.write_text(json.dumps(status, indent=2, default=str), encoding="utf-8")
        os.replace(temporary, target)

    def read_status(self) -> dict:
        try:
            return json.loads((self.root / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def clear_staging(self) -> None:
        for child in self.staging_root.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
