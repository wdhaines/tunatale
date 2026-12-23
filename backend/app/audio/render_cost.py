"""Price a render in Azure-billable characters before it runs.

The pricing core, shared by ``scripts/report_render_cost.py`` (the tracked
instrument AGENTS.md requires before any TTS render) and the in-app
"Re-render audio" estimate (tunatale-9paa). Moved here unchanged from the script
so the two can never disagree; the script's docstring explains every rule.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

from app.audio import gemini38_tts, gemini_tts
from app.audio.azure_tts import AzureTTSService
from app.audio.gemini38_tts import Gemini38TTSService, Planned
from app.audio.gemini_tts import GeminiTTSService, enunciates, resolve_ipa
from app.audio.model_pin import effective_gemini_model, gemini_model_for, is_v38_model
from app.audio.ports import Enunciation, Ladder
from app.audio.preprocessing.base import TextPreprocessor
from app.audio.slicer import PARENT_RATE
from app.audio.synth_plan import MemoKey, SynthRequest, cut_marked_words, plan_section
from app.audio.tts_router import provider_for
from app.languages import (
    PhonemePlanner,
    get_language,
    get_phoneme_planner,
    get_preprocessor,
    get_slow_word,
    get_tts_locale,
)
from app.models.lesson import Lesson, Phrase, Section, SectionType, lesson_story, story_said

# The Azure F0 tier's monthly allowance. Both the report's share line and the
# reader's "is this affordable" judgement hang off this one literal.
_MONTHLY_ALLOWANCE = 500_000

# ---------------------------------------------------------------------------
# The Gemini estimate's three constants, and why this unit and not a billable
# body (see the module docstring). Each is a MEASURED or PUBLISHED number, not a
# fitted curve, and they are named so a reader can disagree with one of them
# without having to find it in an expression.
#
# _GEMINI_CHARS_PER_SECOND is speaking RATE — characters of Cebuano audio per
# second at speakingRate 1.0, measured on real renders rather than assumed from
# a language. It is the only measured number here and the only one worth
# re-measuring: it moves the whole estimate proportionally, and the pace it was
# measured at is Cebuano, so a different language's rate estimate is as wrong as
# this one is for a different voice. It lives with the adapter
# (``gemini_tts.CHARS_PER_SECOND``), whose repeat guard reads the same number.
# ---------------------------------------------------------------------------
_GEMINI_CHARS_PER_SECOND = gemini_tts.CHARS_PER_SECOND
_GEMINI_AUDIO_TOKENS_PER_SECOND = 25.0
_GEMINI_USD_PER_MILLION_AUDIO_TOKENS = 10.0  # gemini-2.5-flash-tts on Cloud TTS
# gemini-3.8-flash-tts on Vertex (tunatale-tegj.5, design § 2.5): audio at $9 per
# 1M tokens until the date below, $18 from it; the text tokens the research
# scripts billed, at 4 characters a token; and round 5's 1.1 s of pause per
# ladder piece (its draw.py estimate), on top of the speech.
_GEMINI38_USD_PER_MILLION_AUDIO_TOKENS = 9.0
_GEMINI38_USD_PER_MILLION_AUDIO_TOKENS_FROM = (date(2027, 1, 1), 18.0)
_GEMINI38_USD_PER_MILLION_TEXT_TOKENS = 0.50
_GEMINI38_CHARS_PER_TEXT_TOKEN = 4
_GEMINI38_LADDER_PAUSE_SECONDS = 1.1
# A lone request's billed seconds: (edge silence, seconds per character spoken),
# fit on the research rounds' billed audio tokens at 25 a second (review F4,
# findings-review-2026-12-14: line round 2 D n=30, piece R3-piece n=60, fragment
# R3-frag n=87, stress ST-MN n=29). The speech pace alone priced them 1.4-3.1x low.
# Re-measured on the live lessons' kept clips (tunatale-tegj.6, 2026-12-23), predicted over actual seconds:
# line 0.996 (n=849), piece 0.974 (908): unchanged. A fragment was 1.18 (82, all drill steps but one in Charon's
# voice), so it is re-fit on them, 1.02 on the half the fit did not see; on R3-frag's own takes (Kore) it
# is 0.80. Stress was 1.10 (39, 38 of them Charon's) and stays: its fit is Kore's, who says the word cards.
_GEMINI38_BILLED_FIT = {
    "line": (0.51, 0.0856),
    "piece": (0.69, 0.0840),
    "fragment": (0.91, 0.0459),
    "stress": (0.91, 0.0710),
}


def gemini38_billed_seconds(request: Planned) -> float:
    """The audio seconds one 3.8 request bills: a ladder's speech and pauses, else its kind's fit."""
    if request.kind == "ladder":
        return len(request.spoken) / gemini38_tts.CHARS_PER_SECOND + _GEMINI38_LADDER_PAUSE_SECONDS * request.pieces
    kind = "fragment" if request.kind == "piece" and len(request.sent.split()) > 1 else request.kind
    overhead, per_char = _GEMINI38_BILLED_FIT[kind]
    return overhead + per_char * len(request.spoken)


def gemini38_usd_per_million_audio_tokens(day: date) -> float:
    """What gemini-3.8-flash-tts bills per 1M audio tokens on *day*."""
    start, price = _GEMINI38_USD_PER_MILLION_AUDIO_TOKENS_FROM
    return price if day >= start else _GEMINI38_USD_PER_MILLION_AUDIO_TOKENS


# An Enunciated line is asked to stop after each word, and the audio is what
# this provider bills: the take AS SPOKEN, before its pauses are rewritten and
# its speech sped (``gemini_tts.rewrite_enunciated_take``), which is why this is
# well over the 1.4 the learner hears. Measured 2026-10-13 (tunatale-u8nz.32)
# on the wording in ``gemini_tts._ENUNCIATION_INSTRUCTION``: 51 fresh takes ran
# 2.07 times their natural-speed clips. The wording sets this number (the one
# before it ran about 1.7), so re-measure it when the sentence changes. 2.5 only:
# a 3.8 slow line is priced as the lone words it sends.
_GEMINI_ENUNCIATED_LENGTH_FACTOR = 2.1

# The value carried for a key (``synth_plan.MemoKey``, the renderer's own dedupe
# key): the same fields, phonemes in the dict form ``_cache_path`` /
# ``_billable_body`` expect. The next three are ``SynthRequest.line``,
# ``.stressed`` and ``.stress_spelling``; the last is the lesson's pinned Gemini
# model (``Lesson.gemini_model``, tunatale-tegj.4), ``None`` for an unpinned one,
# which is addressed under the adapter's own model. After it, a 3.8 lesson's
# ``.ladder`` and ``.ladder_index`` (tunatale-tegj.5), ``None`` everywhere else.
_SynthValue = tuple[
    str,
    str,
    str,
    Mapping[str, str] | None,
    str | None,
    Enunciation | None,
    bool,
    tuple[int, int] | None,
    str | None,
    str | None,
    Ladder | None,
    int | None,
]


@dataclass(frozen=True)
class LegStats:
    """One cost leg's distinct keys and their cache outcome."""

    distinct: int
    hits: int
    misses: int
    billable_chars: int

    @classmethod
    def empty(cls) -> LegStats:
        return cls(distinct=0, hits=0, misses=0, billable_chars=0)


