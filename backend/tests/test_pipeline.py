"""Unit tests for LessonPipeline (DI-based fakes, no patch("app.…"))."""

from __future__ import annotations

import asyncio
import time

import pytest

from app.generation.pipeline import LessonPipeline
from app.generation.story import StoryGenerationError
from app.languages import get_language
from app.llm.activity import ActivityLog
from app.models.curriculum import Curriculum, CurriculumDay
from app.models.lesson import Lesson, Section, SectionType
from app.storage.store import ContentStore

# ── Fakes ───────────────────────────────────────────────────────────────────


class FakeStoryGenerator:
    def __init__(self):
        self.calls: list[dict] = []
        self.lesson_to_return = Lesson(
            title="Generated Lesson",
            language_code="sl",
            sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])],
        )
        self.fail_count: int = 0
        self.raise_error: Exception = StoryGenerationError("mock error")

    async def generate(
        self,
        curriculum_day,
        language,
        strategy,
        cefr_level="A2",
        *,
        srs_db=None,
        review_pressure=None,
        content_store=None,
        curriculum_id=None,
        owner,
    ):
        # `srs_db` is RECORDED, not ignored: the pipeline is the third call site
        # of build_story_prompts and the one no HTTP test drives, so this double
        # is the only place its per-language db argument can be observed.
        self.calls.append(
            {
                "curriculum_day": curriculum_day,
                "language": language,
                "strategy": strategy,
                "cefr_level": cefr_level,
                "srs_db": srs_db,
                "review_pressure": review_pressure,
                "content_store": content_store,
                "curriculum_id": curriculum_id,
                "owner": owner,
            }
        )
        if self.fail_count > 0:
            self.fail_count -= 1
            raise self.raise_error
        return self.lesson_to_return


class FakeRenderer:
    def __init__(self):
        self.calls: list[dict] = []

    async def render(self, lesson, full_path, section_paths=None, *, on_progress=None):
        self.calls.append(
            {
                "lesson": lesson,
                "full_path": full_path,
                "section_paths": section_paths,
            }
        )
        # full_path is None for a production render (tunatale-guzo.3: the
        # full-lesson file is no longer encoded), so the fake may not assume it.
        if full_path is not None:
            full_path.parent.mkdir(parents=True, exist_ok=True)
            full_path.write_bytes(b"audio")
        if section_paths:
            for sp in section_paths:
                sp.parent.mkdir(parents=True, exist_ok=True)
                sp.write_bytes(b"section")
        from app.audio.cues import Cue

        return [
            Cue(
                index=0,
                start_ms=0,
                end_ms=1000,
                section_index=None,
                section_type=None,
                phrase_index=0,
                role="narrator",
                language_code="en",
                text="test",
            ),
        ]


class FakeLLMClient:
    def __init__(self):
        self.last_429: dict | None = None
        self.last_rate_limits: dict | None = None
        self.last_provider: str | None = None


class RecorderSleep:
    def __init__(self):
        self.calls: list[float] = []

    async def __call__(self, duration: float) -> None:
        self.calls.append(duration)


# ── Fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def fake_generator():
    return FakeStoryGenerator()


@pytest.fixture
def fake_renderer():
    return FakeRenderer()


@pytest.fixture
def fake_llm():
    return FakeLLMClient()


@pytest.fixture
def activity_log():
    return ActivityLog(maxlen=100)


@pytest.fixture
def sleep_recorder():
    return RecorderSleep()


@pytest.fixture
def pipeline(fake_generator, fake_renderer, fake_llm, activity_log, sleep_recorder, tmp_path):
    stores = {"sl": ContentStore(":memory:"), "no": ContentStore(":memory:")}
    languages = {"sl": get_language("sl"), "no": get_language("no")}
    srs_dbs: dict = {}
    return LessonPipeline(
        story_generator=fake_generator,
        renderer=fake_renderer,
        audio_dir=tmp_path,
        content_stores=stores,
        languages=languages,
        srs_dbs=srs_dbs,
        activity_log=activity_log,
        llm_client=fake_llm,
        sleep=sleep_recorder,
        max_attempts=4,
        max_wait_s=90.0,
    )


def sl_store(pipeline):
    return pipeline._content_stores["sl"]


async def wait_for_job(pipeline, lc, cid, day, state, timeout=5.0):
    deadline = time.monotonic() + timeout
    key = (None, lc, cid, day)
    while time.monotonic() < deadline:
        record = pipeline._jobs.get(key)
        if record and record["state"] == state:
            return record
        await asyncio.sleep(0.01)
    pytest.fail(f"Job {key} did not reach state {state!r} in {timeout}s (got {record})")


# ── Tests ───────────────────────────────────────────────────────────────────


