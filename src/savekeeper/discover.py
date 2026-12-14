"""Finding the save folders on the SD card, and the games' names.

nx2-flow keeps a game's saves on the card, beside its logs:
  /nx2-flow/<title id>/save/        started with the game loader
  /nx2-flow/<title id>/lfs-save*/   started through LayeredFS (one folder per save slot)
  /nx2-flow/<title id>/saves/       a few games keep a folder of their own there
  /nx2/.donor-saves/<title id>/     copies nx2-flow made of a donor title's own saves
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from savekeeper.config import Config
from savekeeper.remote import NotFound, Remote, RemoteError, join
from savekeeper.store import SaveSet, Store, slug

log = logging.getLogger(__name__)

TITLE_ID = re.compile(r"^[0-9a-fA-F]{16}$")
SAVE_FOLDER = re.compile(r"^(save|saves|lfs-save.*|save-lfs.*)$", re.IGNORECASE)
GAME_ROOT = "/nx2-flow"
DONOR_ROOT = "/nx2/.donor-saves"
GAMES = "/nx2-flow/games"
RECHECK_NAMES = timedelta(hours=24)


def discover_sets(remote: Remote, cfg: Config) -> list[SaveSet]:
    sets: list[SaveSet] = []
    try:
        top = remote.list(GAME_ROOT)
    except NotFound:
        log.warning("%s isn't on the SD card: is nx2-flow installed?", GAME_ROOT)
        top = []
    for entry in sorted(top, key=lambda e: e.name.lower()):
        if not entry.is_dir or not TITLE_ID.match(entry.name):
            continue
        title_id = entry.name.lower()
        try:
            inside = remote.list(join(GAME_ROOT, entry.name))
        except NotFound:
            continue
        for sub in sorted(inside, key=lambda e: e.name.lower()):
            if sub.is_dir and SAVE_FOLDER.match(sub.name):
                sets.append(SaveSet(f"{title_id}/{sub.name}", title_id, sub.name, join(GAME_ROOT, entry.name, sub.name)))
    if cfg.n_launcher:
        root = "/switch/n-launcher"
        try:
            for game in remote.list(root):
                if game.is_dir and TITLE_ID.fullmatch(game.name):
                    tid = game.name.lower()
                    for folder in remote.list(join(root, game.name)):
                        if folder.is_dir and folder.name in ("save", "lfs-save"):
                            kind = f"n-launcher-{folder.name}"
                            sets.append(SaveSet(f"{tid}/{kind}", tid, kind, join(root, game.name, folder.name)))
        except NotFound:
            pass
    if cfg.include_donor_saves:
        try:
            donors = remote.list(DONOR_ROOT)
        except NotFound:
            donors = []
        for entry in sorted(donors, key=lambda e: e.name.lower()):
            if entry.is_dir and TITLE_ID.match(entry.name):
                title_id = entry.name.lower()
                sets.append(SaveSet(f"donor/{title_id}", title_id, "donor-saves", join(DONOR_ROOT, entry.name)))
    for path in cfg.extra_paths:
        sets.append(SaveSet(f"extra/{slug(path)}", None, "extra", path.rstrip("/") or "/"))
    return sets


# ---------------------------------------------------------------------- names

_BRACKETS = re.compile(r"\s*\[[^\]]*\]")
_PACKAGE = re.compile(r"\.(nup|nsp|nsz|xci|xcz)(\.\d+|\.part\d+)?$", re.IGNORECASE)
_LAYERED_FIRST = re.compile(r"^(?P<name>.+?) \((?P<tid>[0-9a-fA-F]{16})\)")
_LAYERED_DONOR = re.compile(r"the donor: (?P<tid>[0-9a-fA-F]{16}), (?P<name>.+?) \(runs as", re.IGNORECASE)
_LOADER_FIRST = re.compile(r"^\[game\] sdmc:/nx2-flow/games/(?P<file>.+?): the game (?P<tid>[0-9a-fA-F]{16})")
_ID_IN_NAME = re.compile(r"\[([0-9a-fA-F]{16})\]")


_VERSION_AT_END = re.compile(r"[\s_-]+v?\d+(?:\.\d+){1,3}$", re.IGNORECASE)
_SEPARATORS = re.compile(r"[-_.]+")


def clean_title(text: str, from_file: bool = False) -> str:
    """A title as people write it. A package's file name loses its extension, its [tags] and a
    version at the end ("Game 2.0.1"), and words joined by dashes get spaces ("Some-Game")."""
    text = _PACKAGE.sub("", text.strip())
    text = _BRACKETS.sub("", text).strip()
    if from_file:
        text = _VERSION_AT_END.sub("", text)
        if " " not in text.strip():
            text = _SEPARATORS.sub(" ", text)
    return " ".join(text.split())


class _Found:
    """The best name seen for each title id: from the game's own data over a file's name."""

    RANK = {"control data": 0, "file name": 1}

    def __init__(self) -> None:
        self.names: dict[str, tuple[str, str]] = {}

    def offer(self, title_id: str, name: str, source: str) -> None:
        title_id, name = title_id.lower(), clean_title(name, from_file=source == "file name")
        if not name:
            return
        held = self.names.get(title_id)
        if held is None or self.RANK[source] < self.RANK[held[1]]:
            self.names[title_id] = (name, source)

    def has(self, title_id: str) -> bool:
        return title_id in self.names

    def settled(self, title_id: str) -> bool:
        """Named from the game's own data: nothing better to look for."""
        return self.names.get(title_id, ("", ""))[1] == "control data"