@dataclass(frozen=True)
class GeminiLegStats:
    """One cost leg's Gemini keys, in the units that provider bills in.

    Azure reports the exact billable characters of each request. Gemini has no
    such unit to report, so this leg reports the two numbers the estimate is
    built from — the synthesized characters of the misses, and the audio tokens
    those characters predict — and the dollars follow from the second. ``chars``
    sums over MISSES only, and it is the count the token estimate is derived
    from, so it is reported rather than recomputed by a reader.
    """

    distinct: int
    hits: int
    misses: int
    chars: int
    audio_tokens: float
    # The leg's dollars: 2.5's tokens at its rate, 3.8's at the day's rate plus
    # their text tokens (the two models bill differently, so tokens alone cannot say).
    usd: float = 0.0

    @classmethod
    def empty(cls) -> GeminiLegStats:
        return cls(distinct=0, hits=0, misses=0, chars=0, audio_tokens=0.0)


@dataclass(frozen=True)
class RenderCost:
    """Both cost legs of a render, and their sum.

    The four Azure legs are the Azure-billable ones: keys are routed to a
    provider before they are counted, and a Gemini voice contributes to
    ``gemini_phrase``/``gemini_slicer`` and never to the ``*_chars`` above. The
    Gemini legs default to empty, so an all-Azure caller names only the two it
    has.
    """

    phrase: LegStats
    slicer: LegStats
    gemini_phrase: GeminiLegStats = field(default_factory=GeminiLegStats.empty)
    gemini_slicer: GeminiLegStats = field(default_factory=GeminiLegStats.empty)

    @property
    def distinct(self) -> int:
        return self.phrase.distinct + self.slicer.distinct

    @property
    def hits(self) -> int:
        return self.phrase.hits + self.slicer.hits

    @property
    def misses(self) -> int:
        return self.phrase.misses + self.slicer.misses

    @property
    def billable_chars(self) -> int:
        return self.phrase.billable_chars + self.slicer.billable_chars

    @property
    def gemini_distinct(self) -> int:
        return self.gemini_phrase.distinct + self.gemini_slicer.distinct

    @property
    def gemini_hits(self) -> int:
        return self.gemini_phrase.hits + self.gemini_slicer.hits

    @property
    def gemini_misses(self) -> int:
        return self.gemini_phrase.misses + self.gemini_slicer.misses

    @property
    def gemini_chars(self) -> int:
        return self.gemini_phrase.chars + self.gemini_slicer.chars

    @property
    def gemini_audio_tokens(self) -> float:
        """Both Gemini legs' estimated tokens, unrounded.

        The rounding happens where the number is PRINTED; anything that
        accumulates over legs must not round between them, or a many-leg render
        would drift by a token per leg.
        """
        return self.gemini_phrase.audio_tokens + self.gemini_slicer.audio_tokens

    @property
    def gemini_usd(self) -> float:
        """Both legs' dollars, each request at its own model's published rate."""
        return self.gemini_phrase.usd + self.gemini_slicer.usd


