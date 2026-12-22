"""A studied lesson's waiting drill cards come on their own, 3 a day at the sync (tunatale-h0q3.117).

Owner, 2026-12-21: a drill card past the day's new-card budget "comes on its own" instead of
waiting for the learner to save the same lesson again. Design:
``.beads-tasks/briefs/design-grade-drill-lesson-2026-12-21.md`` § Step 3, oracle W1-W11
(W11's order is ``test_anki_sync_main.py::TestRunFullSync``).

Real SRSDatabase and ContentStore on ONE file, as the app has them, and the real writer on an
in-memory collection. "The next day" is made by moving what exists a day back.
"""

from __future__ import annotations

import copy
import logging
from datetime import UTC, datetime, timedelta

import pytest

from app.config import settings
from app.generation.section_builder import build_story_drill_section
from app.models.lesson import Lesson
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.sync import AnkiSync, OfflineReader, OfflineWriter
from app.srs.database import SRSDatabase
from app.srs.lesson_card_mint import drill_suggestions, mint_lesson_cards
from app.srs.waiting_drills import PER_DAY, pick
from app.storage.store import ContentStore
from tests._helpers.anki_sync_create_new import FakeReader
from tests._helpers.col_crt import col_crt_of
from tests.test_anki_sentence_note_sync import _conn
from tests.test_lesson_drill_cards import _keys
from tests.test_lesson_take import NB_A, NB_B, _instrument_paths

LANG = "no"
DECK = "0. Slovene"  # the helper collection's deck
MODEL = "Slovene Vocabulary"


def _story(card_set: str = "test-01", n: int = 12) -> dict:
    """A questions lesson: one card per step, *n* cards."""
    steps = [{"cue": f"Hva er nummer {k}?", "answer": f"Det er nummer {k}."} for k in range(1, n + 1)]
    return {
        "title": card_set,
        "drills": [{"kind": "question_answer", "answer_speaker": "male-1", "steps": steps}],
        "cards": {"set": card_set, "items": [{"kind": "drill", "drill": 1, "role": "male-1"}]},
    }


def _key(k: int, card_set: str = "test-01") -> str:
    return f"sent:{card_set}:drill-1:{k}"


def _nth(*ks: int, card_set: str = "test-01") -> list[str]:
    return [_key(k, card_set) for k in ks]


def _lesson(story: dict, *, rendered: bool = True) -> Lesson:
    section = build_story_drill_section(
        story["drills"], [], {"male-1": NB_A, "female-1": NB_B}, narrator_voice="en-US-JennyNeural", l2_code=LANG
    )
    lesson = Lesson(
        title=story["title"],
        language_code=LANG,
        sections=[section],
        generation_metadata={"story": copy.deepcopy(story)},
    )
    if rendered:
        settings.tts_cache_dir.mkdir(parents=True, exist_ok=True)
        for (text, voice, enunciated), path in _instrument_paths(lesson, settings.tts_cache_dir).items():
            if not enunciated:
                path.write_bytes(f"{text}|{voice}".encode())
    return lesson


@pytest.fixture
def deck(tmp_path, monkeypatch):
    """``(db, store, anki)``: one TT file, the day's cap at 7, and a collection."""
    import app.plugins.anki_sync.sync as sync_mod

    monkeypatch.setattr(settings, "tts_cache_dir", tmp_path / "cache")
    monkeypatch.setattr(sync_mod, "_MEDIA_DIR", tmp_path / "media")
    (tmp_path / "media").mkdir()
    path = str(tmp_path / "tt.db")
    db = SRSDatabase(path)
    db.set_anki_state_cache("daily_new_cap", "7")
    return db, ContentStore(path), _conn()


def _save_lesson(store: ContentStore, lesson_id: str, story: dict, *, day: int = 1, rendered: bool = True) -> None:
    store.save_lesson(lesson_id, "c1", day, _lesson(story, rendered=rendered))


def _a_day_passes(db: SRSDatabase) -> None:
    with db._get_conn() as conn:
        conn.execute("UPDATE collocations SET created_at = datetime(created_at, '-1 day')")
        conn.commit()


def _seen(db: SRSDatabase, *, but: tuple[str, ...] = ()) -> None:
    """Every drill card in the deck has had its first review, except the keys *but*."""
    marks = ",".join("?" * len(but))
    with db._get_conn() as conn:
        conn.execute(
            "UPDATE collocation_directions SET state = 'review', reps = 1 WHERE collocation_id IN "
            f"(SELECT id FROM collocations WHERE disambig_key LIKE 'sent:%' AND disambig_key NOT IN ({marks}))",
            but,
        )
        conn.commit()


