import hashlib
import io
import struct
import zipfile

import pytest
from conftest import LFS, USER, make_config, start_server

from savekeeper import bridge, unss
from savekeeper.backup import backup
from savekeeper.store import Store
from savekeeper.web import keeper

TITLE = LFS.lower()
HEAD = {"X-Savekeeper": "keeper-v1"}
ROOT = "/users/Anna/keeper/" + USER
URL = ROOT + "/" + TITLE


def frame(files):
    body = b"SK01"
    for name, data in files.items():
        path = name.encode()
        body += struct.pack("<II", len(path), len(data)) + path + data
    return body + hashlib.sha256(body).digest()


def test_first_install_and_changes(client, console):
    cfg, http = client
    server = start_server("ttx", console)
    try:

        def snapshot():
            with Store(cfg.data_dir) as store:
                backup(make_config(server, cfg.data_dir), store, force_fetch=True)

        def post(data):
            return http("POST", URL, data, HEAD)

        snapshot()
        assert TITLE.encode() in http("GET", ROOT, headers=HEAD)
        http("POST", URL, b"EMPTY", {}, 400)
        http("POST", URL.replace(USER, "a" * 32), b"EMPTY", HEAD, 404)
        initial = post(b"EMPTY")
        files = keeper.unpack(initial)
        assert files == {
            "0/progress.sav": b"progress-1" * 50,
            "caption.sav": b"caption",
        }
        assert post(frame({"unrelated": b"keep"})) == b"REVIEW"
        assert http("GET", "/users/Anna/saves") == b""
        assert post(initial) == b"EQUAL"
        http("POST", URL.replace("Anna", "Bob"), b"EMPTY", HEAD, 404)
        assert post(initial) == b"EQUAL"
        with Store(cfg.data_dir) as store:
            assert (
                store.db.execute("SELECT COUNT(*) FROM oled_versions").fetchone()[0]
                == 1
            )
            assert bridge.compare(store, ("Anna", TITLE)).state == "equal"
        path = console / "nx2-flow" / LFS / "lfs-save" / USER / "caption.sav"
        path.write_bytes(b"switch update")
        snapshot()
        assert post(frame(dict(files, other=b"conflict"))) == b"REVIEW"
        updated = post(initial)
        assert keeper.unpack(updated)["caption.sav"] == b"switch update"
        assert post(updated) == b"EQUAL"
        local = frame({**files, "caption.sav": b"oled update"})
        assert post(local) == b"STORED"
        assert post(local) == b"STORED"
        assert post(b"EMPTY") == b"REVIEW"
        assert path.read_bytes() == b"switch update"
        http("GET", "/users/Anna/saves/" + TITLE + "/revisions", status=404)
        with Store(cfg.data_dir) as store:
            assert (
                bridge.automatic_transfer(store, cfg, ("Anna", TITLE), "oled") is None
            )
            assert path.read_bytes() == b"switch update"
        path.write_bytes(b"both")
        snapshot()
        assert post(local) == b"REVIEW"
    finally:
        server.stop()


def test_keeper_opt_in_ttx_only(client, console):
    cfg, http = client
    server = start_server("ttx", console)
    who = ("Anna", TITLE)
    try:
        cfg = make_config(server, cfg.data_dir)
        cfg.unss_enabled = True
        with Store(cfg.data_dir) as store:
            backup(cfg, store)
            initial = http("POST", URL, b"EMPTY", HEAD)
            assert http("POST", URL, initial, HEAD) == b"EQUAL"
            command = {
                "action": "auto",
                "confirm": True,
                "enable": True,
                "token": bridge.compare(store, who).token,
            }
            bridge.act(store, cfg, who, command)
            local = frame({**keeper.unpack(initial), "caption.sav": b"from OLED"})
            assert http("POST", URL, local, HEAD) == b"STORED"
            backup(cfg, store)
            assert bridge.compare(store, who).state == "equal"
            assert (
                console / "nx2-flow" / LFS / "lfs-save" / USER / "caption.sav"
            ).read_bytes() == b"from OLED"
    finally:
        server.stop()


