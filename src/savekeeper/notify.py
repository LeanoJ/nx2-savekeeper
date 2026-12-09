"""Notifications: Home Assistant, ntfy, Discord, Gotify or any JSON webhook.

NOTIFY_URLS is a comma-separated list. The kind of each URL is recognised from its address, or
can be given in front of it:

  https://ha.local:8123/api/webhook/<id>            Home Assistant webhook (JSON)
  https://ntfy.sh/<topic>   or  ntfy:https://...    ntfy
  https://discord.com/api/webhooks/<id>/<token>     Discord
  https://gotify.local/message?token=<token>        Gotify
  json:https://example.com/hook                     any other: JSON {title, message, event, data}
"""

from __future__ import annotations

import json
import logging
import urllib.parse
import urllib.request
from dataclasses import dataclass

from savekeeper import __version__
from savekeeper.config import Config

log = logging.getLogger(__name__)

KINDS = ("homeassistant", "ntfy", "discord", "gotify", "json")
PRIORITY = {"warnings": 4, "errors": 4, "stale": 3, "backups": 2, "test": 3}
COLOR = {"warnings": 0xF5A524, "errors": 0xE5484D, "stale": 0xF5A524, "backups": 0x46A758, "test": 0x3E63DD}


@dataclass
class Target:
    kind: str
    url: str


def parse_target(raw: str) -> Target:
    raw = raw.strip()
    head, sep, rest = raw.partition(":")
    if sep and head.lower() in KINDS and rest.lower().startswith(("http://", "https://")):
        return Target(head.lower(), rest)
    parsed = urllib.parse.urlparse(raw)
    host, path = parsed.netloc.lower(), parsed.path.lower()
    if ("discord.com" in host or "discordapp.com" in host) and "/api/webhooks/" in path:
        return Target("discord", raw)
    if "/api/webhook/" in path:
        return Target("homeassistant", raw)
    if path.rstrip("/").endswith("/message") and "token=" in parsed.query:
        return Target("gotify", raw)
    if host.startswith("ntfy.") or ".ntfy." in host or host.startswith("ntfy:"):
        return Target("ntfy", raw)
    return Target("json", raw)


def _payload(target: Target, event: str, title: str, message: str, data: dict) -> tuple[str, dict]:
    if target.kind == "ntfy":
        parsed = urllib.parse.urlparse(target.url)
        parts = parsed.path.rstrip("/").rsplit("/", 1)
        base = urllib.parse.urlunparse(parsed._replace(path=parts[0] if len(parts) == 2 else "", query=""))
        topic = parts[-1]
        return base or target.url, {
            "topic": topic,
            "title": title,
            "message": message,
            "priority": PRIORITY.get(event, 3),
            "tags": ["video_game"] + (["warning"] if event in ("warnings", "errors", "stale") else []),
        }
    if target.kind == "discord":
        return target.url, {
            "username": "nx2-savekeeper",
            "embeds": [{"title": title, "description": message[:4000], "color": COLOR.get(event, 0x3E63DD)}],
        }
    if target.kind == "gotify":
        return target.url, {"title": title, "message": message, "priority": PRIORITY.get(event, 3) + 1}
    return target.url, {"title": title, "message": message, "event": event, "data": data, "source": "nx2-savekeeper"}


def post(target: Target, event: str, title: str, message: str, data: dict | None = None, timeout: float = 10) -> None:
    url, body = _payload(target, event, title, message, data or {})
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": f"nx2-savekeeper/{__version__}"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 (URLs come from the settings)
        response.read()


class Notifier:
    def __init__(self, cfg: Config):
        self.targets = [parse_target(url) for url in cfg.notify_urls]
        self.events = set(cfg.notify_on)

    @property
    def configured(self) -> bool:
        return bool(self.targets)

    def wants(self, event: str) -> bool:
        return bool(self.targets) and (event in self.events or event == "test")

    def send(self, event: str, title: str, message: str, data: dict | None = None) -> list[str]:
        """Send to every target; returns the errors (a failed notification never stops a backup)."""
        if not self.wants(event):
            return []
        errors = []
        for target in self.targets:
            try:
                post(target, event, title, message, data)
            except Exception as exc:  # network, HTTP error, bad URL: log and go on
                host = urllib.parse.urlparse(target.url).netloc or target.url[:30]
                errors.append(f"{target.kind} ({host}): {exc}")
                log.warning("notification to %s (%s) failed: %s", target.kind, host, exc)
        return errors
