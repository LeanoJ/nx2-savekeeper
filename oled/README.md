# Savekeeper OLED

Starte die App in der emuMMC über das Album, wenn alle Spiele geschlossen sind. Sie gleicht die installierten Spiele des konfigurierten Profils ab und zeigt pro Titel die ID und das Ergebnis. Mit **+** beendest du die App. Sie läuft nur während des Aufrufs. Die Installation eines Spiels löst keinen Hintergrunddienst aus.

## Einrichtung

1. Verwende Savekeeper ab 0.3.1 mit `UNSS_ENABLED=true`. Der Server braucht eine abgeschlossene NX2-Flow-Sicherung. Die App verwendet HTTP im vertrauenswürdigen Heimnetz. Ist `UNSS_PASSWORD` oder `WEB_PASSWORD` gesetzt, trägst du es als optionale vierte Zeile in die `config.txt` ein. Schalte vorhandenen Zugriffsschutz nicht für die App ab. Gib den Port nicht ins Internet frei.
2. Lade das Artefakt **Savekeeper-OLED** aus einem erfolgreichen GitHub-Actions-Lauf und lege die entpackte Datei unter `sdmc:/switch/Savekeeper/Savekeeper.nro` ab.
3. Erstelle daneben eine `config.txt`. Trage Serveradresse, den Profilnamen auf der OLED und die 32-stellige Benutzer-ID aus dem Switch-2-Ordner `lfs-save` in dieser Reihenfolge ein, optional als vierte Zeile das Passwort. Ab 0.3.2 stören BOM, Windows-Zeilenenden, Leerzeichen am Rand, ein abschließender Schrägstrich und Großbuchstaben in der ID nicht mehr. Das Beispiel enthält Platzhalter.

```text
http://192.0.2.20:8080
Spieler
0123456789abcdef0123456789abcdef
```

Die Zuordnung gilt für alle passenden Spiele dieses Benutzerordners. Prüfe, dass er durchgehend zur richtigen Person gehört. Die App bearbeitet nur eigene Kontospielstände. Sie überspringt mehrdeutige Zuordnungen, geräteweite Daten, BCAT und Ordner ohne passende Benutzer-ID. Das Übertragungslimit beträgt 16 MiB einschließlich Dateinamen und Prüfsumme sowie 1024 Dateien pro Spiel. Spielversion und DLC müssen kompatibel sein.

### Einrichtung vom Windows-PC

`setup-oled.ps1` erledigt Schritt 2 und 3 per FTP, solange auf der OLED eine FTP-App wie ftpd läuft. Das Skript prüft den Server, liest eine vorhandene `config.txt`, ermittelt die Benutzer-ID und lädt App und Konfiguration hoch. Mit `-Game` holt es auf Wunsch eine neue Sicherung von der Switch 2 und legt den neuesten Stand des Spiels als JKSV-Sicherung unter `sdmc:/JKSV/<Spiel>/Switch2 <Datum>/` ab. Wiederherstellen musst du selbst in JKSV, das Skript überschreibt keinen Spielstand. Lege die `Savekeeper.nro` neben das Skript oder in den Download-Ordner.

```powershell
powershell -ExecutionPolicy Bypass -File .\setup-oled.ps1 -Server http://192.0.2.20:8080 -Oled 192.0.2.30 -Game "Teil des Spielnamens"
```

Der PC muss die OLED per FTP und den Server erreichen. Ob die OLED den Server erreicht, zeigt erst die App selbst.

## Erster Start und Folgesynchronisation

