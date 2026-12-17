"""A part of a line gets its own rendered take (tunatale-tegj.28, oracle rows O8-O10).

Owner 2026-12-16: each part of a split line is its own card with its OWN rendered
clip, in the line's voice and on the lesson's TTS model, priced before it runs. A
part's text is said alone in no section, so no section take can stand in for it.

The xhigh design check (12-17): a part is drawn by the whole-lesson render, through
the renderer's own synth path (so the take checks cover it), and cached only. It is
recorded under ``takes["card_parts"]`` and found by ``card_part_take``, which looks
nowhere else, so a build-up row with the same words never stands in for a part. A
partial re-render never draws parts. The estimate of a whole render prices them.
"""

from __future__ import annotations

from app.audio import render_service
from app.audio.render_cost import card_part_section, card_part_take, estimate_render, natural_take, record_takes
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.storage.store import ContentStore
from tests.test_lesson_card_parts import _story
from tests.test_lesson_take import NB_A, NB_B, _instrument_paths

LINE = "Hei, Kari, hvordan gar det?"
PART1, PART2 = "Hei, Kari,", "hvordan gar det?"


def _lesson(story: dict | None = None) -> Lesson:
    natural = Section(
        SectionType.NATURAL_SPEED,
        [
            Phrase("Natural Speed", "en-US-AndrewMultilingualNeural", "en", role="narrator"),
            Phrase("Hei!", NB_B, "no"),
            Phrase(LINE, NB_A, "no"),
        ],
    )
    slow = Section(SectionType.SLOW_SPEED, [Phrase("Hei!", NB_B, "no"), Phrase(LINE, NB_A, "no")])
    return Lesson(
        title="t", language_code="no", sections=[natural, slow], generation_metadata={"story": story or _story()}
    )


class TestThePartsSection:
    def test_each_part_is_its_lines_phrase_saying_the_part(self):
        section = card_part_section(_lesson())

        assert section is not None and section.section_type is SectionType.NATURAL_SPEED
        assert [(p.text, p.voice_id, p.language_code) for p in section.phrases] == [
            (PART1, NB_A, "no"),
            (PART2, NB_A, "no"),
        ]

    def test_a_lesson_whose_list_has_no_parts_has_none(self):
        story = _story()
        whole = {**story["cards"]["items"][0], "spoken": LINE, "text": LINE}
        del whole["part"]
        story["cards"]["items"] = [whole]
        assert card_part_section(_lesson(story)) is None

    def test_a_lesson_with_no_card_list_has_none(self):
        story = _story()
        del story["cards"]
        assert card_part_section(_lesson(story)) is None

    def test_a_part_whose_line_the_lesson_never_says_is_left_out(self):
        lesson = _lesson()
        lesson.sections[0].phrases.pop()  # the parted line is not in Natural Speed
        assert card_part_section(lesson) is None


class TestPricing:  # O8
    def test_a_whole_render_prices_the_parts(self, tmp_path):
        bare = _lesson()
        bare.generation_metadata = {}

        whole = estimate_render(_lesson(), None, cache_dir=tmp_path)
        without = estimate_render(bare, None, cache_dir=tmp_path)

        assert whole.new_clips - without.new_clips == 2
        # Billed as the two parts said alone (Azure bills the SSML around each text too: 86 here, not 26).
        alone = estimate_render(
            Lesson(title="t", language_code="no", sections=[card_part_section(_lesson())]), None, cache_dir=tmp_path
        )
        assert whole.billable_chars - without.billable_chars == alone.billable_chars > len(PART1) + len(PART2)

    def test_a_cached_part_costs_nothing(self, tmp_path):
        lesson = _lesson()
        for (text, _voice, enunciated), path in _instrument_paths(
            Lesson(title="t", language_code="no", sections=[card_part_section(lesson)]), tmp_path
        ).items():
            if not enunciated:
                path.write_bytes(text.encode())
        bare = _lesson()
        bare.generation_metadata = {}

        assert (
            estimate_render(lesson, None, cache_dir=tmp_path).new_clips
            == estimate_render(bare, None, cache_dir=tmp_path).new_clips
        )

    def test_a_partial_re_render_prices_no_part(self, tmp_path):
        bare = _lesson()
        bare.generation_metadata = {}
        only = {SectionType.NATURAL_SPEED}

        assert estimate_render(_lesson(), only, cache_dir=tmp_path) == estimate_render(bare, only, cache_dir=tmp_path)


