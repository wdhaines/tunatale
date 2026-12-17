"""STAGE 2 acceptance tests for scripts/report_render_cost.py (brief-fjfq).

Every rule in the brief's STAGE 0 is covered by at least one test. The number
literals are MEASURED, not derived: the Tier A table is the brief's own oracle
(re-verified live 2026-09-15 against ``AzureTTSService._billable_body``), and
the Rule 1/2/3/5 totals and the cold/warm cache pair were verified against the
same functions on 2026-09-15 before being pinned. A test that restates a
condition instead of calling the function that owns it is the exact failure the
brief warns about — everything here drives ``price_lessons`` or the functions it
wires, with stubs passed as arguments (never ``patch("app.…")``).

The two aggregate wrong-answer backstops from the brief, called out by name:

- Rule 2's "skipped the phoneme leg" cannot be caught by miss count — on the
  real lesson the count stays at 265 while only characters move. The synthetic
  aggregate below reproduces that shape: misses stay 2 either way, billable
  moves 66 -> 111.
- Rule 3's "never passed speak_locale" is the quietest wrong answer (only 360
  low on the real lesson). The 96-vs-66-vs-126 discriminator below pins it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.audio.azure_tts import AzureTTSService
from app.audio.gemini_tts import GeminiTTSService
from app.audio.slicer import PARENT_RATE
from app.audio.synth_plan import SynthRequest, plan_section
from app.config import settings
from app.languages import resolve_db_path
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.storage.store import ContentStore
from scripts.report_render_cost import (
    GeminiLegStats,
    LegStats,
    RenderCost,
    _print_report,
    collect_keys,
    main,
    price_lessons,
)

FINN = "nb-NO-FinnNeural"  # the language's native voice; nb-NO is its own locale
EMMA = "en-US-EmmaMultilingualNeural"  # a Multilingual voice: speak_locale matters here
TARGET_LOCALE = "nb-NO"  # get_tts_locale("no"), verified live 2026-09-15
KORE = "ceb-PH-KoreGemini"  # the Gemini voice; routed by suffix, not by this test


# ---------------------------------------------------------------------------
# Tier A — the brief's oracle table, pinned: len(_billable_body(...)) is the
# billable unit. len(text) is not: the same 3-char word ranges 33..108.
# ---------------------------------------------------------------------------

_BILLABLE_BODY_ORACLE = [
    ("Hei", FINN, "+0%", None, "nb-NO", 33),
    ("Hei", FINN, "+0%", None, None, 33),  # a native voice emits no <lang> for its own locale
    ("Hei", EMMA, "+0%", None, "nb-NO", 63),
    # A Multilingual voice is wrapped even in its own locale: it detects the
    # language per utterance (test_azure_tts.py, "Come in, come in." 2026-09-30).
    ("Hello", EMMA, "+0%", None, "en-US", 65),
    ("Hei", FINN, "-25%", None, "nb-NO", 34),
    ("ja & nei", FINN, "+0%", None, "nb-NO", 42),
    ("sno", FINN, "+0%", {"sno": "ˈsnuː"}, "nb-NO", 78),
    ("sno", EMMA, "+0%", {"sno": "ˈsnuː"}, "nb-NO", 108),
]


@pytest.mark.parametrize(
    ("text", "voice_id", "rate", "phonemes", "speak_locale", "expected"),
    _BILLABLE_BODY_ORACLE,
)
def test_tier_a_billable_body_oracle(text, voice_id, rate, phonemes, speak_locale, expected) -> None:
    assert len(AzureTTSService._billable_body(text, voice_id, rate, phonemes, speak_locale)) == expected


# ---------------------------------------------------------------------------
# Stubs — passed as ARGUMENTS, per the brief's mock-boundary rule. Nothing here
# patches app.*.
# ---------------------------------------------------------------------------


class PassThroughPreprocessor:
    """``preprocess(text, section_type) -> text`` — the no-op baseline."""

    def preprocess(self, text: str, section_type: SectionType) -> str:
        return text


class AlterPreprocessor:
    """Rule 1's discriminator: a preprocessor that PROVABLY changes the text.

    A real-data fixture cannot tell a script that calls ``preprocess`` from one
    that does not — the Norwegian preprocessor changes 0 of 5,955 stored phrases
    (measured 2026-09-15) — so the stub must alter text, and the assertion must
    check the billable figure of the ALTERED text.
    """

    def preprocess(self, text: str, section_type: SectionType) -> str:
        return "a & b"


class RecordingPlanner:
    """A phoneme planner that returns a fixed mapping and records its calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[int, int]]] = []

    def plan_chunk(self, source_word, syllable_span, upos=None, chunk_text=None):
        self.calls.append((source_word, syllable_span))
        return "ˈsnuː"


class NullPlanner:
    """A phoneme planner whose plan_chunk returns None (word not in lexicon)."""

    def plan_chunk(self, source_word, syllable_span, upos=None, chunk_text=None):
        return None


def _phrase(text: str, **kwargs) -> Phrase:
    return Phrase(text, FINN, "no", **kwargs)


def _lesson(sections: list[Section]) -> Lesson:
    return Lesson(title="A test lesson", language_code="no", sections=sections)


def _natural(*phrases: Phrase) -> Section:
    return Section(SectionType.NATURAL_SPEED, list(phrases))


# Module-level singleton so the argument default is not a per-call function
# invocation (B008) — the preprocessor is stateless.
_PASS_THROUGH = PassThroughPreprocessor()


def _phrase_phonemes(planner, language_code: str, phrase: Phrase):
    """The phonemes one phrase is sent with.

    Asked of ``plan_section``, the function the renderer and the report both
    call. The report once had a rule of its own under this name; it had drifted
    from the renderer's (tunatale-u9ce), and the Rule 2 tests below now pin the
    one rule there is.
    """
    [request] = plan_section(
        _natural(phrase),
        language_code,
        preprocessor=_PASS_THROUGH,
        planner=planner,
        locale_for=lambda code: None,
        slow_word=None,
    )
    return request.phonemes


