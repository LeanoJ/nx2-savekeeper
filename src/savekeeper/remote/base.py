"""What the console offers, whichever way it is reached (FTP or nx2-flow's Transfer screen)."""

from __future__ import annotations

import io
import posixpath
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import BinaryIO


@dataclass(frozen=True)
class Entry:
    """One name in a folder on the SD card."""

    name: str
    is_dir: bool
    size: int = 0
    # A key to tell whether a file changed. Unix seconds where the protocol gives them; with plain
    # FTP LIST only what the listing shows ("Dec  8 23:55"), so to the minute at best.
    mtime: str = ""


class RemoteError(Exception):
    """The console refused a request or the connection broke."""


class NotFound(RemoteError):
    """The path isn't on the SD card."""


def join(*parts: str) -> str:
    """A console path: always absolute, always with forward slashes."""
    path = posixpath.join("/", *[p.strip("/") for p in parts if p and p != "/"])
    return path if path.startswith("/") else "/" + path


class Remote(ABC):
    protocol = "?"
    # True when a file's mtime is exact to the second, so that an unchanged size and mtime can be
    # trusted to mean an unchanged file.
    precise_mtime = False

    @abstractmethod
    def list(self, path: str) -> list[Entry]: ...

    @abstractmethod
    def download(self, path: str, out: BinaryIO) -> int:
        """Write the file to `out`; return the number of bytes."""

    @abstractmethod
    def upload(self, source: BinaryIO, size: int, path: str) -> None:
        """Write `size` bytes from `source` to `path`, replacing what is there."""

    @abstractmethod
    def mkdirs(self, path: str) -> None: ...

    @abstractmethod
    def rename(self, old: str, new: str) -> None: ...

    @abstractmethod
    def delete(self, path: str) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    def walk(self, root: str) -> dict[str, Entry]:
        """Every file under `root`, by its path relative to `root` (with forward slashes)."""
        found: dict[str, Entry] = {}
        pending = [""]
        while pending:
            rel = pending.pop()
            for entry in self.list(join(root, rel)):
                if entry.name in (".", ".."):
                    continue
                child = f"{rel}/{entry.name}" if rel else entry.name
                if entry.is_dir:
                    pending.append(child)
                else:
                    found[child] = entry
        return found

    def read_bytes(self, path: str) -> bytes:
        buffer = io.BytesIO()
        self.download(path, buffer)
        return buffer.getvalue()

    def __enter__(self) -> Remote:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
