"""Many save folders in one zip file: the ones chosen in the web interface, or, once a day, all of
them into EXPORT_DIR (a second place for your saves, such as a share that is backed up itself).

The zip holds each save folder's newest version as plain files, in the same folders as
DATA_DIR/current ("<Title> [<title id>]/<save folder>/..."), and _savekeeper.json, which says for
each folder which game it belongs to, where it is on the console, which version it is and every
file's checksum."""

from __future__ import annotations

import json
import logging
import os
import shutil
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO

from savekeeper.config import Config
from savekeeper.store import MANIFEST_NAME, SetRow, Store, iso, now_utc, parse_iso

log = logging.getLogger(__name__)

PREFIX = "nx2-savekeeper_"
_missing_warned: set[str] = set()


def bundle_name(moment: datetime) -> str:
    return f"{PREFIX}{moment.astimezone():%Y-%m-%d_%H-%M}.zip"


def write_bundle(store: Store, rows: list[SetRow], out: BinaryIO) -> int:
    """Write the newest version of each of these save folders into one zip. Returns how many
    folders it holds (those without a kept version are left out)."""
    manifest: dict = {"made": iso(now_utc()), "folders": []}
    titles = store.titles()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for row in rows:
            version = store.latest_version(row.key)
            if version is None:
                continue
            files = store.version_files(version.id)
            stamp = version.captured_at.astimezone().timetuple()[:6]
            for rel, ref in sorted(files.items()):
                info = zipfile.ZipInfo(f"{row.dir}/{rel}", date_time=stamp)
                info.compress_type = zipfile.ZIP_DEFLATED
                with store.open_blob(ref.sha256) as src, archive.open(info, "w", force_zip64=True) as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
            manifest["folders"].append(
                {
                    "folder": row.dir,
                    "title": titles.get(row.title_id or "") if row.title_id else row.remote_path,
                    "title_id": row.title_id,
                    "kind": row.kind,
                    "console_path": row.remote_path,
                    "label": version.label,
                    "captured_at": iso(version.captured_at),
                    **({"note": version.note} if version.note else {}),
                    "files": {rel: {"size": ref.size, "sha256": ref.sha256} for rel, ref in sorted(files.items())},
                }
            )
        archive.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2, ensure_ascii=False))
    return len(manifest["folders"])


def periodic_export(cfg: Config, store: Store, now: datetime | None = None) -> Path | None:
    """Every EXPORT_EVERY_HOURS, when anything changed since the last one, write a zip of every
    save folder into EXPORT_DIR and keep the newest EXPORT_KEEP of them. Returns the new file.
    Raises OSError if the folder can't be written."""
    if not cfg.export_dir:
        return None
    now = now or now_utc()
    folder = Path(cfg.export_dir)
    if not folder.is_dir():
        if cfg.export_dir not in _missing_warned:
            _missing_warned.add(cfg.export_dir)
            log.warning("EXPORT_DIR %s doesn't exist (mount a folder there): no zip copies are made", folder)
        return None
    made = sorted(folder.glob(f"{PREFIX}*.zip"), key=lambda p: p.stat().st_mtime)
    if made:
        last = datetime.fromtimestamp(made[-1].stat().st_mtime, timezone.utc)
        if now - last < timedelta(hours=cfg.export_every_hours):
            return None
        newest = store.db.execute("SELECT MAX(captured_at) FROM versions").fetchone()[0]
        if newest is None or parse_iso(newest) <= last:
            return None  # nothing new since the last copy
    rows = [row for row in store.sets() if store.latest_version(row.key) is not None]
    if not rows:
        return None
    target = folder / bundle_name(now)
    partial = target.with_name(target.name + ".part")
    try:
        with open(partial, "wb") as handle:
            count = write_bundle(store, rows, handle)
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    log.info("wrote a copy of %d save folder(s) to %s", count, target)
    if cfg.export_keep:
        made = sorted(folder.glob(f"{PREFIX}*.zip"), key=lambda p: p.stat().st_mtime)
        for old in made[: -cfg.export_keep]:
            old.unlink(missing_ok=True)
            log.info("removed the old copy %s", old.name)
    return target