@dataclass(frozen=True)
class RenderKeys:
    """Every distinct synthesis key a scope would send, split by provider leg.

    The four dicts are the renderer keys, keyed by the renderer's own dedupe
    tuples (the six-field key for the phrase leg, ``(source_word, voice_id)`` for the
    slicer leg) and valued by the field tuple the adapters' ``_cache_path`` and
    ``_billable_body`` take. They are MUTABLE dicts on a frozen record: the
    record is a completed collection, not a value that should be edited in
    place, and freezing it keeps a caller from rebinding a leg.

    Separate from :class:`RenderCost` because it needs no cache directory — a
    caller that wants to address a key (the re-roll script) must not have to
    open a cache to do it, and a key collection that could not be built without
    one would put the address space in the wrong place.
    """

    phrase: dict[MemoKey, _SynthValue] = field(default_factory=dict)
    slicer: dict[tuple[str, str], _SynthValue] = field(default_factory=dict)
    # The Gemini legs are keyed by the lesson's model as well: the same line in two
    # lessons pinned to two models is two files (one model per lesson, tegj.4).
    gemini_phrase: dict[tuple[str | None, MemoKey], _SynthValue] = field(default_factory=dict)
    gemini_slicer: dict[tuple[str | None, str, str], _SynthValue] = field(default_factory=dict)

    @property
    def gemini_values(self) -> list[_SynthValue]:
        """Both Gemini legs' value tuples, in that order, possibly overlapping.

        A caller dedupes on the ADAPTER's key (two renderer keys can be one
        file — they differ only in what this provider ignores); listing both
        legs keeps that caller's job at the adapter, where the truth is, rather
        than hiding a dedupe behind this property.
        """
        return [*self.gemini_phrase.values(), *self.gemini_slicer.values()]

    @property
    def azure_values(self) -> list[_SynthValue]:
        """Both Azure legs' value tuples — the counterpart of ``gemini_values``."""
        return [*self.phrase.values(), *self.slicer.values()]


def _marked_word_voice(code: str) -> str | None:
    """The voice a word an English line marks is said in: the one ``build_lesson_renderer`` gives the renderer."""
    return get_language(code).key_phrase_voice


