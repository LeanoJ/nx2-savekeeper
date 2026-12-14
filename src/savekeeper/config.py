"""Settings, read from environment variables. The command line can override a few of them."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

PROTOCOLS = ("auto", "ftp", "ttx")
NOTIFY_EVENTS = ("warnings", "errors", "stale", "backups")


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


def _list(env: Mapping[str, str], name: str) -> list[str]:
    return [part.strip() for part in _text(env, name, "").split(",") if part.strip()]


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
    # Retention, in tiers: every version of the last few days, then the newest of each day, of each
    # week and of each month for a while. The newest few of every save folder are always kept.
    keep_all_days: int = 7
    keep_daily_days: int = 30
    keep_weekly_weeks: int = 12
    keep_monthly_months: int = 12
    keep_min_versions: int = 3
    data_dir: Path = Path("/data")
    extra_paths: list[str] = field(default_factory=list)
    include_donor_saves: bool = True
    always_fetch_below_mb: int = 32
    connect_timeout: float = 3.0
    timeout: float = 30.0
    # Notifications: URLs to send to, which events, and after how many days without a backup.
    notify_urls: list[str] = field(default_factory=list)
    notify_on: list[str] = field(default_factory=lambda: ["warnings", "errors", "stale"])
    notify_stale_days: int = 7
    # The web interface (0 turns it off) and an optional password for it.
    web_port: int = 8080
    web_password: str = ""
    unss_enabled: bool = False
    unss_password: str = ""
    n_launcher: bool = False
    # A zip of every save folder, written into this folder (inside the container) once every
    # export_every_hours when something changed; the newest export_keep are kept. Empty: off.
    export_dir: str = ""
    export_keep: int = 10
    export_every_hours: int = 24
    # Where the optional title database comes from (turned on in the web interface).
    title_db_url: str = "https://raw.githubusercontent.com/blawar/titledb/master/US.en.json"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        env = os.environ if env is None else env
        keep_all = _int(env, "KEEP_ALL_DAYS", 7)
        daily, weekly, monthly = 30, 12, 12
        if _text(env, "RETENTION_DAYS", ""):
            # The simple rule of version 0.1: everything for this many days, nothing older (apart
            # from the newest KEEP_MIN_VERSIONS), unless the tiers are set as well.
            keep_all = _int(env, "RETENTION_DAYS", 30, minimum=1)
            daily = weekly = monthly = 0
        return cls(
            host=_text(env, "SWITCH_HOST", ""),
            ftp_port=_int(env, "FTP_PORT", 6700, minimum=1),
            ftp_user=_text(env, "FTP_USER", "anonymous"),
            ftp_password=env.get("FTP_PASSWORD", "") or "",
            ttx_port=_int(env, "TTX_PORT", 28302, minimum=1),
            protocol=_text(env, "PROTOCOL", "auto").lower(),
            poll_seconds=_int(env, "POLL_SECONDS", 30, minimum=5),
            resync_minutes=_int(env, "RESYNC_MINUTES", 15, minimum=1),
            keep_all_days=keep_all,
            keep_daily_days=_int(env, "KEEP_DAILY_DAYS", daily),
            keep_weekly_weeks=_int(env, "KEEP_WEEKLY_WEEKS", weekly),
            keep_monthly_months=_int(env, "KEEP_MONTHLY_MONTHS", monthly),
            keep_min_versions=_int(env, "KEEP_MIN_VERSIONS", 3, minimum=1),
            data_dir=Path(_text(env, "DATA_DIR", "/data")),
            extra_paths=_list(env, "EXTRA_PATHS"),
            include_donor_saves=_bool(env, "INCLUDE_DONOR_SAVES", True),
            always_fetch_below_mb=_int(env, "ALWAYS_FETCH_BELOW_MB", 32),
            connect_timeout=float(_int(env, "CONNECT_TIMEOUT", 3, minimum=1)),
            timeout=float(_int(env, "TIMEOUT", 30, minimum=5)),
            notify_urls=_list(env, "NOTIFY_URLS"),
            notify_on=[e.lower() for e in _list(env, "NOTIFY_ON")] or ["warnings", "errors", "stale"],
            notify_stale_days=_int(env, "NOTIFY_STALE_DAYS", 7),
            web_port=_int(env, "WEB_PORT", 8080),
            web_password=env.get("WEB_PASSWORD", "") or "",
            unss_enabled=_bool(env, "UNSS_ENABLED", False),
            unss_password=env.get("UNSS_PASSWORD", "") or "",
            n_launcher=_bool(env, "N_LAUNCHER", False),
            export_dir=_text(env, "EXPORT_DIR", ""),
            export_keep=_int(env, "EXPORT_KEEP", 10),
            export_every_hours=_int(env, "EXPORT_EVERY_HOURS", 24, minimum=1),
            title_db_url=_text(env, "TITLE_DB_URL", cls.title_db_url),
        )

    def validate(self, need_host: bool = True) -> None:
        if need_host and not self.host:
            raise ConfigError("SWITCH_HOST is not set: give the console's IP address on your network")
        if self.protocol not in PROTOCOLS:
            raise ConfigError(f"PROTOCOL must be one of {', '.join(PROTOCOLS)}, got {self.protocol!r}")
        for path in self.extra_paths:
            if not path.startswith("/") or ".." in path.split("/"):
                raise ConfigError(f"EXTRA_PATHS entries must be absolute paths on the SD card, got {path!r}")
        for event in self.notify_on:
            if event not in NOTIFY_EVENTS:
                raise ConfigError(f"NOTIFY_ON may list {', '.join(NOTIFY_EVENTS)}, got {event!r}")
        if self.export_dir and not self.export_dir.startswith("/"):
            raise ConfigError(f"EXPORT_DIR must be an absolute path inside the container, got {self.export_dir!r}")
        if not self.title_db_url.lower().startswith(("http://", "https://", "file:")):
            raise ConfigError(f"TITLE_DB_URL must be an http(s):// or file: address, got {self.title_db_url!r}")
        if self.web_port > 65535:
            raise ConfigError(f"WEB_PORT must be a port number, got {self.web_port}")

    def retention_summary(self) -> str:
        parts = [f"every version for {self.keep_all_days} days"] if self.keep_all_days else []
        if self.keep_daily_days:
            parts.append(f"one a day for {self.keep_daily_days} days")
        if self.keep_weekly_weeks:
            parts.append(f"one a week for {self.keep_weekly_weeks} weeks")
        if self.keep_monthly_months:
            parts.append(f"one a month for {self.keep_monthly_months} months")
        newest = f"always the newest {self.keep_min_versions} of each save folder"
        return (", then ".join(parts) + "; " + newest) if parts else newest
