"""The web interface's server: static files and a JSON API, on Python's own HTTP server.

Everything that touches the console (a backup, a restore, a copy) runs as a job in the
background; the page polls /api/jobs/<id> for its result."""

from __future__ import annotations

import base64
import hmac
import itertools
import json
import logging
import re
import tempfile
import threading
import time
import traceback
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any, Callable

from savekeeper import __version__, bridge, unss
from savekeeper.web import unss_api
from savekeeper.backup import backup
from savekeeper.config import Config
from savekeeper.export import bundle_name, write_bundle
from savekeeper.lock import Busy, DataLock
from savekeeper.messages import language, say
from savekeeper.notify import Notifier
from savekeeper.remote import RemoteError, connect
from savekeeper.restore import (
    EXTRA_MODES,
    PER_USER,
    RestoreError,
    WritePlan,
    copy,
    known_users,
    restore,
    user_folders,
)
from savekeeper.retention import why_kept
from savekeeper.store import ARTWORK_KINDS, IMAGE_TYPES, SetRow, Store, Version, iso, now_utc, safe_name
from savekeeper.titledb import STATE_KEY, TitleDbError, lookup, wanted

log = logging.getLogger(__name__)

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/console-sync.js": ("console-sync.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/strings.js": ("strings.js", "text/javascript; charset=utf-8"),
    # to install the page as an app (a PWA); browsers offer that over HTTPS only
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
}
UPLOAD_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
MAX_UPLOAD = 8 << 20
MAX_NAME = 120  # characters of a name given by hand
MAX_NOTE = 200  # characters of a version's note
WARNING_KINDS = ("new-folder", "shrunk", "error", "stale")
OWN_KINDS = re.compile(r"^(save|saves|lfs-save.*|lfs-saves.*|save-lfs.*)$", re.IGNORECASE)
# What the page lets you choose about how it looks, with the defaults. They are kept in the
# database, so every browser shows the same.
#   art_style   "covers": game cases (a cover, else the icon on a case); "icons": square tiles
#               (the icon, else the cover)
#   show_hosts  show the host games (the copies of /nx2/.donor-saves); they are backed up either way
#   sort        the shelf's order: "recent" (last changed first), "name", "versions" or "size"
#   language    "en" or "de", for the page, the warnings and the notifications
#   title_lookup  look up unknown games in the title database (TITLE_DB_URL) after each backup
PREFS: dict[str, tuple[Any, Callable[[Any], bool]]] = {
    "art_style": ("covers", lambda value: value in ("covers", "icons")),
    "show_hosts": (False, lambda value: isinstance(value, bool)),
    "sort": ("recent", lambda value: value in ("recent", "name", "versions", "size")),
    "language": ("en", lambda value: value in ("en", "de")),
    "title_lookup": (False, lambda value: isinstance(value, bool)),
}


def kind_label(kind: str) -> str:
    lowered = kind.lower()
    if lowered == "save":
        return "Game loader"
    if lowered == "saves":
        return "Loader slots"
    if lowered == "lfs-save":
        return "LayeredFS"
    if lowered.startswith("lfs-saves"):
        return "LayeredFS slots"
    if lowered.startswith(("lfs-save", "save-lfs")):
        return f"LayeredFS ({kind})"
    if lowered == "donor-saves":
        return "Host game"
    return kind


# ---------------------------------------------------------------------- jobs


