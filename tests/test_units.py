"""Parts that need no console."""

from __future__ import annotations

import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from savekeeper.config import Config, ConfigError
from savekeeper.daemon import healthy
from savekeeper.discover import clean_title
from savekeeper.lock import Busy, DataLock
from savekeeper.remote.base import join
from savekeeper.remote.ftp import parse_list_line
from savekeeper.restore import RestoreError, pick_version
from savekeeper.retention import expired, prune
from savekeeper.store import SaveSet, Store, Version, iso, safe_name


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
    assert (cfg.ftp_port, cfg.ttx_port, cfg.retention_days, cfg.keep_min_versions) == (6700, 28302, 30, 3)
    assert cfg.data_dir == Path("/data")


def test_config_values():
    cfg = Config.from_env(
        {"SWITCH_HOST": "h", "RETENTION_DAYS": "7", "PROTOCOL": "TTX", "EXTRA_PATHS": "/switch/JKSV, /a/b ", "INCLUDE_DONOR_SAVES": "no"}
    )
    cfg.validate()
    assert cfg.retention_days == 7 and cfg.protocol == "ttx" and not cfg.include_donor_saves
    assert cfg.extra_paths == ["/switch/JKSV", "/a/b"]


@pytest.mark.parametrize(
    "env",
    [{}, {"SWITCH_HOST": "h", "PROTOCOL": "smb"}, {"SWITCH_HOST": "h", "EXTRA_PATHS": "relative"}],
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


# ---------------------------------------------------------------------- versions and retention


def add(store: Store, key: str, when: datetime, label: str) -> Version:
    archive = f"set/{label}.zip"
    path = store.archive_path(archive)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("f", label)
    version_id = store.add_version(key, when, label, "sync", label, 1, 10, archive)
    return next(v for v in store.versions(key) if v.id == version_id)


def test_retention_keeps_recent_and_minimum(tmp_path):
    cfg = Config(retention_days=30, keep_min_versions=3)
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    with Store(tmp_path) as store:
        store.register(SaveSet("k", "0100aaaa0000b000", "save", "/nx2-flow/x/save"), now)
        ages = [1, 2, 10, 40, 50, 60]  # days
        for age in ages:
            add(store, "k", now - timedelta(days=age), f"v{age}")
        going = expired(store.versions("k"), cfg, now)
        assert [v.label for v in going] == ["v40", "v50", "v60"]
        report = prune(store, cfg, now, dry_run=True)
        assert len(report.removed) == 3 and len(store.versions("k")) == 6
        report = prune(store, cfg, now)
        assert [v.label for v in store.versions("k")] == ["v1", "v2", "v10"]
        assert not store.archive_path("set/v40.zip").exists()
        assert store.archive_path("set/v1.zip").exists()


def test_retention_keeps_minimum_when_all_old(tmp_path):
    cfg = Config(retention_days=30, keep_min_versions=3)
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
        version = add(store, save_set.key, now, "v1")
        store.db.execute("UPDATE versions SET archive = ? WHERE id = ?", (f"{first}/v1.zip", version.id))
        store.archive_path(f"{first}/v1.zip").parent.mkdir(parents=True)
        store.archive_path("set/v1.zip").rename(store.archive_path(f"{first}/v1.zip"))
        store.set_title("0100aaaa0000b000", "Example: Game", "control data")
        second = store.register(save_set, now)
        assert second == "Example- Game [0100aaaa0000b000]/save"
        assert (store.current_path(second) / "f").read_text() == "x"
        assert not (tmp_path / "current" / "[0100aaaa0000b000]").exists()
        assert store.versions(save_set.key)[0].archive == f"{second}/v1.zip"
        assert store.archive_path(f"{second}/v1.zip").exists()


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
