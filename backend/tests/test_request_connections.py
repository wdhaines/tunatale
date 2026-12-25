"""One request reuses its SQLite connections instead of opening one per call (tunatale-xnv9.15).

``app.common.connection_scope`` lends connections: a call takes an idle one, commits, and gives it
back; two calls that overlap (two threads, or one inside the other) get one each, exactly as when
every call opened its own. The unit tests run on both stores, the deck and the lessons.

A TEMP table lives only on the connection that made it, so it tells whether two calls shared one.
The request tests count ``sqlite3.connect`` instead.
"""

from __future__ import annotations

import asyncio
import contextvars
import sqlite3
import threading

import pytest
from httpx import ASGITransport, AsyncClient

import app.main as main_mod
from app.common.connection_scope import RequestConnections, connection_scope
from app.main import app
from app.models.curriculum import Curriculum, CurriculumDay
from app.srs.database import SRSDatabase
from app.storage.store import ContentStore
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.lemmatizer import StubLemmatizer
from tests.test_api_grade_page import _card, _lesson


@pytest.fixture(params=["deck", "lessons"])
def file_store(request, tmp_path):
    path = tmp_path / "tt.db"
    return (SRSDatabase(str(path)) if request.param == "deck" else ContentStore(str(path))), path


def _mark(store) -> None:
    with store._get_conn() as conn:
        conn.execute("CREATE TEMP TABLE probe (x INTEGER)")


def _marked(conn) -> bool:
    return conn.execute("SELECT count(*) FROM sqlite_temp_master WHERE name = 'probe'").fetchone()[0] == 1


def _next_call_is_marked(store) -> bool:
    with store._get_conn() as conn:
        return _marked(conn)


def _write(store, value: str) -> None:
    with store._get_conn() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS probe_rows (v TEXT)")
        conn.execute("INSERT INTO probe_rows (v) VALUES (?)", (value,))


def _seen_from_outside(path) -> list[str]:
    other = sqlite3.connect(path, timeout=0)
    try:
        return [r[0] for r in other.execute("SELECT v FROM probe_rows")]
    finally:
        other.close()