class Jobs:
    """Work started from the page, run one after another per data folder (DataLock)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.jobs: dict[int, dict] = {}
        self.ids = itertools.count(1)

    def start(self, kind: str, work: Callable[[], Any], **meta: Any) -> dict:
        job = {"id": next(self.ids), "kind": kind, "state": "running", "started": iso(now_utc()), "result": None, "error": None, **meta}
        with self.lock:
            self.jobs[job["id"]] = job
            for old in sorted(self.jobs)[:-50]:
                if self.jobs[old]["state"] != "running":
                    del self.jobs[old]

        def run() -> None:
            try:
                job["result"] = work()
                job["state"] = "done"
            except (RestoreError, RemoteError, Busy, TitleDbError) as exc:
                job["error"], job["state"] = str(exc), "failed"
            except Exception as exc:  # report it on the page, keep the server alive
                log.error("job %s failed:\n%s", kind, traceback.format_exc())
                job["error"], job["state"] = f"unexpected error: {exc}", "failed"
            job["finished"] = iso(now_utc())

        threading.Thread(target=run, name=f"job-{kind}", daemon=True).start()
        return job

    def get(self, job_id: int) -> dict | None:
        return self.jobs.get(job_id)

    def running(self) -> list[dict]:
        return [job for job in self.jobs.values() if job["state"] == "running"]


# ---------------------------------------------------------------------- what the page shows


def version_json(version: Version, keep: str | None = None, changed: int | None = None) -> dict:
    return {
        "id": version.id,
        "label": version.label,
        "captured_at": iso(version.captured_at),
        "reason": version.reason,
        "files": version.files,
        "bytes": version.bytes,
        "keep": keep,
        "changed": changed,
        "pinned": version.pinned,
        "note": version.note,
    }


def set_json(store: Store, row: SetRow) -> dict:
    latest = store.latest_version(row.key)
    count = store.db.execute("SELECT COUNT(*) FROM versions WHERE set_key = ?", (row.key,)).fetchone()[0]
    return {
        "key": row.key,
        "kind": row.kind,
        "label": kind_label(row.kind),
        "remote_path": row.remote_path,
        "versions": count,
        "latest": version_json(latest) if latest else None,
        "last_seen": iso(row.last_seen),
        "own": bool(OWN_KINDS.match(row.kind)),
    }


def _oled(store: Store, on_switch: set[str]) -> dict[str, list[dict]]:
    """For each title: every OLED profile's last copy, where it came from and how it stands against the Switch 2."""
    result: dict[str, list[dict]] = {}
    rows = store.db.execute(
        "SELECT player,title,COUNT(*),MAX(seq) FROM oled_versions GROUP BY player,title ORDER BY player"
    ).fetchall()
    for player, title, count, seq in rows:
        last, at, source = store.db.execute(
            "SELECT id,captured,source FROM oled_versions WHERE seq=?", (seq,)
        ).fetchone()
        try:
            state = bridge.compare(store, (player, title)).state
        except LookupError:
            # No linked Switch 2 slot: the Switch 2 doesn't have the game, or not yet for this profile.
            state = "waiting" if title in on_switch else "only"
        result.setdefault(title, []).append(
            {"player": player, "at": at, "source": source, "versions": count, "state": state, "id": last}
        )
    return result


