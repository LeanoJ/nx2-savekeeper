"""Where the backups live: folders under DATA_DIR and a small SQLite database that describes them.

DATA_DIR/
  current/<Title> [<title id>]/<save folder>/...   the newest copy of each save folder, as plain files
  objects/<ab>/<sha256>.gz                          every file of every kept version, once (gzip)
  artwork/{cover,icon,custom}/<title id>.jpg|png    pictures for the web interface
  savekeeper.db                                     what was seen, what is kept and what happened,
                                                    and the web interface's display choices
  status.json                                       what the service did last

A version is a list of (path, checksum, size) in the database; its files are the objects with
those checksums. A file that doesn't change from one version to the next is stored only once.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import unicodedata
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS oled_tickets (
    id TEXT PRIMARY KEY, player TEXT NOT NULL, title TEXT NOT NULL, issued INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS oled_versions (
    seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, player TEXT NOT NULL, title TEXT NOT NULL,
    captured TEXT NOT NULL, source TEXT NOT NULL, digest TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS oled_latest ON oled_versions(player, title, seq);
CREATE TABLE IF NOT EXISTS oled_files (
    revision TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL,
    PRIMARY KEY (revision, path)
);
CREATE TABLE IF NOT EXISTS console_links (
    player TEXT NOT NULL, title TEXT NOT NULL, set_key TEXT NOT NULL, prefix TEXT NOT NULL,
    base TEXT, offer TEXT, expires INTEGER, delivered INTEGER, state TEXT,
    PRIMARY KEY (player, title), UNIQUE(set_key, prefix COLLATE NOCASE)
);
CREATE TABLE IF NOT EXISTS sync_pause (id INTEGER PRIMARY KEY CHECK(id=1));
CREATE TABLE IF NOT EXISTS sync_profiles (
    player TEXT PRIMARY KEY, uid TEXT UNIQUE COLLATE NOCASE NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_exclusions (
    player TEXT NOT NULL, title TEXT NOT NULL, PRIMARY KEY(player,title)
);
CREATE TABLE IF NOT EXISTS link_options (
    player TEXT NOT NULL, title TEXT NOT NULL, auto INTEGER DEFAULT 0, missing INTEGER DEFAULT 0,
    PRIMARY KEY (player, title)
);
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
    archive     TEXT NOT NULL DEFAULT '',
    pinned      INTEGER NOT NULL DEFAULT 0,
    note        TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS versions_by_set ON versions (set_key, captured_at);
CREATE TABLE IF NOT EXISTS version_files (
    version_id INTEGER NOT NULL,
    relpath    TEXT NOT NULL,
    sha256     TEXT NOT NULL,
    size       INTEGER NOT NULL,
    PRIMARY KEY (version_id, relpath)
);
CREATE INDEX IF NOT EXISTS version_files_by_sha ON version_files (sha256);
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at        TEXT NOT NULL,
    kind      TEXT NOT NULL,
    title_id  TEXT,
    set_key   TEXT,
    message   TEXT NOT NULL,
    data      TEXT NOT NULL DEFAULT '{}',
    dismissed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS title_settings (
    title_id TEXT PRIMARY KEY,
    name     TEXT,
    hidden   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS prefs (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    started       TEXT NOT NULL,
    finished      TEXT,
    trigger       TEXT NOT NULL,
    protocol      TEXT,
    folders       INTEGER NOT NULL DEFAULT 0,
    new_versions  INTEGER NOT NULL DEFAULT 0,
    fetched_files INTEGER NOT NULL DEFAULT 0,
    fetched_bytes INTEGER NOT NULL DEFAULT 0,
    error         TEXT
);
"""

# Columns added after a database was first made: added to an older one when it is opened.
COLUMNS_ADDED = (
    ("versions", "pinned", "INTEGER NOT NULL DEFAULT 0"),
    ("versions", "note", "TEXT NOT NULL DEFAULT ''"),
)

