# nx2-savekeeper

Versioned backups of the game saves that [nx2-flow](https://github.com/Olmectron/nx2-flow) keeps on a Switch 2's SD card.

A small Docker container, made for Unraid and just as happy with Docker Compose, watches for the console on your network. Whenever the console's FTP server or nx2-flow's Transfer screen can be reached, it backs up every save folder. If a folder's contents changed since the last backup, the new state is kept as a version.

- **Each file is stored once**, however many versions use it, so frequent backups cost little space.
- **Versions are thinned out in tiers** that you set: every version for a week, then one a day, one a week and one a month.
- **A web interface** shows your games with their covers. You can download, restore or copy any version from there.
- **Warnings** tell you when a game seems to have started over, for example after you switch from the game loader to LayeredFS.
- **Notifications** go to Home Assistant, ntfy, Discord, Gotify or any webhook.

By default, backups only read the console. Restore and copy require confirmation.

## Optional OLED ↔ Switch 2 sync

Set `UNSS_ENABLED=true` to accept [uNSS](https://github.com/prodeveloper0/uNSS) pushes on the web port and import JKSV ZIPs. **Console sync** links a distinct OLED nickname and title ID to an existing Switch 2 user and slot. The first transfer and conflicts require a choice. Each side is compared with the last equal backup. See the [German setup and recovery guide](docs/console-sync.md) and [client template](examples/uNSS/config.ini).

**Enable auto** is off per slot until you opt in with equal backups. During a TTX backup it can write an OLED change to the Switch 2, or approve a Switch 2 change for one OLED pull within 10 minutes. Push from the OLED before using Pull. The client restores all approved titles for that profile. A download is only confirmed by matching backup contents. FTP transfers require manual confirmation. OLED revisions are retained indefinitely. Before downgrading, keep a separate complete copy of the data directory because older versions cannot see references from OLED backups.

> nx2-savekeeper is an independent project. It is not affiliated with nx2-flow, its authors or Nintendo.

## Contents

- [What it backs up](#what-it-backs-up)
- [How it works](#how-it-works)
- [Quick start with Docker Compose](#quick-start-with-docker-compose)
- [Unraid](#unraid)
- [The web interface](#the-web-interface)
- [Warnings](#warnings)
- [Notifications](#notifications)
- [Settings](#settings)
- [Where the backups are](#where-the-backups-are)
- [Restoring a save](#restoring-a-save)
- [Copying a save into another folder](#copying-a-save-into-another-folder)
- [Other commands](#other-commands)
- [Upgrading from 0.1](#upgrading-from-01)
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

Game names are found automatically, from nx2-flow's logs and the packages in `/nx2-flow/games`. The covers and icons nx2-flow keeps in `/nx2-flow/covers` and `/nx2-flow/cache` are fetched for the web interface.

The saves of games installed on the console itself live in the console's system memory, not on the SD card. They are out of reach for this tool.

## How it works

1. Every `POLL_SECONDS` (default 30) it checks whether the console answers: first on the FTP port, then on the Transfer screen's port.
2. When the console appears, it backs up at once. While the console stays reachable, it backs up again every `RESYNC_MINUTES` (default 15).
3. For each save folder it lists the files and fetches only those that are new or changed. It then compares the folder as a whole with the last kept version:
   - **changed:** a new version is recorded. Each file is stored compressed under its SHA-256 checksum, so a file that is the same in many versions is stored only once.
   - **unchanged:** nothing new is written.
4. `current/` always holds the newest state of every save folder as plain files.
5. After each backup, versions the retention tiers no longer need are removed, and stored files that no version uses any more are deleted.
6. It checks for signs of lost progress ([warnings](#warnings)) and sends [notifications](#notifications) if you set them up.

To back up after playing, switch on nx2-flow's FTP server or open its Transfer screen. The container notices within `POLL_SECONDS`. You can also press **Back up now** in the web interface.

## Quick start with Docker Compose

```sh
git clone https://github.com/LeanoJ/nx2-savekeeper.git
cd nx2-savekeeper
cp .env.example .env        # set SWITCH_HOST to the console's IP address
docker compose up -d
docker compose logs -f
```

Then open `http://<this machine>:8080`.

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
4. Click **Apply**. Open the web interface from the container's icon → *WebUI*.

The files in the backup folder belong to `nobody:users` (PUID 99, PGID 100), like other Unraid containers.

## The web interface

The web interface runs inside the container on `WEB_PORT` (default 8080). It shows:

- **Your games as a shelf of covers.** The console's own covers are used. Games without one get their icon, or a coloured card with their initials. Under each cover, a strip of 30 ticks shows on which of the last 30 days the save changed.
- **A game's versions**, newest first, for each of its save folders. Each version shows how many files changed, and whether it was kept as the day's, week's or month's last.

What you can do from there:

| Action | What happens |
|---|---|
| **Back up now** | backs up at once, if the console is reachable |
| **Show the files** | lists the version's files: which are new, changed or removed |
| **Download as zip** | the version's files as they are on the console, plus `_savekeeper.json` with each file's checksum |
| **Restore** | compares the version with the console, shows what would be written, then writes it on your confirmation |
| **Copy** | puts the version into another save folder of the same game, with the same preview first |
| **Change cover** | upload a picture, or drop one on the cover. **Use the console's cover** undoes it. |

Restore, copy and confirmed console transfers can write to the console. Only an explicitly enabled automatic link can write during a TTX backup.

The web interface has no login of its own. Set `WEB_PASSWORD` to ask for a password (any user name works), or keep the port to your own network. Set `WEB_PORT=0` to turn it off.

## Warnings

After each backup, nx2-savekeeper looks for two signs that progress may have been left behind:

- **A game saves in a new folder.** For example, you played with the game loader (`save/`) and then started the game through LayeredFS (`lfs-save/`), which keeps its own saves. The game then starts from the beginning, while your progress sits in the other folder. The warning offers **Copy progress**, which copies the other folder's latest version over.
- **A save shrinks** to less than half its previous size (if it was at least 64 KB). Perhaps a new game was started over the old one. The warning leads to the versions, where you can restore the one before.

Warnings appear at the top of the web interface until you dismiss them. `savekeeper events` lists them too.

## Notifications

Set `NOTIFY_URLS` to one or more addresses, separated by commas. The kind of each is recognised from the address:

| Service | Address |
|---|---|
| Home Assistant | `http://homeassistant.local:8123/api/webhook/<webhook id>` |
| ntfy | `https://ntfy.sh/<topic>`, or `ntfy:<address>` for your own server |
| Discord | `https://discord.com/api/webhooks/<id>/<token>` |
| Gotify | `https://gotify.example.org/message?token=<app token>` |
| anything else | `json:<address>`, or any other address: a POST with `{"title", "message", "event", "data"}` |

`NOTIFY_ON` chooses what to be told about:

- **warnings:** the [warnings](#warnings) above.
- **errors:** a backup failed. You are told once, not again until a backup has succeeded.
- **stale:** no backup has succeeded for `NOTIFY_STALE_DAYS` days.
- **backups:** every backup that kept a new version.

The default is `warnings,errors,stale`. To test, run `savekeeper notify-test`, or use **Send a test notification** under the ⓘ button in the web interface.

In Home Assistant, a webhook trigger in an automation receives the JSON. For example, `{{ trigger.json.message }}` gives the text to pass on to your phone.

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
| `KEEP_ALL_DAYS` | `7` | every version younger than this is kept |
| `KEEP_DAILY_DAYS` | `30` | then the day's last version, for this many days |
| `KEEP_WEEKLY_WEEKS` | `12` | then the week's last version, for this many weeks |
| `KEEP_MONTHLY_MONTHS` | `12` | then the month's last version, for this many months |
| `KEEP_MIN_VERSIONS` | `3` | the newest this many versions of each save folder are kept however old they are |
| `INCLUDE_DONOR_SAVES` | `true` | also back up `/nx2/.donor-saves` |
| `EXTRA_PATHS` | empty | more folders to back up, comma-separated absolute paths |
| `NOTIFY_URLS` | empty | where to send [notifications](#notifications), comma-separated |
| `NOTIFY_ON` | `warnings,errors,stale` | what to send: any of `warnings`, `errors`, `stale`, `backups` |
| `NOTIFY_STALE_DAYS` | `7` | when to report that no backup has succeeded (0: never) |
| `UNSS_ENABLED` | `false` | enable OLED uploads, JKSV imports and the pairing screen |
| `UNSS_PASSWORD` | empty | dedicated uNSS password, otherwise WEB_PASSWORD applies. Use HTTPS for credentials |
| `N_LAUNCHER` | `false` | also discover saves under /switch/n-launcher |
| `WEB_PORT` | `8080` | the web interface's port (0: off) |
| `WEB_PASSWORD` | empty | a password for the web interface |
| `ALWAYS_FETCH_BELOW_MB` | `32` | see [Limitations](#limitations) |
| `CONNECT_TIMEOUT` / `TIMEOUT` | `3` / `30` | seconds |
| `DATA_DIR` | `/data` | where the backups go inside the container |
| `TZ` | `Etc/UTC` | time zone for version names, the log and the daily, weekly and monthly tiers, e.g. `Europe/Berlin` |
| `PUID` / `PGID` | `99` / `100` | who owns the files written to `/data` (the Compose file defaults to 1000) |
| `UMASK` | `022` | file permissions mask |

A tier set to `0` is off. With the defaults, a game played every day for a year keeps every version of the last week, then about 23 daily, 8 weekly and 9 monthly ones per save folder. Each version adds only the files that changed.

## Where the backups are

```
data/
  current/
    Example Game [0100aaaa0000b000]/
      lfs-save/                      the newest state, as plain files
  objects/
    3f/3f9c…e1.gz                    every stored file, once, named by its SHA-256
  artwork/
    cover/  icon/  custom/           pictures for the web interface
  savekeeper.db                      versions, their files, warnings and runs (SQLite)
  status.json                        what the service did last
```

The versions themselves are recorded in `savekeeper.db`. To get one as ordinary files, download it as a zip in the web interface, or use `savekeeper export` (see below). `current/` can always be copied as it is.

## Restoring a save

Restoring writes to the console, so it is never done automatically.

First, close the game: go back to the nx2-flow menu. Then switch on nx2-flow's FTP server or open the Transfer screen.

**In the web interface:** open the game, find the version and press its restore button. You see which files would be written before anything is.

**On the command line:**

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

1. It backs up what is on the console right now, as a version marked *taken before a restore*. A restore can therefore be undone the same way.
2. It writes only the files that differ, reads each one back and checks it against the stored checksum.
3. Files on the console that are not in the version are kept by default. `--extra rename` adds `.savekeeper-<label>` to their names, and `--extra delete` removes them.
4. It backs up again, so the restored state shows up as the newest version.

Over FTP, a restore needs the console's FTP server to accept uploads.

**By hand:** `savekeeper export "example game" --version 2 --out /data/export` unpacks a version into a folder; add `--zip` to get a zip file instead. Then copy the files to the console path shown by `versions` with any FTP client.

## Copying a save into another folder

nx2-flow keeps a game's saves in different folders depending on how the game is started: `save/` with the game loader, `lfs-save/<user>/` through LayeredFS. When you switch, the game finds no save and starts over. Copying moves your progress across:

```sh
docker exec nx2-savekeeper savekeeper copy "example game" --from save --to lfs-save           # shows what would change
docker exec nx2-savekeeper savekeeper copy "example game" --from save --to lfs-save --yes     # writes it
```

- `lfs-save` holds one folder per console user (32 hex digits). The copy uses the user folder that is already there, or the only user LayeredFS has used for any game. If there are several, give `--user`.
- `--version` and `--extra` work as for `restore`. As with a restore, the target folder is backed up first.

In the web interface, the copy button on a version does the same.

## Other commands

| Command | What it does |
|---|---|
| `savekeeper sync [--force]` | back up once, now (`--force` fetches every file again) |
| `savekeeper prune [--dry-run]` | apply the retention tiers now |
| `savekeeper events [--limit N]` | warnings and what happened lately |
| `savekeeper notify-test` | send a test notification to every `NOTIFY_URLS` address |
| `savekeeper probe` | show whether FTP and the Transfer screen answer |
| `savekeeper status` | print `status.json` |
| `savekeeper health` | used by Docker's health check |

In the container, start each one with `docker exec nx2-savekeeper`. The service, the web interface and a command run by hand never work on the data at the same time: one waits for the other.

## Upgrading from 0.1

Version 0.1 kept each version as a zip file under `archive/`. On its first start, 0.2 moves their contents into `objects/` and removes the zips. This happens once and can take a minute for large saves.

`RETENTION_DAYS` still works: it keeps every version for that many days and turns the daily, weekly and monthly tiers off. Remove it to use the tiers.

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

The tests run every backup, restore and copy against stand-in consoles: a TTX1 server in `tests/fake_ttx.py`, and pyftpdlib with and without `MLSD`. They check, among other things, that a backup sends no write command. The web interface is plain HTML, CSS and JavaScript in `src/savekeeper/web/static`, with no build step.

Pushing to `main` builds the multi-arch image (amd64, arm64) and publishes it to GHCR as `latest`. A `v*` tag also publishes the version tags.

## License

[MIT](LICENSE)
