"""Warnings, pictures, copying between save folders, the web interface and the newer commands,
against a stand-in console."""

from __future__ import annotations

import base64
import io
import json
import time
import urllib.error
import urllib.request
import zipfile

import pytest

from conftest import DONOR, FOURTH, LFS, OOT, THIRD, USER, free_port, make_config, start_server, touch_later, write
from savekeeper.artwork import fetch_artwork
from savekeeper.backup import backup
from savekeeper.cli import main
from savekeeper.remote import connect
from savekeeper.restore import RestoreError, copy, find_one_set
from savekeeper.store import Store
from savekeeper.web.server import start_web

# ---------------------------------------------------------------------- warnings


def test_no_warnings_on_the_very_first_backup(cfg, store, server):
    outcome = backup(cfg, store)
    assert outcome.warnings == [] and outcome.report.new_versions


def test_warns_when_a_game_starts_saving_in_another_folder(cfg, store, server, console):
    backup(cfg, store)
    write(console / "nx2-flow" / OOT / "lfs-save" / USER / "save0.sav", b"fresh")
    outcome = backup(cfg, store)
    assert [w.kind for w in outcome.warnings] == ["new-folder"]
    warning = outcome.warnings[0]
    assert warning.data["from_kind"] == "save" and warning.data["to_kind"] == "lfs-save"
    assert warning.data["from_version_id"] == store.latest_version(f"{OOT.lower()}/save").id
    assert "Example Adventure" in warning.message
    events = store.events(open_only=True, kinds=("new-folder",))
    assert len(events) == 1 and events[0].title_id == OOT.lower()
    assert backup(cfg, store).warnings == []  # said once


def test_warns_when_a_save_shrinks(cfg, store, server, console):
    data = console / "nx2-flow" / FOURTH / "save" / "data.bin"
    data.write_bytes(b"p" * 200_000)
    backup(cfg, store)
    data.write_bytes(b"p" * 1_000)
    touch_later(data)
    outcome = backup(cfg, store)
    assert [w.kind for w in outcome.warnings] == ["shrunk"]
    assert outcome.warnings[0].set_key == f"{FOURTH.lower()}/save"


# ---------------------------------------------------------------------- pictures


def test_covers_and_icons_are_fetched(cfg, store, server, console):
    flow = console / "nx2-flow"
    write(flow / "covers" / f"{OOT}.jpg", b"\xff\xd8 oot cover")
    write(flow / "covers" / "ids.txt", f"{THIRD}=RACR\n")
    write(flow / "covers" / "RACR.png", b"\x89PNG racer")
    write(flow / "cache" / f"{LFS}.jpg", b"\xff\xd8 lfs icon")
    write(flow / "cache" / "0100123412341000.jpg", b"\xff\xd8 a game without saves")
    backup(cfg, store)
    assert store.artwork(OOT.lower()).parent.name == "cover"
    assert store.artwork(THIRD.lower()).read_bytes() == b"\x89PNG racer"
    assert store.artwork(LFS.lower()).parent.name == "icon"
    assert store.artwork("0100123412341000") is None
    with connect(cfg) as remote:
        assert fetch_artwork(remote, store, {OOT.lower(), THIRD.lower(), LFS.lower()}) == 0  # nothing new
    store.set_artwork("custom", OOT.lower(), b"mine", ".png")
    assert store.artwork(OOT.lower()).parent.name == "custom"


# ---------------------------------------------------------------------- copying between save folders


def test_copy_the_loaders_save_into_layeredfs(cfg, store, server, console):
    backup(cfg, store)
    row = find_one_set(store, "adventure")
    version = store.latest_version(row.key)
    with connect(cfg) as remote:
        preview = copy(cfg, store, remote, row, version, "lfs-save")
    assert sorted(preview.write) == [f"{USER}/options.cfg", f"{USER}/save0.sav"] and not preview.done
    assert server.writes() == []
    with connect(cfg) as remote:
        plan = copy(cfg, store, remote, row, version, "lfs-save", apply=True)
    assert plan.done
    target = console / "nx2-flow" / OOT / "lfs-save" / USER
    assert (target / "save0.sav").read_bytes() == b"oot-slot-0" * 100
    copied = store.versions(f"{OOT.lower()}/lfs-save")
    assert [v.reason for v in copied] == [f"copied from save {version.label}"]
    # and back again: the files are already there, so nothing needs writing
    lfs_row = store.set_row(f"{OOT.lower()}/lfs-save")
    with connect(cfg) as remote:
        back = copy(cfg, store, remote, lfs_row, copied[0], "save")
    assert back.write == [] and sorted(back.same) == ["options.cfg", "save0.sav"]


