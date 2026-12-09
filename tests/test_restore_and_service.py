"""Restoring, the service loop and the command line, against a stand-in console."""

from __future__ import annotations

import json
import threading
import time

import pytest

from conftest import LFS, OOT, USER, make_config, start_server, touch_later
from savekeeper.cli import main
from savekeeper.daemon import Daemon
from savekeeper.remote import connect, probe
from savekeeper.restore import export_version, find_one_set, pick_version, restore
from savekeeper.sync import run_sync


def backup(cfg, store):
    with connect(cfg) as remote:
        return run_sync(cfg, store, remote)


@pytest.fixture
def two_versions(cfg, store, console):
    """OoT backed up twice: version 2 (older) has slot 0, version 1 (newest) has slot 1."""
    backup(cfg, store)
    save = console / "nx2-flow" / OOT / "save" / "save0.sav"
    save.write_bytes(b"oot-slot-1" * 100)
    touch_later(save)
    backup(cfg, store)
    return find_one_set(store, "adventure")


def test_restore_dry_run_writes_nothing(cfg, store, server, console, two_versions):
    row = two_versions
    older = pick_version(store.versions(row.key), "2")
    before = len(server.writes())
    with connect(cfg) as remote:
        plan = restore(cfg, store, remote, row, older, apply=False)
    assert plan.write == ["save0.sav"] and plan.same == ["options.cfg"] and not plan.done
    assert len(server.writes()) == before
    assert (console / "nx2-flow" / OOT / "save" / "save0.sav").read_bytes() == b"oot-slot-1" * 100


@pytest.mark.parametrize("extra", ["keep", "rename", "delete"])
def test_restore_writes_the_old_version_back(cfg, store, server, console, two_versions, extra):
    row = two_versions
    folder = console / "nx2-flow" / OOT / "save"
    (folder / "new.tmp").write_bytes(b"made after")
    older = pick_version(store.versions(row.key), "2")
    with connect(cfg) as remote:
        plan = restore(cfg, store, remote, row, older, extra=extra, apply=True)
    assert plan.done
    assert (folder / "save0.sav").read_bytes() == b"oot-slot-0" * 100
    assert plan.extra == ["new.tmp"]
    assert (folder / "new.tmp").exists() == (extra == "keep")
    assert (folder / f"new.tmp.savekeeper-{older.label}").exists() == (extra == "rename")
    # what was on the console just before is kept as a version of its own, then the restored state
    reasons = [v.reason for v in store.versions(row.key)]
    assert reasons[1] == "pre-restore" and reasons[0] == f"restored {older.label}"


def test_restore_into_a_missing_folder(cfg, store, server, console):
    backup(cfg, store)
    row = find_one_set(store, "platformer")
    target = console / "nx2-flow" / LFS / "lfs-save"
    for path in sorted(target.rglob("*"), reverse=True):
        path.unlink() if path.is_file() else path.rmdir()
    target.rmdir()
    with connect(cfg) as remote:
        plan = restore(cfg, store, remote, row, store.latest_version(row.key), apply=True)
    assert sorted(plan.write) == [f"{USER}/0/progress.sav", f"{USER}/caption.sav"]
    assert (target / USER / "0" / "progress.sav").read_bytes() == b"progress-1" * 50


def test_export(cfg, store, server, tmp_path, two_versions):
    row = two_versions
    out = tmp_path / "out"
    written = export_version(store, pick_version(store.versions(row.key), "2"), out)
    assert sorted(p.name for p in written) == ["options.cfg", "save0.sav"]
    assert (out / "save0.sav").read_bytes() == b"oot-slot-0" * 100


# ---------------------------------------------------------------------- the service


def test_service_backs_up_when_the_console_appears(cfg, store, server):
    daemon = Daemon(cfg, store)
    daemon.tick()
    assert daemon.online and daemon.status["state"] == "online"
    assert daemon.status["last_sync"]["new_versions"]
    assert daemon.status["last_sync"]["protocol"] == server.protocol
    syncs_before = daemon.status["last_sync"]["at"]
    daemon.tick()  # still reachable, resync not due yet: nothing happens
    assert daemon.status["last_sync"]["at"] == syncs_before


def test_service_waits_while_the_console_is_away(cfg, store, server):
    server.stop()
    daemon = Daemon(cfg, store)
    daemon.tick()
    assert not daemon.online and daemon.status["state"] == "waiting"
    assert daemon.status["last_sync"] is None


def test_service_stops_without_waiting_for_the_next_check(cfg, store, server):
    cfg.poll_seconds = 300
    cfg.web_port = 0
    daemon = Daemon(cfg, store)
    thread = threading.Thread(target=daemon.run)
    thread.start()
    deadline = time.monotonic() + 20
    while daemon.status["state"] != "online" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert daemon.status["state"] == "online"  # backed up, now waiting 300 s for the next check
    started = time.monotonic()
    daemon.stop()
    thread.join(5)
    assert not thread.is_alive()
    assert time.monotonic() - started < 5
    assert store.read_status()["state"] == "stopped"


def test_auto_prefers_ftp_and_falls_back_to_the_transfer_screen(console, tmp_path):
    ttx = start_server("ttx", console)
    try:
        cfg = make_config(ttx, tmp_path / "data")
        cfg.protocol = "auto"
        assert probe(cfg) == ["ttx"]  # FTP is closed
        ftp = start_server("ftp-mlsd", console)
        try:
            cfg.ftp_port = ftp.port
            assert probe(cfg) == ["ftp"]
            assert ttx.ops == [("PING", "")]  # the Transfer screen wasn't knocked on again
            assert probe(cfg, first_only=False) == ["ftp", "ttx"]
        finally:
            ftp.stop()
    finally:
        ttx.stop()


# ---------------------------------------------------------------------- the command line


@pytest.fixture
def env(monkeypatch, cfg):
    monkeypatch.setenv("SWITCH_HOST", cfg.host)
    monkeypatch.setenv("FTP_PORT", str(cfg.ftp_port))
    monkeypatch.setenv("TTX_PORT", str(cfg.ttx_port))
    monkeypatch.setenv("PROTOCOL", cfg.protocol)
    monkeypatch.setenv("DATA_DIR", str(cfg.data_dir))
    return cfg


def test_cli(env, server, console, capsys, tmp_path):
    assert main(["sync"]) == 0
    out = capsys.readouterr().out
    assert "new version" in out and "Example Adventure" in out
    assert main(["list"]) == 0
    assert "Example Platformer" in capsys.readouterr().out
    assert main(["versions", "adventure"]) == 0
    assert "  1  " in capsys.readouterr().out
    assert main(["restore", "adventure"]) == 0  # no --yes: nothing written
    assert "Nothing was written" in capsys.readouterr().out
    assert server.writes() == []
    assert main(["export", "platformer", "--out", str(tmp_path / "x")]) == 0
    assert (tmp_path / "x" / USER / "caption.sav").exists()
    assert main(["prune", "--dry-run"]) == 0
    assert main(["restore", "example"]) == 2  # matches several games
    assert main(["probe"]) == 0


def test_cli_status_and_health(env, server, store, capsys):
    assert main(["health"]) == 1
    daemon = Daemon(env, store)
    daemon.tick()
    daemon._write_status()
    assert main(["health"]) == 0
    capsys.readouterr()
    assert main(["status"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "online"