def collect_keys(
    lessons: Iterable[Lesson],
    *,
    language_code: str,
    preprocessor: TextPreprocessor,
    planner: PhonemePlanner | None,
    target_locale: str | None,
    syllabify_fn: Callable[[str], list[str] | None] | None,
    slicer_enabled: bool,
    parent_rate: str,
    slow_word_fn: Callable[[str], str] | None,
) -> RenderKeys:
    """The synthesis keys *lessons* would send: the renderer's own requests.

    What each phrase is sent as comes from ``synth_plan.plan_section``, the
    function ``LessonRenderer._synthesize_section`` calls, so the two cannot
    name different clips. What is added here is what the renderer does AFTER
    planning (the dedupe across a scope, the slicer's parent words) and the
    split by provider. NO cache is touched: a key is a function of the lessons
    and the injected resolvers alone. :func:`price_lessons` is this plus the cache
    question, and a caller that only wants to ADDRESS a key (which file is it?)
    must be able to ask without opening a cache — the address space is the
    adapter's ``_cache_path``, and it is the adapter's alone.

    All resolvers are injected so a test can stub any one of them (see the
    STAGE 1 brief). ``slicer_enabled`` is the renderer's OWN gate —
    ``build_slicers`` returns a slicer only when ``alignment_installed()`` and
    the language has ``AlignmentConfig`` wiring — and ``syllabify_fn`` is the
    same function the slicer was constructed with (``AlignmentConfig.syllabify_fn``);
    neither is restated here. ``slow_word_fn`` is the language's long-word cut
    (``get_slow_word``), the one ``build_lesson_renderer`` hands the renderer:
    an Enunciated line is keyed and billed by where its words are cut.
    """
    keys = RenderKeys()

    def locale_for(code: str) -> str | None:
        """The target locale for the scope's language, the registry's for any other.

        Rule 3: a phrase declares its own language's locale — the target locale
        for the section's language, en-US for an English line. For an en-US
        voice that changes neither the SSML nor the cache key.
        """
        return target_locale if code == language_code else get_tts_locale(code)

    for lesson in lessons:
        said = story_said(lesson_story(lesson))
        for section in lesson.sections:
            # A line that marks a word is sent as its pieces, as the renderer cuts it.
            section, _ = cut_marked_words(section, language_code, _marked_word_voice(language_code))
            # Rules 1-3, the phoneme plan and the Enunciated cut are NOT derived
            # here: ``plan_section`` is the function the renderer itself calls,
            # so what is priced is what is sent (tests/test_synth_plan_parity.py).
            requests = plan_section(
                section,
                language_code,
                preprocessor=preprocessor,
                planner=planner,
                locale_for=locale_for,
                slow_word=slow_word_fn,
                said=said,
                split_readings=is_v38_model(gemini_model_for(lesson.gemini_model, _voices(section))),
                ladders=is_v38_model(gemini_model_for(lesson.gemini_model, _voices(section))),
            )
            # Exactly as renderer.py::_synthesize_section computes it before _apply_slicing.
            # As the renderer computes it: a ladder piece is never sliced either.
            ipa_indices = {
                i for i, request in enumerate(requests) if request.phonemes is not None or request.ladder is not None
            }

            for i, (phrase, request) in enumerate(zip(section.phrases, requests, strict=True)):
                # Rule 4: dedupe by the request's own key, render-scoped (here:
                # whole scope). It is the same dedupe key for BOTH providers —
                # it is the renderer's, and the renderer is what chooses the
                # adapter. Only the PRICING splits, by the voice id's own
                # suffix: a Gemini key billed as Azure characters would be
                # wrong by two multipliers at once, and would also move the
                # Azure allowance line for a request Azure never receives.
                gemini = provider_for(phrase.voice_id) == "gemini"
                leg: dict = keys.gemini_phrase if gemini else keys.phrase
                leg.setdefault(
                    (lesson.gemini_model, request.key) if gemini else request.key,
                    (
                        request.text,
                        request.voice_id,
                        request.rate,
                        request.phonemes,
                        request.speak_locale,
                        request.enunciation,
                        request.line,
                        request.stressed,
                        request.stress_spelling,
                        lesson.gemini_model,
                        request.ladder,
                        request.ladder_index,
                    ),
                )

                # Rule 5: the slicer is a second, MUTUALLY EXCLUSIVE cost source.
                # _apply_slicing skips every phrase with planned phonemes.
                if (
                    slicer_enabled
                    and i not in ipa_indices
                    and phrase.source_word is not None
                    and phrase.syllable_span is not None
                ):
                    # _build_parent returns None WITHOUT synthesizing when the
                    # word cannot be split into >=2 syllables — the only case a
                    # provenance phrase costs nothing extra.
                    if syllabify_fn is not None:
                        syllables = syllabify_fn(phrase.source_word)
                        if syllables is None or len(syllables) < 2:
                            continue
                    # Dedupe by (source_word, voice_id), the slicer's _words memo
                    # — the renderer's key, and split by provider for the same
                    # reason the phrase leg is: the parent word is rendered by
                    # whichever adapter owns its voice, so its rate and its
                    # currency are that provider's.
                    skey = (phrase.source_word, phrase.voice_id)
                    gemini = provider_for(phrase.voice_id) == "gemini"
                    leg = keys.gemini_slicer if gemini else keys.slicer
                    leg.setdefault(
                        (lesson.gemini_model, *skey) if gemini else skey,
                        (
                            phrase.source_word,
                            phrase.voice_id,
                            parent_rate,
                            None,
                            target_locale,
                            None,
                            False,
                            None,
                            None,
                            lesson.gemini_model,
                            None,
                            None,
                        ),
                    )

    return keys


def price_lessons(
    lessons: Iterable[Lesson],
    *,
    language_code: str,
    preprocessor: TextPreprocessor,
    planner: PhonemePlanner | None,
    target_locale: str | None,
    syllabify_fn: Callable[[str], list[str] | None] | None,
    slicer_enabled: bool,
    parent_rate: str,
    slow_word_fn: Callable[[str], str] | None,
    cache_dir: Path,
    today: date | None = None,
) -> RenderCost:
    """Price *lessons* against *cache_dir*, mirroring ``_render_section``.

    Keys are deduped ACROSS all lessons in scope: identical key tuples share one
    TTS-cache key, and a cache populated mid-curriculum serves every later
    lesson, so this is the number of requests a cold render of the whole scope
    would actually send.
    """
    tts = AzureTTSService(cache_dir=cache_dir)
    # One adapter for the whole scope, for the same reason as the Azure one: the
    # cache directory is the whole address space, and this one is only ever
    # asked where a file IS, never to synthesize.
    gemini = GeminiTTSService(cache_dir=cache_dir)
    day = today if today is not None else date.today()
    keys = collect_keys(
        lessons,
        language_code=language_code,
        preprocessor=preprocessor,
        planner=planner,
        target_locale=target_locale,
        syllabify_fn=syllabify_fn,
        slicer_enabled=slicer_enabled,
        parent_rate=parent_rate,
        slow_word_fn=slow_word_fn,
    )

    return RenderCost(
        phrase=_leg_stats(keys.phrase, tts),
        slicer=_leg_stats(keys.slicer, tts),
        gemini_phrase=_gemini_leg_stats(keys.gemini_phrase, gemini, today=day),
        gemini_slicer=_gemini_leg_stats(keys.gemini_slicer, gemini, today=day),
    )


