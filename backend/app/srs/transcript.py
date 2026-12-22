"""Transcript extraction service for SRS word-level tracking."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import NamedTuple

from app.cards.cloze_source import parse_inflection_forms
from app.cards.field_map import inflection_labels, upos_for_disambig
from app.languages import (
    ChartLink,
    card_surface_variants,
    chart_link,
    get_phrase_match_exact_form,
    get_variant_separator,
    joined_parts_line,
    parts_line,
    spelling_main,
)
from app.models.lesson import (
    NAME_KINDS,
    KeyPhraseInfo,
    Lesson,
    SectionType,
    lesson_story,
    story_gloss_words,
    story_lemmas,
    story_line_characters,
    story_line_senses,
    story_markers,
    story_parts,
)
from app.models.srs_item import Direction, DirectionState, SRSItem, SRSState
from app.models.syntactic_unit import deserialize_extras
from app.srs.anki_mirror.queue_engine import _learning_ripe
from app.srs.anki_mirror.rollover import anki_today
from app.srs.collocation_matcher import match_spans
from app.srs.database import SRSDatabase
from app.srs.function_words import (
    is_a1_morphology_feature,
    is_clozes_only_verb,
    name_marker_short_forms,
    sense_lemmas,
    ud_feats_to_tt_feature,
)
from app.srs.lemmatizer import (
    Lemmatizer,
    TokenAnalysis,
    align_analyses,
    analyze_sentence_cached,
    analyze_surfaces_in_context,
    lemmatize_surfaces_in_context,
    model_version_for,
)
from app.srs.mastery import band_stability, compute_mastery_progress, direction_band, is_well_known, side_progress
from app.srs.sense_match import sense_overlap, shared_sense_card
from app.srs.tokenizer import tokenize

_log = logging.getLogger(__name__)


@dataclass
class WordToken:
    """A single word in the transcript with its SRS state and enrichment fields."""

    surface: str  # original word as it appears in text (punctuation stripped)
    lemma: str  # canonical base form (lowercased)
    srs_state: str  # "unknown"|"new"|"learning"|"review"|"relearning"|"known"
    prefix_punct: str = ""  # non-word characters before the surface in the raw token
    suffix_punct: str = ""  # non-word characters after the surface in the raw token
    srs_item_id: int | None = None  # database id of the SRS card, if one exists
    translation: str | None = None  # L1 translation: DB value wins over gloss map
    # The lesson's own in-context gloss (surface key, then lemma), whatever the
    # card says. The reader shows this first: one card's translation is one
    # sense, and a lesson may use another ('gang' = hall on the card, "time" in
    # every line). `translation` stays card-first because card creation reads it.
    gloss: str | None = None
    # The word glossed by its parts, from the language's dictionary (tunatale-h0q3.26):
    # "mo- will + ádto there · go". None when it has none or does not read it as one verb.
    parts: str | None = None
    # Where the word opens the verb chart (tunatale-h0q3.47). Set only beside a parts
    # line, so a word the lesson marks as a name never links.
    chart: ChartLink | None = None
    collocation_span_id: int | None = None  # DB id of multi-word collocation this token belongs to
    collocation_start: bool = False  # True if this is the first token in its collocation span
    collocation_srs_state: str | None = None  # SRS state of the enclosing collocation
    collocation_lemma: str | None = None  # canonical text of the enclosing collocation
    collocation_translation: str | None = None  # L1 translation of the enclosing collocation
    collocation_progress: float | None = None  # mastery of the enclosing collocation (red→green ramp)
    collocation_is_due: bool = False  # enclosing collocation's active direction is due (same rule as is_due)
    # Phase 5 enrichment fields
    card_type: str | None = None  # resolved item's card_type; None if unknown
    active_state: str = "unknown"  # active direction's state.value; "unknown" if no card
    active_direction: str | None = None  # "recognition" / "production"; None if unknown
    is_due: bool = False  # active direction due_at.date() <= today
    progress: float | None = None  # compute_mastery_progress over the component set
    inflectable: bool = False  # surface!=lemma + A1 feature + base prod REVIEW/KNOWN + no existing cloze
    inflection_feature: str | None = None  # the A1 feature string when inflectable
    known_marked: bool = False  # resolved item has a reversible "known" snapshot (db.is_known_marked)
    # Read-ahead: recognition direction exists and is in a reviewable state
    # (LEARNING/REVIEW/RELEARNING), regardless of due date. Reading the word is a
    # valid recognition review even when the SRS wouldn't have surfaced it yet.
    recognition_reviewable: bool = False
    # Recognition-side state and dueness for mastery-line bucketing.
    # Independent of the active direction: a word whose recognition graduated to
    # REVIEW (active=production, active_state=new) shows recognition_state='review'.
    # None when the word has no recognition direction (untracked, production-only cloze).
    recognition_state: str | None = None
    recognition_is_due: bool = False
    # Recognition scheduled past the listen horizon (90 days; bd tunatale-38z9)
    # — the same cutoff the listen preview uses to stop asking about a word, so
    # the count and what TunaTale actually asks cannot drift apart.
    #
    # Feeds ONLY the known bucket of the mastery line (`mastery.ts` counts.known).
    # It paints nothing: the reader's colours come from `understand_band` /
    # `produce_band`, which stay stability-based, so a word's colour holds still
    # between reviews while this flag tracks the schedule. An earlier version of
    # this comment claimed the dialogue rendered it; no frontend consumer did.
    #
    # A card that came back from a sync as REVIEW-due-2126 belongs here.
    well_known: bool = False
    # Twin rails (bd tunatale-yh47): per-direction mastery bands for the reader.
    # understand_* read the recognition direction, produce_* the production
    # direction of the word's OWN card (the exact-surface cloze when one is
    # resolved, else the base). All None for untracked/ignored/unknown words —
    # the frontend draws no rails for them.
    understand_band: str | None = None
    produce_band: str | None = None
    # The direction's stability, only when its band is a real strength band
    # (days/week/month/solid) AND its state is not KNOWN. KNOWN has no
    # meaningful stability; a NEW card's default 1.0 is not a measurement.
    understand_stability: float | None = None
    produce_stability: float | None = None
    # Each side's mastery in [0, 1] (mastery.py::side_progress) — the lesson
    # roll-up's per-side percent. None for untracked words and suspended sides.
    understand_progress: float | None = None
    produce_progress: float | None = None
    # The blur-as-cloze reader's own direction lookup (bd tunatale-dvdm.3): the
    # word's OWN card has a PRODUCTION direction that is a due review-ramp card
    # (learning/review/relearning, due now — `_DueClock.is_due`). Production-NEW never
    # qualifies: the reader never introduces a production card. Independent of
    # `resolve_active_direction` on purpose — the reader stays recognition-based
    # and this flag does not move `is_due`. The frontend blurs on it only when
    # the "practise production" setting is on.
    production_due: bool = False
    # Days past due over the ACTIVE direction's stability (_DueClock.overdue_ratio);
    # None unless is_due. The reader's heavier-bold for overdue words.
    overdue_ratio: float | None = None
    # Whole days until the ACTIVE direction is due (_DueClock.due_in_days); None when it is due or
    # not on the review ramp. The popover's "Not Due · in 8d" (tunatale-v7c4.1).
    due_in_days: int | None = None
    # The reader's *Make a production card* (tunatale-dvdm.4): "offer" when the
    # word's dashed produce rail is one the sync's mint could serve once asked,
    # "asked" once asked and until the sync mints it, None otherwise.
    production_request: str | None = None
    # Bands of the enclosing multi-word collocation span's OWN card, filled on
    # every span word; None off-span.
    collocation_understand_band: str | None = None
    collocation_produce_band: str | None = None


@dataclass
class DialogueLine:
    """A single speaker line in the dialogue."""

    role: str
    words: list[WordToken] = field(default_factory=list)
    sentence: str = ""  # full sentence text reconstructed from surfaces
    # The character saying it, from the lesson's story (tunatale-h0q3.97); None
    # when the story names none, or when it no longer matches the lesson's lines.
    character: str | None = None


@dataclass
class TranscriptData:
    """Full lesson transcript with per-word SRS state snapshot."""

    key_phrases: list[KeyPhraseInfo] = field(default_factory=list)
    dialogue_lines: list[DialogueLine] = field(default_factory=list)


def _extract_punct_pairs(text: str, surfaces: list[str]) -> list[tuple[str, str]]:
    """Extract prefix/suffix punctuation around each surface, walking the raw text.

    Surfaces come from ``tokenize()``, which drops standalone punctuation (an
    en-dash "–" as its own whitespace token) and splits on boundaries that
    ``str.split()`` does not — so ``text.split()`` and ``surfaces`` are NOT
    positionally 1:1 in general (an LLM line like ``"Koliko stane? – Dve kavi."``
    splits to 5 tokens but tokenizes to 4). Locating each surface in ``text`` in
    order keeps the returned list aligned exactly 1:1 with ``surfaces``: for each
    surface, the punctuation is the non-space run before/after it within its
    whitespace-delimited token. A cursor advances past each match so a repeated
    surface resolves to successive occurrences. Returns one (prefix, suffix) per
    surface (``("", "")`` for a surface not found in ``text``).
    """
    pairs: list[tuple[str, str]] = []
    lower = text.lower()
    pos = 0
    for surf in surfaces:
        idx = lower.find(surf.lower(), pos)
        if idx == -1:
            pairs.append(("", ""))
            continue
        end = idx + len(surf)
        tok_start = idx
        while tok_start > 0 and not text[tok_start - 1].isspace():
            tok_start -= 1
        tok_end = end
        while tok_end < len(text) and not text[tok_end].isspace():
            tok_end += 1
        pairs.append((text[tok_start:idx], text[end:tok_end]))
        pos = end
    return pairs


class CourseReadings(NamedTuple):
    """What a lesson's own glosses fix for its words, by the casefolded word."""

    #: A course word's lemma: its host, or itself for a name or a loan (``story_lemmas``).
    lemmas: dict[str, str]
    #: A course word's markers (``story_markers``). A course word not listed here has none.
    markers: dict[str, tuple[str, ...]]


