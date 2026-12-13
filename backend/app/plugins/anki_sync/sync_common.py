"""Leaf helpers shared across the sync modules — no internal sync imports.

Moved verbatim out of ``app/anki/sync.py`` (Phase 9 mechanical split): constants,
exceptions, the record/report dataclasses, the Cloze ``Back Extra`` text utils,
and the time helpers. ``app.plugins.anki_sync.sync`` re-exports everything here, so external
imports (tests, archive scripts) keep working unchanged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import NamedTuple

from app.models.srs_item import Direction
from app.models.syntactic_unit import BackField
from app.plugins.anki_sync.sqlite_reader import extract_translation
from app.srs.anki_mirror.rollover import local_today_rollover

KNOWN_ANKI_SCHEMA_VER = 18

# Stage 3b: absolute tolerance for FSRS memory-state comparison between the
# forward-step replay and Anki's cards.data. Matches the strict threshold in
# app/anki/measure_stage3b_premise.py (lines 369/377).
_FSRS_REPLAY_TOLERANCE = 0.01


class DuplicateNoteError(Exception):
    """Raised by OfflineWriter.create_note when the note guid already exists."""

    def __init__(self, note_id: int) -> None:
        super().__init__(f"duplicate note: note_id={note_id}")
        self.note_id = note_id


class OrphanThresholdExceededError(Exception):
    """Refuse to reset Anki ids when too many TT rows look orphaned.

    Trips when >25% of linked directions reference card_ids that are not in
    the live Anki collection — usually a sign the configured deck path is
    pointing at the wrong file, in which case wholesale ID reset would erase
    the user's actual sync state.
    """


@dataclass
class CardRecord:
    anki_card_id: int
    ord: int
    queue: int
    reps: int
    lapses: int
    stability: float
    difficulty: float
    due_at: datetime
    anki_due: int | None = None
    anki_card_mod: int | None = None
    last_review: datetime | None = None
    last_review_ms: int | None = None
    # MIN(revlog.id) for this card. Used by sync_pull to detect the
    # NEW→graded transition when local_dir.prior_state is None (a record
    # written before prior_state was set during sync; self-heal on re-sync).
    first_review_ms: int | None = None
    # False when the source (e.g. AnkiConnect cardsInfo) does not reliably expose
    # FSRS stability/difficulty/due_at — sync_pull then preserves local FSRS
    # state instead of overwriting it with the placeholder values above.
    fsrs_known: bool = True
    card_type: int = 0  # Anki's cards.type (0=New, 1=Learn, 2=Review, 3=Relearn)
    # Required to mirror Anki's queue=1 learning state. Without these, a graded
    # card resumes through the FSRS REVIEW branch and graduates prematurely.
    left: int | None = None
    # What this card reviews, resolved by the reader from the note's notetype
    # (``field_map.direction_for_ord``). Required, never derived from ``ord`` here:
    # ord 0 is PRODUCTION on the Pimsleur notetype (tunatale-w4m7.8).
    direction: Direction = field(kw_only=True)


@dataclass
class NoteRecord:
    anki_note_id: int
    anki_guid: str
    l2_text: str
    translation: str
    # ``None`` = this notetype has no Note field (every vocab notetype): no
    # opinion, so the pull heal must not overwrite TT's local note
    # (tunatale-rcol). Only a cloze's Back Extra carries one.
    note: str | None
    disambig_key: str
    mod: int
    cards: list[CardRecord]
    sentence_translation: str = ""
    article: str | None = ""
    extras: tuple[BackField, ...] | None = field(default_factory=tuple)
    is_cloze: bool = False
    # Whether the note's notetype has an ``Image`` field. ``None`` when the
    # collection carries no field metadata (minimal test collections): unknown,
    # so nothing is concluded from it. False takes the word off the image-repair
    # queue — a picture could never reach such a card (tunatale-w4m7.8).
    image_field: bool | None = None
    # A "TT Sentence" note (tunatale-h0q3.55): one note, a card per row of a
    # lesson line. Its text fields are empty (TT authors them); sync_pull resolves
    # each card's row by card id, and nothing imports such a note as a new row.
    sentence_note: bool = False


@dataclass
class SyncConflict:
    guid: str
    direction: str | None
    field: str
    local_value: str | None
    remote_value: str | None
    resolution: str


@dataclass
class RecomputeDivergence:
    collocation_id: int
    direction: str
    replay_stability: float
    replay_difficulty: float
    anki_stability: float
    anki_difficulty: float


@dataclass
class PullReport:
    notes_updated: int = 0
    directions_updated: int = 0
    #: Directions NOT written because only a new card's placeholder ``due_at``
    #: moved (Layer 110): every new card on the day's first sync. Counted apart so
    #: ``directions_updated`` (soak ``pull_dirs``) means real Anki-side changes.
    placeholder_dues: int = 0
    conflicts: list[SyncConflict] = field(default_factory=list)
    recompute_divergences: list[RecomputeDivergence] = field(default_factory=list)
    skipped_unknown_guid: int = 0


@dataclass
class PushReport:
    notes_pushed: int = 0
    directions_pushed: int = 0
    #: Field-push branch counters. `notes_pushed` alone cannot distinguish "the
    #: push did nothing because there was nothing to do" from "the push tried and
    #: nothing landed" — the ambiguity that let tunatale-w7sd be mis-diagnosed as
    #: a P1 (tunatale-7rx7).
    rows_considered: int = 0
    no_anki_id: int = 0
    no_fields: int = 0
    stray_dropped: int = 0
    #: Writes attempted that changed nothing: the note is absent from the
    #: collection being written (tt_collection during peer-sync). Only expressible
    #: since update_note_fields reports whether it wrote (tunatale-7p4f).
    write_noop: int = 0


@dataclass
class CreateNewReport:
    count: int = 0
    created: int = 0
    linked: int = 0
    skipped: int = 0
    notes_created_from_anki: int = 0
    image_ok: int = 0
    image_no_results: int = 0
    image_failed: int = 0
    #: Cards minted WITHOUT a picture because every one fetched was already on
    #: another card. Apart from ``image_ok``: the fetch succeeded, the card got
    #: nothing, and the image repair queue is what picks it up.
    image_duplicate: int = 0
    #: Vocab words held unlinked because the mint notetype is not in the collection.
    no_notetype: int = 0
    #: Lesson lines (their line keys) held unlinked because the "TT Sentence" notetype is not in
    #: the collection (tunatale-h0q3.68): reported to the screen, not only logged.
    sentence_lines_held: list[str] = field(default_factory=list)


class ClozeMaterial(NamedTuple):
    """A note's own raw material for a cloze production card.

    ``examples`` / ``inflections`` are the unparsed field values;
    ``upos`` is the note's part of speech mapped onto a UPOS tag (None when the
    notetype declares no mapping), which is what lets the closed-class routing
    go through the language registry instead of matching deck labels.
    """

    examples: str
    inflections: str
    upos: str | None


@dataclass
class PromotionReport:
    """One sync's worth of just-in-time production minting.

    ``awaiting`` is the backlog *before* this run — the drain's denominator, so
    progress is visible rather than inferred. ``adopted`` counts cards Anki had
    already generated and TT merely linked (the stranding self-heal), which is
    not new capability for the learner and so is reported apart from ``minted``.

    ``clozed`` is the other shape a word can be promoted into: one that cannot
    be pictured (closed-class, or its image search came back empty) gets a cloze
    production card built from the note's own example sentence. It is counted
    apart from ``minted`` because it lands a TT row, not an Anki card — the next
    sync's ``sync_create_new`` mints the note.

    ``unservable`` is the residue neither shape can serve: no image AND no
    clozable sentence. That is the population the (unbuilt) LLM tier is for, and
    those words are re-attempted every sync. ``no_template`` is the note whose
    notetype cannot carry a production card at all.

    ``awaiting_image`` counts words the sync declined to serve because
    ``prestage_production_images`` has not fetched a picture for them yet. It is
    not an error and not a backlog of its own — those words sit at the head of
    the deck-ordered queue and mint on a later sync. A number that stays high
    across syncs means the pre-stage is not keeping up (or is failing), which is
    the one thing this counter exists to make visible: before it, the sync
    covered for a lagging pre-stage by fetching inline, and the only symptom was
    a 30-160s sync (tunatale-byw).
    """

    awaiting: int = 0
    minted: int = 0
    adopted: int = 0
    clozed: int = 0
    unservable: int = 0
    no_template: int = 0
    awaiting_image: int = 0


_BACK_EXTRA_TRANS = re.compile(r"^\s*<i>([^<]+)</i>\s*<br\s*/?>\s*<br\s*/?>\s*(.*)", re.DOTALL)
_BACK_EXTRA_SENT = re.compile(
    r"^\s*<i>([^<]+)</i>\s*<br\s*/?>\s*<br\s*/?>\s*<span class=\"st\">([^<]*)</span>\s*(.*)", re.DOTALL
)
_SOUND_TAG = re.compile(r"\s*\[sound:[^\]]+\]\s*")


def _strip_sound_tags(back_extra: str) -> str:
    """Remove trailing [sound:...] tags + trailing <br> from a Back Extra string."""
    stripped = _SOUND_TAG.sub("", back_extra)
    stripped = re.sub(r"(?:<br\s*/?>)*\s*$", "", stripped)
    return stripped.rstrip()


def extract_cloze_translation(back_extra: str) -> str:
    """Extract word-level translation from a Cloze note's back_extra (<i>…) field."""
    back_extra = _strip_sound_tags(back_extra)
    m = _BACK_EXTRA_SENT.match(back_extra) or _BACK_EXTRA_TRANS.match(back_extra)
    if m:
        return m.group(1).strip()
    # No leading <i>WORD</i> means there is no word-level translation. The
    # bare-text fallback below exists only for legacy notes that stored the
    # translation as plain text. A morphology cloze (e.g. biti) carries a
    # grammar / sentence span but no <i> — HTML-stripping it here would leak the
    # grammar hint ("biti, 3rd person singular") into the translation column on
    # every sync_pull, so treat the word translation as empty.
    if 'class="grammar"' in back_extra or 'class="st"' in back_extra:
        return ""
    return extract_translation(back_extra)


