"""One complete backup, as the service, the command line and the web interface start it:
fetch, keep versions, fetch pictures, prune, warn and notify."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from savekeeper.artwork import fetch_artwork
from savekeeper import bridge
from savekeeper.config import Config
from savekeeper.lock import DataLock
from savekeeper.notify import Notifier
from savekeeper.remote import RemoteError, connect
from savekeeper.retention import PruneReport, prune
from savekeeper.store import Store, now_utc
from savekeeper.sync import SyncReport, human_size, run_sync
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


def backup(
    cfg: Config,
    store: Store,
    trigger: str = "auto",
    protocols: list[str] | None = None,
    force_fetch: bool = False,
    lock_wait: float = 0.0,
    notifier: Notifier | None = None,
) -> Outcome:
    """Back up everything now. Raises Busy if another backup or restore is running, RemoteError
    if the console can't be read (both after recording it)."""
    notifier = notifier or Notifier(cfg)
    with DataLock(cfg.data_dir, wait=lock_wait):
        previous = store.runs(1)
        failing_already = bool(previous and previous[0]["error"])
        first_ever = store.db.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 0
        run_id = store.start_run(trigger)
        started = time.monotonic()
        try:
            with connect(cfg, protocols) as remote:
                report = run_sync(cfg, store, remote, force_fetch=force_fetch)
                title_ids = {r.title_id for r in report.results if r.title_id}
                try:
                    fetch_artwork(remote, store, title_ids)
                except RemoteError as exc:
                    log.warning("couldn't fetch the pictures: %s", exc)
            pruned = prune(store, cfg, now_utc())
            if cfg.unss_enabled:
                for warning in bridge.after_backup(store, cfg, report):
                    notifier.send("warnings", "Savekeeper · console sync", warning)
        except RemoteError as exc:
            store.finish_run(run_id, error=str(exc))
            if not failing_already:
                store.add_event("error", f"A backup failed: {exc}", data={"trigger": trigger})
                notifier.send("errors", "nx2-savekeeper: backup failed", str(exc))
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
        outcome.warnings = detect(store, report)
    for warning in outcome.warnings:
        store.add_event(warning.kind, warning.message, warning.title_id, warning.set_key, warning.data)
        log.warning("%s", warning.message)
        notifier.send("warnings", "nx2-savekeeper: check a save", warning.message, {"kind": warning.kind, **warning.data})
    new = report.new_versions
    if new:
        names = ", ".join(sorted({f"{r.title} ({r.kind})" for r in new}))
        store.add_event(
            "backup",
            f"{len(new)} new version(s): {names}",
            data={"versions": [{"key": r.key, "label": r.label, "version_id": r.version_id} for r in new], "trigger": trigger},
        )
        notifier.send("backups", f"nx2-savekeeper: {len(new)} new version(s)", names)
    log.info("backup done in %.1fs: %s", outcome.seconds, outcome.summary())
    return outcome
