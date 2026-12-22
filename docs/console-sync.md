# Spielstände zwischen OLED und Switch 2

[English setup guide](console-sync.en.md)

Für eine neu installierte OLED-Version mit leerem Spielstand kannst du ab Version 0.3.1 direkt [Savekeeper OLED](../oled/README.md) öffnen. Die folgenden Schritte mit JKSV und uNSS beschreiben den separaten manuellen Weg.

Savekeeper kann im Heimnetz die Serverrolle für [uNX Save Sync (uNSS)](https://github.com/prodeveloper0/uNSS) übernehmen. Ein separater uNSS-Server und FTP auf der OLED sind dafür nicht erforderlich. Der Abgleich betrifft Spielstände. Die Spiele müssen auf beiden Geräten bereits laufen.

## Profilautomatik ab 0.4.0

1. Sichere die OLED-Spielstände auf dem Server. Starte für jeden Switch-2-Benutzer mindestens ein bekanntes Spiel mit LayeredFS und sichere es einmal. So kann Savekeeper die Benutzerordner anzeigen. Für neue Spiele desselben Profils entfällt dieser Schritt. Den ersten OLED-Stand eines solchen Spiels laden ab dieser Version auch [Savekeeper OLED und der Savekeeper-Dienst](../oled/README.md#erster-start-und-folgesynchronisation) hoch, ohne uNSS.
2. Öffne **Konsolenabgleich → Profil** und prüfe die vollständige Switch-2-Benutzer-ID anhand bekannter Spiele. Ein Spitzname allein identifiziert das Konto nicht. Speichere die Zuordnung einmal pro Person. Sie gilt für den Standardordner `lfs-save/<Benutzer-ID>`. Bereits verknüpfte, übereinstimmende Standardspielstände werden dabei für die Automatik aktiviert.
3. Übertrage das vollständige Grundspiel nach `/nx2-flow/games/`. Für die Erkennung braucht Savekeeper die Basis-ID in eckigen Klammern im Dateinamen einer NSP-, XCI- oder NUP-Datei oder ein entpacktes Spiel mit `title_id` in `info.txt`. Ein Update allein reicht nicht. Prüfe Edition und Version selbst.
4. Lass das Spiel geschlossen, bis Savekeeper **Synchronisiert** anzeigt. Bei einem neuen Titel kann bereits ein FTP-Backup den fehlenden Benutzerordner vorbereiten. Savekeeper prüft die OLED-Dateien, liest die Kopien zurück und prüft nach dem Umbenennen den gesamten Speicherplatz. Bei einem bestehenden Titel mit fehlendem Benutzerordner öffne den TTX-Transferbildschirm oder bestätige **Jetzt abgleichen**. Bereits angelegte leere Benutzerordner, andere Speichermodi, mehrere Slot-Varianten und früher gesicherte, inzwischen entfernte Spielstände werden übersprungen.
5. Sind beide Spielstände vorhanden und unterschiedlich, wähle beim ersten Mal bewusst die Richtung. Bei Bedarf anschließend die Automatik für diesen Slot aktivieren. Bei identischen Kopien erfolgt die Aktivierung für neu verknüpfte Spiele automatisch. **Ausnehmen** stoppt die Automatik eines Spiels. **Automatik pausieren** gilt für alle Profile, Sicherungen laufen weiter. Eine getrennte Verbindung bleibt ausgenommen, bis du die Ausnahme entfernst.

Bei FTP kann der Server laufende Spiele nicht erkennen. **Jetzt abgleichen** bestätigt einmal pro Durchlauf, dass alle Spiele geschlossen sind. Dieser Durchlauf kann alle aktivierten Spielstände aktualisieren. Lass die Spiele bis zum Abschluss geschlossen. Für den automatischen Abgleich bestehender Stände ohne Webbestätigung verwende TTX. Zum Übernehmen auf der OLED musst du weiterhin die passende App starten. Den Weg von der OLED zum Server kann optional der [Savekeeper-Dienst](../oled/README.md#hintergrunddienst) übernehmen. Dieses Atmosphère-Sysmodul lädt geänderte Spielstände der eingetragenen Profile nach jedem Spiel automatisch hoch und schreibt selbst nie einen Spielstand. Installation, Abschalten und Grenzen stehen in der [Anleitung](../oled/README.md#hintergrunddienst).

Bei einem abgebrochenen Ersttransfer kontrolliere das Ziel, bevor du spielst. Ein temporärer FTP-Ordner mit Präfix `.keeper-` oder ein unvollständiges TTX-Ziel kann zurückbleiben. Prüfe den Fehler im Ereignisprotokoll und beide Sicherungen vor einer erneuten Freigabe. Die Erkennung im Spiel selbst muss beim ersten Start geprüft werden.

## Vor dem ersten Test

1. Die ursprünglichen Spielstände mit [JKSV](https://github.com/J-D-K/JKSV) pro Profil sichern und die Originalkopien separat auf dem PC aufbewahren. Prüfen, ob die Spielzeit und der Fortschritt stimmen. Das Originalsystem und ein getrenntes emuMMC führen eigene Spielstände.
2. Falls ihr auf dem emuMMC weiterspielt, die Sicherung dort im richtigen Profil mit JKSV einspielen. Bei CFW auf demselben sysMMC ist in der Regel keine Kopie erforderlich. uNSS sieht den gerade aktiven Speicher und läuft nur unter CFW. Ein späterer Start der Originalfirmware bezieht Änderungen aus dem emuMMC nicht automatisch.
3. Für den ersten Versuch ein unkritisches Spiel mit lokalem Nutzerspielstand, derselben Title-ID, gleichem Update und passenden DLCs wählen. Ein neues Testprofil ist sinnvoll. Geräteweite Spielstände wie Inseln, reine Online-Fortschritte, Systemdaten und inkompatible Editionen sind nicht für den automatischen Abgleich vorgesehen.
4. Auf der Switch 2 im gewünschten Benutzer und Slot einmal speichern. Das Spiel vollständig beenden. NX2 Flow oder N Launcher wieder öffnen und eine ausstehende Rücksicherung abwarten. Für regulär im HOME-Menü gestartete Spiele ohne SD-Slot bleibt [JKSV-NS2](https://github.com/Aster145/JKSV-NS2) ein manueller Weg. Savekeeper steuert den internen Speicher nicht direkt.

## Server auf Unraid oder Docker Compose

Das vorhandene Datenverzeichnis mit SQLite-Datenbank und objects vor einem Update bei gestopptem Container sichern. Für einen isolierten Test einen eigenen Datenordner und einen freien Web-Port verwenden. Zwei Instanzen dürfen nicht gleichzeitig dieselben Konsolen verwalten.

Im Projektordner eine vorhandene .env ergänzen oder .env.example kopieren. SWITCH_HOST ist weiterhin die Adresse der **Switch 2**. Diese Werte sind Beispiele.

```dotenv
SWITCH_HOST=192.0.2.20
WEB_PORT=8080
UNSS_ENABLED=true
N_LAUNCHER=false
PROTOCOL=auto
```

- Mit `docker compose up -d --build` diese Quellversion bauen. Beim Einsatz eines veröffentlichten Images prüfen, ob diese Version enthalten ist. Die Unraid-Vorlage enthält dieselben Variablen. Eine vorhandene Installation braucht die neuen Variablen gegebenenfalls manuell.
- `UNSS_ENABLED` ist standardmäßig aus. Der uNSS-Client verwendet denselben Port wie die Weboberfläche. `WEB_PORT=0` schaltet beides ab.
- Die Weboberfläche und die Uploads nur in einem vertrauenswürdigen, isolierten Heimnetz verwenden. Ohne Kennwort können erreichbare Clients Spielstände lesen und verändern. Für Passwortbetrieb HTTPS über einen Reverse Proxy nutzen. `WEB_PASSWORD` schützt die Weboberfläche. `UNSS_PASSWORD` überschreibt für die uNSS-Routen das Webpasswort. Ohne eigenes Clientpasswort gilt das Webpasswort. Keine Portfreigabe ins Internet. Für große Uploads am Proxy die Größenbeschränkung berücksichtigen.
- `N_LAUNCHER=true` ergänzt separate Ordner unter `/switch/n-launcher/<ID>/save` und `lfs-save`. Einen mit NX2 Flow gemeinsam genutzten Speicherort nur einmal verknüpfen.
- `PROTOCOL=auto` bevorzugt FTP, wenn es erreichbar ist. Damit der automatische Schreibweg zur Switch 2 auch bei laufendem Hintergrund-FTP genutzt wird, `PROTOCOL=ttx` setzen. Dann erfolgen auch normale Backups nur bei geöffnetem Transferbildschirm. Über FTP bleibt das automatische Sichern mit manuell bestätigten Schreibvorgängen verfügbar.

## OLED einrichten

Die [Vorlage](../examples/uNSS/config.ini) mit der LAN-Adresse des Servers und dem exakten OLED-Spitznamen ergänzen. Unter `sdmc:/uNSS/config.ini` ablegen. Bestehende Einstellungen vorher sichern. Bei HTTPS mit Passwort beispielsweise `serverUrl=https://switch:PASSWORT@savekeeper.example` verwenden. Der Client speichert das Passwort im Klartext auf der Karte. Den abschließenden Schrägstrich weglassen.

uNSS unterscheidet die Profile anhand ihrer Spitznamen. Diese müssen eindeutig und URL-tauglich sein. Gleiche Namen auf der OLED lassen sich serverseitig nicht auseinanderhalten. Bei mehreren Profilen kontrollieren, welches im Client ausgewählt ist.

Mit [uNSS 1.0.0](https://github.com/prodeveloper0/uNSS/releases/tag/1.0.0) **Push to Server** und **Pull from Server** manuell starten. Die Optionen im Abschnitt `[sync]` der Vorlage betreffen den neueren Entwicklungsstand. Erst dieser bietet automatische Sicherungen beim Start und einen optionalen Hintergrunddienst für mehrere Profile. Die [Hinweise zum Systemspeicher](https://github.com/prodeveloper0/uNSS#background-service) beachten.

## Erstabgleich in der Weboberfläche

Die folgenden Schritte verwenden die deutschen Bezeichnungen. Unter **Settings → Display → Language** kannst du **Deutsch** auswählen. Der Bereich **Konsolenabgleich** erscheint, sobald der Container mit `UNSS_ENABLED=true` läuft.

1. OLED mit **Push to Server** sichern. Alternativ über **Konsolenabgleich → JKSV-ZIP importieren** eine Sicherung mit den Spielstanddateien direkt im ZIP-Hauptverzeichnis importieren. Der Import ist eine neue OLED-Version auf dem Server. Er schreibt nichts auf eine Konsole. Für den Rückweg ist ein echter uNSS-Push erforderlich.
2. Auf der Switch 2 nach Spielende **Jetzt sichern** ausführen. In **Konsolenabgleich** auf **Aktualisieren** klicken. **Speicherplatz verknüpfen** bietet nur bekannte Slots derselben Title-ID an. Bei LayeredFS den richtigen 32-stelligen Benutzerordner auswählen. Ein Slot gehört genau einem OLED-Profil.
3. Bei unterschiedlichen Erstständen bewusst die Quelle wählen. **Zur Switch 2** zeigt vor dem Schreiben auch die Dateien, die im Ziel entfallen. Savekeeper liest den Zielordner erneut, sichert ihn und stoppt bei Änderungen seit der Vorschau. Die Geschwisterprofile bleiben unangetastet.
4. Fortschritt im Spiel kontrollieren, eine kleine sichtbare Änderung speichern, schließen und erneut sichern. Auf der OLED vor dem Rückweg einen frischen Push ausführen. Dann **Zur OLED → Einmaligen Abruf erlauben** wählen. Innerhalb von zehn Minuten auf der OLED **Pull from Server** ausführen. Das lädt **alle freigegebenen Spiele dieses Profils**. Bei nicht freigegebenen Spielen kann uNSS „Failed to pull from server“ melden. Die Ablehnung schützt die übrigen Spielstände.
5. Ohne weiteren Spielfortschritt mit **Push to Server** zurückmelden. Erst gleiche Dateiinhalte ergeben **Synchronisiert**. Den Spielstand auf der OLED im Spiel kontrollieren. Solange etwas unklar ist, die Originalkopien behalten und die Automatik ausgeschaltet lassen.

## Beide Konsolen im Regal

Jede Karte im Regal zeigt mit **Switch 2** und **OLED**, von welcher Konsole es Sicherungen gibt. Ein Klick auf das Spiel öffnet oben den Block mit den Konsolen: für die Switch 2 die letzte Sicherung, für jedes OLED-Profil den letzten Stand mit Uhrzeit, Herkunft (Savekeeper OLED, uNSS, JKSV-Import) und wie er zur Switch 2 steht. Die Reiter **OLED · Name** listen die OLED-Stände zum Herunterladen.

Spiele, die nur auf der OLED installiert sind, sichert der [Savekeeper-Dienst](../oled/README.md#hintergrunddienst) ab 0.1.4. Sie stehen mit Bild im Regal. Ist die Namenssuche eingeschaltet, holt der Server Name und Bild gleich nach dem ersten Upload, ohne auf die nächste Switch-2-Sicherung zu warten. Im **Konsolenabgleich** heißen sie **Nur auf der OLED · gesichert** und brauchen keinen Switch-2-Speicherplatz. Der Hinweis auf einen fehlenden Speicherplatz bleibt Spielen vorbehalten, die die Switch 2 hat, aber noch nicht für dieses Profil.

## Automatik im Alltag

**Automatik aktivieren** pro getestetem Slot bei übereinstimmenden Kopien aktivieren. Abweichende Erststände und Konflikte bleiben manuell. Ein automatischer Transfer setzt dieselbe Dateiliste voraus und pausiert bei Dateien, die auf weniger als die Hälfte geschrumpft sind. Zeitstempel entscheiden nicht über die Richtung.

| Situation | Verhalten |
|---|---|
| Nur die OLED wurde gespielt | Nach erfolgreichem uNSS-Push den NX2-Flow-Transferbildschirm öffnen und den nächsten TTX-Backupdurchlauf abwarten. Savekeeper prüft und schreibt den Slot. Bei FTP nutze **Jetzt abgleichen** oder **Zur Switch 2**. Mit dem Savekeeper-Dienst entfällt der Push: Er lädt nach Spielende selbst hoch. |
| Nur die Switch 2 wurde gespielt | Zuerst auf der OLED **Push to Server** ausführen. Danach auf der Switch 2 bei geschlossenem Spiel ein TTX-Backup starten. Es öffnet das Abruffenster für zehn Minuten. Jeder neue OLED-Upload hebt die Freigabe auf. Wenn die OLED weiterhin denselben Ausgangsstand hat, **Pull from Server** und danach **Push to Server** wählen. Ohne bestätigten FTP-Abgleich oder bei abgelaufener Freigabe **Zur OLED** manuell bestätigen. Ohne uNSS genügt [Savekeeper OLED](../oled/README.md): Die App übernimmt den Switch-2-Stand, solange die OLED noch ihren letzten Stand auf dem Server hat. |
| Beide wurden gespielt | **Beide Spielstände geändert**. Beide Versionen bleiben verfügbar. Keine automatische Zusammenführung. Erst beide Kopien sichern und dann die gewünschte Richtung bestätigen. |
| Kein Netz oder Ziel nicht erreichbar | Beide Konsolen können nacheinander online sein. Beim nächsten erfolgreichen Abgleich werden die vorhandenen Sicherungen erneut verglichen. Vor dem Weiterspielen die Übernahme prüfen. |
| Download oder Schreibvorgang unterbrochen | Das Spiel vorerst geschlossen lassen. Beide Backups prüfen. Bei Bedarf die vorherige Switch-2-Version über **Wiederherstellen** oder den OLED-Stand über **Backups → ZIP** und JKSV wiederherstellen. |

Der Transfer mehrerer Dateien ist nicht atomar. Eine abgebrochene Verbindung kann einen teilweise geschriebenen Spielstand hinterlassen. Ein Download allein bestätigt keine erfolgreiche Wiederherstellung. **Trennen** entfernt die Verbindung und ihre Vergleichsbasis, lässt die Sicherungen bestehen.

## Technische Grenzen

Geprüft gegen den [uNSS-Quellstand 7e56125](https://github.com/prodeveloper0/uNSS/tree/7e56125) mit simulierten HTTP-, FTP- und TTX-Gegenstellen. Der Client arbeitet mit ZIP-Archiven der Endung .sar. Savekeeper vergleicht nur `saves/`. Beim Rückweg bleiben die zuletzt von uNSS gemeldeten `bcat/`-Daten der OLED im Archiv. uNSS kann beim Import beide Bereiche ersetzen. Bei Spielen mit gesonderten Zusatzdaten vorher separat sichern.

Maximal 512 MiB pro Upload, 1 GiB entpackt und 16.384 Einträge. Der Client kann große Transfers schon früher wegen seines eigenen Zeitlimits abbrechen. Die OLED-Versionen verwenden den gemeinsamen komprimierten Objektspeicher. Sie werden aktuell dauerhaft aufbewahrt, die Oberfläche zeigt die jüngsten 50 je Profil und Spiel. Die bisherigen Aufbewahrungsregeln gelten weiterhin für die Switch-2-Versionen. Speicherverbrauch regelmäßig kontrollieren. Vor Rückkehr zu einer älteren Serverversion das komplette Datenverzeichnis sichern und getrennt halten, da deren Bereinigung die neuen OLED-Referenzen nicht kennt.
