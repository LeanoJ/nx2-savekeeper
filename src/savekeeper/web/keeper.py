"""Account-scoped sync for the separate OLED app. Never write to the console from this endpoint.

With ``X-Savekeeper-Mode: upload-only`` (the OLED background service) the answer never carries
save data: where the app would receive the Switch 2 copy, the service gets ``BEHIND`` instead.

With ``X-Savekeeper-Features: first-copy`` the list also names, as ``<title> first``, games the Switch 2
has in its default LayeredFS slot, but not yet for this account. The OLED may send its save for them. The
server keeps it as an OLED version, like a uNSS push, and the opt-in profile sync creates the Switch 2
folder from it. Nothing ever comes back for these games.

With ``X-Savekeeper-Features: backup`` a client may also send the save of any other game, one the Switch 2
doesn't have for this account, without the server listing it: the OLED's own games. It is kept the same way.
"""

from __future__ import annotations

import hashlib
import io
import re
import struct
import zipfile

from savekeeper import bridge, unss
from savekeeper.lock import DataLock
from savekeeper.store import FileRef, Store

LIMIT = 16 << 20
ROUTE = re.compile(r"/users/([^/]+)/keeper/([0-9a-f]{32})(?:/([0-9a-f]{16}))?")
MODES = {None: False, "upload-only": True}


def unpack(body: bytes) -> dict[str, bytes]:
    if (
        len(body) > LIMIT
        or len(body) < 36
        or hashlib.sha256(body[:-32]).digest() != body[-32:]
    ):
        raise ValueError("Invalid snapshot checksum")
    if body[:4] != b"SK01":
        raise ValueError("Unknown format")
    pos, end = 4, len(body) - 32
    result = {}
    while pos < end:
        if end - pos < 8:
            raise ValueError("Short header")
        n, size = struct.unpack_from("<II", body, pos)
        pos += 8
        if not 0 < n <= 480 or pos + n + size > end or len(result) >= 1024:
            raise ValueError("Invalid record")
        path = body[pos : pos + n].decode("utf8")
        unss.valid_path(path)
        if path in result:
            raise ValueError("Duplicate path")
        pos += n
        result[path] = body[pos : pos + size]
        pos += size
    unss.check_files(refs(result))
    return result


def refs(files):
    return {p: FileRef(hashlib.sha256(b).hexdigest(), len(b)) for p, b in files.items()}


def pack(store, files):
    unss.check_files(files)
    body = bytearray(b"SK01")
    if len(files) > 1024:
        raise ValueError("Too many files")
    for path, ref in sorted(files.items()):
        name = path.encode()
        if len(body) + 8 + len(name) + ref.size + 32 > LIMIT:
            raise ValueError("Too large for OLED client")
        with store.open_blob(ref.sha256) as src:
            data = src.read(ref.size + 1)
        if len(data) != ref.size or hashlib.sha256(data).hexdigest() != ref.sha256:
            raise ValueError("Bad backup")
        body.extend(struct.pack("<II", len(name), len(data)) + name + data)
    return bytes(body) + hashlib.sha256(body).digest()


def slots(store: Store, player, uid):
    """Only unambiguous per-user LayeredFS slots. Never infer a user for a flat save."""
    links = store.db.execute(
        "SELECT player,title,set_key,prefix FROM console_links"
    ).fetchall()
    for title in sorted({s.title_id for s in store.sets() if s.title_id}):
        choices = [
            t for t in bridge.targets(store, title) if t["prefix"].lower() == uid + "/"
        ]
        if len(choices) != 1:
            continue
        key, prefix = choices[0]["key"], choices[0]["prefix"]
        collisions = [
            r for r in links if r[:2] == (player, title) or r[2:] == (key, prefix)
        ]
        if collisions and collisions != [(player, title, key, prefix)]:
            continue
        if store.db.execute(
            "SELECT 1 FROM link_options WHERE player=? AND title=? AND missing=1",
            (player, title),
        ).fetchone():
            continue
        yield title, (key, prefix, bool(collisions))


def first_titles(store: Store, player, uid):
    """Games with a default LayeredFS slot on the Switch 2 that has no folder for this account yet.

    Only for a person whose Switch 2 account is assigned in the profile sync: nothing else would ever
    create the folder.
    """
    if not store.db.execute("SELECT 1 FROM sync_profiles WHERE player=? AND uid=?", (player, uid)).fetchone():
        return
    for title in sorted({s.title_id for s in store.sets() if s.title_id and s.key == s.title_id + "/lfs-save"}):
        if any(t["prefix"].lower() == uid + "/" for t in bridge.targets(store, title)):
            continue
        if store.db.execute(
            "SELECT 1 FROM console_links WHERE player=? AND title=? "
            "UNION SELECT 1 FROM sync_exclusions WHERE player=? AND title=?",
            (player, title, player, title),
        ).fetchone():
            continue
        yield title