def test_copy_refuses_odd_targets(cfg, store, server):
    backup(cfg, store)
    row = find_one_set(store, "adventure")
    version = store.latest_version(row.key)
    with connect(cfg) as remote:
        with pytest.raises(RestoreError):
            copy(cfg, store, remote, row, version, "save")  # itself
        with pytest.raises(RestoreError):
            copy(cfg, store, remote, row, version, "../../somewhere")


# ---------------------------------------------------------------------- the web interface


@pytest.fixture
def web(console, tmp_path):
    ftp = start_server("ftp-mlsd", console)
    cfg = make_config(ftp, tmp_path / "data")
    cfg.web_port = free_port()
    with Store(cfg.data_dir) as store:
        backup(cfg, store)
    server = start_web(cfg, host="127.0.0.1")
    yield cfg, f"http://127.0.0.1:{cfg.web_port}", ftp
    server.shutdown()
    server.server_close()
    ftp.stop()


def call(url, method="GET", body=None, headers=None):
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if isinstance(body, dict):
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=20) as response:
        raw = response.read()
        return json.loads(raw) if response.headers.get_content_type() == "application/json" else raw


def wait(base, job):
    for _ in range(100):
        if job["state"] != "running":
            return job
        time.sleep(0.1)
        job = call(f"{base}/api/jobs/{job['id']}")
    raise AssertionError("the job didn't finish")


def test_web_pages_and_games(web):
    cfg, base, ftp = web
    assert b"savekeeper" in call(f"{base}/")
    assert b"function" in call(f"{base}/app.js")
    status = call(f"{base}/api/status")
    assert status["version"] and status["last_backup"]["new_versions"] > 0
    games = {g["title_id"]: g for g in call(f"{base}/api/games")["games"]}
    oot = games[OOT.lower()]
    assert oot["name"] == "Example Adventure" and oot["sets"][0]["label"] == "Game loader"
    assert len(oot["activity"]) == 30 and oot["activity"][-1] == 1
    assert games[LFS.lower()]["sets"][0]["label"] == "LayeredFS"
    data = call(f"{base}/api/versions?set={OOT.lower()}/save")
    assert data["versions"][0]["keep"] == "newest"
    assert {t["kind"] for t in data["copy_targets"]} == {"lfs-save"} and data["users"] == [USER]
    files = call(f"{base}/api/versions/{data['versions'][0]['id']}/files")
    assert {f["path"] for f in files["files"]} == {"save0.sav", "options.cfg"}
    raw = call(f"{base}/api/versions/{data['versions'][0]['id']}/zip")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        assert archive.read("save0.sav") == b"oot-slot-0" * 100


def test_web_cover_upload(web):
    cfg, base, ftp = web
    png = b"\x89PNG\r\n\x1a\n fake"
    assert call(f"{base}/api/artwork/{OOT.lower()}", "POST", png, {"Content-Type": "image/png"}) == {"ok": True}
    assert call(f"{base}/api/artwork/{OOT.lower()}") == png
    games = {g["title_id"]: g for g in call(f"{base}/api/games")["games"]}
    assert games[OOT.lower()]["artwork_kind"] == "custom"
    with pytest.raises(urllib.error.HTTPError) as error:
        call(f"{base}/api/artwork/{OOT.lower()}", "POST", b"GIF89a", {"Content-Type": "image/gif"})
    assert error.value.code == 415
    call(f"{base}/api/artwork/{OOT.lower()}", "DELETE")
    with pytest.raises(urllib.error.HTTPError):
        call(f"{base}/api/artwork/{OOT.lower()}")


def test_web_offers_each_kind_of_picture(web, console):
    cfg, base, ftp = web
    write(console / "nx2-flow" / "covers" / f"{OOT}.jpg", b"\xff\xd8 oot cover")
    write(console / "nx2-flow" / "cache" / f"{OOT}.jpg", b"\xff\xd8 oot icon")
    assert wait(base, call(f"{base}/api/backup", "POST", {}))["state"] == "done"
    games = {g["title_id"]: g for g in call(f"{base}/api/games")["games"]}
    art = games[OOT.lower()]["art"]
    assert set(art) == {"cover", "icon"} and games[OOT.lower()]["artwork_kind"] == "cover"
    assert call(base + art["icon"]) == b"\xff\xd8 oot icon"
    assert call(base + art["cover"]) == b"\xff\xd8 oot cover"
    assert call(f"{base}/api/artwork/{OOT.lower()}") == b"\xff\xd8 oot cover"  # the best one
    assert games[THIRD.lower()]["art"] == {}
    with pytest.raises(urllib.error.HTTPError) as error:
        call(f"{base}/api/artwork/{OOT.lower()}?kind=poster")
    assert error.value.code == 400
    with pytest.raises(urllib.error.HTTPError) as error:
        call(f"{base}/api/artwork/{THIRD.lower()}?kind=icon")
    assert error.value.code == 404


