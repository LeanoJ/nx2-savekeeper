"""Opt-in account mapping and first sync for the default NX2 Flow LayeredFS slot."""

import hashlib
import posixpath
import re
import uuid

from savekeeper import bridge, unss
from savekeeper.discover import GAME_ROOT, GAMES, SAVE_FOLDER, TITLE_ID
from savekeeper.remote import NotFound, RemoteError, join
from savekeeper.restore import RestoreError
from savekeeper.store import SaveSet
from savekeeper.sync import sync_set


def choices(store):
    """Offer only UIDs from actual backups, plus a familiar title for identification."""
    owners = dict(store.db.execute("SELECT uid,player FROM sync_profiles"))
    samples = {}
    for row in store.sets():
        if row.kind == "lfs-save":
            for path in store.files(row.key):
                uid, sep, _ = path.partition("/")
                if sep and bridge.UID.fullmatch(uid) and int(uid, 16):
                    samples.setdefault(uid.lower(), set()).add(store.title_name(row.title_id) or row.title_id)
    return [
        {"uid": uid, "owner": owners.get(uid), "titles": sorted(names)}
        for uid, names in sorted(samples.items())
    ]


def paused(store):
    return bool(store.db.execute("SELECT 1 FROM sync_pause").fetchone())


def configure(store, who, body):
    player, _ = who
    if not unss.latest(store, who) or body.get("confirm") is not True:
        raise ValueError("Confirm the profile first")
    with store.db:
        if body["action"] == "pause":
            if body.get("paused") is True:
                store.db.execute("INSERT OR IGNORE INTO sync_pause VALUES (1)")
                store.db.execute("UPDATE console_links SET expires=0 WHERE offer IS NOT NULL")
            elif body.get("paused") is False:
                store.db.execute("DELETE FROM sync_pause")
            else:
                raise ValueError("Select an option")
            return {"ok": True}
        if body["action"] == "exclude":
            if body.get("exclude") is True:
                store.db.execute("INSERT OR IGNORE INTO sync_exclusions VALUES (?,?)", who)
            elif body.get("exclude") is False:
                store.db.execute("DELETE FROM sync_exclusions WHERE player=? AND title=?", who)
                return {"ok": True}
            else:
                raise ValueError("Select an option")
            store.db.execute("UPDATE link_options SET auto=0 WHERE player=? AND title=?", who)
            store.db.execute(
                "UPDATE console_links SET offer=NULL,expires=NULL,delivered=NULL WHERE player=? AND title=?",
                who,
            )
            return {"ok": True}
        uid = body.get("uid")
        if uid == "":
            store.db.execute("DELETE FROM sync_profiles WHERE player=?", (player,))
            store.db.execute("UPDATE link_options SET auto=0 WHERE player=?", (player,))
            store.db.execute(
                "UPDATE console_links SET offer=NULL,expires=NULL,delivered=NULL WHERE player=?", (player,)
            )
            return {"ok": True}
        if uid not in [c["uid"] for c in choices(store) if c["owner"] in (None, player)]:
            raise ValueError("Unknown or assigned profile")
        for owner, prefix in store.db.execute(
            "SELECT player,prefix FROM console_links WHERE set_key LIKE '%/lfs-save'"
        ):
            if (owner == player) != (prefix.lower() == uid + "/"):
                raise ValueError("Existing links disagree with this account")
        store.db.execute(
            "INSERT INTO sync_profiles VALUES (?,?) ON CONFLICT(player) DO UPDATE SET uid=excluded.uid",
            (player, uid),
        )
        store.db.execute(
            """
            INSERT INTO link_options(player,title,auto)
            SELECT l.player,l.title,1 FROM console_links l
            LEFT JOIN sync_exclusions x ON x.player=l.player AND x.title=l.title
            WHERE l.player=? AND l.prefix=? COLLATE NOCASE AND l.state='equal'
            AND l.set_key=l.title || '/lfs-save' AND x.player IS NULL
            ON CONFLICT(player,title) DO UPDATE SET auto=1 WHERE missing=0
        """,
            (player, uid + "/"),
        )
    return {"ok": True}


def installed(remote, wanted):
    found = set()
    try:
        games = remote.list(GAMES)
    except NotFound:
        return found
    for entry in games:
        if entry.is_dir:
            if "/" in entry.name or entry.name in (".", ".."):
                continue
            try:
                root = join(GAMES, entry.name)
                if not any(
                    e.name == "info.txt" and not e.is_dir and 0 < e.size <= 65536 for e in remote.list(root)
                ):
                    continue
                text = remote.read_bytes(join(root, "info.txt")).decode("utf8", "replace")
                ids = re.findall(r"(?im)^title_id=([a-f0-9]{16})\s*$", text)
            except NotFound:
                continue
        elif entry.size > 0 and entry.name.lower().endswith((".nsp", ".xci", ".nup")):
            ids = re.findall(r"\[([a-fA-F0-9]{16})\]", entry.name)
        else:
            continue
        if len(ids) == 1 and ids[0].lower() in wanted and ids[0].endswith("000"):
            found.add(ids[0].lower())
    return found