def _text(remote: Remote, path: str) -> str:
    return remote.read_bytes(path).decode("utf-8", "replace")


# Where a name came from, best first. A name given in the web interface wins over all of them
# (Store.title_name), without replacing the one found.
SOURCES = ("control data", "title database", "file name")


def better(source: str, than: str | None) -> bool:
    return than not in SOURCES or SOURCES.index(source) < SOURCES.index(than)


def resolve_titles(remote: Remote, store: Store, title_ids: set[str], moment: datetime) -> None:
    """Find names for title ids that have none yet, or only one from a file's name or the title
    database (each one looked for at most once a day)."""
    due = set()
    for title_id in title_ids:
        if store.found_name(title_id) and store.title_source(title_id) == "control data":
            continue
        checked = store.title_checked(title_id)
        if checked is None or moment - checked > RECHECK_NAMES:
            due.add(title_id)
    if not due:
        return
    found = _Found()
    try:
        _from_game_folders(remote, due, found)
        if any(not found.settled(t) for t in due):
            _from_games_folder(remote, due, found)
    except RemoteError as exc:
        if not isinstance(exc, NotFound):
            raise
    for title_id, (name, source) in found.names.items():
        held, held_source = store.found_name(title_id), store.title_source(title_id)
        if (
            held is None
            or better(source, held_source)
            or (held_source == source == "file name" and name != held)
        ):
            store.set_title(title_id, name, source)
            log.info("title %s is %s (from its %s)", title_id, name, source)
    store.mark_checked(due, moment)


def _from_game_folders(remote: Remote, due: set[str], found: _Found) -> None:
    # The folders' names as the card has them (the ids are kept in lower case here).
    try:
        folders = {e.name.lower(): e.name for e in remote.list(GAME_ROOT) if e.is_dir}
    except NotFound:
        return
    for title_id in sorted(due):
        folder = folders.get(title_id)
        if folder is None:
            continue
        try:
            entries = {e.name: e for e in remote.list(join(GAME_ROOT, folder))}
        except NotFound:
            continue
        layered = entries.get("layered-log.txt")
        if layered is not None and not layered.is_dir and layered.size < 1 << 20:
            for line in _text(remote, join(GAME_ROOT, folder, "layered-log.txt")).splitlines():
                if match := _LAYERED_FIRST.match(line):
                    found.offer(match["tid"], match["name"], "control data")
                if match := _LAYERED_DONOR.search(line):
                    found.offer(match["tid"], match["name"], "control data")
        loader = entries.get("log.txt")
        if not found.has(title_id) and loader is not None and not loader.is_dir and loader.size < 4 << 20:
            first = _text(remote, join(GAME_ROOT, folder, "log.txt")).split("\n", 1)[0]
            if match := _LOADER_FIRST.match(first):
                found.offer(match["tid"], match["file"].rsplit("/", 1)[-1], "file name")


def _from_games_folder(remote: Remote, due: set[str], found: _Found) -> None:
    try:
        games = remote.list(GAMES)
    except NotFound:
        return
    for entry in games:
        if not entry.is_dir and (match := _ID_IN_NAME.search(entry.name)):
            found.offer(match[1], entry.name, "file name")
    for entry in games:
        if all(found.settled(t) for t in due):
            return
        if not entry.is_dir:
            continue
        try:
            info = _text(remote, join(GAMES, entry.name, "info.txt"))
        except NotFound:
            continue
        fields = dict(line.split("=", 1) for line in info.splitlines() if "=" in line)
        title_id, title = fields.get("title_id", "").strip(), fields.get("title", "").strip()
        if TITLE_ID.match(title_id) and title:
            found.offer(title_id, title, "control data")
