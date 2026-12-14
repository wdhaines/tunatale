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
    real = db.get_new_items

    def counting(*a, **k):
        reads[0] += 1
        return real(*a, **k)

    monkeypatch.setattr(db, "get_new_items", counting)

    plain = assemble_review_queue(db, session_start=False)
    plain_reads, reads[0] = reads[0], 0
    opened = assemble_review_queue(db, session_start=True)

    assert reads[0] == plain_reads, f"deck open read the new-card pool {reads[0]}x, a refetch {plain_reads}x"
    assert [(r, d) for r, _i, _l, d in opened] == [(r, d) for r, _i, _l, d in plain]
