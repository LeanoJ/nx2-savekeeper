"""The console's FTP program (port 6700 by default)."""

from __future__ import annotations

import ftplib
import re
from typing import BinaryIO

from savekeeper.remote.base import Entry, NotFound, Remote, RemoteError

# "-rw-r--r-- 1 switch switch    48 Dec  7 11:31 game.cfg" and "drwxr-xr-x 1 switch switch 0 Jan  1  2026 save"
_LIST_LINE = re.compile(
    r"^(?P<kind>[-dlbcps])[-rwxsStT]{9}\S*\s+\d+\s+\S+\s+\S+\s+(?P<size>\d+)\s+"
    r"(?P<date>[A-Za-z]{3}\s+\d{1,2}\s+(?:\d{1,2}:\d{2}|\d{4}))\s(?P<name>.+)$"
)
_NOT_IMPLEMENTED = ("500", "501", "502", "504")


def parse_list_line(line: str) -> Entry | None:
    """One line of a Unix-style LIST reply, or None for a line that isn't a file or folder."""
    match = _LIST_LINE.match(line.rstrip("\r\n"))
    if not match:
        return None
    kind = match["kind"]
    if kind not in "-d":
        return None  # links and devices: not saves
    date = " ".join(match["date"].split())
    return Entry(name=match["name"], is_dir=kind == "d", size=int(match["size"]), mtime=date)


def _code(exc: BaseException) -> str:
    return str(exc)[:3]


class FtpRemote(Remote):
    protocol = "ftp"

    def __init__(self, host: str, port: int, user: str = "anonymous", password: str = "", timeout: float = 30.0):
        self.ftp = ftplib.FTP(timeout=timeout, encoding="utf-8")
        try:
            self.ftp.connect(host, port)
            self.ftp.login(user or "anonymous", password or "")
            self.ftp.voidcmd("TYPE I")
        except (OSError, ftplib.Error) as exc:
            self._close_quietly()
            raise RemoteError(f"FTP {host}:{port}: {exc}") from exc
        self._mlsd: bool | None = None  # None: not tried yet
        self.precise_mtime = False

    def list(self, path: str) -> list[Entry]:
        if self._mlsd is not False:
            try:
                entries = self._list_mlsd(path)
                self._mlsd = True
                self.precise_mtime = True
                return entries
            except ftplib.error_perm as exc:
                if _code(exc) in _NOT_IMPLEMENTED:
                    self._mlsd = False
                elif _code(exc) == "550":
                    raise NotFound(path) from exc
                else:
                    raise RemoteError(f"MLSD {path}: {exc}") from exc
            except (OSError, ftplib.Error) as exc:
                raise RemoteError(f"MLSD {path}: {exc}") from exc
        return self._list_plain(path)

    def _list_mlsd(self, path: str) -> list[Entry]:
        entries = []
        for name, facts in self.ftp.mlsd(path, facts=["type", "size", "modify"]):
            kind = facts.get("type", "").lower()
            if kind in ("cdir", "pdir") or name in (".", ".."):
                continue
            if kind not in ("dir", "file"):
                continue
            entries.append(
                Entry(
                    name=name,
                    is_dir=kind == "dir",
                    size=int(facts.get("size", "0") or 0),
                    mtime=facts.get("modify", ""),
                )
            )
        return entries

    def _list_plain(self, path: str) -> list[Entry]:
        # Into the folder first, then a LIST without an argument: names with spaces stay whole.
        lines: list[str] = []
        try:
            self.ftp.cwd(path)
            self.ftp.retrlines("LIST", lines.append)
        except ftplib.error_perm as exc:
            if _code(exc) == "550":
                raise NotFound(path) from exc
            raise RemoteError(f"LIST {path}: {exc}") from exc
        except (OSError, ftplib.Error) as exc:
            raise RemoteError(f"LIST {path}: {exc}") from exc
        entries = []
        for line in lines:
            entry = parse_list_line(line)
            if entry and entry.name not in (".", ".."):
                entries.append(entry)
        return entries

    def download(self, path: str, out: BinaryIO) -> int:
        count = 0

        def write(block: bytes) -> None:
            nonlocal count
            out.write(block)
            count += len(block)

        try:
            self.ftp.retrbinary(f"RETR {path}", write, blocksize=1 << 16)
        except ftplib.error_perm as exc:
            if _code(exc) == "550":
                raise NotFound(path) from exc
            raise RemoteError(f"RETR {path}: {exc}") from exc
        except (OSError, ftplib.Error) as exc:
            raise RemoteError(f"RETR {path}: {exc}") from exc
        return count

    def upload(self, source: BinaryIO, size: int, path: str) -> None:
        try:
            self.ftp.storbinary(f"STOR {path}", source, blocksize=1 << 16)
        except (OSError, ftplib.Error) as exc:
            raise RemoteError(f"STOR {path}: {exc}") from exc

    def mkdirs(self, path: str) -> None:
        current = ""
        for part in [p for p in path.split("/") if p]:
            current += "/" + part
            try:
                self.ftp.mkd(current)
            except ftplib.error_perm:
                pass  # (there already)
            except (OSError, ftplib.Error) as exc:
                raise RemoteError(f"MKD {current}: {exc}") from exc

    def rename(self, old: str, new: str) -> None:
        try:
            self.ftp.rename(old, new)
        except (OSError, ftplib.Error) as exc:
            raise RemoteError(f"RNFR {old} / RNTO {new}: {exc}") from exc

    def delete(self, path: str) -> None:
        try:
            self.ftp.delete(path)
        except ftplib.error_perm as exc:
            if _code(exc) == "550":
                raise NotFound(path) from exc
            raise RemoteError(f"DELE {path}: {exc}") from exc
        except (OSError, ftplib.Error) as exc:
            raise RemoteError(f"DELE {path}: {exc}") from exc

    def close(self) -> None:
        try:
            self.ftp.quit()
        except (OSError, ftplib.Error, EOFError):
            self._close_quietly()

    def _close_quietly(self) -> None:
        try:
            self.ftp.close()
        except OSError:
            pass
