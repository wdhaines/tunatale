"""Startup loads a language's dictionary and reads every stored lesson once (tunatale-ote1 step 5).

The first lesson opened after a restart took 21-115 s on the box: the dictionary loaded inside
that request, and each word was decoded for the first time.
"""

from __future__ import annotations

import logging
import threading

import pytest

from app.languages import get_preload, parts_line
from app.main import _warm_reader
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.plugins.languages import ceb
from app.srs.database import SRSDatabase
from app.srs.lemmatizer import get_lemmatizer
from app.srs.transcript import extract_transcript
from app.storage.store import ContentStore


def _lesson(text: str, glosses: dict[str, str], code: str = "ceb") -> Lesson:
    return Lesson(
        title=text,
        language_code=code,
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text=text, voice_id="v", language_code=code, role="A")],
            )
        ],
        generation_metadata={"token_glosses": glosses},
    )


@pytest.fixture
def stores(tmp_path):
    db, store = SRSDatabase(str(tmp_path / "t.db")), ContentStore(str(tmp_path / "t.db"))
    store.save_lesson("old", "c", 1, _lesson("Nagluto ko.", {"nagluto": "cooked"}))
    store.save_lesson("new", "c", 2, _lesson("Mikaon siya.", {"mikaon": "ate"}))
    yield db, store
    db.close()
    store.close()


def test_lesson_ids_come_newest_first(stores):
    assert stores[1].lesson_ids_newest_first() == ["new", "old"]


async def test_after_the_warm_up_a_first_transcript_decodes_nothing(stores):
    db, store = stores
    ceb._wolff_parts.cache_clear()
    ceb._chart_link.cache_clear()
    await _warm_reader({"ceb": db}, {"ceb": store}, threading.Event())
    warmed = ceb._wolff_parts.cache_info().misses
    assert warmed > 0
    for lesson_id in ("old", "new"):
        extract_transcript(store.get_lesson(lesson_id), db, get_lemmatizer("ceb"))
    assert ceb._wolff_parts.cache_info().misses == warmed
    assert parts_line("ceb", "nagluto", "cooked") is not None


async def test_the_warm_up_writes_only_caches(stores):
    def tables(db):
        with db.held_connection(), db._get_conn() as conn:
            names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            return {n: [tuple(r) for r in conn.execute(f'SELECT * FROM "{n}"')] for n in names}

    db, store = stores
    before = tables(db)
    await _warm_reader({"ceb": db}, {"ceb": store}, threading.Event())
    after = tables(db)
    assert {n for n in after if after[n] != before.get(n)} <= {"lemma_analysis_cache"}


async def test_a_shutdown_stops_the_warm_up_before_the_next_lesson(stores):
    db, store = stores
    ceb._wolff_parts.cache_clear()
    stop = threading.Event()
    stop.set()
    await _warm_reader({"ceb": db}, {"ceb": store}, stop)
    assert ceb._wolff_parts.cache_info().misses == 0


async def test_a_failed_warm_up_is_logged_as_an_error_with_its_traceback(stores, caplog):
    db, store = stores
    with store._get_conn() as conn:
        conn.execute("UPDATE lessons SET data_json = 'not json' WHERE id = 'new'")
    with caplog.at_level(logging.ERROR, logger="app.main"):
        await _warm_reader({"ceb": db}, {"ceb": store}, threading.Event())
    (record,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert "ceb" in record.getMessage() and record.exc_info


async def test_a_language_with_nothing_to_preload_is_left_alone(tmp_path, caplog):
    assert get_preload("no") is None
    assert get_preload("ceb") is not None
    with caplog.at_level(logging.INFO, logger="app.main"):
        await _warm_reader({"no": None}, {"no": None}, threading.Event())
    assert not caplog.records
