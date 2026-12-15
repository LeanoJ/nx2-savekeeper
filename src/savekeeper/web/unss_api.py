"""HTTP adapter for uNSS and the Switch 2 pairing screen."""

from __future__ import annotations

import re
import shutil
import tempfile
import urllib.parse

from savekeeper import bridge, titledb, unss
from savekeeper.lock import Busy, DataLock
from savekeeper.messages import language, say
from savekeeper.notify import Notifier
from savekeeper.restore import RestoreError
from savekeeper.web import keeper

ROUTE = re.compile(r"/users/([^/]+)/saves(?:/([0-9a-fA-F]{16})/revisions(?:/([a-f0-9]{32,64}|latest)(/data)?)?)?")


def read_upload(handler, output, limit: int) -> None:
    """libcurl POST with a read callback has no Content-Length."""
    handler.connection.settimeout(30)
    transfer = handler.headers.get("Transfer-Encoding", "").lower()
    length = handler.headers.get("Content-Length")
    if transfer and (transfer != "chunked" or length is not None):
        raise ValueError("Invalid transfer encoding")
    if handler.headers.get("Expect", "").lower() == "100-continue":
        handler.send_response_only(100)
        handler.end_headers()
    while True:
        if transfer:
            line = handler.rfile.readline(128)
            if not re.fullmatch(rb"[0-9a-fA-F]{1,16}\r\n", line):
                raise ValueError("Invalid chunk header")
            remaining = int(line, 16)
        else:
            remaining = int(length or 0)
        if remaining < 0 or output.tell() + remaining > limit:
            raise ValueError("Invalid upload length")
        last = remaining == 0
        while remaining:
            block = handler.rfile.read(min(remaining, 1 << 20))
            if not block:
                raise ValueError("Truncated upload")
            output.write(block)
            remaining -= len(block)
        if not transfer:
            break
        if handler.rfile.read(2) != b"\r\n":
            raise ValueError("Truncated chunk")
        if last:
            break
    output.seek(0)


