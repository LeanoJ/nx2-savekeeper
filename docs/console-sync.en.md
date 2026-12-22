# Sync saves between Switch OLED and Switch 2

[Project overview](../README.md) · [OLED app](../oled/README.en.md) · [Ausführliche Anleitung auf Deutsch](console-sync.md)

Start with one game and one player. Both consoles must already run the game. Check that the title ID, updates and DLC match. Use a game with a local account save.

## Server setup

1. Keep independent copies of both saves. For the OLED, use [JKSV](https://github.com/J-D-K/JKSV) and copy the export to a PC. Check the active profile and storage environment. sysMMC and emuMMC have separate saves.
2. Follow the [Docker Compose](../README.md#quick-start-with-docker-compose) or [Unraid](../README.md#unraid) instructions. Before upgrading, stop the container and copy the complete data directory, including the database and objects.
3. Set `SWITCH_HOST` to the **Switch 2** address and `UNSS_ENABLED=true`. Leave the web port enabled. Apply the changes in Unraid or run `docker compose up -d`. Use the **server** address in the OLED app. Keep the service on your trusted LAN.
4. Close the game and open nx2-flow's Transfer screen or enable FTP. Select **Back up now** and verify the backup in the web interface. For profile sync, back up at least one known LayeredFS game per Switch 2 user.
5. [Set up Savekeeper OLED](../oled/README.en.md). Open it to upload local progress or initialize an empty OLED slot. The optional background service can take over uploads later.

## Link a player or a single game

In **Console sync**, check the OLED player against the full Switch 2 user ID in a known game's `lfs-save/<user ID>` folder. A nickname alone is insufficient.

- **Profile sync (0.4.0 onward).** Save one mapping per player. Matching default slots can sync automatically. For a recognized game with an OLED backup, a background FTP backup can initialize a missing default slot in a new game directory. For an existing title, open the Transfer screen or confirm **Sync now**. Ambiguous slots and previously removed saves are skipped.
- **One game.** Link the matching title ID and user slot. Each slot belongs to one OLED profile. When the copies agree, select **Enable auto** for the tested slot.

Keep games closed until verification finishes. FTP cannot tell whether a game is running. **Sync now** confirms this for all enabled games in that run. You can exclude individual games or pause profile automation while backups continue.

## Switching consoles

| Last played on | Before you resume |
|---|---|
| OLED | Close the game and confirm the service or app uploaded it. For automatic writes to existing enabled slots, open the Switch 2 Transfer screen and wait for a TTX backup. With FTP, confirm **Sync now**. |
| Switch 2 | Close the game and verify a successful server backup. Launch Savekeeper OLED and check the result for your profile before starting the game. |

With `PROTOCOL=auto`, FTP takes priority. If both are available, turn off FTP or set `PROTOCOL=ttx` to use the Transfer screen for automatic writes.

## Conflicts and recovery

Savekeeper compares both sides with the last matching backup. If both changed or the first copies differ, keep both versions and inspect the progress before choosing a direction. Timestamps alone cannot settle a conflict. A changed file list or a file shrinking below half its earlier size can pause automation.

If unsure, pause automation and export both copies. Verify the player, game and backup contents before restoring. Unlinking removes the comparison baseline but keeps backups. OLED versions are retained indefinitely. The interface shows the latest 50 per game and profile. Monitor disk usage and keep a separate complete data copy before any downgrade.

## Alternative workflow with uNSS or JKSV

Savekeeper can receive [uNSS](https://github.com/prodeveloper0/uNSS) pushes on its web port. See the [client template](../examples/uNSS/config.ini). A JKSV ZIP with the save files at its root creates a server version only. The uNSS return path requires a real push.

For an enabled matching slot, **Push to Server** from the OLED before the Switch 2 TTX backup. If the Switch 2 copy changed, the backup can authorize one pull within ten minutes. Another OLED upload cancels that approval. **Pull** restores all approved games for that player. Confirm the result with a matching backup afterward.

Savekeeper compares the `saves/` part of uNSS archives. The client can also replace `bcat/` data, so back up extra data separately. Uploads are limited to 512 MiB compressed, 1 GiB unpacked and 16,384 entries.
