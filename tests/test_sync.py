"""Backing up from a stand-in console, over the Transfer screen and over FTP (with and without
MLSD). Each test runs once per way in."""

from __future__ import annotations

import io
import json
import zipfile

from conftest import DONOR, EMPTY, FOURTH, LFS, OOT, THIRD, USER, touch_later, write
from savekeeper.remote import connect
from savekeeper.store import MANIFEST_NAME
from savekeeper.sync import run_sync


def backup(cfg, store, **kwargs):
    with connect(cfg) as remote:
        return run_sync(cfg, store, remote, **kwargs)


def by_key(report):
    return {r.key: r for r in report.results}


def test_first_backup_finds_every_save_folder(cfg, store, server, console):
    report = backup(cfg, store)
    results = by_key(report)
    assert set(results) == {
        f"{OOT.lower()}/save",
        f"{LFS.lower()}/lfs-save",
        f"{THIRD.lower()}/saves",
        f"{FOURTH.lower()}/save",
        f"{EMPTY.lower()}/save",
        f"donor/{DONOR.lower()}",
    }
    assert results[f"{EMPTY.lower()}/save"].status == "empty"
    assert all(r.status == "new version" for k, r in results.items() if not k.startswith(EMPTY.lower()))
    assert server.writes() == []  # a backup never writes to the console


def test_titles_get_their_names(cfg, store, server):
    backup(cfg, store)
    names = store.titles()
    assert names[OOT.lower()] == "Example Adventure"
    assert names[LFS.lower()] == "Example Platformer"
    assert names[DONOR.lower()] == "Example Host Game"
    assert names[THIRD.lower()] == "Example Racer"
    assert names[FOURTH.lower()] == "Example Puzzle"
    dirs = {row.key: row.dir for row in store.sets()}
    assert dirs[f"{LFS.lower()}/lfs-save"] == f"Example Platformer [{LFS.lower()}]/lfs-save"
    assert dirs[f"donor/{DONOR.lower()}"] == f"Example Host Game [{DONOR.lower()}]/donor-saves"


def test_current_copy_and_stored_version(cfg, store, server, console):
    backup(cfg, store)
    row = store.set_row(f"{LFS.lower()}/lfs-save")
    current = store.current_path(row.dir)
    assert (current / USER / "0" / "progress.sav").read_bytes() == b"progress-1" * 50
    assert (current / USER / "caption.sav").read_bytes() == b"caption"
    assert not (current / USER / "0" / "progress.sav.ttpart").exists()  # a transfer's leftovers are skipped
    version = store.latest_version(row.key)
    files = store.version_files(version.id)
    assert set(files) == {f"{USER}/0/progress.sav", f"{USER}/caption.sav"}
    assert store.blob_bytes(files[f"{USER}/caption.sav"].sha256) == b"caption"
    buffer = io.BytesIO()
    store.write_zip(version, buffer, {"title": "Example Platformer"})
    with zipfile.ZipFile(buffer) as archive:
        names = set(archive.namelist())
        manifest = json.loads(archive.read(MANIFEST_NAME))
        assert archive.read(f"{USER}/0/progress.sav") == b"progress-1" * 50
    assert names == {f"{USER}/0/progress.sav", f"{USER}/caption.sav", MANIFEST_NAME}
    assert manifest["title"] == "Example Platformer"
    assert manifest["files"][f"{USER}/caption.sav"]["size"] == 7


def test_unchanged_console_makes_no_new_version(cfg, store, server):
    backup(cfg, store)
    counts = {row.key: len(store.versions(row.key)) for row in store.sets()}
    report = backup(cfg, store)
    assert {r.status for r in report.results} <= {"unchanged", "empty"}
    assert {row.key: len(store.versions(row.key)) for row in store.sets()} == counts


