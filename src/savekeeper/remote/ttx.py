"""nx2-flow's Transfer screen ("Receive files", TCP port 28302 by default).

The protocol is TTX1, from toronja's transfer-nx, as nx2-flow's menu/source/transfer.cpp serves it.
All numbers are little-endian.

Request:  "TTX1" (u32 0x31585454), op (u8), path length (u16), path (UTF-8, absolute, no "..")
Status:   0 for success; or 1, a text length (u16) and the text
PING  0:  status, free bytes (u64), total bytes (u64), text length (u16), text ("nx2-flow 0.7.5 switch2")
LIST  1:  status, count (u32), bytes (u32), then per entry: type (u8, 1 = folder), size (u64),
          mtime (u64, Unix seconds), name length (u16), name
PUT   2:  the client sends the size (u64) and the data; then status and CRC-32 (u32)
GET   3:  status, size (u64), the data, CRC-32 (u32)
DELETE 4: status
HASH  5:  status, size (u64), CRC-32 (u32)
MKDIR 6:  status (folders on the way are made too)

The console serves one connection at a time, so a session is kept short.
"""

from __future__ import annotations

import io
import posixpath
import socket
import struct
import zlib
from typing import BinaryIO

from savekeeper.remote.base import Entry, NotFound, Remote, RemoteError

MAGIC = 0x31585454
OP_PING, OP_LIST, OP_PUT, OP_GET, OP_DELETE, OP_HASH, OP_MKDIR = range(7)
_CHUNK = 1 << 20


class TtxRemote(Remote):
    protocol = "ttx"
    precise_mtime = True

    def __init__(self, host: str, port: int, timeout: float = 30.0, connect_timeout: float = 3.0):
        try:
            self.sock = socket.create_connection((host, port), timeout=connect_timeout)
            self.sock.settimeout(timeout)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError as exc:
            raise RemoteError(f"Transfer screen {host}:{port}: {exc}") from exc
        self.server = ""
        try:
            self.server = self.ping()
        except RemoteError:
            self.close()
            raise

    # ---------------------------------------------------------------- wire

    def _send(self, data: bytes) -> None:
        try:
            self.sock.sendall(data)
        except OSError as exc:
            raise RemoteError(f"connection lost: {exc}") from exc

    def _recv(self, count: int) -> bytes:
        buffer = bytearray()
        while len(buffer) < count:
            try:
                chunk = self.sock.recv(min(count - len(buffer), _CHUNK))
            except OSError as exc:
                raise RemoteError(f"connection lost: {exc}") from exc
            if not chunk:
                raise RemoteError("the console closed the connection")
            buffer += chunk
        return bytes(buffer)

    def _u16(self) -> int:
        return struct.unpack("<H", self._recv(2))[0]

    def _u32(self) -> int:
        return struct.unpack("<I", self._recv(4))[0]

    def _u64(self) -> int:
        return struct.unpack("<Q", self._recv(8))[0]

    def _request(self, op: int, path: str = "") -> None:
        raw = path.encode("utf-8")
        if len(raw) > 1024:
            raise RemoteError(f"path too long for the Transfer screen: {path}")
        self._send(struct.pack("<IBH", MAGIC, op, len(raw)) + raw)

    def _status(self, path: str = "") -> None:
        if self._recv(1)[0] == 0:
            return
        text = self._recv(self._u16()).decode("utf-8", "replace")
        if "No such file" in text or "not found" in text.lower():
            raise NotFound(f"{path}: {text}")
        raise RemoteError(f"{path}: {text}" if path else text)

    # ---------------------------------------------------------------- commands

    def ping(self) -> str:
        self._request(OP_PING)
        self._status()
        self._u64()  # free bytes
        self._u64()  # total bytes
        return self._recv(self._u16()).decode("utf-8", "replace")

    def list(self, path: str) -> list[Entry]:
        self._request(OP_LIST, path)
        self._status(path)
        count = self._u32()
        payload = self._recv(self._u32())
        entries = []
        offset = 0
        for _ in range(count):
            kind, size, mtime, length = struct.unpack_from("<BQQH", payload, offset)
            offset += 19
            name = payload[offset : offset + length].decode("utf-8", "replace")
            offset += length
            entries.append(Entry(name=name, is_dir=kind == 1, size=size, mtime=str(mtime)))
        return entries

    def download(self, path: str, out: BinaryIO) -> int:
        self._request(OP_GET, path)
        self._status(path)
        size = self._u64()
        left = size
        crc = 0
        while left:
            chunk = self._recv(min(left, _CHUNK))
            crc = zlib.crc32(chunk, crc)
            out.write(chunk)
            left -= len(chunk)
        sent = self._u32()
        if sent != crc:
            raise RemoteError(f"GET {path}: checksum mismatch ({crc:08x}, the console says {sent:08x})")
        return size

    def checksum(self, path: str) -> tuple[int, int]:
        """(size, CRC-32) of a file, computed on the console."""
        self._request(OP_HASH, path)
        self._status(path)
        size = self._u64()
        return size, self._u32()

    def upload(self, source: BinaryIO, size: int, path: str) -> None:
        self._request(OP_PUT, path)
        self._send(struct.pack("<Q", size))
        crc = 0
        left = size
        try:
            while left:
                chunk = source.read(min(left, _CHUNK))
                if not chunk:
                    raise RemoteError(f"PUT {path}: the local file ended early")
                crc = zlib.crc32(chunk, crc)
                self.sock.sendall(chunk)
                left -= len(chunk)
        except OSError as exc:
            # The console may have refused the file and hung up: its reason, if it sent one.
            self._status(path)
            raise RemoteError(f"PUT {path}: connection lost: {exc}") from exc
        self._status(path)
        written = self._u32()
        if written != crc:
            raise RemoteError(f"PUT {path}: checksum mismatch ({crc:08x}, the console wrote {written:08x})")

    def mkdirs(self, path: str) -> None:
        self._request(OP_MKDIR, path)
        self._status(path)

    def delete(self, path: str) -> None:
        self._request(OP_DELETE, path)
        self._status(path)

    def rename(self, old: str, new: str) -> None:
        # TTX1 has no rename: copy, then delete the old one.
        data = self.read_bytes(old)
        self.mkdirs(posixpath.dirname(new) or "/")
        self.upload(io.BytesIO(data), len(data), new)
        self.delete(old)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass
