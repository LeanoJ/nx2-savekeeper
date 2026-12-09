"""Parts that need no console."""

from __future__ import annotations

import hashlib
import json
import threading
import zipfile
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from savekeeper.config import Config, ConfigError
from savekeeper.daemon import healthy
from savekeeper.discover import clean_title
from savekeeper.lock import Busy, DataLock
from savekeeper.remote.base import join
from savekeeper.remote.ftp import parse_list_line
from savekeeper.notify import Notifier, parse_target
from savekeeper.restore import RestoreError, map_files, pick_version
from savekeeper.retention import expired, prune, why_kept
from savekeeper.store import FileRef, SaveSet, Store, Version, iso, safe_name


# ---------------------------------------------------------------------- FTP listings


@pytest.mark.parametrize(
    "line, name, is_dir, size, mtime",
    [
        ("-rw-r--r-- 1 switch switch 48 Dec  7 11:31 game.cfg", "game.cfg", False, 48, "Dec 7 11:31"),
        ("drwxr-xr-x 1 switch switch 0 Jan  1  2026 save", "save", True, 0, "Jan 1 2026"),
        ("-rw-rw-rw-   1 owner    group     1048576 Dec 07 09:05 My Save File.bin", "My Save File.bin", False, 1048576, "Dec 07 09:05"),
        ("-rwxrwxrwx+ 1 a b 5 Feb 29 23:59 x", "x", False, 5, "Feb 29 23:59"),
    ],
)
def test_parse_list_line(line, name, is_dir, size, mtime):
    entry = parse_list_line(line)
    assert entry is not None
    assert (entry.name, entry.is_dir, entry.size, entry.mtime) == (name, is_dir, size, mtime)


@pytest.mark.parametrize("line", ["total 12", "lrwxrwxrwx 1 a b 4 Dec 7 11:31 link -> x", ""])
def test_parse_list_line_skips(line):
    assert parse_list_line(line) is None


def test_join():
    assert join("/nx2-flow", "0100/", "save") == "/nx2-flow/0100/save"
    assert join("/", "a") == "/a"
    assert join("/a/b", "") == "/a/b"


# ---------------------------------------------------------------------- settings


def test_config_defaults():
    cfg = Config.from_env({"SWITCH_HOST": "10.0.0.5"})
    cfg.validate()
    assert (cfg.ftp_port, cfg.ttx_port) == (6700, 28302)
    tiers = (cfg.keep_all_days, cfg.keep_daily_days, cfg.keep_weekly_weeks, cfg.keep_monthly_months, cfg.keep_min_versions)
    assert tiers == (7, 30, 12, 12, 3)
    assert cfg.data_dir == Path("/data") and cfg.web_port == 8080 and cfg.notify_urls == []
    assert cfg.notify_on == ["warnings", "errors", "stale"]


def test_config_values():
    cfg = Config.from_env(
        {
            "SWITCH_HOST": "h", "PROTOCOL": "TTX", "EXTRA_PATHS": "/switch/JKSV, /a/b ", "INCLUDE_DONOR_SAVES": "no",
            "KEEP_ALL_DAYS": "3", "KEEP_DAILY_DAYS": "0", "KEEP_MONTHLY_MONTHS": "24",
            "NOTIFY_URLS": "https://ntfy.sh/x, json:http://h/hook", "NOTIFY_ON": "Warnings,backups", "WEB_PORT": "0",
        }
    )
    cfg.validate()
    assert cfg.protocol == "ttx" and not cfg.include_donor_saves
    assert cfg.extra_paths == ["/switch/JKSV", "/a/b"]
    assert (cfg.keep_all_days, cfg.keep_daily_days, cfg.keep_weekly_weeks, cfg.keep_monthly_months) == (3, 0, 12, 24)
    assert cfg.notify_urls == ["https://ntfy.sh/x", "json:http://h/hook"] and cfg.notify_on == ["warnings", "backups"]
    assert cfg.web_port == 0
    assert cfg.retention_summary().startswith("every version for 3 days, then one a week")