def send_file(handler, output, name):
    handler.send_response(200)
    handler.send_header("Content-Type", "application/octet-stream")
    handler.send_header("Content-Disposition", f'attachment; filename="{name}"')
    handler.send_header("Content-Length", str(output.seek(0, 2)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    if handler.command != "HEAD":
        output.seek(0)
        shutil.copyfileobj(output, handler.wfile, 1 << 16)


def handle(handler, url) -> None:
    cfg = handler.server.cfg
    if not cfg.unss_enabled:
        handler._error(404, "Console sync disabled")
        return
    try:
        if match := keeper.ROUTE.fullmatch(url.path):
            keeper.handle(handler, match)
        elif url.path.startswith("/users/"):
            if handler.headers.get("Origin"):
                raise ValueError("Use the uNSS client")
            client(handler, url.path)
        else:
            admin(handler, url)
    except Busy:
        handler._error(503, "Backup in progress. Retry shortly.")
    except LookupError as exc:
        handler._error(404, str(exc))
    except (ValueError, RestoreError, TypeError) as exc:
        handler._error(400, str(exc))
    except (ConnectionError, TimeoutError):
        return
    except OSError:
        handler._error(500, "Could not read or store the backup")


def upload(handler, who, key=None, *, jksv=False):
    cfg = handler.server.cfg
    with tempfile.TemporaryFile(dir=cfg.data_dir) as archive:
        read_upload(handler, archive, unss.MAX_ARCHIVE)
        with DataLock(cfg.data_dir, wait=8), handler._store() as store:
            if jksv:
                key = unss.issue(store, who)
            unss.ingest(store, who, key, archive, jksv=jksv)
            warning = bridge.refresh(store, who)
    if warning:
        Notifier(cfg).send("warnings", "Savekeeper · sync conflict", warning)
    return key


def client(handler, path):
    cfg = handler.server.cfg
    match = ROUTE.fullmatch(path)
    if not match:
        raise LookupError("Unknown uNSS endpoint")
    name, title, revision, data = match.groups()
    who = unss.identity(urllib.parse.unquote(name, encoding="utf-8", errors="strict"), title or "0" * 16)
    if handler.command == "POST":
        if not title or data:
            raise LookupError("No such upload")
        if revision:
            try:
                result = upload(handler, who, revision)
            except (ValueError, Busy, OSError) as exc:
                with handler._store() as store:
                    reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                    message = say(language(store), "push_failed", player=who[0],
                                  title=store.title_name(who[1]) or who[1], error=reason)
                    store.add_event("error", message, who[1])
                raise
        else:
            # The client's ticket request uses libcurl POST with no payload
            # callback. Return the final result before 100-continue, like uNSS.
            handler.close_connection = True
            with handler._store() as store:
                result = unss.issue(store, who)
    elif data:
        with tempfile.TemporaryFile(dir=cfg.data_dir) as output:
            with DataLock(cfg.data_dir, wait=8), handler._store() as store:
                bridge.download(store, who, revision, output, handler.command == "GET")
            send_file(handler, output, f"{revision}.sar")
        return
    elif revision:
        raise LookupError("No such revision endpoint")
    else:
        with handler._store() as store:
            if title:
                result = bridge.offer_id(store, who)
            else:
                lines = []
                for (tid,) in store.db.execute("SELECT title FROM console_links WHERE player=?", (who[0],)):
                    try:
                        lines.append(tid + "|" + bridge.offer_id(store, (who[0], tid)))
                    except LookupError:
                        continue
                result = "\n".join(lines)
    handler._send(200, result.encode(), "text/plain; charset=utf-8", {"Cache-Control": "no-store"})


def admin(handler, url):
    cfg = handler.server.cfg
    path = url.path
    if handler.command == "POST":
        if handler.headers.get("X-Savekeeper") != "sync":
            raise ValueError("Use the sync screen")
        if path == "/api/console-sync/import":
            query = urllib.parse.parse_qs(url.query)
            who = unss.identity(query["player"][0], query["title"][0])
            handler._json({"id": upload(handler, who, jksv=True)})
            return
        if path != "/api/console-sync":
            raise LookupError("Unknown sync action")
        body = handler._json_body()
        if not isinstance(body, dict):
            raise ValueError("Expected an object")
        who = unss.identity(body.get("player"), body.get("title"))

        def work():
            with DataLock(cfg.data_dir, wait=60), handler._store() as store:
                try:
                    return bridge.act(store, cfg, who, body)
                except (ValueError, LookupError) as exc:
                    raise RestoreError(str(exc)) from exc

        handler._json(handler.server.jobs.start("console-sync", work, title="Console sync"), 202)
    elif path == "/api/console-sync":
        with handler._store() as store:
            items = bridge.overview(store)
            # Use the existing index immediately, even when Switch 2 is offline.
            # A console refresh must never initiate an internet request.
            if any(not item["name"] for item in items) and store.prefs().get("title_lookup"):
                index = titledb.read_index(store)
                if index and index.get("url") == handler.server.cfg.title_db_url:
                    for item in items:
                        entry = index["titles"].get(item["title"])
                        if not item["name"] and isinstance(entry, list) and entry and isinstance(entry[0], str):
                            item["name"] = entry[0]
            from savekeeper.profiles import choices, paused
            handler._json({"items": items, "profiles": choices(store), "paused": paused(store)})
    elif m := re.fullmatch(r"/api/console-sync/([a-f0-9]{32})\.(zip|sar)", path):
        key, fmt = m.groups()
        with tempfile.TemporaryFile(dir=cfg.data_dir) as output:
            with DataLock(cfg.data_dir, wait=8), handler._store() as store:
                files = unss.revision_files(store, key)
                if not files:
                    raise LookupError("Unknown revision")
                unss.write_archive(store, unss.scope(files, "saves/") if fmt == "zip" else files, output)
            send_file(handler, output, f"{key}.{fmt}")
    else:
        raise LookupError("Unknown sync endpoint")