MANIFEST_NAME = "_savekeeper.json"
ARTWORK_KINDS = ("custom", "cover", "icon")
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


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


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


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
class FileRef:
    """One file of a kept version."""

    sha256: str
    size: int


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
    archive: str = ""  # only versions from 0.1 that haven't been converted yet: a zip under DATA_DIR/archive
    pinned: bool = False  # kept whatever the retention tiers say
    note: str = ""  # a few words of your own, e.g. "before the last boss"


@dataclass(frozen=True)
class SetRow:
    key: str
    title_id: str | None
    kind: str
    remote_path: str
    dir: str
    first_seen: datetime
    last_seen: datetime


@dataclass(frozen=True)
class Event:
    id: int
    at: datetime
    kind: str
    title_id: str | None
    set_key: str | None
    message: str
    data: dict
    dismissed: bool


_VERSION_COLUMNS = "id, set_key, captured_at, label, reason, manifest, files, bytes, archive, pinned, note"


def _version(row: tuple) -> Version:
    return Version(
        row[0], row[1], parse_iso(row[2]), row[3], row[4], row[5], row[6], row[7], row[8] or "", bool(row[9]), row[10] or ""
    )


class Store:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir)
        self.current_root = self.root / "current"
        self.archive_root = self.root / "archive"  # 0.1's zips, until they are converted
        self.objects_root = self.root / "objects"
        self.artwork_root = self.root / "artwork"
        self.staging_root = self.root / ".staging"
        for folder in (self.root, self.current_root, self.objects_root, self.artwork_root, self.staging_root):
            folder.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "savekeeper.db", timeout=60, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self._add_columns()
        self.db.executescript(SCHEMA)
        self.db.commit()

    def _add_columns(self) -> None:
        """Bring a database made by an older version up to date (an update needs nothing else)."""
        for table, column, declaration in COLUMNS_ADDED:
            have = {row[1] for row in self.db.execute(f"PRAGMA table_info({table})")}
            if have and column not in have:
                try:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
                except sqlite3.OperationalError as exc:  # another process added it a moment ago
                    if "duplicate column" not in str(exc):
                        raise
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ titles

    def title_name(self, title_id: str) -> str | None:
        """The name to show: one given in the web interface, else the one found."""
        return self.custom_name(title_id) or self.found_name(title_id)

    def found_name(self, title_id: str) -> str | None:
        """The name found on the console (or in the title database)."""
        row = self.db.execute("SELECT name FROM titles WHERE title_id = ?", (title_id,)).fetchone()
        return row[0] if row and row[0] else None

    def custom_name(self, title_id: str) -> str | None:
        row = self.db.execute("SELECT name FROM title_settings WHERE title_id = ?", (title_id,)).fetchone()
        return row[0] if row and row[0] else None

    def title_source(self, title_id: str) -> str | None:
        row = self.db.execute("SELECT source FROM titles WHERE title_id = ?", (title_id,)).fetchone()
        return row[0] if row and row[0] else None

    def titles(self) -> dict[str, str]:
        names = {tid: name for tid, name in self.db.execute("SELECT title_id, name FROM titles WHERE name IS NOT NULL")}
        names.update(self.db.execute("SELECT title_id, name FROM title_settings WHERE name IS NOT NULL AND name != ''"))
        return names

    def title_settings(self) -> dict[str, dict]:
        """What was set by hand for each title: {"name": ... or None, "hidden": bool}."""
        rows = self.db.execute("SELECT title_id, name, hidden FROM title_settings")
        return {tid: {"name": name or None, "hidden": bool(hidden)} for tid, name, hidden in rows}

    def set_custom_name(self, title_id: str, name: str | None) -> None:
        """Give a title a name of your own (None: use the found one again)."""
        self.db.execute(
            "INSERT INTO title_settings (title_id, name) VALUES (?, ?) ON CONFLICT(title_id) DO UPDATE SET name = excluded.name",
            (title_id, name or None),
        )
        self.db.commit()

    def set_hidden(self, title_id: str, hidden: bool) -> None:
        """Leave a title off the web interface's shelf; it is backed up all the same."""
        self.db.execute(
            "INSERT INTO title_settings (title_id, hidden) VALUES (?, ?) ON CONFLICT(title_id) DO UPDATE SET hidden = excluded.hidden",
            (title_id, int(hidden)),
        )
        self.db.commit()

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
        """The set's folder under current/, with forward slashes."""
        if save_set.title_id is None:
            return "_extra/" + save_set.key.split("/", 1)[-1]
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
            if archive and archive.startswith(old + "/"):
                self.db.execute("UPDATE versions SET archive = ? WHERE id = ?", (new + archive[len(old) :], version_id))

    @staticmethod
    def _remove_empty_parents(folder: Path, stop: Path) -> None:
        while folder != stop and folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent

    def forget_set(self, key: str) -> None:
        """Drop a save folder that has no kept versions (e.g. one only looked at for a copy)."""
        row = self.set_row(key)
        if row is None or self.db.execute("SELECT 1 FROM versions WHERE set_key = ? LIMIT 1", (key,)).fetchone():
            return
        self.db.execute("DELETE FROM files WHERE set_key = ?", (key,))
        self.db.execute("DELETE FROM save_sets WHERE key = ?", (key,))
        self.db.commit()
        folder = self.current_path(row.dir)
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
            self._remove_empty_parents(folder.parent, self.current_root)

    def sets(self) -> list[SetRow]:
        rows = self.db.execute(
            "SELECT key, title_id, kind, remote_path, dir, first_seen, last_seen FROM save_sets ORDER BY dir"
        ).fetchall()
        return [SetRow(r[0], r[1], r[2], r[3], r[4], parse_iso(r[5]), parse_iso(r[6])) for r in rows]

    def set_row(self, key: str) -> SetRow | None:
        r = self.db.execute(
            "SELECT key, title_id, kind, remote_path, dir, first_seen, last_seen FROM save_sets WHERE key = ?", (key,)
        ).fetchone()
        return SetRow(r[0], r[1], r[2], r[3], r[4], parse_iso(r[5]), parse_iso(r[6])) if r else None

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

    # ------------------------------------------------------------------ objects: each file's bytes, once

    def blob_path(self, sha: str) -> Path:
        return self.objects_root / sha[:2] / f"{sha}.gz"

    def has_blob(self, sha: str) -> bool:
        return self.blob_path(sha).is_file()

    def put_blob(self, source: Path, sha: str) -> int:
        """Keep the file at `source` (whose SHA-256 is `sha`). Returns the bytes added (0 if kept already)."""
        target = self.blob_path(sha)
        if target.is_file():
            return 0
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f"{target.name}.{os.getpid()}-{threading.get_ident()}.part")
        with open(source, "rb") as src, open(partial, "wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=6, mtime=0) as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
        os.replace(partial, target)
        return target.stat().st_size

    def open_blob(self, sha: str) -> BinaryIO:
        return gzip.open(self.blob_path(sha), "rb")  # type: ignore[return-value]

    def blob_bytes(self, sha: str) -> bytes:
        with self.open_blob(sha) as handle:
            return handle.read()

    def collect_garbage(self) -> tuple[int, int]:
        """Delete objects no kept version uses. Returns (objects, bytes) removed."""
        used = {row[0] for row in self.db.execute("SELECT DISTINCT sha256 FROM version_files")}
        used.update(row[0] for row in self.db.execute("SELECT DISTINCT sha256 FROM oled_files"))
        removed = freed = 0
        stale = time.time() - 3600
        for path in self.objects_root.glob("*/*"):
            name = path.name
            if name.endswith(".part"):
                if path.stat().st_mtime < stale:
                    path.unlink(missing_ok=True)
                continue
            if name.endswith(".gz") and name[:-3] not in used:
                freed += path.stat().st_size
                path.unlink(missing_ok=True)
                removed += 1
        for folder in self.objects_root.iterdir():
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        return removed, freed

    def stored_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.objects_root.glob("*/*.gz"))

    # ------------------------------------------------------------------ versions

    def versions(self, set_key: str) -> list[Version]:
        """Newest first."""
        rows = self.db.execute(
            f"SELECT {_VERSION_COLUMNS} FROM versions WHERE set_key = ? ORDER BY captured_at DESC, id DESC", (set_key,)
        ).fetchall()
        return [_version(r) for r in rows]

    def version(self, version_id: int) -> Version | None:
        row = self.db.execute(f"SELECT {_VERSION_COLUMNS} FROM versions WHERE id = ?", (version_id,)).fetchone()
        return _version(row) if row else None

    def latest_version(self, set_key: str) -> Version | None:
        row = self.db.execute(
            f"SELECT {_VERSION_COLUMNS} FROM versions WHERE set_key = ? ORDER BY captured_at DESC, id DESC LIMIT 1",
            (set_key,),
        ).fetchone()
        return _version(row) if row else None

    def version_files(self, version_id: int) -> dict[str, FileRef]:
        rows = self.db.execute("SELECT relpath, sha256, size FROM version_files WHERE version_id = ?", (version_id,))
        return {r[0]: FileRef(r[1], r[2]) for r in rows}

    def update_version(self, version_id: int, pinned: bool | None = None, note: str | None = None) -> None:
        if pinned is not None:
            self.db.execute("UPDATE versions SET pinned = ? WHERE id = ?", (int(pinned), version_id))
        if note is not None:
            self.db.execute("UPDATE versions SET note = ? WHERE id = ?", (note, version_id))
        self.db.commit()

    def unique_label(self, set_key: str, moment: datetime) -> str:
        base = moment.astimezone().strftime("%Y-%m-%d_%H-%M-%S")
        taken = {r[0] for r in self.db.execute("SELECT label FROM versions WHERE set_key = ? AND label LIKE ?", (set_key, base + "%"))}
        label, n = base, 2
        while label in taken:
            label, n = f"{base}-{n}", n + 1
        return label

    def add_version(
        self, set_key: str, moment: datetime, label: str, reason: str, manifest: str, files: dict[str, FileRef]
    ) -> int:
        """Record a version. Every file's object must be kept already (put_blob)."""
        cursor = self.db.execute(
            "INSERT INTO versions (set_key, captured_at, label, reason, manifest, files, bytes, archive) VALUES (?, ?, ?, ?, ?, ?, ?, '')",
            (set_key, iso(moment), label, reason, manifest, len(files), sum(f.size for f in files.values())),
        )
        version_id = int(cursor.lastrowid)
        self.db.executemany(
            "INSERT INTO version_files (version_id, relpath, sha256, size) VALUES (?, ?, ?, ?)",
            [(version_id, rel, ref.sha256, ref.size) for rel, ref in files.items()],
        )
        self.db.commit()
        return version_id

    def delete_version(self, version: Version) -> None:
        """Forget a version. Its objects stay until collect_garbage()."""
        if version.archive:
            path = self.archive_path(version.archive)
            if path.exists():
                path.unlink()
                self._remove_empty_parents(path.parent, self.archive_root)
        self.db.execute("DELETE FROM version_files WHERE version_id = ?", (version.id,))
        self.db.execute("DELETE FROM versions WHERE id = ?", (version.id,))
        self.db.commit()

    def write_zip(self, version: Version, out: BinaryIO, extra: dict | None = None) -> None:
        """A version as a zip file: its files as on the console, and _savekeeper.json."""
        files = self.version_files(version.id)
        manifest = {
            **(extra or {}),
            "captured_at": iso(version.captured_at),
            "label": version.label,
            "reason": version.reason,
            **({"note": version.note} if version.note else {}),
            **({"pinned": True} if version.pinned else {}),
            "files": {rel: {"size": ref.size, "sha256": ref.sha256} for rel, ref in sorted(files.items())},
        }
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            for rel, ref in sorted(files.items()):
                info = zipfile.ZipInfo(rel, date_time=version.captured_at.astimezone().timetuple()[:6])
                info.compress_type = zipfile.ZIP_DEFLATED
                with self.open_blob(ref.sha256) as src, archive.open(info, "w") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
            archive.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2, ensure_ascii=False))

    # ------------------------------------------------------------------ 0.1's zips -> objects

    def legacy_versions(self) -> list[Version]:
        rows = self.db.execute(f"SELECT {_VERSION_COLUMNS} FROM versions WHERE archive != '' ORDER BY id").fetchall()
        return [_version(r) for r in rows]

    def convert_legacy(self) -> int:
        """Move the versions 0.1 kept as zip files into objects. Returns how many were converted."""
        converted = 0
        for version in self.legacy_versions():
            path = self.archive_path(version.archive)
            if not path.is_file():
                log.warning("version %s of %s: %s is missing; forgetting it", version.label, version.set_key, path)
                self.db.execute("DELETE FROM versions WHERE id = ?", (version.id,))
                self.db.commit()
                continue
            staging = self.new_staging()
            try:
                files: dict[str, FileRef] = {}
                with zipfile.ZipFile(path) as archive:
                    for info in archive.infolist():
                        if info.is_dir() or info.filename == MANIFEST_NAME:
                            continue
                        target = staging / "file"
                        with archive.open(info) as src, open(target, "wb") as dst:
                            shutil.copyfileobj(src, dst, 1 << 20)
                        sha = sha256_file(target)
                        self.put_blob(target, sha)
                        files[info.filename] = FileRef(sha, info.file_size)
                self.db.execute("DELETE FROM version_files WHERE version_id = ?", (version.id,))
                self.db.executemany(
                    "INSERT INTO version_files (version_id, relpath, sha256, size) VALUES (?, ?, ?, ?)",
                    [(version.id, rel, ref.sha256, ref.size) for rel, ref in files.items()],
                )
                self.db.execute("UPDATE versions SET archive = '' WHERE id = ?", (version.id,))
                self.db.commit()
                path.unlink()
                self._remove_empty_parents(path.parent, self.archive_root)
                converted += 1
            finally:
                shutil.rmtree(staging, ignore_errors=True)
        if self.archive_root.is_dir() and not any(self.archive_root.rglob("*.zip")):
            shutil.rmtree(self.archive_root, ignore_errors=True)
        return converted

    # ------------------------------------------------------------------ pictures

    def artwork(self, title_id: str) -> Path | None:
        """The picture to show for a title: one set by hand, else its cover, else its icon."""
        for kind in ARTWORK_KINDS:
            path = self.artwork_file(kind, title_id)
            if path:
                return path
        return None

    def artwork_file(self, kind: str, title_id: str) -> Path | None:
        folder = self.artwork_root / kind
        for ext in IMAGE_TYPES:
            path = folder / f"{title_id}{ext}"
            if path.is_file():
                return path
        return None

    def set_artwork(self, kind: str, title_id: str, data: bytes, ext: str) -> Path:
        folder = self.artwork_root / kind
        folder.mkdir(parents=True, exist_ok=True)
        self.remove_artwork(kind, title_id)
        target = folder / f"{title_id}{ext}"
        partial = target.with_name(target.name + ".part")
        partial.write_bytes(data)
        os.replace(partial, target)
        return target

    def remove_artwork(self, kind: str, title_id: str) -> None:
        for ext in IMAGE_TYPES:
            (self.artwork_root / kind / f"{title_id}{ext}").unlink(missing_ok=True)

    # ------------------------------------------------------------------ the web interface's choices

    def prefs(self) -> dict:
        return {key: json.loads(value) for key, value in self.db.execute("SELECT key, value FROM prefs")}

    def set_prefs(self, values: dict) -> None:
        self.db.executemany(
            "INSERT INTO prefs (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [(key, json.dumps(value)) for key, value in values.items()],
        )
        self.db.commit()

    # ------------------------------------------------------------------ what happened

    def add_event(
        self, kind: str, message: str, title_id: str | None = None, set_key: str | None = None, data: dict | None = None
    ) -> int:
        cursor = self.db.execute(
            "INSERT INTO events (at, kind, title_id, set_key, message, data) VALUES (?, ?, ?, ?, ?, ?)",
            (iso(now_utc()), kind, title_id, set_key, message, json.dumps(data or {})),
        )
        self.db.commit()
        return int(cursor.lastrowid)

    def events(self, limit: int = 50, open_only: bool = False, kinds: tuple[str, ...] = ()) -> list[Event]:
        sql = "SELECT id, at, kind, title_id, set_key, message, data, dismissed FROM events"
        where: list[str] = []
        params: list[object] = []
        if open_only:
            where.append("dismissed = 0")
        if kinds:
            where.append(f"kind IN ({', '.join('?' for _ in kinds)})")
            params.extend(kinds)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ?"
        rows = self.db.execute(sql, (*params, limit)).fetchall()
        return [Event(r[0], parse_iso(r[1]), r[2], r[3], r[4], r[5], json.loads(r[6] or "{}"), bool(r[7])) for r in rows]

    def dismiss_event(self, event_id: int) -> None:
        self.db.execute("UPDATE events SET dismissed = 1 WHERE id = ?", (event_id,))
        self.db.commit()

    def start_run(self, trigger: str) -> int:
        cursor = self.db.execute("INSERT INTO runs (started, trigger) VALUES (?, ?)", (iso(now_utc()), trigger))
        self.db.commit()
        return int(cursor.lastrowid)

    def finish_run(self, run_id: int, **fields: object) -> None:
        allowed = ("protocol", "folders", "new_versions", "fetched_files", "fetched_bytes", "error")
        names = [name for name in fields if name in allowed]
        assignments = "".join(f", {name} = ?" for name in names)
        self.db.execute(
            f"UPDATE runs SET finished = ?{assignments} WHERE id = ?",
            (iso(now_utc()), *[fields[name] for name in names], run_id),
        )
        self.db.commit()

    _RUN_COLUMNS = ("id", "started", "finished", "trigger", "protocol", "folders", "new_versions", "fetched_files", "fetched_bytes", "error")

    def runs(self, limit: int = 20) -> list[dict]:
        rows = self.db.execute(f"SELECT {', '.join(self._RUN_COLUMNS)} FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(zip(self._RUN_COLUMNS, r)) for r in rows]

    def last_good_run(self) -> dict | None:
        row = self.db.execute(
            f"SELECT {', '.join(self._RUN_COLUMNS)} FROM runs WHERE finished IS NOT NULL AND error IS NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return dict(zip(self._RUN_COLUMNS, row)) if row else None

    # ------------------------------------------------------------------ status file

    def write_status(self, status: dict) -> None:
        target = self.root / "status.json"
        temporary = target.with_name(f"status.json.{os.getpid()}-{threading.get_ident()}.part")
        temporary.write_text(json.dumps(status, indent=2, default=str), encoding="utf-8")
        os.replace(temporary, target)

    def read_status(self) -> dict:
        try:
            return json.loads((self.root / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def clear_staging(self) -> None:
        cutoff = time.time() - 3600
        for child in self.staging_root.iterdir():
            try:
                if child.stat().st_mtime > cutoff:
                    continue  # perhaps another backup's, still working
            except OSError:
                continue
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