def gemini_cache_path(gemini: GeminiTTSService, value: _SynthValue) -> Path:
    """The file one Gemini key IS, in the adapter's own address space.

    The ``resolve_ipa`` + ``_cache_path`` pair, and nothing else: the IPA is part
    of the file's name, so a key cannot be addressed without it, and a plain
    file cannot answer which prompt produced it. It is public because two
    callers must agree on this path to the byte — the cost report, which
    decides hit-vs-miss without writing, and the re-roll script, which must
    never recompute a digest by hand (a hand-rolled digest is a silent miss,
    and a silent miss here is a clip that is evicted from nowhere).

    The stress is dropped here for the same reason the ``speak_locale`` is: this
    provider accepts the argument and ignores it, so a span cannot change the
    file — passing it on would split one file into two.

    A named syllable is the adapter's rule copied: kept for a word said on its
    own, and then it REPLACES the reading in the file's name.
    """
    text, voice_id, rate, phonemes, _speak_locale, enunciation, line, _stressed, spelling, model, *_ladder = value
    ipa, _phrase = resolve_ipa(text, phonemes, enunciation, line)
    enunciated = enunciates(enunciation)
    stress = spelling if spelling is not None and not (enunciated or line) else None
    if stress is not None:
        ipa = None
    return gemini._cache_path(text, voice_id, rate, ipa, enunciated, stress, model=model)


def gemini_files(gemini: GeminiTTSService, value: _SynthValue) -> list[tuple[Path, tuple[Path, ...], str]]:
    """Each request one Gemini key makes: (its identity, the files it writes, what it says).

    A 2.5 key is one file (:func:`gemini_cache_path`). A 3.8 key is the
    requests :meth:`Gemini38TTSService.planned` names: a ladder is one request
    whose files are all its cut pieces, a slow line one per distinct word. The
    re-roll script evicts by this, so a ladder piece takes its whole ladder with
    it (the owner's consistency rule, round 3) and a word's take goes from every
    line that says it.
    """
    text, voice_id, _rate, phonemes, _locale, enunciation, line, _stressed, spelling, model, ladder, _i = value
    if not is_v38_model(effective_gemini_model(model)):
        path = gemini_cache_path(gemini, value)
        return [(path, (path,), text)]
    adapter = Gemini38TTSService(cache_dir=gemini._cache_dir, model=model)
    planned = adapter.planned(
        text, voice_id, phonemes=phonemes, enunciation=enunciation, line=line, stress_spelling=spelling, ladder=ladder
    )
    return [(p.path, p.files, p.spoken) for p in planned]


def _leg_stats(keys: Mapping[object, _SynthValue], tts: AzureTTSService) -> LegStats:
    """Hit/miss and billable characters for one leg's distinct keys.

    A hit is ``AzureTTSService._cache_path(...).exists()`` — the adapter's OWN
    key, which is the only address space that decides hit-vs-miss — and only
    misses sum ``len(_billable_body(...))``: a hit makes no Azure request.
    """
    hits = misses = 0
    billable = 0
    for text, voice_id, rate, phonemes, speak_locale, enunciation, _line, stressed, *_rest in keys.values():
        if tts._cache_path(text, voice_id, rate, phonemes, speak_locale, enunciation, stressed).exists():
            hits += 1
        else:
            misses += 1
            billable += len(
                AzureTTSService._billable_body(text, voice_id, rate, phonemes, speak_locale, enunciation, stressed)
            )
    return LegStats(distinct=len(keys), hits=hits, misses=misses, billable_chars=billable)