def course_readings(story: dict) -> CourseReadings:
    return CourseReadings(story_lemmas(story), story_markers(story))


#: ``WordToken.srs_state`` for a use no card holds (ka in 'sa ka Doktor Fernandez'), whatever cards
#: its spelling has: nothing to start, ignore or rate (tunatale-iiwm.19).
CARD_FREE = "card_free"


def lesson_line_senses(lesson: Lesson, texts: list[str]) -> list[dict[int, str]]:
    """The senses the story gives the words of each of *texts*, the lesson's Natural Speed lines.

    For the reader and the listen/Grade counts alike. A story that no longer matches
    its lines gives none, so a sense never lands on the wrong word, and the log says so.
    """
    story_lines = story_line_senses(lesson_story(lesson))
    if not any(senses for _, senses in story_lines):
        return [{} for _ in texts]
    if [text for text, _ in story_lines] != texts:
        _log.warning("LINE_SENSES_UNREAD lesson=%r: its story and its lines differ", lesson.title)
        return [{} for _ in texts]
    for text, senses in story_lines:
        if any(not 0 <= position < len(tokenize(text)) for position in senses):
            _log.warning("LINE_SENSES_UNREAD lesson=%r line=%r: no word at a sense's position", lesson.title, text)
    return [senses for _, senses in story_lines]


class LineReadings(NamedTuple):
    """One line's words, as the reader and a listen both read them (tunatale-u8nz.37)."""

    #: The lemmatizer's lemmas: a phrase card's key is these, not the lesson's (tunatale-h08n).
    span_lemmas: list[str]
    #: Each word's lemma, a course word's host winning.
    lemmas: list[str]
    #: The markers each word joined to its host (``kog``: ``("og",)``); ``()`` for every other word.
    markers: list[tuple[str, ...]]
    #: What each word means in this line, where the line says; ``None`` for every other word.
    senses: list[str | None]
    #: The spelling to look each word's card up by: its own, or kana for na 'that'. A lookup
    #: that misses falls back to the spelling, and na's card is 'already'.
    card_surfaces: list[str]
    #: Whether this use of the word has no card, whatever cards its spelling has.
    card_free: list[bool]


def line_readings(
    surfaces: list[str],
    text: str,
    lemmatizer: Lemmatizer,
    language_code: str,
    course: CourseReadings,
    db: SRSDatabase | None = None,
    model_version: str = "",
    senses: dict[int, str] | None = None,
) -> LineReadings:
    """THE reading of one line's words, for the reader and the listen/Grade counts alike.

    Both call this, so they cannot disagree about a joined word (the
    ``build_phrase_index`` pattern). A word the course reads (a host, a name or a
    loan) takes the course's markers or none, never the table's: the table reads
    ``mang`` as man + nga where the book says man + ang, and the person Ting as ti + nga.

    *senses* is the line's own (``lesson_line_senses``): it names the card a use of a
    many-in-one spelling belongs to (``sense_lemmas``), na 'that' being kana.
    """
    analysed = analyze_surfaces_in_context(surfaces, text, lemmatizer, language_code, db, model_version)
    lemmas: list[str] = []
    markers: list[tuple[str, ...]] = []
    word_senses: list[str | None] = []
    card_surfaces: list[str] = []
    card_free: list[bool] = []
    many = sense_lemmas(language_code)
    for position, (surface, (lemma, marker)) in enumerate(zip(surfaces, analysed, strict=True)):
        key = surface.casefold()
        sense = (senses or {}).get(position)
        # The card this use belongs to: another lemma's, the spelling's own (as read below), or none.
        card = many.card_lemma(key, sense) if sense is not None and key in many else key
        word_senses.append(sense)
        card_free.append(card is None)
        card_surfaces.append(surface if card in (None, key) else card)
        if card is not None and card != key:
            lemmas.append(card)
            markers.append(())
        elif key in course.lemmas:
            lemmas.append(course.lemmas[key])
            markers.append(course.markers.get(key, ()))
        else:
            lemmas.append(lemma)
            markers.append((marker,) if marker else ())
    return LineReadings([lemma for lemma, _ in analysed], lemmas, markers, word_senses, card_surfaces, card_free)


