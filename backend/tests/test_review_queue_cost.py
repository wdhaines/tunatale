"""The review queue's serializer does not pay per-item media lookups (tunatale-xnv9.3).

Measured 2026-12-14 on a copy of the live Cebuano DB: one /review mount (84
cards) opened 446 SQLite connections in ~660 ms, 325 of them in
``_queue_item_to_dict`` / ``_item_to_dict`` looking up each card's image, word
audio, audio source and day-level flag one card at a time.

These pin the cost as a property (store round trips for the media and day-level
lookups do not grow with the queue) and pin what a batched read must keep: every
card gets ITS OWN media, newest image, Forvo over TTS.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.srs_item import Direction, DirectionState, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc


def _seed_due_vocab(db, text: str) -> int:
    db.add_collocation(
        SyntacticUnit(text=text, translation="x", word_count=1, difficulty=1, source="t"), language_code="no"
    )
    item = db.get_collocation(text)
    db.update_direction(
        item.guid,
        Direction.RECOGNITION,
        DirectionState(
            direction=Direction.RECOGNITION,
            state=SRSState.REVIEW,
            due_at=due_at_rollover_utc(anki_today()),
            last_review=datetime.now(UTC) - timedelta(days=5),
            stability=10.0,
            difficulty=5.0,
            reps=5,
        ),
    )
    return db.get_collocation_id_by_guid(item.guid)


def _media(db, cid: int, kind: str, filename: str) -> None:
    db.add_media(cid, kind, filename, f"/m/{filename}", filename, filename, 1)


def _queue(session_start: bool = False) -> list[dict]:
    async def go():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get(f"/api/srs/review-queue?session_start={int(session_start)}")
            assert resp.status_code == 200, resp.text
            return resp.json()["queue"]

    return asyncio.run(go())


def _count_media_lookups(monkeypatch, db) -> list[int]:
    """Count calls to the per-item lookups the serializer used to make, and the store round trips."""
    calls = [0]
    for name in (
        "get_image_filename",
        "get_audio_filename",
        "get_audio_source",
        "get_media_filename",
        "get_sentence_audio_filename",
    ):
        real = getattr(db, name)

        def counting(*a, _real=real, **k):
            calls[0] += 1
            return _real(*a, **k)

        monkeypatch.setattr(db, name, counting)
    real_dl = db.day_level_directions

    def counting_dl(*a, **k):
        calls[0] += 1
        return real_dl(*a, **k)

    monkeypatch.setattr(db, "day_level_directions", counting_dl)
    return calls


def test_media_lookups_do_not_grow_with_the_queue(api_app_state, monkeypatch):
    db = api_app_state
    for i in range(10):
        cid = _seed_due_vocab(db, f"w{i}")
        _media(db, cid, "image", f"img{i}.webp")
        _media(db, cid, "audio_forvo", f"forvo{i}.mp3")
    calls = _count_media_lookups(monkeypatch, db)

    queue = _queue()

    assert len(queue) == 10
    assert calls[0] <= 3, f"{calls[0]} per-item media/day-level lookups for 10 cards"


def test_each_card_keeps_its_own_media(api_app_state):
    db = api_app_state
    a = _seed_due_vocab(db, "alpha")
    b = _seed_due_vocab(db, "beta")
    _seed_due_vocab(db, "gamma")
    _media(db, a, "image", "a-old.webp")
    _media(db, a, "image", "a-new.webp")  # the newest image wins
    _media(db, a, "audio_tts", "a-tts.mp3")
    _media(db, a, "audio_forvo", "a-forvo.mp3")  # Forvo over TTS, whatever the order
    _media(db, b, "audio_tts", "b-tts.mp3")
    # gamma has no media at all
    d = _seed_due_vocab(db, "delta")
    _media(db, d, "audio_forvo", "d-forvo.mp3")  # the first Forvo clip, kept over...
    _media(db, d, "audio_forvo", "d-forvo-2.mp3")  # ...a later Forvo clip
    _media(db, d, "audio_tts", "d-tts.mp3")  # ...and a later TTS clip

    by_text = {q["text"]: q for q in _queue()}

    assert by_text["alpha"]["image_url"] == "/api/srs/media/a-new.webp"
    assert by_text["alpha"]["audio_url"] == "/api/srs/media/a-forvo.mp3"
    assert by_text["alpha"]["audio_source"] == "forvo"
    assert by_text["beta"]["image_url"] is None
    assert by_text["beta"]["audio_url"] == "/api/srs/media/b-tts.mp3"
    assert by_text["beta"]["audio_source"] == "tts"
    assert by_text["gamma"]["image_url"] is None
    assert by_text["gamma"]["audio_url"] is None
    assert by_text["gamma"]["audio_source"] is None
    assert by_text["delta"]["audio_url"] == "/api/srs/media/d-forvo.mp3"
    assert by_text["delta"]["audio_source"] == "forvo"


def test_a_deck_open_builds_the_main_queue_once(api_app_state, monkeypatch):
    """session_start=1 (every /review mount) froze the main queue and then computed
    it again: two full new-card pool reads, measured as half the mount's queue build
    on the live Cebuano DB. It must read the pool no more often than a plain refetch."""
    from app.srs.anki_mirror.queue_engine import assemble_review_queue

    db = api_app_state
    for i in range(3):
        _seed_due_vocab(db, f"w{i}")
    db.add_collocation(
        SyntacticUnit(text="fresh", translation="x", word_count=1, difficulty=1, source="t"), language_code="no"
    )
    reads = [0]
    real = db.list_new_card_keys

    def counting(*a, **k):
        reads[0] += 1
        return real(*a, **k)

    monkeypatch.setattr(db, "list_new_card_keys", counting)

    plain = assemble_review_queue(db, session_start=False)
    plain_reads, reads[0] = reads[0], 0
    opened = assemble_review_queue(db, session_start=True)

    assert plain_reads > 0  # else the counter watches a getter the build no longer calls
    assert reads[0] == plain_reads, f"deck open read the new-card pool {reads[0]}x, a refetch {plain_reads}x"
    assert [(r, d) for r, _i, _l, d in opened] == [(r, d) for r, _i, _l, d in plain]


# ── the queue getters load directions once per query, not once per row (xnv9.3 item 2) ──
#
# Measured 2026-12-15 on a copy of the live Cebuano DB: one /review build ran ~990 SQL
# statements, 597 of them _row_to_item's per-row direction load (15 of 60 profiled ms).


def _seed_new(db, n: int, prefix: str = "w") -> None:
    for i in range(n):
        db.add_collocation(
            SyntacticUnit(text=f"{prefix}{i}", translation="x", word_count=1, difficulty=1, source="t"),
            language_code="no",
        )


def _statements(db, call) -> tuple[int, object]:
    count = [0]
    db._conn.set_trace_callback(lambda _s: count.__setitem__(0, count[0] + 1))
    try:
        out = call()
    finally:
        db._conn.set_trace_callback(None)
    return count[0], out


def _per_row(db, items) -> list:
    """The control: each item's directions as the per-row load reads them, keys in order."""
    with db._get_conn() as conn:
        return [list(db._load_directions(conn, cid).items()) for cid, _, _ in items]