class TestPipelineHappyPath:
    async def test_generate_job_goes_through_full_cycle(self, pipeline, fake_generator, fake_renderer, activity_log):
        """Generate job: queued → generating → rendering → ready, lesson saved."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="Day 1", focus="hello", collocations=["hi"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        record = await wait_for_job(pipeline, "sl", cid, 1, "ready")

        assert record["state"] == "ready"
        assert record["lesson_id"] is not None
        lesson_result = store.get_latest_lesson_by_day(cid, 1)
        assert lesson_result is not None
        assert lesson_result[1].title == "Generated Lesson"
        curriculum = store.get_curriculum(cid)
        assert curriculum is not None
        assert curriculum.days[0].title == "Generated Lesson"
        assert len(fake_renderer.calls) == 1
        events, _ = activity_log.events_since(0)
        states = [e["state"] for e in events if e["kind"] == "pipeline"]
        assert states == ["queued", "generating", "rendering", "ready"]

    async def test_generate_hands_the_per_language_srs_db_to_the_generator(self, pipeline, fake_generator):
        """bd tunatale-fgeq.2 / M1 — the pipeline is the THIRD call site of
        build_story_prompts and the only one no HTTP test drives.

        Two defects are covered, and the second is why the job is enqueued for
        Norwegian rather than Slovene: passing nothing at all (the auto path
        silently reverts to "(none yet)"), and passing the DEFAULT language's db
        (review words drawn from the wrong deck — plausible output, no error).
        A same-language assertion would pass under the second.
        """
        from app.srs.database import SRSDatabase

        sl_sentinel, no_sentinel = SRSDatabase(":memory:"), SRSDatabase(":memory:")
        pipeline._srs_dbs["sl"] = sl_sentinel
        pipeline._srs_dbs["no"] = no_sentinel

        store = pipeline._content_stores["no"]
        cid = "cur-review-db"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="test",
                language_code="no",
                cefr_level="A2",
                days=[
                    CurriculumDay(day=1, title="Day 1", focus="hello", collocations=["hei"], learning_objective="lo"),
                ],
            ),
        )

        pipeline.start()
        pipeline.enqueue("no", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "no", cid, 1, "ready")

        assert fake_generator.calls[0]["srs_db"] is no_sentinel

    async def test_generate_hands_the_per_language_store_and_curriculum_to_the_generator(
        self, pipeline, fake_generator
    ):
        """tunatale-g8mu — DEEPER reads the previous day's dialogue from the
        content store. The same two defects as the srs_db test above: passing
        nothing (every DEEPER lesson silently loses its source), and passing the
        default language's store (a Slovene "previous day" for a Norwegian one)."""
        store = pipeline._content_stores["no"]
        assert pipeline._content_stores["sl"] is not store
        cid = "cur-source-store"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="test",
                language_code="no",
                cefr_level="A2",
                days=[
                    CurriculumDay(day=1, title="Day 1", focus="hello", collocations=["hei"], learning_objective="lo"),
                ],
            ),
        )

        pipeline.start()
        pipeline.enqueue("no", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "no", cid, 1, "ready")

        assert fake_generator.calls[0]["content_store"] is store
        assert fake_generator.calls[0]["curriculum_id"] == cid

    async def test_generate_uses_the_curriculums_review_pressure(self, pipeline, fake_generator):
        """bd tunatale-po5s — the auto path was locked at NATURAL with no way to
        change it, because the pipeline read no setting at all. The dial lives on
        `curriculum.metadata`, like `generation_mode`."""
        from app.models.strategy import ReviewPressure

        store = pipeline._content_stores["sl"]
        cid = "cur-pressure"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="test",
                language_code="sl",
                cefr_level="A2",
                days=[
                    CurriculumDay(day=1, title="Day 1", focus="hello", collocations=["hi"], learning_objective="lo"),
                ],
                metadata={"review_pressure": "INSISTENT"},
            ),
        )

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "ready")

        assert fake_generator.calls[0]["review_pressure"] is ReviewPressure.INSISTENT

    async def test_render_only_job(self, pipeline, fake_renderer):
        """Render-only job for an existing lesson without audio."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="Day 1", focus="hello", collocations=["hi"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)
        lesson = Lesson(
            title="Existing",
            language_code="sl",
            sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])],
        )
        store.save_lesson("lesson-1", cid, 1, lesson)

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "render", user_id=None)
        record = await wait_for_job(pipeline, "sl", cid, 1, "ready")

        assert record["state"] == "ready"
        assert len(fake_renderer.calls) == 1
        # The resolved lesson id is stamped on the record so status_for
        # reports lesson_id + has_audio for ready render-only jobs.
        assert record["lesson_id"] == "lesson-1"
        status = pipeline.status_for("sl", cid, user_id=None)
        assert status["days"][0]["lesson_id"] == "lesson-1"
        assert status["days"][0]["has_audio"] is True

    async def test_reconcile_enqueues_missing_lessons(self, pipeline):
        """reconcile enqueues generate jobs for committed days without a lesson."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
                CurriculumDay(day=2, title="D2", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)

        pipeline.start()
        pipeline.reconcile("sl", cid, user_id=None)

        rec1 = pipeline._jobs.get((None, "sl", cid, 1))
        rec2 = pipeline._jobs.get((None, "sl", cid, 2))
        assert rec1 is not None
        assert rec2 is not None
        assert rec1["kind"] == "generate"
        assert rec2["kind"] == "generate"

        await wait_for_job(pipeline, "sl", cid, 1, "ready")
        await wait_for_job(pipeline, "sl", cid, 2, "ready")

    async def test_reconcile_skips_ready_days(self, pipeline):
        """A day with lesson + audio is not enqueued by reconcile."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)
        lesson = Lesson(
            title="Ready",
            language_code="sl",
            sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])],
        )
        store.save_lesson("lesson-1", cid, 1, lesson)
        audio_path = pipeline._audio_dir / "audio.wav"
        audio_path.write_bytes(b"audio")
        store.save_audio_file("audio-1", "lesson-1", str(audio_path))

        pipeline.reconcile("sl", cid, user_id=None)
        assert (None, "sl", cid, 1) not in pipeline._jobs


class TestRateLimitBackoff:
    async def test_rate_limit_retry_succeeds(self, pipeline, fake_generator, fake_llm, sleep_recorder):
        """Rate-limited generate: retries after waiting, succeeds on attempt 2."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)
        fake_generator.fail_count = 1
        fake_generator.raise_error = StoryGenerationError("rate-limited by Groq")
        fake_llm.last_429 = {"at": time.time(), "retry_after_s": 15.0}

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "ready")

        assert len(sleep_recorder.calls) >= 1
        assert sleep_recorder.calls[0] >= 15.0
        assert len(fake_generator.calls) == 2
        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert record["state"] == "ready"

    async def test_rate_limit_exhausted(self, pipeline, fake_generator, fake_llm, sleep_recorder):
        """Rate-limited generate exhausts retries → failed(retryable=True)."""
        store = sl_store(pipeline)
        cid = "cur-1"
        pipeline._max_attempts = 2
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)
        fake_generator.fail_count = 99
        fake_generator.raise_error = StoryGenerationError("rate-limited by Groq")
        fake_llm.last_429 = {"at": time.time(), "retry_after_s": 15.0}

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "failed")

        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert record["state"] == "failed"
        assert record["retryable"] is True

    async def test_non_rate_limit_error_fails_immediately(self, pipeline, fake_generator, sleep_recorder):
        """Non-rate-limit StoryGenerationError → immediate failed, no sleep."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)
        fake_generator.fail_count = 1
        fake_generator.raise_error = StoryGenerationError("Malformed JSON from LLM")

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "failed")

        assert len(sleep_recorder.calls) == 0
        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert record["state"] == "failed"
        assert "Malformed" in record["error"]


class TestLLMErrorHandling:
    """A 429 now surfaces as LLMError (opt-in-fallback: complete() no longer
    rescues via Ollama), which escapes StoryGenerator.generate uncaught. The
    pipeline must treat LLMError identically to a StoryGenerationError — else a
    real rate-limit falls through to the worker's generic 'Unexpected pipeline
    error' and the 429 backoff never runs.
    """

    async def test_llm_error_429_retries_and_succeeds(self, pipeline, fake_generator, fake_llm, sleep_recorder):
        """A 429 LLMError waits out the window and retries (not a hard failure)."""
        from app.llm.client import LLMError

        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
        )
        store.save_curriculum(cid, curriculum)
        fake_generator.fail_count = 1
        fake_generator.raise_error = LLMError("Groq returned 429 Too Many Requests (retry after 37s)")
        # Detection is the last_429 timestamp, not a message-substring match (a bare
        # 429 LLMError carries no 'rate-limited' token). Real _call_groq stamps it
        # DURING the failing call (so at >= the attempt's t0); a future ts simulates that.
        fake_llm.last_429 = {"at": time.time() + 1000, "retry_after_s": 37.0}

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "ready")

        assert len(sleep_recorder.calls) >= 1
        assert len(fake_generator.calls) == 2
        assert pipeline._jobs[(None, "sl", cid, 1)]["state"] == "ready"

    async def test_llm_error_non_rate_limit_fails_immediately(self, pipeline, fake_generator, sleep_recorder):
        """A non-429 LLMError (e.g. HTTP 401) → failed(retryable), no backoff sleep,
        and the real error message is preserved (not 'Unexpected pipeline error')."""
        from app.llm.client import LLMError

        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
        )
        store.save_curriculum(cid, curriculum)
        fake_generator.fail_count = 99
        fake_generator.raise_error = LLMError("Groq returned HTTP 401")

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "failed")

        assert len(sleep_recorder.calls) == 0
        record = pipeline._jobs[(None, "sl", cid, 1)]
        assert record["retryable"] is True
        assert "401" in record["error"]


class TestFailureStickiness:
    async def test_reconcile_does_not_re_enqueue_failed(self, pipeline, fake_generator, fake_llm):
        """reconcile() does NOT re-enqueue previously-failed jobs."""
        store = sl_store(pipeline)
        cid = "cur-1"
        pipeline._max_attempts = 1
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)
        fake_generator.fail_count = 1
        fake_generator.raise_error = StoryGenerationError("rate-limited by Groq")
        fake_llm.last_429 = {"at": time.time(), "retry_after_s": 15.0}

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "failed")

        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert record["state"] == "failed"

        pipeline.reconcile("sl", cid, user_id=None)
        record2 = pipeline._jobs.get((None, "sl", cid, 1))
        assert record2["state"] == "failed"

    async def test_retry_resets_failed_job(self, pipeline, fake_generator, fake_llm):
        """retry() clears a failed record and re-enqueues."""
        store = sl_store(pipeline)
        cid = "cur-1"
        pipeline._max_attempts = 1
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)
        fake_generator.fail_count = 1
        fake_generator.raise_error = StoryGenerationError("rate-limited")
        fake_llm.last_429 = {"at": time.time(), "retry_after_s": 15.0}

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "failed")

        status = pipeline.retry("sl", cid, 1, user_id=None)
        assert status == "queued"
        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert record["state"] == "queued"

    async def test_retry_ready_day_returns_ready(self, pipeline):
        """retry() on a complete day returns 'ready' without enqueuing."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)
        lesson = Lesson(
            title="Done",
            language_code="sl",
            sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])],
        )
        store.save_lesson("lesson-1", cid, 1, lesson)
        audio_path = pipeline._audio_dir / "audio.wav"
        audio_path.write_bytes(b"audio")
        store.save_audio_file("a-1", "lesson-1", str(audio_path))

        status = pipeline.retry("sl", cid, 1, user_id=None)
        assert status == "ready"
        assert (None, "sl", cid, 1) not in pipeline._jobs


