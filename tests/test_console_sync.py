from __future__ import annotations

import base64
import io
import json
import time
import zipfile

import pytest
from conftest import LFS, USER, write

from savekeeper import bridge, unss
from savekeeper.backup import backup
from savekeeper.remote import RemoteError
from savekeeper.remote.ttx import TtxRemote
from savekeeper.restore import RestoreError
from savekeeper.store import Store

TITLE = LFS.lower()
WHO = ("Anna", TITLE)
KEY = TITLE + "/lfs-save"
URL = f"/users/Anna/saves/{TITLE}/revisions"
ROOT = "/api/console-sync"
HEADERS = {"X-Savekeeper": "sync"}


def archive(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, data in files.items():
            z.writestr(path, data)
    return out.getvalue()


def push(store, fields, who=WHO, jksv=False):
    key = unss.issue(store, who)
    data = fields if jksv else {"saves/" + k: v for k, v in fields.items()}
    unss.ingest(store, who, key, io.BytesIO(archive(data)), jksv=jksv)
    bridge.refresh(store, who)
    return key


def test_http_chunked_ticket_isolation_and_export(client):
    cfg, http = client
    assert http("GET", "/users/Anna/saves") == b""
    key = http("POST", URL, iter([])).decode()
    data = archive({"saves/first.dat": b"abc", "bcat/info": b"private"})
    path = URL + "/" + key
    http("POST", path.replace("Anna", "Bob"), data, status=404)
    http("POST", path, b"partial", status=400)
    assert http("POST", path, iter([data[:12], data[12:]]), {"Expect": "100-continue"}) == key.encode()
    http("POST", path, data, status=404)
    http("GET", URL, status=404)
    http("GET", path + "/data", status=404)
    http("GET", URL + "/latest/data", status=404)
    with zipfile.ZipFile(io.BytesIO(http("GET", ROOT + "/" + key + ".zip"))) as z:
        assert z.namelist() == ["first.dat"]
        assert z.read("first.dat") == b"abc"
    with zipfile.ZipFile(io.BytesIO(http("GET", ROOT + "/" + key + ".sar"))) as z:
        assert z.read("bcat/info") == b"private"
    with Store(cfg.data_dir) as store:
        store.collect_garbage()
        assert store.blob_bytes(unss.revision_files(store, key)["saves/first.dat"].sha256) == b"abc"


def test_api_is_opt_in_and_passwords_are_separate(client):
    cfg, http = client
    cfg.unss_enabled = False
    http("POST", URL, status=404)
    cfg.unss_enabled = True
    cfg.web_password = "admin"
    cfg.unss_password = "client"
    hdr = {"Authorization": "Basic " + base64.b64encode(b"switch:client").decode()}
    http("POST", URL, status=401)
    http("POST", URL, headers=hdr)
    http("GET", ROOT, headers=hdr, status=401)
    http("GET", "/api/games", headers=hdr, status=401)


def test_oled_only_name_before_first_switch_backup(client, tmp_path, monkeypatch):
    from savekeeper import titledb

    cfg, http = client
    db = tmp_path / "source.json"
    db.write_text(json.dumps({LFS: "Example Platformer"}))
    cfg.title_db_url = db.as_uri()
    with Store(cfg.data_dir) as store:
        titledb.load_index(cfg, store)
        push(store, {"file": b"data"})
        assert not store.sets()

    def item():
        return json.loads(http("GET", ROOT))["items"][0]

    assert item()["name"] is None
    monkeypatch.setattr(titledb, "_open", lambda *a: pytest.fail("unexpected network lookup"))
    http("POST", "/api/prefs", b'{"title_lookup":true}')
    assert item()["name"] == "Example Platformer" and item()["targets"] == []
    http("POST", "/api/titles/" + TITLE, b'{"name":"My title"}')
    with Store(cfg.data_dir) as store:
        titledb.lookup_after_backup(cfg, store)
        assert store.found_name(TITLE) == "Example Platformer"
        assert store.artwork(TITLE) is None
    assert item()["name"] == item()["custom_name"] == "My title"
    http("POST", "/api/titles/" + TITLE, b'{"name":null}')
    assert item()["name"] == "Example Platformer"
    http("POST", "/api/titles/0100000000000000", b'{"name":"unknown"}', status=404)


def test_a_game_only_on_the_oled_stands_on_the_shelf(client, tmp_path, monkeypatch):
    """No Switch 2 backup at all: the game is listed with its OLED copy, a picture and no warning."""
    from savekeeper import titledb

    cfg, http = client
    db = tmp_path / "source.json"
    db.write_text(json.dumps({"1": {"id": LFS, "name": "Example Platformer", "iconUrl": "https://img.example/p.png"}}))
    cfg.title_db_url = db.as_uri()
    with Store(cfg.data_dir) as store:
        push(store, {"file": b"data"})
        push(store, {"file": b"more data"})
        push(store, {"slot": b"ben"}, who=("Ben", TITLE))
    monkeypatch.setattr(titledb, "_icon", lambda url, timeout: (b"\x89PNG icon", ".png"))
    with Store(cfg.data_dir) as store:
        store.set_prefs({"title_lookup": True})
        titledb.lookup_after_backup(cfg, store)
        assert store.artwork(TITLE) is not None

    games = json.loads(http("GET", "/api/games"))["games"]
    game = next(g for g in games if g["title_id"] == TITLE)
    assert game["sets"] == [] and not game["empty"] and not game["host_only"]
    assert game["name"] == "Example Platformer" and game["art"].get("icon")
    assert [(c["player"], c["versions"], c["source"], c["state"]) for c in game["oled"]] == [
        ("Anna", 2, "uNSS", "only"), ("Ben", 1, "uNSS", "only")]
    assert game["switch_at"] is None and game["last_change"] == max(c["at"] for c in game["oled"])
    assert game["versions"] == 3 and game["bytes"] == len(b"more data")
    items = json.loads(http("GET", ROOT))["items"]
    assert all(i["on_switch"] is False for i in items)


def test_an_oled_upload_looks_up_its_game(client, tmp_path, monkeypatch):
    """A new OLED game gets its name and picture right away, not only after the next Switch 2 backup."""
    from savekeeper import titledb
    from savekeeper.web import server

    cfg, http = client
    db = tmp_path / "source.json"
    db.write_text(json.dumps({"1": {"id": LFS, "name": "Example Platformer", "iconUrl": "https://img.example/p.png"}}))
    cfg.title_db_url = db.as_uri()
    monkeypatch.setattr(titledb, "_icon", lambda url, timeout: (b"\x89PNG icon", ".png"))
    runs = []
    real = server.lookup
    monkeypatch.setattr(server, "lookup", lambda *a, **k: runs.append(1) or real(*a, **k))

    def upload(title, data):
        url = f"/users/Anna/saves/{title}/revisions"
        http("POST", url + "/" + http("POST", url).decode(), archive({"saves/file": data}))

    def settled():
        for _ in range(100):
            if not any(j["kind"] == "lookup" and j["state"] == "running" for j in json.loads(http("GET", "/api/status"))["jobs"]):
                return
            time.sleep(0.05)
        pytest.fail("the lookup didn't finish")

    upload(TITLE, b"one")  # the lookup is off
    settled()
    assert runs == []
    http("POST", "/api/prefs", b'{"title_lookup":true}')
    upload(TITLE, b"two")
    settled()
    with Store(cfg.data_dir) as store:
        assert store.found_name(TITLE) == "Example Platformer" and store.artwork(TITLE) is not None
    assert len(runs) == 1
    upload(TITLE, b"three")  # nothing left to look up
    upload("0100000000010000", b"unknown")  # not in the database: tried once
    upload("0100000000010000", b"unknown again")
    settled()
    assert len(runs) == 2


def test_both_consoles_of_a_linked_game(client, console):
    """A game on both consoles: the Switch 2 backup and the OLED copy, with how they stand."""
    from conftest import make_config, start_server

    cfg, http = client
    server = start_server("ttx", console)
    try:
        with Store(cfg.data_dir) as store:
            backup(make_config(server, cfg.data_dir), store, force_fetch=True)
            push(store, {"0/progress.sav": b"progress-1" * 50, "caption.sav": b"caption"})
            bridge.pair(store, WHO, KEY, USER + "/")
    finally:
        server.stop()
    game = next(g for g in json.loads(http("GET", "/api/games"))["games"] if g["title_id"] == TITLE)
    assert game["sets"] and game["switch_at"]
    assert [(c["player"], c["state"]) for c in game["oled"]] == [("Anna", "equal")]
    items = json.loads(http("GET", ROOT))["items"]
    assert items[0]["on_switch"] is True


def test_failed_unss_upload_reports_profile_and_preserves_backup(client):
    cfg, http = client
    with Store(cfg.data_dir) as store:
        store.set_prefs({"language": "de"})
        kept = push(store, {"file": b"good"})
    ticket = http("POST", URL).decode()
    http("POST", URL + "/" + ticket, b"broken", status=400)
    event = json.loads(http("GET", "/api/events"))["events"][0]
    assert event["warning"] and event["title_id"] == TITLE
    assert all(s in event["message"] for s in ("Anna", TITLE, "fehlgeschlagen", "Invalid ZIP"))
    assert ticket not in event["message"]
    with Store(cfg.data_dir) as store:
        assert unss.latest(store, WHO) == kept


def test_jksv_http_and_client_profile_separation(client):
    _cfg, http = client
    url = ROOT + "/import?player=Ana&title=" + LFS
    data = archive({"sub/slot": b"jksv"})
    http("POST", url, data, status=400)
    http("POST", url, data, HEADERS)
    key = http("POST", URL).decode()
    http("POST", URL + "/" + key, archive({"saves/map": b"oled"}))
    assert [(i["player"], i["history"][0]["source"]) for i in json.loads(http("GET", ROOT))["items"]] == [
        ("Ana", "JKSV"),
        ("Anna", "uNSS"),
    ]
    assert b"console-sync" in http("GET", "/")
    assert b"syncLinkSlot" in http("GET", "/console-sync.js")
    strings = http("GET", "/strings.js").decode()
    assert "Link slot" in strings and "Speicherplatz verknüpfen" in strings


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"bcat/info": b"only"},
        {"saves/file": b""},
        {"saves/../escape": b"x"},
        {"saves/one": b"a", "saves/ONE": b"b"},
        {"saves/dir": b"a", "saves/dir/file": b"b"},
        {"saves/data.ttpart": b"x"},
        {"saves//abs": b"x"},
        {"saves/file\n": b"x"},
    ],
)
def test_bad_archive_never_becomes_current(tmp_path, bad):
    with Store(tmp_path) as store:
        old = push(store, {"good": b"good"})
        with pytest.raises(ValueError):
            unss.ingest(store, WHO, unss.issue(store, WHO), io.BytesIO(archive(bad)))
        assert unss.latest(store, WHO) == old


