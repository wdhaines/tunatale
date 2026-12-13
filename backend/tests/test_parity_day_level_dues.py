"""Oracle: day-level dues are gathered on Anki's day in every zone (tunatale-pvqn, Layer 109, row O1).

Per UTC offset and ``col.crt`` shape, one synthetic collection holds six cards and Anki's
``get_queue`` says which it gathers today. TT reads the same cards through the rows sync
writes (``compute_due_at``) plus the answer that put each on its step (``tt_revlog``,
what ``_ingest_anki_revlog_for_card`` copies), and must agree card for card on the Grade
page, the queue's learning split, and the review budget.

| card | shape | Anki |
|---|---|---|
| A  | queue 3, due today, answered a day ago (a 1-day step) | gathered |
| B  | queue 3, due tomorrow, answered an hour ago | not |
| E  | queue 3, due today, answered 5 min before today's cutoff (a 10m step crossing 04:00) | gathered |
| A3 | queue 3, due today, answered 3 days before its due (the Layer 79 fixture) | gathered |
| D  | queue 2 review, due today | gathered |
| C  | queue 2 review, due tomorrow | not |

Before Layer 109: 46/324 grade and 97/216 budget cells disagreed (findings-pvqn-interday-day-footing-2026-12-12.md).
The Anki side runs on the real clock, so each zone samples one local hour; the 27
offsets put that hour at every value.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.api.srs_grade import _grade_class, _Window
from app.models.srs_item import Direction, RevlogRow, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.sqlite_reader import compute_due_at
from app.srs.anki_mirror.protobuf_wire import anki_today_col_day
from app.srs.anki_mirror.queue_engine import _learning_ripe
from app.srs.anki_mirror.rollover import anki_today
from app.srs.database import SRSDatabase
from app.srs.fsrs import _pack_left, secs_until_rollover
from tests._helpers.localtz import local_timezone
from tests.anki_oracle.harness_fixtures import BASIC_NOTETYPE_MID, run_oracle
from tests.anki_oracle.synthetic_collection import SyntheticCollection

_OFFSETS = list(range(-12, 15))  # every whole-hour UTC offset Etc/GMT names


def _zone(offset: int) -> str:
    return f"Etc/GMT{-offset:+d}" if offset else "UTC"  # Etc/GMT signs are inverted


@pytest.mark.parametrize("shape", ["modern", "live"])
@pytest.mark.parametrize("offset", _OFFSETS)
def test_day_level_dues_follow_ankis_gathering(tmp_path, offset: int, shape: str) -> None:
    with local_timezone(_zone(offset)):
        crt = int(datetime(2024, 1, 1, 4, 0).astimezone().timestamp()) if shape == "modern" else 1388836800
        now = datetime.now(UTC)
        now_s = int(now.timestamp())
        today = anki_today_col_day(crt, now)
        today_start_s = now_s + secs_until_rollover(now) - 86400
        a3_due_s = int(compute_due_at(3, today, crt, 1).timestamp())
        #        queue type due        ivl last review          answer interval (days)
        cards = {
            "A": (3, 1, today, 0, now_s - 86400, 1),
            "B": (3, 1, today + 1, 0, now_s - 3600, 1),
            "E": (3, 1, today, 0, today_start_s - 300, 1),
            "A3": (3, 1, today, 0, a3_due_s - 3 * 86400, 3),
            "D": (2, 2, today, 10, now_s - 10 * 86400, 10),
            "C": (2, 2, today + 1, 10, now_s - 9 * 86400, 10),
        }
        ids = {k: 70010 + i * 10 for i, k in enumerate(cards)}

        col = SyntheticCollection(tmp_path / "collection.anki2")
        col.col_crt = crt
        col.set_deck("Default", 1)
        col.enable_fsrs()
        col.add_notetype(BASIC_NOTETYPE_MID, "Basic", ("Front", "Back"), template_count=1)
        col.set_daily_limits(new=20, reviews=200)
        for k, (q, t, due, ivl, lrt, _days) in cards.items():
            cid = ids[k]
            col.add_note(id=cid // 10, guid=f"g-{cid}", fields=[f"front-{k}", "back"])
            col.add_card(
                id=cid,
                note_id=cid // 10,
                ord=0,
                type=t,
                queue=q,
                due=due,
                ivl=ivl,
                reps=3,
                left=_pack_left(1) if q == 3 else 0,
                stability=5.0,
                difficulty=5.0,
                last_review_secs=lrt,
                desired_retention=0.9,
            )
        col.save()
        raw = run_oracle(col.path, [{"op": "get_queue", "deck_id": 1, "fetch_limit": 50}]).raw()
        gathered = {c["card_id"] for c in raw["get_queue_0"]["cards"]}

        db = SRSDatabase(":memory:")
        window = _Window.read()
        tt_in: dict[str, bool] = {}
        for k, (q, t, due, _ivl, lrt, days) in cards.items():
            db.add_collocation(
                SyntacticUnit(text=f"w{k}", translation="t", word_count=1, difficulty=1, source="t"),
                language_code="no",
            )
            item = db.get_collocation(f"w{k}")
            row_id = db.list_collocations(search=f"w{k}", limit=1)[0][0][0]
            rec = item.directions[Direction.RECOGNITION]
            rec.state = SRSState.LEARNING if q == 3 else SRSState.REVIEW
            rec.reps, rec.due_at = 3, compute_due_at(q, due, crt, t)
            rec.last_review = datetime.fromtimestamp(lrt, UTC)
            db.update_collocation(item)
            db.append_revlog(
                RevlogRow(
                    id=lrt * 1000,
                    collocation_id=row_id,
                    direction=Direction.RECOGNITION,
                    button_chosen=3,
                    interval=days,
                    last_interval=-600 if q == 3 else days,
                    factor=0 if q == 3 else 2500,
                    taken_millis=1500,
                    review_kind=0 if q == 3 else 1,
                )
            )
            day_level = (row_id, Direction.RECOGNITION) in db.day_level_directions([row_id])
            assert day_level == (q == 3), f"{k}: the witness names exactly the queue-3 cards"
            grade = _grade_class(rec, window, day_level)[0]
            tt_in[k] = grade in ("learning", "due")
            if q == 3:
                assert _learning_ripe(rec, window.now, anki_today(), day_level=True) == tt_in[k], k

        anki_in = {k: ids[k] in gathered for k in cards}
        context = f"zone {_zone(offset)}, crt {shape}, local {now.astimezone():%m-%d %H:%M}"
        assert tt_in == anki_in, f"Grade page vs Anki's queue, {context}"
        charged = sum(anki_in[k] for k, c in cards.items() if c[0] == 3)
        assert db.count_interday_learning_due(anki_today()) == charged, f"review budget, {context}"