def test_unchanged_files_are_not_fetched_again_when_times_are_exact(cfg, store, server):
    backup(cfg, store)
    report = backup(cfg, store)
    fetched = sum(r.fetched for r in report.results)
    if server.kind == "ftp-list":
        assert fetched > 0  # without exact times small files are always fetched
    else:
        assert fetched == 0


def test_a_changed_save_makes_a_new_version(cfg, store, server, console):
    backup(cfg, store)
    save = console / "nx2-flow" / OOT / "save" / "save0.sav"
    save.write_bytes(b"oot-slot-1" * 100)  # same size: only the time (and the content) tell
    touch_later(save)
    report = by_key(backup(cfg, store))
    oot = report[f"{OOT.lower()}/save"]
    assert oot.status == "new version"
    assert all(r.status in ("unchanged", "empty") for k, r in report.items() if k != oot.key)
    versions = store.versions(oot.key)
    assert len(versions) == 2
    newer, older = (store.version_files(v.id) for v in versions)
    assert newer["options.cfg"] == older["options.cfg"]  # unchanged: the same stored file
    assert newer["save0.sav"] != older["save0.sav"]
    assert store.blob_bytes(older["save0.sav"].sha256) == b"oot-slot-0" * 100
    current = store.current_path(store.set_row(oot.key).dir)
    assert (current / "save0.sav").read_bytes() == b"oot-slot-1" * 100


def test_a_deleted_file_leaves_the_current_copy(cfg, store, server, console):
    backup(cfg, store)
    (console / "nx2-flow" / OOT / "save" / "options.cfg").unlink()
    report = by_key(backup(cfg, store))
    assert report[f"{OOT.lower()}/save"].status == "new version"
    current = store.current_path(store.set_row(f"{OOT.lower()}/save").dir)
    assert not (current / "options.cfg").exists()
    assert (current / "save0.sav").exists()


def test_a_save_folder_that_appears_later(cfg, store, server, console):
    backup(cfg, store)
    write(console / "nx2-flow" / LFS / "lfs-save-2" / "slot.sav", b"second slot")
    report = by_key(backup(cfg, store))
    assert report[f"{LFS.lower()}/lfs-save-2"].status == "new version"


def test_extra_paths_and_no_donor_saves(cfg, store, server, console):
    write(console / "switch" / "JKSV" / "Game" / "backup.zip", b"zip")
    cfg.extra_paths = ["/switch/JKSV"]
    cfg.include_donor_saves = False
    results = by_key(backup(cfg, store))
    assert results["extra/switch-JKSV"].status == "new version"
    assert not any(k.startswith("donor/") for k in results)
    assert store.set_row("extra/switch-JKSV").dir == "_extra/switch-JKSV"


def test_force_fetches_everything(cfg, store, server):
    first = backup(cfg, store)
    again = backup(cfg, store, force_fetch=True)
    assert sum(r.fetched for r in again.results) == sum(r.fetched for r in first.results)
    assert {r.status for r in again.results} <= {"unchanged", "empty"}


def test_a_name_from_a_file_gives_way_to_the_games_own(cfg, store, server, console):
    from datetime import timedelta

    from savekeeper.discover import resolve_titles
    from savekeeper.store import now_utc

    backup(cfg, store)
    assert store.titles()[THIRD.lower()] == "Example Racer"
    write(console / "nx2-flow" / "games" / "racer" / "info.txt", f"title_id={THIRD}\ntitle=Example Racer: Turbo\n")
    with connect(cfg) as remote:
        resolve_titles(remote, store, {THIRD.lower()}, now_utc() + timedelta(hours=25))
    assert store.titles()[THIRD.lower()] == "Example Racer: Turbo"
    assert store.title_source(THIRD.lower()) == "control data"
    backup(cfg, store)
    assert store.set_row(f"{THIRD.lower()}/saves").dir == f"Example Racer- Turbo [{THIRD.lower()}]/saves"
    assert (cfg.data_dir / "current" / f"Example Racer- Turbo [{THIRD.lower()}]" / "saves" / "slot1.bin").is_file()