def seed(store, cfg, remote, who, uid, path, report):
    rev = unss.latest(store, who)
    files = unss.scope(unss.revision_files(store, rev), "saves/")
    unss.check_files(files)
    for ref in set(files.values()):
        with store.open_blob(ref.sha256) as src:
            if hashlib.file_digest(src, "sha256").hexdigest() != ref.sha256:
                raise RestoreError("Damaged OLED backup")
    title = who[1]
    key = title + "/lfs-save"
    parent = join(path, "lfs-save")
    remote.mkdirs(parent)

    def check_empty():
        if any(e.name.lower() == uid for e in remote.list(parent)):
            raise RestoreError("Profile folder already exists")

    check_empty()
    # FTP can run in the background. Publish a verified directory in one rename.
    # TTX has no rename and is only available in the foreground transfer screen.
    target = join(parent, uid)
    stage = join(path, ".keeper-" + uuid.uuid4().hex) if remote.protocol == "ftp" else target
    for rel, ref in files.items():
        dest = join(stage, rel)
        remote.mkdirs(posixpath.dirname(dest))
        with store.open_blob(ref.sha256) as src:
            remote.upload(src, ref.size, dest)
        if hashlib.sha256(remote.read_bytes(dest)).hexdigest() != ref.sha256:
            raise RestoreError("First sync readback mismatch")
    if stage != target:
        check_empty()
        remote.rename(stage, target)
    result = sync_set(
        cfg,
        store,
        remote,
        SaveSet(key, title, "lfs-save", parent),
        reason="first OLED sync",
        force_fetch=True,
    )
    report.results[:] = [r for r in report.results if r.key != key]
    report.results.append(result)
    if result.status in ("gone", "empty") or unss.digest(
        unss.scope(store.files(key), uid + "/")
    ) != unss.digest(files):
        raise RestoreError("First sync verification failed")
    store.add_event("console-sync", f"{who[0]} · OLED → Switch 2 · {title}", title, key)


def reconcile(store, cfg, remote, report, foreground=False):
    """Run under the backup lock. Existing non-identical saves are linked for review only."""
    if paused(store):
        return
    pending = store.db.execute("""
        SELECT DISTINCT p.player,v.title,p.uid FROM sync_profiles p
        JOIN oled_versions v ON p.player=v.player
        LEFT JOIN console_links l ON l.player=p.player AND l.title=v.title
        LEFT JOIN sync_exclusions x ON x.player=p.player AND x.title=v.title
        WHERE l.player IS NULL AND x.player IS NULL
    """).fetchall()
    if not pending:
        return
    live = {r.key for r in report.results if r.status not in ("gone", "empty")}
    roots = {e.name.lower(): e.name for e in remote.list(GAME_ROOT) if TITLE_ID.fullmatch(e.name)}
    existing = set(roots)
    games = None
    for player, title, uid in pending:
        who = player, title
        key = title + "/lfs-save"
        if store.db.execute(
            "SELECT 1 FROM console_links WHERE set_key=? AND prefix=? COLLATE NOCASE", (key, uid + "/")
        ).fetchone():
            continue
        try:
            path = join(GAME_ROOT, roots.get(title, title))
            prefix = None
            if title in roots:
                variants = [e.name for e in remote.list(path) if SAVE_FOLDER.fullmatch(e.name)]
                if variants and variants != ["lfs-save"]:
                    continue
                if variants:
                    users = [e.name for e in remote.list(join(path, "lfs-save")) if e.name.lower() == uid]
                    if users:
                        if len(users) != 1 or key not in live:
                            continue
                        prefix = users[0] + "/"
                        if not unss.scope(store.files(key), prefix):
                            continue
            if not prefix:
                if remote.protocol == "ftp" and not foreground and title in existing:
                    continue
                if games is None:
                    games = installed(remote, {t for _, t, _ in pending})
                if title not in games or any(
                    unss.scope(store.version_files(v.id), uid + "/") for v in store.versions(key)
                ):
                    continue
                if title not in roots and any(e.name.lower() == title for e in remote.list(GAME_ROOT)):
                    continue
                seed(store, cfg, remote, who, uid, path, report)
                roots[title] = title
                live.add(key)
                prefix = uid + "/"
            bridge.pair(store, who, key, prefix)
            c = bridge.compare(store, who)
            if c.state == "equal":
                bridge.act(
                    store, cfg, who, {"action": "auto", "enable": True, "confirm": True, "token": c.token}
                )
        except (ValueError, RestoreError, RemoteError, OSError) as exc:
            with store.db:
                store.db.execute("INSERT OR IGNORE INTO sync_exclusions VALUES (?,?)", who)
            store.add_event("error", f"{player} · {title} · first sync paused: {exc}", title, key)
            if isinstance(exc, RemoteError):
                raise