class TestRegenerate:
    async def test_regenerate_forces_new_lesson(self, pipeline, fake_generator):
        """regenerate() enqueues a generate job with force=True even if lesson exists."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)
        lesson = Lesson(
            title="Old",
            language_code="sl",
            sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])],
        )
        store.save_lesson("old-id", cid, 1, lesson)
        audio_path = pipeline._audio_dir / "audio.wav"
        audio_path.write_bytes(b"audio")
        store.save_audio_file("a-1", "old-id", str(audio_path))

        pipeline.start()
        status = pipeline.regenerate("sl", cid, 1, user_id=None)
        assert status == "queued"
        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert record["force"] is True

        await wait_for_job(pipeline, "sl", cid, 1, "ready")
        new_lesson = store.get_latest_lesson_by_day(cid, 1)
        assert new_lesson is not None
        assert new_lesson[0] != "old-id"

    async def test_regenerate_passes_strategy_to_generator(self, pipeline, fake_generator):
        """regenerate(strategy="DEEPER") reaches the story generator as DEEPER."""
        from app.models.strategy import ContentStrategy

        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)

        pipeline.start()
        status = pipeline.regenerate("sl", cid, 1, strategy="DEEPER", user_id=None)
        assert status == "queued"

        await wait_for_job(pipeline, "sl", cid, 1, "ready")
        assert fake_generator.calls[-1]["strategy"] is ContentStrategy.DEEPER

    async def test_regenerate_409_for_active(self, pipeline):
        """regenerate() on a currently active job raises RuntimeError."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)

        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        with pytest.raises(RuntimeError):
            pipeline.regenerate("sl", cid, 1, user_id=None)


class Test404And409:
    async def test_retry_404(self, pipeline):
        """retry() on a day not in the curriculum raises KeyError."""
        with pytest.raises(KeyError):
            pipeline.retry("sl", "nonexistent", 1, user_id=None)

    async def test_retry_409_for_active(self, pipeline):
        """retry() on a currently active job raises RuntimeError."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        with pytest.raises(RuntimeError):
            pipeline.retry("sl", cid, 1, user_id=None)


class TestPerLanguageRouting:
    async def test_writes_to_correct_store(self, pipeline):
        """Jobs for different languages write to their respective stores."""
        sl_store = pipeline._content_stores["sl"]
        no_store = pipeline._content_stores["no"]

        cid = "cur-1"
        for code in ("sl", "no"):
            store = pipeline._content_stores[code]
            curriculum = Curriculum(
                id=cid,
                topic="test",
                language_code=code,
                cefr_level="A2",
                days=[
                    CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
                ],
            )
            store.save_curriculum(cid, curriculum)

        pipeline.start()
        for code in ("sl", "no"):
            pipeline.enqueue(code, cid, 1, "generate", user_id=None)
            await wait_for_job(pipeline, code, cid, 1, "ready")

        assert sl_store.get_latest_lesson_by_day(cid, 1) is not None
        assert no_store.get_latest_lesson_by_day(cid, 1) is not None


class TestStart:
    async def test_start_idempotent(self, pipeline):
        """Calling start() twice does not create a second worker."""
        pipeline.start()
        t1 = pipeline._worker_task
        pipeline.start()
        assert pipeline._worker_task is t1
        await pipeline.shutdown()


class TestEnqueueGuard:
    async def test_enqueue_skip_active(self, pipeline):
        """enqueue() returns without adding when a job is already queued."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )

        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert record["state"] == "queued"
        assert record["kind"] == "generate"

    async def test_enqueue_skip_ready_no_force(self, pipeline):
        """enqueue() with force=False on ready job returns without re-queueing."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )

        pipeline._jobs[(None, "sl", cid, 1)] = {
            "state": "ready",
            "kind": "generate",
            "force": False,
            "lesson_id": None,
            "attempts": 0,
            "updated_at": 0,
        }
        pipeline.enqueue("sl", cid, 1, "generate", force=False, user_id=None)
        assert pipeline._jobs[(None, "sl", cid, 1)]["state"] == "ready"


class TestReconcileEdgeCases:
    async def test_reconcile_no_curriculum(self, pipeline):
        """reconcile() silently returns when curriculum does not exist."""
        pipeline.reconcile("sl", "nonexistent", user_id=None)
        assert len(pipeline._jobs) == 0

    async def test_reconcile_enqueues_render_for_existing_lesson_without_audio(self, pipeline):
        """reconcile() enqueues a render job for a day with a lesson but no audio."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        lesson = Lesson(
            title="No Audio", language_code="sl", sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])]
        )
        store.save_lesson("lesson-1", cid, 1, lesson)

        pipeline.reconcile("sl", cid, user_id=None)
        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert record is not None
        assert record["kind"] == "render"