def build_collocation_lemma_key(text: str, lemmatizer: Lemmatizer, language_code: str) -> str:
    """Space-joined lemma tuple for a collocation's text.

    Lemmatizes the tokens in the context of the collocation's own text so the key
    stays consistent with the sentence-context lemmas used for the dialogue
    (otherwise a POS-ambiguous word like ``dobro`` would key differently on the
    two sides and the span would never match). Lemmas are single tokens, so the
    join is round-trippable via ``str.split(" ")``.
    """
    return " ".join(lemmatize_surfaces_in_context(tokenize(text), text, lemmatizer, language_code))


def _build_collocation_index(
    db: SRSDatabase,
    collocations: list[tuple[int, str, str | None]],
    lemmatizer: Lemmatizer,
    language_code: str,
) -> dict[tuple[str, ...], int]:
    """Build lemma-tuple → DB id index for multi-word collocation matching.

    Uses each collocation's stored ``lemma_key`` (review finding #4) so the
    request path doesn't re-lemmatize on every call. Rows whose key is still NULL
    are lemmatized once and persisted (self-healing backfill), so a given
    collocation is lemmatized at most once ever rather than per request.
    """
    index: dict[tuple[str, ...], int] = {}
    for coll_id, text, lemma_key in collocations:
        if lemma_key is None:
            lemma_key = build_collocation_lemma_key(text, lemmatizer, language_code)
            db.set_lemma_key(coll_id, lemma_key)
        index[tuple(lemma_key.split(" ")) if lemma_key else ()] = coll_id
    return index


def _build_surface_collocation_index(collocations: list[tuple[int, str, str | None]]) -> dict[tuple[str, ...], int]:
    """Surface-tuple → DB id index, for a language whose phrase cards match on
    exact form (``get_phrase_match_exact_form``). Keys are the card's own
    tokens, casefolded; ``tokenize`` drops the punctuation on both sides, so
    "Salamat po." and "salamat po!" share a key while "magdala ako" and
    "magdadala ako" do not."""
    return {tuple(t.casefold() for t in tokenize(text)): coll_id for coll_id, text, _ in collocations}


def build_phrase_index(
    db: SRSDatabase, lemmatizer: Lemmatizer, language_code: str
) -> tuple[dict[tuple[str, ...], int], bool]:
    """The multi-word card index for *language_code*, and whether it is keyed by
    exact surface form (``get_phrase_match_exact_form``) rather than by lemma.

    THE one index: the reader paints its spans from it and a listen decides from
    it which occurrences belong to a phrase card, so the two cannot disagree
    about where a phrase is (bd tunatale-ceuc). Pair it with ``phrase_span_keys``.
    """
    raw_collocations = db.get_collocations_with_lemma_key(language_code, min_word_count=2)
    exact_form = get_phrase_match_exact_form(language_code)
    index = (
        _build_surface_collocation_index(raw_collocations)
        if exact_form
        else _build_collocation_index(db, raw_collocations, lemmatizer, language_code)
    )
    return index, exact_form


def phrase_span_keys(surfaces: list[str], lemmas: list[str], exact_form: bool) -> list[str]:
    """One line's tokens in the key space ``build_phrase_index`` used."""
    return [t.casefold() for t in surfaces] if exact_form else lemmas


def resolve_active_direction(item: object) -> Direction:
    """Return the direction the LESSON surfaces read and grade for *item*.

    RECOGNITION whenever the item has one; PRODUCTION only when it does not
    (cloze, and the production-only vocab of bd tunatale-eez9). The contract
    that never changes: the returned direction must be one the item actually
    has, or the caller's ``item.directions[active_dir]`` raises KeyError — the
    lesson-transcript 500 that made recognition-only Norwegian words unreadable.

    ⚠️ This used to hand over to PRODUCTION the moment recognition reached
    REVIEW and a production direction existed, and that is the bug behind the
    2026-09-15 reader-bolding report: the frontend bolds on ``is_due``, which
    ``extract_transcript`` computes on THIS direction, so a word whose
    recognition was due today reported ``is_due=False`` off its NEW production
    card. Measured on the "Booking a Group Trip in July" session: 16 of its
    words were in that day's review queue and 3 were bold, the other 13 all
    reading ``active=production, state=new``. The mastery line disagreed too —
    ``mastery.ts`` already buckets "due" off ``recognition_is_due``.

    The reason recognition wins is not just the bolding. Reading and listening
    are recognition evidence by construction — the listen path hardcodes
    ``Direction.RECOGNITION`` throughout, and ``readingActions`` already refused
    to trust this function for read-ahead grading for exactly that reason. The
    review queue remains the only surface that drills production. When
    production gets its own review path in the lesson (bd tunatale-dvdm), that
    path decides its own direction; it must not come back through here.
    """
    from app.models.srs_item import SRSItem as _SRSItem

    if not isinstance(item, _SRSItem):
        return Direction.PRODUCTION
    ct = item.syntactic_unit.card_type
    if ct == "cloze":
        return Direction.PRODUCTION
    if item.directions.get(Direction.RECOGNITION) is not None:
        return Direction.RECOGNITION
    return Direction.PRODUCTION


#: Cache miss marker: `None` is a legitimate cached answer ("this word has no
#: covering cloze"), so absence needs its own sentinel or every uncovered word
#: re-queries on each token.
_UNSET = object()

_NON_REVIEWABLE_STATES = (SRSState.NEW, SRSState.KNOWN, SRSState.SUSPENDED, SRSState.BURIED)
# Read-ahead is more permissive than the due queue: reading a NEW word is a valid
# early introduction (the user recognizes it before the SRS surfaces it), so NEW is
# allowed here. KNOWN/SUSPENDED are off the ramp entirely; BURIED is deferred.
_READ_AHEAD_TERMINAL_STATES = (SRSState.KNOWN, SRSState.SUSPENDED, SRSState.BURIED)