def _memo_key(text: str, voice_id: str, rate: str, phonemes, speak_locale):
    return SynthRequest(text, voice_id, rate, phonemes, speak_locale).key


def _price(
    lessons: list[Lesson],
    *,
    preprocessor=_PASS_THROUGH,
    planner=None,
    target_locale: str | None = TARGET_LOCALE,
    syllabify_fn=None,
    slicer_enabled: bool = False,
    parent_rate: str = PARENT_RATE,
    slow_word_fn=None,
    cache_dir: Path,
) -> RenderCost:
    return price_lessons(
        lessons,
        language_code="no",
        preprocessor=preprocessor,
        planner=planner,
        target_locale=target_locale,
        syllabify_fn=syllabify_fn,
        slicer_enabled=slicer_enabled,
        parent_rate=parent_rate,
        slow_word_fn=slow_word_fn,
        cache_dir=cache_dir,
    )


# ---------------------------------------------------------------------------
# Rule 1 — the synthesized text is preprocessed text, never phrase.text.
# ---------------------------------------------------------------------------


def test_rule1_prices_preprocessed_text_not_raw(tmp_path: Path) -> None:
    lesson = _lesson([_natural(_phrase("Hei"))])
    cost = _price([lesson], preprocessor=AlterPreprocessor(), cache_dir=tmp_path / "cache")

    assert cost.phrase.distinct == 1
    assert cost.phrase.misses == 1
    # The "a & b" result of the stub, not the raw "Hei": 39 vs 33 (measured).
    assert cost.phrase.billable_chars == 39
    assert cost.phrase.billable_chars == len(AzureTTSService._billable_body("a & b", FINN, "+0%", None, TARGET_LOCALE))
    assert cost.phrase.billable_chars != len(AzureTTSService._billable_body("Hei", FINN, "+0%", None, TARGET_LOCALE))


# ---------------------------------------------------------------------------
# Rule 2 — phonemes only when BOTH source_word and syllable_span are present.
# The dead probe had this condition INVERTED; the inversion is loud (AttributeError),
# so it is pinned as the branch tests below, not as a "wrong total" test.
# ---------------------------------------------------------------------------


def test_rule2_phonemes_require_both_source_word_and_syllable_span() -> None:
    planner = RecordingPlanner()

    # No planner configured -> plain synthesis, no plan_chunk call.
    assert _phrase_phonemes(None, "no", _phrase("sno", source_word="sno", syllable_span=(0, 1))) is None

    # A phrase in another language never carries this language's phonemes.
    assert _phrase_phonemes(planner, "no", Phrase("sno", FINN, "en", source_word="sno", syllable_span=(0, 1))) is None

    # source_word missing -> None, and the planner is NOT consulted.
    assert _phrase_phonemes(planner, "no", _phrase("sno", syllable_span=(0, 1))) is None
    assert planner.calls == []

    # syllable_span missing -> None, and the planner is NOT consulted.
    assert _phrase_phonemes(planner, "no", _phrase("sno", source_word="sno")) is None
    assert planner.calls == []

    # Both present -> the mapping keyed by the bare lowercase word.
    assert _phrase_phonemes(planner, "no", _phrase("sno", source_word="sno", syllable_span=(0, 1), upos="NOUN")) == {
        "sno": "ˈsnuː"
    }
    assert planner.calls == [("sno", (0, 1))]


def test_rule2_planner_results_none_means_no_phonemes() -> None:
    planner = NullPlanner()
    result = _phrase_phonemes(planner, "no", _phrase("sno", source_word="sno", syllable_span=(0, 1)))
    assert result is None


def test_rule2_aggregate_phoneme_leg_shows_in_chars_not_misses(tmp_path: Path) -> None:
    """The brief's wrong-answer backstop, reproduced synthetically.

    Skipping the phoneme leg leaves the miss COUNT unchanged (2 here / 265 on
    the real lesson) — only the character total moves (66 -> 111). Assert on
    characters, never on miss count, for the phoneme leg.
    """
    lesson = _lesson(
        [
            _natural(
                _phrase("sno", source_word="sno", syllable_span=(0, 1)),  # 78 with phonemes, 33 without
                _phrase("nei"),  # 33 either way
            )
        ]
    )
    cost = _price([lesson], planner=RecordingPlanner(), cache_dir=tmp_path / "cache")

    assert cost.phrase.distinct == 2
    assert cost.phrase.misses == 2  # identical either way — the wrong answer gets here
    assert cost.phrase.billable_chars == 111  # 78 (planned "sno") + 33 ("nei"); phoneme-less = 66
    assert cost.slicer.distinct == 0  # "sno" carries phonemes -> never sliced (Rule 5 exclusion)


# ---------------------------------------------------------------------------
# Rule 3 — speak_locale is the target locale ONLY for phrases in the section's
# language; an English line gets the English locale, as the renderer sends it.
# ---------------------------------------------------------------------------


def test_rule3_speak_locale_only_for_phrases_in_target_language(tmp_path: Path) -> None:
    lesson = _lesson(
        [
            _natural(
                Phrase("Hei", EMMA, "no"),  # bilingual ML voice + wrapped in <lang nb-NO>: 63
                Phrase("Hei", EMMA, "en"),  # English line, wrapped in <lang en-US>: 63
            )
        ]
    )
    cost = _price([lesson], planner=None, cache_dir=tmp_path / "cache")

    assert cost.phrase.distinct == 2  # the two speak_locales are distinct cache keys
    assert cost.phrase.misses == 2
    # 63 (no phrase, <lang nb-NO>) + 63 (en phrase, <lang en-US>) = 126. A
    # script that never passed speak_locale bills 66. One that sent the target
    # locale for the English line also bills 126 but collapses the two into
    # one key, which distinct == 2 above rules out.
    assert cost.phrase.billable_chars == 126