class TestStatusFor:
    async def test_status_for_empty(self, pipeline):
        """status_for returns active=False with empty days for missing curriculum."""
        result = pipeline.status_for("sl", "nonexistent", user_id=None)
        assert result == {"active": False, "days": []}

    async def test_status_for_with_job_record(self, pipeline):
        """status_for includes job records with correct state."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        pipeline._jobs[(None, "sl", cid, 1)] = {
            "state": "failed",
            "kind": "generate",
            "force": False,
            "lesson_id": None,
            "attempts": 0,
            "updated_at": 0,
            "error": "test error",
            "retryable": True,
            "detail": "test detail",
        }
        result = pipeline.status_for("sl", cid, user_id=None)
        assert result["active"] is False
        assert result["days"][0]["state"] == "failed"
        assert result["days"][0]["error"] == "test error"

    async def test_status_for_active_flag(self, pipeline):
        """status_for sets active=True when a job is queued/generating/rendering."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        pipeline._jobs[(None, "sl", cid, 1)] = {
            "state": "queued",
            "kind": "generate",
            "force": False,
            "lesson_id": None,
            "attempts": 0,
            "updated_at": 0,
        }
        result = pipeline.status_for("sl", cid, user_id=None)
        assert result["active"] is True

    async def test_status_for_lesson_without_record(self, pipeline):
        """status_for reports ready for a day with lesson+audio but no job record."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        lesson = Lesson(
            title="Done", language_code="sl", sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])]
        )
        store.save_lesson("lesson-1", cid, 1, lesson)

        result = pipeline.status_for("sl", cid, user_id=None)
        assert result["days"][0]["state"] == "ready"

    async def test_status_for_lesson_with_record_and_lesson_id(self, pipeline):
        """status_for includes has_audio for a job with lesson_id."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        lesson = Lesson(
            title="Done", language_code="sl", sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])]
        )
        store.save_lesson("lid", cid, 1, lesson)
        pipeline._jobs[(None, "sl", cid, 1)] = {
            "state": "ready",
            "kind": "generate",
            "force": False,
            "lesson_id": "lid",
            "attempts": 0,
            "updated_at": 0,
        }
        result = pipeline.status_for("sl", cid, user_id=None)
        assert result["days"][0]["lesson_id"] == "lid"
        assert result["days"][0]["has_audio"] is False

    async def test_status_for_day_without_record_or_lesson(self, pipeline):
        """status_for skips curriculum days that have no record and no saved lesson."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[
                    CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
                    CurriculumDay(day=2, title="D2", focus="f", collocations=["c"], learning_objective="lo"),
                ],
            ),
        )
        pipeline._jobs[(None, "sl", cid, 1)] = {
            "state": "ready",
            "kind": "generate",
            "force": False,
            "lesson_id": None,
            "attempts": 0,
            "updated_at": 0,
        }
        result = pipeline.status_for("sl", cid, user_id=None)
        # day 1 has a record, day 2 has neither record nor lesson → only day 1 appears
        assert len(result["days"]) == 1
        assert result["days"][0]["day"] == 1

    async def test_status_for_positions_come_from_the_curriculum_not_the_row_order(self, pipeline):
        """Rows are skipped when a day has no work, so position must not be the row index."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[
                    CurriculumDay(day=d, title=f"D{d}", focus="f", collocations=["c"], learning_objective="lo")
                    for d in (1, 2, 5)
                ],
            ),
        )
        # Day 2 has no record and no lesson → skipped; days 1 and 5 are positions 1 and 3.
        for day in (1, 5):
            pipeline._jobs[(None, "sl", cid, day)] = {
                "state": "ready",
                "kind": "generate",
                "force": False,
                "lesson_id": None,
                "attempts": 0,
                "updated_at": 0,
            }
        result = pipeline.status_for("sl", cid, user_id=None)
        assert [(d["day"], d["position"]) for d in result["days"]] == [(1, 1), (5, 3)]


class TestRetryEdgeCases:
    async def test_retry_ready_day_with_job_record(self, pipeline):
        """retry() on a ready day that still has a job record cleans it up."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        lesson = Lesson(
            title="Done", language_code="sl", sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])]
        )
        store.save_lesson("lesson-1", cid, 1, lesson)
        audio_path = pipeline._audio_dir / "audio.wav"
        audio_path.write_bytes(b"audio")
        store.save_audio_file("a-1", "lesson-1", str(audio_path))
        pipeline._jobs[(None, "sl", cid, 1)] = {
            "state": "failed",
            "kind": "generate",
            "force": False,
            "lesson_id": "lesson-1",
            "attempts": 1,
            "updated_at": 0,
        }

        status = pipeline.retry("sl", cid, 1, user_id=None)
        assert status == "ready"
        assert (None, "sl", cid, 1) not in pipeline._jobs


class TestGenerateEdgeCases:
    async def test_generate_curriculum_not_found(self, pipeline, fake_generator):
        """_generate marks job failed when curriculum is missing."""
        pipeline._jobs[(None, "sl", "no-cur", 1)] = {
            "state": "generating",
            "kind": "generate",
            "curriculum_id": "no-cur",
            "day": 1,
            "language_code": "sl",
            "force": False,
            "lesson_id": None,
            "attempts": 0,
            "updated_at": 0,
            "detail": None,
            "error": None,
            "retryable": None,
        }
        pipeline.start()
        queue_key = (None, "sl", "no-cur", 1)
        pipeline._queue.put_nowait(queue_key)
        await wait_for_job(pipeline, "sl", "no-cur", 1, "failed")

        record = pipeline._jobs[queue_key]
        assert record["state"] == "failed"
        assert "not found" in record["error"]
        assert record["retryable"] is False

    async def test_generate_day_not_found(self, pipeline, fake_generator):
        """_generate marks job failed when day is missing from curriculum."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        pipeline._jobs[(None, "sl", cid, 99)] = {
            "state": "generating",
            "kind": "generate",
            "curriculum_id": cid,
            "day": 99,
            "language_code": "sl",
            "force": False,
            "lesson_id": None,
            "attempts": 0,
            "updated_at": 0,
            "detail": None,
            "error": None,
            "retryable": None,
        }
        pipeline.start()
        queue_key = (None, "sl", cid, 99)
        pipeline._queue.put_nowait(queue_key)
        await wait_for_job(pipeline, "sl", cid, 99, "failed")

        record = pipeline._jobs[queue_key]
        assert record["state"] == "failed"
        assert "not found" in record["error"]
        assert record["retryable"] is False


