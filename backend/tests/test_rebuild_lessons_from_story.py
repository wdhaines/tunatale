"""Oracle for scripts/rebuild_lessons_from_story.py.

The script rebuilds a stored lesson from its own Story JSON so that a change to a
language's ``tts_voice_map`` reaches lessons that already exist — a blob pins a
resolved ``voice_id`` per phrase, so ``tunatale-rag.4``'s new ``male-2`` voice
(and ``female-2``'s, weeks earlier) would otherwise never be heard.

The claims under test are the ones that would fail SILENTLY:
  - a dry run plans and mutates NOTHING;
  - audio is rendered BEFORE the blob is persisted, so a dying run retries;
  - only the LATEST lesson per day is touched;
  - a lesson with no stored Story JSON is skipped, never reconstructed;
  - the rebuilt lesson is the one handed to the renderer, and every section it
    has is re-rendered;
  - the renderer is given the language's SSML locale, without which a
    Multilingual voice guesses the language of the line it is handed.

``reassemble_lesson_audio`` is stubbed throughout: it shells out to ffmpeg and
synthesizes audio, and none of the claims above are about either.
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest

from app.generation.story import build_lesson_from_story
from app.generation.story_pattern import add_day_drill
from app.languages import get_language, get_tts_locale
from app.models.curriculum import Curriculum, CurriculumDay
from app.models.language import Language
from app.models.lesson import Lesson, SectionType
from app.models.srs_item import Direction, DirectionState, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase
from app.storage.store import ContentStore

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import rebuild_lessons_from_story as rebuild_mod  # noqa: E402

_LANG = "no"


def _story() -> dict:
    """Two speakers per gender, so a collapsed voice map is visible in the blob."""
    return {
        "title": "Ordering Coffee",
        "key_phrases": [{"phrase": "god dag", "translation": "good day"}],
        "scenes": [
            {
                "label": "At the Café",
                "lines": [
                    {"speaker": "female-1", "text": "God dag!", "translation": "Good day!"},
                    {"speaker": "female-2", "text": "Takk skal du ha.", "translation": "Thank you."},
                    {"speaker": "male-1", "text": "En kaffe, takk.", "translation": "A coffee please."},
                    {"speaker": "male-2", "text": "Hvor mye koster det?", "translation": "How much is it?"},
                ],
            }
        ],
        # Every surface word, so the generator has no reason to warn about an
        # incomplete gloss map and the test output stays clean.
        "dialogue_glosses": [
            {"word": w, "translation": t}
            for w, t in (
                ("god", "good"),
                ("dag", "day"),
                ("takk", "thanks"),
                ("skal", "shall"),
                ("du", "you"),
                ("ha", "have"),
                ("en", "a"),
                ("kaffe", "coffee"),
                ("hvor", "how"),
                ("mye", "much"),
                ("koster", "costs"),
                ("det", "it"),
            )
        ],
        "morphology_focus": [],
    }


def _collapsed_language() -> Language:
    """The language as it was BEFORE the roles were un-collapsed.

    Seeding with this is what makes the test's stored lesson look like the real
    ones on disk: role-2 speaking in role-1's voice, baked into the blob.
    """
    current = get_language(_LANG)
    voices = dict(current.tts_voice_map)
    voices["female-2"] = voices["female-1"]
    voices["male-2"] = voices["male-1"]
    return Language(
        code=current.code,
        name=current.name,
        native_name=current.native_name,
        script=current.script,
        tts_locale=current.tts_locale,
        tts_voice_map=voices,
    )


def _seed(tmp_path: Path, *, story: dict | None = None, days: tuple[int, ...] = (1,)) -> ContentStore:
    """A real file DB, not ``:memory:`` — the script opens its own ContentStore,
    and sqlite ``:memory:`` is one database per connection, so the seed and the
    script would be looking at different worlds."""
    store = ContentStore(str(tmp_path / "content.sqlite"))
    store.save_curriculum(
        "cur-1",
        Curriculum(
            id="cur-1",
            topic="Coffee",
            language_code=_LANG,
            cefr_level="A1",
            days=[CurriculumDay(day=d, title="T", focus="f", collocations=[], learning_objective="o") for d in days],
        ),
    )
    for day in days:
        lesson = build_lesson_from_story(story if story is not None else _story(), language=_collapsed_language())
        store.save_lesson(f"lesson-day-{day}", "cur-1", day, lesson)
    return store


def _stub_renderer(monkeypatch, captured: dict | None = None):
    """Neutralise everything the script builds but this test does not exercise."""
    monkeypatch.setattr(rebuild_mod, "get_tts_service", lambda **kw: object())
    real_builder = rebuild_mod.build_lesson_renderer

    def factory(tts, codes, settings, **kwargs):
        # The REAL builder, so a claim about what the renderer is given is a
        # claim about the renderer this script builds; the script itself gets a
        # methodless stub, so reaching it would raise.
        if captured is not None:
            captured["renderer"] = real_builder(tts, codes, settings, **kwargs)
        return object()

    monkeypatch.setattr(rebuild_mod, "build_lesson_renderer", factory)


def _run(store: ContentStore, monkeypatch, capsys, *args: str, captured: dict | None = None) -> tuple[int, str]:
    _stub_renderer(monkeypatch, captured)
    monkeypatch.setattr(
        sys,
        "argv",
        ["rebuild_lessons_from_story", "--db", str(store._path), "--language", _LANG, *args],
    )
    rc = asyncio.run(rebuild_mod.main())
    return rc, capsys.readouterr().out


def _blobs(store: ContentStore) -> str:
    return json.dumps(
        {lid: store.get_lesson(lid).to_json() for (lid, _c, _d, _l) in store.list_lessons()},
        sort_keys=True,
    )


def _voices(store: ContentStore, lesson_id: str) -> dict[str, str]:
    """role -> voice_id, from the stored blob."""
    lesson = store.get_lesson(lesson_id)
    return {p.role: p.voice_id for s in lesson.sections for p in s.phrases if p.role}


class TestDryRunMutatesNothing:
    def test_it_plans_the_rebuild(self, tmp_path, monkeypatch, capsys):
        store = _seed(tmp_path)

        rc, out = _run(store, monkeypatch, capsys, "--dry-run")

        assert rc == 0
        assert "would rebuild" in out
        assert "would rebuild=1" in out

    def test_it_touches_no_blob(self, tmp_path, monkeypatch, capsys):
        store = _seed(tmp_path)
        before = _blobs(store)

        _run(store, monkeypatch, capsys, "--dry-run")

        assert _blobs(store) == before

    def test_it_never_renders(self, tmp_path, monkeypatch, capsys):
        """The renderer is a stub object with no methods; reaching it would raise."""
        store = _seed(tmp_path)

        def explode(**kw):
            raise AssertionError("a dry run must never render")

        monkeypatch.setattr(rebuild_mod, "reassemble_lesson_audio", explode)

        rc, _out = _run(store, monkeypatch, capsys, "--dry-run")

        assert rc == 0


class TestGo:
    @staticmethod
    def _record(monkeypatch, store: ContentStore, calls: list[dict]):
        async def fake(**kwargs):
            # Snapshot the STORED blob at render time — the ordering claim.
            calls.append({**kwargs, "stored_at_render": _blobs(store)})
            return {}

        monkeypatch.setattr(rebuild_mod, "reassemble_lesson_audio", fake)

    def test_the_blob_gets_the_current_voice_map(self, tmp_path, monkeypatch, capsys):
        store = _seed(tmp_path)
        assert _voices(store, "lesson-day-1")["male-2"] == get_language(_LANG).tts_voice_map["male-1"]
        self._record(monkeypatch, store, [])

        rc, out = _run(store, monkeypatch, capsys, "--go")

        assert rc == 0, out
        current = get_language(_LANG).tts_voice_map
        after = _voices(store, "lesson-day-1")
        assert after["male-2"] == current["male-2"]
        assert after["female-2"] == current["female-2"]

    def test_the_stored_lesson_keeps_the_takes_its_render_recorded(self, tmp_path, monkeypatch, capsys):
        """The render records where its card takes are into the STORED blob (render_service._store_takes,
        tunatale-5i1p.18). The rebuilt lesson persisted after it must carry the takes of the lesson that
        was rendered, or a card minted later misses its take (tunatale-hipm)."""
        from app.audio.render_cost import record_takes
        from app.config import settings

        monkeypatch.setattr(settings, "tts_cache_dir", tmp_path / "tts")
        store = _seed(tmp_path)
        rendered: list = []

        async def render_like_the_service(**kwargs):
            rendered.append(kwargs["lesson"])
            stored = store.get_lesson(kwargs["lesson_id"])
            record_takes(stored, cache_dir=settings.tts_cache_dir)
            store.update_lesson_data(kwargs["lesson_id"], stored)
            return {}

        monkeypatch.setattr(rebuild_mod, "reassemble_lesson_audio", render_like_the_service)

        rc, out = _run(store, monkeypatch, capsys, "--go")

        assert rc == 0, out
        want = Lesson.from_json(rendered[0].to_json())
        record_takes(want, cache_dir=settings.tts_cache_dir)
        takes = store.get_lesson("lesson-day-1").generation_metadata.get("takes")
        assert takes and takes == want.generation_metadata["takes"]

    def test_it_renders_before_it_persists(self, tmp_path, monkeypatch, capsys):
        """THE resumability invariant. If the blob were written first, a render
        that dies (the provider throttles) would leave a lesson claiming a voice
        its audio never speaks, and it would look current to every later run."""
        store = _seed(tmp_path)
        before = _blobs(store)
        calls: list[dict] = []
        self._record(monkeypatch, store, calls)

        _run(store, monkeypatch, capsys, "--go")

        assert calls[0]["stored_at_render"] == before
        assert _blobs(store) != before

    def test_the_renderer_is_handed_the_rebuilt_lesson(self, tmp_path, monkeypatch, capsys):
        """Not the stored one — the render speaks the Phrase objects it is given,
        so handing it the old lesson would produce the old voices while the blob
        claimed the new ones."""
        store = _seed(tmp_path)
        calls: list[dict] = []
        self._record(monkeypatch, store, calls)

        _run(store, monkeypatch, capsys, "--go")

        rendered = {p.role: p.voice_id for s in calls[0]["lesson"].sections for p in s.phrases if p.role}
        assert rendered["male-2"] == get_language(_LANG).tts_voice_map["male-2"]

    def test_every_section_of_the_lesson_is_re_rendered(self, tmp_path, monkeypatch, capsys):
        """A voice change lands in every section its speaker appears in, so a
        subset would leave one lesson half in each voice."""
        store = _seed(tmp_path)
        calls: list[dict] = []
        self._record(monkeypatch, store, calls)

        _run(store, monkeypatch, capsys, "--go")

        lesson = calls[0]["lesson"]
        assert set(calls[0]["section_types"]) == {s.section_type for s in lesson.sections}

    def test_the_renderer_gets_the_languages_ssml_locale(self, tmp_path, monkeypatch, capsys):
        """Without it a Multilingual voice is handed the line with no language
        declared and guesses — measured getting it wrong (tunatale-rag.4). This
        script puts such a voice into the lessons, so it must wire the seam."""
        store = _seed(tmp_path)
        captured: dict = {}
        self._record(monkeypatch, store, [])

        _run(store, monkeypatch, capsys, "--go", captured=captured)

        # English rides along: the lessons' English lines declare en-US too.
        assert captured["renderer"]._tts_locales == {_LANG: get_tts_locale(_LANG), "en": "en-US"}

    def test_a_second_run_reports_already_current(self, tmp_path, monkeypatch, capsys):
        """Idempotence, on the honest signal: the rebuilt blob is byte-identical.
        Usable only because the rebuild is deterministic — verified on the real
        corpus by building all nine lessons twice."""
        store = _seed(tmp_path)
        self._record(monkeypatch, store, [])
        _run(store, monkeypatch, capsys, "--go")

        rc, out = _run(store, monkeypatch, capsys, "--go")

        assert rc == 0
        assert "already current" in out
        assert "rebuilt=0  skipped=1" in out

    def test_a_lesson_the_server_rendered_is_already_current(self, tmp_path, monkeypatch, capsys):
        """A live lesson carries the takes its server render recorded; the rebuild has none until it
        renders. That record alone must not make it look out of date (tunatale-hipm)."""
        store = _seed(tmp_path)
        self._record(monkeypatch, store, [])
        _run(store, monkeypatch, capsys, "--go")
        lesson = store.get_lesson("lesson-day-1")
        lesson.generation_metadata["takes"] = {"natural_speed": [["God dag!", "v", "a/b.mp3"]]}
        store.update_lesson_data("lesson-day-1", lesson)

        rc, out = _run(store, monkeypatch, capsys, "--go")

        assert rc == 0
        assert "rebuilt=0  skipped=1" in out

    def test_bookkeeping_written_after_the_build_survives(self, tmp_path, monkeypatch, capsys):
        """What is written onto a lesson after its build (take-a-role's ``take_role_offset``,
        tunatale-h0q3.92) is not in the Story JSON; a rebuild keeps it, as a re-gloss does
        (story.py, rebuilt over stored), while every built field is replaced (tunatale-hipm)."""
        store = _seed(tmp_path)
        lesson = store.get_lesson("lesson-day-1")
        lesson.generation_metadata["take_role_offset"] = 3
        lesson.generation_metadata["review_used"] = ["stale"]
        store.update_lesson_data("lesson-day-1", lesson)
        self._record(monkeypatch, store, [])

        rc, out = _run(store, monkeypatch, capsys, "--go")

        assert rc == 0, out
        meta = store.get_lesson("lesson-day-1").generation_metadata
        assert meta["take_role_offset"] == 3
        assert meta["review_used"] != ["stale"]


class TestFailureIsResumable:
    def test_a_failed_render_leaves_the_blob_and_exits_1(self, tmp_path, monkeypatch, capsys):
        store = _seed(tmp_path)
        before = _blobs(store)

        async def boom(**kwargs):
            raise RuntimeError("throttled")

        monkeypatch.setattr(rebuild_mod, "reassemble_lesson_audio", boom)

        rc, out = _run(store, monkeypatch, capsys, "--go")

        assert rc == 1
        assert "FAILED: RuntimeError: throttled" in out
        assert "Re-run to retry" in out
        assert _blobs(store) == before


class TestSelection:
    def test_only_the_latest_lesson_per_day_is_rebuilt(self, tmp_path, monkeypatch, capsys):
        """The real corpus has two lessons on day 8. Walking every row would
        spend renders on a blob the UI has already superseded."""
        store = _seed(tmp_path)
        superseded = _blobs(store)
        newer = build_lesson_from_story(_story(), language=_collapsed_language())
        store.save_lesson("lesson-day-1-v2", "cur-1", 1, newer)
        calls: list[dict] = []
        TestGo._record(monkeypatch, store, calls)

        rc, out = _run(store, monkeypatch, capsys, "--go")

        assert rc == 0, out
        assert [c["lesson_id"] for c in calls] == ["lesson-day-1-v2"]
        assert store.get_lesson("lesson-day-1").to_json() == json.loads(superseded)["lesson-day-1"]

    def test_the_day_filter_restricts_the_run(self, tmp_path, monkeypatch, capsys):
        store = _seed(tmp_path, days=(1, 2))
        calls: list[dict] = []
        TestGo._record(monkeypatch, store, calls)

        rc, out = _run(store, monkeypatch, capsys, "--go", "--day", "2")

        assert rc == 0, out
        assert [c["lesson_id"] for c in calls] == ["lesson-day-2"]

    def test_a_lesson_of_another_language_is_left_alone(self, tmp_path, monkeypatch, capsys):
        store = _seed(tmp_path)
        lesson = store.get_lesson("lesson-day-1")
        lesson.language_code = "sl"
        store.update_lesson_data("lesson-day-1", lesson)
        before = _blobs(store)

        rc, out = _run(store, monkeypatch, capsys, "--go")

        assert rc == 0
        assert "rebuilt=0  skipped=0" in out
        assert _blobs(store) == before


class TestStorylessLessonIsSkipped:
    def test_it_is_skipped_and_never_reconstructed(self, tmp_path, monkeypatch, capsys):
        """lesson_io._reconstruct_story is lossy. Guessing the source of real
        content in order to overwrite that content is not a trade this script
        is allowed to make."""
        store = _seed(tmp_path)
        lesson = store.get_lesson("lesson-day-1")
        lesson.generation_metadata.pop("story")
        store.update_lesson_data("lesson-day-1", lesson)
        before = _blobs(store)

        rc, out = _run(store, monkeypatch, capsys, "--go")

        assert rc == 0
        assert "NO stored Story JSON" in out
        assert _blobs(store) == before


class TestRebuildAndDescribe:
    def test_rebuild_returns_none_without_a_story(self, tmp_path):
        store = _seed(tmp_path)
        lesson = store.get_lesson("lesson-day-1")
        lesson.generation_metadata.pop("story")

        assert rebuild_mod.rebuild(store, lesson, 1, "cur-1", get_language(_LANG), srs_db=None, owner=True) is None

    def test_rebuild_resolves_todays_voice_map(self, tmp_path):
        store = _seed(tmp_path)
        stored = store.get_lesson("lesson-day-1")

        fresh = rebuild_mod.rebuild(store, stored, 1, "cur-1", get_language(_LANG), srs_db=None, owner=True)

        roles = {p.role: p.voice_id for s in fresh.sections for p in s.phrases if p.role}
        assert roles["male-2"] == get_language(_LANG).tts_voice_map["male-2"]

    def test_rebuild_survives_a_missing_curriculum(self, tmp_path):
        """An orphaned lesson still rebuilds; the review request is simply
        unmeasurable, which is not the same as a failed generation."""
        store = _seed(tmp_path)
        stored = store.get_lesson("lesson-day-1")

        assert (
            rebuild_mod.rebuild(store, stored, 1, "no-such-curriculum", get_language(_LANG), srs_db=None, owner=True)
            is not None
        )

    def test_describe_counts_voice_and_text_changes(self, tmp_path):
        store = _seed(tmp_path)
        stored = store.get_lesson("lesson-day-1")
        fresh = rebuild_mod.rebuild(store, stored, 1, "cur-1", get_language(_LANG), srs_db=None, owner=True)

        summary = rebuild_mod.describe(stored, fresh)

        assert summary.endswith("0 text")
        assert summary.split(" voice")[0].isdigit()
        assert int(summary.split(" voice")[0]) > 0

    def test_describe_reports_a_structural_difference_instead_of_counting(self, tmp_path):
        """Zipping phrase lists of different lengths would raise; and a lesson
        whose shape moved is not a voice swap and wants human eyes."""
        store = _seed(tmp_path)
        stored = store.get_lesson("lesson-day-1")
        fresh = rebuild_mod.rebuild(store, stored, 1, "cur-1", get_language(_LANG), srs_db=None, owner=True)
        fresh.sections[0].phrases.pop()

        assert "STRUCTURE DIFFERS" in rebuild_mod.describe(stored, fresh)


class TestArgs:
    @pytest.mark.parametrize("args", [(), ("--dry-run", "--go")], ids=["neither", "both"])
    def test_exactly_one_mode_is_required(self, tmp_path, monkeypatch, capsys, args):
        store = _seed(tmp_path)

        with pytest.raises(SystemExit):
            _run(store, monkeypatch, capsys, *args)


# ── --voices-only (tunatale-ucpg) ────────────────────────────────────────

_GUY = "en-US-GuyNeural"


def _pre_ucpg_language() -> Language:
    """The language as the stored lessons were built: Guy narrating everything."""
    current = get_language(_LANG)
    return Language(
        code=current.code,
        name=current.name,
        native_name=current.native_name,
        script=current.script,
        tts_locale=current.tts_locale,
        tts_voice_map={**current.tts_voice_map, "narrator": _GUY},
    )


def _seed_drifted(tmp_path: Path) -> ContentStore:
    """A Guy-narrated lesson whose KEY_PHRASES text today's rules no longer produce.

    That is the real corpus: on 2026-09-29 the live day-11 rebuild changed 67
    key-phrase texts (170 -> 172 phrases) and none in the other six sections.
    The drift is simulated the way it really arrives: the drill's phrase COUNT
    changes (one stored buildup chunk more than today's builder emits), which
    an L2 respelling alone would not do — voices_only tolerates that one.
    """
    store = ContentStore(str(tmp_path / "content.sqlite"))
    store.save_curriculum(
        "cur-1",
        Curriculum(
            id="cur-1",
            topic="Coffee",
            language_code=_LANG,
            cefr_level="A1",
            days=[CurriculumDay(day=1, title="T", focus="f", collocations=[], learning_objective="o")],
        ),
    )
    lesson = build_lesson_from_story(_story(), language=_pre_ucpg_language())
    kp = next(s for s in lesson.sections if s.section_type.value == "key_phrases")
    l2 = next(p for p in kp.phrases if p.language_code == _LANG)
    kp.phrases.insert(kp.phrases.index(l2), replace(l2, text=l2.text + "?"))
    store.save_lesson("lesson-day-1", "cur-1", 1, lesson)
    return store


def _section(store: ContentStore, value: str):
    return next(s for s in store.get_lesson("lesson-day-1").sections if s.section_type.value == value)


class TestVoicesOnly:
    _record = staticmethod(TestGo._record)

    def test_a_drifted_section_keeps_its_stored_text(self, tmp_path, monkeypatch, capsys):
        """The whole point: a listening test must hear the SAME lesson in new voices."""
        store = _seed_drifted(tmp_path)
        before = [p.text for p in _section(store, "key_phrases").phrases]
        self._record(monkeypatch, store, [])

        rc, out = _run(store, monkeypatch, capsys, "--go", "--voices-only")

        assert rc == 0, out
        assert [p.text for p in _section(store, "key_phrases").phrases] == before

    def test_a_drifted_section_still_moves_its_narrator(self, tmp_path, monkeypatch, capsys):
        store = _seed_drifted(tmp_path)
        self._record(monkeypatch, store, [])

        _run(store, monkeypatch, capsys, "--go", "--voices-only")

        english = {p.voice_id for p in _section(store, "key_phrases").phrases if p.language_code == "en"}
        assert english == {"en-US-DavisMultilingualNeural"}

    def test_an_unchanged_section_takes_the_rebuilt_voices(self, tmp_path, monkeypatch, capsys):
        """Translations move to the speaker's English voice; the title stays the narrator's."""
        store = _seed_drifted(tmp_path)
        self._record(monkeypatch, store, [])

        _run(store, monkeypatch, capsys, "--go", "--voices-only")

        by_text = {p.text: p.voice_id for p in _section(store, "translated").phrases if p.language_code == "en"}
        en_cast = get_language(_LANG).tts_en_voice_map
        assert by_text["Thank you."] == en_cast["female-2"]
        assert by_text["A coffee please."] == en_cast["male-1"]
        assert by_text["At the Café"] == "en-US-DavisMultilingualNeural"

    def test_the_lesson_narrator_moves_so_the_title_does_too(self, tmp_path, monkeypatch, capsys):
        store = _seed_drifted(tmp_path)
        self._record(monkeypatch, store, [])

        _run(store, monkeypatch, capsys, "--go", "--voices-only")

        assert store.get_lesson("lesson-day-1").narrator_voice == "en-US-DavisMultilingualNeural"

    def test_the_renderer_is_handed_the_voices_only_lesson(self, tmp_path, monkeypatch, capsys):
        store = _seed_drifted(tmp_path)
        calls: list[dict] = []
        self._record(monkeypatch, store, calls)

        _run(store, monkeypatch, capsys, "--go", "--voices-only")

        rendered = calls[0]["lesson"]
        assert rendered.to_json() == store.get_lesson("lesson-day-1").to_json()

    def test_the_plan_names_the_kept_section(self, tmp_path, monkeypatch, capsys):
        store = _seed_drifted(tmp_path)

        rc, out = _run(store, monkeypatch, capsys, "--dry-run", "--voices-only")

        assert rc == 0
        assert "kept stored text: key_phrases" in out

    def test_a_second_run_is_already_current(self, tmp_path, monkeypatch, capsys):
        store = _seed_drifted(tmp_path)
        self._record(monkeypatch, store, [])
        _run(store, monkeypatch, capsys, "--go", "--voices-only")

        _rc, out = _run(store, monkeypatch, capsys, "--go", "--voices-only")

        assert "already current" in out

    def test_without_the_flag_the_drifted_text_is_rebuilt(self, tmp_path, monkeypatch, capsys):
        """Control: the default mode is still a full rebuild, drift and all."""
        store = _seed_drifted(tmp_path)
        before = [p.text for p in _section(store, "key_phrases").phrases]
        self._record(monkeypatch, store, [])

        _run(store, monkeypatch, capsys, "--go")

        assert [p.text for p in _section(store, "key_phrases").phrases] != before


def _seed_l2_drift(tmp_path: Path) -> ContentStore:
    """A dialogue section whose NORWEGIAN text today's builders would respell.

    The live laptop venv does exactly this: its enunciated pass re-splits
    'forsvare' as 'for, svare' (2026-09-29), in all three slow sections, while
    every role and every English line is unchanged. Simulated on one slow L2 line.
    """
    store = _seed_drifted(tmp_path)
    lesson = store.get_lesson("lesson-day-1")
    slow = next(s for s in lesson.sections if s.section_type.value == "slow_translated")
    l2 = next(p for p in slow.phrases if p.language_code == _LANG)
    l2.text = "for, " + l2.text
    store.update_lesson_data("lesson-day-1", lesson)
    return store


class TestVoicesOnlyL2Drift:
    _record = staticmethod(TestGo._record)

    def test_a_section_with_drifted_l2_text_still_gets_the_english_cast(self, tmp_path, monkeypatch, capsys):
        """A voice is a function of ROLE, never of the L2 wording, so L2 drift must not block it."""
        store = _seed_l2_drift(tmp_path)
        self._record(monkeypatch, store, [])

        _run(store, monkeypatch, capsys, "--go", "--voices-only")

        by_text = {p.text: p.voice_id for p in _section(store, "slow_translated").phrases if p.language_code == "en"}
        assert by_text["Thank you."] == get_language(_LANG).tts_en_voice_map["female-2"]

    def test_the_drifted_l2_text_is_kept(self, tmp_path, monkeypatch, capsys):
        store = _seed_l2_drift(tmp_path)
        before = [p.text for p in _section(store, "slow_translated").phrases]
        self._record(monkeypatch, store, [])

        _run(store, monkeypatch, capsys, "--go", "--voices-only")

        assert [p.text for p in _section(store, "slow_translated").phrases] == before

    def test_the_plan_does_not_call_it_kept(self, tmp_path, monkeypatch, capsys):
        store = _seed_l2_drift(tmp_path)

        _rc, out = _run(store, monkeypatch, capsys, "--dry-run", "--voices-only")

        assert "kept stored text: key_phrases)" in out


_CORA = "en-US-CoraMultilingualNeural"


def _seed_take_role(tmp_path: Path, characters: tuple[str, ...]) -> ContentStore:
    """A Take a Role lesson stored while female-1's ENGLISH voice was Cora.

    Every character gets four sections (Cebuano or English cues, with or without
    names), so all of them share one ``section_type`` (tunatale-aq6m).
    """
    current = get_language(_LANG)
    old = replace(current, tts_en_voice_map={**current.tts_en_voice_map, "female-1": _CORA})
    story = _story()
    lines = story["scenes"][0]["lines"]
    for line, character in zip(lines, characters, strict=True):
        line["character"] = character
    everyone = dict.fromkeys(characters)
    story["take_role"] = {
        "instructions": {c: f"You are {c}." for c in everyone},
        "names": {c: c for c in everyone},
    }
    store = _seed(tmp_path)
    store.save_lesson("lesson-day-1", "cur-1", 1, build_lesson_from_story(story, language=old))
    return store


class TestVoicesOnlyTakeARole:
    """Live 2026-12-17 (Cora -> Phoebe): the sections were paired by type alone, so every take-a-role
    section was compared with the LAST one and kept, and 85 English lines stayed on the old voice."""

    _record = staticmethod(TestGo._record)

    @pytest.mark.parametrize(
        ("characters", "sections"),
        [(("Kari", "Anne", "Per", "Ola"), 16), (("Kari", "Kari", "Kari", "Kari"), 4)],
        ids=["four characters", "one character"],
    )
    def test_every_line_in_the_old_voice_moves_and_nothing_else_does(
        self, tmp_path, monkeypatch, capsys, characters, sections
    ):
        store = _seed_take_role(tmp_path, characters)
        before = store.get_lesson("lesson-day-1").sections
        turns = [s for s in before if s.section_type is SectionType.TAKE_ROLE]
        assert len(turns) == sections
        assert any(p.role == "prompt" and p.voice_id == _CORA for s in turns for p in s.phrases)
        self._record(monkeypatch, store, [])

        rc, out = _run(store, monkeypatch, capsys, "--go", "--voices-only")

        assert rc == 0, out
        assert "kept stored text" not in out
        new = get_language(_LANG).tts_en_voice_map["female-1"]
        expected = [
            replace(s, phrases=[replace(p, voice_id=new) if p.voice_id == _CORA else p for p in s.phrases])
            for s in before
        ]
        assert store.get_lesson("lesson-day-1").sections == expected

    def test_a_turn_the_stored_lesson_lacks_does_not_shift_the_others(self, tmp_path, monkeypatch, capsys):
        """Paired by whose turn it is, not by place: an older lesson has no names tracks (tunatale-h0q3.92)."""
        store = _seed_take_role(tmp_path, ("Kari", "Anne", "Per", "Ola"))
        lesson = store.get_lesson("lesson-day-1")
        lesson.sections = [s for s in lesson.sections if not s.names]
        store.save_lesson("lesson-day-1", "cur-1", 1, lesson)
        self._record(monkeypatch, store, [])

        _rc, out = _run(store, monkeypatch, capsys, "--go", "--voices-only")

        assert "kept stored text" not in out
        after = store.get_lesson("lesson-day-1").sections
        assert len(after) == len(lesson.sections)
        assert _CORA not in {p.voice_id for s in after for p in s.phrases}


class TestTheClosingDrill:
    """A rebuilt lesson ends on the affix drill a published one ends on (tunatale-ve4p.7).

    The drill is not in the Story JSON; it is added when a lesson is published
    into its day. A rebuild that forgot it would silently drop the drill, and
    the contrast cards the listen reads off it, from a lesson that had both.
    """

    @staticmethod
    def _store_with(story: dict) -> tuple[ContentStore, object]:
        language = get_language("ceb")
        store = ContentStore(":memory:")
        day = CurriculumDay(day=1, title="A wake", focus="f", collocations=["haya"], learning_objective="o")
        store.save_curriculum(
            "funeral", Curriculum(id="funeral", topic="A funeral", language_code="ceb", cefr_level="A1", days=[day])
        )
        lesson = build_lesson_from_story(story, language=language)
        add_day_drill(
            lesson, language, store.get_curriculum("funeral"), 1, srs_db=None, lemmatizer=None, store=store, owner=True
        )
        store.save_lesson("wake-1", "funeral", 1, lesson)
        return store, language

    @staticmethod
    def _wake(lines: list[tuple[str, str]]) -> dict:
        return {
            "title": "An Evening Wake",
            "key_phrases": [{"phrase": "maayong gabii", "translation": "good evening"}],
            "scenes": [
                {
                    "label": "At the wake",
                    "lines": [{"speaker": "male-1", "text": text, "translation": english} for text, english in lines],
                }
            ],
            "dialogue_glosses": [{"word": "kape", "translation": "coffee"}],
        }

    def test_a_story_that_carries_its_days_pattern_is_rebuilt_with_the_drill(self):
        store, language = self._store_with(
            self._wake([("Moadto ko sa haya.", "I am going to the wake."), ("Mouban ko ugma.", "I will come along.")])
        )
        rebuilt = rebuild_mod.rebuild(
            store, store.get_lesson("wake-1"), 1, "funeral", language, srs_db=None, owner=True
        )
        assert rebuilt.generation_metadata["affix_drill"] == {
            "pattern": "mo-mi",
            "roots": ["adto", "uban"],
            "new_roots": [],
            "note": True,
        }
        assert rebuilt.sections[-1].section_type.value == "affix_drill"

    def test_the_rebuilt_drill_ends_on_the_lines_the_learner_has_now(self):
        """The whole lines are chosen against the deck as it is at the rebuild
        (tunatale-ve4p.20), so the script has to be handed one."""
        store, language = self._store_with(
            self._wake([("Moadto ko sa haya.", "I am going to the wake."), ("Mouban ko ugma.", "I will come along.")])
        )
        srs_db = SRSDatabase(":memory:")
        for word in ("ko", "ugma"):
            srs_db.add_collocation(
                SyntacticUnit(text=word, translation=word, word_count=1, difficulty=1, source="test"),
                language_code="ceb",
            )
            srs_db.update_direction(
                srs_db.get_collocation(word).guid,
                Direction.RECOGNITION,
                DirectionState(
                    direction=Direction.RECOGNITION,
                    due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
                    stability=5.0,
                    difficulty=4.0,
                    reps=5,
                    state=SRSState.REVIEW,
                ),
            )

        def answers(deck) -> list[str]:
            rebuilt = rebuild_mod.rebuild(
                store, store.get_lesson("wake-1"), 1, "funeral", language, srs_db=deck, owner=True
            )
            return [p.text for p in rebuilt.sections[-1].phrases if p.role == "answer"]

        with_deck = answers(srs_db)
        assert with_deck[-1] == "Mouban ko ugma."
        assert "Moadto ko sa haya." not in with_deck  # `sa` and `haya` are unmet
        assert "Mouban ko ugma." not in answers(None)

    def test_a_word_the_learner_knows_well_is_not_taken_apart(self):
        """As at publish (app.generation.known_buildups): the owner, 2026-10-14."""
        store, language = self._store_with(self._wake([("Maayong gabii, Liza.", "Good evening, Liza.")]))
        srs_db = SRSDatabase(":memory:")
        srs_db.add_collocation(
            SyntacticUnit(text="gabii", translation="evening", word_count=1, difficulty=1, source="test"),
            language_code="ceb",
        )
        srs_db.update_direction(
            srs_db.get_collocation("gabii").guid,
            Direction.RECOGNITION,
            DirectionState(
                direction=Direction.RECOGNITION,
                due_at=datetime.combine(date.today() + timedelta(days=365), time(4, 0), tzinfo=UTC),
                stability=200.0,
                difficulty=4.0,
                reps=8,
                state=SRSState.REVIEW,
            ),
        )

        def pieces_of_gabii(deck) -> list[str]:
            rebuilt = rebuild_mod.rebuild(
                store, store.get_lesson("wake-1"), 1, "funeral", language, srs_db=deck, owner=True
            )
            return [p.text for p in rebuilt.sections[0].phrases if p.source_word == "gabii" and p.text != "gabii"]

        assert pieces_of_gabii(None)
        assert pieces_of_gabii(srs_db) == []

    def test_the_script_opens_the_deck_that_lives_beside_the_lessons(self, tmp_path, monkeypatch, capsys):
        """One file holds the lessons and the deck. A stored lesson whose drill
        ends on no line is current until the deck learns the line's words; then
        the script, run the same way, has a rebuild to make."""
        path = str(tmp_path / "content.sqlite")
        language = get_language("ceb")
        store = ContentStore(path)
        day = CurriculumDay(day=1, title="A wake", focus="f", collocations=["haya"], learning_objective="o")
        store.save_curriculum(
            "funeral", Curriculum(id="funeral", topic="A funeral", language_code="ceb", cefr_level="A1", days=[day])
        )
        built = build_lesson_from_story(
            self._wake([("Moadto ko.", "I am going."), ("Mouban ko ugma.", "I will come along.")]), language=language
        )
        add_day_drill(
            built, language, store.get_curriculum("funeral"), 1, srs_db=None, lemmatizer=None, store=store, owner=True
        )
        store.save_lesson("wake-1", "funeral", 1, built)

        def dry_run() -> str:
            _stub_renderer(monkeypatch, None)
            monkeypatch.setattr(
                sys, "argv", ["rebuild_lessons_from_story", "--db", path, "--language", "ceb", "--dry-run"]
            )
            assert asyncio.run(rebuild_mod.main()) == 0
            return capsys.readouterr().out

        assert "already current" in dry_run()

        srs_db = SRSDatabase(path)
        for word in ("ko", "ugma"):
            srs_db.add_collocation(
                SyntacticUnit(text=word, translation=word, word_count=1, difficulty=1, source="test"),
                language_code="ceb",
            )
            srs_db.update_direction(
                srs_db.get_collocation(word).guid,
                Direction.RECOGNITION,
                DirectionState(
                    direction=Direction.RECOGNITION,
                    due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
                    stability=5.0,
                    difficulty=4.0,
                    reps=5,
                    state=SRSState.REVIEW,
                ),
            )

        assert "would rebuild=1" in dry_run()

    def test_a_story_that_does_not_is_rebuilt_without_one(self):
        store, language = self._store_with(self._wake([("Maayong gabii.", "Good evening.")]))
        rebuilt = rebuild_mod.rebuild(
            store, store.get_lesson("wake-1"), 1, "funeral", language, srs_db=None, owner=True
        )
        assert "affix_drill" not in rebuilt.generation_metadata


# ── --sense-glosses ──────────────────────────────────────────────────────
#
# Cebuano, because the pronoun senses table is Cebuano's: 'ako' was stored with
# the table's "I; my, mine", and a word with a second sense now keeps the
# lesson's own gloss (the user, 2026-10-22). Measured on a copy of the live ceb
# DB first: a WHOLE-map refresh would have undone hand-corrected tooltips
# (lungon "coffin" back to the import pass's "altar"), so only those words move.


def _ceb_story() -> dict:
    return {
        "title": "Akong bag",
        "key_phrases": [{"phrase": "Ako ni", "translation": "it's mine"}],
        "scenes": [
            {
                "label": "Sa balay",
                "lines": [
                    {"speaker": "female-1", "text": "Ako kining kape.", "translation": "This coffee is mine."},
                    {"speaker": "male-1", "text": "Moinom ko.", "translation": "I'll drink."},
                ],
            }
        ],
        "dialogue_glosses": [
            {"word": w, "translation": t}
            for w, t in (("ako", "my"), ("kining", "this"), ("kape", "coffee"), ("moinom", "will drink"), ("ko", "I"))
        ],
        "morphology_focus": [],
    }


def _seed_ceb_stale(tmp_path: Path) -> ContentStore:
    """The stored map as the live lessons hold it: the table's gloss on ako, and a
    tooltip someone corrected by hand after import (kape), which must survive."""
    language = get_language("ceb")
    store = ContentStore(str(tmp_path / "content.sqlite"))
    store.save_curriculum(
        "cur-ceb",
        Curriculum(
            id="cur-ceb",
            topic="Balay",
            language_code="ceb",
            cefr_level="A1",
            days=[CurriculumDay(day=1, title="T", focus="f", collocations=[], learning_objective="o")],
        ),
    )
    lesson = build_lesson_from_story(_ceb_story(), language=language)
    metadata = dict(lesson.generation_metadata)
    metadata["token_glosses"] = {**metadata["token_glosses"], "ako": "I; my, mine", "kape": "coffee (hand-fixed)"}
    store.save_lesson("ceb-day-1", "cur-ceb", 1, replace(lesson, generation_metadata=metadata))
    return store


def _run_ceb(store: ContentStore, monkeypatch, capsys, *args: str) -> tuple[int, str]:
    return _run(store, monkeypatch, capsys, "--language", "ceb", *args)


def _tooltips(store: ContentStore) -> dict[str, str]:
    return store.get_lesson("ceb-day-1").generation_metadata["token_glosses"]


class TestSenseGlosses:
    def test_a_word_with_a_second_sense_takes_the_lessons_gloss(self, tmp_path, monkeypatch, capsys):
        store = _seed_ceb_stale(tmp_path)

        rc, _out = _run_ceb(store, monkeypatch, capsys, "--go", "--sense-glosses")

        assert rc == 0
        assert _tooltips(store)["ako"] == "my"

    def test_every_other_tooltip_keeps_its_stored_gloss(self, tmp_path, monkeypatch, capsys):
        store = _seed_ceb_stale(tmp_path)

        _run_ceb(store, monkeypatch, capsys, "--go", "--sense-glosses")

        assert _tooltips(store)["kape"] == "coffee (hand-fixed)"

    def test_the_rest_of_the_blob_is_kept(self, tmp_path, monkeypatch, capsys):
        store = _seed_ceb_stale(tmp_path)
        before = store.get_lesson("ceb-day-1")

        _run_ceb(store, monkeypatch, capsys, "--go", "--sense-glosses")

        after = store.get_lesson("ceb-day-1")
        assert after.sections == before.sections
        assert {k: v for k, v in after.generation_metadata.items() if k != "token_glosses"} == {
            k: v for k, v in before.generation_metadata.items() if k != "token_glosses"
        }

    def test_it_never_renders(self, tmp_path, monkeypatch, capsys):
        """A tooltip is not in the audio: the renderer stub would raise if reached."""
        store = _seed_ceb_stale(tmp_path)

        def explode(**kw):
            raise AssertionError("a tooltip refresh must never render")

        monkeypatch.setattr(rebuild_mod, "reassemble_lesson_audio", explode)

        rc, out = _run_ceb(store, monkeypatch, capsys, "--go", "--sense-glosses")

        assert rc == 0
        assert "FAILED" not in out

    def test_the_plan_names_each_changed_tooltip_and_nothing_else(self, tmp_path, monkeypatch, capsys):
        store = _seed_ceb_stale(tmp_path)

        _rc, out = _run_ceb(store, monkeypatch, capsys, "--dry-run", "--sense-glosses")

        assert "1 gloss: ako 'I; my, mine' -> 'my'" in out

    def test_a_second_run_is_already_current(self, tmp_path, monkeypatch, capsys):
        store = _seed_ceb_stale(tmp_path)
        _run_ceb(store, monkeypatch, capsys, "--go", "--sense-glosses")

        _rc, out = _run_ceb(store, monkeypatch, capsys, "--dry-run", "--sense-glosses")

        assert "already current" in out

    def test_it_cannot_be_combined_with_voices_only(self, tmp_path, monkeypatch, capsys):
        store = _seed(tmp_path)

        with pytest.raises(SystemExit):
            _run(store, monkeypatch, capsys, "--dry-run", "--sense-glosses", "--voices-only")
        assert "pass one" in capsys.readouterr().err


def test_describe_glosses_lists_added_changed_and_removed_keys():
    stored = build_lesson_from_story(_story(), language=get_language(_LANG))
    tooltips = {k: v for k, v in stored.generation_metadata["token_glosses"].items() if k != "mye"}
    fresh = replace(
        stored,
        generation_metadata={
            **stored.generation_metadata,
            "token_glosses": {**tooltips, "dag": "daytime", "ny": "new"},
        },
    )

    assert rebuild_mod.describe_glosses(stored, fresh) == (
        "3 glosses: dag 'day' -> 'daytime'; mye 'much' -> None; ny None -> 'new'"
    )