def test_get_new_items_runs_the_same_statements_for_one_row_or_twelve(srs_db):
    _seed_new(srs_db, 1, "a")
    one, got = _statements(srs_db, lambda: srs_db.get_new_items(limit=50, gather_descending=False))
    assert len(got) == 1
    _seed_new(srs_db, 11, "b")
    twelve, got = _statements(srs_db, lambda: srs_db.get_new_items(limit=50, gather_descending=False))
    assert len(got) == 12
    assert twelve == one


def test_get_due_and_learning_items_do_not_grow_with_the_rows(srs_db):
    ids = [_seed_due_vocab(srs_db, "d0")]
    one, _ = _statements(srs_db, lambda: srs_db.get_due_items(anki_today()))
    ids += [_seed_due_vocab(srs_db, f"d{i}") for i in range(1, 9)]
    nine, got = _statements(srs_db, lambda: srs_db.get_due_items(anki_today()))
    assert len(got) == 9 and nine == one
    for i in range(len(ids)):
        srs_db.update_direction(
            srs_db.get_collocation(f"d{i}").guid,
            Direction.RECOGNITION,
            DirectionState(direction=Direction.RECOGNITION, state=SRSState.LEARNING, due_at=datetime.now(UTC)),
        )
    first, got = _statements(srs_db, srs_db.get_learning_items)
    assert len(got) == 9
    srs_db.update_direction(
        srs_db.get_collocation("d0").guid,
        Direction.RECOGNITION,
        DirectionState(direction=Direction.RECOGNITION, state=SRSState.REVIEW, due_at=datetime.now(UTC)),
    )
    eight, got = _statements(srs_db, srs_db.get_learning_items)
    assert len(got) == 8 and eight == first


def test_each_row_gets_its_own_directions_in_the_per_row_order(srs_db):
    _seed_new(srs_db, 6)
    srs_db.update_direction(
        srs_db.get_collocation("w3").guid,
        Direction.PRODUCTION,
        DirectionState(direction=Direction.PRODUCTION, state=SRSState.LEARNING, due_at=datetime.now(UTC), reps=3),
    )
    # production new cards wait on their recognition sibling (the Phase 3 gate), so read the
    # production side through the learning getter
    for items in (
        srs_db.get_new_items(limit=50, gather_descending=False),
        srs_db.get_learning_items(Direction.PRODUCTION),
    ):
        assert items
        assert [list(item.directions.items()) for _, item, _ in items] == _per_row(srs_db, items)
    w3 = next(i for _, i, _ in srs_db.get_new_items(limit=50, gather_descending=False) if i.syntactic_unit.text == "w3")
    assert w3.directions[Direction.PRODUCTION].reps == 3  # not a neighbour's state


