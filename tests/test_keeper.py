import hashlib
import struct

import pytest
from conftest import LFS, USER, make_config, start_server

from savekeeper import bridge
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