def _is_reviewable(ds: DirectionState) -> bool:
    """True when the direction is on the review ramp (LEARNING/REVIEW/RELEARNING).

    Matches the review queue's non-reviewable set (database._NON_REVIEWABLE_STATES):
    NEW is gated by the daily cap; SUSPENDED/KNOWN are off the ramp; BURIED is
    sibling-deferred for the day. This is the due-independent half of _DueClock.is_due.
    """
    return ds.state not in _NON_REVIEWABLE_STATES


def _is_read_reviewable(ds: DirectionState) -> bool:
    """True when the direction can be reviewed by reading — NEW included.

    Broader than _is_reviewable: reading a not-yet-introduced (NEW) word counts as
    an early recognition review, pulling it into learning ahead of the SRS schedule.
    """
    return ds.state not in _READ_AHEAD_TERMINAL_STATES


class _DueClock:
    """Which directions are due for the reader, on Anki day *today* at the instant *now*.

    A review card is due on a day. A (re)learning step is due as the queue has it
    (``queue_engine._learning_ripe``): at its instant, or on its date when it is a step of a
    day or more (``db.day_level_directions``). By date alone, a step of ten minutes taken
    after 19:00 in New York was due "in 1d", its UTC date (tunatale-v7c4.6).
    """

    def __init__(self, db: SRSDatabase, today: date, now: datetime) -> None:
        self._db, self._today, self._now = db, today, now
        self._day_level: dict[int, set[tuple[int, Direction]]] = {}

    def _is_instant(self, card_id: int, ds: DirectionState) -> bool:
        """Whether the due is a moment, not a day: a (re)learning step shorter than a day."""
        if ds.state not in (SRSState.LEARNING, SRSState.RELEARNING):
            return False
        if card_id not in self._day_level:
            self._day_level[card_id] = self._db.day_level_directions([card_id])
        return (card_id, ds.direction) not in self._day_level[card_id]

    def is_due(self, card_id: int, ds: DirectionState) -> bool:
        """True when the direction state is actionable (not new/known/suspended/buried) and due."""
        # A buried card has due_at.date() == today but is NOT due — don't bold it.
        if not _is_reviewable(ds):
            return False
        return _learning_ripe(ds, self._now, self._today, day_level=not self._is_instant(card_id, ds))

    def overdue_ratio(self, card_id: int, ds: DirectionState) -> float | None:
        """How far past due a due direction is, in multiples of its stability.

        The reader extends a due word's bold by this (bd tunatale-yh47.3: >= 1x its
        stability reads heavier, >= 3x heaviest). Stability does not decay while a
        deck sits unused, so a long-dormant word keeps its band; this ratio is what
        says it has not been checked in time. None when not due or when there is no
        measured memory to divide by. Never below 0: an evening step that has come
        due has tomorrow's UTC date.
        """
        if not self.is_due(card_id, ds) or ds.stability <= 0:
            return None
        return max(0, (self._today - ds.due_at.date()).days) / ds.stability

    def due_in_days(self, card_id: int, ds: DirectionState) -> int | None:
        """Whole days until a direction on the review ramp is due; None when it is due, off the ramp, or due today."""
        if not _is_reviewable(ds) or self.is_due(card_id, ds) or self._is_instant(card_id, ds):
            return None
        return (ds.due_at.date() - self._today).days


def _inflection_feature_for(
    ta: TokenAnalysis | None,
    language_code: str,
) -> str:
    """Compute the A1 morphology feature string for a token's analysis *ta*, or ``""`` if none.

    *ta* is the token's own analysis, aligned by position (``align_analyses``).
    Maps UD features via ``ud_feats_to_tt_feature`` (per *language_code*), and
    returns the feature string if valid. Returns ``""`` when no analysis is
    available or the feature is not mappable.
    """
    if ta is not None:
        feature = ud_feats_to_tt_feature(ta, language_code)
        return feature if feature is not None else ""
    return ""


def _build_variant_index(db: SRSDatabase, language_code: str) -> dict[str, tuple[int, SRSItem]]:
    """Map each accepted spelling of a variant card to its (id, hydrated item).

    A card front listing comma-separated spellings (Norwegian ``mot, imot``) is one
    lexical item that the single-word lemma lookup can't match (its ``lemma`` column
    is unset). This index lets the reader resolve *either* spelling to the one card.
    Empty for languages with no ``variant_separator`` (every other language today).

    ``get_variant_candidates_with_items`` scans and hydrates in one query, so
    there is no scan→refetch window (and no "row vanished" branch to cover).
    """
    sep = get_variant_separator(language_code)
    if not sep:
        return {}
    index: dict[str, tuple[int, SRSItem]] = {}
    for cid, text, item in db.get_variant_candidates_with_items(language_code, sep):
        # A production cloze shares its base card's front ("mellom, imellom").
        # The cloze row is the base's mastery component, not a second lexical
        # item — resolving the front to the cloze (higher id, last write wins)
        # hides the recognition card that is actually reviewable. The base row
        # is the lexical item; skip its cloze twins. (tunatale-xmnv)
        if item.syntactic_unit.card_type == "cloze":
            continue
        variants = card_surface_variants(language_code, text)
        if len(variants) <= 1:
            continue  # contained the separator but isn't a variant list (real phrase)
        for variant in variants:
            index[variant.casefold()] = (cid, item)
    return index


def _build_inflection_index(db: SRSDatabase, language_code: str) -> dict[str, int]:
    """Map each inflected form the deck itself lists to the card that lists it.

    The deck's ``Inflections`` table is deck-authored ground truth — ``fersk``'s
    table spells out ``fersk / ferskt / ferske`` — so it answers "is this surface
    already carded?" for words no lemmatizer reduces correctly. Stanza returns
    ``ferskt`` for the neuter ``ferskt`` while reducing the neuter ``helt`` to
    ``hel`` in the same sentence, so this is a data fallback for an engine defect,
    not a substitute for lemmatization. It is consulted LAST, after the lemma and
    surface keys, so a form that is some other card's own headword still resolves
    to that card (16 forms in the real Norwegian deck are both).

    **Forms claimed by more than one card are dropped, not arbitrated.** That
    covers two different shapes with one rule: genuine homographs whose notes
    list the same forms (the noun and verb ``løfte``), and the grammar labels
    that leak out of noun/determinative ``<tbody>`` cells (``hankjønn``,
    ``intetkjønn``) — 199 such forms in the real deck. Picking a winner by row
    order would grade a card the learner never met, which is the expensive error
    here; declining just leaves the word untracked, exactly as today.

    Empty for a deck that declares no inflection table (every language but
    Norwegian today), which costs one scan returning no rows.
    """
    claims: dict[str, set[int]] = {}
    for label in inflection_labels():
        for cid, extras_raw in db.get_inflection_candidates(language_code, label):
            html = next((e.html for e in deserialize_extras(extras_raw) if e.label == label), "")
            for form in parse_inflection_forms(html):
                claims.setdefault(form.casefold(), set()).add(cid)
    return {form: next(iter(ids)) for form, ids in claims.items() if len(ids) == 1}


