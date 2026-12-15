"""One complete backup, as the service, the command line and the web interface start it:
fetch, keep versions, fetch pictures, prune, warn and notify."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from savekeeper.artwork import fetch_artwork
from savekeeper import bridge, profiles
from savekeeper.config import Config
from savekeeper.export import periodic_export
from savekeeper.lock import DataLock
from savekeeper.messages import language, say
from savekeeper.notify import Notifier
from savekeeper.remote import RemoteError, connect
from savekeeper.retention import PruneReport, prune
from savekeeper.store import Store, now_utc
from savekeeper.sync import SyncReport, human_size, run_sync
from savekeeper.titledb import lookup_after_backup
from savekeeper.watch import SaveWarning, detect

log = logging.getLogger(__name__)


@dataclass
class Outcome:
    report: SyncReport
    pruned: PruneReport
    seconds: float
    warnings: list[SaveWarning] = field(default_factory=list)

    @property
    def fetched(self) -> int:
        return sum(r.fetched for r in self.report.results)

    @property
    def fetched_bytes(self) -> int:
        return sum(r.fetched_bytes for r in self.report.results)

    def summary(self) -> str:
        new = self.report.new_versions
        return (
            f"{len(self.report.results)} save folder(s) by {self.report.protocol.upper()}, {len(new)} new version(s), "
            f"{self.fetched} file(s) fetched ({human_size(self.fetched_bytes)})"
            + (f", {len(self.pruned.removed)} old version(s) removed" if self.pruned.removed else "")
        )


_export_failing = False


def _export(cfg: Config, store: Store, notifier: Notifier) -> None:
    """The daily zip copy into EXPORT_DIR. A failure is reported once, not after every backup."""
    global _export_failing
    try:
        periodic_export(cfg, store)
    except OSError as exc:
        log.warning("couldn't write the zip copy into %s: %s", cfg.export_dir, exc)
        if not _export_failing:
            lang = language(store)
            message = say(lang, "export_failed", folder=cfg.export_dir, error=exc)
            store.add_event("error", message)
            notifier.send("errors", say(lang, "export_failed_title"), message)
        _export_failing = True
    else:
        _export_failing = False


def backup(
    cfg: Config,
    store: Store,
    trigger: str = "auto",
    protocols: list[str] | None = None,
    force_fetch: bool = False,
    lock_wait: float = 0.0,
    notifier: Notifier | None = None,
    foreground: bool = False,
) -> Outcome:
    """Back up everything now. Raises Busy if another backup or restore is running, RemoteError
    if the console can't be read (both after recording it)."""
    notifier = notifier or Notifier(cfg)
    lang = language(store)
    with DataLock(cfg.data_dir, wait=lock_wait):
        previous = store.runs(1)
        failing_already = bool(previous and previous[0]["error"])
        first_ever = store.db.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 0
        run_id = store.start_run(trigger)
        started = time.monotonic()
        try:
            with connect(cfg, protocols) as remote:
                report = run_sync(cfg, store, remote, force_fetch=force_fetch)
                if cfg.unss_enabled:
                    profiles.reconcile(store, cfg, remote, report, foreground)
                title_ids = {r.title_id for r in report.results if r.title_id}
                try:
                    fetch_artwork(remote, store, title_ids)
                except RemoteError as exc:
                    log.warning("couldn't fetch the pictures: %s", exc)
            pruned = prune(store, cfg, now_utc())
            if cfg.unss_enabled:
                for warning in bridge.after_backup(store, cfg, report, foreground_ftp=foreground and report.protocol == "ftp"):
                    notifier.send("warnings", "Savekeeper · console sync", warning)
            _export(cfg, store, notifier)
        except RemoteError as exc:
            store.finish_run(run_id, error=str(exc))
            if not failing_already:
                store.add_event("error", say(lang, "backup_failed", error=exc), data={"trigger": trigger})
                notifier.send("errors", say(lang, "backup_failed_title"), str(exc))
            raise
        outcome = Outcome(report, pruned, time.monotonic() - started)
        store.finish_run(
            run_id,
            protocol=report.protocol,
            folders=len(report.results),
            new_versions=len(report.new_versions),
            fetched_files=outcome.fetched,
            fetched_bytes=outcome.fetched_bytes,
        )

    if not first_ever:
        outcome.warnings = detect(store, report, lang)
    for warning in outcome.warnings:
        store.add_event(warning.kind, warning.message, warning.title_id, warning.set_key, warning.data)
        log.warning("%s", warning.message)
        notifier.send("warnings", say(lang, "check_save_title"), warning.message, {"kind": warning.kind, **warning.data})
    new = report.new_versions
    if new:
        names = ", ".join(sorted({f"{r.title} ({r.kind})" for r in new}))
        store.add_event(
            "backup",
            say(lang, "new_versions", count=len(new), names=names),
            data={"versions": [{"key": r.key, "label": r.label, "version_id": r.version_id} for r in new], "trigger": trigger},
        )
        notifier.send("backups", say(lang, "new_versions_title", count=len(new)), names)
    log.info("backup done in %.1fs: %s", outcome.seconds, outcome.summary())
    lookup_after_backup(cfg, store)  # needs the internet, not the console: after the lock
    return outcome