def games_json(store: Store) -> dict:
    names = store.titles()
    settings = store.title_settings()
    pinned = dict(
        store.db.execute(
            "SELECT s.title_id, COUNT(*) FROM versions v JOIN save_sets s ON s.key = v.set_key "
            "WHERE v.pinned = 1 AND s.title_id IS NOT NULL GROUP BY s.title_id"
        ).fetchall()
    )
    open_warnings: dict[str, int] = {}
    for event in store.events(limit=500, open_only=True, kinds=WARNING_KINDS):
        if event.title_id:
            open_warnings[event.title_id] = open_warnings.get(event.title_id, 0) + 1
    games: dict[str, dict] = {}
    extras = []
    for row in store.sets():
        entry = set_json(store, row)
        if row.title_id is None:
            extras.append(entry)
            continue
        own = settings.get(row.title_id, {})
        game = games.setdefault(
            row.title_id,
            {
                "title_id": row.title_id,
                "name": names.get(row.title_id),
                "found_name": store.found_name(row.title_id),
                "custom_name": bool(own.get("name")),
                "hidden": bool(own.get("hidden")),
                "pinned": pinned.get(row.title_id, 0),
                "sets": [],
                "warnings": open_warnings.get(row.title_id, 0),
            },
        )
        game["sets"].append(entry)
    oled = _oled(store, set(games))
    for title_id in oled.keys() - games.keys():
        # A game only the OLED has. It stands on the shelf like the others.
        own = settings.get(title_id, {})
        games[title_id] = {
            "title_id": title_id,
            "name": names.get(title_id) or store.title_name(title_id),
            "found_name": store.found_name(title_id),
            "custom_name": bool(own.get("name")),
            "hidden": bool(own.get("hidden")),
            "pinned": 0,
            "sets": [],
            "warnings": open_warnings.get(title_id, 0),
        }
    activity = _activity(store)
    for title_id, game in games.items():
        game["activity"] = activity.get(title_id, [])
        art = store.artwork(title_id)
        game["artwork"] = f"/api/artwork/{title_id}?v={int(art.stat().st_mtime)}" if art else None
        game["artwork_kind"] = art.parent.name if art else None
        # Every picture there is, so the page can pick by the chosen style.
        game["art"] = {}
        for kind in ARTWORK_KINDS:
            if path := store.artwork_file(kind, title_id):
                game["art"][kind] = f"/api/artwork/{title_id}?kind={kind}&v={int(path.stat().st_mtime)}"
        latest = [s["latest"] for s in game["sets"] if s["latest"]]
        copies = oled.get(title_id, [])
        game["oled"] = copies
        game["switch_at"] = max((v["captured_at"] for v in latest), default=None)
        game["last_change"] = max([game["switch_at"] or ""] + [c["at"] for c in copies], key=_stamp) or None
        game["versions"] = sum(s["versions"] for s in game["sets"]) + sum(c["versions"] for c in copies)
        game["bytes"] = sum(v["bytes"] for v in latest)
        if not game["sets"]:
            newest = max(copies, key=lambda c: _stamp(c["at"]))
            game["bytes"] = sum(r.size for r in unss.scope(unss.revision_files(store, newest["id"]), "saves/").values())
        game["host_only"] = bool(game["sets"]) and all(s["kind"] == "donor-saves" for s in game["sets"])
        game["empty"] = not latest and not copies
        game["sets"].sort(key=lambda s: (not s["own"], s["latest"] is None, s["kind"]))
    ordered = sorted(
        games.values(),
        key=lambda g: (g["empty"], g["host_only"], -(_stamp(g["last_change"])), (g["name"] or g["title_id"]).lower()),
    )
    return {"games": ordered, "extras": extras}


def _activity(store: Store, days: int = 30) -> dict[str, list[int]]:
    """For each title: how many versions were kept on each of the last `days` days (oldest first)."""
    from datetime import timedelta

    today = now_utc().astimezone().date()
    since = iso(now_utc() - timedelta(days=days + 1))
    counts: dict[str, list[int]] = {}
    rows = store.db.execute(
        "SELECT s.title_id, v.captured_at FROM versions v JOIN save_sets s ON s.key = v.set_key "
        "WHERE v.captured_at >= ? AND s.title_id IS NOT NULL",
        (since,),
    )
    from datetime import datetime

    for title_id, captured in rows:
        age = (today - datetime.fromisoformat(captured).astimezone().date()).days
        if 0 <= age < days:
            counts.setdefault(title_id, [0] * days)[days - 1 - age] += 1
    return counts


def _stamp(text: str | None) -> float:
    from datetime import datetime

    return datetime.fromisoformat(text).timestamp() if text else 0.0


