"""Which versions to keep: everything from the last RETENTION_DAYS days, and always the newest
KEEP_MIN_VERSIONS of each save folder, however old they are."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from savekeeper.config import Config
from savekeeper.store import Store, Version

log = logging.getLogger(__name__)


@dataclass
class PruneReport:
    removed: list[Version] = field(default_factory=list)
    kept: int = 0

    @property
    def freed(self) -> int:
        return sum(v.bytes for v in self.removed)


def expired(versions: list[Version], cfg: Config, now: datetime) -> list[Version]:
    """The versions (newest first, as Store.versions gives them) that the rule lets go."""
    cutoff = now - timedelta(days=cfg.retention_days)
    keep_min = max(1, cfg.keep_min_versions)
    return [v for index, v in enumerate(versions) if index >= keep_min and v.captured_at < cutoff]


def prune(store: Store, cfg: Config, now: datetime, dry_run: bool = False) -> PruneReport:
    report = PruneReport()
    for row in store.sets():
        versions = store.versions(row.key)
        going = expired(versions, cfg, now)
        report.kept += len(versions) - len(going)
        for version in going:
            report.removed.append(version)
            if not dry_run:
                store.delete_version(version)
                log.info("removed %s (%s), older than %d days", version.archive, version.reason, cfg.retention_days)
    return report