# Both conjunction tags are one deck class: the deck says "conjunction" (mapped
# to CCONJ) while the taggers call subordinators like 'om' = if SCONJ.
_UPOS_CLASS = {"SCONJ": "CCONJ"}


class LemmaCard(NamedTuple):
    """``choose_lemma_card``'s answer."""

    card: tuple[int, SRSItem] | None
    # The spelling has several cards, the lesson glossed the word, and the gloss
    # singled out none of them. ``card`` is then the old answer, kept so the
    # reader still shows the word as tracked — a listen must not GRADE it.
    undecided: bool


def choose_lemma_card(
    db: SRSDatabase, lemma: str, upos: str | None, gloss: str | None, language_code: str | None = None
) -> LemmaCard:
    """The card for *lemma* as used in a sentence tagged *upos* and glossed *gloss*.

    One spelling can be several cards, told apart by ``disambig_key``. Two kinds
    of key exist in the decks, and they need different evidence:

    * a WORD CLASS — Norwegian ``om`` is "if" (conjunction), "again" (adverb)
      and "about" (preposition). The tagger reads the sentence, so when exactly
      one card's class matches *upos* and no other card could, that is the card
      (tunatale-u8nz.22).
    * a SENSE label — Slovene ``ura`` is "hour" / "clock", both nouns. No tag
      separates them; the lesson's own gloss does, by sharing a content word
      with one card's translation (``sense_match.py``, bd tunatale-ceuc).

    A sense-keyed card has no class, so it stays a candidate beside a
    class-keyed one: Norwegian ``gang`` "hall" (keyed "noun") must not win on
    its class before the gloss "time" has been asked about the "time" card.

    Anything less certain keeps the old answer, so nothing that resolved before
    resolves worse: no gloss, a gloss matching no candidate, or one matching two
    equally. The last two are reported as ``undecided``. A LONE card is never
    judged against the gloss — overlap can choose, it cannot convict.

    THE one resolver for a lemma: the transcript and the lesson plan behind Grade both call
    it, so the reader and a Save can never disagree about which card a word is.

    Given *language_code*, a listed spelling variant (``spelling_main``) looks
    under its main spelling first: a lesson's ``sein`` is the ``sen`` card, even
    though ``sein`` has a card of its own, suspended at the merge (tunatale-fau0.2).
    A variant whose main has no card keeps its own answer. Before it, a short
    sense that is its long word's card is looked for under that word when the
    gloss names it (``shared_sense_card``: Cebuano ko glossed "my" is nako).
    """
    if language_code is not None:
        # A sense that is its long word's card (Cebuano ko 'my' is nako, tunatale-hum0).
        long = shared_sense_card(language_code, lemma, gloss)
        if long is not None:
            choice = choose_lemma_card(db, long, upos, gloss)
            if choice.card is not None:
                return choice
        main = spelling_main(language_code, lemma)
        if main != lemma.casefold():
            choice = choose_lemma_card(db, main, upos, gloss)
            if choice.card is not None:
                return choice
    rows = db.get_collocations_by_lemma_with_id(lemma)
    if not rows:
        return LemmaCard(None, False)
    vocab = [r for r in rows if r[1].syntactic_unit.card_type == "vocab"]
    if len(vocab) < 2:
        return LemmaCard(rows[0], False)
    legacy, pool = rows[0], vocab
    if upos:
        wanted = _UPOS_CLASS.get(upos, upos)
        hits = [r for r in vocab if _card_upos(r[1]) == wanted]
        if len(hits) == 1:
            legacy = hits[0]
        # A card whose key is not a word class could be any class.
        pool = [r for r in vocab if _card_upos(r[1]) in (wanted, None)] or vocab
    if len(pool) == 1:
        return LemmaCard(pool[0], False)
    if not gloss:
        return LemmaCard(legacy, False)
    scores = [sense_overlap(gloss, r[1].syntactic_unit.translation or "") for r in pool]
    best = max(scores)
    winners = [r for r, score in zip(pool, scores, strict=True) if score == best]
    if best > (0, 0) and len(winners) == 1:
        return LemmaCard(winners[0], False)
    return LemmaCard(legacy, True)


def resolve_lemma_card(
    db: SRSDatabase, lemma: str, upos: str | None, gloss: str | None = None, language_code: str | None = None
) -> tuple[int, SRSItem] | None:
    """``choose_lemma_card``'s card, for callers that only place the word."""
    return choose_lemma_card(db, lemma, upos, gloss, language_code).card


def _card_upos(item: SRSItem) -> str | None:
    upos = upos_for_disambig(item.syntactic_unit.disambig_key)
    return _UPOS_CLASS.get(upos, upos) if upos is not None else None


def resolve_via_inflection_index(
    db: SRSDatabase,
    index: dict[str, int],
    *keys: str,
) -> tuple[int, SRSItem] | None:
    """First of *keys* the deck lists as an inflected form, hydrated.

    Shared by the reader and the lesson plan behind Grade so both resolve identically —
    a word the transcript shows as tracked must not be one a Save mints a card for (the
    6a5c718 preview↔commit class).

    A key absent from *index* is the ordinary outcome (untracked, or ambiguous
    and therefore excluded at build time). An entry pointing at a row that is no
    longer there yields ``None`` too: the index is a snapshot, and a stale entry
    must leave the word untracked rather than raise.
    """
    for key in keys:
        cid = index.get(key.casefold())
        if cid is None:
            continue
        found = db.get_collocation_by_id(cid)
        if found is not None:
            return (found[0], found[1])
    return None


def _resolve_base_card(
    db: SRSDatabase,
    surface: str,
    lemma: str,
    base_cache: dict[tuple[str, str, str], tuple | None],
    surface_base_cache: dict[tuple[str, str, str], tuple | None],
    variant_index: dict[str, tuple[int, SRSItem]],
    inflection_index: dict[str, int],
    language_code: str,
    upos: str = "",
    gloss: str = "",
) -> tuple[int, SRSItem] | None:
    """Step 2 of the per-token resolution order: the base card for a lemma.

    Order: lemma lookup (cached), surface fallback (its own cache), the
    spelling-variant card, then the deck's own Inflections table. Extracted so
    the exact-surface-cloze branch can read the BASE card's recognition band
    with the identical lookup the base branch uses — ``understand_band`` must
    never resolve by a second path. (bd tunatale-yh47)

    *upos* is the token's tag and *gloss* the lesson's gloss for it: a homograph
    (``om`` = if / about, ``ura`` = hour / clock) resolves to the meaning in
    THIS sentence, so both caches are keyed by (key, upos, gloss).
    """
    # Clozes-only verbs (e.g. biti) have no base card by LEMMA — but steps 2b
    # and 2c below still run for them, exactly as they did before this helper
    # was extracted, so do not return early here.
    result: tuple | None
    if is_clozes_only_verb(lemma, language_code):
        result = None
    elif (lemma, upos, gloss) in base_cache:
        result = base_cache[(lemma, upos, gloss)]
    else:
        result = resolve_lemma_card(db, lemma, upos, gloss, language_code)
        if result is None and surface.lower() != lemma:
            surface_key = (surface.lower(), upos, gloss)
            if surface_key in surface_base_cache:
                result = surface_base_cache[surface_key]
            else:
                result = resolve_lemma_card(db, surface.lower(), upos, gloss, language_code)
                surface_base_cache[surface_key] = result
        base_cache[(lemma, upos, gloss)] = result
    if result is None:
        result = variant_index.get(surface.casefold())
    if result is None:
        result = resolve_via_inflection_index(db, inflection_index, surface, lemma)
    return result