# ---------------------------------------------------------------------------
# Rule 4 — dedupe by the 5-tuple (text, voice, rate, sorted phonemes, locale),
# render-scoped and shared across ALL sections (synth_memo), not per-section.
# ---------------------------------------------------------------------------


def test_rule4_dedupes_identical_phrases_across_sections(tmp_path: Path) -> None:
    lesson = _lesson(
        [
            _natural(_phrase("Hei")),  # NATURAL_SPEED
            Section(SectionType.SLOW_SPEED, [_phrase("Hei")]),  # same 5-tuple, another section
        ]
    )
    cost = _price([lesson], planner=None, cache_dir=tmp_path / "cache")

    # One key for both sections: per-section dedupe (or none at all) would
    # report distinct=2, misses=2, billable=66.
    assert cost.phrase.distinct == 1
    assert cost.phrase.misses == 1
    assert cost.phrase.billable_chars == 33


def test_memo_key_ignores_phoneme_mapping_order() -> None:
    """The renderer sorts the phoneme mapping into the key, so dict insertion
    order cannot split one mapping across two cache keys."""
    a = _memo_key("sno", FINN, "+0%", {"sno": "ˈsnuː", "nei": "næi"}, TARGET_LOCALE)
    b = _memo_key("sno", FINN, "+0%", {"nei": "næi", "sno": "ˈsnuː"}, TARGET_LOCALE)
    assert a == b


# ---------------------------------------------------------------------------
# Rule 5 — the slicer is a second, MUTUALLY EXCLUSIVE cost source: the whole
# parent word at PARENT_RATE with phonemes=None and the slicer's speak_locale,
# deduped by (source_word, voice_id), firing only at >= 2 syllables.
# ---------------------------------------------------------------------------


def test_rule5_slicer_prices_whole_parent_at_parent_rate(tmp_path: Path) -> None:
    """Two chunks of one parent word: two phrase keys (their own synthesis) but
    ONE slicer key — dedupe by (source_word, voice_id) — for the whole parent
    "snømann" at -40%, phonemes=None, native voice (measured: 38)."""
    lesson = _lesson(
        [
            _natural(
                _phrase("snø", source_word="snømann", syllable_span=(0, 1)),
                _phrase("mann", source_word="snømann", syllable_span=(1, 2)),
            )
        ]
    )
    cost = _price(
        [lesson],
        planner=None,
        syllabify_fn=lambda word: ["snø", "mann"],
        slicer_enabled=True,
        cache_dir=tmp_path / "cache",
    )

    assert cost.phrase.distinct == 2
    assert cost.phrase.misses == 2
    assert cost.phrase.billable_chars == 67  # "snø" (33) + "mann" (34)

    assert cost.slicer.distinct == 1  # both chunks share one parent render
    assert cost.slicer.misses == 1
    assert cost.slicer.billable_chars == 38
    assert cost.slicer.billable_chars == len(
        AzureTTSService._billable_body("snømann", FINN, PARENT_RATE, None, TARGET_LOCALE)
    )
    assert cost.billable_chars == 105


def test_rule5_phoneme_chunks_never_sliced(tmp_path: Path) -> None:
    """A phrase that carries planned phonemes sits in ipa_indices, so
    _apply_slicing skips it — the slicer leg must stay empty for it."""
    lesson = _lesson([_natural(_phrase("sno", source_word="sno", syllable_span=(0, 1)))])
    cost = _price(
        [lesson],
        planner=RecordingPlanner(),
        syllabify_fn=lambda word: ["sno"],
        slicer_enabled=True,
        cache_dir=tmp_path / "cache",
    )

    assert cost.phrase.billable_chars == 78  # planned "sno"
    assert cost.slicer.distinct == 0


def test_rule5_slicer_skips_words_under_two_syllables(tmp_path: Path) -> None:
    """_build_parent returns None (no extra synthesis) when the syllabifier
    splits the word into fewer than 2 syllables — or cannot split it at all."""
    one_syllable = _lesson([_natural(_phrase("en", source_word="en", syllable_span=(0, 1)))])
    for syllabify_fn in (lambda word: ["en"], lambda word: None):
        cost = _price(
            [one_syllable],
            planner=None,
            syllabify_fn=syllabify_fn,
            slicer_enabled=True,
            cache_dir=tmp_path / "cache",
        )
        assert cost.slicer.distinct == 0
        assert cost.slicer.misses == 0


def test_rule5_slicer_without_a_syllabifier_prices_the_parent(tmp_path: Path) -> None:
    """No syllabify_fn means no way to know the word splits, so the parent is
    priced anyway: an estimate may err high, never low. (The real slicer always
    has one — AlignmentConfig.syllabify_fn — so this is the caller's unknown.)"""
    lesson = _lesson([_natural(_phrase("snø", source_word="snømann", syllable_span=(0, 1)))])
    cost = _price(
        [lesson],
        planner=None,
        syllabify_fn=None,
        slicer_enabled=True,
        cache_dir=tmp_path / "cache",
    )

    assert cost.slicer.distinct == 1
    assert cost.slicer.billable_chars == 38  # "snømann" at the parent rate, as above


def test_rule5_slicer_gated_off_when_disabled(tmp_path: Path) -> None:
    """slicer_enabled is the renderer's own gate (build_slicers returns nothing
    when the capability is closed or the language has no alignment wiring)."""
    lesson = _lesson([_natural(_phrase("snø", source_word="snømann", syllable_span=(0, 1)))])
    cost = _price(
        [lesson],
        planner=None,
        syllabify_fn=lambda word: ["snø", "mann"],
        slicer_enabled=False,
        cache_dir=tmp_path / "cache",
    )

    assert cost.slicer.distinct == 0
    assert cost.slicer.misses == 0
    assert cost.phrase.misses == 1  # the chunk's own synthesis is still priced


