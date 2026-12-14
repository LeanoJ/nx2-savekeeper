"""The `savekeeper` command."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from savekeeper import __version__
from savekeeper.backup import backup
from savekeeper.config import PROTOCOLS, Config, ConfigError
from savekeeper.daemon import Daemon, healthy
from savekeeper.lock import Busy, DataLock
from savekeeper.messages import language, say
from savekeeper.notify import Notifier
from savekeeper.remote import RemoteError, connect, probe
from savekeeper.restore import (
    EXTRA_MODES,
    RestoreError,
    WritePlan,
    checked_files,
    copy,
    export_version,
    find_one_set,
    find_sets,
    pick_version,
    restore,
    title_label,
)
from savekeeper.retention import prune, why_kept
from savekeeper.store import Store, now_utc, safe_name
from savekeeper.sync import human_size

log = logging.getLogger("savekeeper")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="savekeeper",
        description="Back up nx2-flow save folders from a Switch 2 over FTP or the Transfer screen.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--host", help="the console's IP address (default: $SWITCH_HOST)")
    parser.add_argument("--data-dir", type=Path, help="where backups are kept (default: $DATA_DIR or /data)")
    parser.add_argument("--protocol", choices=PROTOCOLS, help="how to reach the console (default: $PROTOCOL or auto)")
    parser.add_argument("-v", "--verbose", action="store_true", help="log more detail")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")

    commands.add_parser("run", help="watch for the console and back it up whenever it is reachable (the service)")

    sync = commands.add_parser("sync", help="back up now, once")
    sync.add_argument("--force", action="store_true", help="fetch every file again instead of trusting sizes and times")

    commands.add_parser("list", help="show the backed-up save folders")

    versions = commands.add_parser("versions", help="show the kept versions of a game's save folders")
    versions.add_argument("query", help="part of the game's name, its title id or the console path")
    versions.add_argument("--kind", help="only this save folder (save, lfs-save, donor-saves, ...)")

    rest = commands.add_parser("restore", help="write a kept version back to the console (asks for --yes)")
    rest.add_argument("query", help="part of the game's name, its title id or the console path")
    rest.add_argument("--kind", help="the save folder, when the game has more than one")
    rest.add_argument("--version", dest="pick", default="latest", help="latest (default), a number from `versions` or a label")
    rest.add_argument(
        "--extra", choices=EXTRA_MODES, default="keep",
        help="files on the console that aren't in the version: keep (default), rename or delete",
    )
    rest.add_argument("--yes", action="store_true", help="really write; without it, only show what would change")

    cp = commands.add_parser(
        "copy", help="write a kept version of one save folder into another of the same game (asks for --yes)"
    )
    cp.add_argument("query", help="part of the game's name, its title id or the console path")
    cp.add_argument("--from", dest="kind", required=True, help="the save folder to copy from (save, lfs-save, ...)")
    cp.add_argument("--to", dest="to_kind", required=True, help="the save folder to copy into")
    cp.add_argument("--version", dest="pick", default="latest", help="latest (default), a number from `versions` or a label")
    cp.add_argument("--user", help="the console user's folder (32 hex digits), when there are several")
    cp.add_argument("--extra", choices=EXTRA_MODES, default="keep", help="files in the target that aren't in the version")
    cp.add_argument("--yes", action="store_true", help="really write; without it, only show what would change")

    export = commands.add_parser("export", help="unpack a kept version into a folder (or a zip) on this machine")
    export.add_argument("query")
    export.add_argument("--kind")
    export.add_argument("--version", dest="pick", default="latest")
    export.add_argument("--out", type=Path, required=True, help="the folder to unpack into, or the zip file with --zip")
    export.add_argument("--zip", action="store_true", help="write a zip file instead of unpacking")

    events = commands.add_parser("events", help="show warnings and what happened lately")
    events.add_argument("--limit", type=int, default=30)

    commands.add_parser("notify-test", help="send a test notification to every NOTIFY_URLS target")

    pr = commands.add_parser("prune", help="remove versions the retention rule no longer keeps")
    pr.add_argument("--dry-run", action="store_true", help="only show what would be removed")

    commands.add_parser("probe", help="check which ways to the console are open")
    commands.add_parser("status", help="show what the service did last")
    commands.add_parser("health", help="exit 0 when the service is alive (for Docker's health check)")
    return parser


def load_config(args: argparse.Namespace) -> Config:
    cfg = Config.from_env()
    if args.host:
        cfg.host = args.host
    if args.data_dir:
        cfg.data_dir = args.data_dir
    if args.protocol:
        cfg.protocol = args.protocol
    return cfg


def setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    if not verbose:
        logging.getLogger("savekeeper.remote").setLevel(logging.WARNING)


def drop_privileges() -> None:
    """In the container, run as PUID:PGID (Unraid's nobody:users by default), also when a command
    is started with `docker exec` as root, so every file in /data belongs to the same user."""
    if os.name != "posix":
        return
    umask = os.environ.get("UMASK", "").strip()
    if umask:
        os.umask(int(umask, 8))
    uid, gid = os.environ.get("PUID", "").strip(), os.environ.get("PGID", "").strip()
    if os.geteuid() != 0 or not uid:
        return
    os.setgroups([])
    os.setgid(int(gid or uid))
    os.setuid(int(uid))


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    drop_privileges()
    command = args.command or "run"
    setup_logging(args.verbose)
    try:
        cfg = load_config(args)
        cfg.validate(need_host=command in ("run", "sync", "restore", "copy", "probe"))
        if command == "health":
            return cmd_health(cfg)
        if command == "probe":
            return cmd_probe(cfg)
        if command == "notify-test":
            return cmd_notify_test(cfg)
        with Store(cfg.data_dir) as store:
            convert_legacy(cfg, store)
            handler = {
                "run": cmd_run, "sync": cmd_sync, "list": cmd_list, "versions": cmd_versions,
                "restore": cmd_restore, "copy": cmd_copy, "export": cmd_export, "prune": cmd_prune,
                "status": cmd_status, "events": cmd_events,
            }[command]
            return handler(cfg, store, args)
    except (ConfigError, RestoreError, Busy) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except RemoteError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        return 130


def convert_legacy(cfg: Config, store: Store) -> None:
    """Version 0.1 kept each version as a zip file; store their files the new way, once."""
    if not store.legacy_versions():
        return
    log.info("converting the zip files of version 0.1 into the new store (once)...")
    with DataLock(cfg.data_dir, wait=600):
        count = store.convert_legacy()
    log.info("converted %d version(s)", count)


# ---------------------------------------------------------------------- commands


def cmd_run(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    Daemon(cfg, store).run()
    return 0


def cmd_sync(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    outcome = backup(cfg, store, trigger="cli", force_fetch=args.force, lock_wait=60)
    for result in outcome.report.results:
        note = f"new version {result.label}" if result.status == "new version" else result.status
        print(f"  {result.title:<48.48} {result.kind:<12} {result.files:>4} file(s) {human_size(result.bytes):>9}  {note}")
    print(outcome.summary())
    for warning in outcome.warnings:
        print(f"warning: {warning.message}")
    return 0


def cmd_list(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    rows = store.sets()
    if not rows:
        print("Nothing backed up yet.")
        return 0
    print(f"{'Game':<52} {'Folder':<14} {'Versions':>8}  {'Newest':<21} {'Size':>9}  Last seen")
    for row in rows:
        versions = store.versions(row.key)
        newest = versions[0] if versions else None
        print(
            f"{title_label(store, row):<52.52} {row.kind:<14.14} {len(versions):>8}  "
            f"{newest.label if newest else '-':<21} {human_size(newest.bytes) if newest else '-':>9}  "
            f"{row.last_seen.astimezone():%Y-%m-%d %H:%M}"
        )
    return 0


def cmd_versions(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    rows = find_sets(store, args.query, args.kind)
    if not rows:
        print(f"No backed-up save folder matches {args.query!r}.")
        return 1
    now = now_utc()
    for row in rows:
        versions = store.versions(row.key)
        kept = why_kept(versions, cfg, now)
        print(f"{title_label(store, row)} / {row.kind}   ({row.remote_path})")
        print(f"  {'#':>3}  {'Label':<21} {'Files':>5} {'Size':>9}  {'Kept as':<8} Reason")
        for index, version in enumerate(versions, 1):
            keep = kept.get(version.id, "expires")
            note = f'  "{version.note}"' if version.note else ""
            print(
                f"  {index:>3}  {version.label:<21} {version.files:>5} {human_size(version.bytes):>9}  "
                f"{keep:<8} {version.reason}{note}"
            )
        print()
    return 0


def cmd_restore(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    row = find_one_set(store, args.query, args.kind)
    version = pick_version(store.versions(row.key), args.pick)
    print(f"{title_label(store, row)} / {row.kind}: version {version.label} ({version.files} file(s), {version.reason})")
    print(f"console folder: {row.remote_path}")
    with DataLock(cfg.data_dir, wait=60):
        with connect(cfg) as remote:
            plan = restore(cfg, store, remote, row, version, extra=args.extra, apply=args.yes)
    if plan.done:
        store.add_event("restore", say(language(store), "restored", title=title_label(store, row), kind=row.kind,
                                       label=version.label, count=len(plan.write)), row.title_id, row.key)
    print_plan(plan, args.extra)
    return 0


def cmd_copy(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    row = find_one_set(store, args.query, args.kind)
    version = pick_version(store.versions(row.key), args.pick)
    print(f"{title_label(store, row)}: copying {row.kind} version {version.label} into {args.to_kind}")
    with DataLock(cfg.data_dir, wait=60):
        with connect(cfg) as remote:
            plan = copy(cfg, store, remote, row, version, args.to_kind, user=args.user, extra=args.extra, apply=args.yes)
    print(f"console folder: {plan.target.remote_path}")
    if plan.done:
        store.add_event("copy", say(language(store), "copied", title=title_label(store, row), kind=row.kind,
                                    label=version.label, target=plan.target.kind, count=len(plan.write)),
                        row.title_id, plan.target.key)
    print_plan(plan, args.extra)
    return 0


def print_plan(plan: WritePlan, extra: str) -> None:
    verb = "wrote" if plan.done else "would write"
    print(f"{verb} {len(plan.write)} file(s); {len(plan.same)} already the same")
    for rel in plan.write:
        print(f"  write  {rel}")
    if plan.extra:
        print(f"{len(plan.extra)} file(s) on the console aren't in this version ({extra}):")
        for rel in plan.extra:
            print(f"  {extra:<6} {rel}")
    if plan.before and plan.before.status == "new version":
        print(f"what was on the console was backed up first as version {plan.before.label}")
    if not plan.done:
        print("Nothing was written. Close the game, then run the same command with --yes to write it.")
    elif not plan.write and not (plan.extra and extra != "keep"):
        print("The console already had this.")
    else:
        print("Done.")


def cmd_export(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    row = find_one_set(store, args.query, args.kind)
    version = pick_version(store.versions(row.key), args.pick)
    if args.zip:
        checked_files(store, version)
        out = args.out
        if out.is_dir():
            out = out / f"{safe_name(title_label(store, row))} - {row.kind} - {version.label}.zip"
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as handle:
            store.write_zip(version, handle, {"title": title_label(store, row), "title_id": row.title_id,
                                              "folder": row.kind, "console_path": row.remote_path})
        print(f"wrote {version.files} file(s) of {title_label(store, row)} / {row.kind} {version.label} to {out}")
    else:
        written = export_version(store, version, args.out)
        print(f"unpacked {len(written)} file(s) of {title_label(store, row)} / {row.kind} {version.label} into {args.out}")
    print(f"on the console they belong in {row.remote_path}")
    return 0


def cmd_prune(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    with DataLock(cfg.data_dir, wait=60):
        report = prune(store, cfg, now_utc(), dry_run=args.dry_run)
    verb = "would remove" if args.dry_run else "removed"
    keys = {row.key: row for row in store.sets()}
    for version in report.removed:
        row = keys.get(version.set_key)
        where = f"{title_label(store, row)} / {row.kind}" if row else version.set_key
        print(f"  {verb} {where} {version.label}")
    freed = "" if args.dry_run else f", freeing {human_size(report.freed)}"
    print(f"{verb} {len(report.removed)} version(s){freed}; keeping {report.kept}")
    return 0


def cmd_events(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    events = store.events(limit=args.limit)
    if not events:
        print("Nothing has happened yet.")
        return 0
    for event in reversed(events):
        flag = "" if event.dismissed or event.kind not in ("new-folder", "shrunk", "error", "stale") else "  [open]"
        print(f"{event.at.astimezone():%Y-%m-%d %H:%M}  {event.kind:<10} {event.message}{flag}")
    return 0


def cmd_notify_test(cfg: Config) -> int:
    notifier = Notifier(cfg)
    if not notifier.configured:
        print("No NOTIFY_URLS are set.")
        return 1
    errors = notifier.send("test", "nx2-savekeeper", "Test notification: notifications work.")
    for target in notifier.targets:
        print(f"  {target.kind}")
    for error in errors:
        print(f"error: {error}", file=sys.stderr)
    print("sent" if not errors else f"{len(errors)} of {len(notifier.targets)} failed")
    return 0 if not errors else 3


def cmd_probe(cfg: Config) -> int:
    found = probe(cfg, first_only=False)
    print(f"FTP (port {cfg.ftp_port}): {'open' if 'ftp' in found else 'closed'}")
    print(f"Transfer screen (port {cfg.ttx_port}): {'open' if 'ttx' in found else 'closed'}")
    return 0 if found else 1


def cmd_status(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    status = store.read_status()
    if not status:
        print("The service hasn't written a status yet.")
        return 1
    print(json.dumps(status, indent=2, ensure_ascii=False))
    return 0


def cmd_health(cfg: Config) -> int:
    try:
        status = json.loads((cfg.data_dir / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {}
    ok, message = healthy(status, now_utc(), cfg.poll_seconds)
    print(message)
    return 0 if ok else 1
