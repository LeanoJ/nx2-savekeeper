"""uNSS .sar and JKSV ZIP interchange. Call mutations under DataLock."""

from __future__ import annotations

import hashlib
import re
import stat
import tempfile
import time
import uuid
import zipfile
import zlib
from pathlib import Path
from typing import BinaryIO

from savekeeper.store import FileRef, Store, iso, now_utc

MAX_ARCHIVE = 512 << 20
MAX_CONTENT = 1 << 30
MAX_FILES = 16384
Files = dict[str, FileRef]


def identity(player: str, title: str) -> tuple[str, str]:
    if (
        not isinstance(player, str)
        or not re.fullmatch(r"[^/\\?#%\x00-\x1f\x7f]{1,32}", player)
        or player.strip() in ("", ".", "..")
    ):
        raise ValueError("Invalid uNSS nickname")
    if not isinstance(title, str) or not re.fullmatch("[0-9A-Fa-f]{16}", title):
        raise ValueError("Expected a 16-digit hexadecimal title ID")
    return player, title.lower()


def valid_path(path: str) -> None:
    if (
        re.search(r'[\\:*?"<>|\x00-\x1f\x7f]', path)
        or len(path.encode()) > 480
        or any(
            not part
            or part.endswith((".", " "))
            or len(part.encode()) > 255
            or re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", part)
            for part in path.split("/")
        )
        or path.lower().endswith(".ttpart")
    ):
        raise ValueError("Unsafe or unsupported save path")


def check_files(files: Files) -> None:
    if not files or not any(ref.size for ref in files.values()):
        raise ValueError("Empty save")
    if len(files) > MAX_FILES or sum(f.size for f in files.values()) > MAX_CONTENT:
        raise ValueError("Save exceeds size or file limit")
    names = {path.casefold() for path in files}
    if len(names) != len(files):
        raise ValueError("Ambiguous filenames")
    for path in files:
        valid_path(path)
        parts = path.casefold().split("/")
        if any("/".join(parts[:i]) in names for i in range(1, len(parts))):
            raise ValueError("File and folder overlap")


def digest(files: Files) -> str:
    return hashlib.sha256("\n".join(f"{p}\t{files[p].sha256}" for p in sorted(files)).encode()).hexdigest()


def scope(files: Files, prefix: str) -> Files:
    return {p[len(prefix) :]: f for p, f in files.items() if p.startswith(prefix)}


def issue(store: Store, who: tuple[str, str]) -> str:
    key = uuid.uuid4().hex
    with store.db:
        store.db.execute("DELETE FROM oled_tickets WHERE issued < ?", (time.time() - 900,))
        store.db.execute("INSERT INTO oled_tickets VALUES (?,?,?,?)", (key, *who, int(time.time())))
    return key


def revision_files(store: Store, key: str) -> Files:
    return {
        p: FileRef(sha, size)
        for p, sha, size in store.db.execute("SELECT path,sha256,size FROM oled_files WHERE revision=?", (key,))
    }


def latest(store: Store, who: tuple[str, str]) -> str | None:
    row = store.db.execute(
        "SELECT id FROM oled_versions WHERE player=? AND title=? ORDER BY seq DESC LIMIT 1", who
    ).fetchone()
    return row[0] if row else None


def _read(store: Store, archive: BinaryIO, jksv: bool) -> Files:
    files: Files = {}
    total = 0
    with zipfile.ZipFile(archive) as src, tempfile.NamedTemporaryFile(dir=store.staging_root, delete=False) as tmp:
        tmp.close()
        path = Path(tmp.name)
        try:
            if len(src.infolist()) > MAX_FILES:
                raise ValueError("Too many files")
            for entry in src.infolist():
                name = entry.filename
                if (
                    entry.orig_filename != name
                    or entry.flag_bits & 1
                    or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG, stat.S_IFDIR)
                    or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                ):
                    raise ValueError("Unsupported ZIP entry")
                if entry.is_dir():
                    valid_path(name[:-1])
                    continue
                if jksv:
                    if name == "_savekeeper.json":
                        raise ValueError("Use a JKSV ZIP, without Savekeeper metadata")
                    name = "saves/" + name
                if not name.startswith(("saves/", "bcat/")) or name in files:
                    raise ValueError("Unexpected or duplicate .sar entry")
                valid_path(name)
                total += entry.file_size
                if total > MAX_CONTENT:
                    raise ValueError("Unpacked archive too large")
                sha = hashlib.sha256()
                with src.open(entry) as inp, path.open("wb") as out:
                    while block := inp.read(1 << 20):
                        out.write(block)
                        sha.update(block)
                if path.stat().st_size != entry.file_size:
                    raise ValueError("Incomplete ZIP entry")
                files[name] = FileRef(sha.hexdigest(), entry.file_size)
                store.put_blob(path, sha.hexdigest())
        finally:
            path.unlink(missing_ok=True)
    check_files(files)
    check_files(scope(files, "saves/"))
    return files


def ingest(store: Store, who: tuple[str, str], key: str, archive: BinaryIO, *, jksv: bool = False, keeper: bool = False) -> None:
    if not store.db.execute(
        "SELECT 1 FROM oled_tickets WHERE id=? AND player=? AND title=? AND issued>=?",
        (key, *who, time.time() - 900),
    ).fetchone():
        raise LookupError("Unknown or expired revision")
    try:
        files = _read(store, archive, jksv)
    except (zipfile.BadZipFile, EOFError, zlib.error, NotImplementedError) as exc:
        raise ValueError("Invalid ZIP data") from exc
    with store.db:
        store.db.execute("DELETE FROM oled_tickets WHERE id=?", (key,))
        store.db.execute(
            "INSERT INTO oled_versions(id,player,title,captured,source,digest) VALUES(?,?,?,?,?,?)",
            (key, *who, iso(now_utc()), "Keeper" if keeper else "JKSV" if jksv else "uNSS", digest(scope(files, "saves/"))),
        )
        store.db.executemany(
            "INSERT INTO oled_files VALUES(?,?,?,?)", [(key, p, f.sha256, f.size) for p, f in files.items()]
        )
        store.db.execute(
            "UPDATE console_links SET offer=NULL,expires=NULL,delivered=NULL WHERE player=? AND title=?", who
        )


def write_archive(store: Store, files: Files, output: BinaryIO) -> None:
    check_files(files)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as dest:
        for path, ref in sorted(files.items()):
            sha = hashlib.sha256()
            size = 0
            with store.open_blob(ref.sha256) as inp, dest.open(path, "w") as out:
                while block := inp.read(1 << 20):
                    sha.update(block)
                    size += len(block)
                    out.write(block)
                if sha.hexdigest() != ref.sha256 or size != ref.size:
                    raise ValueError("Backup integrity check failed")
    output.seek(0)