def test_config_keeps_the_old_retention_setting():
    cfg = Config.from_env({"SWITCH_HOST": "h", "RETENTION_DAYS": "30"})
    assert (cfg.keep_all_days, cfg.keep_daily_days, cfg.keep_weekly_weeks, cfg.keep_monthly_months) == (30, 0, 0, 0)


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"SWITCH_HOST": "h", "PROTOCOL": "smb"},
        {"SWITCH_HOST": "h", "EXTRA_PATHS": "relative"},
        {"SWITCH_HOST": "h", "NOTIFY_ON": "everything"},
        {"SWITCH_HOST": "h", "WEB_PORT": "70000"},
    ],
)
def test_config_rejects(env):
    with pytest.raises(ConfigError):
        Config.from_env(env).validate()


def test_config_rejects_bad_number():
    with pytest.raises(ConfigError):
        Config.from_env({"POLL_SECONDS": "often"})
    with pytest.raises(ConfigError):
        Config.from_env({"POLL_SECONDS": "1"})


# ---------------------------------------------------------------------- names


def test_safe_name():
    assert safe_name("Pokémon™ Legends: Z-A") == "Pokémon Legends- Z-A"
    assert safe_name('a/b\\c?*"<>|') == "a-b-c------"
    assert safe_name("  . ") == "unnamed"
    assert len(safe_name("x" * 200)) == 80


def test_clean_title():
    assert clean_title("Example Racer [0100EEEE0000F000][v65536].nsp") == "Example Racer"
    assert clean_title("Game Name.nsz.part1") == "Game Name"
    assert clean_title("Game (EU) [v0].xci") == "Game (EU)"


# ---------------------------------------------------------------------- stored files, versions and retention


def blob(store: Store, data: bytes) -> FileRef:
    sha = hashlib.sha256(data).hexdigest()
    source = store.root / "incoming"
    source.write_bytes(data)
    store.put_blob(source, sha)
    source.unlink()
    return FileRef(sha, len(data))


def add(store: Store, key: str, when: datetime, label: str, files: dict[str, bytes] | None = None) -> Version:
    refs = {rel: blob(store, data) for rel, data in (files or {"f": label.encode()}).items()}
    return store.version(store.add_version(key, when, label, "sync", "{}", refs))


def test_each_file_is_stored_once(tmp_path):
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    with Store(tmp_path) as store:
        store.register(SaveSet("k", "0100aaaa0000b000", "save", "/nx2-flow/x/save"), now)
        big = bytes(range(256)) * 400
        first = add(store, "k", now - timedelta(hours=2), "v1", {"big.sav": big, "small": b"1"})
        second = add(store, "k", now - timedelta(hours=1), "v2", {"big.sav": big, "small": b"2"})
        assert len(list(store.objects_root.glob("*/*.gz"))) == 3  # big.sav once, both small ones
        assert store.blob_bytes(store.version_files(second.id)["big.sav"].sha256) == big
        assert second.files == 2 and second.bytes == len(big) + 1
        store.delete_version(first)
        removed, freed = store.collect_garbage()
        assert removed == 1 and freed > 0  # only v1's small file was no longer used
        assert store.blob_bytes(store.version_files(second.id)["small"].sha256) == b"2"


def test_retention_tiers(tmp_path):
    cfg = Config(keep_all_days=7, keep_daily_days=30, keep_weekly_weeks=0, keep_monthly_months=0, keep_min_versions=1)
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    with Store(tmp_path) as store:
        store.register(SaveSet("k", "0100aaaa0000b000", "save", "/nx2-flow/x/save"), now)
        for label, age in [("h1", timedelta(hours=1)), ("h2", timedelta(hours=2)), ("d3", timedelta(days=3)),
                           ("d10-late", timedelta(days=10)), ("d10-early", timedelta(days=10, hours=2)),
                           ("d40", timedelta(days=40))]:
            add(store, "k", now - age, label)
        reasons = {v.label: r for v in store.versions("k") if (r := why_kept(store.versions("k"), cfg, now).get(v.id))}
        assert reasons == {"h1": "newest", "h2": "recent", "d3": "recent", "d10-late": "daily"}
        assert [v.label for v in expired(store.versions("k"), cfg, now)] == ["d10-early", "d40"]
        report = prune(store, cfg, now, dry_run=True)
        assert len(report.removed) == 2 and len(store.versions("k")) == 6
        prune(store, cfg, now)
        assert [v.label for v in store.versions("k")] == ["h1", "h2", "d3", "d10-late"]