def _studied(db, store, *, have: int = 5, n: int = 12, lesson_id: str = "l1") -> None:
    """The lesson studied yesterday, its first *have* cards in the deck and seen since then."""
    story = _story(n=n)
    _save_lesson(store, lesson_id, story)
    db.record_listen(lesson_id, at=datetime.now(UTC) - timedelta(days=1))
    mint_lesson_cards(db, LANG, story, only=set(_nth(*range(1, have + 1))))
    _seen(db)
    _a_day_passes(db)
    assert len(_keys(db)) == have  # control: what the deck starts with


def _add_words(db: SRSDatabase, n: int) -> None:
    for k in range(n):
        unit = SyntacticUnit(text=f"ord{k}", translation="word", word_count=1, difficulty=1, source="test")
        assert db.add_collocation(unit, LANG)


def _engine(db, anki) -> AnkiSync:
    return AnkiSync(
        _anki_col_crt=col_crt_of(anki), db=db, _reader=FakeReader(), _writer=OfflineWriter(anki), language_code=LANG
    )


def _release(db, anki, *, dry_run: bool = False) -> list[str]:
    """What one phase run adds, by the rows that appear."""
    before = set(_keys(db))
    _engine(db, anki).release_waiting_drills(dry_run=dry_run)
    return [k for k in _keys(db) if k not in before]


class TestPick:
    @pytest.mark.parametrize(
        ("added_today", "budget_left", "expect"),
        [(0, 7, 3), (0, 1, 1), (0, 0, 0), (2, 5, 1), (3, 4, 0), (5, 7, 0), (0, -2, 0)],
    )
    def test_three_a_day_inside_what_the_budget_leaves(self, added_today, budget_left, expect):
        waiting = [str(k) for k in range(9)]
        assert pick(waiting, unseen=False, added_today=added_today, budget_left=budget_left) == waiting[:expect]
        assert pick(waiting, unseen=True, added_today=added_today, budget_left=budget_left) == []

    def test_the_pace(self):
        assert PER_DAY == 3


