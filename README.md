# nx2-savekeeper

Versioned backups of the game saves that [nx2-flow](https://github.com/Olmectron/nx2-flow) keeps on a Switch 2's SD card.

A small Docker container, made for Unraid and just as happy with Docker Compose, watches for the console on your network. Whenever the console's FTP server or nx2-flow's Transfer screen can be reached, it backs up every save folder. If a folder's contents changed since the last backup, the new state is kept as a zipped version. Versions are kept for 30 days, and the newest few of each folder are kept for good.

It only ever **reads** from the console. Writing a save back is a command you run yourself.

> nx2-savekeeper is an independent project. It is not affiliated with nx2-flow, its authors or Nintendo.

## Contents

- [What it backs up](#what-it-backs-up)
- [How it works](#how-it-works)
- [Quick start with Docker Compose](#quick-start-with-docker-compose)
- [Unraid](#unraid)
- [Settings](#settings)
- [Where the backups are](#where-the-backups-are)
- [Restoring a save](#restoring-a-save)
- [Other commands](#other-commands)
- [Running without Docker](#running-without-docker)
- [Limitations](#limitations)
- [Development](#development)

## What it backs up

| Folder on the SD card | What it is |
|---|---|
| `/nx2-flow/<title id>/save/` | saves of a game started with the game loader |
| `/nx2-flow/<title id>/lfs-save*/` | saves of a game started through LayeredFS (one subfolder per user) |
| `/nx2-flow/<title id>/saves/` | a folder some games keep for themselves |
| `/nx2/.donor-saves/<title id>/` | the copies nx2-flow makes of a host (donor) game's own saves |
| anything in `EXTRA_PATHS` | more folders you name, e.g. `/switch/JKSV` |

Game names are found automatically, from nx2-flow's logs and the packages in `/nx2-flow/games`, so the backups are filed as `Game Name [title id]`.

The saves of games installed on the console itself live in the console's system memory, not on the SD card. They are out of reach for this tool.

## How it works

1. Every `POLL_SECONDS` (default 30) it checks whether the console answers: first on the FTP port, then on the Transfer screen's port.
2. When the console appears, it backs up at once. While the console stays reachable, it backs up again every `RESYNC_MINUTES` (default 15).
3. For each save folder it lists the files and fetches only those that are new or changed. It then compares the folder as a whole, by SHA-256, with the last kept version:
   - **changed:** a new version is written as `archive/<game>/<folder>/<date_time>.zip`. The zip holds a `_savekeeper.json` manifest with the checksum of every file.
   - **unchanged:** nothing new is written.
4. `current/` always holds the newest state as plain files.
5. After each backup, versions that are older than `RETENTION_DAYS` and not among the newest `KEEP_MIN_VERSIONS` are removed.

To back up after playing, switch on nx2-flow's FTP server or open its Transfer screen. The container notices within `POLL_SECONDS` and the log shows `backup done`.

## Quick start with Docker Compose

```sh
git clone https://github.com/LeanoJ/nx2-savekeeper.git
cd nx2-savekeeper
cp .env.example .env        # set SWITCH_HOST to the console's IP address
docker compose up -d
docker compose logs -f
```

Give the console a fixed IP address in your router, so `SWITCH_HOST` stays right.

`docker compose up -d` uses the published image `ghcr.io/leanoj/nx2-savekeeper`. To build the image from the source instead, run `docker compose up -d --build`.

## Unraid

1. Open a terminal on the Unraid server (the `>_` icon) and fetch the template:

   ```sh
   wget -O /boot/config/plugins/dockerMan/templates-user/my-nx2-savekeeper.xml \
     https://raw.githubusercontent.com/LeanoJ/nx2-savekeeper/main/unraid/nx2-savekeeper.xml
   ```

2. Go to **Docker → Add Container** and pick **nx2-savekeeper** under *Template*.
3. Fill in **Switch IP address**. Check **Backups**: it defaults to `/mnt/user/appdata/nx2-savekeeper`.
4. Click **Apply**. The container's log (click its icon → *Logs*) shows each backup.

The files in the backup folder belong to `nobody:users` (PUID 99, PGID 100), like other Unraid containers. You can share them over SMB as usual.

## Settings

All settings are environment variables.

| Variable | Default | Meaning |
|---|---|---|
| `SWITCH_HOST` | *(required)* | the console's IP address |
| `PROTOCOL` | `auto` | `auto` (FTP first, then the Transfer screen), `ftp` or `ttx` |
| `FTP_PORT` | `6700` | the console's FTP port |
| `FTP_USER` / `FTP_PASSWORD` | `anonymous` / empty | only if you set a login on the console |
| `TTX_PORT` | `28302` | the Transfer screen's port |
| `POLL_SECONDS` | `30` | how often to check whether the console is reachable (at least 5) |
| `RESYNC_MINUTES` | `15` | while the console stays reachable, how often to back up again |
| `RETENTION_DAYS` | `30` | versions older than this are removed... |
| `KEEP_MIN_VERSIONS` | `3` | ...except the newest this many of each save folder |
| `INCLUDE_DONOR_SAVES` | `true` | also back up `/nx2/.donor-saves` |
| `EXTRA_PATHS` | empty | more folders to back up, comma-separated absolute paths |
| `ALWAYS_FETCH_BELOW_MB` | `32` | see [Limitations](#limitations) |
| `CONNECT_TIMEOUT` / `TIMEOUT` | `3` / `30` | seconds |
| `DATA_DIR` | `/data` | where the backups go inside the container |
| `TZ` | `Etc/UTC` | time zone for version names and the log, e.g. `Europe/Berlin` |
| `PUID` / `PGID` | `99` / `100` | who owns the files written to `/data` (the Compose file defaults to 1000) |
| `UMASK` | `022` | file permissions mask |

## Where the backups are

```
data/
  current/
    Example Game [0100aaaa0000b000]/
      lfs-save/                      the newest state, as plain files
  archive/
    Example Game [0100aaaa0000b000]/
      lfs-save/
        2026-12-08_21-14-03.zip      one zip per kept version
        2026-12-09_19-02-47.zip
  savekeeper.db                      what was seen and what is kept (SQLite)
  status.json                        what the service did last
```

Every zip can be opened with any archive tool. Its contents are the save folder's files, laid out as they are on the console, plus `_savekeeper.json` with the game, the console path, the time and each file's checksum.

## Restoring a save

Restoring writes to the console, so it is never done automatically.

First, close the game: go back to the nx2-flow menu. Then switch on nx2-flow's FTP server or open the Transfer screen.

```sh
docker exec nx2-savekeeper savekeeper list                         # all backed-up save folders
docker exec nx2-savekeeper savekeeper versions "example game"      # the versions of one game, numbered
docker exec nx2-savekeeper savekeeper restore "example game" --version 2          # shows what would change
docker exec nx2-savekeeper savekeeper restore "example game" --version 2 --yes    # writes it back
```

How the arguments work:

- **The game:** part of its name, its title id or the console path.
- **`--kind`:** if a game has more than one save folder (for example `save` and `lfs-save`), add `--kind lfs-save`.
- **`--version`:** `latest` (the default), a number from the `versions` list (1 is the newest) or a version's label, such as `2026-12-08_21-14-03`.

What a restore does:

1. It backs up what is on the console right now, as a version marked `pre-restore`. A restore can therefore be undone the same way.
2. It writes only the files that differ, reads each one back and checks it against the version's checksum.
3. Files on the console that are not in the version are kept by default. `--extra rename` adds `.savekeeper-<label>` to their names, and `--extra delete` removes them.
4. It backs up again, so the restored state shows up as the newest version.

Over FTP, a restore needs the console's FTP server to accept uploads.

**By hand:** `savekeeper export "example game" --version 2 --out /data/export` unpacks a version into a folder. You can also open the zip from `archive/` directly. Then copy the files to the console path shown by `versions` with any FTP client.

## Other commands

| Command | What it does |
|---|---|
| `savekeeper sync [--force]` | back up once, now (`--force` fetches every file again) |
| `savekeeper prune [--dry-run]` | apply the retention rule now |
| `savekeeper probe` | show whether FTP and the Transfer screen answer |
| `savekeeper status` | print `status.json` |
| `savekeeper health` | used by Docker's health check |

In the container, start each one with `docker exec nx2-savekeeper`. The service and a command run by hand never work on the data at the same time: one waits for the other.

## Running without Docker

You need Python 3.11 or newer. There are no other dependencies.

```sh
pip install .
savekeeper --host 192.168.1.50 --data-dir ./data run
```

## Limitations

- **Saves of installed games** are kept in the console's system memory and can't be reached over the network.
- **Plain FTP listings** give file times only to the minute. If the console's FTP server doesn't offer `MLSD`, a save rewritten within the same minute at the same size would look unchanged. So over plain FTP, files smaller than `ALWAYS_FETCH_BELOW_MB` are fetched on every backup and compared by checksum. That is cheap for typical saves.
- **The Transfer screen serves one connection at a time.** Each check holds it for a moment, and a backup holds it for a few seconds. If a transfer from your computer fails to connect right then, try again. When FTP is on as well, `auto` uses FTP and leaves the Transfer screen alone.
- **Saves written during a backup:** if a game writes its save while a backup is reading it, that version may mix old and new files. The next backup catches up. Backing up from the nx2-flow menu avoids this.
- **The Transfer screen has no rename.** `--extra rename` over it copies the file and deletes the original.

## Development

```sh
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest
```

The tests run every backup and restore against stand-in consoles: a TTX1 server in `tests/fake_ttx.py`, and pyftpdlib with and without `MLSD`. They check, among other things, that a backup sends no write command.

Pushing to `main` builds the multi-arch image (amd64, arm64) and publishes it to GHCR as `latest`. A `v*` tag also publishes the version tags.

## License

[MIT](LICENSE)
