# Savekeeper OLED

[Project overview](../README.md) · [Console sync](../docs/console-sync.en.md) · [Ausführliche Anleitung auf Deutsch](README.md)

The app checks the configured profiles when you open it. It can upload local progress and apply a newer Switch 2 backup. The optional Atmosphère service uploads changes after you quit a game. **Only the app writes saves to the OLED.**

## Install the app

1. Follow the [server setup](../docs/console-sync.en.md#server-setup) and complete one Switch 2 backup. Keep separate copies of your original saves.
2. Download **Savekeeper-OLED** from a successful [GitHub Actions run](https://github.com/LeanoJ/nx2-savekeeper/actions). Extract the app to `sdmc:/switch/Savekeeper/Savekeeper.nro`.
3. Next to it, create `config.txt`. Replace the three example lines with your server URL, exact OLED profile name and 32-character Switch 2 user ID from the backed-up `lfs-save` folder.

```text
http://192.0.2.10:8080
Player
0123456789abcdef0123456789abcdef
```

If authentication is enabled, put the password on line four (`UNSS_PASSWORD` takes precedence over `WEB_PASSWORD`). The app uses plain HTTP. Use a trusted home network and keep the port off the public internet.

For additional players, append one line per person, for example `profil=fedcba9876543210fedcba9876543210 Second Player`. Without a password this can start on line four. The app also reads profile lines from the service configuration. Each name and ID must identify a single player.

## First run

Close all games and launch Savekeeper OLED through Album in emuMMC. Check the result for each title and profile, then press **+** to exit.

- **New installation with an empty slot.** Open the app before launching the game. It can populate the slot from a matching Switch 2 backup without a prior JKSV export or uNSS push. If interrupted, reopen the app and leave the `.teil` file in place for recovery.
- **Existing progress.** Identical copies establish a common starting point. If they differ on first use, preserve both and [review the conflict](../docs/console-sync.en.md#conflicts-and-recovery).
- **Switch 2 progress pending.** Check the server's backup time before opening the app. A successful OLED upload alone does not mean the Switch 2 has received it.

## Optional background uploads

1. Download **Savekeeper-Dienst** from [Actions](https://github.com/LeanoJ/nx2-savekeeper/actions). Merge its `atmosphere` and `switch` directories into the SD card root.
2. Copy `sdmc:/switch/Savekeeper/sysmodule/config.example.ini` to `config.ini` in the same folder. Keep the German key names. Replace the sample values and set the same password as in the app if required.

```ini
aktiv=1
server=http://192.0.2.10:8080
passwort=
intervall=60
profil=0123456789abcdef0123456789abcdef Player
```

3. Reboot. The service waits 30 seconds before its first check. Inspect `sdmc:/switch/Savekeeper/sysmodule/log.txt`. It reads account saves only when no game is running. The idle check interval is in minutes (15–1440).

Set `aktiv=0` to pause. If it was disabled at boot, set `aktiv=1` and reboot to resume. To prevent startup, remove `sdmc:/atmosphere/contents/4200534156454B50/flags/boot2.flag` and reboot.

## Troubleshooting

| Symptom | Check |
|---|---|
| HTTP 401 | Verify the password and line order in `config.txt`. |
| Console sync disabled | Set `UNSS_ENABLED=true` and recreate the container. |
| No matching games | Verify the first Switch 2 backup, title ID and user folder. |
| Missing or ambiguous profile | Check spelling, capitalization and duplicate names or IDs. |
| New save absent on OLED | Check the Switch 2 backup time and open the app with games closed. The service only uploads. |