class TestScope:
    def test_control_without_a_scope_each_call_opens_its_own(self, file_store):
        store, _ = file_store
        _mark(store)
        assert not _next_call_is_marked(store)

    def test_calls_in_a_scope_share_one_and_it_closes_at_the_end(self, file_store):
        store, _ = file_store
        with connection_scope():
            _mark(store)
            assert _next_call_is_marked(store)
            with store._get_conn() as conn:
                pass
        assert not _next_call_is_marked(store)
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")

    def test_a_scope_inside_a_scope_is_the_outer_one(self, file_store):
        store, _ = file_store
        with connection_scope():
            with connection_scope():
                _mark(store)
            assert _next_call_is_marked(store)

    def test_two_stores_never_share(self, tmp_path):
        a, b = SRSDatabase(str(tmp_path / "a.db")), SRSDatabase(str(tmp_path / "b.db"))
        with connection_scope():
            _mark(a)
            assert not _next_call_is_marked(b)

    def test_a_write_is_seen_from_outside_as_soon_as_the_call_returns(self, file_store):
        store, path = file_store
        with connection_scope():
            _write(store, "v1")
            assert _seen_from_outside(path) == ["v1"]

    def test_a_failed_call_leaves_nothing_behind(self, file_store):
        """Neither its half-finished write for the next call to commit, nor its write lock."""
        store, path = file_store
        with connection_scope():
            _write(store, "before")
            with pytest.raises(RuntimeError, match="mid-write"), store._get_conn() as conn:
                conn.execute("INSERT INTO probe_rows (v) VALUES ('half')")
                raise RuntimeError("mid-write")
            other = sqlite3.connect(path, timeout=0)
            other.execute("INSERT INTO probe_rows (v) VALUES ('other')")
            other.commit()
            other.close()
            _write(store, "after")
        assert _seen_from_outside(path) == ["before", "other", "after"]

    def test_an_idle_connection_does_not_hold_back_a_checkpoint(self, tmp_path):
        """A read left open between calls would stop the WAL from ever being emptied."""
        path = tmp_path / "tt.db"
        db = SRSDatabase(str(path))
        _card(db, "hus")

        def busy() -> int:
            other = sqlite3.connect(path, timeout=0)
            try:
                return other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            finally:
                other.close()

        with connection_scope():
            db.get_collocation("hus")
            _card(db, "bil")
            assert busy() == 0
            with db._get_conn() as conn:  # control: an open read does hold it back
                rows = conn.execute("SELECT id FROM collocations")
                rows.fetchone()
                _card(db, "katt")
                assert busy() == 1

    def test_a_call_inside_a_call_gets_its_own(self, file_store):
        store, path = file_store
        _write(store, "before")
        with connection_scope():
            _mark(store)  # an idle one to lend: the outer call takes it, so the inner must not
            with pytest.raises(RuntimeError), store._get_conn() as outer:
                assert _marked(outer)
                with store._get_conn() as inner:
                    assert not _marked(inner)
                    inner.execute("INSERT INTO probe_rows (v) VALUES ('inner')")
                raise RuntimeError("the outer call fails")
        assert _seen_from_outside(path) == ["before", "inner"]

    def test_two_threads_at_once_get_one_each(self, file_store):
        """A request's worker threads carry its context, so they see its scope."""
        store, _ = file_store
        both_in, conns = threading.Barrier(2, timeout=10), []

        def call():
            with store._get_conn() as conn:
                both_in.wait()
                conns.append(conn)

        with connection_scope():
            _mark(store)  # an idle one that both could take
            threads = [threading.Thread(target=contextvars.copy_context().run, args=(call,)) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert sorted(_marked(c) for c in conns) == [False, True]

    def test_work_that_outlives_the_scope(self, file_store):
        """A call running when the scope ends finishes on its connection, which then closes; later
        calls open their own. That is a background job started by a request."""
        store, path = file_store
        _write(store, "before")
        inside, ended, seen = threading.Event(), threading.Event(), []

        def job():
            with store._get_conn() as conn:
                inside.set()
                assert ended.wait(10)
                conn.execute("INSERT INTO probe_rows (v) VALUES ('late')")
            _mark(store)
            seen.append((conn, _next_call_is_marked(store)))

        with connection_scope():
            t = threading.Thread(target=contextvars.copy_context().run, args=(job,))
            t.start()
            assert inside.wait(10)
        ended.set()
        t.join()
        [(conn, shared)] = seen
        assert not shared
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")
        assert _seen_from_outside(path) == ["before", "late"]

    def test_a_hold_and_a_transaction_keep_their_rules(self, tmp_path):
        path = tmp_path / "tt.db"
        db = SRSDatabase(str(path))
        with connection_scope():
            _mark(db)
            with db.held_connection():
                assert _next_call_is_marked(db), "a hold takes the scope's connection"
                _write(db, "held")
                with db.begin_transaction(dry_run=True):
                    _write(db, "rolled back")
            assert _next_call_is_marked(db), "and gives it back"
        assert _seen_from_outside(path) == ["held"]


def _count_connections(monkeypatch) -> list[str]:
    """The file name of every connection opened from here on."""
    opened: list[str] = []
    real = sqlite3.connect

    def counting(target, *args, **kwargs):
        opened.append(str(target).rsplit("/", 1)[-1])
        return real(target, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", counting)
    return opened


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    """The app over file databases with three lessons, and every connection opened from here on."""
    db, store = SRSDatabase(str(tmp_path / "deck.db")), ContentStore(str(tmp_path / "lessons.db"))
    words = ("bil", "hus", "katt", "hund")
    days = [
        CurriculumDay(day=d, title=f"Dag {d}", focus="f", collocations=[], learning_objective="o") for d in (1, 2, 3)
    ]
    store.save_curriculum("c1", Curriculum(id="c1", topic="t", language_code="no", cefr_level="A1", days=days))
    for d in (1, 2, 3):
        store.save_lesson(f"lesson-{d}", "c1", d, _lesson("Jeg har en bil og et hus og en katt og en hund"))
    for w in words:
        _card(db, w)
    app.state.srs_db, app.state.content_store = db, store

    return _count_connections(monkeypatch)


_CONTENT = "&".join(f"content_id=lesson-{d}" for d in (1, 2, 3))
_PAGES = [
    "/api/curriculum",
    "/api/curriculum/c1",
    "/api/curriculum/c1/progress",
    "/api/curriculum/c1/outline",
    "/api/curriculum/c1/dialogues",
    f"/api/srs/due-counts?{_CONTENT}",
    "/api/story/lesson-1",
    "/api/audio/lesson/lesson-1",
    "/api/srs/content/lesson-1/transcript",
    "/api/srs/content/lesson-1/grade-plan",
    "/api/srs/content/lesson-1/sentence-lines",
    "/api/srs/review-queue",
    "/api/srs/queue-stats",
    "/api/srs/stats",
    "/api/srs/items",
    "/api/ui-catalog/switched",
]


async def _get(url: str, asgi=app):
    async with AsyncClient(transport=ASGITransport(app=asgi), base_url="http://test") as client:
        return await client.get(url)


def _app_without_reuse():
    """The same app with the reuse middleware taken out: every call opens its own connection."""
    kept = [m for m in app.user_middleware if m.cls is not RequestConnections]
    assert len(kept) == len(app.user_middleware) - 1, "the app must have the middleware, once"
    whole, app.user_middleware = app.user_middleware, kept
    try:
        stack = app.build_middleware_stack()
    finally:
        app.user_middleware = whole

    async def bare(scope, receive, send):
        await stack({**scope, "app": app}, receive, send)

    return bare


class TestRequests:
    @pytest.mark.parametrize("url", _PAGES)
    async def test_a_page_answers_as_before_on_a_few_connections(self, seeded, url):
        plain = await _get(url, _app_without_reuse())
        without = {name: seeded.count(name) for name in ("deck.db", "lessons.db")}
        seeded.clear()
        reused = await _get(url)
        assert (reused.status_code, reused.content) == (plain.status_code, plain.content)
        assert plain.status_code in (200, 404), plain.text
        for name, before in without.items():
            assert seeded.count(name) <= min(3, before), (name, before)

    async def test_control_the_counted_pages_open_many_without_reuse(self, seeded):
        await _get("/api/curriculum/c1/outline", _app_without_reuse())
        await _get(f"/api/srs/due-counts?{_CONTENT}", _app_without_reuse())
        assert len(seeded) > 6

    async def test_the_connections_close_before_the_body_is_sent(self, file_store):
        """A long download must not keep them for as long as it takes to send."""
        store, _ = file_store
        shared = []

        async def inner(scope, receive, send):
            _mark(store)
            shared.append(_next_call_is_marked(store))
            await send({"type": "http.response.start", "status": 200, "headers": []})
            shared.append(_next_call_is_marked(store))
            await send({"type": "http.response.body", "body": b""})

        sent = []

        async def send(message):
            sent.append(message["type"])

        await RequestConnections(inner)({"type": "http"}, None, send)
        assert shared == [True, False]
        assert sent == ["http.response.start", "http.response.body"]

    async def test_a_lifespan_message_passes_through(self):
        seen = []

        async def inner(scope, receive, send):
            seen.append(scope["type"])

        await RequestConnections(inner)({"type": "lifespan"}, None, None)
        assert seen == ["lifespan"]

    async def test_interleaved_requests_do_not_share(self, file_store):
        """Async requests take turns on one thread, so a scope belongs to a request, not a thread."""
        store, _ = file_store
        both_in, results = asyncio.Barrier(2), []

        async def inner(scope, receive, send):
            _mark(store)  # a shared connection would say the table exists already
            await both_in.wait()
            results.append(_next_call_is_marked(store))

        await asyncio.gather(*(RequestConnections(inner)({"type": "http"}, None, None) for _ in range(2)))
        assert results == [True, True]


class TestWarmUp:
    """Start-up reads every lesson; each language does it on the connections of one scope."""

    @pytest.fixture
    def stores(self, tmp_path, monkeypatch):
        db, store = SRSDatabase(str(tmp_path / "deck.db")), ContentStore(str(tmp_path / "lessons.db"))
        for d in (1, 2, 3):
            store.save_lesson(f"lesson-{d}", "c1", d, _lesson(f"Jeg har en bil nummer {d}"))
        return db, store, _count_connections(monkeypatch)

    async def test_the_reader(self, stores, monkeypatch):
        db, store, opened = stores
        monkeypatch.setattr(main_mod, "get_preload", lambda code: lambda: None)
        monkeypatch.setattr(main_mod, "get_lemmatizer", lambda code: StubLemmatizer())
        await main_mod._warm_reader({"no": db}, {"no": store}, threading.Event())
        assert set(opened) == {"deck.db", "lessons.db"}
        assert len(opened) == 2, opened

    async def test_the_lemmatizer(self, stores, monkeypatch):
        db, store, opened = stores
        monkeypatch.setattr(main_mod, "get_lemmatizer", lambda code: StubLemmatizer())
        monkeypatch.setattr(main_mod, "model_version_for", lambda lemmatizer: "stub-1")
        await main_mod._warm_lemmatizer({"no": db}, {"no": store})
        assert opened == ["lessons.db", "deck.db"]
        with db._get_conn() as conn:
            assert conn.execute("SELECT count(*) FROM lemma_analysis_cache").fetchone()[0] == 3
