"""Runs oled/main.cpp on this PC: a pretend save slot (tests/oled_host) against the real server."""

import hashlib
import os
import random
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import LFS, USER, make_config, start_server
from test_oled_sysmodule import packet

from savekeeper import bridge
from savekeeper.backup import backup
from savekeeper.store import Store

TITLE = LFS.lower()
HERE = Path(__file__).parent
BLOCK = 0x4000
# The Inner World - The Last Wind Monk: both files together are exactly as large as the journal.
JOURNAL = 30 * BLOCK
SAVE = "SaveData/saveFile-1.tiw2"
SETTINGS = "Settings/settings.tiw2"

pytestmark = pytest.mark.skipif(
    os.name == "nt" or not shutil.which("g++") or not shutil.which("curl"), reason="needs g++ and curl on Linux"
)


def noise(seed, blocks):
    return random.Random(seed).randbytes(blocks * BLOCK)


@pytest.fixture(scope="session")
def app(tmp_path_factory):
    out = tmp_path_factory.mktemp("oled") / "savekeeper-oled"
    source = os.environ.get("OLED_SOURCE", HERE.parent / "oled" / "main.cpp")
    subprocess.run(["g++", "-std=c++20", "-O1", "-I", HERE / "oled_host", source, "-o", out], check=True)
    return out


class Oled:
    def __init__(self, app, home, url):
        self.app, self.home, self.slot = app, home, home / "slot"
        self.sd = home / "sdmc:" / "switch" / "Savekeeper"
        self.sd.mkdir(parents=True)
        (self.sd / "config.txt").write_text(f"{url}\nAnna\n{USER}\n")

    def start(self, cut_after=0, journal=JOURNAL):
        env = {**os.environ, "SLOT": str(self.slot), "PLAYER": "Anna", "TITLE": TITLE, "JOURNAL": str(journal)}
        run = subprocess.run([self.app], cwd=self.home, env={**env, "CUT_AFTER": str(cut_after)}, capture_output=True, text=True)
        assert run.returncode == (9 if cut_after else 0), run.stdout + run.stderr
        shutil.rmtree(self.home / "save:", ignore_errors=True)
        return next((line.split(" ... ")[1] for line in run.stdout.splitlines() if line.startswith(TITLE)), run.stdout)

    def files(self):
        return {p.relative_to(self.slot).as_posix(): p.read_bytes() for p in self.slot.rglob("*") if p.is_file()}

    def write(self, files):
        for name, data in files.items():
            (self.slot / name).parent.mkdir(parents=True, exist_ok=True)
            (self.slot / name).write_bytes(data)

    def pending(self):
        return list(self.sd.glob("*.teil"))


@pytest.fixture
def setup(app, client, console, tmp_path):
    cfg, http = client
    server = start_server("ttx", console)
    user = console / "nx2-flow" / LFS / "lfs-save" / USER

    def play(files):
        """New progress on the Switch 2, backed up."""
        shutil.rmtree(user, ignore_errors=True)
        for name, data in files.items():
            (user / name).parent.mkdir(parents=True, exist_ok=True)
            (user / name).write_bytes(data)
        with Store(cfg.data_dir) as store:
            backup(make_config(server, cfg.data_dir), store, force_fetch=True)

    home = tmp_path / "oled"
    home.mkdir()
    oled = Oled(app, home, f"http://127.0.0.1:{http.port}")
    oled.state = lambda: _state(cfg)
    yield oled, play
    server.stop()


def _state(cfg):
    with Store(cfg.data_dir) as store:
        return bridge.compare(store, ("Anna", TITLE)).state


def test_save_as_large_as_the_journal(setup):
    oled, play = setup
    first = {SAVE: noise(1, 28), SETTINGS: noise(2, 2)}
    play(first)
    assert oled.start() == "Uebernommen und geprueft"
    assert oled.files() == first and oled.state() == "equal" and not oled.pending()
    assert oled.start() == "Synchronisiert"
    # Later progress on the Switch 2 replaces the same-sized files in one transaction.
    second = {SAVE: noise(3, 28), SETTINGS: noise(4, 2)}
    play(second)
    assert oled.start() == "Uebernommen und geprueft"
    assert oled.files() == second and oled.state() == "equal"


@pytest.mark.parametrize("cut", [1, 2, 3])
def test_power_cut_while_filling_an_empty_slot(setup, cut):
    oled, play = setup
    first = {SAVE: noise(1, 28), SETTINGS: noise(2, 2)}
    play(first)
    oled.start(cut_after=cut)
    assert oled.pending()
    # Even if the Switch 2 moved on meanwhile, the half save isn't mistaken for progress.
    second = {SAVE: noise(3, 28), SETTINGS: first[SETTINGS]}
    play(second)
    assert oled.start() == "Uebernommen und geprueft"
    assert oled.files() == second and not oled.pending()


def test_progress_after_a_power_cut_is_kept(setup):
    oled, play = setup
    play({SAVE: noise(1, 28), SETTINGS: noise(2, 2)})
    oled.start(cut_after=1)
    mine = {SAVE: noise(5, 28), SETTINGS: noise(2, 2)}
    oled.write(mine)
    assert oled.start() == "Konflikt - Stand bleibt erhalten"
    assert oled.files() == mine