class TestTheDaysCards:
    async def test_w1_three_a_day_each_with_its_note_and_sound(self, deck):
        db, store, anki = deck
        _studied(db, store)
        assert _release(db, anki) == _nth(6, 7, 8)
        await _engine(db, anki).sync_create_new(deck_name=DECK, model_name=MODEL)
        fields = [r[0] for r in anki.execute("SELECT flds FROM notes ORDER BY id")]
        for k in (6, 7, 8):
            [note] = [f for f in fields if f"nummer {k}?" in f]
            assert note.count("[sound:") >= 2, note  # its question and its answer
        assert _release(db, anki) == []  # the second sync of the day
        _seen(db)
        assert _release(db, anki) == []  # ... and with all three answered
        _a_day_passes(db)
        assert _release(db, anki) == _nth(9, 10, 11)
        _seen(db)
        _a_day_passes(db)
        assert _release(db, anki) == _nth(12)
        _seen(db)
        _a_day_passes(db)
        assert _release(db, anki) == []

    def test_nothing_more_comes_while_one_is_unseen(self, deck):
        """Review 2026-12-21 F1: each release goes to the front of the queue, over the last one."""
        db, store, anki = deck
        _studied(db, store)
        assert _release(db, anki) == _nth(6, 7, 8)
        _a_day_passes(db)
        assert _release(db, anki) == []
        _seen(db, but=(_key(8),))
        assert _release(db, anki) == []
        with db._get_conn() as conn:  # buried for today is still unseen
            conn.execute("UPDATE collocation_directions SET state = 'buried' WHERE state = 'new'")
            conn.commit()
        assert _release(db, anki) == []
        _seen(db)
        assert _release(db, anki) == _nth(9, 10, 11)

    def test_an_unseen_card_of_any_other_kind_holds_nothing(self, deck):
        db, store, anki = deck
        _studied(db, store)
        _add_words(db, 1)
        assert _release(db, anki) == _nth(6, 7, 8)

    @pytest.mark.parametrize(("used", "expect"), [(6, [6]), (7, []), (4, [6, 7, 8])])
    def test_w2_inside_the_days_new_card_budget(self, deck, used, expect):
        db, store, anki = deck
        _studied(db, store)
        _add_words(db, used)
        assert _release(db, anki) == _nth(*expect)

    def test_w3_a_save_today_has_used_part_of_the_three(self, deck):
        db, store, anki = deck
        _studied(db, store)
        mint_lesson_cards(db, LANG, _story(), only=set(_nth(6, 7)))
        _seen(db)
        assert _release(db, anki) == _nth(8)

    def test_w4_a_lesson_never_studied_adds_nothing(self, deck):
        db, store, anki = deck
        _save_lesson(store, "l1", _story())
        assert _release(db, anki) == []

    def test_w5_a_card_turned_off_is_passed_over(self, deck):
        db, store, anki = deck
        _studied(db, store)
        db.add_sentence_card_mark(_key(6))
        assert _release(db, anki) == _nth(7, 8, 9)

    def test_w7_the_lesson_studied_first_empties_first(self, deck):
        db, store, anki = deck
        # Day 1 is studied AFTER day 2: the order is the learner's, not the course's.
        _save_lesson(store, "early-day", _story("set-a", 4), day=1)
        _save_lesson(store, "late-day", _story("set-b", 4), day=2)
        now = datetime.now(UTC)
        db.record_listen("late-day", at=now - timedelta(days=3))
        db.record_listen("early-day", at=now - timedelta(days=2))
        db.record_listen("late-day", at=now - timedelta(days=1))
        assert _release(db, anki) == _nth(1, 2, 3, card_set="set-b")
        _seen(db)
        _a_day_passes(db)
        assert _release(db, anki) == [_key(4, "set-b"), *_nth(1, 2, card_set="set-a")]

    def test_w8_the_cards_come_from_the_days_current_version(self, deck):
        db, store, anki = deck
        _studied(db, store)
        corrected = _story()
        corrected["drills"][0]["steps"][5]["answer"] = "Det er nummer seks."
        _save_lesson(store, "l1-corrected", corrected)  # a new id, never studied itself
        assert _release(db, anki) == _nth(6, 7, 8)
        [cid] = db.get_collocation_ids_by_disambig_key(_key(6))
        assert "nummer seks" in db.get_collocation_by_id(cid)[1].syntactic_unit.card_data

    def test_one_card_set_on_two_days_is_counted_once(self, deck):
        db, store, anki = deck
        for day, lesson_id in ((1, "a"), (2, "b")):
            _save_lesson(store, lesson_id, _story(n=2), day=day)
            db.record_listen(lesson_id)
        assert _release(db, anki) == _nth(1, 2)

    def test_a_studied_lesson_with_no_card_list_or_gone_is_passed_over(self, deck):
        db, store, anki = deck
        store.save_lesson("plain", "c1", 3, Lesson(title="t", language_code=LANG, sections=[]))
        db.record_listen("plain")
        db.record_listen("deleted-lesson")
        assert _release(db, anki) == []

    def test_a_list_that_cannot_be_read_is_named_and_the_others_still_come(self, deck, caplog):
        """Review 2026-12-21 F3: it stopped the whole sync, before the push and the pull."""
        db, store, anki = deck
        _studied(db, store)
        bad = _lesson(_story("set-bad", 2))
        bad.generation_metadata["story"]["cards"]["items"][0]["drill"] = 9
        store.save_lesson("bad", "c1", 2, bad)
        db.record_listen("bad", at=datetime.now(UTC) - timedelta(days=5))
        assert _release(db, anki) == _nth(6, 7, 8)
        assert "WAITING_DRILLS_BAD_LIST lesson=bad" in caplog.text

    def test_a_card_with_no_take_is_still_added_and_named(self, deck, caplog):
        db, store, anki = deck
        _save_lesson(store, "l1", _story(n=1), rendered=False)
        db.record_listen("l1")
        assert _release(db, anki) == _nth(1)
        assert f"DRILL_CARD_NO_TAKE key={_key(1)}" in caplog.text

    def test_an_in_memory_deck_has_no_lessons_beside_it(self):
        anki = _conn()
        assert _release(SRSDatabase(":memory:"), anki) == []


