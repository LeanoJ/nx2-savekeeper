"""One pass over the console: find the save folders, fetch what changed, keep a version of each
folder whose contents changed."""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from savekeeper.config import Config
from savekeeper.discover import discover_sets, resolve_titles
from savekeeper.remote import NotFound, Remote, join
from savekeeper.store import FileRef, FileRow, SaveSet, Store, now_utc, sha256_file

log = logging.getLogger(__name__)

# Files a transfer leaves behind while it writes; never a save.
SKIP_SUFFIXES = (".ttpart",)


@dataclass
class SetResult:
    key: str
    title: str
    kind: str
    status: str  # "new version", "unchanged", "empty", "gone"
    label: str | None = None
    files: int = 0
    bytes: int = 0
    fetched: int = 0
    fetched_bytes: int = 0
    title_id: str | None = None
    version_id: int | None = None
    previous_version_id: int | None = None  # the newest version before this pass, if any
    previous_bytes: int | None = None


@dataclass
class _Item:
    size: int
    mtime: str
    sha256: str
    source: Path  # where the bytes are now: the staging folder (fetched) or current/ (kept)
    fetched: bool = False


@dataclass
class SyncReport:
    started: datetime
    protocol: str
    results: list[SetResult] = field(default_factory=list)

    @property
    def new_versions(self) -> list[SetResult]:
        return [r for r in self.results if r.status == "new version"]


def manifest_hash(items: dict[str, _Item]) -> str:
    text = "\n".join(f"{rel}\t{items[rel].sha256}" for rel in sorted(items))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def title_of(store: Store, save_set: SaveSet) -> str:
    if save_set.title_id is None:
        return save_set.remote_path
    return store.title_name(save_set.title_id) or save_set.title_id


def run_sync(
    cfg: Config,
    store: Store,
    remote: Remote,
    only: set[str] | None = None,
    reason: str = "sync",
    force_fetch: bool = False,
) -> SyncReport:
    """Back up every save folder (or those whose keys are in `only`)."""
    report = SyncReport(started=now_utc(), protocol=remote.protocol)
    sets = discover_sets(remote, cfg)
    paired = {r[0] for r in store.db.execute("SELECT set_key FROM console_links")} if cfg.unss_enabled else set()
    resolve_titles(remote, store, {s.title_id for s in sets if s.title_id}, report.started)
    for save_set in sets:
        if only is not None and save_set.key not in only:
            continue
        result = sync_set(cfg, store, remote, save_set, reason=reason, force_fetch=force_fetch or save_set.key in paired)
        report.results.append(result)
        if result.status == "new version":
            log.info(
                "%s (%s): new version %s, %d file(s), %s; fetched %d",
                result.title, result.kind, result.label, result.files, human_size(result.bytes), result.fetched,
            )
        else:
            log.debug("%s (%s): %s", result.title, result.kind, result.status)
    store.clear_staging()
    return report


def sync_set(
    cfg: Config, store: Store, remote: Remote, save_set: SaveSet, reason: str = "sync", force_fetch: bool = False
) -> SetResult:
    moment = now_utc()
    set_dir = store.register(save_set, moment)
    title = title_of(store, save_set)
    latest = store.latest_version(save_set.key)
    result = SetResult(
        save_set.key, title, save_set.kind, "unchanged", title_id=save_set.title_id,
        previous_version_id=latest.id if latest else None, previous_bytes=latest.bytes if latest else None,
    )
    try:
        listing = remote.walk(save_set.remote_path)
    except NotFound:
        result.status = "gone"
        return result
    listing = {rel: e for rel, e in listing.items() if not rel.endswith(SKIP_SUFFIXES)}
    if not listing:
        result.status = "empty"
        return result

    known = store.files(save_set.key)
    current = store.current_path(set_dir)
    staging = store.new_staging()
    small = cfg.always_fetch_below_mb * 1024 * 1024
    items: dict[str, _Item] = {}
    try:
        for rel, entry in sorted(listing.items()):
            row = known.get(rel)
            local = current / rel
            unchanged = (
                row is not None
                and row.size == entry.size
                and row.mtime == entry.mtime
                and local.is_file()
                and local.stat().st_size == entry.size
            )
            # Without exact times (plain FTP LIST), small files are fetched every time: a save
            # rewritten within the same minute at the same size would otherwise be missed.
            trust_listing = remote.precise_mtime or entry.size >= small
            if unchanged and trust_listing and not force_fetch:
                items[rel] = _Item(row.size, row.mtime, row.sha256, local)
                continue
            target = staging / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as handle:
                size = remote.download(join(save_set.remote_path, rel), handle)
            result.fetched += 1
            result.fetched_bytes += size
            items[rel] = _Item(size, entry.mtime, sha256_file(target), target, fetched=True)

        digest = manifest_hash(items)
        result.files = len(items)
        result.bytes = sum(i.size for i in items.values())
        if latest is None or latest.manifest != digest:
            for item in items.values():
                if not store.has_blob(item.sha256):
                    store.put_blob(item.source, item.sha256)
            label = store.unique_label(save_set.key, moment)
            files = {rel: FileRef(i.sha256, i.size) for rel, i in items.items()}
            result.version_id = store.add_version(save_set.key, moment, label, reason, digest, files)
            result.status, result.label = "new version", label
        _update_current(current, items)
        store.replace_files(save_set.key, [FileRow(rel, i.size, i.mtime, i.sha256) for rel, i in items.items()])
        return result
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _update_current(current: Path, items: dict[str, _Item]) -> None:
    current.mkdir(parents=True, exist_ok=True)
    for rel, item in items.items():
        if item.fetched:
            target = current / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(item.source, target)
            item.source = target
    for path in sorted(current.rglob("*"), reverse=True):
        rel = path.relative_to(current).as_posix()
        if path.is_file() and rel not in items:
            path.unlink()
        elif path.is_dir() and not any(path.iterdir()):
            path.rmdir()


def human_size(count: int) -> str:
    size = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{count} B"
