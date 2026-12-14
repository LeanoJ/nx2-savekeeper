"""The service: watch for the console and back it up whenever it can be reached.

Every POLL_SECONDS it knocks on the console (FTP first, then the Transfer screen). When the
console appears, it backs everything up at once; while it stays reachable, again every
RESYNC_MINUTES. Old versions are pruned after each backup. Only explicitly enabled console links
can write automatically over TTX. The web interface runs beside it (WEB_PORT)."""

from __future__ import annotations

import logging
import signal
import threading
import time
from datetime import datetime, timedelta

from savekeeper import __version__
from savekeeper.backup import backup
from savekeeper.config import Config
from savekeeper.lock import Busy
from savekeeper.messages import language, say
from savekeeper.notify import Notifier
from savekeeper.remote import RemoteError, probe
from savekeeper.store import Store, iso, now_utc, parse_iso

log = logging.getLogger(__name__)

RETRY_AFTER_ERROR = 120  # seconds


class Daemon:
    def __init__(self, cfg: Config, store: Store):
        self.cfg = cfg
        self.store = store
        self.notifier = Notifier(cfg)
        self.stopping = threading.Event()
        self.wake = threading.Event()  # set by the web interface to look for the console at once
        self.online = False
        self.next_sync = 0.0  # time.monotonic() at which a sync is due while online
        self.web = None
        self.status: dict = {
            "service": "nx2-savekeeper",
            "version": __version__,
            "host": cfg.host,
            "state": "starting",
            "poll_seconds": cfg.poll_seconds,
            "protocol": None,
            "last_seen_online": None,
            "last_sync": None,
            "last_error": None,
            "stale_notified_run": None,
        }
        previous = store.read_status()
        for key in ("last_seen_online", "last_sync", "last_error", "stale_notified_run"):
            self.status[key] = previous.get(key)

    # ------------------------------------------------------------------ loop

    def stop(self) -> None:
        """End the loop now: Docker kills a container that is still running 10 seconds after asking."""
        self.stopping.set()
        self.wake.set()

    def run(self) -> None:
        if threading.current_thread() is threading.main_thread():
            for name in ("SIGTERM", "SIGINT"):
                if hasattr(signal, name):
                    signal.signal(getattr(signal, name), lambda *_: self.stop())
        cfg = self.cfg
        log.info(
            "nx2-savekeeper %s watching %s (FTP port %d, Transfer port %d, protocol %s); data in %s",
            __version__, cfg.host, cfg.ftp_port, cfg.ttx_port, cfg.protocol, cfg.data_dir,
        )
        log.info(
            "checking every %ds; while reachable, a backup every %d min; keeping %s",
            cfg.poll_seconds, cfg.resync_minutes, cfg.retention_summary(),
        )
        if self.notifier.configured:
            log.info("notifications: %s to %d target(s)", ", ".join(cfg.notify_on), len(self.notifier.targets))
        if cfg.web_port:
            from savekeeper.web.server import start_web

            self.web = start_web(cfg, daemon=self)
        self._set_state("waiting")
        while not self.stopping.is_set():
            try:
                self.tick()
                self.check_stale()
            except Exception:  # keep the service alive; the next tick tries again
                log.exception("unexpected error")
                self._record_error("unexpected error, see the log")
            self._write_status()
            self.wake.wait(cfg.poll_seconds)
            self.wake.clear()
        if self.web is not None:
            self.web.shutdown()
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

    def sync(self, protocols: list[str], trigger: str = "auto") -> None:
        moment = now_utc()
        self._set_state("syncing")
        self._write_status()
        try:
            outcome = backup(self.cfg, self.store, trigger=trigger, protocols=protocols, notifier=self.notifier)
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
        self.status["last_sync"] = {
            "at": iso(moment),
            "protocol": outcome.report.protocol,
            "seconds": round(outcome.seconds, 1),
            "save_folders": len(outcome.report.results),
            "new_versions": [f"{r.title} ({r.kind}) {r.label}" for r in outcome.report.new_versions],
            "fetched_files": outcome.fetched,
            "fetched_bytes": outcome.fetched_bytes,
            "pruned_versions": len(outcome.pruned.removed),
            "warnings": len(outcome.warnings),
        }
        self.status["last_error"] = None
        self.next_sync = time.monotonic() + self.cfg.resync_minutes * 60
        self._set_state("online")

    def check_stale(self) -> None:
        """Tell once when no backup has succeeded for NOTIFY_STALE_DAYS."""
        days = self.cfg.notify_stale_days
        if not days:
            return
        last = self.store.last_good_run()
        if last is None or self.status.get("stale_notified_run") == last["id"]:
            return
        age = now_utc() - parse_iso(last["finished"])
        if age < timedelta(days=days):
            return
        lang = language(self.store)
        message = say(lang, "stale", days=age.days)
        self.store.add_event("stale", message)
        self.notifier.send("stale", say(lang, "stale_title"), message)
        self.status["stale_notified_run"] = last["id"]

    # ------------------------------------------------------------------ status.json

    def _set_state(self, state: str) -> None:
        self.status["state"] = state

    def _record_error(self, message: str) -> None:
        self.status["last_error"] = {"at": iso(now_utc()), "message": message}

    def _write_status(self) -> None:
        self.status["heartbeat"] = iso(now_utc())
        self.status["next_sync_in"] = max(0, round(self.next_sync - time.monotonic())) if self.online else None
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
