"""A word the learner asked a production card for: both apps serve the same new cards (tunatale-dvdm.4).

The reader's *Make a production card* is served by the sync's production mint. For an
asked-for word whose recognition is still new (1,386 of 1,388 live Norwegian eligible
words, 2026-12-14), the mint brings the word FORWARD: its recognition card moves to the
front, ahead of the reserved production band, and the production card is written right
behind it (``base + ord``, the shape every TT-added note has). The positions are pinned
by ``test_production_request.py::TestSyncServesARequest``; this pins what Anki's real
scheduler then does with them against TT's queue.

Why it is a parity question (PR #582 review F1): the first build minted into the band.
There, Anki served the never-seen word's production card ahead of the deck while TT's
Layer 65 gate held it, a divergence no sync heals because Anki has no gate. At the front
with its recognition, Anki's own ``bury_new`` keeps the production card back on the day
the recognition is introduced, and TT's gate does the same.

What this covers:
- The served new cards, in order, at the Norwegian deck's live settings (new/day 3,
  bury_new on, template sort, DECK gather), with a graduated word's production card in
  the band and an imported deck from 1518.

What it does NOT cover:
- Later days. Anki serves the production card once recognition is no longer new, and
  TT holds it until recognition graduates: the gap every both-new TT-added note already
  has (Layer 28 / 65), not one this feature adds.
"""

from __future__ import annotations

import time

import pytest

from app.models.srs_item import Direction, DirectionState, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.sync_writer import _PRODUCTION_BAND_FLOOR
from app.srs.anki_mirror.queue_engine import _compute_live_main
from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc
from app.srs.database import SRSDatabase
from app.srs.fsrs import DEFAULT_FSRS5_PARAMS
from tests.anki_oracle.harness_fixtures import run_oracle
from tests.anki_oracle.synthetic_collection import DEFAULT_DESIRED_RETENTION, SyntheticCollection

DUAL = 1600000000011

#: (word, recognition position, production position or None). The asked-for word is
#: first; ``bil`` is a graduated word whose production card sits in the band, and its
#: recognition is a review card (written below); the rest are the imported deck head.
ASKED = ("luktet", _PRODUCTION_BAND_FLOOR - 2, _PRODUCTION_BAND_FLOOR - 1)
BANDED = ("bil", None, _PRODUCTION_BAND_FLOOR)
DECK = [(w, 1518 + i, None) for i, w in enumerate(["være", "og", "hus", "katt"])]
WORDS = [ASKED, BANDED, *DECK]


def _anki_served(coll: SyntheticCollection) -> list[str]:
    coll.set_deck("Default", 1)
    coll.enable_fsrs(weights=DEFAULT_FSRS5_PARAMS.weights, retention=DEFAULT_DESIRED_RETENTION)
    coll.set_daily_limits(new=3, reviews=100)
    coll.set_bury(bury_new=True, bury_reviews=True)
    coll.set_new_card_display_order(sort_order=0, gather_priority=0)
    coll.add_notetype(DUAL, "Dual", ("Front", "Back"), template_count=2)
    now = int(time.time())
    names: dict[int, str] = {}
    for i, (word, rec_pos, prod_pos) in enumerate(WORDS):
        nid = 700 + i
        coll.add_note(id=nid, guid=f"g-{word}", fields=[word, "b"], mid=DUAL)
        names[nid * 10] = f"{word}/rec"
        if rec_pos is None:
            coll.add_card(
                id=nid * 10, note_id=nid, ord=0, type=2, queue=2, due=50_000, ivl=30, reps=6, stability=40.0,
                difficulty=5.0, last_review_secs=now - 5 * 86400, desired_retention=DEFAULT_DESIRED_RETENTION,
            )  # fmt: skip
        else:
            coll.add_card(id=nid * 10, note_id=nid, ord=0, type=0, queue=0, due=rec_pos)
        if prod_pos is not None:
            coll.add_card(id=nid * 10 + 1, note_id=nid, ord=1, type=0, queue=0, due=prod_pos)
            names[nid * 10 + 1] = f"{word}/prod"
    coll.save()
    result = run_oracle(coll.path, [{"op": "get_queue", "deck_id": 1, "fetch_limit": 50}]).raw()["get_queue_0"]
    return [names[c["card_id"]] for c in result["cards"] if c["type"] == 0]


def _tt_served() -> list[str]:
    from datetime import UTC, datetime, timedelta

    db = SRSDatabase(":memory:")
    for key, value in {
        "daily_new_cap": "3",
        "bury_new": "True",
        "bury_review": "True",
        "new_card_sort_order": "0",
        "new_card_gather_priority": "0",
        "daily_review_cap": "100",
    }.items():
        db.set_anki_state_cache(key, value)
    for i, (word, rec_pos, prod_pos) in enumerate(WORDS):
        nid = 700 + i
        if rec_pos is None:
            rec = DirectionState(
                direction=Direction.RECOGNITION, state=SRSState.REVIEW, reps=6, stability=40.0, difficulty=5.0,
                due_at=datetime.now(UTC) + timedelta(days=20), last_review=datetime.now(UTC) - timedelta(days=5),
                anki_card_id=nid * 10, anki_due=50_000,
            )  # fmt: skip
        else:
            rec = DirectionState(
                direction=Direction.RECOGNITION, state=SRSState.NEW, due_at=due_at_rollover_utc(anki_today()),
                anki_card_id=nid * 10, anki_due=rec_pos,
            )  # fmt: skip
        directions = {Direction.RECOGNITION: rec}
        if prod_pos is not None:
            directions[Direction.PRODUCTION] = DirectionState(
                direction=Direction.PRODUCTION, state=SRSState.NEW, due_at=due_at_rollover_utc(anki_today()),
                anki_card_id=nid * 10 + 1, anki_due=prod_pos,
            )  # fmt: skip
        unit = SyntacticUnit(
            text=word, translation=f"{word}-en", word_count=1, difficulty=1, source="anki", frequency=0,
            disambig_key="noun",
        )  # fmt: skip
        db.upsert_by_guid(unit, "no", directions, anki_note_id=nid)
    served = [
        f"{item.syntactic_unit.text}/{'prod' if direction is Direction.PRODUCTION else 'rec'}"
        for _, item, _, direction in _compute_live_main(db)
        if item.directions[direction].state is SRSState.NEW
    ]
    db.close()
    return served


@pytest.mark.oracle
def test_an_asked_for_word_comes_first_in_both_apps(synthetic_collection: SyntheticCollection) -> None:
    anki = _anki_served(synthetic_collection)
    tt = _tt_served()

    assert tt == anki, f"divergence: TT={tt} Anki={anki}"
    assert anki[0] == "luktet/rec", "the asked-for word's recognition is not served first"
    assert "luktet/prod" not in anki, "the never-seen word's production card is served on its first day"
