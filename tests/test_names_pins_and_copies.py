"""Names given by hand, hidden games, pinned versions with notes, zip copies of many saves, the
title database, the German messages and bringing an older database up to date."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import time
import urllib.error
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

from conftest import DONOR, EMPTY, LFS, OOT, THIRD, USER, free_port, make_config, start_server, write
from savekeeper.backup import backup
from savekeeper.config import Config, ConfigError
from savekeeper.export import PREFIX, bundle_name, periodic_export, write_bundle
from savekeeper.messages import TEXT, language, say
from savekeeper.retention import prune, why_kept
from savekeeper.store import MANIFEST_NAME, SaveSet, Store
from savekeeper.titledb import TitleDbError, build_index, iter_entries, lookup, lookup_after_backup
from savekeeper.web.server import start_web
from test_features import call, wait
from test_units import add

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)  # for the retention tests


# ---------------------------------------------------------------------- pinned versions


def test_pinned_versions_are_kept_whatever_the_tiers_say(tmp_path):
    cfg = Config(keep_all_days=1, keep_daily_days=0, keep_weekly_weeks=0, keep_monthly_months=0, keep_min_versions=1)
    with Store(tmp_path) as store:
        store.register(SaveSet("k", "0100aaaa0000b000", "save", "/nx2-flow/x/save"), NOW)
        old = add(store, "k", NOW - timedelta(days=300), "old")
        add(store, "k", NOW - timedelta(days=200), "older-but-not-pinned")
        add(store, "k", NOW - timedelta(hours=1), "new")
        store.update_version(old.id, pinned=True, note="  before the last boss ")
        kept = store.version(old.id)
        assert kept.pinned and kept.note == "  before the last boss "  # the web interface tidies it
        assert why_kept(store.versions("k"), cfg, NOW)[old.id] == "pinned"
        prune(store, cfg, NOW)
        assert [v.label for v in store.versions("k")] == ["new", "old"]
        store.update_version(old.id, pinned=False)
        prune(store, cfg, NOW)
        assert [v.label for v in store.versions("k")] == ["new"]


# ---------------------------------------------------------------------- an older database


def test_an_older_database_is_brought_up_to_date(tmp_path):
    with Store(tmp_path) as store:
        store.register(SaveSet("k", "0100aaaa0000b000", "save", "/nx2-flow/x/save"), NOW)
        add(store, "k", NOW, "v1")
    # as 0.2 left it: no pins, no notes, no names given by hand
    db = sqlite3.connect(tmp_path / "savekeeper.db")
    db.execute("ALTER TABLE versions DROP COLUMN pinned")
    db.execute("ALTER TABLE versions DROP COLUMN note")
    db.execute("DROP TABLE title_settings")
    db.commit()
    db.close()
    with Store(tmp_path) as store:
        version = store.versions("k")[0]
        assert version.label == "v1" and not version.pinned and version.note == ""
        store.update_version(version.id, pinned=True, note="kept")
        store.set_custom_name("0100aaaa0000b000", "Mine")
        assert store.title_name("0100aaaa0000b000") == "Mine"
    with Store(tmp_path) as store:  # and once more, now that it is up to date
        assert store.versions("k")[0].pinned


# ---------------------------------------------------------------------- names and hidden games


def test_a_name_given_by_hand_wins_and_names_the_folder(cfg, store, server, console):
    backup(cfg, store)
    tid = OOT.lower()
    assert store.title_name(tid) == "Example Adventure"
    store.set_custom_name(tid, "My Adventure")
    assert store.title_name(tid) == "My Adventure" and store.found_name(tid) == "Example Adventure"
    assert store.titles()[tid] == "My Adventure"
    backup(cfg, store)  # the found name doesn't overwrite it, and the folder moves
    assert store.set_row(f"{tid}/save").dir == f"My Adventure [{tid}]/save"
    assert (store.current_root / f"My Adventure [{tid}]" / "save" / "save0.sav").exists()
    store.set_custom_name(tid, None)
    assert store.title_name(tid) == "Example Adventure"
    store.set_hidden(tid, True)
    assert store.title_settings()[tid] == {"name": None, "hidden": True}


# ---------------------------------------------------------------------- zip copies


def test_one_zip_holds_the_newest_version_of_each_folder(cfg, store, server, console):
    backup(cfg, store)
    rows = [store.set_row(f"{OOT.lower()}/save"), store.set_row(f"{LFS.lower()}/lfs-save")]
    store.update_version(store.latest_version(rows[0].key).id, note="before the boss")
    buffer = io.BytesIO()
    assert write_bundle(store, rows, buffer) == 2
    with zipfile.ZipFile(buffer) as archive:
        names = set(archive.namelist())
        assert f"{rows[0].dir}/save0.sav" in names and f"{rows[1].dir}/{USER}/caption.sav" in names
        assert archive.read(f"{rows[0].dir}/save0.sav") == b"oot-slot-0" * 100
        manifest = json.loads(archive.read(MANIFEST_NAME))
    first = manifest["folders"][0]
    assert first["title"] == "Example Adventure" and first["title_id"] == OOT.lower() and first["note"] == "before the boss"
    assert first["console_path"] == f"/nx2-flow/{OOT}/save" and set(first["files"]) == {"save0.sav", "options.cfg"}
    assert "note" not in manifest["folders"][1]


def age(path, days):
    """Make a file look as if it was written some days ago."""
    then = time.time() - days * 86400
    os.utime(path, (then, then))


def test_zip_copies_into_export_dir(cfg, store, server, console, tmp_path, caplog):
    cfg.export_dir = str(tmp_path / "missing")
    backup(cfg, store)
    assert periodic_export(cfg, store) is None and "doesn't exist" in caplog.text
    folder = tmp_path / "exports"
    folder.mkdir()
    cfg.export_dir, cfg.export_keep, cfg.export_every_hours = str(folder), 2, 24
    then = datetime.now(timezone.utc) - timedelta(days=3)
    first = periodic_export(cfg, store, then)
    assert first is not None and first.name == bundle_name(then) and first.name.startswith(PREFIX)
    with zipfile.ZipFile(first) as archive:
        folders = json.loads(archive.read(MANIFEST_NAME))["folders"]
    assert len(folders) == len([r for r in store.sets() if store.latest_version(r.key)])
    now = datetime.now(timezone.utc)
    assert periodic_export(cfg, store, now + timedelta(hours=1)) is None  # too soon
    assert periodic_export(cfg, store, now + timedelta(days=2)) is None  # nothing new since
    age(first, 3)
    cfg.export_keep = 1
    write(console / "nx2-flow" / OOT / "save" / "save0.sav", b"new progress")
    backup(cfg, store)  # makes the next copy itself, and keeps only the newest
    made = list(folder.glob(f"{PREFIX}*.zip"))
    assert len(made) == 1 and made[0].name != first.name and not list(folder.glob("*.part"))


def test_zip_copy_failures_are_reported_once(cfg, store, server, console, tmp_path, monkeypatch):
    folder = tmp_path / "exports"
    folder.mkdir()
    cfg.export_dir = str(folder)
    monkeypatch.setattr("savekeeper.backup._export_failing", False)

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("savekeeper.backup.periodic_export", broken)
    backup(cfg, store)
    backup(cfg, store)
    failures = [e for e in store.events() if e.kind == "error" and "disk full" in e.message]
    assert len(failures) == 1


def test_config_for_zip_copies_and_the_title_database():
    cfg = Config.from_env({"SWITCH_HOST": "h", "EXPORT_DIR": "/export", "EXPORT_KEEP": "5", "EXPORT_EVERY_HOURS": "6"})
    cfg.validate()
    assert (cfg.export_dir, cfg.export_keep, cfg.export_every_hours) == ("/export", 5, 6)
    assert cfg.title_db_url.startswith("https://")
    for bad in ({"EXPORT_DIR": "export"}, {"TITLE_DB_URL": "ftp://x/db.json"}):
        with pytest.raises(ConfigError):
            Config.from_env({"SWITCH_HOST": "h", **bad}).validate()


# ---------------------------------------------------------------------- the title database


def test_reading_the_title_database_piece_by_piece():
    entries = {
        "70010000000001": {"id": THIRD, "name": "Example  Racer\nDeluxe", "iconUrl": "https://img.example/racer.jpg"},
        "70010000000002": {"id": "not a title id", "name": "x"},
        "70010000000003": {"id": EMPTY, "name": "Example Empty", "iconUrl": "file:///etc/passwd"},
        "70010000000004": {"id": OOT, "name": None},
        "70010000000005": {"id": 12, "name": "number"},
    }
    text = json.dumps(entries, indent=1) + "\n"
    assert [key for key, _ in iter_entries(io.StringIO(text), chunk_size=7)] == list(entries)
    index = build_index(io.StringIO(text))
    assert index == {THIRD.lower(): ["Example Racer Deluxe", "https://img.example/racer.jpg"], EMPTY.lower(): ["Example Empty", None]}
    assert build_index(io.StringIO(json.dumps({OOT: "Plain Name"}))) == {OOT.lower(): ["Plain Name", None]}
    assert build_index(io.StringIO(json.dumps([{"titleId": LFS, "title": "Listed"}, 3, "x"]))) == {LFS.lower(): ["Listed", None]}
    for broken in ("", "42", '{"a": ', '{"a" 1}', "[1, 2"):
        with pytest.raises(TitleDbError):
            list(iter_entries(io.StringIO(broken), chunk_size=3))


def test_unknown_games_are_looked_up(cfg, store, server, console, tmp_path):
    database = tmp_path / "titledb.json"
    icon = tmp_path / "icon.png"
    icon.write_bytes(b"\x89PNG icon")
    database.write_text(
        json.dumps(
            {
                "1": {"id": EMPTY, "name": "Example Empty Game", "iconUrl": None},
                "2": {"id": THIRD, "name": "Example Racer: Turbo", "iconUrl": None},
                "3": {"id": OOT, "name": "Another Name", "iconUrl": None},
                "4": {"id": DONOR, "name": "Database Host Name", "iconUrl": None},
            }
        )
    )
    cfg.title_db_url = database.as_uri()
    backup(cfg, store)
    assert store.found_name(EMPTY.lower()) is None and store.title_name(THIRD.lower()) == "Example Racer"
    lookup_after_backup(cfg, store)  # off until it is turned on
    assert store.found_name(EMPTY.lower()) is None
    result = lookup(cfg, store)
    assert result["named"] == 3 and result["known"] == 4
    assert store.title_name(EMPTY.lower()) == "Example Empty Game"
    assert store.title_name(THIRD.lower()) == "Example Racer: Turbo"  # better than a file's name
    assert store.title_name(DONOR.lower()) == "Example Host Game"  # nx2-flow's own name wins
    assert store.title_name(OOT.lower()) == "Another Name"  # better than log.txt's file name
    assert store.title_source(EMPTY.lower()) == "title database"
    backup(cfg, store)  # a file's name found again doesn't replace the database's
    assert store.title_name(THIRD.lower()) == "Example Racer: Turbo"
    store.set_custom_name(THIRD.lower(), "Mine")
    assert lookup(cfg, store)["named"] == 0 and store.title_name(THIRD.lower()) == "Mine"
    assert (store.root / "titledb" / "index.json").exists()
    # an address that can't be fetched: the index kept is used
    cfg.title_db_url = (tmp_path / "gone.json").as_uri()
    store.set_title(EMPTY.lower(), "Example Empty", "file name")
    assert lookup(cfg, store)["named"] == 1


def test_the_lookup_after_a_backup_records_how_it_went(cfg, store, server, tmp_path):
    cfg.title_db_url = (tmp_path / "missing.json").as_uri()
    store.set_prefs({"title_lookup": True})
    backup(cfg, store)
    state = store.prefs()["state.title_lookup"]
    assert state["error"] and "couldn't fetch" in state["error"]


# ---------------------------------------------------------------------- German


def test_messages_in_german(cfg, store, server, console):
    assert set(TEXT["en"]) == set(TEXT["de"])
    assert language(store) == "en"
    store.set_prefs({"language": "de"})
    assert language(store) == "de"
    assert say("de", "stale", days=3).startswith("Seit 3 Tagen kein Backup")
    assert say("xx", "test") == TEXT["en"]["test"]
    backup(cfg, store)
    write(console / "nx2-flow" / OOT / "lfs-save" / USER / "save0.sav", b"fresh")
    outcome = backup(cfg, store)
    assert "speichert jetzt in" in outcome.warnings[0].message


# ---------------------------------------------------------------------- the web interface


@pytest.fixture
def web(console, tmp_path):
    ftp = start_server("ftp-mlsd", console)
    cfg = make_config(ftp, tmp_path / "data")
    cfg.web_port = free_port()
    with Store(cfg.data_dir) as store:
        backup(cfg, store)
    server = start_web(cfg, host="127.0.0.1")
    yield cfg, f"http://127.0.0.1:{cfg.web_port}"
    server.shutdown()
    server.server_close()
    ftp.stop()


def games(base):
    return {g["title_id"]: g for g in call(f"{base}/api/games")["games"]}


def test_web_rename_and_hide(web):
    cfg, base = web
    tid = OOT.lower()
    assert call(f"{base}/api/titles/{tid}", "POST", {"name": "  My   Adventure "}) == {"ok": True}
    game = games(base)[tid]
    assert game["name"] == "My Adventure" and game["found_name"] == "Example Adventure" and game["custom_name"]
    call(f"{base}/api/titles/{tid}", "POST", {"name": ""})
    game = games(base)[tid]
    assert game["name"] == "Example Adventure" and not game["custom_name"] and not game["hidden"]
    call(f"{base}/api/titles/{tid}", "POST", {"hidden": True})
    assert games(base)[tid]["hidden"]
    for bad in ({"name": 5}, {"name": "x" * 121}, {"hidden": "yes"}, ["not an object"]):
        with pytest.raises(urllib.error.HTTPError) as error:
            call(f"{base}/api/titles/{tid}", "POST", json.dumps(bad).encode(), {"Content-Type": "application/json"})
        assert error.value.code == 400
    with pytest.raises(urllib.error.HTTPError) as error:
        call(f"{base}/api/titles/0100123412341000", "POST", {"hidden": True})
    assert error.value.code == 404


def test_web_pin_and_note(web):
    cfg, base = web
    version = call(f"{base}/api/versions?set={OOT.lower()}/save")["versions"][0]
    assert not version["pinned"] and version["note"] == ""
    changed = call(f"{base}/api/versions/{version['id']}", "POST", {"pinned": True, "note": " before\nthe boss "})
    assert changed["pinned"] and changed["note"] == "before the boss"
    version = call(f"{base}/api/versions?set={OOT.lower()}/save")["versions"][0]
    assert version["keep"] == "pinned" and version["note"] == "before the boss"
    assert games(base)[OOT.lower()]["pinned"] == 1
    for bad in ({"pinned": 1}, {"note": "x" * 201}, {"note": 3}):
        with pytest.raises(urllib.error.HTTPError) as error:
            call(f"{base}/api/versions/{version['id']}", "POST", bad)
        assert error.value.code == 400
    with pytest.raises(urllib.error.HTTPError) as error:
        call(f"{base}/api/versions/999999", "POST", {"pinned": True})
    assert error.value.code == 404


def test_web_download_of_chosen_saves(web):
    cfg, base = web
    raw = call(f"{base}/api/export?set={OOT.lower()}/save&set={LFS.lower()}/lfs-save")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        manifest = json.loads(archive.read(MANIFEST_NAME))
    assert {f["title_id"] for f in manifest["folders"]} == {OOT.lower(), LFS.lower()}
    everything = call(f"{base}/api/export")
    with zipfile.ZipFile(io.BytesIO(everything)) as archive:
        assert len(json.loads(archive.read(MANIFEST_NAME))["folders"]) > 2
    with pytest.raises(urllib.error.HTTPError) as error:
        call(f"{base}/api/export?set=no/such")
    assert error.value.code == 404


def test_web_title_lookup_and_status(web, tmp_path):
    cfg, base = web
    database = tmp_path / "db.json"
    database.write_text(json.dumps({EMPTY: "Example Empty Game"}))
    cfg.title_db_url = database.as_uri()
    job = wait(base, call(f"{base}/api/titles/lookup", "POST", {}))
    assert job["state"] == "done" and job["result"]["named"] == 1
    assert games(base)[EMPTY.lower()]["name"] == "Example Empty Game"
    status = call(f"{base}/api/status")
    assert status["title_lookup"]["named"] == 1 and status["export"]["dir"] == ""
    assert status["retention"]["keep_min_versions"] == cfg.keep_min_versions
    cfg.title_db_url = (tmp_path / "gone.json").as_uri()
    (cfg.data_dir / "titledb" / "index.json").unlink()
    job = wait(base, call(f"{base}/api/titles/lookup", "POST", {}))
    assert job["state"] == "failed" and "title database" in job["error"]
    assert call(f"{base}/api/status")["title_lookup"]["error"]


def test_web_app_files(web):
    cfg, base = web
    assert b"STRINGS" in call(f"{base}/strings.js")
    manifest = json.loads(call(f"{base}/manifest.webmanifest"))
    assert manifest["start_url"] == "/" and {i["src"] for i in manifest["icons"]} == {"/icon-192.png", "/icon-512.png"}
    for icon in ("/icon-192.png", "/icon-512.png", "/apple-touch-icon.png"):
        assert call(base + icon).startswith(b"\x89PNG")