def test_a_row_with_one_direction_gets_only_that_one(srs_db):
    _seed_new(srs_db, 2)
    cid = srs_db.get_collocation_id_by_guid(srs_db.get_collocation("w1").guid)
    with srs_db._get_conn() as conn:
        conn.execute("DELETE FROM collocation_directions WHERE collocation_id = ? AND direction = 'production'", (cid,))
    items = srs_db.get_new_items(limit=50, gather_descending=False)
    by_text = {i.syntactic_unit.text: i for _, i, _ in items}
    assert set(by_text["w1"].directions) == {Direction.RECOGNITION}
    assert set(by_text["w0"].directions) == {Direction.RECOGNITION, Direction.PRODUCTION}


# ── the new-card pool is ordered from its sort keys; only served cards are built (xnv9.6) ──
#
# Measured 2026-12-19 on a copy of the live Norwegian DB: one refetch built 2,686 full
# SRSItems (105 of 187 profiled ms) to serve ~50 cards, after every grade.


def _set_new_positions(db, rows: list[tuple[str, int | None, int | None, int | None]]) -> None:
    """Give each card's two directions a position: ``(text, anki_note_id, rec_due, prod_due)``."""
    with db._get_conn() as conn:
        for i, (text, note_id, rec_due, prod_due) in enumerate(rows):
            cid = conn.execute("SELECT id FROM collocations WHERE text = ?", (text,)).fetchone()["id"]
            conn.execute("UPDATE collocations SET anki_note_id = ? WHERE id = ?", (note_id, cid))
            for ord_, (direction, due) in enumerate((("recognition", rec_due), ("production", prod_due))):
                conn.execute(
                    "UPDATE collocation_directions SET anki_due = ?, anki_ord = ?, anki_card_id = ? "
                    "WHERE collocation_id = ? AND direction = ?",
                    (due, ord_, None if note_id is None else 10_000 - 2 * i + ord_, cid, direction),
                )


def test_only_the_new_cards_served_are_built(srs_db, monkeypatch):
    from app.srs.anki_mirror.queue_engine import assemble_review_queue

    _seed_new(srs_db, 60)
    built = [0]
    real = srs_db._row_to_item

    def counting(*a, **k):
        built[0] += 1
        return real(*a, **k)

    monkeypatch.setattr(srs_db, "_row_to_item", counting)

    queue = assemble_review_queue(srs_db, session_start=False)

    assert 0 < len(queue) < 60  # the daily new cap is what makes the rest of the pool unserved
    assert built[0] == len(queue)


@pytest.mark.parametrize("descending", [False, True])
def test_the_new_card_keys_order_the_pool_as_the_full_items_do(srs_db, descending):
    """The sort keys carry all the gather order reads: unsynced rows first, a linked row with no position last."""
    from app.srs.anki_mirror.queue_engine import _merge_directions

    _seed_new(srs_db, 6)
    _set_new_positions(
        srs_db,
        [
            ("w0", 900, 30, 31),
            ("w1", None, None, None),  # never pushed: the head
            ("w2", 901, 10, 50),
            ("w3", 902, None, None),  # linked, its position never learned: the tail
            ("w4", 903, 30, 30),  # ties w0 on position
            ("w5", None, None, None),
        ],
    )
    # w0 and w2 are past recognition, so their production cards are introducible.
    for text in ("w0", "w2"):
        with srs_db._get_conn() as conn:
            conn.execute(
                "UPDATE collocation_directions SET state = 'review' WHERE direction = 'recognition' "
                "AND collocation_id = (SELECT id FROM collocations WHERE text = ?)",
                (text,),
            )

    full = _merge_directions(
        srs_db.get_new_items(50, Direction.RECOGNITION, gather_descending=descending),
        srs_db.get_new_items(50, Direction.PRODUCTION, gather_descending=descending),
        gather_descending=descending,
    )
    keys = _merge_directions(
        srs_db.list_new_card_keys(Direction.RECOGNITION),
        srs_db.list_new_card_keys(Direction.PRODUCTION),
        gather_descending=descending,
    )

    assert len(full) == 6
    assert [(r, lang, d) for r, _k, lang, d in keys] == [(r, lang, d) for r, _i, lang, d in full]


def _fields(item) -> tuple:
    return item.syntactic_unit, item.directions, item.guid, item.anki_note_id


def test_items_by_id_are_the_getters_own_items(srs_db):
    _seed_new(srs_db, 3)
    expected = {row_id: _fields(item) for row_id, item, _ in srs_db.get_new_items(limit=50, gather_descending=False)}
    wanted = list(expected)[:2]
    got = {row_id: _fields(item) for row_id, item in srs_db.get_items_by_ids([*wanted, 999_999]).items()}
    assert got == {i: expected[i] for i in wanted}
    assert srs_db.get_items_by_ids([]) == {}


def test_an_unsynced_new_card_is_served_under_highest_position(srs_db, monkeypatch):
    """A card not in Anki yet has no position; negating it broke the whole queue (found building xnv9.6)."""
    from app.srs.anki_mirror import queue_engine

    _seed_new(srs_db, 1)
    monkeypatch.setattr(queue_engine, "new_cards_gather_descending", lambda db: True)

    assert len(queue_engine.assemble_review_queue(srs_db, session_start=False)) == 1
