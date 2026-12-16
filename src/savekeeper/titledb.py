"""Names and icons for games nx2-flow doesn't name, from a title database on the internet.

Off until it is turned on in the web interface. Then, after each backup, the games without a
name (or with only one taken from a file's name) are looked up in the database at TITLE_DB_URL,
by default blawar/titledb's list of eShop titles. A game without any picture gets the icon the
database names.

The database is large, so it is downloaded at most once a week, read piece by piece and boiled
down to DATA_DIR/titledb/index.json (title id -> name and icon address). A name found on the
console itself wins over the database's, and a name given in the web interface over both."""

from __future__ import annotations

import json
import logging
import os
import posixpath
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Iterator
from datetime import timedelta
from typing import TextIO

from savekeeper import __version__
from savekeeper.config import Config
from savekeeper.discover import TITLE_ID, better
from savekeeper.store import IMAGE_TYPES, Store, iso, now_utc

log = logging.getLogger(__name__)

SOURCE = "title database"
REFRESH = timedelta(days=7)
MAX_ICON = 2 << 20
STATE_KEY = "state.title_lookup"  # in the prefs table: how the last lookup went
_running = threading.Lock()
_CONTENT_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


class TitleDbError(Exception):
    """The title database can't be fetched or read."""


# ---------------------------------------------------------------------- reading the database


def iter_entries(handle: TextIO, chunk_size: int = 1 << 20) -> Iterator[tuple[str | None, object]]:
    """The entries of a JSON object ({key: value, ...}) or list ([value, ...]), one at a time, so
    a file of hundreds of megabytes never has to be in memory whole. Yields (key, value), with
    None as the key for a list's items."""
    decoder = json.JSONDecoder()
    buffer, pos, eof = "", 0, False

    def fill() -> bool:
        nonlocal buffer, pos, eof
        more = handle.read(chunk_size)
        if not more:
            eof = True
            return False
        buffer, pos = buffer[pos:] + more, 0
        return True

    def skip() -> None:  # whitespace, and the commas between entries
        nonlocal pos
        while True:
            while pos < len(buffer) and buffer[pos] in " \t\r\n,":
                pos += 1
            if pos < len(buffer) or not fill():
                return

    def decode() -> object:
        nonlocal pos
        while True:
            try:
                value, end = decoder.raw_decode(buffer, pos)
            except json.JSONDecodeError as exc:
                if eof or not fill():
                    raise TitleDbError(f"the title database isn't valid JSON: {exc}") from exc
                continue
            if end == len(buffer) and not eof and fill():
                continue  # a number may go on in the next piece
            pos = end
            return value

    skip()
    if pos >= len(buffer) or buffer[pos] not in "{[":
        raise TitleDbError("the title database is neither a JSON object nor a list")
    closer = "}" if buffer[pos] == "{" else "]"
    pos += 1
    while True:
        skip()
        if pos >= len(buffer):
            raise TitleDbError("the title database ends too soon")
        if buffer[pos] == closer:
            return
        if closer == "]":
            yield None, decode()
            continue
        key = decode()
        skip()
        if pos >= len(buffer) or buffer[pos] != ":":
            raise TitleDbError("the title database isn't valid JSON")
        pos += 1
        skip()
        yield (key if isinstance(key, str) else None), decode()


def build_index(handle: TextIO) -> dict[str, list]:
    """title id -> [name, icon address or None]. Understands blawar/titledb's files
    ({"<nsu id>": {"id": "<title id>", "name": ..., "iconUrl": ...}}), a plain
    {"<title id>": "<name>"} and lists of objects with an id and a name."""
    index: dict[str, list] = {}
    for key, value in iter_entries(handle):
        title_id = name = icon = None
        if isinstance(value, str):
            title_id, name = key, value
        elif isinstance(value, dict):
            title_id = value.get("id") or value.get("titleId") or value.get("title_id") or key
            name = value.get("name") or value.get("title")
            icon = value.get("iconUrl") or value.get("icon")
        if not (isinstance(title_id, str) and TITLE_ID.match(title_id) and isinstance(name, str) and name.strip()):
            continue
        if not (isinstance(icon, str) and icon.lower().startswith(("http://", "https://"))):
            icon = None
        index.setdefault(title_id.lower(), [" ".join(name.split()), icon])
    return index


# ---------------------------------------------------------------------- fetching it


def _open(url: str, timeout: float):
    request = urllib.request.Request(url, headers={"User-Agent": f"nx2-savekeeper/{__version__}"})
    return urllib.request.urlopen(request, timeout=timeout)  # http(s) or file:, see Config.validate


