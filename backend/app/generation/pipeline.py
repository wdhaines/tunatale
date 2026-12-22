"""Greedy background pipeline — story generation + audio render."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable

from app.audio.render_service import render_lesson_audio
from app.generation.course_level import day_level
from app.generation.grammar_lesson import build_grammar_lesson, find_pattern, plan_grammar_lesson
from app.generation.publishing import CurriculumDayTarget, publish_lesson
from app.generation.render_progress import RenderProgress
from app.generation.story import StoryGenerationError
from app.llm.activity import ActivityLog
from app.llm.client import LLMError
from app.storage.store import ContentStore

logger = logging.getLogger(__name__)


# (user_id, language_code, curriculum_id, day); user_id None = the owner.
JobKey = tuple[int | None, str, str, int]


class LessonPipeline:
    """Single-worker background queue that generates stories and renders audio.

    Idempotent enqueue (no-ops if a job for the same key is already active).
    Failure-stickiness: reconcile() skips previously-failed jobs.

    WHOSE stores a job reads and writes is its ``user_id``: ``None`` is the
    owner's flat per-language stores (``content_stores`` / ``srs_dbs``), any
    other id that account's own files through ``user_dbs``
    (``app.storage.user_dbs``). It is part of every job key and a REQUIRED
    keyword on every public method, so a caller that forgets it is a
    ``TypeError`` rather than a lesson generated into the owner's store
    (tunatale-98zf.3). One worker still serves every account: generation shares
    one Groq budget and rendering one TTS throttle, so a second worker would
    only contend for them.
    """

    def __init__(
        self,
        story_generator,
        renderer,
        audio_dir,
        content_stores: dict[str, ContentStore],
        languages: dict[str, object],
        srs_dbs: dict[str, object],
        activity_log: ActivityLog,
        llm_client,
        *,
        sleep: Callable[[float], object] | None = None,
        max_attempts: int = 4,
        max_wait_s: float = 90.0,
        lemmatizer: object | None = None,
        model_version: str | None = None,
        user_dbs=None,
    ) -> None:
        self._story_generator = story_generator
        self._renderer = renderer
        self._audio_dir = audio_dir
        self._content_stores = content_stores
        self._languages = languages
        self._srs_dbs = srs_dbs
        self._user_dbs = user_dbs
        self._activity_log = activity_log
        self._llm_client = llm_client
        self._sleep = sleep or asyncio.sleep
        self._max_attempts = max_attempts
        self._max_wait_s = max_wait_s
        self._lemmatizer = lemmatizer
        self._model_version = model_version

        self._queue: asyncio.Queue[JobKey] = asyncio.Queue()
        self._jobs: dict[JobKey, dict] = {}
        # job key -> the rate projection for a render in flight. Separate from
        # the record because it is state, not status: status_for reads it to
        # answer "how long left", and the entry goes when the day leaves
        # `rendering` (tunatale-hbnd).
        self._render_progress: dict[JobKey, RenderProgress] = {}
        self._worker_task: asyncio.Task | None = None

    # ── Public API ─────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._worker_task is not None:
            return
        self._worker_task = asyncio.create_task(self._worker_loop())

    async def shutdown(self) -> None:
        if self._worker_task is None:
            return
        self._worker_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._worker_task
        self._worker_task = None

    def enqueue(
        self,
        language_code: str,
        curriculum_id: str,
        day: int,
        kind: str,
        force: bool = False,
        strategy: str = "WIDER",
        *,
        user_id: int | None,
    ) -> None:
        key = (user_id, language_code, curriculum_id, day)
        existing = self._jobs.get(key)
        if existing and existing["state"] not in ("failed", "ready"):
            return
        if existing and existing["state"] == "ready" and not force:
            return
        record = {
            "curriculum_id": curriculum_id,
            "day": day,
            "language_code": language_code,
            "user_id": user_id,
            "kind": kind,
            "force": force,
            "strategy": strategy,
            "state": "queued",
            "detail": None,
            "error": None,
            "retryable": None,
            "attempts": 0,
            "lesson_id": None,
            "updated_at": time.time(),
        }
        self._jobs[key] = record
        self._activity_log.record_pipeline(curriculum_id, day, "queued", f"{kind} queued for day {day}")
        self._queue.put_nowait(key)

    def _stores(self, user_id: int | None, language_code: str) -> tuple[ContentStore | None, object | None]:
        """(content store, srs db) for ``user_id``'s deck in ``language_code``; (None, None) if it has none."""
        if user_id is None:
            return self._content_stores.get(language_code), self._srs_dbs.get(language_code)
        opened = None if self._user_dbs is None else self._user_dbs.get(user_id, language_code)
        if opened is None:
            return None, None
        srs_db, store = opened
        return store, srs_db

    def _store_or_raise(self, user_id: int | None, language_code: str) -> ContentStore:
        store, _ = self._stores(user_id, language_code)
        if store is None:
            raise KeyError(f"this account has no deck for {language_code!r}")
        return store

    def reconcile(self, language_code: str, curriculum_id: str, *, user_id: int | None) -> None:
        store = self._store_or_raise(user_id, language_code)
        curriculum = store.get_curriculum(curriculum_id)
        if curriculum is None:
            return
        manual = curriculum.metadata.get("generation_mode", "auto") == "manual"
        # One query for every day's latest lesson and whether it has audio: this
        # runs on every status poll (tunatale-xnv9.5).
        latest = store.get_latest_lessons_by_day(curriculum_id)
        for curriculum_day in sorted(curriculum.days, key=lambda d: d.day):
            day = curriculum_day.day
            key = (user_id, language_code, curriculum_id, day)
            existing = self._jobs.get(key)
            # Failure stickiness: do NOT re-enqueue failed jobs.
            if existing and existing["state"] == "failed":
                continue
            lesson = latest.get(day)
            if lesson is None:
                # Manual mode keeps the MODEL from being called unasked. A
                # grammar day was asked for and calls no model, and its job
                # lives in memory: a restart before it ran must not strand it.
                if not manual or curriculum_day.kind == "grammar":
                    self.enqueue(language_code, curriculum_id, day, "generate", user_id=user_id)
            elif not lesson[1]:
                self.enqueue(language_code, curriculum_id, day, "render", user_id=user_id)

    def status_for(self, language_code: str, curriculum_id: str, *, user_id: int | None) -> dict:
        store, _ = self._stores(user_id, language_code)
        curriculum = store.get_curriculum(curriculum_id) if store else None
        days_list: list[dict] = []
        active = False
        if curriculum:
            # Rows are skipped for days with no work, so position can't be the row
            # index — it has to come from the curriculum's own day ordering.
            positions = curriculum.day_positions()
            # Two queries for the whole walk, not two per day (tunatale-xnv9.5).
            latest = store.get_latest_lessons_by_day(curriculum_id)
            record_ids = [
                r["lesson_id"]
                for d in curriculum.days
                if (r := self._jobs.get((user_id, language_code, curriculum_id, d.day))) and r.get("lesson_id")
            ]
            with_audio = store.lesson_ids_with_audio(record_ids)
            for curriculum_day in sorted(curriculum.days, key=lambda d: d.day):
                day = curriculum_day.day
                key = (user_id, language_code, curriculum_id, day)
                record = self._jobs.get(key)
                if record:
                    if record["state"] in ("queued", "generating", "rendering"):
                        active = True
                    lesson_id = record.get("lesson_id")
                    has_audio = lesson_id in with_audio
                    days_list.append(
                        {
                            "day": day,
                            "position": positions[day],
                            "state": record["state"],
                            "lesson_id": lesson_id,
                            "has_audio": has_audio,
                            "error": record.get("error"),
                            "retryable": record.get("retryable"),
                            "detail": record.get("detail"),
                            **self._render_counters(key, record),
                        }
                    )
                else:
                    lesson = latest.get(day)
                    if lesson:
                        lesson_id, has_audio = lesson
                        days_list.append(
                            {
                                "day": day,
                                "position": positions[day],
                                "state": "ready",
                                "lesson_id": lesson_id,
                                "has_audio": has_audio,
                                "error": None,
                                "retryable": None,
                                "detail": None,
                                # Nothing is being rendered, so there is no
                                # percentage to report — not a zero one.
                                "clips_done": None,
                                "clips_total": None,
                                "eta_seconds": None,
                            }
                        )
        return {"active": active, "days": days_list}

    def _render_counters(self, key: JobKey, record: dict) -> dict:
        """The three render-progress fields for one day, as ``status_for`` reports them.

        All three are ``None`` unless the day is ``rendering``: a queued day has
        no plan yet and a finished one has nothing left to wait for, so a
        percentage there would be a lie rather than a zero. The ETA is recomputed
        at status time — the render is a multi-minute coroutine, so anything a
        caller cached on its last poll is stale by the time it is read
        (tunatale-hbnd).
        """
        if record["state"] != "rendering":
            return {"clips_done": None, "clips_total": None, "eta_seconds": None}
        progress = self._render_progress.get(key)
        return {
            "clips_done": record.get("clips_done"),
            "clips_total": record.get("clips_total"),
            "eta_seconds": progress.eta_seconds(time.time()) if progress is not None else None,
        }

    def retry(self, language_code: str, curriculum_id: str, day: int, *, user_id: int | None) -> str:
        store = self._store_or_raise(user_id, language_code)
        curriculum = store.get_curriculum(curriculum_id)
        if curriculum is None or day not in {d.day for d in curriculum.days}:
            raise KeyError(f"Day {day} not found in curriculum {curriculum_id}")
        key = (user_id, language_code, curriculum_id, day)
        record = self._jobs.get(key)
        if record and record["state"] in ("queued", "generating", "rendering"):
            raise RuntimeError(f"Day {day} is currently active ({record['state']})")
        lesson_result = store.get_latest_lesson_by_day(curriculum_id, day)
        if lesson_result:
            lesson_id, lesson = lesson_result
            audio_rows = store.list_audio_files_for_lesson(lesson_id)
            if audio_rows:
                if key in self._jobs:
                    del self._jobs[key]
                return "ready"
            # Lesson exists, only audio is missing — a render is enough.
            # Re-generating here would burn LLM quota for no reason.
            self.enqueue(language_code, curriculum_id, day, "render", user_id=user_id)
            return "queued"
        self.enqueue(language_code, curriculum_id, day, "generate", user_id=user_id)
        return "queued"

    def regenerate(
        self, language_code: str, curriculum_id: str, day: int, strategy: str = "WIDER", *, user_id: int | None
    ) -> str:
        store = self._store_or_raise(user_id, language_code)
        curriculum = store.get_curriculum(curriculum_id)
        if curriculum is None or day not in {d.day for d in curriculum.days}:
            raise KeyError(f"Day {day} not found in curriculum {curriculum_id}")
        key = (user_id, language_code, curriculum_id, day)
        record = self._jobs.get(key)
        if record and record["state"] in ("queued", "generating", "rendering"):
            raise RuntimeError(f"Day {day} is currently active ({record['state']})")
        self.enqueue(language_code, curriculum_id, day, "generate", force=True, strategy=strategy, user_id=user_id)
        return "queued"

    # ── Internal worker ────────────────────────────────────────────────────

    async def _worker_loop(self) -> None:
        """Consume jobs one at a time."""
        while True:
            try:
                key = await self._queue.get()
            except asyncio.CancelledError:
                break
            try:
                await self._process_job(key)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Pipeline worker: unexpected error processing %s", key)
                record = self._jobs.get(key)
                if record:
                    record["state"] = "failed"
                    record["error"] = "Unexpected pipeline error"
                    record["retryable"] = True
                    record["updated_at"] = time.time()
                    self._activity_log.record_pipeline(
                        record["curriculum_id"], record["day"], "failed", record["error"]
                    )
            finally:
                self._queue.task_done()

    async def _process_job(self, key: JobKey) -> None:
        user_id, language_code, curriculum_id, day = key
        record = self._jobs.get(key)
        if record is None:
            return

        kind = record["kind"]
        store, srs_db = self._stores(user_id, language_code)

        if kind == "generate":
            await self._generate(record, store, srs_db, key)
        elif kind == "render":
            await self._render(record, store, key)

    async def _generate(self, record: dict, store: ContentStore, srs_db, key: JobKey) -> None:
        user_id, language_code, curriculum_id, day = key
        curriculum = store.get_curriculum(curriculum_id)
        if curriculum is None:
            record["state"] = "failed"
            record["error"] = "Curriculum not found"
            record["retryable"] = False
            record["updated_at"] = time.time()
            self._activity_log.record_pipeline(curriculum_id, day, "failed", "Curriculum not found")
            return

        curriculum_days = [d for d in curriculum.days if d.day == day]
        if not curriculum_days:
            record["state"] = "failed"
            record["error"] = f"Day {day} not found in curriculum"
            record["retryable"] = False
            record["updated_at"] = time.time()
            self._activity_log.record_pipeline(curriculum_id, day, "failed", f"Day {day} not found")
            return

        curriculum_day = curriculum_days[0]
        language = self._languages[language_code]

        # Every route to a day's lesson ends here: the first generate, a retry,
        # a regenerate. So this is the one place a grammar day has to turn off
        # the road to the story generator, or regenerating a drill would write
        # a story over it.
        if curriculum_day.kind == "grammar":
            await self._generate_grammar(record, store, srs_db, key, curriculum_day, language)
            return

        record["state"] = "generating"
        record["updated_at"] = time.time()
        self._activity_log.record_pipeline(curriculum_id, day, "generating", "Generating story")

        from app.models.strategy import ContentStrategy

        attempt = 0
        while attempt < self._max_attempts:  # pragma: no cover — loop body always returns
            attempt += 1
            record["attempts"] = attempt
            t0 = time.time()
            try:
                lesson = await self._story_generator.generate(
                    curriculum_day=curriculum_day,
                    language=language,
                    strategy=ContentStrategy[record["strategy"]],
                    cefr_level=day_level(curriculum, curriculum_day, store=store, srs_db=srs_db).level,
                    srs_db=srs_db,
                    review_pressure=curriculum.review_pressure(),
                    content_store=store,
                    curriculum_id=curriculum_id,
                    owner=user_id is None,
                )
            except (StoryGenerationError, LLMError) as e:
                # LLMError: opt-in fallback means complete() now raises a bare 429/HTTP
                # error instead of degrading to Ollama junk-JSON (a StoryGenerationError).
                # Both funnel here so the rate-limit backoff below runs for a real 429
                # rather than escaping to the worker's generic 'Unexpected pipeline error'.
                msg = str(e)
                is_rate_limit = (
                    (self._llm_client.last_429 is not None and self._llm_client.last_429.get("at", 0) >= t0)
                    or "rate-limited" in msg
                    or "Ollama" in msg
                )
                if is_rate_limit and attempt < self._max_attempts:
                    retry_after_s = (
                        self._llm_client.last_429.get("retry_after_s", 0) if self._llm_client.last_429 else 0
                    )
                    tokens_reset_remaining = 0.0
                    if self._llm_client.last_rate_limits:
                        captured = self._llm_client.last_rate_limits.get("captured_at")
                        reset_s = self._llm_client.last_rate_limits.get("tokens_reset_s")
                        if captured is not None and reset_s is not None:
                            tokens_reset_remaining = max(0.0, captured + reset_s - time.time())
                    wait = min(max(retry_after_s, tokens_reset_remaining, 15.0), self._max_wait_s)
                    record["detail"] = (
                        f"waiting {wait:.0f}s for rate-limit window (attempt {attempt}/{self._max_attempts})"
                    )
                    record["updated_at"] = time.time()
                    self._activity_log.record_pipeline(curriculum_id, day, "generating", record["detail"])
                    await self._sleep(wait)
                    continue
                record["state"] = "failed"
                record["error"] = msg
                record["retryable"] = True
                record["updated_at"] = time.time()
                self._activity_log.record_pipeline(curriculum_id, day, "failed", msg)
                return

            # Tag BEFORE saving, write, prewarm and render scheduling all live in
            # publish_lesson; its module docstring explains why the ordering is
            # load-bearing.
            upos_kwargs: dict[str, object] = {}
            if self._lemmatizer is not None:
                upos_kwargs["lemmatizer"] = self._lemmatizer
                upos_kwargs["model_version"] = self._model_version
            lesson_id = await publish_lesson(
                lesson,
                target=CurriculumDayTarget(
                    store=store,
                    language_code=language_code,
                    curriculum_id=curriculum_id,
                    day=day,
                    pipeline=self,
                    user_id=user_id,
                ),
                srs_db=srs_db,
                lemmatizer_kwargs=upos_kwargs,
                replace=record["force"],
                llm=self._llm_client,
            )
            record["lesson_id"] = lesson_id

            # Transition to render step
            await self._render(record, store, key)
            return

    async def _generate_grammar(
        self, record: dict, store: ContentStore, srs_db, key: JobKey, curriculum_day, language
    ) -> None:
        """Build a grammar day's affix drill from the learner's cards and lessons, then render it.

        No model call, so nothing here can be rate-limited and nothing is
        retried: the same cards give the same answer. A day that cannot be
        built FAILS and says why. It is never handed to the story generator.
        """
        user_id, language_code, curriculum_id, day = key

        def fail(error: str) -> None:
            record["state"] = "failed"
            record["error"] = error
            record["retryable"] = False
            record["updated_at"] = time.time()
            self._activity_log.record_pipeline(curriculum_id, day, "failed", error)

        record["state"] = "generating"
        record["attempts"] = 1
        record["updated_at"] = time.time()
        self._activity_log.record_pipeline(curriculum_id, day, "generating", "Building the affix drill")

        if srs_db is None:
            fail("A grammar lesson is built from your cards, and this deck has none to read")
            return
        pattern = find_pattern(language_code, curriculum_day.pattern)
        if pattern is None:
            fail(f"Unknown affix pattern {curriculum_day.pattern!r} for {language_code}")
            return
        try:
            plan = plan_grammar_lesson(
                language_code,
                pattern,
                srs_db=srs_db,
                store=store,
                curriculum_id=curriculum_id,
                lemmatizer=self._lemmatizer,
            )
        except ValueError as e:
            fail(str(e))
            return

        # srs_db=None on purpose: the lemma, UPOS and prewarm steps publish_lesson
        # runs are for a story's text, and one of them may call the model.
        record["lesson_id"] = await publish_lesson(
            build_grammar_lesson(language, plan),
            target=CurriculumDayTarget(
                store=store,
                language_code=language_code,
                curriculum_id=curriculum_id,
                day=day,
                pipeline=self,
                user_id=user_id,
            ),
            srs_db=None,
            lemmatizer_kwargs={},
            replace=record["force"],
            llm=None,
        )
        await self._render(record, store, key)

    async def _render(self, record: dict, store: ContentStore, key: JobKey) -> None:
        _, _, curriculum_id, day = key
        lesson_id = record.get("lesson_id")
        if lesson_id is None:
            lesson_result = store.get_latest_lesson_by_day(curriculum_id, day)
            if lesson_result is None:
                record["state"] = "failed"
                record["error"] = "No lesson found for this day"
                record["retryable"] = True
                record["updated_at"] = time.time()
                self._activity_log.record_pipeline(curriculum_id, day, "failed", "No lesson found")
                return
            lesson_id, lesson = lesson_result
            record["lesson_id"] = lesson_id
        else:
            lesson = store.get_lesson(lesson_id)
            if lesson is None:
                record["state"] = "failed"
                record["error"] = f"Lesson {lesson_id} not found in store"
                record["retryable"] = True
                record["updated_at"] = time.time()
                self._activity_log.record_pipeline(curriculum_id, day, "failed", "Lesson not found")
                return

        record["state"] = "rendering"
        record["updated_at"] = time.time()
        self._activity_log.record_pipeline(curriculum_id, day, "rendering", "Rendering audio")

        # A Cebuano render is minutes of throttled TTS, and "Rendering audio" is
        # not a progress report (tunatale-hbnd). The renderer knows the whole
        # clip plan within milliseconds of the first request, so the counts
        # below go from nothing to a real percentage, and the rate projection
        # turns them into an ETA once there is enough of a sample.
        progress = RenderProgress(started_at=time.time())
        self._render_progress[key] = progress

        def on_progress(done: int, total: int) -> None:
            progress.update(done, total, time.time())
            record["clips_done"] = done
            record["clips_total"] = total

        try:
            result = await render_lesson_audio(
                store=store,
                renderer=self._renderer,
                audio_dir=self._audio_dir,
                lesson_id=lesson_id,
                lesson=lesson,
                on_progress=on_progress,
            )
        except Exception as e:
            record["state"] = "failed"
            record["error"] = str(e)
            record["retryable"] = True
            record["updated_at"] = time.time()
            self._clear_render_progress(key, record)
            self._activity_log.record_pipeline(curriculum_id, day, "failed", str(e))
            return

        record["state"] = "ready"
        record["detail"] = None
        record["error"] = None
        record["updated_at"] = time.time()
        self._clear_render_progress(key, record)
        self._activity_log.record_pipeline(
            curriculum_id, day, "ready", f"Audio rendered ({len(result.get('sections', []))} sections)"
        )

    def _clear_render_progress(self, key: JobKey, record: dict) -> None:
        """Drop the clip counts and the rate the moment the day leaves ``rendering``.

        Both exits of a render go through here, and the failed one matters most:
        a bar frozen at 116/171 on a day whose audio was never written is a
        claim about work that did not happen.
        """
        self._render_progress.pop(key, None)
        record["clips_done"] = None
        record["clips_total"] = None