def test_retention_monthly(tmp_path):
    cfg = Config(keep_all_days=0, keep_daily_days=0, keep_weekly_weeks=0, keep_monthly_months=6, keep_min_versions=1)
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    with Store(tmp_path) as store:
        store.register(SaveSet("k", "0100aaaa0000b000", "save", "/nx2-flow/x/save"), now)
        for label, when in [("nov25", datetime(2026, 11, 25, 12)), ("nov20", datetime(2026, 11, 20, 12)),
                            ("oct05", datetime(2026, 10, 5, 12)), ("mar01", datetime(2026, 3, 1, 12))]:
            add(store, "k", when.replace(tzinfo=timezone.utc), label)
        prune(store, cfg, now)
        assert [v.label for v in store.versions("k")] == ["nov25", "oct05"]


def test_retention_keeps_minimum_when_all_old(tmp_path):
    cfg = Config(keep_all_days=30, keep_daily_days=0, keep_weekly_weeks=0, keep_monthly_months=0, keep_min_versions=3)
    now = datetime(2026, 12, 9, tzinfo=timezone.utc)
    with Store(tmp_path) as store:
        store.register(SaveSet("extra/x", None, "extra", "/x"), now)
        for age in (100, 200, 300, 400):
            add(store, "extra/x", now - timedelta(days=age), f"v{age}")
        prune(store, cfg, now)
        assert [v.label for v in store.versions("extra/x")] == ["v100", "v200", "v300"]


def test_pick_version(tmp_path):
    now = datetime(2026, 12, 9, tzinfo=timezone.utc)
    with Store(tmp_path) as store:
        store.register(SaveSet("extra/x", None, "extra", "/x"), now)
        add(store, "extra/x", now - timedelta(days=2), "2026-12-07_10-00-00")
        add(store, "extra/x", now - timedelta(days=1), "2026-12-08_10-00-00")
        add(store, "extra/x", now - timedelta(days=1, hours=-1), "2026-12-08_11-00-00")
        versions = store.versions("extra/x")
    assert pick_version(versions, "latest").label == "2026-12-08_11-00-00"
    assert pick_version(versions, "3").label == "2026-12-07_10-00-00"
    assert pick_version(versions, "2026-12-07").label == "2026-12-07_10-00-00"
    with pytest.raises(RestoreError):
        pick_version(versions, "2026-12-08")  # two match
    with pytest.raises(RestoreError):
        pick_version(versions, "9")
    with pytest.raises(RestoreError):
        pick_version([], "latest")


def test_register_moves_folders_when_the_name_arrives(tmp_path):
    now = datetime(2026, 12, 9, tzinfo=timezone.utc)
    save_set = SaveSet("0100aaaa0000b000/save", "0100aaaa0000b000", "save", "/nx2-flow/0100AAAA0000B000/save")
    with Store(tmp_path) as store:
        first = store.register(save_set, now)
        assert first == "[0100aaaa0000b000]/save"
        (store.current_path(first)).mkdir(parents=True)
        (store.current_path(first) / "f").write_text("x")
        store.set_title("0100aaaa0000b000", "Example: Game", "control data")
        second = store.register(save_set, now)
        assert second == "Example- Game [0100aaaa0000b000]/save"
        assert (store.current_path(second) / "f").read_text() == "x"
        assert not (tmp_path / "current" / "[0100aaaa0000b000]").exists()


def test_versions_of_0_1_are_converted(tmp_path):
    now = datetime(2026, 12, 9, tzinfo=timezone.utc)
    with Store(tmp_path) as store:
        store.register(SaveSet("k", "0100aaaa0000b000", "save", "/nx2-flow/x/save"), now)
        archive = store.archive_path("[0100aaaa0000b000]/save/v1.zip")
        archive.parent.mkdir(parents=True)
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("save0.sav", b"slot" * 10)
            z.writestr("sub/options.cfg", b"lang=en")
            z.writestr("_savekeeper.json", json.dumps({"title": "x"}))
        store.db.execute(
            "INSERT INTO versions (set_key, captured_at, label, reason, manifest, files, bytes, archive) "
            "VALUES ('k', ?, 'v1', 'sync', '{}', 2, 47, '[0100aaaa0000b000]/save/v1.zip')",
            (iso(now),),
        )
        store.db.commit()
        assert len(store.legacy_versions()) == 1
        assert store.convert_legacy() == 1
        version = store.versions("k")[0]
        files = store.version_files(version.id)
        assert set(files) == {"save0.sav", "sub/options.cfg"} and version.archive == ""
        assert store.blob_bytes(files["sub/options.cfg"].sha256) == b"lang=en"
        assert not store.legacy_versions() and not (tmp_path / "archive").exists()