class TestLogAndDryRun:
    def test_one_line_says_what_came_and_what_still_waits(self, deck, caplog):
        db, store, anki = deck
        _studied(db, store)
        with caplog.at_level(logging.INFO):
            _release(db, anki)
        assert "WAITING_DRILLS added=3 waiting=4 dry_run=False" in caplog.text

    def test_w9_a_dry_run_writes_nothing_and_says_what_it_would(self, deck, caplog):
        db, store, anki = deck
        _studied(db, store)
        with caplog.at_level(logging.INFO):
            assert _release(db, anki, dry_run=True) == []
        assert "WAITING_DRILLS added=3 waiting=4 dry_run=True" in caplog.text


class TestADeletedCardStaysAway:
    """W6: every delete of a drill row leaves the not-wanted mark Grade reads as Off."""

    @staticmethod
    def _delete_one(db, cid):
        db.delete_collocation(cid)

    @staticmethod
    def _delete_bulk(db, cid):
        db.delete_collocations([cid])

    @staticmethod
    def _untrack(db, cid):
        assert db.untrack_collocation(cid) == {"action": "deleted"}

    @staticmethod
    def _note_grave(db, cid):
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET anki_note_id = 77 WHERE id = ?", (cid,))
            conn.commit()
        assert len(db.delete_collocations_for_graves(grave_note_ids={77})) == 1

    @staticmethod
    def _card_grave(db, cid):
        with db._get_conn() as conn:
            conn.execute("UPDATE collocation_directions SET anki_card_id = 78 WHERE collocation_id = ?", (cid,))
            conn.commit()
        assert len(db.delete_sentence_rows_for_card_graves(deleted_card_ids={78})) == 1

    @pytest.mark.parametrize("how", ["_delete_one", "_delete_bulk", "_untrack", "_note_grave", "_card_grave"])
    def test_w6_not_added_again_and_shown_off(self, deck, how):
        db, store, anki = deck
        _studied(db, store)
        _release(db, anki)
        [cid] = db.get_collocation_ids_by_disambig_key(_key(6))
        getattr(self, how)(db, cid)
        _seen(db)
        _a_day_passes(db)
        assert _release(db, anki) == _nth(9, 10, 11)
        assert (_key(6), True) in [(c.unit.disambig_key, off) for c, off in drill_suggestions(db, _story())]
        # Turned on again in Grade: the mark goes, and the card is made.
        db.remove_sentence_card_mark(_key(6))
        assert [c.unit.disambig_key for _, c in mint_lesson_cards(db, LANG, _story(), only={_key(6)})] == [_key(6)]

    def test_deleting_any_other_card_leaves_no_mark(self, deck):
        db, _store, _anki = deck
        _add_words(db, 2)
        db.delete_collocations([1, 2])
        assert _keys(db) == []
        assert db.sentence_card_marks() == set()


async def test_w10_a_round_trip_makes_one_note_per_card_beside_a_saves_and_is_idempotent(deck):
    db, store, anki = deck
    _studied(db, store)
    engine = _engine(db, anki)

    async def sync() -> None:
        engine.release_waiting_drills()
        await engine.sync_create_new(deck_name=DECK, model_name=MODEL)
        puller = AnkiSync(
            _anki_col_crt=col_crt_of(anki),
            db=db,
            _reader=OfflineReader(anki, DECK, language_code=LANG),
            _writer=OfflineWriter(anki),
            language_code=LANG,
        )
        puller.sync_push()
        puller.sync_pull()
        puller.rotate_drill_notes()

    await sync()
    rows = anki.execute("SELECT n.id, n.flds, n.tags, c.type, c.due, n.usn FROM notes n JOIN cards c ON c.nid = n.id")
    notes = [dict(r) for r in rows]
    assert len(notes) == 8  # the 5 a Save made and these 3, one card each
    assert len({n["tags"] for n in notes}) == 1  # tagged as a Save's drill card is
    assert {n["type"] for n in notes} == {0} and {n["usn"] for n in notes} == {-1}
    assert anki.execute("SELECT usn FROM col").fetchone()[0] != -1  # Layer 61
    by_number = sorted(notes, key=lambda n: n["due"])
    order = [next(k for k in range(1, 13) if f"nummer {k}?" in n["flds"]) for n in by_number]
    assert sorted(order) == list(range(1, 9))
    assert [k for k in order if k > 5] == [6, 7, 8]  # met in list order
    before = [dict(r) for r in anki.execute("SELECT * FROM notes ORDER BY id")]
    await sync()
    assert [dict(r) for r in anki.execute("SELECT * FROM notes ORDER BY id")] == before