- **Frisch installiert** – Starte Savekeeper OLED vor dem ersten Spielstart. Ist der lokale Speicherplatz leer, lädt die App den neuesten gesicherten Stand und prüft jede Datei vor dem Speichern. Der Server erhält anschließend den zurückgelesenen Inhalt als Bestätigung. Bei einem Verbindungsabbruch erneut öffnen. Ab 0.3.3 speichert die App dabei in mehreren Schritten, weil manche Spiele pro Speichervorgang nicht mehr als ihren eigenen Spielstand zulassen. Wird sie mittendrin unterbrochen, erkennt sie den angefangenen Stand beim nächsten Start an der `.teil`-Datei neben der NRO und beginnt neu.
- **Bereits gespielt** – Bei unbekanntem abweichendem Stand stoppt der Erstabgleich. Bewahre beide Stände auf und prüfe sie separat. Lösche den lokalen Stand nicht. Identische Daten bilden einen gemeinsamen Ausgangsstand. Die App speichert dazu eine Prüfsumme neben der NRO.
- **Weiter auf der OLED** – Nach dem Spielen auf der Switch 2 zuerst den erfolgreichen Server-Backupzeitpunkt prüfen. Dann Savekeeper OLED öffnen. Eine geänderte Switch-2-Sicherung wird nur bei unverändertem lokalem Ausgangsstand, passender Dateiliste und ohne auffällig geschrumpfte Dateien übernommen.
- **Weiter auf der Switch 2** – Nach Spielende Savekeeper OLED öffnen. Lokaler Fortschritt wird bei eindeutiger Zuordnung versioniert. Bei FTP erfordert das Zurückschreiben eine Bestätigung in der Weboberfläche. Für den automatischen Rückweg nach einem erfolgreichen Test bei gleichem Stand **Automatik aktivieren** und den Transferbildschirm mit TTX verwenden. Vor dem Spielen den Abgleich prüfen.
- **Konflikt** – Bei unabhängigen Änderungen bleiben beide Stände getrennt. Nutze keine zweite Synchronisations-App parallel für dieselben Titel.

## Fehlersuche

Die App zeigt beim Start die Serveradresse aus der `config.txt` und die IP-Adresse der OLED. Bei einem Fehler nennt sie den Grund:

| Meldung | Bedeutung |
| --- | --- |
| `Netzwerkfehler 6` oder `3` | Adresse in Zeile 1 ist keine gültige IP oder falsch geschrieben, z. B. ein Tippfehler wie `.256`. |
| `Netzwerkfehler 7` | Auf dieser IP und diesem Port antwortet nichts, oder ein Router blockt aktiv. Adresse, Port-Freigabe des Containers und Firewall prüfen. |
| `Netzwerkfehler 28` | Keine Antwort. Typisch, wenn OLED und Server in verschiedenen Netzen oder VLANs liegen und der Router den Weg nicht erlaubt. Die App weist darauf hin, wenn die ersten drei Zahlen der IPs abweichen. |
| `HTTP 401` | Der Server hat ein Passwort. Als vierte Zeile in die `config.txt` eintragen. |
| `HTTP 404: Console sync disabled` | Am Server `UNSS_ENABLED=true` setzen und den Container neu starten. |
| `Server bietet 0 Spiele …` | Verbindung klappt, aber zu dieser Benutzer-ID gibt es keine eindeutige Switch-2-Sicherung. ID und letzte Sicherung prüfen. |
| `Speichern fehlgeschlagen (Fehler …)` | Die Konsole hat das Speichern abgelehnt. Ein vorhandener Stand wird immer in einem einzigen Vorgang ersetzt und bleibt bei einem Fehler unverändert. Ist die Änderung dafür zu groß, den Switch-2-Stand über JKSV wiederherstellen. Vor 0.3.3 trat das auch bei leerem Speicherplatz auf. |
| `Konflikt - Stand bleibt erhalten` | Die OLED hat schon einen eigenen, abweichenden Stand. Die App überschreibt ihn nicht. |

Zum Test vom PC aus im selben Netz wie die OLED: `http://SERVER:8080/users/test/keeper/0123456789abcdef0123456789abcdef` im Browser öffnen. `Invalid client` bedeutet, dass der Server erreichbar ist und der Abgleich aktiv ist. `Console sync disabled` bedeutet, dass `UNSS_ENABLED` fehlt.

## Selbst bauen

Im Ordner `oled` mit installiertem devkitA64, libnx und switch-curl `bash build.sh` starten. Das Ergebnis liegt in `out/Savekeeper.nro`. `tests/test_oled_app.py` prüft die App unter Linux mit einem simulierten Speicherplatz gegen den echten Server. Die CI verwendet ein festes devkitPro-Image. Die Konfigurationsdatei gehört nur auf die eigene SD-Karte.