def test_map_files_between_save_folders():
    user = "0123456789abcdef0123456789abcdef"
    ref = FileRef("0" * 64, 1)
    plain = {"save0.sav": ref, "sub/x": ref}
    assert set(map_files(plain, "save", "lfs-save", None, user)) == {f"{user}/save0.sav", f"{user}/sub/x"}
    per_user = {f"{user}/save0.sav": ref, "other/ignored": ref}
    assert set(map_files(per_user, "lfs-save", "save", user, None)) == {"save0.sav"}
    with pytest.raises(RestoreError):
        map_files(plain, "save", "lfs-save", None, None)


# ---------------------------------------------------------------------- notifications


def test_notify_targets_are_recognised():
    kinds = {
        "https://discord.com/api/webhooks/1/abc": "discord",
        "http://ha.local:8123/api/webhook/savekeeper": "homeassistant",
        "https://gotify.local/message?token=x": "gotify",
        "https://ntfy.sh/my-topic": "ntfy",
        "ntfy:https://push.example.org/topic": "ntfy",
        "https://example.org/hook": "json",
        "json:https://ntfy.example.org/x": "json",
    }
    assert {url: parse_target(url).kind for url in kinds} == kinds
    assert parse_target("ntfy:https://push.example.org/topic").url == "https://push.example.org/topic"


@pytest.fixture
def capture():
    received: list[tuple[str, dict]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.path, json.loads(body)))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", received
    server.shutdown()


def test_notifications_are_sent(capture):
    base, received = capture
    cfg = Config(
        notify_urls=[f"{base}/api/webhook/sk", f"ntfy:{base}/saves", f"json:{base}/hook", "http://127.0.0.1:1/down"],
        notify_on=["warnings"],
    )
    notifier = Notifier(cfg)
    assert notifier.send("backups", "t", "m") == []  # not asked for
    assert received == []
    errors = notifier.send("warnings", "Check a save", "It shrank", {"kind": "shrunk"})
    assert len(errors) == 1 and "127.0.0.1:1" in errors[0]  # one target down; the others still get it
    by_path = dict(received)
    assert by_path["/api/webhook/sk"] == {"title": "Check a save", "message": "It shrank", "event": "warnings",
                                          "data": {"kind": "shrunk"}, "source": "nx2-savekeeper"}
    assert by_path["/"]["topic"] == "saves" and by_path["/"]["title"] == "Check a save"
    assert by_path["/hook"]["event"] == "warnings"


# ---------------------------------------------------------------------- lock and health


def test_lock_is_exclusive(tmp_path):
    with DataLock(tmp_path):
        with pytest.raises(Busy):
            with DataLock(tmp_path):
                pass
    with DataLock(tmp_path):  # free again
        pass


def test_healthy():
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    assert not healthy({}, now, 30)[0]
    assert healthy({"heartbeat": iso(now - timedelta(seconds=40)), "state": "waiting"}, now, 30)[0]
    assert not healthy({"heartbeat": iso(now - timedelta(seconds=200)), "state": "waiting"}, now, 30)[0]
    assert healthy({"heartbeat": iso(now - timedelta(seconds=1800)), "state": "syncing"}, now, 30)[0]


def test_clean_title_from_a_file_name():
    assert clean_title("Fire-Emblem-Fortunes-Weave.nsp", from_file=True) == "Fire Emblem Fortunes Weave"
    assert clean_title("Pokemon Pokopia 2.0.1", from_file=True) == "Pokemon Pokopia"
    assert clean_title("Some_Game_v1.2.0 [0100AAAA0000B000].nsz", from_file=True) == "Some Game"
    assert clean_title("Example Adventure [0100AAAA0000B000][v0].nsp", from_file=True) == "Example Adventure"
    assert clean_title("Tony Hawk's Pro Skater 1 + 2", from_file=True) == "Tony Hawk's Pro Skater 1 + 2"