def command(store, action, **opts):
    return {"action": action, "token": bridge.compare(store, WHO).token, "confirm": True, **opts}


def test_backslash_entry_on_all_platforms(tmp_path):
    # ZipFile.writestr normalizes backslashes on Windows. Inject the exact wire name.
    raw = archive({"saves/a_b": b"x"}).replace(b"saves/a_b", b"saves/a\\b")
    with Store(tmp_path) as store, pytest.raises(ValueError):
        unss.ingest(store, WHO, unss.issue(store, WHO), io.BytesIO(raw))


def test_link_preserves_pins_and_preferences_during_sync_and_export(web, tmp_path):
    from test_features import call

    cfg, base, _ = web
    cfg.unss_enabled = True
    cfg.keep_all_days = cfg.keep_daily_days = cfg.keep_weekly_weeks = cfg.keep_monthly_months = 0
    cfg.keep_min_versions = 1
    call(base + "/api/prefs", "POST", {"art_style": "icons", "language": "de", "show_hosts": False})
    call(base + "/api/titles/" + TITLE, "POST", {"name": "Familie"})
    vid = call(base + "/api/versions?set=" + KEY)["versions"][0]["id"]
    call(f"{base}/api/versions/{vid}", "POST", {"pinned": True, "note": "Original"})
    with Store(cfg.data_dir) as store:
        rev = push(store, {"0/progress.sav": b"from oled", "caption.sav": b"caption"})
        bridge.pair(store, WHO, KEY, USER + "/")
        bridge.act(store, cfg, WHO, command(store, "to-switch", resolve=True))
        cfg.export_dir = str(tmp_path)
        backup(cfg, store)
    with Store(cfg.data_dir) as store:
        assert store.version(vid).pinned and store.version(vid).note == "Original"
        assert store.title_name(TITLE) == "Familie"
        assert unss.latest(store, WHO) == rev
        assert bridge.compare(store, WHO).state == "equal"
        assert store.blob_bytes(unss.revision_files(store, rev)["saves/0/progress.sav"].sha256) == b"from oled"
    prefs = call(base + "/api/prefs")
    assert prefs["language"] == "de" and prefs["art_style"] == "icons" and not prefs["show_hosts"]
    assert call(base + ROOT)["items"][0]["name"] == "Familie"
    with zipfile.ZipFile(next(tmp_path.glob("nx2-savekeeper_*.zip"))) as z:
        assert z.read(f"Familie [{TITLE}]/lfs-save/{USER}/0/progress.sav") == b"from oled"


