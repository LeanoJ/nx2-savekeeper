"""Reaching the console: which way is open, and a connection to it."""

from __future__ import annotations

import logging
import socket

from savekeeper.config import Config
from savekeeper.remote.base import Entry, NotFound, Remote, RemoteError, join
from savekeeper.remote.ftp import FtpRemote
from savekeeper.remote.ttx import TtxRemote

__all__ = ["Entry", "NotFound", "Remote", "RemoteError", "join", "FtpRemote", "TtxRemote", "probe", "connect"]

log = logging.getLogger(__name__)


def _ftp_open(cfg: Config) -> bool:
    """True when something on the FTP port answers like an FTP server."""
    try:
        with socket.create_connection((cfg.host, cfg.ftp_port), timeout=cfg.connect_timeout) as sock:
            sock.settimeout(cfg.connect_timeout)
            return sock.recv(64).startswith(b"220")
    except OSError:
        return False


def _ttx_open(cfg: Config) -> bool:
    """True when nx2-flow's Transfer screen answers a PING. False while another client has it."""
    try:
        TtxRemote(cfg.host, cfg.ttx_port, timeout=cfg.connect_timeout, connect_timeout=cfg.connect_timeout).close()
        return True
    except RemoteError:
        return False


def _order(cfg: Config) -> list[str]:
    # FTP first: it serves several clients, so a sync never holds up a transfer the user is making
    # from the Transfer screen, which serves one at a time.
    return {"ftp": ["ftp"], "ttx": ["ttx"]}.get(cfg.protocol, ["ftp", "ttx"])


def probe(cfg: Config, first_only: bool = True) -> list[str]:
    """The ways the console can be reached right now, in the order they are tried. With
    `first_only`, the search stops at the first one (the Transfer screen isn't knocked on while
    FTP answers)."""
    found = []
    for protocol in _order(cfg):
        if (protocol == "ftp" and _ftp_open(cfg)) or (protocol == "ttx" and _ttx_open(cfg)):
            found.append(protocol)
            if first_only:
                break
    return found


def connect(cfg: Config, protocols: list[str] | None = None) -> Remote:
    """A connection by the first way that works."""
    errors = []
    for protocol in protocols if protocols is not None else _order(cfg):
        try:
            if protocol == "ftp":
                return FtpRemote(cfg.host, cfg.ftp_port, cfg.ftp_user, cfg.ftp_password, cfg.timeout)
            return TtxRemote(cfg.host, cfg.ttx_port, cfg.timeout, cfg.connect_timeout)
        except RemoteError as exc:
            errors.append(str(exc))
            log.debug("could not connect by %s: %s", protocol, exc)
    raise RemoteError("the console can't be reached: " + ("; ".join(errors) or "no way to try"))