def versions_json(store: Store, cfg: Config, key: str) -> dict:
    row = store.set_row(key)
    if row is None:
        raise LookupError("no such save folder")
    versions = store.versions(key)
    kept = why_kept(versions, cfg, now_utc())
    files = [store.version_files(v.id) for v in versions]
    items = []
    for index, version in enumerate(versions):
        older = files[index + 1] if index + 1 < len(files) else {}
        changed = sum(1 for rel, ref in files[index].items() if rel not in older or older[rel].sha256 != ref.sha256)
        changed += sum(1 for rel in older if rel not in files[index])
        items.append(version_json(version, kept.get(version.id, "expires"), changed))
    targets = []
    if row.title_id and OWN_KINDS.match(row.kind):
        siblings = {r.kind for r in store.sets() if r.title_id == row.title_id and OWN_KINDS.match(r.kind)}
        for kind in sorted(siblings | {"save", "lfs-save"}):
            if kind != row.kind and kind.lower() != "saves":
                targets.append({"kind": kind, "label": kind_label(kind), "exists": kind in siblings})
    latest_files = files[0] if files else {}
    return {
        "set": set_json(store, row),
        "versions": items,
        "copy_targets": targets,
        "users": sorted(known_users(store)),
        "set_users": sorted(user_folders(list(latest_files))) if PER_USER.match(row.kind) else [],
    }


def version_files_json(store: Store, version_id: int) -> dict:
    version = store.version(version_id)
    if version is None:
        raise LookupError("no such version")
    files = store.version_files(version_id)
    older = next((v for v in store.versions(version.set_key) if (v.captured_at, v.id) < (version.captured_at, version.id)), None)
    before = store.version_files(older.id) if older else {}
    listing = []
    for rel, ref in sorted(files.items()):
        state = "added" if rel not in before else ("changed" if before[rel].sha256 != ref.sha256 else "same")
        listing.append({"path": rel, "size": ref.size, "state": state if older else "same"})
    removed = sorted(rel for rel in before if rel not in files)
    return {"version": version_json(version), "files": listing, "removed": removed, "compared_with": older.label if older else None}


def plan_json(plan: WritePlan) -> dict:
    return {
        "target": {"key": plan.target.key, "kind": plan.target.kind, "label": kind_label(plan.target.kind), "remote_path": plan.target.remote_path},
        "source": plan.source_label,
        "write": plan.write,
        "same": plan.same,
        "extra": plan.extra,
        "backed_up_first": plan.before.label if plan.before and plan.before.status == "new version" else None,
        "done": plan.done,
    }


_stored: dict[str, tuple[float, int]] = {}


def stored_bytes(store: Store, max_age: float = 300) -> int:
    """The space the stored files take. Adding it up means looking at every file, so the page's
    frequent status checks get a figure up to five minutes old."""
    key = str(store.root)
    at, value = _stored.get(key, (0.0, 0))
    if time.monotonic() - at > max_age or not at:
        value = store.stored_bytes()
        _stored[key] = (time.monotonic(), value)
    return value


def status_json(store: Store, cfg: Config, jobs: Jobs) -> dict:
    status = store.read_status()
    last = store.last_good_run()
    runs = store.runs(1)
    return {
        "version": __version__,
        "unss_enabled": cfg.unss_enabled,
        "host": cfg.host,
        "state": status.get("state", "unknown"),
        "protocol": status.get("protocol"),
        "heartbeat": status.get("heartbeat"),
        "last_seen_online": status.get("last_seen_online"),
        "next_sync_in": status.get("next_sync_in"),
        "last_backup": last,
        "last_run": runs[0] if runs else None,
        "last_error": status.get("last_error"),
        "retention": {
            "summary": cfg.retention_summary(),
            "keep_all_days": cfg.keep_all_days,
            "keep_daily_days": cfg.keep_daily_days,
            "keep_weekly_weeks": cfg.keep_weekly_weeks,
            "keep_monthly_months": cfg.keep_monthly_months,
            "keep_min_versions": cfg.keep_min_versions,
        },
        "notifications": {"targets": [t.kind for t in Notifier(cfg).targets], "events": cfg.notify_on, "stale_days": cfg.notify_stale_days},
        "stored_bytes": stored_bytes(store),
        "export": {"dir": cfg.export_dir, "keep": cfg.export_keep, "every_hours": cfg.export_every_hours},
        "title_lookup": store.prefs().get(STATE_KEY),
        "title_db_host": urllib.parse.urlparse(cfg.title_db_url).hostname or "",
        "jobs": jobs.running(),
    }