# ---------------------------------------------------------------------------
# The Tier B control pair, replicated synthetically with one plain phrase: the
# same tree priced twice, differing only in cache content. A script reporting
# the same thing for both is broken, and so is one that always reports the cold
# number. The cache file lives at the ADAPTER's own _cache_path — the only
# address space that decides hit-vs-miss; content is irrelevant, .exists() is
# the whole test.
# ---------------------------------------------------------------------------


def test_cache_control_pair_cold_vs_warm(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    lesson = _lesson([_natural(_phrase("Hei"))])

    cold = _price([lesson], planner=None, cache_dir=cache_dir)
    assert cold.phrase == LegStats(distinct=1, hits=0, misses=1, billable_chars=33)

    tts = AzureTTSService(cache_dir=cache_dir)
    cached = tts._cache_path("Hei", FINN, "+0%", None, TARGET_LOCALE)
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(b"x")  # whatever the adapter would have written; .exists() decides

    warm = _price([lesson], planner=None, cache_dir=cache_dir)
    assert warm.phrase == LegStats(distinct=1, hits=1, misses=0, billable_chars=0)


# ---------------------------------------------------------------------------
# _print_report — the human-readable shape: one line per leg plus a TOTAL, then
# the monthly-allowance context.
# ---------------------------------------------------------------------------


def test_print_report_shapes(capsys, tmp_path: Path) -> None:
    lesson = Lesson(title="A test lesson", language_code="no", sections=[])
    cost = RenderCost(
        phrase=LegStats(distinct=2, hits=1, misses=1, billable_chars=96),
        slicer=LegStats(distinct=3, hits=3, misses=0, billable_chars=0),
    )
    _print_report([lesson], tmp_path, cost)
    out = capsys.readouterr().out

    assert out.splitlines() == [
        "scope\ttitle: A test lesson",
        f"cache_dir\t{tmp_path}",
        "phrase_leg\tdistinct=2\thits=1\tmisses=1\tbillable=96",
        "slicer_leg\tdistinct=3\thits=3\tmisses=0\tbillable=0",
        "TOTAL\tdistinct=5\thits=4\tmisses=1\tbillable=96",
        "monthly_allowance\t500000\tshare=0.0%",
    ]


def test_print_report_many_lessons_scope_line(capsys, tmp_path: Path) -> None:
    lessons = [Lesson(title=f"Lesson {i}", language_code="no", sections=[]) for i in range(4)]
    _print_report(lessons, tmp_path, RenderCost(LegStats.empty(), LegStats.empty()))
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "scope\t4 lessons"


# ---------------------------------------------------------------------------
# main() end-to-end. conftest pins settings.database_urls / database_url, so
# resolve_db_path("no", settings) — the SAME call main() makes — points at a
# per-test tmp sqlite. The seeded lessons carry no provenance fields, so no
# plan_chunk / syllabify call ever fires regardless of alignment_installed().
# Every invocation passes --cache-dir so the REAL ~/.tunatale/tts-cache is
# never read or written.
# ---------------------------------------------------------------------------


def _seed(lesson: Lesson, lesson_id: str = "lesson-1") -> None:
    store = ContentStore(resolve_db_path("no", settings))
    try:
        store.save_lesson(lesson_id, "curriculum-1", 1, lesson)
    finally:
        store.close()


def test_main_prices_seeded_lesson_by_id(capsys, tmp_path: Path) -> None:
    _seed(_lesson([_natural(_phrase("Hei"))]))
    rc = main(
        [
            "--language",
            "no",
            "--lesson",
            "lesson-1",
            "--cache-dir",
            str(tmp_path / "cache"),
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.err == ""
    assert "scope\ttitle: A test lesson" in captured.out
    assert "phrase_leg\tdistinct=1\thits=0\tmisses=1\tbillable=33" in captured.out
    assert "slicer_leg\tdistinct=0\thits=0\tmisses=0\tbillable=0" in captured.out
    assert "TOTAL\tdistinct=1\thits=0\tmisses=1\tbillable=33" in captured.out


def test_main_all_prices_every_stored_lesson(capsys, tmp_path: Path) -> None:
    _seed(_lesson([_natural(_phrase("Hei"))]), lesson_id="lesson-1")
    _seed(_lesson([_natural(_phrase("Hei"))]), lesson_id="lesson-2")
    rc = main(["--language", "no", "--all", "--cache-dir", str(tmp_path / "cache")])
    captured = capsys.readouterr()
    assert rc == 0
    # _print_report names up to 3 lessons by title; only beyond 3 does it print
    # "N lessons" (exercised by test_print_report_many_lessons_scope_line).
    assert "scope\ttitle: A test lesson, title: A test lesson" in captured.out
    # The two lessons' identical 5-tuples dedupe into one cold request.
    assert "TOTAL\tdistinct=1\thits=0\tmisses=1\tbillable=33" in captured.out


def test_main_no_lessons_returns_1(capsys, tmp_path: Path) -> None:
    rc = main(["--language", "no", "--all", "--cache-dir", str(tmp_path / "cache")])
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert "no lessons to price for language 'no'" in captured.err


def test_main_unknown_lesson_id_returns_1(capsys, tmp_path: Path) -> None:
    rc = main(
        [
            "--language",
            "no",
            "--lesson",
            "does-not-exist",
            "--cache-dir",
            str(tmp_path / "cache"),
        ]
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert "no such lesson: does-not-exist" in captured.err


def test_main_prices_named_foreign_lesson_with_note(capsys, tmp_path: Path) -> None:
    """A named lesson of another language is priced as asked but called out, so
    a mis-typed id cannot silently report another language's cost."""
    store = ContentStore(resolve_db_path("no", settings))
    try:
        store.save_lesson(
            "en-lesson",
            "curriculum-1",
            1,
            Lesson(
                title="An English lesson",
                language_code="en",
                sections=[Section(SectionType.NATURAL_SPEED, [Phrase("Hello", FINN, "en")])],
            ),
        )
    finally:
        store.close()
    rc = main(
        [
            "--language",
            "no",
            "--lesson",
            "en-lesson",
            "--cache-dir",
            str(tmp_path / "cache"),
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert "note: en-lesson is 'en', not 'no'; pricing it anyway" in captured.err
    assert "scope\ttitle: An English lesson" in captured.out


# ---------------------------------------------------------------------------
# Gemini keys (brief-u8nz.12). The stubs above are reused AS IS — only the
# language code and the voice ids change — because the property under test is
# that the same five rules produce a different UNIT for a different provider,
# not that a second code path exists.
#
# Every number below is the brief's own oracle. They are NOT derivable by reading
# the script: chars=14 is len("Maayong buntag"), and 350/11 is that length at
# 11 chars/sec and 25 tokens/sec — the estimate's inputs, asserted as a value so
# a change to any of the three constants fails here rather than silently
# re-pricing every Cebuano render in the world.
# ---------------------------------------------------------------------------


class FixedIPAPlanner:
    """A planner returning one fixed reading, as ``RecordingPlanner`` does.

    Copied from ``RecordingPlanner`` rather than imported: it returns a DIFFERENT
    reading, and the point of the shared shape is that no test needs to know how
    ``plan_chunk`` is reached.
    """

    def plan_chunk(self, source_word, syllable_span, upos=None, chunk_text=None):
        return "ˈbuntag"


def _ceb_phrase(text: str, **kwargs) -> Phrase:
    return Phrase(text, KORE, "ceb", **kwargs)


def _price_ceb(
    lessons: list[Lesson],
    *,
    planner=None,
    cache_dir: Path,
    syllabify_fn=None,
    slicer_enabled: bool = False,
) -> RenderCost:
    """price_lessons on a Cebuano scope. Same injected resolvers as ``_price``."""
    return price_lessons(
        lessons,
        language_code="ceb",
        preprocessor=_PASS_THROUGH,
        planner=planner,
        target_locale="ceb-PH",
        syllabify_fn=syllabify_fn,
        slicer_enabled=slicer_enabled,
        parent_rate=PARENT_RATE,
        slow_word_fn=None,
        cache_dir=cache_dir,
    )


def _ceb_lesson(*phrases: Phrase) -> Lesson:
    return Lesson(title="A Cebuano lesson", language_code="ceb", sections=[_natural(*phrases)])


def test_a_gemini_key_is_priced_in_its_own_unit_and_leaves_azure_at_zero(tmp_path: Path) -> None:
    """Oracle 1. The discriminator: 14 Azure characters would be a wrong answer
    here, and so would the SAME 14 in the Gemini leg at the wrong magnitude."""
    cost = _price_ceb([_ceb_lesson(_ceb_phrase("Maayong buntag"))], cache_dir=tmp_path / "cache")

    assert cost.gemini_phrase.distinct == 1
    assert cost.gemini_phrase.misses == 1
    assert cost.gemini_phrase.chars == 14  # len("Maayong buntag"), NOT a billable body
    assert cost.gemini_phrase.audio_tokens == pytest.approx(350 / 11)  # 14/11 * 25 at rate 1.0
    assert cost.gemini_slicer.distinct == 0
    # Nothing reached Azure, so the Azure legs are empty and the F0 allowance
    # line reads share=0.0% for a render that costs real money at the other
    # provider. That is why the Gemini block is printed separately.
    assert cost.phrase == LegStats.empty()
    assert cost.slicer == LegStats.empty()
    assert cost.billable_chars == 0


def test_the_gemini_estimate_follows_the_speaking_rate(tmp_path: Path) -> None:
    """Oracle 2. Same 14 characters, spoken 20% slower, so MORE audio and more
    tokens: 14/11/0.8*25 = 437.5/11. A rate-blind estimate reports both as equal."""
    cost = _price_ceb([_ceb_lesson(_ceb_phrase("Maayong buntag", rate="-20%"))], cache_dir=tmp_path / "cache")

    assert cost.gemini_phrase.chars == 14  # chars is the TEXT, unaffected by rate
    assert cost.gemini_phrase.audio_tokens == pytest.approx(437.5 / 11)
    assert cost.gemini_phrase.audio_tokens > 350 / 11


def test_the_two_providers_are_counted_in_separate_legs(tmp_path: Path) -> None:
    """Oracle 3. An English narrator line beside a Cebuano one, one provider
    each: the Azure leg is unchanged at its own measured billable (72) and the
    Gemini leg is untouched by its presence."""
    cost = _price_ceb(
        [
            _ceb_lesson(
                _ceb_phrase("Maayong buntag"),
                Phrase("Good morning", EMMA, "en"),  # Multilingual: wrapped in <lang en-US>
            )
        ],
        cache_dir=tmp_path / "cache",
    )

    assert cost.phrase.distinct == 1
    assert cost.phrase.misses == 1
    assert cost.phrase.billable_chars == 72
    assert cost.phrase.billable_chars == len(AzureTTSService._billable_body("Good morning", EMMA, "+0%", None, "en-US"))
    # Identical to Oracle 1: the Azure leg did not absorb the Cebuano key.
    assert cost.gemini_phrase.chars == 14
    assert cost.gemini_phrase.audio_tokens == pytest.approx(350 / 11)


def test_a_gemini_cache_hit_costs_nothing(tmp_path: Path) -> None:
    """Oracle 4. The file exists at the ADAPTER's own path, so it is a hit and
    the leg reports zero everything — the request that would be sent is not
    sent, exactly as in the Azure leg."""
    cache_dir = tmp_path / "cache"
    lesson = _ceb_lesson(_ceb_phrase("Maayong buntag"))

    cold = _price_ceb([lesson], cache_dir=cache_dir)
    assert cold.gemini_phrase.misses == 1

    gemini = GeminiTTSService(cache_dir=cache_dir)
    cached = gemini._cache_path("Maayong buntag", KORE, "+0%", None)
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(b"x")

    warm = _price_ceb([lesson], cache_dir=cache_dir)
    assert warm.gemini_phrase.distinct == 1
    assert warm.gemini_phrase.hits == 1
    assert warm.gemini_phrase.misses == 0
    assert warm.gemini_phrase.chars == 0
    assert warm.gemini_phrase.audio_tokens == 0


def test_a_gemini_key_is_not_served_by_an_azure_cache_file(tmp_path: Path) -> None:
    """Oracle 5. The two adapters share one directory, so the provider
    discrimination has to be INSIDE the file name. A Gemini voice priced against
    Azure's address space would report a hit here, and the render would then
    send a request the report said it would not."""
    cache_dir = tmp_path / "cache"
    azure = AzureTTSService(cache_dir=cache_dir)
    cached = azure._cache_path("Maayong buntag", KORE, "+0%", None, "ceb-PH")
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(b"x")

    cost = _price_ceb([_ceb_lesson(_ceb_phrase("Maayong buntag"))], cache_dir=cache_dir)
    assert cost.gemini_phrase.hits == 0
    assert cost.gemini_phrase.misses == 1


def test_a_gemini_slicer_parent_is_priced_in_the_gemini_slicer_leg(tmp_path: Path) -> None:
    """A parent word is rendered by the adapter that owns its voice, so a
    Cebuano parent's render is a Gemini request — and it is at the slicer's
    PARENT_RATE, not the chunk's, which is what makes the two legs' rates differ.

    The gate is the control: with slicing off the same phrase has no parent at
    all, so a leg that counted it anyway would be wrong twice over.
    """
    cache_dir = tmp_path / "cache"
    phrase = _ceb_phrase("buntag", source_word="buntag", syllable_span=(0, 2))
    off = _price_ceb([_ceb_lesson(phrase)], cache_dir=cache_dir)
    assert off.gemini_slicer == GeminiLegStats.empty()

    on = _price_ceb(
        [_ceb_lesson(phrase)],
        cache_dir=cache_dir,
        syllabify_fn=lambda word: ["bun", "tag"],
        slicer_enabled=True,
    )
    assert on.gemini_slicer.distinct == 1
    assert on.gemini_slicer.misses == 1
    assert on.gemini_slicer.chars == len("buntag")  # the WHOLE parent word
    # 6/11/0.6*25 at PARENT_RATE (-40% -> 0.6). A chunk-rate estimate would say
    # 6/11*25 instead, under-reporting a slower render by 40%.
    assert on.gemini_slicer.audio_tokens == pytest.approx(6 / 11 / 0.6 * 25)
    # The chunk's own synthesis is priced too, in the Gemini PHRASE leg — the
    # two are additional requests, not alternatives (the same shape the Azure
    # legs have).
    assert on.gemini_phrase.distinct == 1
    assert on.gemini_phrase.chars == len("buntag")
    assert on.phrase.distinct == 0
    assert on.billable_chars == 0


def test_a_gemini_phrase_with_planned_phonemes_is_a_hit_only_with_its_ipa(tmp_path: Path) -> None:
    """Oracle 6. The IPA is part of the Gemini cache key — the fragment was
    rendered FROM a prompt, and a file named for the bare text would be a
    different request. So a file touched at ipa=None is a MISS and the same
    file touched at the planned IPA is a HIT.

    This is the case that makes the leg's hit test a function of the planner at
    all: without the IPA in the key, planning a reading would silently change
    which cached audio a render reuses.
    """
    cache_dir = tmp_path / "cache"
    lesson = _ceb_lesson(_ceb_phrase("buntag", source_word="buntag", syllable_span=(0, 1)))
    gemini = GeminiTTSService(cache_dir=cache_dir)

    # Warm the PLAIN key: a file at ipa=None. The planned reading is a different
    # request, so this must not be mistaken for it.
    plain = gemini._cache_path("buntag", KORE, "+0%", None)
    plain.parent.mkdir(parents=True, exist_ok=True)
    plain.write_bytes(b"x")
    still_missed = _price_ceb([lesson], planner=FixedIPAPlanner(), cache_dir=cache_dir)
    assert still_missed.gemini_phrase.misses == 1
    assert still_missed.gemini_phrase.hits == 0

    # Now the key the render would actually write.
    prompted = gemini._cache_path("buntag", KORE, "+0%", "ˈbuntag")
    prompted.parent.mkdir(parents=True, exist_ok=True)
    prompted.write_bytes(b"x")
    hit = _price_ceb([lesson], planner=FixedIPAPlanner(), cache_dir=cache_dir)
    assert hit.gemini_phrase.hits == 1
    assert hit.gemini_phrase.misses == 0
    assert hit.gemini_phrase.chars == 0
    assert hit.gemini_phrase.audio_tokens == 0


def test_a_gemini_voice_id_naming_no_provider_raises(tmp_path: Path) -> None:
    """Oracle 8. An unroutable id is a registry bug and must be refused by the
    report too — a cost report that priced it would be the last place the bug
    surfaced, after the money."""
    lesson = _ceb_lesson(Phrase("Maayong buntag", "xx-XX-FooBar", "ceb"))
    with pytest.raises(ValueError, match="xx-XX-FooBar"):
        _price_ceb([lesson], cache_dir=tmp_path / "cache")


def test_identical_gemini_phrases_dedupe_to_one_key(tmp_path: Path) -> None:
    """Oracle 7. Two Cebuano phrases with the same 5-tuple are one cache file
    and one request, in this leg exactly as in the Azure ones."""
    cost = _price_ceb(
        [
            _ceb_lesson(_ceb_phrase("Maayong buntag")),
            Lesson(title="Another", language_code="ceb", sections=[_natural(_ceb_phrase("Maayong buntag"))]),
        ],
        cache_dir=tmp_path / "cache",
    )
    assert cost.gemini_phrase.distinct == 1
    assert cost.gemini_phrase.misses == 1
    assert cost.gemini_phrase.chars == 14


def test_gemini_keys_differing_only_in_locale_are_one_request(tmp_path: Path) -> None:
    """Two renderer keys that differ only in ``speak_locale`` (one phrase tagged
    Cebuano, one not) are two 5-tuples but ONE Gemini file, because this adapter
    ignores the locale. Counting them twice would price a request never sent."""
    cost = _price_ceb(
        [_ceb_lesson(_ceb_phrase("Maayong buntag"), Phrase("Maayong buntag", KORE, "en"))],
        cache_dir=tmp_path / "cache",
    )
    assert cost.gemini_phrase.distinct == 1
    assert cost.gemini_phrase.misses == 1
    assert cost.gemini_phrase.chars == 14


def test_print_report_appends_the_gemini_block(capsys, tmp_path: Path) -> None:
    """Oracle 9. The exact line, including the rounding of 350/11 to 32 and the
    dollars from the UNROUNDED tokens (31.818.. -> 0.0003)."""
    lesson = _ceb_lesson(_ceb_phrase("Maayong buntag"))
    cost = _price_ceb([lesson], cache_dir=tmp_path / "cache")
    _print_report([lesson], tmp_path / "cache", cost)
    out = capsys.readouterr().out

    assert "gemini_phrase_leg\tdistinct=1\thits=0\tmisses=1\tchars=14\taudio_tokens=32" in out
    assert "gemini_slicer_leg\tdistinct=0\thits=0\tmisses=0\tchars=0\taudio_tokens=0" in out
    assert "gemini_TOTAL\tdistinct=1\thits=0\tmisses=1\tchars=14\taudio_tokens=32\tusd=0.0003" in out
    # Azure's own lines are still there, and still report nothing: a Cebuano
    # render's Azure cost really is zero.
    assert "TOTAL\tdistinct=0\thits=0\tmisses=0\tbillable=0" in out
    assert "monthly_allowance\t500000\tshare=0.0%" in out
    # The block comes AFTER the allowance line, so the F0 story is told first.
    assert out.index("monthly_allowance") < out.index("gemini_TOTAL")


def test_print_report_says_nothing_about_gemini_when_there_is_none(capsys, tmp_path: Path) -> None:
    """Oracle 10, and the byte-identity requirement: an all-Azure report must
    not gain a single character. A 'gemini: 0' line on a Norwegian render is
    noise a reader has to learn to ignore."""
    lesson = _lesson([_natural(_phrase("Hei"))])
    cost = _price([lesson], cache_dir=tmp_path / "cache")
    _print_report([lesson], tmp_path / "cache", cost)
    out = capsys.readouterr().out

    assert "gemini" not in out
    assert out.splitlines()[-1] == "monthly_allowance\t500000\tshare=0.0%"


# ---------------------------------------------------------------------------
# Enunciated lines (tunatale-tyfk). The renderer cuts a line into words and the
# adapters pause between them; the report has to derive the SAME key and, for
# Azure, count the SAME body, or it quotes a render that is not the one sent.
# The breaks are not small change: a five-word line more than doubles.
# ---------------------------------------------------------------------------


def _slow(*phrases: Phrase, section_type: SectionType = SectionType.SLOW_SPEED) -> Section:
    return Section(section_type, list(phrases))


def test_an_enunciated_line_is_its_own_key_and_bills_its_breaks(tmp_path: Path) -> None:
    """Same text, voice and rate as the natural line, and still two requests.

    Natural: ``<prosody rate="+0%">Hei du</prosody>`` = 36. Enunciated: the same
    with one 21-character ``<break time="450ms"/>`` after the first word = 57.
    """
    cost = _price([_lesson([_natural(_phrase("Hei du")), _slow(_phrase("Hei du"))])], cache_dir=tmp_path / "cache")

    assert cost.phrase.distinct == 2
    assert cost.phrase.misses == 2
    assert cost.phrase.billable_chars == 36 + 57


def test_a_one_word_enunciated_line_is_the_natural_lines_key(tmp_path: Path) -> None:
    """Nothing to separate, so the renderer sends nothing new and neither may this."""
    cost = _price([_lesson([_natural(_phrase("Hei")), _slow(_phrase("Hei"))])], cache_dir=tmp_path / "cache")

    assert cost.phrase.distinct == 1
    assert cost.phrase.billable_chars == 33


def test_an_english_line_in_an_enunciated_section_is_priced_plain(tmp_path: Path) -> None:
    """Only the target language is enunciated. The English line is the request
    its natural-speed twin already is: one key between them, and no break in it
    (30 of wrapper, 12 of text, and the 30-character ``<lang>`` an English line
    on a Norwegian voice has always carried)."""
    english = Phrase("Good morning", FINN, "en")

    cost = _price([_lesson([_natural(english), _slow(english)])], cache_dir=tmp_path / "cache")

    assert cost.phrase.distinct == 1
    assert cost.phrase.billable_chars == 72


def test_the_languages_cut_is_priced_as_the_short_break_it_becomes(tmp_path: Path) -> None:
    """``fly<break time="150ms"/>plassen<break time="450ms"/> er`` in the
    30-character prosody wrapper: 3 + 21 + 7 + 21 + 1 + 2 = 55, + 30 = 85. An
    injected resolver, like the others: without it the compound is priced whole."""
    lesson = _lesson([_slow(_phrase("flyplassen er"))])
    cut = {"flyplassen": "fly, plassen"}

    whole = _price([lesson], cache_dir=tmp_path / "cache")
    split = _price([lesson], slow_word_fn=lambda word: cut.get(word, word), cache_dir=tmp_path / "cache")

    assert whole.phrase.billable_chars == 30 + len("flyplassen") + 21 + 1 + len("er")
    assert split.phrase.billable_chars == 85


def test_a_line_stored_in_the_old_notation_is_the_same_key_as_the_natural_one(tmp_path: Path) -> None:
    """A lesson stored before the change and one stored after say the same
    thing, so across a curriculum they are one request, not two."""
    cost = _price(
        [
            _lesson([_slow(_phrase("Hei ... du"))]),
            _lesson([_slow(_phrase("Hei du"), section_type=SectionType.SLOW_TRANSLATED)]),
        ],
        cache_dir=tmp_path / "cache",
    )

    assert cost.phrase.distinct == 1
    assert cost.phrase.billable_chars == 57


def test_an_enunciated_line_is_a_hit_only_on_its_own_clip(tmp_path: Path) -> None:
    """The natural clip of the same line is in the cache of every lesson already
    rendered. It must not read as a hit, or a re-render is quoted as free."""
    cache_dir = tmp_path / "cache"
    lesson = _lesson([_slow(_phrase("Hei du"))])
    tts = AzureTTSService(cache_dir=cache_dir, key="k", region="r")

    natural = tts._cache_path("Hei du", FINN, "+0%", None, TARGET_LOCALE)
    natural.parent.mkdir(parents=True, exist_ok=True)
    natural.write_bytes(b"x")
    assert _price([lesson], cache_dir=cache_dir).phrase.misses == 1

    tts._cache_path("Hei du", FINN, "+0%", None, TARGET_LOCALE, (("Hei",), ("du",))).write_bytes(b"x")
    warm = _price([lesson], cache_dir=cache_dir)
    assert (warm.phrase.hits, warm.phrase.misses, warm.phrase.billable_chars) == (1, 0, 0)


def test_collect_keys_carries_the_cut_for_a_caller_that_addresses_a_clip() -> None:
    keys = collect_keys(
        [_lesson([_slow(_phrase("Hei ... du"))])],
        language_code="no",
        preprocessor=_PASS_THROUGH,
        planner=None,
        target_locale=TARGET_LOCALE,
        syllabify_fn=None,
        slicer_enabled=False,
        parent_rate=PARENT_RATE,
        slow_word_fn=None,
    )

    assert list(keys.phrase.values()) == [
        ("Hei du", FINN, "+0%", None, TARGET_LOCALE, (("Hei",), ("du",)), False, None, None, None, None, None)
    ]


_CEB_LINE = "Buntag sa Jimenez. Naglakaw si Paul."
# An Enunciated line's words are run together (synth_plan), so no syllable breaks here.
_CEB_LINE_IPA = "buntaɡ sa himɛnɛs. naɡlakaw si pol."


def _price_ceb_line(cache_dir: Path) -> RenderCost:
    from app.languages import get_phoneme_planner

    lesson = Lesson(title="A Cebuano lesson", language_code="ceb", sections=[_slow(_ceb_phrase(_CEB_LINE))])
    return _price_ceb([lesson], planner=get_phoneme_planner("ceb"), cache_dir=cache_dir)


def test_an_enunciated_gemini_line_is_priced_at_the_length_it_runs_to(tmp_path: Path) -> None:
    """Asked to stop after each word, the voice takes about twice as long over
    the line (measured 2026-10-06: 8.3 s against about 4 s at natural speed),
    and this provider bills the audio, not the text."""
    cost = _price_ceb_line(tmp_path / "cache")

    assert cost.gemini_phrase.misses == 1
    assert cost.gemini_phrase.chars == len(_CEB_LINE)
    assert cost.gemini_phrase.audio_tokens == pytest.approx(len(_CEB_LINE) / 11 * 25 * 2.1)


def test_an_enunciated_gemini_line_is_a_hit_only_on_the_clip_made_from_its_reading(tmp_path: Path) -> None:
    """The reading and the instruction are both in the file's name. The
    report's key has to arrive at the reading the RENDERER would send — through
    the real planner, names corrected and particles unstressed — or every
    Enunciated Cebuano line reads as a miss forever."""
    cache_dir = tmp_path / "cache"
    gemini = GeminiTTSService(cache_dir=cache_dir)
    for wrong in (
        gemini._cache_path(_CEB_LINE, KORE, "+0%"),
        gemini._cache_path(_CEB_LINE, KORE, "+0%", _CEB_LINE_IPA),
        gemini._cache_path(_CEB_LINE, KORE, "+0%", None, True),
    ):
        wrong.parent.mkdir(parents=True, exist_ok=True)
        wrong.write_bytes(b"x")
    assert _price_ceb_line(cache_dir).gemini_phrase.misses == 1

    gemini._cache_path(_CEB_LINE, KORE, "+0%", _CEB_LINE_IPA, True).write_bytes(b"x")
    warm = _price_ceb_line(cache_dir)
    assert (warm.gemini_phrase.hits, warm.gemini_phrase.misses, warm.gemini_phrase.audio_tokens) == (1, 0, 0)


def _total_misses(out: str) -> int:
    (line,) = [ln for ln in out.splitlines() if ln.startswith("TOTAL\t")]
    return int(line.split("misses=")[1].split("\t")[0])


def test_main_prices_a_card_lists_parts(capsys, tmp_path: Path) -> None:
    """tegj.28 review F1: the script prices what a whole render draws, the list's parts included,
    so it agrees with ``estimate_render``. Control: the same lesson with no card list."""
    from tests.test_card_part_takes import _lesson as parted

    bare = parted()
    bare.generation_metadata = {}
    _seed(parted(), lesson_id="parted")
    _seed(bare, lesson_id="bare")
    cache = str(tmp_path / "cache")

    main(["--language", "no", "--lesson", "parted", "--cache-dir", cache])
    with_parts = _total_misses(capsys.readouterr().out)
    main(["--language", "no", "--lesson", "bare", "--cache-dir", cache])
    without = _total_misses(capsys.readouterr().out)

    assert with_parts - without == 2