def _gemini_leg_stats(keys: Mapping[object, _SynthValue], gemini: GeminiTTSService, *, today: date) -> GeminiLegStats:
    """Hit/miss, miss characters and estimated audio tokens for one Gemini leg.

    A hit is ``GeminiTTSService._cache_path(...).exists()`` — the adapter's OWN
    key, which is the only address space that decides hit-vs-miss — and only
    misses cost anything. The IPA is the adapter's too (``resolve_ipa``), because
    it is part of the file's name and a plain file cannot answer a prompt.

    ``speak_locale`` is NOT in this key and that is the adapter's own shape, not
    an omission: this provider accepts the argument and ignores it, so a locale
    cannot change the file. Passing it would invent a request the render never
    makes and split one file into two.
    """
    hits = misses = chars = 0
    audio_tokens = 0.0
    # Two renderer keys that differ only in what this provider ignores (the
    # locale, a mapping that resolves to the same IPA, a stress span it never
    # speaks) are ONE file and one request, so the leg dedupes again on the
    # adapter's own key.
    files: set[Path] = set()
    v38_tokens = v38_usd = 0.0
    v38: dict[str, Gemini38TTSService] = {}
    for value in keys.values():
        text, voice_id, rate, phonemes, _speak_locale, enunciation, line, _stressed, spelling, model, ladder, _i = value
        if is_v38_model(effective_gemini_model(model)):
            adapter = v38.setdefault(model, Gemini38TTSService(cache_dir=gemini._cache_dir, model=model))
            planned = adapter.planned(
                text,
                voice_id,
                phonemes=phonemes,
                enunciation=enunciation,
                line=line,
                stress_spelling=spelling,
                ladder=ladder,
            )
            for request in planned:
                if request.path in files:
                    continue
                files.add(request.path)
                if all(f.exists() for f in request.files):
                    hits += 1
                    continue
                misses += 1
                chars += len(request.spoken)
                tokens = gemini38_billed_seconds(request) * _GEMINI_AUDIO_TOKENS_PER_SECOND
                v38_tokens += tokens
                v38_usd += tokens / 1_000_000 * gemini38_usd_per_million_audio_tokens(today) + (
                    (len(request.sent) + len(request.style))
                    / _GEMINI38_CHARS_PER_TEXT_TOKEN
                    / 1_000_000
                    * _GEMINI38_USD_PER_MILLION_TEXT_TOKENS
                )
            continue
        path = gemini_cache_path(gemini, value)
        if path in files:
            continue
        files.add(path)
        if path.exists():
            hits += 1
            continue
        misses += 1
        chars += len(text)
        # The SENTENCE is what the provider bills, never the IPA that rides a
        # prompt alongside it. Text length becomes AUDIO SECONDS through the
        # measured speaking rate, and seconds become tokens through the token
        # rate; a rate above 1.0 buys fewer seconds for the same characters, so
        # the speaking rate divides. A line the voice is asked to pause in
        # runs longer for the same characters, so that multiplies.
        audio_tokens += (
            len(text)
            / _GEMINI_CHARS_PER_SECOND
            / gemini_tts._speaking_rate(rate)
            * _GEMINI_AUDIO_TOKENS_PER_SECOND
            * (_GEMINI_ENUNCIATED_LENGTH_FACTOR if enunciates(enunciation) else 1.0)
        )
    return GeminiLegStats(
        distinct=len(files),
        hits=hits,
        misses=misses,
        chars=chars,
        audio_tokens=audio_tokens + v38_tokens,
        usd=audio_tokens / 1_000_000 * _GEMINI_USD_PER_MILLION_AUDIO_TOKENS + v38_usd,
    )


@dataclass(frozen=True)
class RenderEstimate:
    """What a re-render from the tools menu would cost, before the click (tunatale-9paa)."""

    billable_chars: int  # Azure characters, the F0 allowance's unit
    new_clips: int  # cache misses, both providers
    cached_clips: int  # cache hits, both providers: free
    gemini_usd: float
    monthly_allowance: int = _MONTHLY_ALLOWANCE


def estimate_render(
    lesson: Lesson, section_types: Collection[SectionType] | None, *, cache_dir: Path
) -> RenderEstimate:
    """Price re-rendering *section_types* of *lesson* (``None``: all of it).

    The app's own renderer configuration, not the scripts': the app renders
    WITHOUT the slicer (main.py builds its renderer with no slicers), so the
    estimate prices none — a slicer leg here would quote requests the app never
    sends. Everything else is ``price_lessons``, so the estimate and the tracked
    instrument cannot disagree. The lesson title's one clip is not priced; the
    renderer synthesizes it outside the sections.
    """
    if section_types is None:
        scoped = whole_render(lesson)
    else:
        scoped = replace(lesson, sections=[s for s in lesson.sections if s.section_type in section_types])
    code = lesson.language_code
    cost = price_lessons(
        [scoped],
        language_code=code,
        preprocessor=get_preprocessor(code),
        planner=get_phoneme_planner(code),
        target_locale=get_tts_locale(code),
        syllabify_fn=None,
        slicer_enabled=False,
        parent_rate=PARENT_RATE,
        slow_word_fn=get_slow_word(code),
        cache_dir=cache_dir,
    )
    return RenderEstimate(
        billable_chars=cost.billable_chars,
        new_clips=cost.misses + cost.gemini_misses,
        cached_clips=cost.hits + cost.gemini_hits,
        gemini_usd=cost.gemini_usd,
    )


def price_gemini_request(voice_id: str, model: str, request: Mapping[str, Any], *, today: date | None = None) -> float:
    """The dollars one draw of *request* (``UncheckedTake.request``) costs, whatever the cache holds."""
    value: _SynthValue = (
        request["text"],
        voice_id,
        request.get("rate", "+0%"),
        request.get("phonemes"),
        None,
        request.get("enunciation"),
        request.get("line", False),
        None,
        request.get("stress_spelling"),
        model,
        request.get("ladder"),
        None,
    )
    nowhere = GeminiTTSService(cache_dir=Path(os.devnull))  # no file is ever found there: every request is a miss
    return _gemini_leg_stats({"draw": value}, nowhere, today=today if today is not None else date.today()).usd