def test_unknown_progress_is_never_replaced(setup):
    oled, play = setup
    play({SAVE: noise(1, 28), SETTINGS: noise(2, 2)})
    mine = {SAVE: noise(6, 28), SETTINGS: noise(7, 2)}
    oled.write(mine)
    assert oled.start() == "Konflikt - Stand bleibt erhalten"
    assert oled.files() == mine


def test_update_beyond_the_journal_leaves_progress_alone(setup):
    oled, play = setup
    first = {f"slot{i}.sav": noise(i, 12) for i in range(4)}
    play(first)
    assert oled.start() == "Uebernommen und geprueft"
    play({f"slot{i}.sav": noise(i + 10, 12) for i in range(4)})
    assert oled.start().startswith("Speichern fehlgeschlagen (Fehler 2002-")
    assert oled.files() == first
    assert oled.start(journal=64 * BLOCK) == "Uebernommen und geprueft"


def test_many_small_and_empty_files(setup):
    oled, play = setup
    files = {f"a/b{i % 7}/{i}.dat": noise(i, 1)[: i * 37] for i in range(1, 120)} | {"zero.dat": b""}
    play(files)
    assert oled.start(journal=8 * BLOCK) == "Uebernommen und geprueft"
    assert oled.files() == files


def test_every_profile_in_one_run(app, client, console, tmp_path):
    """Anna, Ben and Cleo share the OLED. One start of the app handles each of them, no config edits."""
    cfg, http = client
    ben, cleo = "fedcba9876543210fedcba9876543210", "00112233445566778899aabbccddeeff"
    mine = {"slot.sav": b"ben" * 30}
    (console / "nx2-flow" / "games" / f"Platformer [{LFS}][v0].nsp").write_bytes(b"package")
    server = start_server("ttx", console)
    switch = make_config(server, cfg.data_dir)
    switch.unss_enabled = True

    def snapshot():
        with Store(cfg.data_dir) as store:
            backup(switch, store, force_fetch=True, foreground=True)

    snapshot()
    with Store(cfg.data_dir) as store, store.db:
        store.db.execute("INSERT INTO sync_profiles VALUES ('Ben',?)", (ben,))
    home = tmp_path / "oled"
    sd = home / "sdmc:" / "switch" / "Savekeeper"
    (sd / "sysmodule").mkdir(parents=True)
    # Anna as before. Ben in config.txt as well, Cleo only in the service's config.ini.
    (sd / "config.txt").write_text(f"http://127.0.0.1:{http.port}\r\nAnna\r\n{USER}\r\n\r\nprofil={ben} Ben\r\n")
    (sd / "sysmodule" / "config.ini").write_text(
        f"aktiv=1\nserver=http://127.0.0.1:{http.port}\nprofil={USER} Anna\nprofil={cleo} Cleo\nprofil={ben} Anna\n"
    )
    slots = home / "slots"
    (slots / ("0" * 15 + "3" + "0" * 15 + "4")).mkdir(parents=True)
    (slots / ("0" * 15 + "3" + "0" * 15 + "4") / "slot.sav").write_bytes(mine["slot.sav"])
    env = {**os.environ, "SLOTS": str(slots), "ACCOUNTS": "Anna=1:2,Ben=3:4", "TITLE": TITLE, "JOURNAL": str(JOURNAL)}

    def start():
        run = subprocess.run([app], cwd=home, env=env, capture_output=True, text=True)
        assert run.returncode == 0, run.stdout + run.stderr
        return run.stdout

    try:
        out = start()
        assert "--- Anna ---" in out and "--- Ben ---" in out and "--- Cleo ---" in out
        assert out.index("--- Anna ---") < out.index("--- Ben ---") < out.index("--- Cleo ---")
        # Anna's empty slot is filled from the Switch 2.
        anna = out[out.index("--- Anna ---") : out.index("--- Ben ---")]
        assert f"{TITLE} ... Uebernommen und geprueft" in anna
        assert (slots / ("0" * 15 + "1" + "0" * 15 + "2") / "caption.sav").read_bytes() == b"caption"
        # Ben has no folder on the Switch 2 yet: his OLED save goes up and stays as it is.
        ben_part = out[out.index("--- Ben ---") : out.index("--- Cleo ---")]
        assert f"{TITLE} ... OLED gesichert, Switch 2 ausstehend" in ben_part
        assert (sd / f"{'0' * 15}3{'0' * 15}4-{ben}-{TITLE}.sha").read_bytes() == hashlib.sha256(packet(mine)).digest()
        # Cleo has no profile on this OLED. That is reported and stops nobody.
        assert "Cleo: OLED-Profil fehlt oder ist nicht eindeutig" in out
        assert "passt nicht zu einem anderen Profil - uebersprungen" in out

        # The next backup creates Ben's folder on the Switch 2. Then the app finds both sides equal.
        snapshot()
        assert (console / "nx2-flow" / LFS / "lfs-save" / ben / "slot.sav").read_bytes() == mine["slot.sav"]
        out = start()
        assert out.count(f"{TITLE} ... Synchronisiert") == 2
    finally:
        server.stop()
