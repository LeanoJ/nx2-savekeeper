"""Putting a kept version back: onto the console (only when asked, and after a fresh backup of
what is there now), into another save folder of the same game, or into a folder on this machine."""

from __future__ import annotations

import hashlib
import logging
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path

from savekeeper.config import Config
from savekeeper.remote import Remote, join
from savekeeper.store import FileRef, SaveSet, SetRow, Store, Version
from savekeeper.sync import SetResult, sync_set

log = logging.getLogger(__name__)

EXTRA_MODES = ("keep", "rename", "delete")
USER_FOLDER = re.compile(r"^[0-9a-fA-F]{32}$")
# Save folders whose files sit in one folder per user of the console (lfs-save/<user>/...).
PER_USER = re.compile(r"^(lfs-save.*|save-lfs.*)$", re.IGNORECASE)


class RestoreError(Exception):
    """The version can't be found, read or written back."""


# ---------------------------------------------------------------------- finding what to restore


def title_label(store: Store, row: SetRow) -> str:
    if row.title_id is None:
        return row.remote_path
    name = store.title_name(row.title_id)
    return f"{name} [{row.title_id}]" if name else f"[{row.title_id}]"


def find_sets(store: Store, query: str, kind: str | None = None) -> list[SetRow]:
    """Save folders whose title name, title id, folder or console path contains `query`."""
    needle = query.strip().lower()
    titles = store.titles()
    found = []
    for row in store.sets():
        haystack = [row.key, row.remote_path, row.dir, row.title_id or "", titles.get(row.title_id or "", "")]
        if needle and not any(needle in text.lower() for text in haystack):
            continue
        if kind and row.kind.lower() != kind.lower():
            continue
        found.append(row)
    return found


def find_one_set(store: Store, query: str, kind: str | None = None) -> SetRow:
    rows = find_sets(store, query, kind)
    if not rows:
        raise RestoreError(f"no backed-up save folder matches {query!r}" + (f" with --kind {kind}" if kind else ""))
    if len({r.title_id for r in rows}) == 1 and kind is None and len(rows) > 1:
        kinds = ", ".join(r.kind for r in rows)
        raise RestoreError(f"{title_label(store, rows[0])} has several save folders ({kinds}); add --kind")
    if len(rows) > 1:
        choices = "\n".join(f"  {title_label(store, r)}  --kind {r.kind}   ({r.remote_path})" for r in rows)
        raise RestoreError(f"{query!r} matches more than one save folder; narrow it down:\n{choices}")
    return rows[0]


def pick_version(versions: list[Version], spec: str | None) -> Version:
    """`latest`, a number from the `versions` list (1 is the newest) or the start of a label."""
    if not versions:
        raise RestoreError("this save folder has no kept versions")
    spec = (spec or "latest").strip()
    if spec == "latest":
        return versions[0]
    if spec.isdigit() and len(spec) <= 4:
        index = int(spec)
        if not 1 <= index <= len(versions):
            raise RestoreError(f"there are {len(versions)} versions; pick a number from 1 to {len(versions)}")
        return versions[index - 1]
    exact = [v for v in versions if v.label == spec]
    if exact:
        return exact[0]
    matches = [v for v in versions if v.label.startswith(spec)]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise RestoreError(f"no version label starts with {spec!r}")
    raise RestoreError(f"{spec!r} matches {len(matches)} versions: " + ", ".join(v.label for v in matches))


# ---------------------------------------------------------------------- reading a kept version


def checked_files(store: Store, version: Version) -> dict[str, FileRef]:
    """The version's files, each one's stored bytes checked against its checksum."""
    files = store.version_files(version.id)
    for rel, ref in files.items():
        if not store.has_blob(ref.sha256):
            raise RestoreError(f"version {version.label}: the stored copy of {rel} is missing")
        digest = hashlib.sha256()
        with store.open_blob(ref.sha256) as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        if digest.hexdigest() != ref.sha256:
            raise RestoreError(f"version {version.label}: the stored copy of {rel} is damaged")
    return files


