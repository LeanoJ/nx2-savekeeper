"""A stand-in for nx2-flow's Transfer screen (TTX1) that serves a folder on this machine.

Like the console, it serves one connection at a time. Every request is recorded in `ops`, so a
test can check that a backup never wrote anything."""

from __future__ import annotations

import socket
import socketserver
import struct
import threading
import zlib
from pathlib import Path

MAGIC = 0x31585454
OPS = {0: "PING", 1: "LIST", 2: "PUT", 3: "GET", 4: "DELETE", 5: "HASH", 6: "MKDIR"}


def _recv(sock: socket.socket, count: int) -> bytes | None:
    buffer = bytearray()
    while len(buffer) < count:
        chunk = sock.recv(count - len(buffer))
        if not chunk:
            return None
        buffer += chunk
    return bytes(buffer)


def _error(text: str) -> bytes:
    raw = text.encode()
    return b"\x01" + struct.pack("<H", len(raw)) + raw


class _Handler(socketserver.BaseRequestHandler):
    server: FakeTransferScreen

    def handle(self) -> None:
        sock = self.request
        while True:
            head = _recv(sock, 7)
            if head is None:
                return
            magic, op, length = struct.unpack("<IBH", head)
            if magic != MAGIC:
                return
            path = (_recv(sock, length) or b"").decode()
            self.server.ops.append((OPS.get(op, str(op)), path))
            if not path.startswith("/") and op != 0 or ".." in path.split("/"):
                sock.sendall(_error("bad path"))
                continue
            local = self.server.root / path.lstrip("/")
            if not self.serve(sock, op, path, local):
                return

    def serve(self, sock: socket.socket, op: int, path: str, local: Path) -> bool:
        if op == 0:
            text = b"nx2-flow 0.7.5 fake"
            sock.sendall(b"\x00" + struct.pack("<QQH", 1 << 30, 1 << 34, len(text)) + text)
        elif op == 1:
            if not local.is_dir():
                sock.sendall(_error("No such file or directory"))
                return True
            payload = bytearray()
            children = sorted(local.iterdir())
            for child in children:
                stat = child.stat()
                name = child.name.encode()
                payload += struct.pack("<BQQH", 1 if child.is_dir() else 0, 0 if child.is_dir() else stat.st_size,
                                       int(stat.st_mtime), len(name)) + name
            sock.sendall(b"\x00" + struct.pack("<II", len(children), len(payload)) + bytes(payload))
        elif op == 2:
            size = struct.unpack("<Q", _recv(sock, 8) or b"\0" * 8)[0]
            if self.server.read_only:
                sock.sendall(_error("writing is off"))
                return False  # the console hangs up after refusing
            data = _recv(sock, size) or b""
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(data)
            sock.sendall(b"\x00" + struct.pack("<I", zlib.crc32(data)))
        elif op == 3:
            if not local.is_file():
                sock.sendall(_error("No such file or directory"))
                return True
            data = local.read_bytes()
            sock.sendall(b"\x00" + struct.pack("<Q", len(data)) + data + struct.pack("<I", zlib.crc32(data)))
        elif op == 4:
            if not local.is_file():
                sock.sendall(_error("No such file or directory"))
                return True
            local.unlink()
            sock.sendall(b"\x00")
        elif op == 5:
            if not local.is_file():
                sock.sendall(_error("No such file or directory"))
                return True
            data = local.read_bytes()
            sock.sendall(b"\x00" + struct.pack("<QI", len(data), zlib.crc32(data)))
        elif op == 6:
            local.mkdir(parents=True, exist_ok=True)
            sock.sendall(b"\x00")
        else:
            sock.sendall(_error("unknown op"))
        return True


class FakeTransferScreen(socketserver.TCPServer):
    allow_reuse_address = True

    def __init__(self, root: Path, read_only: bool = False):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.root = Path(root)
        self.read_only = read_only
        self.ops: list[tuple[str, str]] = []
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return self.server_address[1]

    def start(self) -> FakeTransferScreen:
        self.thread.start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()

    def writes(self) -> list[tuple[str, str]]:
        return [op for op in self.ops if op[0] in ("PUT", "DELETE", "MKDIR")]