def test_web_display_settings(web):
    cfg, base, ftp = web
    defaults = {"art_style": "covers", "show_hosts": False, "sort": "recent", "language": "en", "title_lookup": False}
    assert call(f"{base}/api/prefs") == defaults
    assert call(f"{base}/api/prefs", "POST", {"show_hosts": True}) == {**defaults, "show_hosts": True}
    chosen = {**defaults, "show_hosts": True, "art_style": "icons", "sort": "name", "language": "de"}
    assert call(f"{base}/api/prefs", "POST", {"art_style": "icons", "sort": "name", "language": "de"}) == chosen
    with Store(cfg.data_dir) as store:
        assert store.prefs() == {"art_style": "icons", "show_hosts": True, "sort": "name", "language": "de"}
    for bad in ({"art_style": "posters"}, {"show_hosts": "yes"}, {"theme": "dark"}, {"language": "fr"}, {"sort": 1}):
        with pytest.raises(urllib.error.HTTPError) as error:
            call(f"{base}/api/prefs", "POST", bad)
        assert error.value.code == 400
    assert call(f"{base}/api/prefs") == chosen
    games = {g["title_id"]: g for g in call(f"{base}/api/games")["games"]}
    assert games[DONOR.lower()]["host_only"] and not games[OOT.lower()]["host_only"]


def test_web_jobs(web):
    cfg, base, ftp = web
    data = call(f"{base}/api/versions?set={OOT.lower()}/save")
    version_id = data["versions"][0]["id"]
    job = wait(base, call(f"{base}/api/restore", "POST", {"version_id": version_id, "apply": False}))
    assert job["state"] == "done" and job["result"]["write"] == [] and not job["result"]["done"]
    job = wait(base, call(f"{base}/api/copy", "POST", {"version_id": version_id, "to_kind": "lfs-save"}))
    assert job["state"] == "done" and len(job["result"]["write"]) == 2
    assert ftp.writes() == []  # previews only
    job = wait(base, call(f"{base}/api/backup", "POST", {}))
    assert job["state"] == "done" and job["result"]["new_versions"] == []
    events = call(f"{base}/api/events")["events"]
    assert events and not any(e["warning"] for e in events)


def test_web_password(web):
    cfg, base, ftp = web
    cfg.web_password = "letmein"
    with pytest.raises(urllib.error.HTTPError) as error:
        call(f"{base}/api/status")
    assert error.value.code == 401
    token = base64.b64encode(b"anyone:letmein").decode()
    assert call(f"{base}/api/status", headers={"Authorization": f"Basic {token}"})["version"]


# ---------------------------------------------------------------------- the newer commands


@pytest.fixture
def env(monkeypatch, cfg):
    monkeypatch.setenv("SWITCH_HOST", cfg.host)
    monkeypatch.setenv("FTP_PORT", str(cfg.ftp_port))
    monkeypatch.setenv("TTX_PORT", str(cfg.ttx_port))
    monkeypatch.setenv("PROTOCOL", cfg.protocol)
    monkeypatch.setenv("DATA_DIR", str(cfg.data_dir))
    monkeypatch.delenv("NOTIFY_URLS", raising=False)
    return cfg


def test_cli_copy_events_and_zip(env, server, console, capsys, tmp_path):
    assert main(["sync"]) == 0
    assert main(["copy", "adventure", "--from", "save", "--to", "lfs-save"]) == 0
    out = capsys.readouterr().out
    assert "would write 2 file(s)" in out and "Nothing was written" in out
    assert server.writes() == []
    assert main(["export", "adventure", "--zip", "--out", str(tmp_path / "oot.zip")]) == 0
    with zipfile.ZipFile(tmp_path / "oot.zip") as archive:
        assert "save0.sav" in archive.namelist()
    assert main(["events"]) == 0
    assert "new version" in capsys.readouterr().out
    assert main(["notify-test"]) == 1