def test_full_roundtrip_and_conflicts(cfg, store, server, console):
    cfg.unss_enabled = True
    other = write(console / "nx2-flow" / LFS / "lfs-save" / ("b" * 32) / "other", b"do not touch")
    backup(cfg, store)
    payload = archive({"saves/0/progress.sav": b"oled", "bcat/news": b"stay on oled"})
    unss.ingest(store, WHO, unss.issue(store, WHO), io.BytesIO(payload))
    bridge.pair(store, WHO, KEY, USER + "/")
    assert bridge.compare(store, WHO).state == "initial"
    with pytest.raises(ValueError):
        bridge.act(store, cfg, WHO, command(store, "to-switch"))
    assert not server.writes()
    bridge.act(store, cfg, WHO, command(store, "to-switch", resolve=True))
    assert bridge.compare(store, WHO).state == "equal"
    root = console / "nx2-flow" / LFS / "lfs-save" / USER
    assert other.read_bytes() == b"do not touch"
    assert not (root / "caption.sav").exists()
    assert not (root / "bcat").exists()
    assert (root / "0/progress.sav").read_bytes() == b"oled"
    assert len(store.versions(KEY)) == 2
    write(root / "0/progress.sav", b"switch2")
    backup(cfg, store, force_fetch=True)
    assert bridge.compare(store, WHO).state == "switch"
    bridge.act(store, cfg, WHO, command(store, "to-oled"))
    rid = bridge.offer_id(store, WHO)
    out = io.BytesIO()
    bridge.download(store, WHO, rid, out, True)
    with zipfile.ZipFile(out) as z:
        assert z.read("bcat/news") == b"stay on oled"
        assert z.read("saves/0/progress.sav") == b"switch2"
        assert len(z.namelist()) == 2
    with pytest.raises(LookupError):
        bridge.offer_id(store, WHO)
    assert bridge.compare(store, WHO).state == "switch"
    unss.ingest(store, WHO, unss.issue(store, WHO), out)
    bridge.refresh(store, WHO)
    assert bridge.compare(store, WHO).state == "equal"
    push(store, {"0/progress.sav": b"oled again"})
    assert bridge.compare(store, WHO).state == "oled"
    stale = command(store, "to-switch")
    write(root / "0/progress.sav", b"independent")
    with pytest.raises(RestoreError):
        bridge.act(store, cfg, WHO, stale)
    assert (root / "0/progress.sav").read_bytes() == b"independent"
    assert bridge.compare(store, WHO).state == "conflict"
    with pytest.raises(ValueError):
        bridge.act(store, cfg, WHO, stale)
    with pytest.raises(ValueError):
        bridge.act(store, cfg, WHO, command(store, "to-oled"))