def prefs_json(store: Store) -> dict:
    stored = store.prefs()
    return {key: stored[key] if key in stored and valid(stored[key]) else default for key, (default, valid) in PREFS.items()}


def checked_prefs(body: Any) -> dict:
    if not isinstance(body, dict):
        raise ValueError("send the settings as an object")
    for key, value in body.items():
        if key not in PREFS:
            raise ValueError(f"there is no setting {key!r}")
        if not PREFS[key][1](value):
            raise ValueError(f"{key} can't be {value!r}")
    return body


def title_changes(store: Store, title_id: str, body: Any) -> None:
    """A name of your own (empty: the found one again) and whether the game is hidden."""
    if not isinstance(body, dict):
        raise ValueError("send an object")
    if not store.db.execute(
        "SELECT 1 FROM save_sets WHERE title_id = ? UNION ALL SELECT 1 FROM oled_versions WHERE title = ? LIMIT 1",
        (title_id, title_id),
    ).fetchone():
        raise LookupError("no such game")
    if "name" in body:
        name = body["name"]
        if name is not None and not isinstance(name, str):
            raise ValueError("name must be text")
        name = " ".join((name or "").split())
        if len(name) > MAX_NAME:
            raise ValueError(f"a name can have at most {MAX_NAME} characters")
        store.set_custom_name(title_id, name or None)
    if "hidden" in body:
        if not isinstance(body["hidden"], bool):
            raise ValueError("hidden must be true or false")
        store.set_hidden(title_id, body["hidden"])


def version_changes(store: Store, version_id: int, body: Any) -> dict:
    """Pin a version (kept whatever the tiers say) or give it a note."""
    if not isinstance(body, dict):
        raise ValueError("send an object")
    if store.version(version_id) is None:
        raise LookupError("no such version")
    pinned, note = body.get("pinned"), body.get("note")
    if pinned is not None and not isinstance(pinned, bool):
        raise ValueError("pinned must be true or false")
    if note is not None:
        if not isinstance(note, str):
            raise ValueError("note must be text")
        note = " ".join(note.split())
        if len(note) > MAX_NOTE:
            raise ValueError(f"a note can have at most {MAX_NOTE} characters")
    store.update_version(version_id, pinned=pinned, note=note)
    return version_json(store.version(version_id))  # type: ignore[arg-type]


def events_json(store: Store) -> dict:
    events = store.events(limit=60)
    return {
        "events": [
            {"id": e.id, "at": iso(e.at), "kind": e.kind, "title_id": e.title_id, "set_key": e.set_key, "message": e.message,
             "data": e.data, "dismissed": e.dismissed, "warning": e.kind in WARNING_KINDS}
            for e in events
        ]
    }


