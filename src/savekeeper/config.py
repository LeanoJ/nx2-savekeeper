"""Settings, read from environment variables. The command line can override a few of them."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

PROTOCOLS = ("auto", "ftp", "ttx")


class ConfigError(ValueError):
    """A setting is missing or has a value that can't be used."""


def _text(env: Mapping[str, str], name: str, default: str) -> str:
    value = env.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _int(env: Mapping[str, str], name: str, default: int, minimum: int = 0) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}, got {value}")
    return value


def _bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} must be true or false, got {raw!r}")


@dataclass
class Config:
    host: str = ""
    ftp_port: int = 6700
    ftp_user: str = "anonymous"
    ftp_password: str = ""
    ttx_port: int = 28302
    protocol: str = "auto"
    poll_seconds: int = 30
    resync_minutes: int = 15
    retention_days: int = 30
    keep_min_versions: int = 3
    data_dir: Path = Path("/data")
    extra_paths: list[str] = field(default_factory=list)
    include_donor_saves: bool = True
    always_fetch_below_mb: int = 32
    connect_timeout: float = 3.0
    timeout: float = 30.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        env = os.environ if env is None else env
        extra = [part.strip() for part in _text(env, "EXTRA_PATHS", "").split(",") if part.strip()]
        return cls(
            host=_text(env, "SWITCH_HOST", ""),
            ftp_port=_int(env, "FTP_PORT", 6700, minimum=1),
            ftp_user=_text(env, "FTP_USER", "anonymous"),
            ftp_password=env.get("FTP_PASSWORD", "") or "",
            ttx_port=_int(env, "TTX_PORT", 28302, minimum=1),
            protocol=_text(env, "PROTOCOL", "auto").lower(),
            poll_seconds=_int(env, "POLL_SECONDS", 30, minimum=5),
            resync_minutes=_int(env, "RESYNC_MINUTES", 15, minimum=1),
            retention_days=_int(env, "RETENTION_DAYS", 30, minimum=1),
            keep_min_versions=_int(env, "KEEP_MIN_VERSIONS", 3, minimum=1),
            data_dir=Path(_text(env, "DATA_DIR", "/data")),
            extra_paths=extra,
            include_donor_saves=_bool(env, "INCLUDE_DONOR_SAVES", True),
            always_fetch_below_mb=_int(env, "ALWAYS_FETCH_BELOW_MB", 32),
            connect_timeout=float(_int(env, "CONNECT_TIMEOUT", 3, minimum=1)),
            timeout=float(_int(env, "TIMEOUT", 30, minimum=5)),
        )

    def validate(self, need_host: bool = True) -> None:
        if need_host and not self.host:
            raise ConfigError("SWITCH_HOST is not set: give the console's IP address on your network")
        if self.protocol not in PROTOCOLS:
            raise ConfigError(f"PROTOCOL must be one of {', '.join(PROTOCOLS)}, got {self.protocol!r}")
        for path in self.extra_paths:
            if not path.startswith("/") or ".." in path.split("/"):
                raise ConfigError(f"EXTRA_PATHS entries must be absolute paths on the SD card, got {path!r}")