def test_slots_and_duplicate_mapping(cfg, store, console):
    cfg.n_launcher = True
    write(console / "nx2-flow" / LFS / "lfs-saves" / "slot1" / USER / "p", b"one")
    write(console / "switch/n-launcher" / LFS / "lfs-save" / USER / "p", b"two")
    backup(cfg, store)
    for name in ("Anna", "Bob"):
        push(store, {"p": b"one"}, (name, TITLE))
    slots = {i["label"] for i in bridge.targets(store, TITLE)}
    assert f"lfs-saves/slot1/{USER}/" in slots
    assert f"n-launcher-lfs-save/{USER}/" in slots
    bridge.pair(store, WHO, TITLE + "/lfs-saves", f"slot1/{USER}/")
    assert bridge.compare(store, WHO).state == "equal"
    with pytest.raises(ValueError):
        bridge.pair(store, ("Bob", TITLE), TITLE + "/lfs-saves", f"slot1/{USER}/")
    with pytest.raises(ValueError):
        bridge.pair(store, ("Bob", TITLE), KEY, "../")
    bridge.pair(store, ("Bob", TITLE), TITLE + "/n-launcher-lfs-save", USER + "/")
    assert bridge.compare(store, ("Bob", TITLE)).state == "initial"


def test_http_release_once_and_expiry(client, console):
    cfg, http = client
    from conftest import make_config, start_server

    server = start_server("ttx", console)
    try:
        with Store(cfg.data_dir) as store:
            backup(make_config(server, cfg.data_dir), store)
        key = http("POST", URL).decode()
        http("POST", URL + "/" + key, archive({"saves/file": b"valid"}))

        def job(action, **extra):
            raw = json.dumps({"player": WHO[0], "title": TITLE, "action": action, **extra}).encode()
            j = json.loads(http("POST", ROOT, raw, HEADERS, 202))
            for _ in range(100):
                if j["state"] != "running":
                    break
                time.sleep(0.02)
                j = json.loads(http("GET", "/api/jobs/" + str(j["id"])))
            assert j["state"] == "done", j

        job("pair", key=KEY, prefix=USER + "/")
        token = json.loads(http("GET", ROOT))["items"][0]["link"]["token"]
        job("to-oled", token=token, confirm=True, resolve=True)
        assert http("GET", URL) == token.encode()
        with Store(cfg.data_dir) as store, store.db:
            store.db.execute("UPDATE console_links SET expires=0")
        http("GET", URL + "/latest/data", status=404)
        job("to-oled", token=token, confirm=True, resolve=True)
        assert http("GET", "/users/Anna/saves") == f"{TITLE}|{token}".encode()
        http("GET", URL.replace("Anna", "Bob") + "/" + token + "/data", status=404)
        assert zipfile.is_zipfile(io.BytesIO(http("GET", URL + "/" + token + "/data")))
        http("GET", URL, status=404)
    finally:
        server.stop()


