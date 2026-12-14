"""Which versions to keep, in tiers (each one can be set, and 0 turns it off):

  KEEP_ALL_DAYS        every version younger than this
  KEEP_DAILY_DAYS      the newest version of each day, for this many days
  KEEP_WEEKLY_WEEKS    the newest version of each week, for this many weeks
  KEEP_MONTHLY_MONTHS  the newest version of each month, for this many months
  KEEP_MIN_VERSIONS    the newest this many versions of each save folder, however old

A version pinned in the web interface is always kept. Days, weeks and months are counted in the local time zone (TZ)."""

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
    objects_removed: int = 0
    freed: int = 0  # bytes of objects deleted


def _months_before(moment: datetime, months: int) -> datetime:
    year, month = divmod(moment.year * 12 + moment.month - 1 - months, 12)
    day = min(moment.day, 28)
    return moment.replace(year=year, month=month + 1, day=day)


def why_kept(versions: list[Version], cfg: Config, now: datetime) -> dict[int, str]:
    """For the versions (newest first, as Store.versions gives them) the rule keeps: why."""
    reasons: dict[int, str] = {}
    local_now = now.astimezone()

    def keep(version: Version, reason: str) -> None:
        reasons.setdefault(version.id, reason)

    for version in versions:
        if version.pinned:
            keep(version, "pinned")
    for version in versions[: max(1, cfg.keep_min_versions)]:
        keep(version, "newest")
    all_until = now - timedelta(days=cfg.keep_all_days)
    daily_until = now - timedelta(days=cfg.keep_daily_days)
    weekly_until = now - timedelta(weeks=cfg.keep_weekly_weeks)
    monthly_until = _months_before(local_now, cfg.keep_monthly_months) if cfg.keep_monthly_months else now
    seen_days: set = set()
    seen_weeks: set = set()
    seen_months: set = set()
    for version in versions:  # newest first: the first one met in each period is its newest
        when = version.captured_at
        local = when.astimezone()
        if cfg.keep_all_days and when >= all_until:
            keep(version, "recent")
        day = local.date()
        if cfg.keep_daily_days and when >= daily_until and day not in seen_days:
            seen_days.add(day)
            keep(version, "daily")
        week = local.isocalendar()[:2]
        if cfg.keep_weekly_weeks and when >= weekly_until and week not in seen_weeks:
            seen_weeks.add(week)
            keep(version, "weekly")
        month = (local.year, local.month)
        if cfg.keep_monthly_months and when >= monthly_until and month not in seen_months:
            seen_months.add(month)
            keep(version, "monthly")
    return reasons


def expired(versions: list[Version], cfg: Config, now: datetime) -> list[Version]:
    """The versions the rule lets go."""
    kept = why_kept(versions, cfg, now)
    return [v for v in versions if v.id not in kept]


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
                log.info("removed version %s of %s (%s)", version.label, row.dir, version.reason)
    if not dry_run:
        report.objects_removed, report.freed = store.collect_garbage()
    return report
