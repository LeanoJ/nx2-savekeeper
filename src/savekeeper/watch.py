"""Warnings after a backup: signs that a game's progress may have been left behind.

new-folder  a game started saving into a save folder it didn't use before (for example lfs-save/
            after switching from the game loader to LayeredFS) while another of its save folders
            holds earlier progress. The game may have started from scratch; the earlier progress
            can be copied over.
shrunk      a save folder became much smaller than its previous version: perhaps a new game
            was started over the old one.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from savekeeper.messages import say
from savekeeper.store import Store
from savekeeper.sync import SetResult, SyncReport, human_size

OWN_KINDS_EXCLUDED = ("donor-saves", "extra")
SHRINK_MIN_BYTES = 64 * 1024


@dataclass
class SaveWarning:
    kind: str
    title_id: str | None
    set_key: str
    message: str
    data: dict = field(default_factory=dict)


def detect(store: Store, report: SyncReport, lang: str = "en") -> list[SaveWarning]:
    warnings: list[SaveWarning] = []
    by_title: dict[str, list[SetResult]] = {}
    for result in report.results:
        if (result.title_id and result.kind not in OWN_KINDS_EXCLUDED
                and not result.kind.startswith("n-launcher-") and result.status != "gone"):
            by_title.setdefault(result.title_id, []).append(result)

    for title_id, results in by_title.items():
        for result in results:
            if result.status == "new version" and result.previous_version_id is None:
                earlier = [
                    other for other in results
                    if other is not result and other.previous_version_id is not None and other.bytes > 0
                ]
                if earlier:
                    source = max(earlier, key=lambda o: store.version(o.previous_version_id).captured_at)  # type: ignore[union-attr]
                    version = store.latest_version(source.key)
                    warnings.append(
                        SaveWarning(
                            "new-folder",
                            title_id,
                            result.key,
                            say(lang, "new_folder", title=result.title, kind=result.kind, from_kind=source.kind,
                                size=human_size(source.bytes)),
                            {
                                "from_key": source.key,
                                "from_kind": source.kind,
                                "from_version_id": version.id if version else None,
                                "to_key": result.key,
                                "to_kind": result.kind,
                            },
                        )
                    )
            elif (
                result.status == "new version"
                and result.previous_bytes is not None
                and result.previous_bytes >= SHRINK_MIN_BYTES
                and result.bytes < result.previous_bytes / 2
            ):
                warnings.append(
                    SaveWarning(
                        "shrunk",
                        title_id,
                        result.key,
                        say(lang, "shrunk", title=result.title, kind=result.kind,
                            before=human_size(result.previous_bytes), after=human_size(result.bytes)),
                        {"set_key": result.key, "previous_version_id": result.previous_version_id},
                    )
                )
    return warnings
