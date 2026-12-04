"""The learner's 'sounds wrong' reports on a card's word audio (tunatale-n4hj).

A report is a take judged wrong plus what the learner heard wrong; its candidate
is the take drawn to replace it, and its verdict is the learner's call on that
candidate. Rows are TT-only and never synced. They are the labelled set the
sound check is measured on, so they outlive the card they were made on.
"""

from __future__ import annotations

import sqlite3

import pytest

from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase


@pytest.fixture
def db():
    with SRSDatabase(":memory:") as d:
        yield d


def _card(db: SRSDatabase, text: str = "maayo") -> int:
    db.add_collocation(
        SyntacticUnit(text=text, translation="good", word_count=1, difficulty=1, source="corpus"), language_code="no"
    )
    with db._get_conn() as conn:
        return conn.execute("SELECT id FROM collocations WHERE text = ?", (text,)).fetchone()[0]


def test_a_report_round_trips_its_labels(db):
    cid = _card(db)
    rid = db.add_audio_report(
        cid, word="maayo", reported_filename="tts_maayo_1.mp3", letters=[1, 2], what=["stress"], heard="maayó"
    )
    report = db.get_audio_report(rid)
    assert report is not None
    assert (report.collocation_id, report.word, report.reported_filename) == (cid, "maayo", "tts_maayo_1.mp3")
    assert (report.letters, report.what, report.heard) == ([1, 2], ["stress"], "maayó")
    assert (report.candidate_filename, report.candidate_source, report.verdict) == (None, None, None)


def test_a_missing_report_is_none(db):
    assert db.get_audio_report(12345) is None


def test_the_candidate_and_the_verdict_are_recorded(db):
    cid = _card(db)
    rid = db.add_audio_report(cid, word="maayo", reported_filename=None, letters=[], what=[], heard="")
    db.set_audio_report_candidate(rid, filename="ceb_maayo_ab.mp3", source="forvo", forvo_index=1)
    db.set_audio_report_verdict(rid, "keep_new")
    report = db.get_audio_report(rid)
    assert (report.candidate_filename, report.candidate_source, report.candidate_forvo_index) == (
        "ceb_maayo_ab.mp3",
        "forvo",
        1,
    )
    assert report.verdict == "keep_new"
    assert report.decided_at is not None


def test_the_highest_forvo_speaker_tried_on_a_card(db):
    """'Another speaker' must never offer one the learner already heard."""
    cid, other = _card(db), _card(db, "kaon")
    assert db.highest_forvo_index_tried(cid) == 0  # the first speaker is the one the card was given
    for index in (1, 2):
        rid = db.add_audio_report(cid, word="maayo", reported_filename=None, letters=[], what=[], heard="")
        db.set_audio_report_candidate(rid, filename=f"f{index}.mp3", source="forvo", forvo_index=index)
    rid = db.add_audio_report(other, word="kaon", reported_filename=None, letters=[], what=[], heard="")
    db.set_audio_report_candidate(rid, filename="f9.mp3", source="forvo", forvo_index=9)
    assert db.highest_forvo_index_tried(cid) == 2


def test_reports_outlive_the_card(db):
    """The labels are the sound check's held-out set: deleting the card must not take them."""
    cid = _card(db)
    rid = db.add_audio_report(cid, word="maayo", reported_filename="a.mp3", letters=[0], what=["sound"], heard="")
    with db._get_conn() as conn:
        conn.execute("DELETE FROM collocations WHERE id = ?", (cid,))
        conn.commit()
    assert db.get_audio_report(rid).word == "maayo"


def test_the_migration_is_idempotent():
    from app.srs.migrations import migrate_v52_to_v53

    conn = sqlite3.connect(":memory:")
    for _ in range(2):
        migrate_v52_to_v53(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 53
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'audio_reports'").fetchone()


def test_the_word_audio_source_is_the_clip_the_card_plays(db):
    """Forvo wins over TTS, as get_audio_filename picks; None for a card with no word audio."""
    cid = _card(db)
    assert db.get_audio_source(cid) is None
    db.add_media(cid, "audio_tts", "tts_maayo_1.mp3", "media/tts_maayo_1.mp3", "tts_maayo_1.mp3", "0" * 64, 10)
    assert db.get_audio_source(cid) == "tts"
    db.add_media(cid, "audio_forvo", "ceb_maayo.mp3", "media/ceb_maayo.mp3", "ceb_maayo.mp3", "1" * 64, 10)
    assert (db.get_audio_source(cid), db.get_audio_filename(cid)) == ("forvo", "ceb_maayo.mp3")