class TestFindingAPartsTake:  # O10's lookup
    def _cached(self, lesson, cache) -> dict[str, object]:
        parts = Lesson(title="t", language_code="no", sections=[card_part_section(lesson)])
        out = {}
        for (text, _voice, enunciated), path in _instrument_paths(parts, cache).items():
            if not enunciated:
                path.write_bytes(text.encode())
                out[text] = path
        return out

    def test_the_planned_part_take_is_found(self, tmp_path):
        lesson = _lesson()
        paths = self._cached(lesson, tmp_path)

        assert card_part_take(lesson, PART2, cache_dir=tmp_path, voice_id=NB_A) == paths[PART2]
        assert card_part_take(lesson, PART2, cache_dir=tmp_path, voice_id=NB_B) is None

    def test_the_recorded_take_is_found_after_a_rekey(self, tmp_path):
        lesson = _lesson()
        paths = self._cached(lesson, tmp_path)
        record_takes(lesson, cache_dir=tmp_path, card_parts=True)
        assert [row[0] for row in lesson.generation_metadata["takes"]["card_parts"]] == [PART1, PART2]
        for phrase in lesson.sections[0].phrases:  # a later planner change re-keys every line
            phrase.rate = "+7%"

        assert card_part_take(lesson, PART1, cache_dir=tmp_path) == paths[PART1]

    def test_an_uncached_part_has_no_take(self, tmp_path):
        assert card_part_take(_lesson(), PART1, cache_dir=tmp_path) is None

    def test_only_parts_are_looked_up(self, tmp_path):
        lesson = _lesson()
        self._cached(lesson, tmp_path)

        assert card_part_take(lesson, "Hei!", cache_dir=tmp_path) is None
        assert natural_take(lesson, PART1, cache_dir=tmp_path) is None

    def test_a_partial_record_keeps_the_parts_rows(self, tmp_path):
        lesson = _lesson()
        record_takes(lesson, cache_dir=tmp_path, card_parts=True)
        rows = lesson.generation_metadata["takes"]["card_parts"]
        record_takes(lesson, cache_dir=tmp_path, section_types={SectionType.NATURAL_SPEED})

        assert lesson.generation_metadata["takes"]["card_parts"] == rows


class _Renderer:
    """Records each render's sections and leaves the takes a real render would in the cache."""

    def __init__(self, cache):
        self.cache = cache
        self.calls: list[list[list[str]]] = []

    async def render(self, lesson, output_path, section_paths=None, *, on_progress=None):
        self.calls.append([[p.text for p in s.phrases] for s in lesson.sections])
        for (text, voice, enunciated), path in _instrument_paths(lesson, self.cache).items():
            if not enunciated:
                path.write_bytes(f"{text}|{voice}".encode())
        for sp in section_paths or []:
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_bytes(b"sec")
        return []


class TestTheRenderDrawsTheParts:  # O9
    async def test_a_whole_render_draws_each_part_and_records_it(self, tmp_path, monkeypatch):
        cache = tmp_path / "cache"
        cache.mkdir()
        monkeypatch.setattr(render_service.settings, "tts_cache_dir", cache)
        lesson = _lesson()
        store = ContentStore(":memory:")
        store.save_lesson("l1", "cur", 1, lesson)
        renderer = _Renderer(cache)

        await render_service.render_lesson_audio(
            store=store, renderer=renderer, audio_dir=tmp_path / "audio", lesson_id="l1", lesson=lesson
        )

        # The lesson's own sections first, unchanged; then the parts alone, through the same renderer.
        assert renderer.calls[0] == [[p.text for p in s.phrases] for s in lesson.sections]
        assert renderer.calls[1:] == [[[PART1, PART2]]]
        sections = [r for r in store.list_audio_files_for_lesson("l1") if r["section_type"]]
        assert [r["section_type"] for r in sections] == ["natural_speed", "slow_speed"]
        stored = store.get_lesson("l1")
        path = card_part_take(stored, PART2, cache_dir=cache, voice_id=NB_A)
        assert path is not None and path.read_bytes() == f"{PART2}|{NB_A}".encode()

    async def test_a_lesson_with_no_parts_renders_once(self, tmp_path, monkeypatch):
        cache = tmp_path / "cache"
        cache.mkdir()
        monkeypatch.setattr(render_service.settings, "tts_cache_dir", cache)
        lesson = _lesson()
        lesson.generation_metadata = {}
        store = ContentStore(":memory:")
        store.save_lesson("l1", "cur", 1, lesson)
        renderer = _Renderer(cache)

        await render_service.render_lesson_audio(
            store=store, renderer=renderer, audio_dir=tmp_path / "audio", lesson_id="l1", lesson=lesson
        )

        assert len(renderer.calls) == 1


