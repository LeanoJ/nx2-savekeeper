"""Runs oled/sysmodule/main.cpp on this PC: a pretend console (tests/sysmodule_host) against the real server.

Time on the pretend console is virtual, so an hour of polling takes a moment. The console refuses to mount a
save while a game or the album runs, and fails the run if a read-only save was changed.
"""

import base64
import hashlib
import os
import random
import shutil
import socket
import struct
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import LFS, USER, free_port, make_config, start_server, write

from savekeeper import bridge
from savekeeper.backup import backup
from savekeeper.store import Store

TITLE = LFS.lower()
HERE = Path(__file__).parent
OWN = "4200534156454B50"
SECOND = "fedcba9876543210fedcba9876543210"  # a second made-up Switch 2 user
ACCOUNTS = "Anna=1:2,Ben=3:4"  # OLED profiles: nickname=account id
ANNA = "00000000000000010000000000000002"
BEN = "00000000000000030000000000000004"
PROFILES = (("Anna", USER), ("Ben", SECOND))
ANNA_FILES = {"0/progress.sav": b"progress-1" * 50, "caption.sav": b"caption"}  # as on the Switch 2
BEN_FILES = {"slot.sav": b"ben" * 30}
EQUAL = "gleich wie auf der Switch 2 - synchronisiert"
STORED = "hochgeladen, Switch 2 ausstehend"

pytestmark = pytest.mark.skipif(os.name == "nt" or not shutil.which("g++"), reason="needs g++ on Linux")


def packet(files):
    """The app's snapshot: SK01, files sorted by name, SHA-256 of all that at the end."""
    body = b"SK01"
    for name, data in sorted(files.items()):
        path = name.encode()
        body += struct.pack("<II", len(path), len(data)) + path + data
    return body + hashlib.sha256(body).digest()


@pytest.fixture(scope="session")
def service(tmp_path_factory):
    out = tmp_path_factory.mktemp("sysmodule") / "savekeeper-sync"
    source = os.environ.get("SYSMODULE_SOURCE", HERE.parent / "oled" / "sysmodule" / "main.cpp")
    # Network waits of 2 s instead of 60 s, so that a stuck server costs the tests little time.
    flags = ["-std=c++20", "-O1", "-DSK_IO_TIMEOUT_S=2", "-I", HERE / "sysmodule_host"]
    subprocess.run(["g++", *flags, source, "-o", out], check=True)
    return out


