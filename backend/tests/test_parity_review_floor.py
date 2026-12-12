"""The review cascade's floor equals Anki's ``card.interval`` for a pulled card whose last
answer fell before the local rollover (tunatale-byzl, PR #564 review F1, Layer 105).

Anki's ``scheduled_days`` for a review answer is ``card.interval`` (answering/current.rs).
TT reconstructs it as ``anki_due`` minus the study day of ``last_review``. A pulled card
with ``lrt`` carries a REAL last-review instant; read in the index domain
(``compute_anki_day_index``, the inverse of the pull's midnight-UTC day marker only),
an answer made between local midnight and 04:00 counts one day late, so the floor came
out one short of ``card.ivl``. Measured by the review on the Anki binary: 40/40 cards at
01:54 local, 0/40 at 13:54.

The test pins its zone to a local hour of 1, so it discriminates on every run, not only in
``anki-gates``' 01:xx pass. The subprocess inherits ``TZ``, so both sides agree on the day.

Does NOT cover the next intervals after such a floor: the review's N2 saw a same-day
re-review disagree in its control too (tunatale-4vik's class), so that comparison is no
evidence here.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.models.srs_item import Direction
from app.plugins.anki_sync.sqlite_reader import parse_fsrs_data
from app.srs.anki_mirror.protobuf_wire import anki_today_col_day
from app.srs.fsrs import DEFAULT_FSRS5_PARAMS, _scheduled_days_for_grade, is_day_level_last_review
from tests._helpers.localtz import local_timezone, timezone_with_local_hour
from tests.anki_oracle.harness_fixtures import run_oracle
from tests.anki_oracle.synthetic_collection import SyntheticCollection

N = 12


@pytest.mark.oracle
def test_floor_of_a_card_answered_before_the_rollover_is_card_ivl(synthetic_collection: SyntheticCollection) -> None:
    coll = synthetic_collection
    with local_timezone(timezone_with_local_hour(1)):
        coll.col_crt = int(datetime(2024, 1, 1, 4, 0).astimezone().timestamp())  # a real crt: 04:00 local
        coll.enable_fsrs(weights=DEFAULT_FSRS5_PARAMS.weights, retention=0.9)
        coll.set_config_value("loadBalancerEnabled", False)
        now = datetime.now(UTC)
        today = anki_today_col_day(coll.col_crt, now)
        cards = []
        for i in range(N):
            cid, nid = 30000 + i, 3000 + i
            ivl = 5 + (i % 8) * 3
            coll.add_note(id=nid, guid=f"g{i}", fields=[f"f{i}", "b"])
            coll.add_card(
                id=cid,
                note_id=nid,
                type=2,
                queue=2,
                due=today,
                ivl=ivl,
                reps=5,
                stability=ivl * (0.8 + 0.1 * (i % 5)),
                difficulty=5.0 + (i % 4),
                last_review_secs=int(now.timestamp()) - ivl * 86400,
                desired_retention=0.9,
                factor=2500,
            )
            cards.append(cid)
        coll.save()

        ops = [{"op": "answer_card", "card_id": cid, "rating": 3} for cid in cards]
        ops += [{"op": "get_card_row", "card_id": cid} for cid in cards]
        raw = run_oracle(coll.path, ops).raw()

        floors, ivls = [], []
        for k, cid in enumerate(cards):
            row = raw[f"get_card_row_{N + k}"]
            ds = parse_fsrs_data(
                cid,
                Direction.RECOGNITION,
                row["data"],
                row["queue"],
                row["reps"],
                row["lapses"],
                col_crt=coll.col_crt,
                due_raw=row["due"],
                ivl=row["ivl"],
                card_type=row["type"],
            )
            # The control: the pull kept the real answer time, made before the rollover.
            assert not is_day_level_last_review(ds.last_review)
            assert ds.last_review.astimezone().hour < 4
            floors.append(_scheduled_days_for_grade(ds, coll.col_crt))
            ivls.append(row["ivl"])
        assert floors == ivls