def test_auto_only_for_linked_equal_baseline_and_foreground_transfer(cfg, store, console, server):
    cfg.unss_enabled = True
    root = console / "nx2-flow" / LFS / "lfs-save" / USER
    backup(cfg, store)
    push(store, {"0/progress.sav": b"progress-1" * 50, "caption.sav": b"caption"})
    bridge.pair(store, WHO, KEY, USER + "/")
    assert bridge.compare(store, WHO).state == "equal"
    bridge.act(store, cfg, WHO, command(store, "auto", enable=True))
    push(store, {"0/progress.sav": b"progress-2" * 50, "caption.sav": b"caption"})
    assert not server.writes()
    backup(cfg, store)
    if server.protocol == "ttx":
        assert bridge.compare(store, WHO).state == "equal"
        assert (root / "0/progress.sav").read_bytes() == b"progress-2" * 50
    else:
        assert bridge.compare(store, WHO).state == "oled"
        assert not server.writes()
        bridge.act(store, cfg, WHO, command(store, "to-switch"))
    write(root / "0/progress.sav", b"progress-3" * 50)
    backup(cfg, store)
    assert bridge.compare(store, WHO).state == "switch"
    if server.protocol != "ttx":
        with pytest.raises(LookupError):
            bridge.offer_id(store, WHO)
        bridge.act(store, cfg, WHO, command(store, "to-oled"))
    assert bridge.offer_id(store, WHO)
    bridge.act(store, cfg, WHO, command(store, "cancel"))
    backup(cfg, store)
    with pytest.raises(LookupError):
        bridge.offer_id(store, WHO)
    push(store, {"0/progress.sav": b"progress-4" * 50, "caption.sav": b"caption"})
    backup(cfg, store)
    assert bridge.compare(store, WHO).state == "conflict"
    with pytest.raises(LookupError):
        bridge.offer_id(store, WHO)
    assert (root / "0/progress.sav").read_bytes() == b"progress-3" * 50