def extract_cloze_sentence_translation(back_extra: str) -> str:
    """Extract sentence-level translation from a Cloze note's back_extra (<span class="st">…)."""
    back_extra = _strip_sound_tags(back_extra)
    m = _BACK_EXTRA_SENT.match(back_extra)
    if m:
        return m.group(2).strip()
    return ""


def build_cloze_back_extra(
    translation: str,
    sentence_translation: str,
    note: str = "",
    grammar: str = "",
    sentence_audio_filename: str | None = None,
) -> str:
    """Compose a Cloze note's `Back Extra` field from its parts.

    Format: ``<i>WORD</i><br><br><span class="st">SENTENCE</span><br><br>NOTE<br><br><span class="grammar">GRAMMAR</span><br><br>[sound:filename]``,
    skipping any empty part. Single source of truth for both card creation
    (sync_create_new) and edit-push (sync_push).
    """
    parts: list[str] = []
    if translation:
        parts.append(f"<i>{translation}</i>")
    if sentence_translation:
        parts.append(f'<span class="st">{sentence_translation}</span>')
    if note:
        parts.append(note)
    if grammar:
        parts.append(f'<span class="grammar">{grammar}</span>')
    if sentence_audio_filename:
        parts.append(f"[sound:{sentence_audio_filename}]")
    return "<br><br>".join(parts)