class TestAttachingAPartsAudio:  # O10
    def _setup(self, tmp_path, card):
        from app.common.guid import compute_guid
        from app.srs.database import SRSDatabase

        db = SRSDatabase(":memory:")
        unit = card.unit()
        db.add_collocation(unit, "no")
        guid = compute_guid(unit.text, "no", unit.disambig_key)
        with db._get_conn() as conn:
            cid = conn.execute("SELECT id FROM collocations WHERE guid = ?", (guid,)).fetchone()["id"]
        cache, media = tmp_path / "cache", tmp_path / "media"
        cache.mkdir()
        media.mkdir()
        return db, cid, cache, media

    def _cards(self):
        from app.srs.lesson_cards import lesson_cards
        from app.srs.sentence_card import sentence_card

        built = [sentence_card(c.unit) for c in lesson_cards(_story())]
        return built[0], built[2]  # part 1 whole, part 2 whole

    def _cache(self, lesson, cache):
        lines = {"Hei!": b"line-1", LINE: b"line-2"}
        for (text, _voice, enunciated), path in _instrument_paths(lesson, cache).items():
            if not enunciated and text in lines:
                path.write_bytes(lines[text])
        parts = Lesson(title="t", language_code="no", sections=[card_part_section(lesson)])
        for (text, _voice, enunciated), path in _instrument_paths(parts, cache).items():
            if not enunciated:
                path.write_bytes(text.encode())

    def test_part_one_answers_with_its_take_and_is_cued_by_the_line_before(self, tmp_path):
        from app.audio.sentence_card_audio import attach_sentence_card_audio

        part1, _ = self._cards()
        db, cid, cache, media = self._setup(tmp_path, part1)
        lesson = _lesson()
        self._cache(lesson, cache)

        answer, cue = attach_sentence_card_audio(
            db, cid, part1, lesson, cache_dir=cache, media_dir=media, answer_voice=NB_A, cue_voice=NB_B
        )

        assert (media / answer).read_bytes() == PART1.encode()
        assert (media / cue).read_bytes() == b"line-1"

    def test_part_two_is_cued_by_part_ones_take(self, tmp_path):
        from app.audio.sentence_card_audio import attach_sentence_card_audio

        part1, part2 = self._cards()
        db, cid, cache, media = self._setup(tmp_path, part2)
        lesson = _lesson()
        self._cache(lesson, cache)

        answer, cue = attach_sentence_card_audio(
            db, cid, part2, lesson, cache_dir=cache, media_dir=media, answer_voice=NB_A, cue_voice=NB_A
        )

        assert (media / answer).read_bytes() == PART2.encode()
        assert (media / cue).read_bytes() == PART1.encode()
        assert cue == f"take_{card_part_take(lesson, PART1, cache_dir=cache).stem}.mp3"

    def test_an_unrendered_part_attaches_nothing_and_never_the_whole_lines_take(self, tmp_path):
        from app.audio.sentence_card_audio import attach_sentence_card_audio

        part1, _ = self._cards()
        db, cid, cache, media = self._setup(tmp_path, part1)
        lesson = _lesson()
        for (text, _voice, enunciated), path in _instrument_paths(lesson, cache).items():
            if not enunciated:
                path.write_bytes(text.encode())

        answer, _ = attach_sentence_card_audio(db, cid, part1, lesson, cache_dir=cache, media_dir=media)

        assert answer is None