def test_missing_folder_and_shrink_block_automatic_transfer(cfg, store, console, server):
    cfg.unss_enabled = True
    root = console / "nx2-flow" / LFS / "lfs-save"
    backup(cfg, store)
    push(store, {"0/progress.sav": b"progress-1" * 50, "caption.sav": b"caption"})
    bridge.pair(store, WHO, KEY, USER + "/")
    bridge.act(store, cfg, WHO, command(store, "auto", enable=True))
    push(store, {"0/progress.sav": b"x", "caption.sav": b"caption"})
    backup(cfg, store)
    assert not server.writes()
    root.rename(root.with_name("not-present"))
    backup(cfg, store)
    c = bridge.compare(store, WHO)
    assert not c.auto and c.state == "missing"
    assert not server.writes()


def test_interrupted_automatic_write_keeps_recovery_copy_and_disables_auto(tmp_path, console, monkeypatch):
    from conftest import make_config, start_server

    server = start_server("ttx", console)
    cfg = make_config(server, tmp_path / "data")
    cfg.unss_enabled = True
    try:
        with Store(cfg.data_dir) as store:
            backup(cfg, store)
            push(store, {"0/progress.sav": b"progress-1" * 50, "caption.sav": b"caption"})
            bridge.pair(store, WHO, KEY, USER + "/")
            bridge.act(store, cfg, WHO, command(store, "auto", enable=True))
            push(store, {"0/progress.sav": b"progress-2" * 50, "caption.sav": b"changed"})
            old = store.latest_version(KEY)
            original = TtxRemote.upload

            def interrupted(self, source, size, path):
                if path.endswith("caption.sav"):
                    raise RemoteError("transfer interrupted")
                return original(self, source, size, path)

            monkeypatch.setattr(TtxRemote, "upload", interrupted)
            backup(cfg, store)
            assert not bridge.compare(store, WHO).auto
            ref = store.version_files(old.id)[USER + "/0/progress.sav"]
            assert store.blob_bytes(ref.sha256) == b"progress-1" * 50
            assert any("interrupted" in e.message for e in store.events())
            before = len(server.writes())
            backup(cfg, store)
            assert len(server.writes()) == before
            assert bridge.compare(store, WHO).state == "conflict"
    finally:
        server.stop()
