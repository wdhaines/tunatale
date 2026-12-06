"""Reading and rendering review sessions (bd tunatale-uv55, under tunatale-9p9d).

The parallel path a separate `review_sessions` table costs. It is smaller than
the epic feared, and the measurement is why:

    render_lesson_audio(store, renderer, audio_dir, lesson_id, lesson) -> dict

already takes NO curriculum_id and NO day, and keys on ``lesson_id`` alone. So
rendering a session reuses the audio pipeline verbatim; only the LOOKUP had to
learn about sessions. ``test_the_audio_is_reachable_through_the_existing_route``
is the test that proves the reuse rather than asserting it in a comment — the
rendered audio comes back from ``GET /api/audio/lesson/{id}``, which was never
touched.

⚠️ ``test_the_body_has_no_day_field`` is the one that keeps the epic honest at
the API boundary. ``serialize_lesson`` omits ``day`` when it is not passed, so a
session read is shaped exactly like a lesson read MINUS the field it has no
right to. A day appearing here would mean something upstream invented one.

The create route lives here too, at POST /api/review-sessions, having moved off
/api/story. A review session is not a story about a curriculum day, and hanging
it under the curriculum-shaped router was the same placement error the epic
exists to correct — one layer down and in a URL rather than a button.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.api import app_state
from app.api.models import ReviewSessionSourceResponse
from app.languages import get_language
from app.main import app
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.storage.store import ContentStore
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests.test_api_audio import _fake_render, _make_mock_lesson_with_sections  # noqa: E402


def _lesson(title: str = "A Missed Train") -> Lesson:
    return Lesson(
        title=title,
        language_code="sl",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text="Dober dan!", voice_id="test-voice", language_code="sl")],
            )
        ],
        generation_metadata={"review_requested": ["kavo"], "review_used": ["kavo"]},
    )


@pytest.fixture
def stored():
    store = ContentStore(":memory:")
    app.state.content_store = store
    app.state.language = get_language("sl")
    return store


async def _get(url: str):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(url)


# ── the dated list ───────────────────────────────────────────────────────────


class TestTheList:
    async def test_it_is_dated_and_newest_first(self, stored):
        stored.save_review_session("older", "sl", "2026-08-28", _lesson("Cold Platform"))
        stored.save_review_session(
            "newer", "sl", "2026-09-02", _lesson(), review_requested=["kavo", "vlak"], review_used=["kavo"]
        )

        resp = await _get("/api/review-sessions")

        assert resp.status_code == 200
        items = resp.json()["sessions"]
        assert [i["id"] for i in items] == ["newer", "older"]
        assert items[0]["session_date"] == "2026-09-02"
        assert items[0]["title"] == "A Missed Train"
        assert items[0]["review_requested"] == ["kavo", "vlak"]
        assert items[0]["review_used"] == ["kavo"]

    async def test_no_sessions_is_an_empty_list_not_a_404(self, stored):
        """A learner who has never made one is in a normal state, not an error."""
        resp = await _get("/api/review-sessions")

        assert resp.status_code == 200
        assert resp.json()["sessions"] == []

    async def test_an_unmeasured_session_reports_null_not_zero(self, stored):
        """Empty means unmeasurable, not zero — carried all the way to the wire so
        the list can render no readout rather than 'reused 0 of 0'."""
        stored.save_review_session("sess-1", "sl", "2026-09-02", _lesson())

        item = (await _get("/api/review-sessions")).json()["sessions"][0]

        assert item["review_requested"] is None
        assert item["review_used"] is None


# ── deleting one ────────────────────────────────────────────────────────────
#
# tunatale-ncdm, user-decided 2026-09-13: deleting a session removes the
# `review_sessions` row and its audio, and LEAVES the SRS review history
# intact — the reviews really happened, their grades already propagated into
# FSRS and out to Anki. `test_it_leaves_the_srs_review_history_untouched` is
# the assertion that pins that decision; the rest pin the mechanics.


class TestDeletingOne:
    async def _delete(self, session_id: str):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.delete(f"/api/review-sessions/{session_id}")

    async def test_it_removes_the_session_its_audio_and_reports(self, stored, tmp_path, monkeypatch):
        audio_dir = tmp_path / "audio"
        monkeypatch.setattr("app.config.settings.audio_dir", audio_dir)
        (audio_dir).mkdir(parents=True)
        audio_file = audio_dir / "sess-1.mp3"
        audio_file.write_bytes(b"audio")
        stored.save_review_session("sess-1", "sl", "2026-09-02", _lesson())
        stored.save_audio_file(
            "audio-1", "sess-1", "/media/sl/sess-1/sess-1.mp3", section_index=0, section_type="natural_speed"
        )

        resp = await self._delete("sess-1")

        assert resp.status_code == 200
        assert resp.json() == {"deleted": "sess-1", "files_removed": 1}
        assert stored.get_review_session("sess-1") is None
        assert stored.list_audio_files_for_lesson("sess-1") == []
        assert not audio_file.exists(), "deleted session left its audio file on disk"

    async def test_deleting_an_unknown_session_is_404(self, stored):
        resp = await self._delete("nope")

        assert resp.status_code == 404

    async def test_it_leaves_the_srs_review_history_untouched(self, stored):
        """The decision that pins this whole feature.

        The reviews really happened — their grades already propagated into FSRS
        state and out to Anki — so deleting the session must not unwind them.
        Counts are read BEFORE and AFTER the delete in the same test, never
        hardcoded: the guard is "unchanged", not "still the number I seeded".
        (Until tunatale-5i1p.16 it also counted the retired ``lesson_reviews``;
        a revlog row is seeded now so "unchanged" is not 0 == 0.)
        """
        from app.models.srs_item import Direction, RevlogRow
        from app.models.syntactic_unit import SyntacticUnit
        from app.srs.database import SRSDatabase

        db = SRSDatabase(":memory:")
        app.state.srs_db = db
        stored.save_review_session("sess-1", "sl", "2026-09-02", _lesson())
        db.add_collocation(
            SyntacticUnit(text="banka", translation="bank", word_count=1, difficulty=1, source="test"),
            language_code="sl",
        )
        cid = db.get_collocation_id_by_guid(db.get_collocation("banka").guid)
        db.append_revlog(
            RevlogRow(
                id=1_700_000_000_000,
                collocation_id=cid,
                direction=Direction.RECOGNITION,
                button_chosen=3,
                interval=4,
                last_interval=0,
                factor=2500,
                taken_millis=1000,
                review_kind=0,
                anki_card_id=None,
            )
        )
        with db._get_conn() as conn:
            revlog_before = conn.execute("SELECT COUNT(*) FROM tt_revlog").fetchone()[0]
        assert revlog_before == 1

        resp = await self._delete("sess-1")

        assert resp.status_code == 200
        assert stored.get_review_session("sess-1") is None
        with db._get_conn() as conn:
            revlog_after = conn.execute("SELECT COUNT(*) FROM tt_revlog").fetchone()[0]
        assert revlog_after == revlog_before

    async def test_a_row_whose_file_is_already_missing_still_deletes_cleanly(self, stored, tmp_path, monkeypatch):
        """missing_ok is the contract: a file already gone is the outcome we
        want, not a 500."""
        audio_dir = tmp_path / "audio"
        monkeypatch.setattr("app.config.settings.audio_dir", audio_dir)
        stored.save_review_session("sess-1", "sl", "2026-09-02", _lesson())
        stored.save_audio_file(
            "audio-1", "sess-1", "/media/sl/sess-1/never_written.mp3", section_index=0, section_type="natural_speed"
        )

        resp = await self._delete("sess-1")

        assert resp.status_code == 200
        assert resp.json()["files_removed"] == 1
        assert stored.get_review_session("sess-1") is None


# ── reading one ──────────────────────────────────────────────────────────────


class TestReadingOne:
    async def test_it_comes_back_shaped_like_a_lesson(self, stored):
        stored.save_review_session("sess-1", "sl", "2026-09-02", _lesson())

        resp = await _get("/api/review-sessions/sess-1")

        assert resp.status_code == 200
        body = resp.json()
        assert body["id"] == "sess-1"
        assert body["title"] == "A Missed Train"
        assert body["sections"][0]["phrases"][0]["text"] == "Dober dan!"

    async def test_the_body_has_no_day_field(self, stored):
        """The epic's decision, asserted at the API boundary.

        A session read is a lesson read minus the one field it has no right to.
        If ``day`` appears here, something upstream invented one.
        """
        stored.save_review_session("sess-1", "sl", "2026-09-02", _lesson())

        body = (await _get("/api/review-sessions/sess-1")).json()

        assert "day" not in body

    async def test_it_carries_its_date(self, stored):
        stored.save_review_session("sess-1", "sl", "2026-09-02", _lesson())

        body = (await _get("/api/review-sessions/sess-1")).json()

        assert body["session_date"] == "2026-09-02"

    async def test_an_unknown_session_is_404(self, stored):
        resp = await _get("/api/review-sessions/nope")

        assert resp.status_code == 404

    async def test_a_lesson_id_is_not_a_session_id(self, stored):
        """The two stores of content stay separate in both directions."""
        stored.save_lesson("lesson-1", "c1", 1, _lesson())

        resp = await _get("/api/review-sessions/lesson-1")

        assert resp.status_code == 404


# ── source export ─────────────────────────────────────────────────────────────
#
# Lessons export their editable Story-JSON (GET /api/story/{lesson_id}/source);
# this is the mirror for sessions (bd tunatale-w1fp.4). The blob is the same
# shape, so the only difference is the envelope: a session has no curriculum_id
# or day, and the export is keyed by the session's own id and date — the two
# things regeneration preserves.


class TestSourceExport:
    async def test_it_exports_id_date_and_story(self, stored):
        stored.save_review_session("sess-1", "sl", "2026-09-02", _lesson())

        resp = await _get("/api/review-sessions/sess-1/source")

        assert resp.status_code == 200
        data = resp.json()
        # The exact key set is the premise error guard: a session must never
        # grow a curriculum_id/day, and id/date are what regeneration preserves.
        assert set(data.keys()) == {"session_id", "session_date", "story"}
        assert data["session_id"] == "sess-1"
        assert data["session_date"] == "2026-09-02"
        assert set(data["story"].keys()) == {"title", "key_phrases", "scenes", "dialogue_glosses", "morphology_focus"}
        assert set(ReviewSessionSourceResponse.model_fields) == {"session_id", "session_date", "story"}

    async def test_an_unknown_session_is_404(self, stored):
        resp = await _get("/api/review-sessions/nope/source")

        assert resp.status_code == 404

    async def test_a_stored_story_is_returned_exactly(self, stored):
        """A session built since the source was persisted returns that exact
        blob, never a reconstruction — the same rule export_lesson follows."""
        pinned = {
            "title": "Pinned Story",
            "key_phrases": [],
            "scenes": [
                {
                    "label": "Only Scene",
                    "lines": [{"speaker": "female-1", "text": "Kavo.", "translation": "A coffee."}],
                }
            ],
            "dialogue_glosses": [],
            "morphology_focus": [],
        }
        lesson = _lesson()
        lesson.generation_metadata["story"] = pinned
        stored.save_review_session("sess-pinned", "sl", "2026-09-02", lesson)

        body = (await _get("/api/review-sessions/sess-pinned/source")).json()

        assert body["story"] == pinned

    async def test_a_legacy_session_exports_a_reconstructed_story(self, stored):
        """A session stored before the source was persisted still exports a
        usable Story-JSON via the reconstruction fallback."""
        from app.generation.story import build_lesson_from_story

        story = {
            "title": "A Missed Train",
            "key_phrases": [{"phrase": "dober dan", "translation": "good day"}],
            "scenes": [
                {
                    "label": "On the Platform",
                    "lines": [
                        {"speaker": "female-1", "text": "Dober dan!", "translation": "Good day!"},
                        {"speaker": "male-1", "text": "Prosim kavo.", "translation": "A coffee please."},
                    ],
                }
            ],
            "dialogue_glosses": [{"word": "kavo", "translation": "coffee"}],
            "morphology_focus": [],
        }
        lesson = build_lesson_from_story(story, language=get_language("sl"))
        del lesson.generation_metadata["story"]  # legacy session: no stored source
        stored.save_review_session("sess-legacy", "sl", "2026-09-02", lesson)

        body = (await _get("/api/review-sessions/sess-legacy/source")).json()

        assert body["story"]["title"] == "A Missed Train"
        assert body["story"]["scenes"][0]["lines"][0] == {
            "speaker": "female-1",
            "text": "Dober dan!",
            "translation": "Good day!",
        }


# ── gloss_entry_count ─────────────────────────────────────────────────────────


class TestGlossEntryCount:
    async def test_it_survives_response_model_exclude_unset(self, stored):
        """gloss_entry_count must not vanish from the session response.

        The GET /{session_id} route uses response_model_exclude_unset=True to
        keep `day` out of the payload. A field that silently vanishes under
        that filter is this bead's own failure mode.
        """
        lesson = _lesson()
        lesson.generation_metadata["gloss_entry_count"] = 42
        stored.save_review_session("sess-gloss", "sl", "2026-09-02", lesson)

        body = (await _get("/api/review-sessions/sess-gloss")).json()

        assert body["gloss_entry_count"] == 42

    async def test_none_when_absent(self, stored):
        """A lesson stored before this field existed reports None, not 0."""
        stored.save_review_session("sess-old", "sl", "2026-09-02", _lesson())

        body = (await _get("/api/review-sessions/sess-old")).json()

        assert body["gloss_entry_count"] is None

    async def test_zero_when_measured_and_empty(self, stored):
        """Measured zero must stay distinguishable from unmeasured None."""
        lesson = _lesson()
        lesson.generation_metadata["gloss_entry_count"] = 0
        stored.save_review_session("sess-zero", "sl", "2026-09-02", lesson)

        body = (await _get("/api/review-sessions/sess-zero")).json()

        assert body["gloss_entry_count"] == 0


# ── rendering ────────────────────────────────────────────────────────────────


class TestRendering:
    @pytest.fixture
    def renderable(self, stored, tmp_path):
        renderer = AsyncMock()
        renderer.render = AsyncMock(side_effect=_fake_render)
        app.state.renderer = renderer
        app.state.audio_dir = tmp_path
        stored.save_review_session("sess-1", "sl", "2026-09-02", _make_mock_lesson_with_sections())
        return stored

    async def _render(self, session_id: str):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.post(f"/api/review-sessions/{session_id}/render")

    async def test_it_renders(self, renderable):
        resp = await self._render("sess-1")

        assert resp.status_code == 200
        assert renderable.get_audio_file_row(resp.json()["audio_id"]) is not None

    async def test_the_audio_is_reachable_through_the_existing_route(self, renderable):
        """The payoff of the separate table costing so little.

        `audio_files` joins on an id and never on a curriculum or a day, so once
        the rows exist under the session id, GET /api/audio/lesson/{id} serves
        them with no change at all. If this fails, the reuse claim in the
        commit message is wrong.
        """
        await self._render("sess-1")

        resp = await _get("/api/audio/lesson/sess-1")

        assert resp.status_code == 200
        assert resp.json()["lesson_id"] == "sess-1"
        assert resp.json()["sections"]

    async def test_rendering_an_unknown_session_is_404(self, renderable):
        resp = await self._render("nope")

        assert resp.status_code == 404

    async def test_an_unavailable_renderer_is_503(self, renderable, monkeypatch):
        """Mirrors POST /api/audio/render: a missing TTS binary is a service
        problem, not a bad request."""
        app.state.renderer.render = AsyncMock(side_effect=RuntimeError("ffmpeg not found"))

        resp = await self._render("sess-1")

        assert resp.status_code == 503
        assert "ffmpeg" in resp.json()["detail"]


# ── render status ──────────────────────────────────────────────────────────
#
# An in-flight render marker lives on the server, in memory (`app.state`), and
# the page polls it on mount. The claimed id is added at the start of a render
# and dropped in a `finally`, so a render that finishes OR fails must read
# `rendering: false` again — a failed render wedging the button forever is the
# exact bug these tests exist to keep out.


class TestRenderStatus:
    @pytest.fixture
    def renderable(self, stored, tmp_path):
        renderer = AsyncMock()
        renderer.render = AsyncMock(side_effect=_fake_render)
        app.state.renderer = renderer
        app.state.audio_dir = tmp_path
        stored.save_review_session("sess-1", "sl", "2026-09-02", _make_mock_lesson_with_sections())
        return stored

    async def _render(self, session_id: str):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.post(f"/api/review-sessions/{session_id}/render")

    async def _status(self, session_id: str):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.get(f"/api/review-sessions/{session_id}/render-status")

    async def test_reports_false_when_nothing_is_running(self, renderable):
        resp = await self._status("sess-1")

        assert resp.status_code == 200
        assert resp.json()["rendering"] is False

    async def test_reports_true_while_a_render_is_in_flight(self, renderable):
        gate = asyncio.Event()

        async def _blocking_render(*args, **kwargs):
            await gate.wait()
            return _fake_render(*args, **kwargs)

        app.state.renderer.render = AsyncMock(side_effect=_blocking_render)

        task = asyncio.create_task(self._render("sess-1"))
        await asyncio.sleep(0)

        resp = await self._status("sess-1")

        assert resp.status_code == 200
        assert resp.json()["rendering"] is True

        gate.set()
        await task

    async def test_unknown_session_is_404(self, renderable):
        resp = await self._status("nope")

        assert resp.status_code == 404

    async def test_a_second_render_while_one_is_in_flight_is_409(self, renderable):
        gate = asyncio.Event()

        async def _blocking_render(*args, **kwargs):
            await gate.wait()
            return _fake_render(*args, **kwargs)

        app.state.renderer.render = AsyncMock(side_effect=_blocking_render)

        task = asyncio.create_task(self._render("sess-1"))
        await asyncio.sleep(0)

        try:
            # ⚠️ wait_for, not a bare await. WITHOUT the refusal this second call
            # blocks on the same gate the first render is holding, so the test
            # HANGS rather than failing — measured by sabotage drill 2026-09-08,
            # which deadlocked pytest instead of going red. A guard whose
            # regression signature is a hung CI job is not a guard.
            resp = await asyncio.wait_for(self._render("sess-1"), timeout=5)
        finally:
            gate.set()
            await task

        assert resp.status_code == 409
        assert "already in progress" in resp.json()["detail"]

    async def test_reports_false_again_after_a_render_finishes(self, renderable):
        resp_1 = await self._status("sess-1")
        assert resp_1.json()["rendering"] is False

        await self._render("sess-1")

        resp_2 = await self._status("sess-1")
        assert resp_2.status_code == 200
        assert resp_2.json()["rendering"] is False

    async def test_reports_false_again_after_a_render_fails(self, renderable):
        """The `finally` proof: a render that raises must not leave the session
        wedged as permanently-rendering, or one failure would grey out the
        button forever."""
        app.state.renderer.render = AsyncMock(side_effect=RuntimeError("ffmpeg not found"))

        resp_1 = await self._render("sess-1")
        assert resp_1.status_code == 503

        resp_2 = await self._status("sess-1")
        assert resp_2.status_code == 200
        assert resp_2.json()["rendering"] is False

    # ── a failed render is reported, not just ended (tunatale-lekk) ─────────
    #
    # `rendering: false` alone cannot tell "finished" from "failed", so the page
    # fetched audio that was never made and showed nothing. The failure is kept
    # in memory beside the in-flight set (same lifetime rule: a restart forgets
    # both) until the next render of that session starts.

    async def test_idle_when_nothing_has_run(self, renderable):
        body = (await self._status("sess-1")).json()

        assert (body["state"], body["error"]) == ("idle", None)

    async def test_rendering_while_in_flight(self, renderable):
        gate = asyncio.Event()

        async def _blocking_render(*args, **kwargs):
            await gate.wait()
            return _fake_render(*args, **kwargs)

        app.state.renderer.render = AsyncMock(side_effect=_blocking_render)
        task = asyncio.create_task(self._render("sess-1"))
        await asyncio.sleep(0)
        try:
            body = (await self._status("sess-1")).json()
        finally:
            gate.set()
            await task

        assert (body["rendering"], body["state"], body["error"]) == (True, "rendering", None)

    async def test_a_failed_render_reports_failed_with_its_error(self, renderable):
        app.state.renderer.render = AsyncMock(side_effect=RuntimeError("ffmpeg not found"))
        assert (await self._render("sess-1")).status_code == 503

        body = (await self._status("sess-1")).json()

        assert (body["rendering"], body["state"], body["error"]) == (False, "failed", "ffmpeg not found")

    async def test_the_next_render_clears_the_failure(self, renderable):
        app.state.renderer.render = AsyncMock(side_effect=RuntimeError("ffmpeg not found"))
        await self._render("sess-1")
        app.state.renderer.render = AsyncMock(side_effect=_fake_render)

        assert (await self._render("sess-1")).status_code == 200

        body = (await self._status("sess-1")).json()
        assert (body["state"], body["error"]) == ("idle", None)

    async def test_the_status_reads_the_shared_failure_record(self, renderable):
        """The background render (publishing) writes the same record the route reads."""
        app_state.review_render_failures(app)["sess-1"] = "Azure throttled"

        body = (await self._status("sess-1")).json()

        assert (body["state"], body["error"]) == ("failed", "Azure throttled")

    async def test_a_background_render_failure_is_recorded_and_a_success_clears_it(self, renderable, tmp_path):
        from app.generation.publishing import _render_session_audio

        failing = AsyncMock()
        failing.render = AsyncMock(side_effect=RuntimeError("Azure throttled"))
        in_flight: set[str] = set()
        failures: dict[str, str] = {}
        lesson = renderable.get_review_session("sess-1")

        await _render_session_audio(
            store=renderable,
            renderer=failing,
            audio_dir=tmp_path,
            session_id="sess-1",
            lesson=lesson,
            renders_in_flight=in_flight,
            render_failures=failures,
        )
        assert failures == {"sess-1": "Azure throttled"}
        assert in_flight == set()

        await _render_session_audio(
            store=renderable,
            renderer=app.state.renderer,
            audio_dir=tmp_path,
            session_id="sess-1",
            lesson=lesson,
            renders_in_flight=in_flight,
            render_failures=failures,
        )
        assert failures == {}


# ── the transcript comes from the SHARED content route ───────────────────────


class TestTheTranscript:
    """A session's transcript is served by GET /api/srs/content/{id}/transcript.

    ⚠️ THERE IS NO SESSION-SPECIFIC TRANSCRIPT ROUTE, and there was briefly. The
    same obstacle — a handler whose only lesson-specific line was
    ``store.get_lesson(id)`` — appeared five times in this epic: render,
    transcript, listen, review-queue, listen-preview. Adding a twin per endpoint
    was the wrong shape; ``ContentStore.get_readable_content`` resolves either,
    and the route family was renamed to say so.
    """

    async def test_a_session_resolves_through_the_content_route(self, stored):
        from app.srs.database import SRSDatabase

        stored.save_review_session("sess-1", "sl", "2026-09-02", _lesson())
        app.state.srs_db = SRSDatabase(":memory:")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/srs/content/sess-1/transcript")

        assert resp.status_code == 200
        assert resp.json()["lesson_id"] == "sess-1"

    async def test_a_lesson_still_resolves_through_the_same_route(self, stored):
        """The regression control: widening the lookup must not cost the lesson."""
        from app.srs.database import SRSDatabase

        stored.save_lesson("lesson-1", "c1", 1, _lesson())
        app.state.srs_db = SRSDatabase(":memory:")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/srs/content/lesson-1/transcript")

        assert resp.status_code == 200

    async def test_an_unknown_id_is_404(self, stored):
        from app.srs.database import SRSDatabase

        app.state.srs_db = SRSDatabase(":memory:")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/srs/content/nope/transcript")

        assert resp.status_code == 404