def extract_transcript(
    lesson: Lesson,
    db: SRSDatabase,
    lemmatizer: Lemmatizer,
    today: date | None = None,
    now: datetime | None = None,
) -> TranscriptData:
    """Extract transcript data from a lesson with current SRS states.

    Only processes the NATURAL_SPEED section, filtering to L2 phrases only.
    Enriches each WordToken with srs_item_id, translation, collocation span info,
    and Phase 5 enrichment fields (card_type, active_state, active_direction, is_due,
    progress, inflectable, inflection_feature).
    """
    if today is None:
        # Anki-day rollover, not local midnight — feeds _DueClock's `due_at.date()
        # <= today` comparison. date.today() would bold a card as due up to a
        # day early in the [midnight, 4 AM) local window (the documented
        # is_due bolding divergence).
        today = anki_today()
    clock = _DueClock(db, today, now or datetime.now(UTC))

    natural_speed = next(
        (s for s in lesson.sections if s.section_type == SectionType.NATURAL_SPEED),
        None,
    )

    # note: token_glosses is a plain dict — if the same key appears in two different
    # sources the last-write-wins. Collocation matching uses the lemmatizer which may
    # disambiguate homographs via sentence context.
    gloss_map: dict[str, str] = (lesson.generation_metadata or {}).get("token_glosses", {})
    # A word the lesson marks as a name (Gamelo, Abaya) is no affixed word: the
    # dictionary is not asked for its parts (tunatale-tofg.18).
    story = lesson_story(lesson)
    names = story_gloss_words(story, NAME_KINDS)
    # A course word's host and parts, from the book's own build-up rows (tunatale-h0q3.65).
    course, course_parts = course_readings(story), story_parts(story)
    # A name marker that is also a short form (Cebuano ni, kini's) — its gloss below.
    short_forms = name_marker_short_forms(lesson.language_code)

    # Pre-load multi-word collocations for span detection
    collocation_index, exact_form_phrases = build_phrase_index(db, lemmatizer, lesson.language_code)
    # Card-less ignore list
    ignored_lemmas = db.get_ignored_lemmas(lesson.language_code)
    # The words *Make a production card* may be offered for, and which were asked
    # (tunatale-dvdm.4). One query; an inflection cloze is never in it.
    production_requests = db.production_request_states()
    # Spelling-variant cards ('mot, imot') keyed by each accepted surface form
    variant_index = _build_variant_index(db, lesson.language_code)
    # Inflected surfaces the deck itself lists ('ferskt' on the 'fersk' card)
    inflection_index = _build_inflection_index(db, lesson.language_code)
    # Persistent cache key — empty for cheap lemmatizers (skips DB round-trip)
    model_version = model_version_for(lemmatizer)

    dialogue_lines: list[DialogueLine] = []

    if natural_speed is not None:
        # Cache inflection clozes per lemma (one gather per unique lemma)
        inflection_cache: dict[str, list[tuple[int, object]]] = {}
        # Cache base-collocation lookups per lemma (finding #6)
        base_cache: dict[tuple[str, str, str], tuple | None] = {}
        # Surface-fallback lookups (lemma missed, surface hit) in their OWN
        # cache: base_cache is read by lemma, so a surface key must never be
        # able to satisfy a lemma read. Sharing one dict let a verb surface
        # ('gaar', lemma 'gaa') hand its card to a later token whose lemma is
        # genuinely 'gaar' — the same sentence rendered a different card by
        # position alone. (tunatale-klh)
        surface_base_cache: dict[tuple[str, str, str], tuple | None] = {}
        # Cache "does this word have a base cloze carrying its production?" per
        # collocation id. Keyed by id rather than lemma because that is what the
        # link records — a lemma cannot tell two homographs apart. `None` is a
        # real answer here (no covering cloze), hence the _UNSET sentinel.
        base_cloze_cache: dict[int, tuple | None] = {}

        l2_phrases = [p for p in natural_speed.phrases if p.language_code == lesson.language_code]
        # Who says each line. The story is the source the section was built from;
        # one that no longer matches the lines line by line names no one, so a
        # story edited after the build can never put a name on the wrong line.
        story_lines = story_line_characters(story)
        characters: list[str | None] = (
            [c for _, c in story_lines]
            if [t for t, _ in story_lines] == [p.text for p in l2_phrases]
            else [None] * len(l2_phrases)
        )

        line_senses = lesson_line_senses(lesson, [p.text for p in l2_phrases])

        for phrase, character, senses in zip(l2_phrases, characters, line_senses, strict=True):
            surfaces = tokenize(phrase.text)
            readings = line_readings(
                surfaces, phrase.text, lemmatizer, lesson.language_code, course, db, model_version, senses
            )
            # A phrase card's key is the lemmatizer's, not the lesson's own reading (tunatale-h08n).
            span_lemmas, lemmas = readings.span_lemmas, readings.lemmas

            # Extract punctuation around each surface for display (aligned to
            # surfaces, robust to standalone-punctuation tokens tokenize() drops).
            punct_pairs = _extract_punct_pairs(phrase.text, surfaces)

            # Run lemmatizer analyze_sentence once per phrase for inflectable detection
            phrase_analyses = analyze_sentence_cached(db, lemmatizer, phrase.text, lesson.language_code, model_version)
            # By position, not spelling: one spelling can read two ways in a line (tunatale-xe2y).
            token_analyses = align_analyses(surfaces, phrase_analyses)

            # Resolve per-token SRS state and item id
            words: list[WordToken] = []
            for i, (surface, lemma) in enumerate(zip(surfaces, lemmas, strict=True)):
                prefix_punct, suffix_punct = punct_pairs[i]
                token_analysis = token_analyses[i]
                token_upos = getattr(token_analysis, "upos", "") or ""
                # The lesson's own gloss — prefer surface-specific (e.g. "boste" →
                # "you will") over lemma-generic (e.g. "biti" → "am"). Read BEFORE
                # the card is resolved: it is what picks among a spelling's senses.
                gloss = gloss_map.get(surface.lower()) or gloss_map.get(lemma) or None
                if short_forms.get(surface.casefold()) == lemma:
                    # ni read as kini (tunatale-qjjc): the lesson glosses a SPELLING
                    # once, and ni's gloss is the marker's ('of'). Only kini's own
                    # gloss speaks for this reading.
                    gloss = gloss_map.get(lemma) or None
                if readings.senses[i] is not None:
                    # What the word means HERE beats every gloss of its spelling (tunatale-iiwm.19).
                    gloss = readings.senses[i]
                # Resolution order: 1) exact-surface inflection cloze, 2) base, 3) unknown
                resolved_item: object = None
                resolved_item_id: int | None = None
                db_translation: str | None = None

                # Step 1: Gather inflection clozes for this lemma
                if lemma not in inflection_cache:
                    inflection_cache[lemma] = list(db.get_inflection_clozes_for_lemma(lemma))
                inflection_clozes = [] if readings.card_free[i] else inflection_cache[lemma]

                # Step 1a: Try exact-surface inflection cloze
                inflection_match: tuple[int, object] | None = None
                for ic_id, ic_item in inflection_clozes:
                    if ic_item.syntactic_unit.text.casefold() == surface.casefold():
                        inflection_match = (ic_id, ic_item)
                        break

                if inflection_match is not None:
                    item_id, item = inflection_match
                    resolved_item = item
                    resolved_item_id = item_id
                    db_translation = item.syntactic_unit.translation or None

                    # Components for progress = just the production direction
                    components = [item.directions.get(Direction.PRODUCTION)]
                else:
                    # Step 2: resolve the base card — lemma lookup (cached),
                    # surface fallback (its own cache), the spelling-variant
                    # card ('mot, imot'), then the deck's own Inflections table
                    # ('ferskt' under 'fersk', consulted LAST so a form that is
                    # another card's headword still resolves to that card).
                    # Clozes-only verbs (e.g. biti) have no base card — None.
                    result = (
                        None
                        if readings.card_free[i]
                        else _resolve_base_card(
                            db,
                            readings.card_surfaces[i],
                            lemma,
                            base_cache,
                            surface_base_cache,
                            variant_index,
                            inflection_index,
                            lesson.language_code,
                            token_upos,
                            gloss or "",
                        )
                    )
                    if result is not None:
                        item_id, item = result
                        resolved_item = item
                        resolved_item_id = item_id
                        db_translation = item.syntactic_unit.translation or None

                        # Components = base directions plus each inflection cloze's production
                        components = list(item.directions.values())
                        for _ic_id, ic_item in inflection_clozes:
                            components.append(ic_item.directions[Direction.PRODUCTION])
                        # ...plus the production of a BASE cloze covering this word.
                        # A word that cannot be pictured gets its production card as a
                        # cloze, which is a separate Anki note and so a separate
                        # collocation. Without this the word is measured on its vocab
                        # row alone, which has no production direction — so mastery
                        # imputes the absent-production 0.0 and the word reads
                        # half-mastered forever, with the card that completes it
                        # sitting unread in the next row.
                        covering = base_cloze_cache.get(item_id, _UNSET)
                        if covering is _UNSET:
                            covering = db.get_covering_cloze(item_id)
                            base_cloze_cache[item_id] = covering
                        if covering is not None:
                            # Appended unconditionally: `valid_components` below
                            # already drops None, so guarding here would only add
                            # a branch nothing can reach.
                            components.append(covering[1].directions.get(Direction.PRODUCTION))
                    else:
                        # Step 3: Unknown
                        components = []

                srs_state = "unknown"
                active_dir: Direction | None = None
                active_direction_str: str | None = None
                active_state_val: str = "unknown"
                card_type: str | None = None
                is_due_flag: bool = False
                progress_val: float | None = None
                inflectable_flag: bool = False
                inflection_feature_val: str | None = None
                recognition_reviewable_flag: bool = False
                recognition_state_val: str | None = None
                recognition_is_due_flag: bool = False
                well_known_flag: bool = False
                understand_band: str | None = None
                produce_band: str | None = None
                understand_stability: float | None = None
                produce_stability: float | None = None
                understand_progress: float | None = None
                produce_progress: float | None = None
                overdue_ratio_val: float | None = None
                due_in_days_val: int | None = None
                production_due_flag: bool = False

                # Step 3b: Check card-less ignore list (inside the Step-3 unknown branch only)
                if readings.card_free[i]:
                    srs_state = active_state_val = CARD_FREE
                elif resolved_item is None and lemma.lower() in ignored_lemmas:
                    srs_state = "ignored"
                    active_state_val = "ignored"
                    progress_val = None
                    inflectable_flag = False

                if resolved_item is not None:
                    item = resolved_item
                    srs_state = item.state.value
                    card_type = item.syntactic_unit.card_type
                    active_dir = resolve_active_direction(item)
                    active_direction_str = active_dir.value
                    active_ds = item.directions[active_dir]
                    active_state_val = active_ds.state.value
                    is_due_flag = clock.is_due(resolved_item_id, active_ds)
                    overdue_ratio_val = clock.overdue_ratio(resolved_item_id, active_ds)
                    due_in_days_val = clock.due_in_days(resolved_item_id, active_ds)
                    # Twin rails (bd tunatale-yh47): per-direction mastery bands.
                    # A word resolved to an exact-surface inflection cloze reads
                    # its PRODUCTION from the cloze itself, but its UNDERSTAND
                    # from the base card step 2 of the resolution order would
                    # have found for this lemma ("none" when there is no base) —
                    # never a second lookup path. Any other resolved card is its
                    # own rails. Ignored/unknown/untracked words keep the None
                    # defaults above.
                    if inflection_match is not None:
                        base_result = _resolve_base_card(
                            db,
                            readings.card_surfaces[i],
                            lemma,
                            base_cache,
                            surface_base_cache,
                            variant_index,
                            inflection_index,
                            lesson.language_code,
                            token_upos,
                            gloss or "",
                        )
                        rail_rec = (
                            base_result[1].directions.get(Direction.RECOGNITION) if base_result is not None else None
                        )
                        rail_prod = item.directions.get(Direction.PRODUCTION)
                    else:
                        rail_rec = item.directions.get(Direction.RECOGNITION)
                        rail_prod = item.directions.get(Direction.PRODUCTION)
                    production_due_flag = rail_prod is not None and clock.is_due(resolved_item_id, rail_prod)
                    understand_band = direction_band(rail_rec)
                    produce_band = direction_band(rail_prod)
                    understand_stability = band_stability(understand_band, rail_rec)
                    produce_stability = band_stability(produce_band, rail_prod)
                    understand_progress = side_progress(rail_rec)
                    produce_progress = side_progress(rail_prod)
                    # Read-ahead keys off RECOGNITION specifically (not active_dir):
                    # reading always evidences recognition, even after the active
                    # direction has flipped to production on graduation.
                    rec_ds = item.directions.get(Direction.RECOGNITION)
                    recognition_reviewable_flag = rec_ds is not None and _is_read_reviewable(rec_ds)
                    recognition_state_val = rec_ds.state.value if rec_ds is not None else None
                    recognition_is_due_flag = clock.is_due(resolved_item_id, rec_ds) if rec_ds is not None else False
                    # A due card is never "known": the preview applies the same
                    # guard (it defers only "ahead" cards), and the mastery
                    # line's due bucket relies on the two being exclusive. Under
                    # the due-date horizon (bd tunatale-38z9) `is_well_known`
                    # enforces that itself — a due card is 0 days out, never 90 —
                    # so this clause is belt-and-braces rather than load-bearing.
                    # It stays because the bucket's correctness should not rest
                    # on a reader deriving that.
                    well_known_flag = is_well_known(rec_ds, today) and not recognition_is_due_flag
                    valid_components = [c for c in components if c is not None]
                    progress_val = compute_mastery_progress(valid_components)

                    if surface.lower() != lemma.lower():
                        feature_str = _inflection_feature_for(token_analysis, lesson.language_code)
                        if feature_str and is_a1_morphology_feature(feature_str, lesson.language_code):
                            base_prod = item.directions.get(Direction.PRODUCTION)
                            if base_prod is None:
                                # Same predicate the /inflection-clozes gate uses:
                                # a word whose production card is a base cloze can
                                # be produced, so the affordance must open for it.
                                # Plain `.get()`: the cache only ever holds None or
                                # a tuple, so a miss and a cached "no covering
                                # cloze" mean the same thing here. (The _UNSET
                                # sentinel matters only where a miss must trigger
                                # a query — the components block above.)
                                covering_for_gate = base_cloze_cache.get(resolved_item_id)
                                if covering_for_gate is not None:
                                    base_prod = covering_for_gate[1].directions.get(Direction.PRODUCTION)
                            base_prod_state = base_prod.state if base_prod is not None else None
                            if base_prod_state in (SRSState.REVIEW, SRSState.KNOWN) and inflection_match is None:
                                inflectable_flag = True
                                inflection_feature_val = feature_str

                # For clozes-only verbs with no resolvable card, still check
                # inflectable — they are ungated (no base required).
                if (
                    resolved_item is None
                    and is_clozes_only_verb(lemma, lesson.language_code)
                    and surface.lower() != lemma.lower()
                ):
                    feature_str = _inflection_feature_for(token_analysis, lesson.language_code)
                    if (
                        feature_str
                        and is_a1_morphology_feature(feature_str, lesson.language_code)
                        and inflection_match is None
                    ):
                        inflectable_flag = True
                        inflection_feature_val = feature_str

                # DB translation wins; fall back to the lesson's gloss.
                translation = db_translation if db_translation else gloss

                known_marked_flag = resolved_item_id is not None and db.is_known_marked(resolved_item_id)
                word_parts = (
                    None
                    if surface.casefold().replace("-", "") in names
                    else course_parts.get(surface.casefold())
                    or parts_line(lesson.language_code, surface, gloss or translation or "")
                    or joined_parts_line(lesson.language_code, lemma, readings.markers[i])
                )

                words.append(
                    WordToken(
                        surface=surface,
                        prefix_punct=prefix_punct,
                        suffix_punct=suffix_punct,
                        lemma=lemma,
                        srs_state=srs_state,
                        srs_item_id=resolved_item_id,
                        translation=translation,
                        gloss=gloss,
                        parts=word_parts,
                        chart=chart_link(lesson.language_code, surface, gloss or translation or "")
                        if word_parts is not None
                        else None,
                        card_type=card_type,
                        active_state=active_state_val,
                        active_direction=active_direction_str,
                        is_due=is_due_flag,
                        progress=progress_val,
                        inflectable=inflectable_flag,
                        inflection_feature=inflection_feature_val,
                        known_marked=known_marked_flag,
                        recognition_reviewable=recognition_reviewable_flag,
                        recognition_state=recognition_state_val,
                        recognition_is_due=recognition_is_due_flag,
                        production_due=production_due_flag,
                        well_known=well_known_flag,
                        understand_band=understand_band,
                        produce_band=produce_band,
                        understand_stability=understand_stability,
                        produce_stability=produce_stability,
                        understand_progress=understand_progress,
                        produce_progress=produce_progress,
                        overdue_ratio=overdue_ratio_val,
                        due_in_days=due_in_days_val,
                        production_request=None
                        if resolved_item_id not in production_requests
                        else ("asked" if production_requests[resolved_item_id] else "offer"),
                    )
                )

            # Annotate collocation spans
            span_annotations = match_spans(
                phrase_span_keys(surfaces, span_lemmas, exact_form_phrases), collocation_index
            )
            span_cache: dict[int, tuple[str, str, str | None, float | None, bool, str, str]] = {}
            for word, (span_id, is_start) in zip(words, span_annotations, strict=True):
                word.collocation_span_id = span_id
                word.collocation_start = is_start
                if span_id is None:
                    continue
                cached = span_cache.get(span_id)
                if cached is None:
                    _, coll_item, _ = db.get_collocation_by_id(span_id)
                    coll_active_ds = coll_item.directions.get(resolve_active_direction(coll_item))
                    cached = (
                        coll_item.state.value,
                        coll_item.syntactic_unit.text,
                        coll_item.syntactic_unit.translation or None,
                        compute_mastery_progress(coll_item.directions.values()),
                        coll_active_ds is not None and clock.is_due(span_id, coll_active_ds),
                        direction_band(coll_item.directions.get(Direction.RECOGNITION)),
                        direction_band(coll_item.directions.get(Direction.PRODUCTION)),
                    )
                    span_cache[span_id] = cached
                (
                    word.collocation_srs_state,
                    word.collocation_lemma,
                    word.collocation_translation,
                    word.collocation_progress,
                    word.collocation_is_due,
                    word.collocation_understand_band,
                    word.collocation_produce_band,
                ) = cached

            # Reconstruct with each token's surrounding punctuation, not the bare
            # surface join — the sentence is used as a card's source_sentence, and
            # dropping punctuation produces clozes/examples like "Koliko časa imaš"
            # missing the "?" and breaks exact sentence-translation lookups.
            dialogue_lines.append(
                DialogueLine(
                    role=phrase.role,
                    character=character,
                    words=words,
                    sentence=" ".join(f"{w.prefix_punct}{w.surface}{w.suffix_punct}" for w in words),
                )
            )

    return TranscriptData(
        key_phrases=list(lesson.key_phrases),
        dialogue_lines=dialogue_lines,
    )