class TestRetryEdgeCases2:
    async def test_retry_lesson_without_audio_enqueues_render(self, pipeline):
        """retry() on a day with a lesson but no audio enqueues a RENDER job.

        Re-generating would burn LLM quota for nothing — the story already
        exists; only the audio render failed or is missing.
        """
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        lesson = Lesson(
            title="No Audio", language_code="sl", sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])]
        )
        store.save_lesson("lid", cid, 1, lesson)

        status = pipeline.retry("sl", cid, 1, user_id=None)
        assert status == "queued"
        assert pipeline._jobs[(None, "sl", cid, 1)]["kind"] == "render"


class TestRateLimitWithTokens:
    async def test_rate_limit_with_tokens_reset(self, pipeline, fake_generator, fake_llm, sleep_recorder):
        """Rate-limit retry uses tokens_reset when last_rate_limits is set."""
        store = sl_store(pipeline)
        cid = "cur-1"
        pipeline._max_attempts = 2
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        fake_generator.fail_count = 1
        fake_generator.raise_error = StoryGenerationError("rate-limited by Groq")
        fake_llm.last_429 = {"at": time.time(), "retry_after_s": 5.0}
        fake_llm.last_rate_limits = {"captured_at": time.time() + 100, "tokens_reset_s": 30}

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "ready")

    async def test_rate_limit_with_none_tokens(self, pipeline, fake_generator, fake_llm, sleep_recorder):
        """Rate-limit retry handles None captured_at gracefully."""
        store = sl_store(pipeline)
        cid = "cur-1"
        pipeline._max_attempts = 2
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        fake_generator.fail_count = 1
        fake_generator.raise_error = StoryGenerationError("rate-limited by Groq")
        fake_llm.last_429 = {"at": time.time(), "retry_after_s": 5.0}
        fake_llm.last_rate_limits = {"captured_at": None, "tokens_reset_s": None}

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "ready")


class TestRenderEdgeCases:
    async def test_render_no_lesson_in_store(self, pipeline, fake_renderer):
        """Render-only job with no stored lesson fails."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "render", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "failed")
        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert "No lesson found" in record["error"]

    async def test_render_lesson_id_not_in_store(self, pipeline, fake_renderer):
        """Render fails when lesson_id is set but lesson was deleted from store."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        pipeline._jobs[(None, "sl", cid, 1)] = {
            "state": "queued",
            "kind": "render",
            "curriculum_id": cid,
            "day": 1,
            "language_code": "sl",
            "force": False,
            "lesson_id": "ghost-lesson",
            "attempts": 0,
            "updated_at": 0,
            "detail": None,
            "error": None,
            "retryable": None,
        }
        pipeline.start()
        pipeline._queue.put_nowait((None, "sl", cid, 1))
        await wait_for_job(pipeline, "sl", cid, 1, "failed")
        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert "not found" in record["error"]

    async def test_render_raises_exception(self, pipeline):
        """_render handles exceptions from render_lesson_audio."""

        class FailingRenderer:
            async def render(self, lesson, full_path, section_paths=None, *, on_progress=None):
                raise RuntimeError("TTS engine offline")

        pipeline._renderer = FailingRenderer()
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        lesson = Lesson(
            title="Fail Render",
            language_code="sl",
            sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])],
        )
        store.save_lesson("lid", cid, 1, lesson)
        pipeline._jobs[(None, "sl", cid, 1)] = {
            "state": "queued",
            "kind": "render",
            "curriculum_id": cid,
            "day": 1,
            "language_code": "sl",
            "force": False,
            "lesson_id": "lid",
            "attempts": 0,
            "updated_at": 0,
            "detail": None,
            "error": None,
            "retryable": None,
        }
        pipeline.start()
        pipeline._queue.put_nowait((None, "sl", cid, 1))
        await wait_for_job(pipeline, "sl", cid, 1, "failed")


class TestWorkerEdgeCases:
    async def test_worker_handles_cancelled_error_in_process(self, pipeline):
        """Worker catches CancelledError during _process_job and exits."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )

        pipeline.start()
        await pipeline.shutdown()
        assert pipeline._worker_task is None

    async def test_worker_cancelled_during_long_sleep(self, tmp_path):
        """Cancellation during a long rate-limit sleep exits cleanly."""
        import asyncio as _asyncio

        from app.llm.activity import ActivityLog

        gen = FakeStoryGenerator()
        gen.fail_count = 99
        gen.raise_error = StoryGenerationError("rate-limited")
        llm = FakeLLMClient()
        llm.last_429 = {"at": 9999999999.0, "retry_after_s": 30.0}
        store = ContentStore(":memory:")
        store.save_curriculum(
            "cur-1",
            Curriculum(
                id="cur-1",
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )

        pipeline = LessonPipeline(
            story_generator=gen,
            renderer=FakeRenderer(),
            audio_dir=tmp_path,
            content_stores={"sl": store},
            languages={"sl": get_language("sl")},
            srs_dbs={},
            activity_log=ActivityLog(maxlen=100),
            llm_client=llm,
            sleep=_asyncio.sleep,
            max_attempts=2,
        )
        pipeline.start()
        pipeline.enqueue("sl", "cur-1", 1, "generate", user_id=None)
        await _asyncio.sleep(0.05)
        await pipeline.shutdown()
        assert pipeline._worker_task is None

    async def test_process_job_no_record_is_noop(self, pipeline):
        """_process_job with a key not in _jobs silently returns."""
        pipeline._queue.put_nowait((None, "sl", "no-such", 1))

        pipeline.start()
        await asyncio.sleep(0.2)
        await pipeline.shutdown()
        assert pipeline._worker_task is None

    async def test_process_job_unknown_kind(self, pipeline):
        """_process_job with unknown kind silently skips."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        pipeline._jobs[(None, "sl", cid, 1)] = {
            "state": "queued",
            "kind": "unknown",
            "curriculum_id": cid,
            "day": 1,
            "language_code": "sl",
            "force": False,
            "lesson_id": None,
            "attempts": 0,
            "updated_at": 0,
            "detail": None,
            "error": None,
            "retryable": None,
        }
        pipeline.start()
        pipeline._queue.put_nowait((None, "sl", cid, 1))
        await asyncio.sleep(0.2)
        await pipeline.shutdown()

    async def test_worker_unexpected_exception_marks_failed(self, pipeline):
        """Worker catches Exception, marks job failed, and continues."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )

        async def crash(*args, **kwargs):
            raise RuntimeError("worker crash")

        pipeline._render = crash
        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "render", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "failed")
        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert "Unexpected pipeline error" in record["error"]
        assert record["retryable"] is True

    async def test_worker_exception_missing_record(self, pipeline):
        """Worker exception handler handles missing record gracefully."""
        store = sl_store(pipeline)
        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )

        async def crash_and_delete(key):
            pipeline._jobs.pop(key, None)
            raise RuntimeError("boom")

        pipeline._process_job = crash_and_delete
        pipeline.start()
        pipeline._queue.put_nowait((None, "sl", cid, 1))
        await asyncio.sleep(0.2)
        await pipeline.shutdown()


class TestPrewarm:
    async def test_generate_with_srs_db_prewarms(self, pipeline, fake_generator):
        """_generate pre-warms lesson analysis when srs_db is configured."""
        store = sl_store(pipeline)
        from app.srs.database import SRSDatabase

        srs_db = SRSDatabase(":memory:")
        pipeline._srs_dbs["sl"] = srs_db

        cid = "cur-1"
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "ready")
        srs_db.close()


class TestWorkerSurvival:
    async def test_unexpected_exception_does_not_kill_worker(self, pipeline):
        """An unexpected exception in the worker marks the job failed and continues."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
                CurriculumDay(day=2, title="D2", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 1, "ready")

        pipeline.enqueue("sl", cid, 2, "generate", user_id=None)
        await wait_for_job(pipeline, "sl", cid, 2, "ready")
        record2 = pipeline._jobs.get((None, "sl", cid, 2))
        assert record2["state"] == "ready"

    async def test_shutdown_cancels_cleanly(self, pipeline):
        """shutdown() cancels the worker without error."""
        pipeline.start()
        await pipeline.shutdown()
        assert pipeline._worker_task is None
        await pipeline.shutdown()
        assert pipeline._worker_task is None