UPLOAD = {**HEAD, "X-Savekeeper-Mode": "upload-only"}


def test_upload_only_never_answers_with_a_save(client, console):
    """The OLED background service: it may store OLED progress, but never receives a save."""
    cfg, http = client
    server = start_server("ttx", console)
    who = ("Anna", TITLE)
    switch = console / "nx2-flow" / LFS / "lfs-save" / USER / "caption.sav"
    try:

        def snapshot():
            with Store(cfg.data_dir) as store:
                backup(make_config(server, cfg.data_dir), store, force_fetch=True)

        def post(data, headers=UPLOAD, status=200):
            return http("POST", URL, data, headers, status)

        def versions():
            with Store(cfg.data_dir) as store:
                return store.db.execute("SELECT COUNT(*) FROM oled_versions").fetchone()[0]

        def state():
            with Store(cfg.data_dir) as store:
                return bridge.compare(store, who).state

        snapshot()
        assert TITLE.encode() in http("GET", ROOT, headers=UPLOAD)
        http("GET", ROOT, headers={**HEAD, "X-Savekeeper-Mode": "download"}, status=400)
        # Filling an empty OLED slot stays with the app.
        post(b"EMPTY", status=400)
        initial = post(b"EMPTY", HEAD)
        files = keeper.unpack(initial)
        # Unknown OLED progress on an unlinked slot stays a manual decision.
        assert post(frame({**files, "caption.sav": b"mine"})) == b"REVIEW"
        assert versions() == 0
        assert post(initial) == b"EQUAL" and state() == "equal" and versions() == 1
        assert post(initial) == b"EQUAL" and versions() == 1

        # The Switch 2 moves on. The app would receive the copy, the service does not.
        switch.write_bytes(b"switch update")
        snapshot()
        assert post(initial) == b"BEHIND"
        assert state() == "switch" and versions() == 1
        updated = keeper.unpack(post(initial, HEAD))
        assert updated["caption.sav"] == b"switch update"
        # Both sides changed: a conflict that stores nothing.
        assert post(frame({**files, "caption.sav": b"oled update"})) == b"REVIEW"
        assert state() == "switch" and versions() == 1

        # Once the app took the Switch 2 copy over, the service confirms it like the app does.
        assert post(frame(updated)) == b"EQUAL" and state() == "equal" and versions() == 2
        played = frame({**updated, "caption.sav": b"played on the OLED"})
        assert post(played) == b"STORED" and state() == "oled" and versions() == 3
        assert post(played) == b"STORED" and versions() == 3
        assert switch.read_bytes() == b"switch update"
    finally:
        server.stop()


def test_upload_only_feeds_the_ttx_automation(client, console):
    """Uploaded OLED progress reaches the Switch 2 only through the slot's TTX automation."""
    cfg, http = client
    server = start_server("ttx", console)
    who = ("Anna", TITLE)
    switch = console / "nx2-flow" / LFS / "lfs-save" / USER / "caption.sav"
    try:
        cfg = make_config(server, cfg.data_dir)
        cfg.unss_enabled = True
        with Store(cfg.data_dir) as store:
            backup(cfg, store)
            initial = http("POST", URL, b"EMPTY", HEAD)
            assert http("POST", URL, initial, UPLOAD) == b"EQUAL"
            first = frame({**keeper.unpack(initial), "caption.sav": b"first from the service"})
            assert http("POST", URL, first, UPLOAD) == b"STORED"
            # Without the automation a TTX backup leaves the Switch 2 copy alone.
            backup(cfg, store)
            assert bridge.compare(store, who).state == "oled"
            assert switch.read_bytes() == b"caption"
            # The web interface enables it only on a matching pair: confirm this transfer by hand.
            bridge.act(store, cfg, who, {"action": "to-switch", "confirm": True, "token": bridge.compare(store, who).token})
            assert switch.read_bytes() == b"first from the service"
            assert bridge.compare(store, who).state == "equal"
            command = {"action": "auto", "confirm": True, "enable": True}
            bridge.act(store, cfg, who, {**command, "token": bridge.compare(store, who).token})
            second = frame({**keeper.unpack(initial), "caption.sav": b"second from the service"})
            assert http("POST", URL, second, UPLOAD) == b"STORED"
            backup(cfg, store)
            assert bridge.compare(store, who).state == "equal"
            assert switch.read_bytes() == b"second from the service"
    finally:
        server.stop()


