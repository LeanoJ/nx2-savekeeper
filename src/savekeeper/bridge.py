"""Pair one uNSS account/title with one specific Switch 2 user and slot."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass

from savekeeper import unss
from savekeeper.config import Config
from savekeeper.remote import RemoteError, connect
from savekeeper.restore import RestoreError, WritePlan, _write
from savekeeper.store import Store, iso
from savekeeper.sync import SyncReport
from savekeeper.unss import Files, check_files, digest, scope

Who = tuple[str, str]
UID = re.compile("[0-9a-fA-F]{32}")


def targets(store: Store, title: str) -> list[dict]:
    choices = []
    for row in store.sets():
        if row.title_id != title:
            continue
        kind = row.kind.removeprefix("n-launcher-")
        if kind not in ("save", "saves", "lfs-save", "lfs-saves"):
            continue
        slots = set()
        for path in store.files(row.key):
            parts = path.split("/")
            depth = int(kind.endswith("s")) + int(kind.startswith("lfs-"))
            if len(parts) <= depth or (kind.startswith("lfs-") and not UID.fullmatch(parts[depth - 1])):
                continue
            prefix = "/".join(parts[:depth]) + "/" if depth else ""
            if prefix:
                try:
                    unss.valid_path(prefix[:-1])
                except ValueError:
                    continue
            slots.add(prefix)
        for prefix in sorted(slots):
            choices.append({"key": row.key, "prefix": prefix, "label": f"{row.kind}/{prefix}"})
    return choices


def pair(store: Store, who: Who, key: str, prefix: str) -> None:
    if not unss.latest(store, who) or not any(
        (x["key"], x["prefix"]) == (key, prefix) for x in targets(store, who[1])
    ):
        raise ValueError("Choose a backed-up slot for the same title")
    if key == who[1] + "/lfs-save":
        uid = prefix.rstrip("/").lower()
        if store.db.execute(
            "SELECT 1 FROM sync_profiles WHERE (player=? AND uid<>?) OR (player<>? AND uid=?)",
            (who[0], uid, who[0], uid),
        ).fetchone():
            raise ValueError("This slot disagrees with the saved profile")
    try:
        with store.db:
            store.db.execute(
                "INSERT INTO console_links(player,title,set_key,prefix) VALUES(?,?,?,?)", (*who, key, prefix)
            )
    except sqlite3.IntegrityError as exc:
        raise ValueError("Account or Switch 2 slot already linked") from exc
    refresh(store, who)


@dataclass
class Comparison:
    key: str
    prefix: str
    oled_id: str
    version: int
    oled: Files
    switch: Files
    base: str | None
    offer: str | None
    expires: int | None
    delivered: int | None
    auto: bool

    @property
    def state(self) -> str:
        a, b = digest(self.oled), digest(self.switch)
        if not self.switch:
            return "missing"
        if a == b:
            return "equal"
        if not self.base:
            return "initial"
        if self.base == a:
            return "switch"
        if self.base == b:
            return "oled"
        return "conflict"

    @property
    def token(self) -> str:
        parts = [self.key, self.prefix, self.oled_id, self.version, self.base, digest(self.switch), self.auto]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()

    @property
    def active(self) -> bool:
        return bool(self.offer == self.token and self.expires and self.expires > time.time())

    def preview(self) -> dict:
        return {
            "key": self.key,
            "prefix": self.prefix,
            "token": self.token,
            "state": self.state,
            "auto": self.auto,
            "version": self.version,
            "oled_files": len(self.oled),
            "switch_files": len(self.switch),
            "oled_only": sorted(self.oled.keys() - self.switch.keys()),
            "switch_only": sorted(self.switch.keys() - self.oled.keys()),
            "changed": sorted(p for p in self.oled.keys() & self.switch.keys() if self.oled[p] != self.switch[p]),
            "expires": self.expires if self.active else None,
            "delivered": bool(self.delivered and self.offer == self.token),
        }


def compare(store: Store, who: Who) -> Comparison:
    link = store.db.execute(
        "SELECT set_key,prefix,base,offer,expires,delivered FROM console_links WHERE player=? AND title=?", who
    ).fetchone()
    rev = unss.latest(store, who)
    if not link or not rev:
        raise LookupError("Not linked")
    key, prefix, *rest = link
    options = store.db.execute("SELECT auto,missing FROM link_options WHERE player=? AND title=?", who).fetchone()
    auto, missing = options or (False, False)
    version = store.latest_version(key)
    switch = scope(store.version_files(version.id), prefix) if version and not missing else {}
    oled = scope(unss.revision_files(store, rev), "saves/")
    return Comparison(key, prefix, rev, version.id if version else 0, oled, switch, *rest, bool(auto))


def refresh(store: Store, who: Who) -> str | None:
    if not store.db.execute("SELECT 1 FROM console_links WHERE player=? AND title=?", who).fetchone():
        return None
    c = compare(store, who)
    old = store.db.execute("SELECT state FROM console_links WHERE player=? AND title=?", who).fetchone()[0]
    state = c.state
    with store.db:
        store.db.execute(
            "UPDATE console_links SET state=?,base=? WHERE player=? AND title=?",
            (state, digest(c.oled) if state == "equal" else c.base, *who),
        )
    if state == old:
        return None
    msg = f"{store.title_name(who[1]) or who[1]} · {who[0]} · OLED / Switch 2: {state}"
    store.add_event("sync-conflict" if state == "conflict" else "console-sync", msg, who[1], c.key)
    return msg if state == "conflict" else None


def overview(store: Store) -> list[dict]:
    result = []
    profiles = dict(store.db.execute("SELECT player,uid FROM sync_profiles"))
    excluded = set(store.db.execute("SELECT player,title FROM sync_exclusions").fetchall())
    on_switch = {s.title_id for s in store.sets() if s.title_id}
    for who in store.db.execute(
        "SELECT DISTINCT player,title FROM oled_versions ORDER BY player,title"
    ).fetchall():
        history = store.db.execute(
            "SELECT id,captured,source,digest FROM oled_versions WHERE player=? AND title=? "
            "ORDER BY seq DESC LIMIT 50",
            who,
        )
        item = {
            "player": who[0],
            "uid": profiles.get(who[0]),
            "excluded": tuple(who) in excluded,
            "title": who[1],
            "name": store.title_name(who[1]),
            "custom_name": store.custom_name(who[1]),
            "history": [{"id": k, "at": t, "source": s, "digest": d} for k, t, s, d in history],
            "on_switch": who[1] in on_switch,
        }
        try:
            c = compare(store, who)
            version = store.version(c.version)
            item.update(link=c.preview(), switch_at=iso(version.captured_at) if version else None)
        except LookupError:
            item["targets"] = targets(store, who[1])
        result.append(item)
    return result


def offer_id(store: Store, who: Who) -> str:
    c = compare(store, who)
    if not c.active or c.delivered:
        raise LookupError("No approved transfer")
    return c.token


def download(store: Store, who: Who, revision: str, output, consume: bool) -> None:
    c = compare(store, who)
    if revision not in ("latest", offer_id(store, who)):
        raise LookupError("No approved transfer")
    files = {"saves/" + p: ref for p, ref in c.switch.items()}
    files.update({p: f for p, f in unss.revision_files(store, c.oled_id).items() if p.startswith("bcat/")})
    unss.write_archive(store, files, output)
    if consume:
        with store.db:
            store.db.execute("UPDATE console_links SET delivered=1 WHERE player=? AND title=?", who)


def act(store: Store, cfg: Config, who: Who, body: dict, *, automatic: bool = False, foreground_ftp: bool = False) -> dict:
    action = body.get("action")
    if action in ("profile", "exclude", "pause"):
        from savekeeper.profiles import configure
        return configure(store, who, body)
    if action == "pair":
        pair(store, who, body.get("key"), body.get("prefix"))
        return {"ok": True}
    c = compare(store, who)
    if body.get("token") != c.token:
        raise ValueError("Backups changed. Review the new comparison.")
    if action == "auto":
        enable = body.get("enable") is True
        if enable and store.db.execute("SELECT 1 FROM sync_exclusions WHERE player=? AND title=?", who).fetchone():
            raise ValueError("Remove this game's exclusion first")
        if enable and (c.state != "equal" or body.get("confirm") is not True):
            raise ValueError("Confirm a tested, matching pair first")
        with store.db:
            store.db.execute(
                "INSERT INTO link_options(player,title,auto) VALUES(?,?,?) "
                "ON CONFLICT(player,title) DO UPDATE SET auto=excluded.auto",
                (*who, int(enable)),
            )
            store.db.execute(
                "UPDATE console_links SET offer=NULL,expires=NULL,delivered=NULL WHERE player=? AND title=?", who
            )
        return {"ok": True}
    if action in ("unpair", "cancel"):
        with store.db:
            clause = (
                "DELETE FROM console_links"
                if action == "unpair"
                else ("UPDATE console_links SET expires=0,delivered=NULL")
            )
            store.db.execute(clause + " WHERE player=? AND title=?", who)
            if action == "unpair":
                store.db.execute("INSERT OR IGNORE INTO sync_exclusions VALUES (?,?)", who)
                store.db.execute("DELETE FROM link_options WHERE player=? AND title=?", who)
        return {"ok": True}
    if action not in ("to-oled", "to-switch") or body.get("confirm") is not True:
        raise ValueError("Confirm the transfer direction")
    if c.state in ("initial", "conflict") and body.get("resolve") is not True:
        raise ValueError("Choose which copy to keep")
    if (
        c.state in ("missing", "equal")
        or (c.state == "switch" and action != "to-oled")
        or (c.state == "oled" and action != "to-switch")
    ):
        raise ValueError("No pending change in this direction")
    check_files(c.oled)
    check_files(c.switch)
    if action == "to-oled":
        source = store.db.execute("SELECT source FROM oled_versions WHERE id=?", (c.oled_id,)).fetchone()
        if source[0] != "uNSS":
            raise ValueError("Push once with uNSS first to preserve the OLED's BCAT data")
        with store.db:
            store.db.execute(
                "UPDATE console_links SET offer=?,expires=?,delivered=NULL WHERE player=? AND title=?",
                (c.token, int(time.time()) + 600, *who),
            )
        return {"ok": True}
    row = store.set_row(c.key)
    if not row or row.title_id != who[1]:
        raise ValueError("Unknown destination")
    # Verify both the incoming objects and our ability to recover the target
    # before issuing the first write.
    for ref in set(c.oled.values()) | set(c.switch.values()):
        with store.open_blob(ref.sha256) as data:
            if hashlib.file_digest(data, "sha256").hexdigest() != ref.sha256:
                raise RestoreError("A backup is damaged. No changes were made.")
    with connect(cfg, (["ftp"] if foreground_ftp else ["ttx"]) if automatic else None) as remote:
        plan = WritePlan(row, "OLED", files={c.prefix + p: ref for p, ref in c.oled.items()})
        before = {c.prefix + p: ref for p, ref in c.switch.items()}
        _write(
            cfg,
            store,
            remote,
            plan,
            "delete",
            True,
            "before OLED sync",
            "from OLED",
            extra_scope=c.prefix,
            expected=before,
        )
        if not plan.after or plan.after.status in ("gone", "empty") or compare(store, who).state != "equal":
            raise RestoreError("Verification failed. Check the pre-transfer backup before playing.")
    refresh(store, who)
    return {"ok": True, "written": len(plan.write), "removed": len(plan.extra)}


def automatic_transfer(store: Store, cfg: Config, who: Who, direction: str, *, foreground_ftp: bool = False) -> str | None:
    """Only after a fresh foreground backup. Never automate a deletion or repeat an offer."""
    c = compare(store, who)
    if not c.auto or c.state != direction or not c.base or c.offer == c.token:
        return None
    source = store.db.execute("SELECT source FROM oled_versions WHERE id=?", (c.oled_id,)).fetchone()
    # Keeper imports from Switch 2 in-app. It never needs a legacy BCAT pull.
    if not source or not (source[0] == "uNSS" or (source[0] == "Keeper" and direction == "oled")):
        return None
    src, dst = (c.oled, c.switch) if direction == "oled" else (c.switch, c.oled)
    if src.keys() != dst.keys() or any(src[p].size * 2 < dst[p].size for p in dst):
        return None
    action = "to-switch" if direction == "oled" else "to-oled"
    try:
        act(store, cfg, who, {"action": action, "token": c.token, "confirm": True}, automatic=True, foreground_ftp=foreground_ftp)
    except (ValueError, RestoreError, RemoteError, OSError) as exc:
        with store.db:
            store.db.execute("UPDATE link_options SET auto=0 WHERE player=? AND title=?", who)
        message = f"Auto sync paused for {who[0]} / {who[1]}. Check both backups before playing. {exc}"
        store.add_event("error", message, who[1], c.key)
        return message
    store.add_event("console-sync", f"{who[0]} · {action} · automatic", who[1], c.key)
    return None


def after_backup(store: Store, cfg: Config, report: SyncReport, *, foreground_ftp: bool = False) -> list[str]:
    from savekeeper.profiles import paused
    allow_automatic = (report.protocol == "ttx" or foreground_ftp) and not paused(store)
    live = {r.key for r in report.results if r.status not in ("gone", "empty")}
    warnings = []
    for player, title, key in store.db.execute("SELECT player,title,set_key FROM console_links").fetchall():
        who = (player, title)
        with store.db:
            store.db.execute(
                "INSERT INTO link_options(player,title,missing) VALUES(?,?,?) "
                "ON CONFLICT(player,title) DO UPDATE SET missing=excluded.missing",
                (*who, int(key not in live)),
            )
            if key not in live:
                store.db.execute(
                    "UPDATE console_links SET offer=NULL,expires=NULL,delivered=NULL WHERE player=? AND title=?",
                    who,
                )
                store.db.execute("UPDATE link_options SET auto=0 WHERE player=? AND title=?", who)
        warning = refresh(store, who)
        # A background FTP server can also be present while a game is running.
        if allow_automatic and key in live and not warning:
            direction = compare(store, who).state
            if direction in ("oled", "switch"):
                warning = automatic_transfer(store, cfg, who, direction, foreground_ftp=foreground_ftp)
        if warning:
            warnings.append(warning)
    return warnings