def lesson_gemini_files(lesson: Lesson, *, cache_dir: Path) -> set[str]:
    """The names of the cache files a whole render of *lesson* plays from a Gemini voice."""
    code = lesson.language_code
    keys = collect_keys(
        [whole_render(lesson)],
        language_code=code,
        preprocessor=get_preprocessor(code),
        planner=get_phoneme_planner(code),
        target_locale=get_tts_locale(code),
        syllabify_fn=None,
        slicer_enabled=False,
        parent_rate=PARENT_RATE,
        slow_word_fn=get_slow_word(code),
    )
    gemini = GeminiTTSService(cache_dir=cache_dir)
    return {f.name for v in keys.gemini_values for _path, files, _said in gemini_files(gemini, v) for f in files}


def natural_take(lesson: Lesson, text: str, *, cache_dir: Path, voice_id: str | None = None) -> Path | None:
    """The cached clip of *text* as *lesson*'s Natural Speed section said it, or ``None`` (:func:`section_take`)."""
    return section_take(lesson, text, SectionType.NATURAL_SPEED, cache_dir=cache_dir, voice_id=voice_id)


#: The sections whose takes a card plays (sentence cards, drill cards); a render records them.
TAKE_SECTIONS = (SectionType.NATURAL_SPEED, SectionType.AFFIX_DRILL)


def _voices(section: Section) -> list[str | None]:
    """The voices *section* is said in: whether an unpinned lesson's clips are Gemini's (``gemini_model_for``)."""
    return [phrase.voice_id for phrase in section.phrases]


def _take_path(request: SynthRequest, cache_dir: Path, model: str | None) -> Path:
    """Where the adapter that owns *request*'s voice caches its clip, *model* the lesson's pin."""
    if provider_for(request.voice_id) == "gemini":
        value: _SynthValue = (
            request.text,
            request.voice_id,
            request.rate,
            request.phonemes,
            request.speak_locale,
            request.enunciation,
            request.line,
            request.stressed,
            request.stress_spelling,
            model,
            request.ladder,
            request.ladder_index,
        )
        if not is_v38_model(effective_gemini_model(model)):
            return gemini_cache_path(GeminiTTSService(cache_dir=cache_dir), value)
        # A 3.8 take is the file the 3.8 adapter wrote (review F1). A take
        # section's phrase is one request of one file: never a slow line
        # (an Enunciated section) or a ladder (Key Phrases only).
        identity, _files, _spoken = gemini_files(GeminiTTSService(cache_dir=cache_dir), value)[0]
        return identity
    return AzureTTSService(cache_dir=cache_dir)._cache_path(
        request.text,
        request.voice_id,
        request.rate,
        request.phonemes,
        request.speak_locale,
        request.enunciation,
        request.stressed,
    )


def _planned_requests(lesson: Lesson, section: Section) -> list[tuple[Phrase, SynthRequest]]:
    """Each target-language phrase of *section* with the request the running code plans for it.

    These are the takes a card plays. A word an English line marks (``{may}``) is
    a piece of that line, never a card's take, so the section is planned uncut:
    a marked line is English and left out here, and a drill section plans each
    phrase by itself. Cut, the note's 'may' in the key-phrase voice came before
    the learner's cue 'may' and answered a card's lookup (tunatale-h0q3.109).
    """
    code = lesson.language_code
    requests = plan_section(
        section,
        code,
        preprocessor=get_preprocessor(code),
        planner=get_phoneme_planner(code),
        locale_for=get_tts_locale,
        slow_word=get_slow_word(code),
        said=story_said(lesson_story(lesson)),
        split_readings=is_v38_model(gemini_model_for(lesson.gemini_model, _voices(section))),
        ladders=is_v38_model(gemini_model_for(lesson.gemini_model, _voices(section))),
    )
    return [
        (phrase, request)
        for phrase, request in zip(section.phrases, requests, strict=True)
        if phrase.language_code == code
    ]


#: Where a render records the takes of the card list's parts (tegj.28): in no section.
CARD_PARTS = "card_parts"


def whole_render(lesson: Lesson) -> Lesson:
    """*lesson* as a whole render draws it: its sections, plus the card list's parts (tegj.28).

    The one definition both pricing instruments use (``estimate_render`` and
    ``scripts/report_render_cost.py``), so they cannot disagree (review F1, 2026-12-17).
    """
    parts = card_part_section(lesson)
    return lesson if parts is None else replace(lesson, sections=[*lesson.sections, parts])