def unss_push(store, who, files):
    """A uNSS "Push to Server": the account save under saves/, the OLED's BCAT data beside it."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr("saves/" + name, data)
        z.writestr("bcat/news", b"stays on the OLED")
    out.seek(0)
    unss.ingest(store, who, unss.issue(store, who), out)
    bridge.refresh(store, who)


def test_a_unss_copy_counts_as_the_known_oled_state(client, console):
    """Stray on the real OLED: the last OLED copy came from uNSS, then only the Switch 2 was played.

    The files prove that the OLED did not move on, so the app takes the Switch 2 copy over and the service
    hears BEHIND. It does not matter which client sent the OLED copy.
    """
    cfg, http = client
    server = start_server("ttx", console)
    who = ("Anna", TITLE)
    switch = console / "nx2-flow" / LFS / "lfs-save" / USER / "caption.sav"
    try:

        def snapshot():
            with Store(cfg.data_dir) as store:
                backup(make_config(server, cfg.data_dir), store, force_fetch=True)

        def post(data, headers=HEAD):
            return http("POST", URL, data, headers)

        def state_and_source():
            with Store(cfg.data_dir) as store:
                last = unss.latest(store, who)
                source = store.db.execute("SELECT source FROM oled_versions WHERE id=?", (last,)).fetchone()[0]
                return bridge.compare(store, who).state, source

        snapshot()
        files = keeper.unpack(post(b"EMPTY"))
        with Store(cfg.data_dir) as store:
            unss_push(store, who, files)
            bridge.pair(store, who, TITLE + "/lfs-save", USER + "/")
        assert state_and_source() == ("equal", "uNSS")

        switch.write_bytes(b"switch update")
        snapshot()
        assert state_and_source() == ("switch", "uNSS")
        oled = frame(files)
        # Both sides moved on: still a decision for the web interface.
        assert post(frame({**files, "caption.sav": b"oled update"}), UPLOAD) == b"REVIEW"
        assert post(oled, UPLOAD) == b"BEHIND"
        updated = keeper.unpack(post(oled))
        assert updated["caption.sav"] == b"switch update"
        assert state_and_source() == ("switch", "uNSS")
        # The app wrote the copy and reports back. From now on the server knows the OLED from Keeper.
        assert post(frame(updated)) == b"EQUAL"
        assert state_and_source() == ("equal", "Keeper")
    finally:
        server.stop()


def test_oled_progress_after_a_unss_copy_is_stored(client, console):
    """The other direction: only the OLED moved on since the uNSS copy, or uNSS already sent the new state."""
    cfg, http = client
    server = start_server("ttx", console)
    who = ("Anna", TITLE)
    try:
        with Store(cfg.data_dir) as store:
            backup(make_config(server, cfg.data_dir), store, force_fetch=True)
        files = keeper.unpack(http("POST", URL, b"EMPTY", HEAD))
        with Store(cfg.data_dir) as store:
            unss_push(store, who, files)
            bridge.pair(store, who, TITLE + "/lfs-save", USER + "/")

        played = frame({**files, "caption.sav": b"played on the OLED"})
        assert http("POST", URL, played, UPLOAD) == b"STORED"
        with Store(cfg.data_dir) as store:
            assert bridge.compare(store, who).state == "oled"
            pushed = {**files, "caption.sav": b"pushed with uNSS"}
            unss_push(store, who, pushed)
            assert bridge.compare(store, who).state == "oled"
        assert http("POST", URL, frame(pushed), UPLOAD) == b"STORED"
        with Store(cfg.data_dir) as store:
            assert bridge.compare(store, who).state == "oled"
            assert (
                console / "nx2-flow" / LFS / "lfs-save" / USER / "caption.sav"
            ).read_bytes() == b"caption"
    finally:
        server.stop()


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"SK01",
        frame({"../foo": b"x"}),
        frame({"a": b"x"})[:-1],
        frame({"a": b"x", "A": b"y"}),
        frame({"empty": b""}),
    ],
)
def test_bad_frames(data):
    with pytest.raises(ValueError):
        keeper.unpack(data)


def test_a_first_oled_copy_seeds_the_switch_2(client, console):
    """Ben plays a game on the OLED that only Anna has on the Switch 2. No uNSS needed."""
    cfg, http = client
    ben = "fedcba9876543210fedcba9876543210"
    root, url = "/users/Ben/keeper/" + ben, "/users/Ben/keeper/" + ben + "/" + TITLE
    first = {**HEAD, "X-Savekeeper-Features": "first-copy"}
    service = {**first, "X-Savekeeper-Mode": "upload-only"}
    mine = {"slot.sav": b"ben" * 30}
    (console / "nx2-flow" / "games" / f"Platformer [{LFS}][v0].nsp").write_bytes(b"package")
    server = start_server("ttx", console)
    try:
        switch = make_config(server, cfg.data_dir)
        switch.unss_enabled = True

        def snapshot():
            with Store(cfg.data_dir) as store:
                backup(switch, store, force_fetch=True, foreground=True)

        snapshot()
        # Only for a person whose Switch 2 account is assigned in the profile sync.
        assert http("GET", root, headers=first) == b""
        with Store(cfg.data_dir) as store, store.db:
            store.db.execute("INSERT INTO sync_profiles VALUES ('Ben',?)", (ben,))
        assert http("GET", root, headers=first) == f"{TITLE} first\n".encode()
        # Older clients see nothing new and cannot send it.
        assert http("GET", root, headers=HEAD) == b""
        http("POST", url, frame(mine), HEAD, 404)
        # Nothing on the OLED either: nothing to hand out.
        http("POST", url, b"EMPTY", first, 404)
        assert http("POST", url, frame(mine), service) == b"STORED"
        assert http("POST", url, frame(mine), first) == b"STORED"
        with Store(cfg.data_dir) as store:
            assert store.db.execute("SELECT COUNT(*) FROM oled_versions WHERE player='Ben'").fetchone()[0] == 1

        # The next backup creates Ben's folder on the Switch 2 from that copy. From then on it is a normal game.
        snapshot()
        folder = console / "nx2-flow" / LFS / "lfs-save" / ben
        assert (folder / "slot.sav").read_bytes() == mine["slot.sav"]
        assert (console / "nx2-flow" / LFS / "lfs-save" / USER / "caption.sav").read_bytes() == b"caption"
        with Store(cfg.data_dir) as store:
            assert bridge.compare(store, ("Ben", TITLE)).state == "equal"
        assert http("GET", root, headers=first) == f"{TITLE}\n".encode()
        assert http("POST", url, frame(mine), service) == b"EQUAL"
    finally:
        server.stop()


def test_a_game_only_on_the_oled_is_kept(client, console):
    """No Switch 2 slot and no first copy: with the backup feature the OLED save is still kept."""
    cfg, http = client
    url = ROOT + "/0100aaaa0000c000"
    backup_head = {**HEAD, "X-Savekeeper-Features": "first-copy backup", "X-Savekeeper-Mode": "upload-only"}
    mine = frame({"slot.dat": b"only here"})
    http("POST", url, mine, HEAD, 404)
    http("POST", url, b"EMPTY", backup_head, 404)
    assert http("POST", url, mine, backup_head) == b"STORED"
    assert http("POST", url, mine, backup_head) == b"STORED"
    with Store(cfg.data_dir) as store:
        assert store.db.execute("SELECT COUNT(*) FROM oled_versions WHERE title='0100aaaa0000c000'").fetchone()[0] == 1
    assert http("POST", url, frame({"slot.dat": b"more"}), backup_head) == b"STORED"
    with Store(cfg.data_dir) as store:
        assert store.db.execute("SELECT COUNT(*) FROM oled_versions WHERE title='0100aaaa0000c000'").fetchone()[0] == 2
    # The list stays as it was: the client knows its own games.
    assert b"0100aaaa0000c000" not in http("GET", ROOT, headers=backup_head)