# ---------------------------------------------------------------------- the HTTP server


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], cfg: Config, daemon: Any = None):
        super().__init__(address, Handler)
        self.cfg = cfg
        self.daemon = daemon
        self.jobs = Jobs()
        # Games already looked up after an OLED upload. One the database doesn't know is tried once, not on every upload.
        self.looked_up: set[str] = set()
        self.looking_up = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version = f"nx2-savekeeper/{__version__}"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 (the base class's name)
        log.debug("web: " + format, *args)

    # ------------------------------------------------------------------ plumbing

    def _authorised(self) -> bool:
        password = self.server.cfg.web_password
        if urllib.parse.urlparse(self.path).path.startswith("/users/") and self.command in ("GET", "HEAD", "POST"):
            password = self.server.cfg.unss_password or password
        if not password:
            return True
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            try:
                _, _, given = base64.b64decode(header[6:]).decode("utf-8").partition(":")
            except ValueError:
                given = ""
            if hmac.compare_digest(given.encode(), password.encode()):
                return True
        self.send_response(HTTPStatus.UNAUTHORIZED)
        self.send_header("WWW-Authenticate", 'Basic realm="nx2-savekeeper", charset="UTF-8"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def _send(self, status: int, body: bytes, content_type: str, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data: Any, status: int = 200) -> None:
        self._send(status, json.dumps(data, default=str).encode("utf-8"), "application/json", {"Cache-Control": "no-store"})

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    def _body(self, limit: int = 1 << 16) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > limit:
            raise ValueError("too large")
        return self.rfile.read(length) if length else b""

    def _json_body(self) -> dict:
        raw = self._body()
        return json.loads(raw) if raw else {}

    def _store(self) -> Store:
        return Store(self.server.cfg.data_dir)

    # ------------------------------------------------------------------ routes

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        if not self._authorised():
            return
        url = urllib.parse.urlparse(self.path)
        path, query = url.path, urllib.parse.parse_qs(url.query)
        try:
            if path.startswith(("/users/", "/api/console-sync")):
                unss_api.handle(self, url)
            elif path in STATIC:
                name, content_type = STATIC[path]
                body = resources.files("savekeeper.web").joinpath("static", name).read_bytes()
                self._send(200, body, content_type, {"Cache-Control": "no-cache"})
            elif path == "/api/status":
                with self._store() as store:
                    self._json(status_json(store, self.server.cfg, self.server.jobs))
            elif path == "/api/games":
                with self._store() as store:
                    self._json(games_json(store))
            elif path == "/api/versions":
                with self._store() as store:
                    self._json(versions_json(store, self.server.cfg, query.get("set", [""])[0]))
            elif match := re.fullmatch(r"/api/versions/(\d+)/files", path):
                with self._store() as store:
                    self._json(version_files_json(store, int(match[1])))
            elif match := re.fullmatch(r"/api/versions/(\d+)/zip", path):
                self._zip(int(match[1]))
            elif path == "/api/export":
                self._export(query.get("set", []))
            elif match := re.fullmatch(r"/api/artwork/([0-9a-f]{16})", path):
                kind = query.get("kind", [""])[0]
                if kind and kind not in ARTWORK_KINDS:
                    self._error(400, f"kind must be one of {', '.join(ARTWORK_KINDS)}")
                    return
                with self._store() as store:
                    art = store.artwork_file(kind, match[1]) if kind else store.artwork(match[1])
                if art is None:
                    self._error(404, "no picture")
                else:
                    self._send(200, art.read_bytes(), IMAGE_TYPES.get(art.suffix, "application/octet-stream"),
                               {"Cache-Control": "max-age=86400"})
            elif path == "/api/events":
                with self._store() as store:
                    self._json(events_json(store))
            elif path == "/api/prefs":
                with self._store() as store:
                    self._json(prefs_json(store))
            elif match := re.fullmatch(r"/api/jobs/(\d+)", path):
                job = self.server.jobs.get(int(match[1]))
                self._json(job) if job else self._error(404, "no such job")
            else:
                self._error(404, "not found")
        except LookupError as exc:
            self._error(404, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self) -> None:
        if not self._authorised():
            return
        path = urllib.parse.urlparse(self.path).path
        cfg = self.server.cfg
        try:
            if path.startswith(("/users/", "/api/console-sync")):
                unss_api.handle(self, urllib.parse.urlparse(self.path))
                self._look_up_new_games()
            elif path == "/api/sync-closed" and cfg.unss_enabled:
                body = self._json_body()
                if self.headers.get("X-Savekeeper") != "sync" or not isinstance(body, dict) or body.get("closed") is not True:
                    raise ValueError("Confirm that all games are closed")
                self._json(self.server.jobs.start("backup", lambda: self._run_backup(True), title="Console sync"), 202)
            elif path == "/api/backup":
                job = self.server.jobs.start("backup", lambda: self._run_backup(), title="Back up now")
                self._json(job, 202)
            elif path in ("/api/restore", "/api/copy"):
                body = self._json_body()
                job = self._start_write(path.rsplit("/", 1)[1], body)
                self._json(job, 202)
            elif match := re.fullmatch(r"/api/artwork/([0-9a-f]{16})", path):
                content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                ext = UPLOAD_TYPES.get(content_type)
                if ext is None:
                    self._error(415, "send a JPEG, PNG or WebP picture")
                    return
                data = self._body(MAX_UPLOAD)
                if not data:
                    self._error(400, "empty picture")
                    return
                with self._store() as store:
                    store.set_artwork("custom", match[1], data, ext)
                self._json({"ok": True})
            elif path == "/api/titles/lookup":
                job = self.server.jobs.start("lookup", self._run_lookup, title="Look up names")
                self._json(job, 202)
            elif match := re.fullmatch(r"/api/titles/([0-9a-f]{16})", path):
                body = self._json_body()
                with self._store() as store:
                    title_changes(store, match[1], body)
                self._json({"ok": True})
            elif match := re.fullmatch(r"/api/versions/(\d+)", path):
                body = self._json_body()
                with self._store() as store:
                    self._json(version_changes(store, int(match[1]), body))
            elif match := re.fullmatch(r"/api/events/(\d+)/dismiss", path):
                with self._store() as store:
                    store.dismiss_event(int(match[1]))
                self._json({"ok": True})
            elif path == "/api/prefs":
                changes = checked_prefs(self._json_body())
                with self._store() as store:
                    store.set_prefs(changes)
                    self._json(prefs_json(store))
            elif path == "/api/check":
                if self.server.daemon is not None:
                    self.server.daemon.wake.set()
                self._json({"ok": True})
            elif path == "/api/notify/test":
                notifier = Notifier(cfg)
                if not notifier.configured:
                    self._error(400, "no NOTIFY_URLS are set")
                    return
                with self._store() as store:
                    lang = language(store)
                errors = notifier.send("test", "nx2-savekeeper", say(lang, "test"))
                self._json({"ok": not errors, "errors": errors})
            else:
                self._error(404, "not found")
        except ValueError as exc:
            self._error(400, f"bad request: {exc}")
        except LookupError as exc:
            self._error(404, str(exc))
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_DELETE(self) -> None:
        if not self._authorised():
            return
        path = urllib.parse.urlparse(self.path).path
        if match := re.fullmatch(r"/api/artwork/([0-9a-f]{16})", path):
            with self._store() as store:
                store.remove_artwork("custom", match[1])
            self._json({"ok": True})
        else:
            self._error(404, "not found")

    # ------------------------------------------------------------------ actions

    def _run_backup(self, foreground=False) -> dict:
        cfg = self.server.cfg
        with Store(cfg.data_dir) as store:
            outcome = backup(cfg, store, trigger="web", lock_wait=0 if foreground else 120, foreground=foreground)
        return {
            "summary": outcome.summary(),
            "new_versions": [{"title": r.title, "kind": r.kind, "label": r.label} for r in outcome.report.new_versions],
            "warnings": [w.message for w in outcome.warnings],
        }

    def _look_up_new_games(self) -> None:
        """After an OLED upload: names and pictures for games that have none yet. A game only on the OLED
        would otherwise wait for the next Switch 2 backup, which runs the lookup too."""
        try:
            with self._store() as store:
                if not store.prefs().get("title_lookup"):
                    return
                names, pictures = wanted(store)
            with self.server.looking_up:
                new = (names | pictures) - self.server.looked_up
                self.server.looked_up |= new
            if new:
                self.server.jobs.start("lookup", self._run_lookup, title="Look up names")
        except Exception:  # the upload has been answered; this must not turn it into an error
            log.exception("looking up new games failed")

    def _run_lookup(self) -> dict:
        with Store(self.server.cfg.data_dir) as store:
            try:
                result = lookup(self.server.cfg, store, force=False)
            except TitleDbError as exc:
                store.set_prefs({STATE_KEY: {"at": iso(now_utc()), "error": str(exc)}})
                raise
            store.set_prefs({STATE_KEY: {"at": iso(now_utc()), "error": None, **result}})
            return result

    def _start_write(self, action: str, body: dict) -> dict:
        cfg = self.server.cfg
        version_id = int(body.get("version_id", 0))
        apply = bool(body.get("apply"))
        extra = str(body.get("extra", "keep"))
        if extra not in EXTRA_MODES:
            raise ValueError("extra must be keep, rename or delete")
        to_kind = str(body.get("to_kind") or "")
        user = body.get("user") or None
        if action == "copy" and not to_kind:
            raise ValueError("to_kind is missing")

        def work() -> dict:
            with Store(cfg.data_dir) as store:
                version = store.version(version_id)
                if version is None:
                    raise RestoreError("no such version")
                row = store.set_row(version.set_key)
                if row is None:
                    raise RestoreError("no such save folder")
                with DataLock(cfg.data_dir, wait=120), connect(cfg) as remote:
                    if action == "restore":
                        plan = restore(cfg, store, remote, row, version, extra=extra, apply=apply)
                    else:
                        plan = copy(cfg, store, remote, row, version, to_kind, user=user, extra=extra, apply=apply)
                if plan.done:
                    title = (store.title_name(row.title_id) if row.title_id else None) or row.title_id or row.remote_path
                    lang = language(store)
                    message = (
                        say(lang, "restored", title=title, kind=row.kind, label=version.label, count=len(plan.write))
                        if action == "restore"
                        else say(lang, "copied", title=title, kind=row.kind, label=version.label,
                                 target=plan.target.kind, count=len(plan.write))
                    )
                    store.add_event(action, message, row.title_id, plan.target.key)
                return plan_json(plan)

        verb = "Restore" if action == "restore" else "Copy"
        return self.server.jobs.start(action, work, title=f"{verb} ({'write' if apply else 'preview'})", apply=apply)

    def _zip(self, version_id: int) -> None:
        with self._store() as store:
            version = store.version(version_id)
            if version is None:
                raise LookupError("no such version")
            row = store.set_row(version.set_key)
            title = (store.title_name(row.title_id) if row and row.title_id else None) or (row.title_id if row else "") or "save"
            name = f"{safe_name(title)} - {row.kind if row else 'save'} - {version.label}.zip"
            with tempfile.SpooledTemporaryFile(max_size=32 << 20, dir=store.staging_root) as buffer:
                store.write_zip(version, buffer, {"title": title, "title_id": row.title_id if row else None,
                                                   "folder": row.kind if row else None, "console_path": row.remote_path if row else None})
                self._send_zip(buffer, name)

    def _export(self, keys: list[str]) -> None:
        """The newest version of the chosen save folders (all of them if none are named) in one zip."""
        with self._store() as store:
            rows = store.sets()
            if keys:
                wanted = set(keys)
                rows = [row for row in rows if row.key in wanted]
            with tempfile.SpooledTemporaryFile(max_size=32 << 20, dir=store.staging_root) as buffer:
                if not write_bundle(store, rows, buffer):
                    raise LookupError("none of these save folders has a kept version")
                self._send_zip(buffer, bundle_name(now_utc()))

    def _send_zip(self, buffer: Any, name: str) -> None:
        size = buffer.tell()
        buffer.seek(0)
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(size))
        ascii_name = name.encode("ascii", "replace").decode().replace("?", "_").replace('"', "")
        self.send_header(
            "Content-Disposition",
            f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(name)}",
        )
        self.end_headers()
        if self.command != "HEAD":
            while chunk := buffer.read(1 << 20):
                self.wfile.write(chunk)


def start_web(cfg: Config, daemon: Any = None, host: str = "0.0.0.0") -> Server:
    server = Server((host, cfg.web_port), cfg, daemon)
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()
    log.info("web interface on port %d%s", server.server_address[1], " (with a password)" if cfg.web_password else "")
    return server
