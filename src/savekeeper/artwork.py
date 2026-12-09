"""Pictures for the web interface, from what nx2-flow keeps on the SD card:

  /nx2-flow/covers/<id>.jpg|png   a game's front cover (<id>: its title id, or the GameTDB code
                                  that covers/ids.txt names for it)
  /nx2-flow/cache/<id>.jpg        the game's icon, as the menu shows it

They are fetched only when new or changed. A picture set by hand in the web interface wins."""

from __future__ import annotations

import logging
import posixpath

from savekeeper.discover import TITLE_ID
from savekeeper.remote import NotFound, Remote, join
from savekeeper.store import IMAGE_TYPES, Store

log = logging.getLogger(__name__)

COVERS = "/nx2-flow/covers"
ICONS = "/nx2-flow/cache"
MAX_BYTES = 8 << 20


def _codes(remote: Remote) -> dict[str, str]:
    """covers/ids.txt: <title id>=<GameTDB code>, as code -> title id."""
    try:
        text = remote.read_bytes(join(COVERS, "ids.txt")).decode("utf-8", "replace")
    except NotFound:
        return {}
    codes = {}
    for line in text.splitlines():
        if "=" in line:
            title_id, code = (part.strip() for part in line.split("=", 1))
            if TITLE_ID.match(title_id) and code:
                codes[code.lower()] = title_id.lower()
    return codes


def fetch_artwork(remote: Remote, store: Store, title_ids: set[str]) -> int:
    """Fetch the covers and icons of these titles that are new or changed. Returns how many."""
    fetched = 0
    for folder, kind in ((COVERS, "cover"), (ICONS, "icon")):
        try:
            entries = remote.list(folder)
        except NotFound:
            continue
        codes = _codes(remote) if kind == "cover" and any(e.name == "ids.txt" for e in entries) else {}
        for entry in entries:
            stem, ext = posixpath.splitext(entry.name)
            ext = ext.lower()
            if entry.is_dir or ext not in IMAGE_TYPES or entry.size > MAX_BYTES:
                continue
            title_id = stem.lower() if TITLE_ID.match(stem) else codes.get(stem.lower())
            if title_id is None or title_id not in title_ids:
                continue
            have = store.artwork_file(kind, title_id)
            if have is not None and have.suffix == ext and have.stat().st_size == entry.size:
                continue
            store.set_artwork(kind, title_id, remote.read_bytes(join(folder, entry.name)), ext)
            fetched += 1
    if fetched:
        log.info("fetched %d picture(s) from the console", fetched)
    return fetched