class TestReconcileManualMode:
    async def test_manual_mode_skips_generate_for_lessonless_day(self, pipeline):
        """reconcile in manual mode does NOT enqueue generate for a day without a lesson."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
                CurriculumDay(day=2, title="D2", focus="f", collocations=["c"], learning_objective="lo"),
            ],
            metadata={"generation_mode": "manual"},
        )
        store.save_curriculum(cid, curriculum)

        pipeline.reconcile("sl", cid, user_id=None)

        # No generate jobs enqueued for either day
        assert (None, "sl", cid, 1) not in pipeline._jobs
        assert (None, "sl", cid, 2) not in pipeline._jobs

    async def test_manual_mode_still_renders_lesson_without_audio(self, pipeline):
        """reconcile in manual mode still enqueues render for a lesson missing audio."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
            metadata={"generation_mode": "manual"},
        )
        store.save_curriculum(cid, curriculum)
        lesson = Lesson(
            title="No Audio",
            language_code="sl",
            sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])],
        )
        store.save_lesson("lesson-1", cid, 1, lesson)

        pipeline.reconcile("sl", cid, user_id=None)

        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert record is not None
        assert record["kind"] == "render"

    async def test_absent_key_enqueues_generate(self, pipeline):
        """reconcile with no generation_mode key enqueues generate (default = auto)."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
        )
        store.save_curriculum(cid, curriculum)

        pipeline.reconcile("sl", cid, user_id=None)

        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert record is not None
        assert record["kind"] == "generate"

    async def test_auto_mode_enqueues_generate(self, pipeline):
        """reconcile with explicit 'auto' mode enqueues generate (same as default)."""
        store = sl_store(pipeline)
        cid = "cur-1"
        curriculum = Curriculum(
            id=cid,
            topic="test",
            language_code="sl",
            cefr_level="A2",
            days=[
                CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo"),
            ],
            metadata={"generation_mode": "auto"},
        )
        store.save_curriculum(cid, curriculum)

        pipeline.reconcile("sl", cid, user_id=None)

        record = pipeline._jobs.get((None, "sl", cid, 1))
        assert record is not None
        assert record["kind"] == "generate"


class _UposLemmatizer:
    """Test lemmatizer that returns canned TokenAnalysis with upos tags."""

    def __init__(self, analyses: dict[str, list]) -> None:
        self._analyses = analyses
        self._cache_version = "test-v1"

    def lemmatize(self, word: str, language_code: str) -> str:
        return word.lower()

    def analyze(self, word: str, language_code: str) -> tuple[str, str, str]:
        return word.lower(), "", ""

    def analyze_sentence(self, sentence: str, language_code: str) -> list:
        from app.srs.lemmatizer import TokenAnalysis

        if sentence in self._analyses:
            return self._analyses[sentence]
        return [TokenAnalysis(surface=t, lemma=t.lower(), upos="") for t in sentence.split()]


class TestPipelineTaggedBeforeSaved:
    """tunatale-bxhl: the pipeline must tag chunks BEFORE storage receives them.

    Drives LessonPipeline._generate directly (not the HTTP endpoint) with a
    capturing ContentStore that deep-copies at save time.  The captured snapshot
    must already carry upos tags — proving the annotation landed on the lesson
    object *before* it was persisted, not after on a detached in-memory copy.
    """

    async def test_pipeline_tags_chunks_before_save(self, tmp_path):
        import copy as _copy

        from app.generation.section_builder import build_key_phrases_section
        from app.llm.activity import ActivityLog
        from app.srs.database import SRSDatabase
        from app.srs.lemmatizer import TokenAnalysis

        captured: list[Lesson] = []

        class _CapturingStore(ContentStore):
            def save_lesson(self, lesson_id, curriculum_id, day, lesson):  # type: ignore[override]
                captured.append(_copy.deepcopy(lesson))
                super().save_lesson(lesson_id, curriculum_id, day, lesson)

        class _PipelineStoryGenerator:
            async def generate(self, **kwargs):
                section = build_key_phrases_section(
                    [{"phrase": "sporet er kaldt", "translation": "the track is cold"}],
                    {"female-1": "nb-NO-PernilleNeural"},
                    "en-US-GuyNeural",
                    "no",
                )
                return Lesson(
                    title="Day 1",
                    language_code="no",
                    sections=[section],
                    key_phrases=[KeyPhraseInfo(phrase="sporet er kaldt", translation="the track is cold")],
                )

        class _FakeRenderer:
            async def render(self, lesson, full_path, section_paths=None, *, on_progress=None):
                # full_path may be None — a real render no longer encodes it
                # (tunatale-guzo.3), and the production path calls it that way.
                if full_path is not None:
                    full_path.parent.mkdir(parents=True, exist_ok=True)
                    full_path.write_bytes(b"audio")
                return []

        store = _CapturingStore(":memory:")
        cid = "c1"
        curriculum = Curriculum(
            id=cid,
            topic="t",
            language_code="no",
            cefr_level="A2",
            days=[
                CurriculumDay(
                    day=1,
                    title="Day 1",
                    focus="tracks",
                    learning_objective="describe a track",
                    story_guidance="a cold track",
                    collocations=["sporet er kaldt"],
                )
            ],
        )
        store.save_curriculum(cid, curriculum)

        from app.models.lesson import KeyPhraseInfo

        lemmatizer = _UposLemmatizer({"sporet er kaldt": [TokenAnalysis(surface="sporet", lemma="spor", upos="NOUN")]})
        srs_db = SRSDatabase(":memory:")

        pipeline = LessonPipeline(
            story_generator=_PipelineStoryGenerator(),
            renderer=_FakeRenderer(),
            audio_dir=tmp_path,
            content_stores={"no": store},
            languages={"no": get_language("no")},
            srs_dbs={"no": srs_db},
            activity_log=ActivityLog(maxlen=100),
            llm_client=FakeLLMClient(),
            lemmatizer=lemmatizer,
            model_version="test-v1",
        )

        pipeline.start()
        pipeline.enqueue("no", cid, 1, "generate", user_id=None)
        record = await wait_for_job(pipeline, "no", cid, 1, "ready")

        assert record["state"] == "ready"
        assert captured, "save_lesson was never called"
        stored = [p for sec in captured[0].sections for p in sec.phrases if p.source_word is not None]
        assert stored, "fixture produced no provenance-carrying chunks"
        sporet = [p for p in stored if p.source_word == "sporet"]
        assert sporet, f"no 'sporet' chunks in {[p.source_word for p in stored]}"
        assert all(p.upos == "NOUN" for p in sporet), (
            "the pipeline reached storage untagged — annotation ran after the save; "
            f"got {[(p.text, p.upos) for p in sporet]}"
        )


class TestPipelineRenderProgress:
    """tunatale-hbnd: a Cebuano render is minutes of throttled TTS, so the card
    shows a percentage instead of "Rendering audio".

    The renderer is injected (never patched), reports a couple of counts and then
    blocks on an Event, so the assertions read the status mid-render rather than
    racing it.
    """

    @staticmethod
    def _seed(pipeline, cid: str) -> None:
        store = sl_store(pipeline)
        store.save_curriculum(
            cid,
            Curriculum(
                id=cid,
                topic="t",
                language_code="sl",
                cefr_level="A2",
                days=[CurriculumDay(day=1, title="D1", focus="f", collocations=["c"], learning_objective="lo")],
            ),
        )
        store.save_lesson(
            "lid",
            cid,
            1,
            Lesson(
                title="Day One",
                language_code="sl",
                sections=[Section(section_type=SectionType.KEY_PHRASES, phrases=[])],
            ),
        )

    def _rendering_pipeline(self, pipeline, *, render):
        class _ProgressRenderer:
            async def render(self, lesson, full_path, section_paths=None, *, on_progress=None):
                on_progress(171, 171)
                on_progress(3, 171)
                on_progress(116, 171)
                render["started"].set()
                await render["release"].wait()
                # full_path may be None — a real render no longer encodes it
                # (tunatale-guzo.3), and the production path calls it that way.
                if full_path is not None:
                    full_path.parent.mkdir(parents=True, exist_ok=True)
                    full_path.write_bytes(b"audio")
                return []

        render["renderer"] = _ProgressRenderer()
        pipeline._renderer = render["renderer"]

    async def test_status_reports_clip_counts_while_rendering_then_clears_them(self, pipeline):
        cid = "cur-progress"
        self._seed(pipeline, cid)
        render = {"started": asyncio.Event(), "release": asyncio.Event()}
        self._rendering_pipeline(pipeline, render=render)

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "render", user_id=None)
        await asyncio.wait_for(render["started"].wait(), 5.0)

        day = pipeline.status_for("sl", cid, user_id=None)["days"][0]
        assert day["state"] == "rendering"
        assert (day["clips_done"], day["clips_total"]) == (116, 171)
        # Seconds since the render began, so no rate yet — and None is the
        # honest reading, not a missing one.
        assert day["eta_seconds"] is None

        render["release"].set()
        await wait_for_job(pipeline, "sl", cid, 1, "ready")

        day = pipeline.status_for("sl", cid, user_id=None)["days"][0]
        assert day["state"] == "ready"
        assert (day["clips_done"], day["clips_total"], day["eta_seconds"]) == (None, None, None)

    async def test_counts_are_cleared_when_the_render_fails(self, pipeline):
        """A failed render must not leave a progress bar frozen at 116/171."""
        cid = "cur-failed"
        self._seed(pipeline, cid)
        started = asyncio.Event()
        release = asyncio.Event()

        class _FailingRenderer:
            async def render(self, lesson, full_path, section_paths=None, *, on_progress=None):
                on_progress(4, 171)
                started.set()
                await release.wait()
                msg = "TTS engine offline"
                raise RuntimeError(msg)

        pipeline._renderer = _FailingRenderer()

        pipeline.start()
        pipeline.enqueue("sl", cid, 1, "render", user_id=None)
        await asyncio.wait_for(started.wait(), 5.0)

        day = pipeline.status_for("sl", cid, user_id=None)["days"][0]
        assert (day["clips_done"], day["clips_total"]) == (4, 171)

        release.set()
        await wait_for_job(pipeline, "sl", cid, 1, "failed")

        day = pipeline.status_for("sl", cid, user_id=None)["days"][0]
        assert day["state"] == "failed"
        assert (day["clips_done"], day["clips_total"], day["eta_seconds"]) == (None, None, None)

    async def test_a_day_with_no_render_reports_no_counts(self, pipeline):
        """The three fields are None for every non-rendering state."""
        cid = "cur-plain"
        self._seed(pipeline, cid)
        pipeline.enqueue("sl", cid, 1, "render", user_id=None)
        day = pipeline.status_for("sl", cid, user_id=None)["days"][0]
        assert day["state"] == "queued"
        assert (day["clips_done"], day["clips_total"], day["eta_seconds"]) == (None, None, None)


# ── Per-user scope (tunatale-98zf.3) ─────────────────────────────────────────


class TestPerUserScope:
    """A job carries WHOSE stores it uses; another account's work never touches the owner's.

    File-backed stores throughout: the owner-side oracle is that the owner's
    database FILE is byte-identical after a learner's generation, which an
    in-memory store cannot show.
    """

    @pytest.fixture
    def world(self, fake_generator, fake_renderer, fake_llm, activity_log, sleep_recorder, tmp_path):
        from app.srs.database import SRSDatabase
        from app.storage.user_dbs import UserDatabases

        owner_path = tmp_path / "tunatale_no.db"
        owner_store = ContentStore(str(owner_path))
        owner_srs = SRSDatabase(str(owner_path))
        learner_path = tmp_path / "users" / "2" / "tunatale_no.db"
        SRSDatabase(str(learner_path))  # a learner HAS a language exactly when its file exists
        user_dbs = UserDatabases(tmp_path / "users", ["no"])
        pipeline = LessonPipeline(
            story_generator=fake_generator,
            renderer=fake_renderer,
            audio_dir=tmp_path / "audio",
            content_stores={"no": owner_store},
            languages={"no": get_language("no")},
            srs_dbs={"no": owner_srs},
            activity_log=activity_log,
            llm_client=fake_llm,
            sleep=sleep_recorder,
            user_dbs=user_dbs,
        )
        learner_srs, learner_store = user_dbs.get(2, "no")
        return pipeline, owner_path, owner_store, owner_srs, learner_store, learner_srs

    @staticmethod
    def _curriculum() -> Curriculum:
        return Curriculum(
            id="cur-1",
            topic="t",
            language_code="no",
            cefr_level="A2",
            days=[CurriculumDay(day=1, title="Day 1", focus="f", collocations=["hei"], learning_objective="lo")],
        )

    async def _wait(self, pipeline, key, state="ready"):
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            record = pipeline._jobs.get(key)
            if record and record["state"] == state:
                return record
            await asyncio.sleep(0.01)
        pytest.fail(f"{key} never reached {state}: {pipeline._jobs.get(key)}")

    async def test_a_learners_lesson_lands_in_their_file_and_the_owners_is_untouched(self, world, fake_generator):
        pipeline, owner_path, owner_store, _, learner_store, learner_srs = world
        learner_store.save_curriculum("cur-1", self._curriculum())
        owner_before = owner_path.read_bytes()

        pipeline.start()
        pipeline.enqueue("no", "cur-1", 1, "generate", user_id=2)
        record = await self._wait(pipeline, (2, "no", "cur-1", 1))
        await pipeline.shutdown()

        assert learner_store.get_latest_lesson_by_day("cur-1", 1)[0] == record["lesson_id"]
        assert learner_store.list_audio_files_for_lesson(record["lesson_id"])
        assert fake_generator.calls[0]["srs_db"] is learner_srs
        assert fake_generator.calls[0]["content_store"] is learner_store
        assert owner_store.get_latest_lesson_by_day("cur-1", 1) is None
        assert owner_path.read_bytes() == owner_before

    async def test_the_same_curriculum_id_is_two_jobs_for_two_accounts(self, world):
        pipeline, _, owner_store, _, learner_store, _ = world
        owner_store.save_curriculum("cur-1", self._curriculum())
        learner_store.save_curriculum("cur-1", self._curriculum())

        pipeline.start()
        pipeline.enqueue("no", "cur-1", 1, "generate", user_id=None)
        pipeline.enqueue("no", "cur-1", 1, "generate", user_id=2)
        owner_rec = await self._wait(pipeline, (None, "no", "cur-1", 1))
        learner_rec = await self._wait(pipeline, (2, "no", "cur-1", 1))
        await pipeline.shutdown()

        assert owner_store.get_latest_lesson_by_day("cur-1", 1)[0] == owner_rec["lesson_id"]
        assert learner_store.get_latest_lesson_by_day("cur-1", 1)[0] == learner_rec["lesson_id"]
        assert pipeline.status_for("no", "cur-1", user_id=2)["days"][0]["lesson_id"] == learner_rec["lesson_id"]

    async def test_the_story_generator_is_told_whose_deck_it_reads(self, world, fake_generator):
        """The owner's deck reviews what the owner already knows; a learner's is taught it (pattern_gate)."""
        pipeline, _, owner_store, _, learner_store, _ = world
        owner_store.save_curriculum("cur-1", self._curriculum())
        learner_store.save_curriculum("cur-1", self._curriculum())

        pipeline.start()
        pipeline.enqueue("no", "cur-1", 1, "generate", user_id=None)
        pipeline.enqueue("no", "cur-1", 1, "generate", user_id=2)
        await self._wait(pipeline, (None, "no", "cur-1", 1))
        await self._wait(pipeline, (2, "no", "cur-1", 1))
        await pipeline.shutdown()

        owner_of = {id(call["content_store"]): call["owner"] for call in fake_generator.calls}
        assert owner_of == {id(owner_store): True, id(learner_store): False}

    async def test_reconcile_and_status_read_the_learners_store(self, world):
        pipeline, _, _, _, learner_store, _ = world
        learner_store.save_curriculum("cur-1", self._curriculum())

        pipeline.reconcile("no", "cur-1", user_id=2)

        assert pipeline._jobs[(2, "no", "cur-1", 1)]["kind"] == "generate"
        assert (None, "no", "cur-1", 1) not in pipeline._jobs
        assert pipeline.status_for("no", "cur-1", user_id=None) == {"active": False, "days": []}

    async def test_an_account_with_no_deck_is_refused_not_served_the_owners(self, world):
        pipeline, _, owner_store, _, _, _ = world
        owner_store.save_curriculum("cur-1", self._curriculum())

        for call in (
            lambda: pipeline.reconcile("no", "cur-1", user_id=3),
            lambda: pipeline.retry("no", "cur-1", 1, user_id=3),
            lambda: pipeline.regenerate("no", "cur-1", 1, user_id=3),
        ):
            with pytest.raises(KeyError):
                call()
        assert pipeline.status_for("no", "cur-1", user_id=3) == {"active": False, "days": []}
        assert pipeline._jobs == {}

    def test_a_pipeline_without_user_dbs_serves_no_account(self, pipeline):
        sl_store(pipeline).save_curriculum("cur-1", self._curriculum())
        assert pipeline.status_for("sl", "cur-1", user_id=2) == {"active": False, "days": []}

    def test_the_scope_is_a_required_keyword(self, pipeline):
        with pytest.raises(TypeError):
            pipeline.enqueue("sl", "cur-1", 1, "generate")


class TestPipelineUserId:
    """``pipeline_user_id``: which stores a request's lesson work may use."""

    def test_the_owner_is_none(self):
        from types import SimpleNamespace

        from app.storage.user_dbs import pipeline_user_id

        assert pipeline_user_id(SimpleNamespace(is_owner=True, user_id=1)) is None

    def test_anyone_else_is_their_account(self):
        from types import SimpleNamespace

        from app.storage.user_dbs import pipeline_user_id

        assert pipeline_user_id(SimpleNamespace(is_owner=False, user_id=2)) == 2

    def test_no_owner_flag_and_no_account_fails_closed(self):
        from types import SimpleNamespace

        from app.storage.user_dbs import pipeline_user_id

        with pytest.raises(RuntimeError):
            pipeline_user_id(SimpleNamespace())