class Console:
    """The OLED: its SD card, its save slots and the service on it."""

    def __init__(self, service, home, url):
        self.service, self.home = service, home
        self.sd = home / "sdmc:"
        self.folder = self.sd / "switch" / "Savekeeper" / "sysmodule"
        self.flags = self.sd / "atmosphere" / "contents" / OWN / "flags"
        self.saves = home / "saves"
        self.url = url
        write(self.flags / "boot2.flag", b"")
        self.saves.mkdir(parents=True)
        self.configure()

    @staticmethod
    def config(url, profiles=PROFILES, active="1", interval=60, password=""):
        lines = [f"aktiv={active}", f"server={url}", f"passwort={password}", f"intervall={interval}"]
        return "\n".join(lines + [f"profil={uid} {name}" for name, uid in profiles]) + "\n"

    def configure(self, **options):
        write(self.folder / "config.ini", self.config(self.url, **options))

    def put(self, oled, files, root=None):
        for name, data in files.items():
            write((root or self.saves) / oled / TITLE / name, data)

    def later(self, tmp_path, at, saves=None, config=None):
        """Changes that happen on the console at a virtual time: progress in a game, an edited config.ini."""
        root = tmp_path / f"later-{at}"
        for oled, files in (saves or {}).items():
            self.put(oled, files, root / "saves")
        if config is not None:
            write(root / "sdmc:" / "switch" / "Savekeeper" / "sysmodule" / "config.ini", config)
        return f"{at}:{root}"

    def run(self, until, **env):
        env = {**os.environ, "SAVES": str(self.saves), "ACCOUNTS": ACCOUNTS, "UNTIL": str(until)} | {
            k: str(v) for k, v in env.items()
        }
        done = subprocess.run([self.service], cwd=self.home, env=env, capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stdout + done.stderr + self.log()
        return self.log()

    def log(self):
        path = self.folder / "log.txt"
        return path.read_text() if path.exists() else ""

    def mounts(self):
        path = self.home / "mounts.log"
        return path.read_text().split() if path.exists() else []

    def marker(self, oled, uid):
        return self.sd / "switch" / "Savekeeper" / f"{oled}-{uid}-{TITLE}.sha"

    def files(self, oled):
        root = self.saves / oled / TITLE
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def said(log, player, text):
    return log.count(f"{player} {TITLE}: {text}")


@pytest.fixture
def setup(service, client, console, tmp_path):
    """The real server with a Switch 2 backup of two users, and an OLED whose saves match it."""
    cfg, http = client
    write(console / "nx2-flow" / LFS / "lfs-save" / SECOND / "slot.sav", BEN_FILES["slot.sav"])
    switch = start_server("ttx", console)

    def snapshot():
        with Store(cfg.data_dir) as store:
            backup(make_config(switch, cfg.data_dir), store, force_fetch=True)

    def state(player):
        with Store(cfg.data_dir) as store:
            return bridge.compare(store, (player, TITLE)).state

    def oled_versions(player):
        with Store(cfg.data_dir) as store:
            return store.db.execute("SELECT COUNT(*) FROM oled_versions WHERE player=?", (player,)).fetchone()[0]

    snapshot()
    oled = Console(service, tmp_path / "oled", f"http://127.0.0.1:{http.port}")
    oled.put(ANNA, ANNA_FILES)
    oled.put(BEN, BEN_FILES)
    yield SimpleNamespace(
        oled=oled,
        http=http,
        snapshot=snapshot,
        state=state,
        versions=oled_versions,
        data=cfg.data_dir,
        switch_file=console / "nx2-flow" / LFS / "lfs-save" / USER / "caption.sav",
        tmp=tmp_path,
    )
    switch.stop()


@pytest.fixture
def old_server():
    """A server that does not know the mode "nur hochladen" and answers with the Switch 2 save.

    behaviour "silent" takes the whole upload and never answers, "stalled" stops reading after the head.
    """
    seen = []
    state = SimpleNamespace(behaviour="old", release=threading.Event())

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(("GET", self.path, self.headers, b""))
            self.reply(TITLE.encode() + b"\n")

        def do_POST(self):
            if state.behaviour == "stalled":
                state.release.wait(30)
                return
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(("POST", self.path, self.headers, body))
            if state.behaviour == "silent":
                state.release.wait(30)
                return
            self.reply(packet({"caption.sav": b"newer on the switch 2"}))

        def reply(self, data):
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        def server_bind(self):
            # A small window: when the server stops reading, the sender soon has nowhere to put its data.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            super().server_bind()

    server = Server(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_address[1]}", seen=seen, state=state)
    state.release.set()
    server.shutdown()
    server.server_close()


def test_uploads_after_a_game_for_both_profiles(setup):
    s, oled = setup, setup.oled
    mine = {**ANNA_FILES, "caption.sav": b"progress on the oled"}
    play = oled.later(s.tmp, 300, saves={ANNA: mine})
    # Boot, first round at 30 s. A game from 200 to 500 s (Anna saves at 300 s), the album from 700 to 800 s.
    log = oled.run(1000, GAME="200-500", ALBUM="700-800", PLAY=play)

    assert said(log, "Anna", EQUAL) == 1 and said(log, "Ben", EQUAL) == 1
    assert "Spiel laeuft - Spielstaende bleiben unberuehrt" in log and "Anwendung beendet" in log
    assert "Durchlauf (nach Spielende)" in log and "Album oder Homebrew-App offen - warte" in log
    assert said(log, "Anna", STORED) == 1
    assert log.index("Anwendung beendet") < log.index(f"Anna {TITLE}: {STORED}")
    # Ben did not play: after the first round her save is only read for its checksum, never sent again.
    assert log.count(f"Ben {TITLE}") == 1 and s.versions("Ben") == 1
    assert oled.mounts().count(f"{BEN}/{TITLE}") == 4 and oled.mounts().count(f"{ANNA}/{TITLE}") == 5
    assert "Durchlauf fertig: 2 Spielstaende gelesen, 1 neu hochgeladen" in log
    assert "Durchlauf fertig: 2 Spielstaende gelesen, 0 neu hochgeladen" in log

    assert s.state("Anna") == "oled" and s.state("Ben") == "equal"
    assert s.switch_file.read_bytes() == b"caption"
    assert oled.files(ANNA) == mine and oled.files(BEN) == BEN_FILES
    # The app's own checksum file, so that Savekeeper OLED knows this state is on the server.
    assert oled.marker(ANNA, USER).read_bytes() == hashlib.sha256(packet(mine)).digest()
    assert oled.marker(BEN, SECOND).read_bytes() == hashlib.sha256(packet(BEN_FILES)).digest()
    assert not list(oled.folder.glob("*.tmp")) and not (oled.folder / ".running").exists()


def test_uploads_on_the_interval_without_a_game(setup):
    s, oled = setup, setup.oled
    oled.configure(interval=15)
    mine = {**ANNA_FILES, "caption.sav": b"saved while the service slept"}
    log = oled.run(1000, PLAY=oled.later(s.tmp, 100, saves={ANNA: mine}))
    assert "Durchlauf (nach dem Start)" in log and "Durchlauf (Intervall)" in log
    assert log.index("Durchlauf (Intervall)") < log.index(f"Anna {TITLE}: {STORED}")
    assert s.state("Anna") == "oled"


def test_a_newer_switch_2_save_is_never_written(setup):
    s, oled = setup, setup.oled
    # Savekeeper OLED synced Anna. Then the Switch 2 moved on.
    url = f"/users/Anna/keeper/{USER}/{TITLE}"
    assert s.http("POST", url, packet(ANNA_FILES), {"X-Savekeeper": "keeper-v1"}) == b"EQUAL"
    s.switch_file.write_bytes(b"switch update")
    s.snapshot()
    assert s.state("Anna") == "switch"

    log = oled.run(100)
    assert said(log, "Anna", "Switch 2 ist neuer - OLED unveraendert") == 1
    assert oled.files(ANNA) == ANNA_FILES
    # The server confirmed this OLED state. The check file tells the app so, also when the last OLED copy
    # reached the server through uNSS and the app never ran for this game.
    assert oled.marker(ANNA, USER).read_bytes() == hashlib.sha256(packet(ANNA_FILES)).digest()
    assert s.state("Anna") == "switch" and s.versions("Anna") == 1
    # Nothing changed on the OLED, so the next start only reads the checksum and says nothing more.
    log = oled.run(100)
    assert said(log, "Anna", "Switch 2 ist neuer") == 1
    assert oled.mounts().count(f"{ANNA}/{TITLE}") == 3
    # The app still takes the copy over as before.
    assert b"switch update" in s.http("POST", url, packet(ANNA_FILES), {"X-Savekeeper": "keeper-v1"})


def test_a_game_new_to_the_switch_2_goes_up(setup):
    """Cleo plays a game on the OLED that only the others have on the Switch 2."""
    s, oled = setup, setup.oled
    cleo, mine = "00000000000000050000000000000006", {"cleo.sav": b"cleo" * 20}
    third = "00112233445566778899aabbccddeeff"
    with Store(s.data) as store, store.db:
        store.db.execute("INSERT INTO sync_profiles VALUES ('Cleo',?)", (third,))
    oled.configure(profiles=PROFILES + (("Cleo", third),))
    oled.put(cleo, mine)
    log = oled.run(100, ACCOUNTS=ACCOUNTS + ",Cleo=5:6")
    assert said(log, "Cleo", STORED) == 1 and s.versions("Cleo") == 1
    assert oled.marker(cleo, third).read_bytes() == hashlib.sha256(packet(mine)).digest()
    assert oled.files(cleo) == mine
    # Unchanged: not sent again.
    log = oled.run(100, ACCOUNTS=ACCOUNTS + ",Cleo=5:6")
    assert said(log, "Cleo", STORED) == 1 and s.versions("Cleo") == 1


def test_a_game_only_on_the_oled_is_backed_up(setup):
    """The Switch 2 doesn't have this game at all. Its OLED save still goes to the server, nothing comes back."""
    s, oled = setup, setup.oled
    other, mine = "0100aaaa0000c000", {"slot.dat": b"only here" * 10}
    write(oled.saves / ANNA / other / "slot.dat", mine["slot.dat"])
    write(oled.saves / ANNA / "0100aaaa0000d000.device", b"")  # not an account save
    log = oled.run(100)
    assert log.count(f"Anna {other}: nur auf der OLED - gesichert") == 1
    assert "0100aaaa0000d000" not in log
    with Store(s.data) as store:
        assert store.db.execute("SELECT COUNT(*) FROM oled_versions WHERE player='Anna' AND title=?", (other,)).fetchone()[0] == 1
    assert (oled.saves / ANNA / other / "slot.dat").read_bytes() == mine["slot.dat"]
    # Unchanged: only its checksum is read again.
    log = oled.run(100)
    assert log.count(f"Anna {other}") == 1


def test_an_old_server_cannot_hand_over_a_save(service, old_server, tmp_path):
    oled = Console(service, tmp_path / "oled", old_server.url + "/savekeeper/")
    oled.configure(profiles=PROFILES[:1], password="geheim")
    oled.put(ANNA, ANNA_FILES)
    log = oled.run(100)

    assert said(log, "Anna", "Switch 2 ist neuer - Antwort verworfen, OLED unveraendert") == 1
    assert oled.files(ANNA) == ANNA_FILES and not oled.marker(ANNA, USER).exists()
    (get, route, head, _), (post, path, sent, body) = old_server.seen
    assert (get, route) == ("GET", f"/savekeeper/users/Anna/keeper/{USER}")
    assert (post, path) == ("POST", f"{route}/{TITLE}")
    assert body == packet(ANNA_FILES)
    for headers in head, sent:
        assert headers["X-Savekeeper"] == "keeper-v1" and headers["X-Savekeeper-Mode"] == "upload-only"
        assert headers["Authorization"] == "Basic " + base64.b64encode(b"oled:geheim").decode()


@pytest.mark.parametrize("behaviour", ["silent", "stalled"])
def test_a_stuck_server_does_not_stop_the_service(service, old_server, tmp_path, behaviour):
    """Version 0.1.0 stood still on the OLED in its first upload. Every wait now has a time limit."""
    old_server.state.behaviour = behaviour
    oled = Console(service, tmp_path / "oled", old_server.url)
    oled.configure(profiles=PROFILES[:1])
    # More than the buffers on both ends hold, so that a server that stops reading really stops the upload.
    oled.put(ANNA, {**ANNA_FILES, "big.sav": random.Random(1).randbytes(6 << 20)})
    log = oled.run(400)  # the first round at 30 s, a retry 5 minutes later

    if behaviour == "silent":
        # The same problem twice is logged once.
        assert said(log, "Anna", "nicht hochgeladen - keine Antwort vom Server (Zeitlimit)") == 1
    else:
        assert said(log, "Anna", "nicht hochgeladen - Senden abgebrochen bei ") >= 1
        assert "Server nimmt nichts mehr an (Zeitlimit)" in log
    assert "Durchlauf (Wiederholung)" in log
    assert not oled.marker(ANNA, USER).exists() and not (oled.folder / "state.txt").exists()
    assert not (oled.folder / "upload.tmp").exists()


@pytest.mark.parametrize(
    "case, expected",
    [
        ("off", "aktiv=0 - Dienst beendet sich bis zum naechsten Neustart"),
        ("broken", "config.ini: Zeile 1: aktiv=1 oder aktiv=0 - Dienst beendet sich"),
        ("missing", "config.ini: Datei fehlt (Vorlage: config.example.ini) - Dienst beendet sich"),
        ("offline", "kein Netzwerk - neuer Versuch in 5 Minuten"),
    ],
)
def test_nothing_is_read_or_sent(service, old_server, tmp_path, case, expected):
    oled = Console(service, tmp_path / "oled", old_server.url)
    oled.put(ANNA, ANNA_FILES)
    env = {}
    if case == "off":
        oled.configure(active="0")
    elif case == "broken":
        oled.configure(active="vielleicht")
    elif case == "missing":
        (oled.folder / "config.ini").unlink()
    else:
        env["NO_NETWORK"] = 1
    log = oled.run(200, **env)
    assert expected in log
    assert not oled.mounts() and not old_server.seen


def test_switched_off_while_running(setup):
    s, oled = setup, setup.oled
    oled.configure(interval=15)
    off = oled.later(
        s.tmp, 100, saves={ANNA: {**ANNA_FILES, "caption.sav": b"not sent"}}, config=Console.config(oled.url, active="0")
    )
    log = oled.run(2000, PLAY=off)
    assert "aktiv=0 - pausiert" in log and "Durchlauf (Intervall)" not in log
    assert len(oled.mounts()) == 4 and s.versions("Anna") == 1


def test_the_example_config_is_valid(service, tmp_path):
    oled = Console(service, tmp_path / "oled", "http://192.0.2.1:8080")
    shutil.copy(HERE.parent / "oled" / "sysmodule" / "config.example.ini", oled.folder / "config.ini")
    log = oled.run(100, NO_NETWORK=1)
    assert "config.ini" not in log and "kein Netzwerk" in log


def test_an_unfinished_app_transfer_is_left_alone(setup):
    s, oled = setup, setup.oled
    write(Path(str(oled.marker(ANNA, USER)) + ".teil"), b"")
    log = oled.run(100, ACCOUNTS="Anna=1:2")
    assert said(log, "Anna", "Uebernahme der App nicht abgeschlossen (.teil)") == 1
    assert "Ben: Profil nicht auf der OLED" in log
    assert not oled.mounts() and s.versions("Anna") == 0


def crash(oled, phase, own=0, fatal=0, strikes=0):
    """What a run that died leaves behind: its marker, and the reports Atmosphere wrote."""
    write(oled.folder / ".running", f"0 {phase} 0")
    if strikes:
        write(oled.folder / ".crashes", str(strikes))
    for i in range(own):
        write(oled.sd / "atmosphere" / "crash_reports" / f"0000000{i}_{OWN.lower()}.log", b"")
    for i in range(fatal):
        write(oled.sd / "atmosphere" / "fatal_reports" / f"0000000{i}.log", b"")


@pytest.mark.parametrize(
    "phase, own, fatal, strikes",
    [(0, 1, 0, 0), (0, 0, 1, 0), (1, 0, 1, 1)],
    ids=["own crash at boot", "system crash at boot", "second system crash in a round"],
)
def test_crashes_switch_the_service_off(setup, phase, own, fatal, strikes):
    oled = setup.oled
    crash(oled, phase, own, fatal, strikes)
    log = oled.run(500)
    assert "Dienst schaltet sich ab" in log and "flags/boot2.flag.crashed in boot2.flag umbenennen" in log
    assert not (oled.flags / "boot2.flag").exists() and (oled.flags / "boot2.flag.crashed").exists()
    assert not oled.mounts() and not (oled.folder / ".running").exists()


def test_a_crash_in_a_round_pauses_the_service(setup):
    oled = setup.oled
    crash(oled, 1, own=1)
    log = oled.run(300)
    assert "Pause fuer 5 Minuten" in log and "Pause nach Absturz" in log
    assert not oled.mounts() and (oled.flags / "boot2.flag").exists()
    # It crashed again: a longer pause.
    crash(oled, 1, own=2)
    assert "Pause fuer 20 Minuten" in oled.run(300)
    assert not oled.mounts() and (oled.folder / ".crashes").read_text() == "2"
    # The pause ends while the service runs (5 minutes after the services opened). A finished round clears the count.
    (oled.folder / ".crashes").unlink()
    (oled.folder / "log.txt").unlink()
    crash(oled, 1, own=3)
    log = oled.run(400)
    assert log.index("Pause nach Absturz") < log.index("Durchlauf (nach dem Start)")
    assert said(log, "Anna", EQUAL) == 1 and not (oled.folder / ".crashes").exists()


def test_an_unfinished_run_without_reports_carries_on(setup):
    oled = setup.oled
    crash(oled, 1)
    log = oled.run(100)
    assert "letzter Lauf nicht beendet, keine neuen Berichte" in log
    assert said(log, "Anna", EQUAL) == 1
