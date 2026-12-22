"""A studied lesson's waiting drill cards, brought in a few a day (tunatale-h0q3.117).

A Save adds the drill cards the day's new-card budget reaches; the rest used to wait
until the learner saved that same lesson again. They come on their own now (owner,
2026-12-21): the sync's phase (``AnkiSync.release_waiting_drills``, before the mint)
adds up to :data:`PER_DAY` a day, inside what the budget leaves.

What waits is derived, never stored: for each curriculum day that was studied, in any
version, the drill cards of its CURRENT lesson that the deck lacks and the learner did
not turn off. A deleted card counts as turned off (``db_base.delete_collocation_rows``
marks it), or the next morning would bring it back.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from app.srs.anki_mirror.queue_stats import new_card_budget_left
from app.srs.lesson_card_mint import attach_lesson_card_audio, drill_suggestions, mint_lesson_cards

if TYPE_CHECKING:
    from datetime import date
    from pathlib import Path

    from app.models.lesson import Lesson
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

# The pace of the UI words (``ui_cards.PER_DAY``), of the deck's 7 new cards a day.
PER_DAY = 3


@dataclass
class DrillRelease:
    added: list[str] = field(default_factory=list)  # card keys, or on a dry run the ones that would be
    waiting: int = 0  # what still waits after them


def pick(waiting: list[str], *, added_today: int, budget_left: int) -> list[str]:
    """Today's cards of *waiting*: the first few, short of what the day already added and of its budget."""
    return waiting[: max(0, min(PER_DAY - added_today, budget_left))]


def _waiting(db: SRSDatabase, store: ContentStore) -> list[tuple[Lesson, list[str]]]:
    """Each studied day's current lesson with the drill cards it waits on, the day studied first first."""
    out: list[tuple[Lesson, list[str]]] = []
    seen: set[str] = set()
    for curriculum_id, day in store.days_of_lessons([lesson_id for lesson_id, _ in db.get_listens()]):
        _, lesson = store.get_latest_lesson_by_day(curriculum_id, day)
        story = lesson.generation_metadata.get("story") or {}
        if not story.get("cards"):
            continue
        keys = [card.unit.disambig_key for card, off in drill_suggestions(db, story) if not off]
        if fresh := [key for key in keys if key not in seen]:
            seen.update(fresh)
            out.append((lesson, fresh))
    return out


def release_waiting_drills(
    db: SRSDatabase,
    store: ContentStore,
    *,
    today: date,
    voice_map: dict[str, str],
    cache_dir: Path,
    media_dir: Path,
    dry_run: bool = False,
) -> DrillRelease:
    """Add today's waiting drill cards, each with its lesson's own takes; return what was done.

    The day's count is of rows created on *today* by any path, so a second sync the
    same day adds nothing and a Save that added three leaves none for this. Nothing is
    synthesized: a take the cache lacks is logged by name and its card is still added.
    """
    with db.held_connection():
        waiting = _waiting(db, store)
        keys = [key for _, lesson_keys in waiting for key in lesson_keys]
        chosen = pick(
            keys, added_today=db.count_drill_cards_created_today(today), budget_left=new_card_budget_left(db, today)
        )
        if not dry_run:
            for lesson, lesson_keys in waiting:
                if not (mine := set(chosen) & set(lesson_keys)):
                    continue
                story = lesson.generation_metadata["story"]
                minted = mint_lesson_cards(db, lesson.language_code, story, only=mine)
                attach_lesson_card_audio(db, minted, lesson, voice_map, cache_dir=cache_dir, media_dir=media_dir)
    return DrillRelease(added=chosen, waiting=len(keys) - len(chosen))