def export_version(store: Store, version: Version, out_dir: Path) -> list[Path]:
    """Unpack a version into a folder on this machine, e.g. to copy it by hand."""
    files = checked_files(store, version)
    out_dir.mkdir(parents=True, exist_ok=True)
    root = out_dir.resolve()
    written = []
    for rel, ref in sorted(files.items()):
        target = (out_dir / rel).resolve()
        if root not in target.parents:
            raise RestoreError(f"refusing to write {rel} outside {out_dir}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(store.blob_bytes(ref.sha256))
        written.append(target)
    return written


# ---------------------------------------------------------------------- writing to the console


@dataclass
class WritePlan:
    target: SetRow
    source_label: str  # what is written: "<label>" or "<kind> <label>"
    files: dict[str, FileRef] = field(default_factory=dict)  # path in the target folder -> what goes there
    write: list[str] = field(default_factory=list)  # differs on the console or isn't there
    same: list[str] = field(default_factory=list)  # already as it should be
    extra: list[str] = field(default_factory=list)  # on the console, not in what is written
    before: SetResult | None = None  # the backup taken just before
    after: SetResult | None = None  # the backup taken right after
    done: bool = False


def _write(
    cfg: Config,
    store: Store,
    remote: Remote,
    plan: WritePlan,
    extra: str,
    apply: bool,
    reason_before: str,
    reason_after: str,
    extra_scope: str = "",
    suffix: str = "old",
    expected: dict[str, FileRef] | None = None,
) -> WritePlan:
    """Compare `plan.files` with the console and, with `apply`, write them. The folder as it is now
    is backed up first, so this can itself be undone."""
    if extra not in EXTRA_MODES:
        raise RestoreError(f"--extra must be one of {', '.join(EXTRA_MODES)}")
    row = plan.target
    save_set = SaveSet(row.key, row.title_id, row.kind, row.remote_path)
    plan.before = sync_set(cfg, store, remote, save_set, reason=reason_before if apply else "sync", force_fetch=True)
    console = {} if plan.before.status in ("gone", "empty") else store.files(row.key)
    if expected is not None and expected != {
        p: FileRef(f.sha256, f.size) for p, f in console.items() if p.startswith(extra_scope)
    }:
        raise RestoreError("Switch 2 changed since preview. Refresh and compare again.")
    for rel, ref in sorted(plan.files.items()):
        on_console = console.get(rel)
        (plan.same if on_console and on_console.sha256 == ref.sha256 else plan.write).append(rel)
    plan.extra = sorted(rel for rel in console if rel not in plan.files and rel.startswith(extra_scope))
    if not apply:
        return plan

    made: set[str] = set()
    for rel in plan.write:
        ref = plan.files[rel]
        path = join(row.remote_path, rel)
        folder = posixpath.dirname(path)
        if folder not in made:
            remote.mkdirs(folder)
            made.add(folder)
        with store.open_blob(ref.sha256) as source:
            remote.upload(source, ref.size, path)
        back = hashlib.sha256(remote.read_bytes(path)).hexdigest()
        if back != ref.sha256:
            raise RestoreError(f"{path} reads back different from what was written")
        log.info("wrote %s", path)
    for rel in plan.extra:
        path = join(row.remote_path, rel)
        if extra == "rename":
            remote.rename(path, f"{path}.savekeeper-{suffix}")
            log.info("renamed %s (not in what was written)", path)
        elif extra == "delete":
            remote.delete(path)
            log.info("deleted %s (not in what was written; it is in the backup taken before)", path)
    plan.after = sync_set(cfg, store, remote, save_set, reason=reason_after, force_fetch=True)
    plan.done = True
    return plan


def restore(
    cfg: Config,
    store: Store,
    remote: Remote,
    row: SetRow,
    version: Version,
    extra: str = "keep",
    apply: bool = False,
) -> WritePlan:
    """Write a kept version back into its own save folder."""
    if version.set_key != row.key:
        raise RestoreError("that version belongs to another save folder")
    plan = WritePlan(row, version.label, files=checked_files(store, version))
    return _write(cfg, store, remote, plan, extra, apply, "pre-restore", f"restored {version.label}", suffix=version.label)


# ---------------------------------------------------------------------- copying between save folders


def user_folders(paths: list[str] | dict) -> set[str]:
    return {p.split("/", 1)[0] for p in paths if "/" in p and USER_FOLDER.match(p.split("/", 1)[0])}


def known_users(store: Store) -> set[str]:
    """The console users nx2-flow has made LayeredFS save folders for, across all games."""
    users: set[str] = set()
    for row in store.sets():
        if PER_USER.match(row.kind):
            users |= user_folders(list(store.files(row.key)))
    return users


def copy_target(store: Store, source: SetRow, to_kind: str) -> SetRow:
    """The game's save folder named `to_kind`; one not seen yet is where nx2-flow would make it."""
    if source.title_id is None or source.kind in ("donor-saves", "extra") or source.kind.startswith("n-launcher-"):
        raise RestoreError("only a game's own save folders (save, lfs-save, ...) can be copied between")
    key = f"{source.title_id}/{to_kind}"
    if not re.match(r"^(save|saves|lfs-save.*|save-lfs.*)$", to_kind, re.IGNORECASE) or "/" in to_kind:
        raise RestoreError(f"{to_kind!r} isn't a save folder nx2-flow uses")
    row = store.set_row(key)
    if row is not None:
        return row
    parent = posixpath.dirname(source.remote_path)
    store.register(SaveSet(key, source.title_id, to_kind, join(parent, to_kind)), source.last_seen)
    found = store.set_row(key)
    assert found is not None
    return found


def map_files(
    files: dict[str, FileRef], from_kind: str, to_kind: str, from_user: str | None, to_user: str | None
) -> dict[str, FileRef]:
    """A save folder's files laid out for another one: `save/` holds them directly, `lfs-save/`
    in a folder per console user."""
    if PER_USER.match(from_kind):
        if from_user is None:
            raise RestoreError("pick the user folder to copy from")
        prefix = from_user + "/"
        files = {rel[len(prefix):]: ref for rel, ref in files.items() if rel.startswith(prefix)}
        if not files:
            raise RestoreError(f"the version has no files for user {from_user}")
    if PER_USER.match(to_kind):
        if to_user is None:
            raise RestoreError("pick the user folder to copy to")
        files = {f"{to_user}/{rel}": ref for rel, ref in files.items()}
    return files


def _one(found: set[str], what: str) -> str | None:
    if len(found) == 1:
        return next(iter(found))
    if not found:
        return None
    raise RestoreError(f"there are several {what}: {', '.join(sorted(found))}; pick one with --user")


def copy(
    cfg: Config,
    store: Store,
    remote: Remote,
    source: SetRow,
    version: Version,
    to_kind: str,
    user: str | None = None,
    extra: str = "keep",
    apply: bool = False,
) -> WritePlan:
    """Write a version of one save folder into another save folder of the same game, e.g. the
    progress made with the game loader (save/) into LayeredFS's folder (lfs-save/<user>/)."""
    if version.set_key != source.key:
        raise RestoreError("that version belongs to another save folder")
    if to_kind == source.kind:
        raise RestoreError("that is the same save folder; use restore")
    existed = store.set_row(f"{source.title_id}/{to_kind}") is not None
    target = copy_target(store, source, to_kind)
    try:
        return _copy(cfg, store, remote, source, version, target, user, extra, apply)
    finally:
        if not existed and not apply:
            store.forget_set(target.key)  # only looked at: leave no trace of the folder


def _copy(
    cfg: Config, store: Store, remote: Remote, source: SetRow, version: Version, target: SetRow,
    user: str | None, extra: str, apply: bool,
) -> WritePlan:
    to_kind = target.kind
    files = checked_files(store, version)
    from_user = to_user = None
    if PER_USER.match(source.kind):
        from_user = user if user and user in user_folders(files) else _one(user_folders(files), "user folders in the version")
    if PER_USER.match(to_kind):
        to_user = user or _one(user_folders(list(store.files(target.key))), "user folders in the target") or _one(
            known_users(store), "console users"
        )
        if to_user is None:
            raise RestoreError("no console user is known yet: start any game through LayeredFS once, or give --user")
    mapped = map_files(files, source.kind, to_kind, from_user, to_user)
    plan = WritePlan(target, f"{source.kind} {version.label}", files=mapped)
    scope = f"{to_user}/" if to_user else ""
    return _write(
        cfg, store, remote, plan, extra, apply, "pre-copy", f"copied from {source.kind} {version.label}",
        extra_scope=scope, suffix=version.label,
    )