def read_index(store: Store) -> dict | None:
    try:
        kept = json.loads((store.root / "titledb" / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return kept if isinstance(kept, dict) and isinstance(kept.get("titles"), dict) else None


def load_index(cfg: Config, store: Store, force: bool = False) -> dict[str, list]:
    """The boiled-down database: the one kept, if it is less than a week old and from the same
    address, else a fresh download (or, if that fails, the old one)."""
    folder = store.root / "titledb"
    folder.mkdir(parents=True, exist_ok=True)
    index_path = folder / "index.json"
    kept = read_index(store)
    if (
        kept and kept.get("url") == cfg.title_db_url and not force
        and time.time() - index_path.stat().st_mtime < REFRESH.total_seconds()
    ):
        return kept["titles"]
    download = folder / f"download.{os.getpid()}-{threading.get_ident()}.part"
    try:
        log.info("fetching the title database from %s", cfg.title_db_url)
        with _open(cfg.title_db_url, max(cfg.timeout, 60)) as response, open(download, "wb") as out:
            while chunk := response.read(1 << 20):
                out.write(chunk)
        with open(download, encoding="utf-8", errors="replace") as handle:
            titles = build_index(handle)
        if not titles:
            raise TitleDbError("the title database names no games")
        partial = index_path.with_name("index.json.part")
        partial.write_text(json.dumps({"url": cfg.title_db_url, "made": iso(now_utc()), "titles": titles}), encoding="utf-8")
        os.replace(partial, index_path)
        log.info("the title database names %d games", len(titles))
        return titles
    except (OSError, TitleDbError) as exc:  # urllib's errors are OSErrors
        if kept and kept.get("titles"):
            log.warning("couldn't fetch the title database (%s); using the one from %s", exc, kept.get("made"))
            return kept["titles"]
        raise TitleDbError(f"couldn't fetch the title database from {cfg.title_db_url}: {exc}") from exc
    finally:
        download.unlink(missing_ok=True)


def _icon(url: str, timeout: float) -> tuple[bytes, str] | None:
    with _open(url, timeout) as response:
        data = response.read(MAX_ICON + 1)
        kind = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if len(data) > MAX_ICON or not data:
        return None
    ext = _CONTENT_TYPES.get(kind) or posixpath.splitext(urllib.parse.urlparse(url).path)[1].lower()
    if ext == ".jpeg":
        ext = ".jpg"
    return (data, ext) if ext in IMAGE_TYPES else None


# ---------------------------------------------------------------------- looking games up


def wanted(store: Store) -> tuple[set[str], set[str]]:
    """The titles that could use a name, and those that have no picture at all."""
    title_ids = {row.title_id for row in store.sets() if row.title_id}
    # Games only on the OLED stand on the shelf as well, so they need a name and a picture too.
    oled = {row[0] for row in store.db.execute("SELECT DISTINCT title FROM oled_versions")}
    names = {t for t in title_ids | oled if store.found_name(t) is None or better(SOURCE, store.title_source(t))}
    pictures = {t for t in title_ids | oled if store.artwork(t) is None}
    return names, pictures


def lookup(cfg: Config, store: Store, force: bool = False) -> dict:
    """Name the games the database knows and the console doesn't. Returns what was done; raises
    TitleDbError when the database can't be had."""
    with _running:
        need_names, need_pictures = wanted(store)
        result = {"named": 0, "pictures": 0, "known": 0, "missing": 0}
        if not need_names and not need_pictures and not force:
            return result
        index = load_index(cfg, store, force=force)
        result["known"] = len(index)
        for title_id in sorted(need_names | need_pictures):
            entry = index.get(title_id)
            if entry is None:
                result["missing"] += title_id in need_names
                continue
            name, icon = entry
            if title_id in need_names and store.found_name(title_id) != name:
                store.set_title(title_id, name, SOURCE)
                result["named"] += 1
                log.info("title %s is %s (from the title database)", title_id, name)
            if icon and title_id in need_pictures:
                try:
                    picture = _icon(icon, cfg.timeout)
                except OSError as exc:
                    log.info("couldn't fetch the icon of %s: %s", title_id, exc)
                    picture = None
                if picture:
                    store.set_artwork("icon", title_id, *picture)
                    result["pictures"] += 1
        return result


def lookup_after_backup(cfg: Config, store: Store) -> None:
    """Run by every backup when the lookup is on; problems are noted, never raised."""
    if not store.prefs().get("title_lookup"):
        return
    try:
        result = lookup(cfg, store)
        state = {"at": iso(now_utc()), "error": None, **result}
    except TitleDbError as exc:
        log.warning("%s", exc)
        state = {"at": iso(now_utc()), "error": str(exc)}
    previous = store.prefs().get(STATE_KEY) or {}
    if state.get("error") or state.get("named") or state.get("pictures") or not previous:
        store.set_prefs({STATE_KEY: state})
