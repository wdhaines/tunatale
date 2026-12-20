"""Startup loads a language's dictionary and reads every stored lesson once (tunatale-ote1 step 5).

The first lesson opened after a restart took 21-115 s on the box: the dictionary loaded inside
that request, and each word was decoded for the first time.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import threading

import pytest
from fastapi import FastAPI

from app.config import settings
from app.languages import get_preload, parts_line
from app.main import _read_every_lesson, _warm_reader, lifespan
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.plugins.languages import ceb
from app.srs.database import SRSDatabase
from app.srs.lemmatizer import LowercaseLemmatizer, get_lemmatizer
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


@pytest.fixture(autouse=True)
def _thawed():
    """Each test starts and leaves with this process's garbage collector as usual."""
    gc.unfreeze()
    yield
    gc.unfreeze()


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


async def test_a_stop_before_the_start_does_not_load_the_dictionary(stores):
    """A SIGTERM just after the port answers: nothing to wait for (review of #615, F5)."""
    db, store = stores
    loads: list[str] = []
    stop = threading.Event()
    stop.set()
    _read_every_lesson("ceb", lambda: loads.append("load"), db, store, stop)
    assert loads == []


async def test_an_unreadable_lesson_is_named_and_the_older_ones_are_still_read(stores, caplog):
    db, store = stores
    with store._get_conn() as conn:
        conn.execute("UPDATE lessons SET data_json = 'not json' WHERE id = 'new'")
    ceb._wolff_parts.cache_clear()
    with caplog.at_level(logging.INFO, logger="app.main"):
        await _warm_reader({"ceb": db}, {"ceb": store}, threading.Event())
    (record,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert "new" in record.getMessage() and record.exc_info
    assert ceb._wolff_parts.cache_info().misses > 0  # 'old' was read
    assert "1 lessons" in caplog.text


async def test_a_lesson_deleted_during_the_warm_up_is_passed_over(stores, caplog):
    db, store = stores

    def preload_then_delete_newest():
        ids = store.lesson_ids_newest_first

        def ids_then_delete():
            found = ids()
            with store._get_conn() as conn:
                conn.execute("DELETE FROM lessons WHERE id = 'new'")
            return found

        store.lesson_ids_newest_first = ids_then_delete

    with caplog.at_level(logging.INFO, logger="app.main"):
        _read_every_lesson("ceb", preload_then_delete_newest, db, store, threading.Event())
    assert "1 lessons" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_a_failed_warm_up_is_logged_as_an_error_with_its_traceback(tmp_path, caplog):
    store = ContentStore(":memory:")
    store.close()  # so that listing the lessons fails
    db = SRSDatabase(":memory:")
    with caplog.at_level(logging.ERROR, logger="app.main"):
        await _warm_reader({"ceb": db}, {"ceb": store}, threading.Event())
    db.close()
    (record,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert "ceb" in record.getMessage() and record.exc_info


async def test_a_language_with_nothing_to_preload_is_left_alone(tmp_path, caplog):
    assert get_preload("no") is None
    assert get_preload("ceb") is not None
    with caplog.at_level(logging.INFO, logger="app.main"):
        await _warm_reader({"no": None}, {"no": None}, threading.Event())
    assert not caplog.records


# ── what the warm-up loaded is taken out of garbage collections ──────────────


def test_the_dictionary_is_frozen_before_the_lessons_are_read_and_the_rest_after(stores, monkeypatch):
    """A collection that walks the settled heap reads it back from swap on the box, and nothing is
    answered meanwhile: 18 s in the middle of a review on 2026-12-19."""
    db, store = stores
    frozen: list[int] = []
    listed = store.lesson_ids_newest_first

    def listing():
        frozen.append(gc.get_freeze_count())
        return listed()

    monkeypatch.setattr(store, "lesson_ids_newest_first", listing)
    dictionary = []
    _read_every_lesson("ceb", lambda: dictionary.extend([n] for n in range(5000)), db, store, threading.Event())
    assert frozen[0] >= 5000
    assert not any(o is dictionary[0] for o in gc.get_objects())
    assert gc.get_freeze_count() > frozen[0]


# ── startup and shutdown call it (review of #615, F1) ────────────────────────


@pytest.fixture
def ceb_app(tmp_path, monkeypatch) -> FastAPI:
    """An app whose one language is Cebuano, with three stored lessons, not started yet."""
    url = f"sqlite:///{tmp_path / 'app.db'}"
    monkeypatch.setattr(settings, "database_url", url)
    monkeypatch.setattr(settings, "database_urls", {"ceb": url})
    monkeypatch.setattr(settings, "target_language", "ceb")
    monkeypatch.setattr(settings, "llm_mode", "mock")
    monkeypatch.setattr(settings, "pipeline_autostart", False)
    store = ContentStore(str(tmp_path / "app.db"))
    for day in (1, 2, 3):
        store.save_lesson(f"l{day}", "c", day, _lesson("Nagluto ko.", {"nagluto": "cooked"}))
    store.close()
    return FastAPI()


async def test_startup_reads_the_stored_lessons(ceb_app):
    ceb._wolff_parts.cache_clear()
    async with lifespan(ceb_app):
        async with asyncio.timeout(30):
            while not ceb._wolff_parts.cache_info().misses:
                await asyncio.sleep(0.02)
        assert gc.get_freeze_count() > 0
    assert gc.get_freeze_count() == 0  # a stopped app holds nothing back from the collector


async def test_a_running_app_watches_its_garbage_collections(ceb_app):
    def watchers() -> int:
        return sum(getattr(c, "__module__", "") == "app.gc_watch" for c in gc.callbacks)

    async with lifespan(ceb_app):
        assert watchers() == 1
    assert watchers() == 0


async def test_shutdown_ends_the_lesson_reading(ceb_app, monkeypatch):
    read: list[str] = []
    reading, release = threading.Event(), threading.Event()

    def lemmatizer(code: str) -> LowercaseLemmatizer:
        if threading.current_thread() is not threading.main_thread():  # the warm-up's own thread
            read.append(code)
            reading.set()
            release.wait(30)
        return LowercaseLemmatizer()

    monkeypatch.setattr("app.main.get_lemmatizer", lemmatizer)
    running = lifespan(ceb_app)
    await running.__aenter__()
    try:
        assert await asyncio.to_thread(reading.wait, 30)
        closing = asyncio.create_task(running.__aexit__(None, None, None))
        await asyncio.sleep(0.05)  # the shutdown has begun, and waits for the lesson in hand
        assert not closing.done()
    finally:
        release.set()
    await closing
    assert len(read) == 1
