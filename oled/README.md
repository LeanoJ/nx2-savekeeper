# Savekeeper OLED

Starte die App in der emuMMC über das Album, wenn alle Spiele geschlossen sind. Sie gleicht die installierten Spiele des konfigurierten Profils ab und zeigt pro Titel die ID und das Ergebnis. Mit **+** beendest du die App. Sie läuft nur während des Aufrufs. Die Installation eines Spiels löst keinen Hintergrunddienst aus.

## Einrichtung

1. Verwende Savekeeper ab 0.3.1 mit `UNSS_ENABLED=true`. Der Server braucht eine abgeschlossene NX2-Flow-Sicherung. Die App verwendet HTTP im vertrauenswürdigen Heimnetz. Sie unterstützt derzeit keine Passworteingabe. Schalte vorhandenen Zugriffsschutz nicht für die App ab. Gib den Port nicht ins Internet frei.
2. Lade das Artefakt **Savekeeper-OLED** aus einem erfolgreichen GitHub-Actions-Lauf und lege die entpackte Datei unter `sdmc:/switch/Savekeeper/Savekeeper.nro` ab.
3. Erstelle daneben eine `config.txt` als UTF-8 ohne BOM. Trage Serveradresse ohne abschließenden Schrägstrich, eindeutigen OLED-Spitznamen und die 32-stellige Benutzer-ID aus dem Switch-2-Ordner `lfs-save` in dieser Reihenfolge ein. Verwende Kleinbuchstaben für die ID. Das Beispiel enthält Platzhalter.

```text
http://192.0.2.20:8080
Spieler
0123456789abcdef0123456789abcdef
```

Die Zuordnung gilt für alle passenden Spiele dieses Benutzerordners. Prüfe, dass er durchgehend zur richtigen Person gehört. Die App bearbeitet nur eigene Kontospielstände. Sie überspringt mehrdeutige Zuordnungen, geräteweite Daten, BCAT und Ordner ohne passende Benutzer-ID. Das Übertragungslimit beträgt 16 MiB einschließlich Dateinamen und Prüfsumme sowie 1024 Dateien pro Spiel. Spielversion und DLC müssen kompatibel sein.

## Erster Start und Folgesynchronisation

- **Frisch installiert** – Starte Savekeeper OLED vor dem ersten Spielstart. Ist der lokale Speicherplatz leer, lädt die App den neuesten gesicherten Stand und prüft jede Datei vor dem Speichern. Der Server erhält anschließend den zurückgelesenen Inhalt als Bestätigung. Bei einem Verbindungsabbruch erneut öffnen.
- **Bereits gespielt** – Bei unbekanntem abweichendem Stand stoppt der Erstabgleich. Bewahre beide Stände auf und prüfe sie separat. Lösche den lokalen Stand nicht. Identische Daten bilden einen gemeinsamen Ausgangsstand. Die App speichert dazu eine Prüfsumme neben der NRO.
- **Weiter auf der OLED** – Nach dem Spielen auf der Switch 2 zuerst den erfolgreichen Server-Backupzeitpunkt prüfen. Dann Savekeeper OLED öffnen. Eine geänderte Switch-2-Sicherung wird nur bei unverändertem lokalem Ausgangsstand, passender Dateiliste und ohne auffällig geschrumpfte Dateien übernommen.
- **Weiter auf der Switch 2** – Nach Spielende Savekeeper OLED öffnen. Lokaler Fortschritt wird bei eindeutiger Zuordnung versioniert. Bei FTP erfordert das Zurückschreiben eine Bestätigung in der Weboberfläche. Für den automatischen Rückweg nach einem erfolgreichen Test bei gleichem Stand **Automatik aktivieren** und den Transferbildschirm mit TTX verwenden. Vor dem Spielen den Abgleich prüfen.
- **Konflikt** – Bei unabhängigen Änderungen bleiben beide Stände getrennt. Nutze keine zweite Synchronisations-App parallel für dieselben Titel.

## Selbst bauen

Im Ordner `oled` mit installiertem devkitA64, libnx und switch-curl `bash build.sh` starten. Das Ergebnis liegt in `out/Savekeeper.nro`. Die CI verwendet ein festes devkitPro-Image. Die Konfigurationsdatei gehört nur auf die eigene SD-Karte.
