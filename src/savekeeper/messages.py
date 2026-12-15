"""What savekeeper tells people, in English or German: warnings and other events (kept in the
database as written) and notifications. The language is the one chosen in the web interface;
the web interface's own words are in web/static/strings.js. The command line speaks English."""

from __future__ import annotations

from savekeeper.store import Store

LANGUAGES = ("en", "de")

TEXT: dict[str, dict[str, str]] = {
    "en": {
        "push_failed": "uNSS upload failed for {player} · {title} ({error}).",
        "new_folder": (
            "{title} now saves in {kind}, which it didn't use before. Earlier progress is in {from_kind} ({size}). "
            "If the game started from the beginning, copy {from_kind} into {kind}."
        ),
        "shrunk": "{title} ({kind}) shrank from {before} to {after}. If progress is missing, restore the version before.",
        "backup_failed": "A backup failed: {error}",
        "backup_failed_title": "nx2-savekeeper: backup failed",
        "check_save_title": "nx2-savekeeper: check a save",
        "new_versions": "{count} new version(s): {names}",
        "new_versions_title": "nx2-savekeeper: {count} new version(s)",
        "stale": "No backup of the console for {days} days. Switch on FTP or open the Transfer screen.",
        "stale_title": "nx2-savekeeper: no recent backup",
        "export_failed": "The zip copy into {folder} failed: {error}",
        "export_failed_title": "nx2-savekeeper: zip copy failed",
        "restored": "Restored {title} ({kind}) to {label}: {count} file(s) written",
        "copied": "Copied {title} {kind} {label} into {target}: {count} file(s) written",
        "test": "Test notification: notifications work.",
    },
    "de": {
        "push_failed": "uNSS-Upload für {player} · {title} fehlgeschlagen ({error}).",
        "new_folder": (
            "{title} speichert jetzt in {kind}, das es vorher nicht genutzt hat. Der bisherige Fortschritt liegt in "
            "{from_kind} ({size}). Hat das Spiel von vorn angefangen, kopiere {from_kind} nach {kind}."
        ),
        "shrunk": (
            "{title} ({kind}) ist von {before} auf {after} geschrumpft. Fehlt Fortschritt, stelle die Version davor wieder her."
        ),
        "backup_failed": "Ein Backup ist fehlgeschlagen: {error}",
        "backup_failed_title": "nx2-savekeeper: Backup fehlgeschlagen",
        "check_save_title": "nx2-savekeeper: Spielstand prüfen",
        "new_versions": "{count} neue Version(en): {names}",
        "new_versions_title": "nx2-savekeeper: {count} neue Version(en)",
        "stale": "Seit {days} Tagen kein Backup der Konsole. Schalte FTP ein oder öffne den Transfer-Bildschirm.",
        "stale_title": "nx2-savekeeper: lange kein Backup",
        "export_failed": "Die ZIP-Kopie nach {folder} ist fehlgeschlagen: {error}",
        "export_failed_title": "nx2-savekeeper: ZIP-Kopie fehlgeschlagen",
        "restored": "{title} ({kind}) auf {label} zurückgesetzt: {count} Datei(en) geschrieben",
        "copied": "{title} {kind} {label} nach {target} kopiert: {count} Datei(en) geschrieben",
        "test": "Testbenachrichtigung: Benachrichtigungen funktionieren.",
    },
}


def language(store: Store) -> str:
    chosen = store.prefs().get("language")
    return chosen if chosen in LANGUAGES else "en"


def say(lang: str, key: str, **values: object) -> str:
    text = TEXT.get(lang, TEXT["en"]).get(key) or TEXT["en"][key]
    return text.format(**values)
