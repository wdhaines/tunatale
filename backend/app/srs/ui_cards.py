"""The words the UI labels need, brought in as cards a few a day (tunatale-xqqz.4, part 2).

A label switches to the target language once its words' Understand cards are known
(``ui_switch``). Some of those words have no card, and some wait deep in the base
list. The language's list (``get_ui_cards_path``, a TSV in release order) names
them; the sync's release phase (``AnkiSync.release_ui_cards``, before the mint)
handles the next few each study day, owner's pace "a few a day" (2026-12-05):

- **no card**: added as an ordinary NEW word card (source ``ui-label``), which the
  same sync's ``sync_create_new`` mints at the front of the new queue, tagged
  ``UI_TAG``. Shared budget: it is a new card like any other.
- **its Understand card still waits** (never reviewed): moved to the front. A card
  the base list owns leaves the list, or its ``--position`` would send it back.
- **anything else** (already studied): left alone, and it costs nothing.

A sense card is the card ``(text, disambig_key)``, never the bare word's: *basa*
'read' is not the deck's *basà* 'wet' (findings-xqqz3 ⚠️). The list's order is
the 625 rule's (base_list.spread_by_frequency), held by tests/test_ui_cards.py.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from app.common.guid import compute_guid
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.srs.base_list import SOURCE as BASE_LIST_SOURCE

if TYPE_CHECKING:
    from datetime import date
    from pathlib import Path

    from app.srs.database import SRSDatabase

UI_SOURCE = "ui-label"
UI_TAG = "tt-ui"
# Owner 12-05 "a few a day"; 3 proposed on the switch-rule page and not objected to:
# the 33 words in 11 days, of the deck's 7-a-day cap.
PER_DAY = 3
_WAITING = frozenset({SRSState.NEW, SRSState.BURIED})


@dataclass(frozen=True)
class UiCard:
    text: str
    disambig: str
    english: str
    category: str
    # What the list's author found in the deck: "new" (no card) or "queued" (waiting).
    # Documentation and the order test's input; the release reads the deck itself.
    planned: str

    @property
    def key(self) -> str:
        return f"{self.text}|{self.disambig}"


@dataclass
class UiRelease:
    added: list[str] = field(default_factory=list)
    moved: list[int] = field(default_factory=list)  # collocation ids
    present: list[str] = field(default_factory=list)


def load_ui_cards(path: Path) -> list[UiCard]:
    """The list's rows in file order. ``#`` lines are comments."""
    lines = [
        line for line in path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")
    ]
    return [
        UiCard(row["text"], row["disambig_key"], row["english"], row["category"], row["planned"])
        for row in csv.DictReader(lines, delimiter="\t")
    ]


def release_ui_cards(
    db: SRSDatabase,
    cards: list[UiCard],
    *,
    language_code: str,
    today: date,
    per_day: int = PER_DAY,
    dry_run: bool = False,
) -> UiRelease:
    """Handle the list's next entries until today's budget is spent; return what was done.

    The budget counts adds and moves recorded on *today*, so a second sync the same
    day adds nothing and the next study day brings the next few. ``dry_run`` decides
    the same way and writes nothing.
    """
    day = today.isoformat()
    released = db.ui_cards_released()
    spent = sum(1 for on, action in released.values() if on == day and action != "present")
    out = UiRelease()
    for card in cards:
        if card.key in released:
            continue
        guid = compute_guid(card.text, language_code, card.disambig)
        item = db.get_collocation_by_guid(guid)
        recognition = item.directions.get(Direction.RECOGNITION) if item is not None else None
        # A row with no Understand side (a cloze) has nothing to move and nothing a
        # label could switch on: left alone, like a studied card.
        if item is not None and (recognition is None or not (recognition.reps == 0 and recognition.state in _WAITING)):
            out.present.append(card.key)
            if not dry_run:
                db.record_ui_release(card.key, day, "present")
            continue
        if spent >= per_day:
            break
        spent += 1
        if item is None:
            out.added.append(card.key)
            if not dry_run:
                one_word = len(card.text.split()) == 1
                db.add_collocation(
                    SyntacticUnit(
                        text=card.text,
                        translation=card.english,
                        word_count=len(card.text.split()),
                        difficulty=1,
                        source=UI_SOURCE,
                        lemma=card.text.casefold() if one_word else None,
                        disambig_key=card.disambig,
                        note="UI label",
                    ),
                    language_code,
                )
                db.record_ui_release(card.key, day, "added")
        else:
            moved_id = db.get_collocation_id_by_guid(guid)
            out.moved.append(moved_id)
            if not dry_run:
                db.record_ui_release(card.key, day, "moved", moved_id=moved_id, leaves=BASE_LIST_SOURCE)
    return out
