from __future__ import annotations

import http.client
import os
import socket
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fake_ttx import FakeTransferScreen
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.ioloop import IOLoop
from pyftpdlib.servers import FTPServer

from savekeeper.backup import backup
from savekeeper.config import Config
from savekeeper.store import Store
from savekeeper.web.server import start_web

OOT = "0400486024DEC000"  # started with the game loader; named from its package's file name
LFS = "0100AAAA0000B000"  # started through LayeredFS; named from layered-log.txt
DONOR = "0100CCCC0000D000"  # the LayeredFS donor; named from the donor line
THIRD = "0100EEEE0000F000"  # keeps a saves/ folder; named from a package in games/
FOURTH = "0100FFFF00001000"  # named from games/<folder>/info.txt
EMPTY = "0100999900001000"  # an empty save folder
USER = "0123456789abcdef0123456789abcdef"  # a made-up user folder


def write(path: Path, data: bytes | str, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def touch_later(path: Path, seconds: int = 120) -> None:
    """Move a file's time forward, as a later save would."""
    stat = path.stat()
    os.utime(path, (stat.st_atime + seconds, stat.st_mtime + seconds))


@pytest.fixture
def console(tmp_path: Path) -> Path:
    """An SD card as nx2-flow lays it out."""
    root = tmp_path / "sd"
    flow = root / "nx2-flow"
    old = time.time() - 3600
    write(flow / "menu.cfg", "view=1\n")
    write(flow / OOT / "save" / "save0.sav", b"oot-slot-0" * 100, old)
    write(flow / OOT / "save" / "options.cfg", b"lang=en", old)
    write(flow / OOT / "log.txt", f"[game] sdmc:/nx2-flow/games/Example Adventure [{OOT}][v0].nsp: the game {OOT}, 3 parts\nmore\n")
    write(flow / LFS / "lfs-save" / USER / "0" / "progress.sav", b"progress-1" * 50, old)
    write(flow / LFS / "lfs-save" / USER / "caption.sav", b"caption", old)
    write(flow / LFS / "lfs-save" / USER / "0" / "progress.sav.ttpart", b"half", old)
    write(
        flow / LFS / "layered-log.txt",
        f"Example Platformer ({LFS}), version 1.0.0\n[lfs] the donor: {DONOR}, Example Host Game (runs as {LFS})\n",
    )
    write(root / "nx2" / ".donor-saves" / DONOR / "host.dat", b"host-save", old)
    write(flow / THIRD / "saves" / "slot1.bin", b"third" * 10, old)
    write(flow / FOURTH / "save" / "data.bin", b"fourth", old)
    (flow / EMPTY / "save").mkdir(parents=True)
    (flow / EMPTY / "not-a-save").mkdir()
    write(flow / "games" / f"Example Racer [{THIRD}][v65536].nsp", b"")
    write(flow / "games" / "fourth" / "info.txt", f"title_id={FOURTH}\ntitle=Example Puzzle\n")
    return root


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@dataclass
class Server:
    kind: str  # "ttx", "ftp-mlsd" or "ftp-list"
    port: int
    ops: list = field(default_factory=list)
    stop: object = None

    @property
    def protocol(self) -> str:
        return "ttx" if self.kind == "ttx" else "ftp"

    def writes(self) -> list:
        names = ("PUT", "DELETE", "MKDIR") if self.kind == "ttx" else ("STOR", "DELE", "MKD", "RNFR", "RNTO", "RMD", "APPE")
        return [op for op in self.ops if op[0] in names]


def start_ftp(root: Path, mlsd: bool) -> Server:
    authorizer = DummyAuthorizer()
    authorizer.add_anonymous(str(root), perm="elradfmwMT")
    ops: list = []

    class Handler(FTPHandler):
        def pre_process_command(self, line, cmd, arg):
            ops.append((cmd, arg))
            return super().pre_process_command(line, cmd, arg)

    if not mlsd:
        Handler.proto_cmds = {k: v for k, v in FTPHandler.proto_cmds.items() if k not in ("MLSD", "MLST")}
    Handler.authorizer = authorizer
    Handler.banner = "nx2-flow fake ftp"
    if os.name == "nt":
        # Each LIST or RETR opens a fresh loopback connection. Keep passive
        # listeners outside Windows' default client port pool on repeated runs.
        Handler.passive_ports = range(20000, 40000)
    # A previous fixture's shutdown must never close another server's sockets.
    server = FTPServer(("127.0.0.1", 0), Handler, ioloop=IOLoop())
    stopped = threading.Event()

    def serve() -> None:
        try:
            while not stopped.is_set():
                server.serve_forever(timeout=0.05, blocking=False, handle_exit=False)
        finally:
            server.close_all()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    def stop() -> None:
        stopped.set()
        thread.join(timeout=3)
        assert not thread.is_alive()

    return Server("ftp-mlsd" if mlsd else "ftp-list", server.address[1], ops, stop)


def start_server(kind: str, root: Path) -> Server:
    if kind == "ttx":
        fake = FakeTransferScreen(root).start()
        return Server("ttx", fake.port, fake.ops, fake.stop)
    return start_ftp(root, mlsd=kind == "ftp-mlsd")


@pytest.fixture(params=["ttx", "ftp-mlsd", "ftp-list"])
def server(request, console: Path):
    running = start_server(request.param, console)
    yield running
    running.stop()


def make_config(server: Server, data_dir: Path) -> Config:
    closed = free_port()
    return Config(
        host="127.0.0.1",
        ftp_port=server.port if server.protocol == "ftp" else closed,
        ttx_port=server.port if server.protocol == "ttx" else closed,
        protocol=server.protocol,
        data_dir=data_dir,
        poll_seconds=5,
        connect_timeout=2.0,
        timeout=10.0,
    )


@pytest.fixture
def cfg(server: Server, tmp_path: Path) -> Config:
    return make_config(server, tmp_path / "data")


@pytest.fixture
def store(cfg: Config):
    with Store(cfg.data_dir) as opened:
        yield opened


@pytest.fixture
def web(console, tmp_path):
    ftp = start_server("ftp-mlsd", console)
    try:
        cfg = make_config(ftp, tmp_path / "data")
        # Bind atomically. Passive FTP connections can reuse a preselected port.
        cfg.web_port = 0
        with Store(cfg.data_dir) as store:
            backup(cfg, store)
        with start_web(cfg, host="127.0.0.1") as server:
            cfg.web_port = server.server_port
            try:
                yield cfg, f"http://127.0.0.1:{cfg.web_port}", ftp
            finally:
                server.shutdown()
    finally:
        ftp.stop()


@pytest.fixture
def client(tmp_path):
    cfg = Config(data_dir=tmp_path / "web", web_port=0, unss_enabled=True)
    cfg.data_dir.mkdir(exist_ok=True)
    server = start_web(cfg, host="127.0.0.1")

    def request(method, url, body=None, headers=None, status=200):
        with_connection = http.client.HTTPConnection(*server.server_address, timeout=10)
        try:
            with_connection.request(method, url, body, headers or {})
            response = with_connection.getresponse()
            raw = response.read()
            assert response.status == status, (url, raw)
            return raw
        finally:
            with_connection.close()

    request.port = server.server_port
    yield cfg, request
    server.shutdown()
    server.server_close()
