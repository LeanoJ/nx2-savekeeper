# Savekeeper OLED

[English setup guide](README.en.md)

Starte die App in der emuMMC über das Album, wenn alle Spiele geschlossen sind. Sie gleicht die installierten Spiele aller eingetragenen Profile nacheinander ab und zeigt je Profil pro Titel die ID und das Ergebnis. Mit **+** beendest du die App. Sie läuft nur während des Aufrufs. Die Installation eines Spiels löst keinen Hintergrunddienst aus.

Optional lädt der [Savekeeper-Dienst](#hintergrunddienst) geänderte Spielstände nach jedem Spiel automatisch hoch. Er schreibt nie einen Spielstand auf die OLED. Einen neueren Switch-2-Stand übernimmst du weiterhin mit der App.

## Einrichtung

1. Verwende Savekeeper ab 0.3.1 mit `UNSS_ENABLED=true`. Der Server braucht eine abgeschlossene NX2-Flow-Sicherung. Die App verwendet HTTP im vertrauenswürdigen Heimnetz. Ist `UNSS_PASSWORD` oder `WEB_PASSWORD` gesetzt, trägst du es als optionale vierte Zeile in die `config.txt` ein. Schalte vorhandenen Zugriffsschutz nicht für die App ab. Gib den Port nicht ins Internet frei.
2. Lade das Artefakt **Savekeeper-OLED** aus einem erfolgreichen GitHub-Actions-Lauf und lege die entpackte Datei unter `sdmc:/switch/Savekeeper/Savekeeper.nro` ab.
3. Erstelle daneben eine `config.txt`. Trage Serveradresse, den Profilnamen auf der OLED und die 32-stellige Benutzer-ID aus dem Switch-2-Ordner `lfs-save` in dieser Reihenfolge ein, optional als vierte Zeile das Passwort. Ab 0.3.2 stören BOM, Windows-Zeilenenden, Leerzeichen am Rand, ein abschließender Schrägstrich und Großbuchstaben in der ID nicht mehr. Das Beispiel enthält Platzhalter.

```text
http://192.0.2.20:8080
Spieler
0123456789abcdef0123456789abcdef
```

Ab 0.3.4 gleicht die App mehrere Personen in einem Lauf ab. Jede weitere Person steht als eigene Zeile `profil=<Benutzer-ID> <Profilname>` ab Zeile 4 der `config.txt`, wie beim [Hintergrunddienst](#installation). Ohne Passwort darf Zeile 4 leer bleiben oder gleich die erste `profil=`-Zeile sein. Ist der Dienst eingerichtet, liest die App zusätzlich die `profil=`-Zeilen aus seiner `config.ini`. Dann musst du keine Person doppelt eintragen. Eine Zeile, deren ID oder Name schon für eine andere Person vergeben ist, überspringt die App mit einem Hinweis. Fehlt ein Profil auf der OLED, geht es mit den übrigen weiter.

```text
http://192.0.2.20:8080
Spieler
0123456789abcdef0123456789abcdef

profil=fedcba9876543210fedcba9876543210 Zweitprofil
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
- **Weiter auf der OLED** – Nach dem Spielen auf der Switch 2 zuerst den erfolgreichen Server-Backupzeitpunkt prüfen. Dann Savekeeper OLED öffnen. Eine geänderte Switch-2-Sicherung wird nur bei unverändertem lokalem Ausgangsstand, passender Dateiliste und ohne auffällig geschrumpfte Dateien übernommen. Ausgangsstand ist der letzte OLED-Stand auf dem Server, auch wenn er per uNSS oder JKSV-Import dorthin kam.
- **Weiter auf der Switch 2** – Nach Spielende Savekeeper OLED öffnen. Lokaler Fortschritt wird bei eindeutiger Zuordnung versioniert. Bei FTP erfordert das Zurückschreiben eine Bestätigung in der Weboberfläche. Für den automatischen Rückweg nach einem erfolgreichen Test bei gleichem Stand **Automatik aktivieren** und den Transferbildschirm mit TTX verwenden. Vor dem Spielen den Abgleich prüfen.
- **Neues Spiel für ein Profil** – Spielt eine Person auf der OLED ein Spiel, das auf der Switch 2 bisher nur andere Profile haben, lädt die App den OLED-Stand hoch und meldet `OLED gesichert, Switch 2 ausstehend`. Der Hintergrunddienst macht das ebenso. Voraussetzung: Savekeeper ab dieser Version, das Spiel nutzt auf der Switch 2 den Standardordner `lfs-save`, und die Person ist unter **Konsolenabgleich → Profil** ihrer Switch-2-Benutzer-ID zugeordnet. Die nächste Sicherung legt daraus den Ordner auf der Switch 2 an. Liegt der Spielordner dort schon, braucht es bei FTP einmal **Jetzt abgleichen** oder den TTX-Transferbildschirm. uNSS ist dafür nicht nötig.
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
| `<Name>: OLED-Profil fehlt oder ist nicht eindeutig` | Kein oder mehr als ein Profil auf der OLED trägt genau diesen Namen. Groß- und Kleinschreibung beachten. Die übrigen Profile gleicht die App trotzdem ab. |
| `… - uebersprungen` | Eine `profil=`-Zeile ist falsch geschrieben, oder ihre ID oder ihr Name gehört schon zu einer anderen Person. |

Zum Test vom PC aus im selben Netz wie die OLED: `http://SERVER:8080/users/test/keeper/0123456789abcdef0123456789abcdef` im Browser öffnen. `Invalid client` bedeutet, dass der Server erreichbar ist und der Abgleich aktiv ist. `Console sync disabled` bedeutet, dass `UNSS_ENABLED` fehlt.

## Hintergrunddienst

Der Savekeeper-Dienst ist ein Atmosphère-Sysmodul (Programm-ID `4200534156454B50`), das mit der Konsole startet. Stufe 1 lädt nur hoch:

- Nach jedem beendeten Spiel, einmal nach dem Start und sonst alle `intervall` Minuten liest er die Spielstände der eingetragenen Profile. Er hängt sie dabei nur lesend ein.
- Was sich seit der letzten Antwort des Servers geändert hat, schickt er im Modus „nur hochladen“ an Savekeeper. Unveränderte Stände erkennt er an der Prüfsumme und sendet sie nicht erneut.
- Er schreibt nie einen Spielstand auf die OLED. Liegt auf dem Server ein neuerer Switch-2-Stand, vermerkt er das nur im Protokoll. Übernehmen musst du ihn wie bisher mit Savekeeper OLED.
- Solange ein Spiel läuft, fasst er keinen Spielstand an. Das gilt auch für ein im HOME-Menü angehaltenes Spiel und für das Album mit Homebrew wie JKSV oder Savekeeper OLED. Startet ein Spiel mitten im Durchlauf, bricht er ab und macht nach dem Schließen weiter.
- Zur Switch 2 kommt ein hochgeladener Stand wie bisher: mit **Automatik aktivieren** für den Slot und dem TTX-Transferbildschirm oder manuell mit **Zur Switch 2**.
- Ab 0.1.3 lädt er auch den ersten OLED-Stand eines Spiels hoch, das die Person auf der Switch 2 noch nicht hat. Die Voraussetzungen stehen unter [Neues Spiel für ein Profil](#erster-start-und-folgesynchronisation).
- Ab 0.1.4 sichert er auch Spiele, die es nur auf der OLED gibt. Er liest dafür selbst, welche Kontospielstände die eingetragenen Profile auf der OLED haben. Der Server bewahrt sie als OLED-Versionen auf und schickt nie etwas zurück. Im Protokoll steht `nur auf der OLED - gesichert`. Das Spiel steht mit Bild im Regal, mit der Kennzeichnung **OLED**. Ein Klick zeigt unter den Konsolen, wann jede Konsole es zuletzt gesichert hat. Unter dem Reiter **OLED · Name** kannst du jeden Stand als ZIP herunterladen. Dafür braucht der Server Savekeeper ab dieser Version.

### Voraussetzungen

- Atmosphère auf der OLED (emuMMC oder CFW auf dem sysMMC).
- Ein Savekeeper-Server mit `UNSS_ENABLED=true`, am besten in der Version, die zusammen mit dem Dienst erscheint. Ältere Server kennen den Modus „nur hochladen“ nicht und schicken wie bei der App den neueren Switch-2-Stand zurück. Der Dienst verwirft diese Antwort und schreibt nichts.
- Ein gemeinsamer Ausgangsstand je Spiel und Profil, wie bei der App. Haben OLED und Switch 2 noch nie denselben Stand gehabt, lädt der Dienst nichts hoch und meldet `Konflikt oder erster Abgleich`. Dann entscheidest du in der Weboberfläche oder gleichst einmal mit der App ab.
- Kein zweiter Synchronisationsdienst für dieselben Spiele, etwa der uNSS-Hintergrunddienst.

Vor dem ersten Einsatz die Spielstände der OLED mit JKSV sichern.

### Installation

1. Lade das Artefakt **Savekeeper-Dienst** aus einem erfolgreichen GitHub-Actions-Lauf und entpacke es. Es enthält die Ordner `atmosphere` und `switch` in der Anordnung der SD-Karte:
   - `atmosphere/contents/4200534156454B50/exefs.nsp`
   - `atmosphere/contents/4200534156454B50/flags/boot2.flag`
   - `switch/Savekeeper/sysmodule/config.example.ini`
2. Kopiere beide Ordner in das Hauptverzeichnis der SD-Karte. Vorhandene Ordner werden dabei nur ergänzt.
3. Kopiere `sdmc:/switch/Savekeeper/sysmodule/config.example.ini` im selben Ordner nach `config.ini` und trage deine Werte ein. Das Beispiel enthält Platzhalter:

   ```ini
   aktiv=1
   server=http://192.0.2.20:8080
   passwort=
   intervall=60
   profil=0123456789abcdef0123456789abcdef Spieler
   profil=fedcba9876543210fedcba9876543210 Zweitprofil
   ```

   - `server` und `passwort` sind dieselben Werte wie in der `config.txt` der App. Ohne Portangabe gilt Port 80.
   - `intervall` gilt, solange kein Spiel beendet wird: 15 bis 1440 Minuten, ohne Eintrag 60.
   - Je Person eine `profil=`-Zeile: zuerst die 32-stellige Benutzer-ID aus dem Switch-2-Ordner `lfs-save`, dann der Profilname auf der OLED. Auf Groß- und Kleinschreibung achten. Beliebig viele Personen sind möglich. Savekeeper OLED ab 0.3.4 übernimmt diese Zeilen.
   - BOM, Windows-Zeilenenden und Kommentarzeilen mit `#` sind erlaubt.
4. Starte die Konsole neu. Der Dienst wartet 30 Sekunden, bis die Systemmodule laufen, und gleicht dann zum ersten Mal ab. Das Ergebnis steht in `sdmc:/switch/Savekeeper/sysmodule/log.txt`.

### Abschalten und Entfernen

- **Pausieren:** In der `config.ini` `aktiv=0` eintragen. Der laufende Dienst liest die Datei alle 30 Sekunden neu und pausiert dann. Mit `aktiv=1` geht es weiter. Startet die Konsole mit `aktiv=0`, beendet sich der Dienst sofort. Ein späteres `aktiv=1` wirkt dann erst nach einem Neustart. Ein Fehler in der `config.ini` wirkt wie `aktiv=0` und steht im Protokoll.
- **Nicht mehr starten:** `sdmc:/atmosphere/contents/4200534156454B50/flags/boot2.flag` löschen und neu starten. Startet die Konsole nicht mehr, die SD-Karte am PC einlegen und die Datei dort löschen.
- **Entfernen:** Die Ordner `sdmc:/atmosphere/contents/4200534156454B50` und `sdmc:/switch/Savekeeper/sysmodule` löschen und neu starten. Savekeeper OLED und ihre Dateien bleiben erhalten.

### Protokoll und Dateien

Alle Dateien des Dienstes liegen in `sdmc:/switch/Savekeeper/sysmodule/`.

| Datei | Inhalt |
| --- | --- |
| `config.ini` | Einstellungen |
| `log.txt` | Protokoll. Ab 256 KiB wird es zu `log.old.txt` und beginnt neu. |
| `state.txt` | Prüfsumme und letzte Serverantwort je Profil und Spiel. Wer sie löscht, lässt beim nächsten Durchlauf alle Stände erneut prüfen. Der Server legt dabei keine doppelten Versionen an. |
| `upload.tmp` | Zwischenspeicher während eines Uploads. Er wird danach gelöscht. |
| `.running`, `.crashes` | Absturzsicherung |

Nach `gleich wie auf der Switch 2`, `hochgeladen` und `Switch 2 ist neuer` aktualisiert der Dienst außerdem die Prüfdatei der App neben der NRO. So erkennt Savekeeper OLED den Stand als dem Server bekannt und übernimmt einen neueren Switch-2-Stand, auch wenn der letzte OLED-Stand per uNSS auf den Server kam.

| Meldung im Protokoll | Bedeutung |
| --- | --- |
| `gleich wie auf der Switch 2 - synchronisiert` | Beide Seiten haben denselben Stand. |
| `hochgeladen, Switch 2 ausstehend` | Der neue OLED-Stand liegt auf dem Server. Er geht per Automatik und TTX oder mit **Zur Switch 2** weiter. |
| `Switch 2 ist neuer - OLED unveraendert` | Auf dem Server liegt ein neuerer Switch-2-Stand. Zum Übernehmen Savekeeper OLED starten. |
| `Konflikt oder erster Abgleich` | Beide Seiten haben sich geändert, oder es gibt noch keinen gemeinsamen Ausgangsstand. In der Weboberfläche entscheiden. Der Dienst versucht es erst nach der nächsten Änderung auf der OLED erneut. |
| `Uebernahme der App nicht abgeschlossen (.teil)` | Die App wurde beim Füllen eines leeren Speicherplatzes unterbrochen. Savekeeper OLED erneut starten. Bis dahin lädt der Dienst dieses Spiel nicht hoch. |
| `nicht hochgeladen - …` | Server nicht erreichbar, Passwort falsch oder Sicherung läuft. Neuer Versuch nach 5 Minuten. |
| `abgelehnt - HTTP …` | Der Server lehnt diesen Stand ab. Neuer Versuch erst nach einer Änderung auf der OLED. |
| `Profil nicht auf der OLED` | Den Profilnamen in der `config.ini` prüfen. |
| `mehr als 16 MiB oder 1024 Dateien` | Zu groß für den Abgleich. Dieses Spiel mit JKSV sichern. |
| `Spielerkennung nicht verfuegbar` | Der Dienst kann nicht feststellen, ob ein Spiel läuft, und fasst deshalb nichts an. |
| `Pools …`, `Heap …` | Freier Systemspeicher beim Start und Verbrauch nach jedem Durchlauf |

### Absturzsicherung

Die Regeln stammen vom uNSS-Hintergrunddienst. Der Dienst vermerkt in `.running`, ob er gerade startet oder abgleicht. Findet er beim nächsten Start einen neuen Absturzbericht mit seiner ID in `atmosphere/crash_reports` oder einen neuen Eintrag in `atmosphere/fatal_reports`, reagiert er so:

- **Absturz beim Start:** Er benennt `boot2.flag` in `boot2.flag.crashed` um und beendet sich. Die Konsole startet beim nächsten Mal ohne ihn.
- **Eigener Absturz während eines Durchlaufs:** Er pausiert 5 Minuten, beim nächsten Mal 20 Minuten, dann 80 Minuten und danach jeweils 120 Minuten.
- **Systemabsturz während eines Durchlaufs:** Ein Eintrag in `fatal_reports` lässt sich keinem Prozess zuordnen. Er pausiert deshalb gleich 120 Minuten. Beim zweiten Absturz in Folge schaltet er sich wie beim Start ab.

Ein fertiger Durchlauf setzt die Zählung zurück.

Zum Wiedereinschalten die Ursache im Protokoll prüfen, `boot2.flag.crashed` in `boot2.flag` umbenennen und neu starten.

Der Dienst belegt 512 KiB Arbeitsspeicher und 32 KiB Stack aus dem Systemspeicher, halb so viel wie der uNSS-Dienst. Laufen weitere Sysmodule, nach dem ersten Start die Zeilen `Pools …` im Protokoll prüfen.

### Grenzen von Stufe 1

- Nur hochladen. Einen Switch-2-Stand bringt weiterhin Savekeeper OLED auf die OLED.
- Nur Kontospielstände der eingetragenen Profile und nur Spiele, die der Server für diese Benutzer-ID eindeutig anbietet oder als neues Spiel des Profils annimmt. Geräteweite Spielstände, BCAT und mehrdeutige Zuordnungen bleiben außen vor.
- Höchstens 16 MiB einschließlich Dateinamen und Prüfsumme und 1024 Dateien pro Spiel.
- Nur HTTP im Heimnetz, ohne Verschlüsselung. Das Passwort steht im Klartext auf der SD-Karte.
- Während ein Spiel läuft, wird nichts übertragen, auch wenn es stundenlang offen bleibt. Fortschritt geht dabei nicht verloren: Er wird nach dem Schließen hochgeladen.
- Der Dienst sieht alle 30 Sekunden nach, ob ein Spiel läuft. Ein Spiel, das kürzer offen war, kann er übersehen. Dann lädt er beim nächsten Intervall hoch.
- Ohne Netz bleibt alles liegen. Neuer Versuch nach 5 Minuten oder nach dem nächsten Spiel.
- Der Dienst wurde unter Linux mit einer simulierten Konsole gegen den echten Server getestet. Den ersten Test auf einer echten OLED machst du selbst.

## Selbst bauen

Im Ordner `oled` mit installiertem devkitA64, libnx und switch-curl `bash build.sh` starten. Das Ergebnis liegt in `out/Savekeeper.nro`. `tests/test_oled_app.py` prüft die App unter Linux mit einem simulierten Speicherplatz gegen den echten Server. Die CI verwendet ein festes devkitPro-Image. Die Konfigurationsdatei gehört nur auf die eigene SD-Karte.

Den Dienst baut `bash build.sh` im Ordner `oled/sysmodule`. Er braucht nur devkitA64 und libnx. Die Dateien für die SD-Karte liegen danach in `out/sd`. `tests/test_oled_sysmodule.py` startet den Dienst unter Linux mit simulierter Konsole und virtueller Uhr gegen den echten Server. Die simulierte Konsole bricht den Lauf ab, sobald ein Spielstand während eines Spiels eingehängt oder ein nur lesend eingehängter Stand verändert wird.