def card_part_section(lesson: Lesson) -> Section | None:
    """The card list's parts as one Natural Speed section no one plays (tunatale-tegj.28), or ``None``.

    Each part is its line's own Natural Speed phrase (its voice, rate, everything) saying the
    part's text instead, so it is planned, priced, drawn and checked as the line is. A part
    whose line the lesson does not say in Natural Speed is left out: it has no voice to borrow.
    """
    story = lesson_story(lesson) or {}
    items = [i for i in (story.get("cards") or {}).get("items", []) if i.get("kind") == "sentence" and "part" in i]
    natural = next((s for s in lesson.sections if s.section_type is SectionType.NATURAL_SPEED), None)
    if not items or natural is None:
        return None
    lines = [line["text"] for scene in story.get("scenes", []) for line in scene.get("lines", [])]
    said = [p for p in natural.phrases if p.language_code == lesson.language_code]
    phrases = []
    for item in items:
        whole = lines[item["line"] - 1] if item["line"] <= len(lines) else None
        line = next((p for p in said if p.text == whole), None)
        if line is not None:
            phrases.append(replace(line, text=item["spoken"], source_word=None, syllable_span=None, upos=""))
    return Section(SectionType.NATURAL_SPEED, phrases) if phrases else None


def card_part_take(lesson: Lesson, text: str, *, cache_dir: Path, voice_id: str | None = None) -> Path | None:
    """The cached take of the card list's part *text*, or ``None``: the row the render recorded, else
    the clip :func:`card_part_section` plans for it. Only parts: no section's take stands in for one."""
    for said, voice, name in (lesson.generation_metadata.get("takes") or {}).get(CARD_PARTS, []):
        if said == text and voice_id in (None, voice) and (path := cache_dir / name).exists():
            return path
    section = card_part_section(lesson)
    for phrase, request in _planned_requests(lesson, section) if section is not None else []:
        if phrase.text == text and voice_id in (None, phrase.voice_id):
            path = _take_path(request, cache_dir, lesson.gemini_model)
            return path if path.exists() else None
    return None


def _take_rows(lesson: Lesson, section: Section, cache_dir: Path) -> list[list[str]]:
    return [
        [
            phrase.text,
            phrase.voice_id,
            _take_path(request, cache_dir, lesson.gemini_model).relative_to(cache_dir).as_posix(),
        ]
        for phrase, request in _planned_requests(lesson, section)
    ]


def record_takes(
    lesson: Lesson,
    *,
    cache_dir: Path,
    section_types: Collection[SectionType] = TAKE_SECTIONS,
    card_parts: bool = False,
) -> None:
    """Write into *lesson* where each card-playable take of this render is (tunatale-5i1p.18).

    ``generation_metadata["takes"]`` maps a section type to ``[text, voice_id, file]`` rows,
    *file* relative to *cache_dir*: the clips the render that just ran asked for, planned by
    the same code. :func:`section_take` reads them first, so a later change that re-keys a
    step (a planner change, a prompt version) does not strand a take that is on disk.
    Only *section_types* are rewritten (a partial re-render's); the others keep theirs.
    *card_parts*: the card list's parts were drawn too (a whole render's), so their rows
    (``CARD_PARTS``) are rewritten; else they are kept.
    """
    takes = dict(lesson.generation_metadata.get("takes") or {})
    for section in lesson.sections:
        if section.section_type in TAKE_SECTIONS and section.section_type in section_types:
            takes[section.section_type.value] = _take_rows(lesson, section, cache_dir)
    parts = card_part_section(lesson) if card_parts else None
    if parts is not None:
        takes[CARD_PARTS] = _take_rows(lesson, parts, cache_dir)
    lesson.generation_metadata["takes"] = takes


def section_take(
    lesson: Lesson, text: str, section_type: SectionType, *, cache_dir: Path, voice_id: str | None = None
) -> Path | None:
    """The cached clip of *text* as *lesson*'s *section_type* section said it, or ``None``.

    A sentence card's audio (tunatale-h0q3.42) is its Natural Speed take; a
    drill card's (tunatale-5i1p.4) its Drill section's. The card sounds like the lesson,
    and the take is already paid for. First the take the render recorded
    (:func:`record_takes`), then, for a lesson rendered before that existed or a
    recorded file gone from the cache, the clip addressed exactly as the cost
    report addresses it, ``plan_section`` and the adapter's own ``_cache_path``
    (``gemini_cache_path`` for a Gemini voice), with the app renderer's
    resolvers (``estimate_render``'s: no slicer). ``None`` when the lesson never
    says *text* in that section, or says it but the clip is not in
    *cache_dir*: nothing here synthesizes. *voice_id* picks between two
    speakers saying the same line.
    """
    section = next((s for s in lesson.sections if s.section_type is section_type), None)
    if section is None:
        return None
    for said, voice, name in (lesson.generation_metadata.get("takes") or {}).get(section_type.value, []):
        if said == text and voice_id in (None, voice) and (path := cache_dir / name).exists():
            return path
    for phrase, request in _planned_requests(lesson, section):
        if phrase.text == text and voice_id in (None, phrase.voice_id):
            path = _take_path(request, cache_dir, lesson.gemini_model)
            return path if path.exists() else None
    return None
