"""Putting a kept version back: onto the console (only when asked, and after a fresh backup of
what is there now), or into a folder on this machine."""

from __future__ import annotations

import hashlib
import json
import logging
import posixpath
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from savekeeper.config import Config
from savekeeper.remote import Remote, join
from savekeeper.store import MANIFEST_NAME, SaveSet, SetRow, Store, Version
from savekeeper.sync import SetResult, sync_set

log = logging.getLogger(__name__)

EXTRA_MODES = ("keep", "rename", "delete")


class RestoreError(Exception):
    """The version can't be found, read or written back."""


# ---------------------------------------------------------------------- finding what to restore


def title_label(store: Store, row: SetRow) -> str:
    name = store.title_name(row.title_id) if row.title_id else None
    if row.title_id is None:
        return row.remote_path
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


def read_manifest(store: Store, version: Version) -> dict:
    path = store.archive_path(version.archive)
    try:
        with zipfile.ZipFile(path) as archive:
            return json.loads(archive.read(MANIFEST_NAME))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        raise RestoreError(f"can't read {path}: {exc}") from exc


def check_archive(store: Store, version: Version) -> dict[str, dict]:
    """Every file in the version, checked against the checksums written beside it."""
    path = store.archive_path(version.archive)
    manifest = read_manifest(store, version)
    files: dict[str, dict] = manifest.get("files", {})
    with zipfile.ZipFile(path) as archive:
        for rel, meta in files.items():
            digest = hashlib.sha256()
            with archive.open(rel) as member:
                for block in iter(lambda: member.read(1 << 20), b""):
                    digest.update(block)
            if digest.hexdigest() != meta["sha256"]:
                raise RestoreError(f"{path}: {rel} doesn't match its checksum; the archive is damaged")
    return files


def export_version(store: Store, version: Version, out_dir: Path) -> list[Path]:
    """Unpack a version into a folder on this machine, e.g. to copy it by hand."""
    files = check_archive(store, version)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    with zipfile.ZipFile(store.archive_path(version.archive)) as archive:
        for rel in sorted(files):
            target = (out_dir / rel).resolve()
            if out_dir.resolve() not in target.parents:
                raise RestoreError(f"refusing to write {rel} outside {out_dir}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(rel))
            written.append(target)
    return written


# ---------------------------------------------------------------------- writing back to the console


@dataclass
class RestorePlan:
    row: SetRow
    version: Version
    write: list[str] = field(default_factory=list)  # differs on the console or isn't there
    same: list[str] = field(default_factory=list)  # already as in the version
    extra: list[str] = field(default_factory=list)  # on the console, not in the version
    before: SetResult | None = None  # the backup taken just before
    after: SetResult | None = None  # the backup taken right after
    done: bool = False


def restore(
    cfg: Config,
    store: Store,
    remote: Remote,
    row: SetRow,
    version: Version,
    extra: str = "keep",
    apply: bool = False,
) -> RestorePlan:
    """Compare the version with the console and, with `apply`, write it back.

    Before anything is written, the folder as it is now on the console is backed up as a version
    of its own (reason "pre-restore"), so a restore can itself be undone."""
    if extra not in EXTRA_MODES:
        raise RestoreError(f"--extra must be one of {', '.join(EXTRA_MODES)}")
    if version.set_key != row.key:
        raise RestoreError("that version belongs to another save folder")
    wanted = check_archive(store, version)
    save_set = SaveSet(row.key, row.title_id, row.kind, row.remote_path)

    plan = RestorePlan(row, version)
    plan.before = sync_set(cfg, store, remote, save_set, reason="pre-restore" if apply else "sync", force_fetch=True)
    console = {} if plan.before.status in ("gone", "empty") else store.files(row.key)
    for rel, meta in sorted(wanted.items()):
        on_console = console.get(rel)
        (plan.same if on_console and on_console.sha256 == meta["sha256"] else plan.write).append(rel)
    plan.extra = sorted(rel for rel in console if rel not in wanted)
    if not apply:
        return plan

    made: set[str] = set()
    with zipfile.ZipFile(store.archive_path(version.archive)) as archive:
        for rel in plan.write:
            path = join(row.remote_path, rel)
            folder = posixpath.dirname(path)
            if folder not in made:
                remote.mkdirs(folder)
                made.add(folder)
            info = archive.getinfo(rel)
            with archive.open(info) as source:
                remote.upload(source, info.file_size, path)
            back = hashlib.sha256(remote.read_bytes(path)).hexdigest()
            if back != wanted[rel]["sha256"]:
                raise RestoreError(f"{path} reads back different from what was written")
            log.info("wrote %s", path)
    for rel in plan.extra:
        path = join(row.remote_path, rel)
        if extra == "rename":
            remote.rename(path, f"{path}.savekeeper-{version.label}")
            log.info("renamed %s (not in the restored version)", path)
        elif extra == "delete":
            remote.delete(path)
            log.info("deleted %s (not in the restored version; it is in the pre-restore backup)", path)
    plan.after = sync_set(cfg, store, remote, save_set, reason=f"restored {version.label}", force_fetch=True)
    plan.done = True
    return plan
