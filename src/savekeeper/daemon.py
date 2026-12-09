"""The service: watch for the console and back it up whenever it can be reached.

Every POLL_SECONDS it knocks on the console (FTP first, then the Transfer screen). When the
console appears, it backs everything up at once; while it stays reachable, again every
RESYNC_MINUTES. Old versions are pruned after each backup. It never writes to the console."""

from __future__ import annotations

import logging
import signal
import threading
import time
from datetime import datetime

from savekeeper import __version__
from savekeeper.config import Config
from savekeeper.lock import Busy, DataLock
from savekeeper.remote import RemoteError, connect, probe
from savekeeper.retention import prune
from savekeeper.store import Store, iso, now_utc
from savekeeper.sync import human_size, run_sync

log = logging.getLogger(__name__)

RETRY_AFTER_ERROR = 120  # seconds


class Daemon:
    def __init__(self, cfg: Config, store: Store):
        self.cfg = cfg
        self.store = store
        self.stopping = threading.Event()
        self.online = False
        self.next_sync = 0.0  # time.monotonic() at which a sync is due while online
        self.status: dict = {
            "service": "nx2-savekeeper",
            "version": __version__,
            "host": cfg.host,
            "state": "starting",
            "poll_seconds": cfg.poll_seconds,
            "last_seen_online": None,
            "last_sync": None,
            "last_error": None,
        }
        previous = store.read_status()
        for key in ("last_seen_online", "last_sync", "last_error"):
            self.status[key] = previous.get(key)

    # ------------------------------------------------------------------ loop

    def run(self) -> None:
        for name in ("SIGTERM", "SIGINT"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), lambda *_: self.stopping.set())
        cfg = self.cfg
        log.info(
            "nx2-savekeeper %s watching %s (FTP port %d, Transfer port %d, protocol %s); data in %s",
            __version__, cfg.host, cfg.ftp_port, cfg.ttx_port, cfg.protocol, cfg.data_dir,
        )
        log.info(
            "checking every %ds; while reachable, a backup every %d min; keeping %d days and at least %d versions",
            cfg.poll_seconds, cfg.resync_minutes, cfg.retention_days, cfg.keep_min_versions,
        )
        self._set_state("waiting")
        while not self.stopping.is_set():
            try:
                self.tick()
            except Exception:  # keep the service alive; the next tick tries again
                log.exception("unexpected error")
                self._record_error("unexpected error, see the log")
            self._write_status()
            self.stopping.wait(cfg.poll_seconds)
        self._set_state("stopped")
        self._write_status()
        log.info("stopped")

    def tick(self) -> None:
        reachable = probe(self.cfg)
        now = time.monotonic()
        if not reachable:
            if self.online:
                log.info("the console can't be reached any more; waiting for it")
            self.online = False
            self._set_state("waiting")
            return
        came_online = not self.online
        self.online = True
        self.status["last_seen_online"] = iso(now_utc())
        self.status["protocol"] = reachable[0]
        if came_online:
            log.info("the console is reachable by %s", reachable[0].upper())
        if came_online or now >= self.next_sync:
            self.sync(reachable)
        else:
            self._set_state("online")

    def sync(self, protocols: list[str]) -> None:
        started = time.monotonic()
        moment = now_utc()
        self._set_state("syncing")
        self._write_status()
        try:
            with DataLock(self.cfg.data_dir):
                with connect(self.cfg, protocols) as remote:
                    report = run_sync(self.cfg, self.store, remote)
                pruned = prune(self.store, self.cfg, now_utc())
        except Busy as exc:
            log.info("%s", exc)
            self.next_sync = time.monotonic() + self.cfg.poll_seconds
            self._set_state("online")
            return
        except RemoteError as exc:
            log.warning("backup stopped: %s", exc)
            self._record_error(str(exc))
            self.next_sync = time.monotonic() + RETRY_AFTER_ERROR
            self._set_state("online")
            return
        took = time.monotonic() - started
        new = report.new_versions
        fetched = sum(r.fetched for r in report.results)
        fetched_bytes = sum(r.fetched_bytes for r in report.results)
        log.info(
            "backup done in %.1fs by %s: %d save folder(s), %d new version(s), %d file(s) fetched (%s)%s",
            took, report.protocol.upper(), len(report.results), len(new), fetched, human_size(fetched_bytes),
            f", {len(pruned.removed)} old version(s) removed" if pruned.removed else "",
        )
        self.status["last_sync"] = {
            "at": iso(moment),
            "protocol": report.protocol,
            "seconds": round(took, 1),
            "save_folders": len(report.results),
            "new_versions": [f"{r.title} ({r.kind}) {r.label}" for r in new],
            "fetched_files": fetched,
            "fetched_bytes": fetched_bytes,
            "pruned_versions": len(pruned.removed),
        }
        self.status["last_error"] = None
        self.next_sync = time.monotonic() + self.cfg.resync_minutes * 60
        self._set_state("online")

    # ------------------------------------------------------------------ status.json

    def _set_state(self, state: str) -> None:
        self.status["state"] = state

    def _record_error(self, message: str) -> None:
        self.status["last_error"] = {"at": iso(now_utc()), "message": message}

    def _write_status(self) -> None:
        self.status["heartbeat"] = iso(now_utc())
        try:
            self.store.write_status(self.status)
        except OSError as exc:
            log.warning("can't write status.json: %s", exc)


def healthy(status: dict, now: datetime, poll_seconds: int) -> tuple[bool, str]:
    """For Docker's HEALTHCHECK: the loop is alive when its heartbeat is recent. A backup in
    progress may take a while (large saves over Wi-Fi), so it gets two hours."""
    beat = status.get("heartbeat")
    if not beat:
        return False, "no heartbeat yet"
    age = (now - datetime.fromisoformat(beat)).total_seconds()
    limit = 7200 if status.get("state") == "syncing" else max(3 * poll_seconds, 90)
    if age > limit:
        return False, f"last heartbeat {age:.0f}s ago (state {status.get('state')})"
    return True, f"ok, state {status.get('state')}, heartbeat {age:.0f}s ago"
