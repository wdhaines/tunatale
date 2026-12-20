"""The takes the take check could not hear, kept until a machine that can hears them (tunatale-bcrf).

The checks (``app.audio.take_check``) need torch and two ~1B-parameter models.
Only the laptop instance has them; the box keeps every take as first drawn. Each
such take is written here as one JSON file in ``<tts_cache_dir>/unchecked/``,
which ``data-transfer.sh`` carries with the rest of the cache, so the list moves
with the learning and an entry cleared on one side is gone from both after the
next switch. ``app.audio.take_recheck`` works the list off.

An entry holds the request as the adapter got it, not what it sent: judging and
redrawing both start from the request, so a later change of style cannot leave an
entry that names audio nothing would ask for.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DIR_NAME = "unchecked"


def sha256(audio: bytes) -> str:
    return hashlib.sha256(audio).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class UncheckedTake:
    """One take (a ladder: all its pieces) that no check has heard."""

    # One per clip: ``shas`` is the clip as drawn and, for a card's word, as stored after its
    # loudness was set (the second one); ``file`` its name in the TTS cache, or None.
    pieces: list[dict[str, Any]]
    voice_id: str
    model: str
    lesson: str | None  # the pin's label: a lesson's title or a card set; None outside both
    text: str
    request: dict[str, Any]
    at: str = field(default_factory=_now)

    @property
    def name(self) -> str:
        """The entry's file name: the audio's own, so a take is listed once."""
        shas = [next(s for s in piece["shas"] if s) for piece in self.pieces]
        return (shas[0] if len(shas) == 1 else sha256("".join(shas).encode())) + ".json"

    @property
    def normalized(self) -> bool:
        return len(self.pieces[0]["shas"]) > 1


class UncheckedTakes:
    """The list itself: a directory with one JSON file per take."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def add(self, take: UncheckedTake) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        path = self._root / take.name
        # Written beside and moved in, so a transfer never copies half an entry.
        part = path.with_suffix(".part")
        part.write_text(json.dumps(asdict(take), ensure_ascii=False, indent=1), encoding="utf-8")
        part.replace(path)

    def remove(self, take: UncheckedTake) -> None:
        (self._root / take.name).unlink(missing_ok=True)

    def all(self) -> list[UncheckedTake]:
        """Every entry, oldest first. One that cannot be read is logged and left on disk."""
        takes = []
        for path in sorted(self._root.glob("*.json")):
            try:
                takes.append(UncheckedTake(**json.loads(path.read_text(encoding="utf-8"))))
            except (ValueError, TypeError) as exc:
                logger.warning("UNCHECKED_TAKE_UNREADABLE %s: %s", path.name, exc)
        return sorted(takes, key=lambda t: t.at)

    def normalized(self, drawn: bytes, stored: bytes) -> None:
        """The clip *drawn* is stored as *stored* (its loudness set): find it by either."""
        path = self._root / f"{sha256(drawn)}.json"
        if not path.exists():
            return
        take = UncheckedTake(**json.loads(path.read_text(encoding="utf-8")))
        take.pieces[0]["shas"] = [sha256(drawn), sha256(stored)]
        self.add(take)


def carry_normalized(drawn: bytes, stored: bytes) -> None:
    """:meth:`UncheckedTakes.normalized` on the app's own list, for the card pipeline."""
    from app.config import settings

    UncheckedTakes(settings.tts_cache_dir / DIR_NAME).normalized(drawn, stored)
