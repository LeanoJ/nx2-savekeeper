"""The `savekeeper` command."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from savekeeper import __version__
from savekeeper.config import PROTOCOLS, Config, ConfigError
from savekeeper.daemon import Daemon, healthy
from savekeeper.lock import Busy, DataLock
from savekeeper.remote import RemoteError, connect, probe
from savekeeper.restore import (
    EXTRA_MODES,
    RestoreError,
    export_version,
    find_one_set,
    find_sets,
    pick_version,
    restore,
    title_label,
)
from savekeeper.retention import expired, prune
from savekeeper.store import Store, now_utc
from savekeeper.sync import human_size, run_sync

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

    export = commands.add_parser("export", help="unpack a kept version into a folder on this machine")
    export.add_argument("query")
    export.add_argument("--kind")
    export.add_argument("--version", dest="pick", default="latest")
    export.add_argument("--out", type=Path, required=True, help="the folder to unpack into")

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
        cfg.validate(need_host=command in ("run", "sync", "restore", "probe"))
        if command == "health":
            return cmd_health(cfg)
        if command == "probe":
            return cmd_probe(cfg)
        with Store(cfg.data_dir) as store:
            handler = {
                "run": cmd_run, "sync": cmd_sync, "list": cmd_list, "versions": cmd_versions,
                "restore": cmd_restore, "export": cmd_export, "prune": cmd_prune, "status": cmd_status,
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


# ---------------------------------------------------------------------- commands


def cmd_run(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    Daemon(cfg, store).run()
    return 0


def cmd_sync(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    with DataLock(cfg.data_dir, wait=60):
        with connect(cfg) as remote:
            report = run_sync(cfg, store, remote, force_fetch=args.force)
        pruned = prune(store, cfg, now_utc())
    for result in report.results:
        note = f"new version {result.label}" if result.status == "new version" else result.status
        print(f"  {result.title:<48.48} {result.kind:<12} {result.files:>4} file(s) {human_size(result.bytes):>9}  {note}")
    print(
        f"{len(report.results)} save folder(s) by {report.protocol.upper()}, {len(report.new_versions)} new version(s)"
        + (f", {len(pruned.removed)} old version(s) removed" if pruned.removed else "")
    )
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
        going = {v.id for v in expired(versions, cfg, now)}
        print(f"{title_label(store, row)} / {row.kind}   ({row.remote_path})")
        print(f"  {'#':>3}  {'Label':<21} {'Files':>5} {'Size':>9}  Reason")
        for index, version in enumerate(versions, 1):
            flag = "  (expires at the next prune)" if version.id in going else ""
            print(f"  {index:>3}  {version.label:<21} {version.files:>5} {human_size(version.bytes):>9}  {version.reason}{flag}")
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
    verb = "wrote" if plan.done else "would write"
    print(f"{verb} {len(plan.write)} file(s); {len(plan.same)} already the same")
    for rel in plan.write:
        print(f"  write  {rel}")
    if plan.extra:
        action = {"keep": "keep", "rename": "rename", "delete": "delete"}[args.extra]
        print(f"{len(plan.extra)} file(s) on the console aren't in this version ({action}):")
        for rel in plan.extra:
            print(f"  {action:<6} {rel}")
    if plan.before and plan.before.status == "new version":
        print(f"what was on the console was backed up first as version {plan.before.label}")
    if not plan.done:
        print("Nothing was written. Close the game, then run the same command with --yes to write it back.")
    elif not plan.write and not (plan.extra and args.extra != "keep"):
        print("The console already had this version.")
    else:
        print("Done.")
    return 0


def cmd_export(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    row = find_one_set(store, args.query, args.kind)
    version = pick_version(store.versions(row.key), args.pick)
    written = export_version(store, version, args.out)
    print(f"unpacked {len(written)} file(s) of {title_label(store, row)} / {row.kind} {version.label} into {args.out}")
    print(f"on the console they belong in {row.remote_path}")
    return 0


def cmd_prune(cfg: Config, store: Store, args: argparse.Namespace) -> int:
    with DataLock(cfg.data_dir, wait=60):
        report = prune(store, cfg, now_utc(), dry_run=args.dry_run)
    verb = "would remove" if args.dry_run else "removed"
    for version in report.removed:
        print(f"  {verb} {version.archive}")
    print(f"{verb} {len(report.removed)} version(s), {human_size(report.freed)}; keeping {report.kept}")
    return 0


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
