import pytest
from conftest import LFS, USER, write
from test_console_sync import WHO, push

from savekeeper import bridge
from savekeeper.backup import backup

TITLE = "010075101ef84000"
NEW = ("Anna", TITLE)


def setup_profile(store, cfg, console):
    cfg.unss_enabled = True
    backup(cfg, store)
    push(store, {"Global": b"settings", "Slots_Slot_1_Data": b"progress"}, NEW)
    bridge.act(store, cfg, NEW, {"action": "profile", "uid": USER, "confirm": True})
    write(console / "nx2-flow" / "games" / f"Cat [{TITLE.upper()}][v0].nsp", b"package")
    return console / "nx2-flow" / TITLE / "lfs-save" / USER


def test_before_first_launch_and_closed_sync(cfg, store, server, console):
    root = setup_profile(store, cfg, console)
    backup(cfg, store)
    assert (root / "Slots_Slot_1_Data").read_bytes() == b"progress"
    c = bridge.compare(store, NEW)
    assert c.auto and c.state == "equal"
    push(store, {"Global": b"settings", "Slots_Slot_1_Data": b"new progress"}, NEW)
    backup(cfg, store)
    if server.protocol == "ftp":
        assert (root / "Slots_Slot_1_Data").read_bytes() == b"progress"
        backup(cfg, store, foreground=True)
    assert (root / "Slots_Slot_1_Data").read_bytes() == b"new progress"
    assert bridge.compare(store, NEW).state == "equal"
    bridge.act(store, cfg, NEW, {"action": "unpair", "token": bridge.compare(store, NEW).token})
    backup(cfg, store)
    with pytest.raises(LookupError):
        bridge.compare(store, NEW)


def test_partial_is_not_empty_and_other_profile_untouched(cfg, store, server, console):
    root = setup_profile(store, cfg, console)
    write(root / "Global", b"already started")
    sibling = write(root.parent / ("1" * 32) / "data", b"other")
    backup(cfg, store, foreground=True)
    assert bridge.compare(store, NEW).state == "initial"
    assert (root / "Global").read_bytes() == b"already started"
    assert not (root / "Slots_Slot_1_Data").exists()
    assert sibling.read_bytes() == b"other"
    assert not server.writes()


def test_exclusion_and_unknown_account(cfg, store, server, console):
    root = setup_profile(store, cfg, console)
    for uid in (USER, "f" * 32, "../bad"):
        who = ("Bob", TITLE)
        push(store, {"x": b"abc"}, who)
        with pytest.raises(ValueError):
            bridge.act(store, cfg, who, {"action": "profile", "uid": uid, "confirm": True})
    push(store, {"x": b"data"}, ("Bob", WHO[1]))
    with pytest.raises(ValueError, match="disagrees"):
        bridge.pair(store, ("Bob", WHO[1]), WHO[1] + "/lfs-save", USER + "/")
    bridge.act(store, cfg, NEW, {"action": "exclude", "exclude": True, "confirm": True})
    backup(cfg, store)
    assert not root.exists()
    assert not server.writes()


def test_no_package_or_deleted_slot(cfg, store, server, console):
    setup_profile(store, cfg, console)
    push(store, {"x": b"test"}, ("Anna", "0100123456789000"))
    push(store, {"x": b"test"}, WHO)
    root = console / "nx2-flow" / LFS / "lfs-save" / USER
    root.rename(root.parent / ("2" * 32))
    write(console / "nx2-flow" / "games" / f"Other [{LFS}].nsp", b"data")
    backup(cfg, store, foreground=True)
    assert not root.exists()
    assert not (console / "nx2-flow" / "0100123456789000").exists()


def test_pause_resume_and_profile_on_equal_pair(cfg, store, server, console):
    root = setup_profile(store, cfg, console)
    bridge.act(store, cfg, NEW, {"action": "pause", "paused": True, "confirm": True})
    backup(cfg, store, foreground=True)
    assert not root.exists()
    bridge.act(store, cfg, NEW, {"action": "pause", "paused": False, "confirm": True})
    backup(cfg, store)
    assert bridge.compare(store, NEW).auto
    bridge.act(store, cfg, NEW, {"action": "profile", "uid": "", "confirm": True})
    assert not bridge.compare(store, NEW).auto
    bridge.act(store, cfg, NEW, {"action": "profile", "uid": USER, "confirm": True})
    assert bridge.compare(store, NEW).auto


def test_http_profile_and_confirmation(client, console):
    import json
    import time

    from conftest import start_server

    from savekeeper.store import Store

    cfg, http = client
    ftp = start_server("ftp-mlsd", console)
    try:
        cfg.host = "127.0.0.1"
        cfg.ftp_port = ftp.port
        cfg.protocol = "ftp"
        with Store(cfg.data_dir) as store:
            backup(cfg, store)
            push(store, {"Global": b"hello"}, NEW)
        endpoint = "/api/console-sync"
        assert json.loads(http("GET", endpoint))["profiles"][0]["uid"] == USER
        headers = {"X-Savekeeper": "sync"}

        def post(path, data):
            j = json.loads(http("POST", path, json.dumps(data).encode(), headers, 202))
            for _ in range(150):
                if j["state"] != "running":
                    break
                time.sleep(0.03)
                j = json.loads(http("GET", f"/api/jobs/{j['id']}"))
            assert j["state"] == "done", j

        post(endpoint, {"action": "profile", "player": "Anna", "title": TITLE, "confirm": True, "uid": USER})
        assert json.loads(http("GET", endpoint))["items"][0]["uid"] == USER
        http("POST", "/api/sync-closed", b'{"closed":true}', {}, 400)
        http("POST", "/api/sync-closed", b'{"closed":false}', headers, 400)
        post("/api/sync-closed", {"closed": True})
    finally:
        ftp.stop()


def test_corrupt_readback_pauses_automation(cfg, store, server, console, monkeypatch):
    from savekeeper.remote import Remote

    root = setup_profile(store, cfg, console)
    read = Remote.read_bytes

    def corrupt(remote, path):
        if path.endswith("/Global"):
            return b"corrupt"
        return read(remote, path)

    monkeypatch.setattr(Remote, "read_bytes", corrupt)
    backup(cfg, store)
    assert bridge.overview(store)[0]["excluded"]
    if server.protocol == "ftp":
        assert not root.exists()
    with pytest.raises(LookupError):
        bridge.compare(store, NEW)