def keep(store, who, local):
    """Store an OLED snapshot as a new OLED version. Keep BCAT separate."""
    with io.BytesIO() as data:
        with zipfile.ZipFile(data, "w") as archive:
            for name, content in local.items():
                archive.writestr("saves/" + name, content)
        data.seek(0)
        unss.ingest(store, who, unss.issue(store, who), data, keeper=True)


def backup_copy(store, who, body):
    """The OLED save of a game without a Switch 2 slot for this account. Kept, never answered with data."""
    if body == b"EMPTY":
        raise LookupError("Nothing on the Switch 2 for this account yet")
    local = unpack(body)
    last = unss.latest(store, who)
    if not last or unss.scope(unss.revision_files(store, last), "saves/") != refs(local):
        keep(store, who, local)
    return b"STORED"


def exchange(store, who, slot, body, *, upload_only=False):
    key, prefix, linked = slot
    if upload_only and body == b"EMPTY":
        raise ValueError("Upload-only clients send a snapshot")
    version = store.latest_version(key)
    if not version:
        raise LookupError("No version")
    remote = unss.scope(store.version_files(version.id), prefix)
    unss.check_files(remote)
    last = unss.latest(store, who)
    if last and not linked:
        return b"REVIEW"
    comparison = bridge.compare(store, who) if linked else None
    if comparison and (
        comparison.active or comparison.state in ("missing", "conflict", "initial")
    ):
        return b"REVIEW"
    # An empty probe never creates an OLED revision or pretends delivery succeeded.
    if body == b"EMPTY":
        if comparison and comparison.state == "oled":
            return b"REVIEW"
        return pack(store, remote)
    local = unpack(body)
    files = refs(local)
    previous = comparison.oled if comparison else {}
    source = store.db.execute(
        "SELECT source FROM oled_versions WHERE id=?", (last,)
    ).fetchone()
    if files != remote and (
        not comparison or (files != previous and comparison.state != "equal")
    ):
        return b"REVIEW"
    # The OLED still holds the last copy the server has from it. Comparing the files proves that, whichever
    # client sent the copy: uNSS, a JKSV import or Keeper. The app only replaces the account save, so the
    # OLED's BCAT data stays where it is.
    if files != remote and files == previous and source:
        if comparison.state == "oled":
            return b"STORED"
        if (
            comparison.state == "switch"
            and files.keys() == remote.keys()
            and all(remote[p].size * 2 >= f.size for p, f in files.items())
        ):
            # The Switch 2 moved on and the OLED did not. Only the app may take the copy over.
            return b"BEHIND" if upload_only else pack(store, remote)
        return b"REVIEW"
    if files != previous or source != ("Keeper",):
        # Never turn this snapshot into a legacy uNSS pull offer.
        keep(store, who, local)
        if not linked:
            bridge.pair(store, who, key, prefix)
        else:
            bridge.refresh(store, who)
    return b"EQUAL" if files == remote else b"STORED"


def handle(handler, match):
    from urllib.parse import unquote

    nickname, uid, title = match.groups()
    who = unss.identity(unquote(nickname, errors="strict"), title or "0" * 16)
    if (
        handler.headers.get("Origin")
        or handler.headers.get("X-Savekeeper") != "keeper-v1"
        or not int(uid, 16)
    ):
        raise ValueError("Invalid client")
    mode = handler.headers.get("X-Savekeeper-Mode")
    if mode not in MODES:
        raise ValueError("Unknown keeper mode")
    features = handler.headers.get("X-Savekeeper-Features", "").split()
    first = "first-copy" in features
    if title is None and handler.command == "GET":
        with handler._store() as store:
            lines = [t for t, _ in slots(store, who[0], uid)]
            if first:
                lines += [t + " first" for t in first_titles(store, who[0], uid)]
            result = "".join(line + "\n" for line in lines).encode()
    elif title and handler.command == "POST":
        body = handler._body(LIMIT)
        with DataLock(handler.server.cfg.data_dir, wait=8), handler._store() as store:
            slot = dict(slots(store, who[0], uid)).get(title)
            if slot:
                result = exchange(store, who, slot, body, upload_only=MODES[mode])
            elif "backup" in features or (first and title in first_titles(store, who[0], uid)):
                result = backup_copy(store, who, body)
            else:
                raise LookupError("No matching account slot")
    else:
        raise LookupError("Invalid request")
    handler._send(
        200, result, "application/octet-stream", {"Cache-Control": "no-store"}
    )