_GRAMMAR_SPAN = re.compile(r'(?:<br\s*/?>)*\s*<span class="grammar">.*?</span>\s*(?:<br\s*/?>)*', re.S)
_EDGE_BREAKS = re.compile(r"^(?:\s*<br\s*/?>)+|(?:<br\s*/?>\s*)+$")


def extract_cloze_note(back_extra: str) -> str:
    """Extract note body from a Cloze note's back_extra (after translation/sentence spans).

    The grammar span is not the note's: :func:`build_cloze_back_extra` writes it from
    the ``grammar`` field, so reading it back into the note added one copy of the hint
    per push-pull round trip (the owner saw it three times on one card, 2026-10-22).
    """
    back_extra = _strip_sound_tags(back_extra)
    m = _BACK_EXTRA_SENT.match(back_extra)
    if m:
        body = m.group(3)
    elif m := _BACK_EXTRA_TRANS.match(back_extra):
        body = m.group(2)
    else:
        return ""
    body = _GRAMMAR_SPAN.sub("<br><br>", body)
    return _EDGE_BREAKS.sub("", body.strip()).strip()


def _ms_to_datetime(ms: int | None) -> datetime | None:
    """Convert an epoch-milliseconds revlog id to a UTC datetime (None passes through)."""
    return datetime.fromtimestamp(ms / 1000, tz=UTC) if ms is not None else None


# Single-sourced in app.srs.anki_mirror.rollover; the legacy name stays importable here
# (and via the app.plugins.anki_sync.sync facade) for existing call sites and tests.
_local_today_4am = local_today_rollover
