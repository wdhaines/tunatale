"""AnkiSync — the TT↔Anki reconcile engine (pull / push / create-new / orphans).

Moved verbatim out of ``app/anki/sync.py`` (Phase 9 mechanical split), together
with its module-level pull helpers. ``app.plugins.anki_sync.sync`` re-exports the public
names, so existing imports and ``patch("app.plugins.anki_sync.sync.AnkiSync.…")`` targets
keep working (class-attribute patches bind to this class object regardless of
the importing module).
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import UTC, datetime

from app.audio.cloze_tts import synthesize_cloze_audios
from app.cards.cloze_prestage import cloze_cache_key
from app.cards.cloze_source import ClozeChoice, choose_cloze_sentence
from app.cards.dictionary_extras import also_line, note_layers_for_meaning
from app.cards.drawn_picture import drawn_picture
from app.cards.media.audio_prestage import mint_audio_mode
from app.cards.media.prestage import write_pass_summary
from app.cards.media.ui_prestage import held_media
from app.cards.media.vocab_media import audio_filename as _audio_filename
from app.cards.media.vocab_media import image_filename as _image_filename
from app.cards.media.vocab_media import image_no_other_card_holds as _image_no_other_card_holds
from app.cards.media.vocab_media import store_tt_media as _store_tt_media
from app.cards.media.vocab_media import taken_by_another as _taken_by_another
from app.cards.sentence_notetype import NAME as SENTENCE_NOTETYPE
from app.cards.vocab_notetype import ALSO_FIELD, mark_same_front, unmark_same_front
from app.common.guid import compute_guid
from app.config import settings
from app.languages import (
    card_surface_variants,
    cloze_answer_spelling,
    dictionary_note_fields,
    get_language,
    get_tts_voice,
    get_ui_cards_path,
    get_vocab_notetype,
)
from app.llm.cloze_quality import UNJUDGED, carries_a_blank
from app.models.srs_item import Direction, DirectionState, Rating, RevlogRow, SRSItem, SRSState
from app.models.syntactic_unit import SyntacticUnit, serialize_extras
from app.plugins.anki_sync.sqlite_reader import queue_to_state
from app.plugins.anki_sync.sync_common import (
    _FSRS_REPLAY_TOLERANCE,
    KNOWN_ANKI_SCHEMA_VER,
    CardRecord,
    CreateNewReport,
    DuplicateNoteError,
    NoteRecord,
    OrphanThresholdExceededError,
    PromotionReport,
    PullReport,
    PushReport,
    RecomputeDivergence,
    SyncConflict,
    _local_today_4am,
    build_cloze_back_extra,
)
from app.srs.anki_mirror.protobuf_wire import anki_today_col_day, col_day_for_review_due_at
from app.srs.anki_mirror.queue_stats import (
    resolve_bury_new,
    resolve_bury_review,
    resolve_learning_steps,
    resolve_relearning_steps,
)
from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today
from app.srs.contrast_card import cloze_note_text
from app.srs.database import SRSDatabase
from app.srs.db_sync import pushed_view
from app.srs.direction_fields import SyncDiff, sync_diff
from app.srs.drill_card import DrillCard, drill_card, is_drill_key
from app.srs.fsrs import (
    MANUAL_REVIEW_KIND,
    _compute_review_kind,
    _compute_revlog_interval,
    _learning_revlog_interval,
    _parse_left,
    _step_secs,
    is_day_level_last_review,
    manual_revlog_row,
    review_interval_for_due,
    revlog_secs_interval,
    secs_until_rollover,
)
from app.srs.function_words import is_function_word, make_cloze_text, uncloze_text
from app.srs.grade_undo import drop_snapshot_if_pushed
from app.srs.lemmatizer import headword_lemma
from app.srs.lesson_cards import COURSE_SOURCE
from app.srs.note_assembly import NO_ANSWER_TAKE, drill_note_parts, line_note_parts
from app.srs.sentence_card import is_sentence_key, sentence_card
from app.srs.sentence_note import PICTURE_MEDIA, cloze_numbers_in, cloze_ords
from app.srs.ui_cards import UI_SOURCE, UI_TAG, UiCard, UiRelease, load_ui_cards, release_ui_cards
from app.srs.waiting_drills import DrillRelease, release_waiting_drills
from app.storage.store import ContentStore

# Logger name pinned to "app.anki.sync": BURY_TRACE assertions in
# tests/test_anki_sync_pull.py (caplog.at_level(..., logger="app.anki.sync"))
# and the log-forensics docs reference this exact name.
_log = logging.getLogger("app.anki.sync")

#: Production cards minted per sync (settled with the user 2026-08-15). The
#: drain is paced on purpose: at a 3 new-cards/day introduction cap a backlog of
#: ~1550 words is years of queue, so minting faster than the learner can meet
#: the cards buys nothing and costs one image fetch each. This is why the bulk
#: backfill of 2990 cards was rejected — see
#: `.beads-tasks/briefs/design-no-production-cards-2026-08.md`.
PRODUCTIONS_PER_SYNC = 10

#: Candidates read per sync. Deliberately far larger than the mint budget: a
#: word this phase cannot serve (its notetype can't carry a production card, or
#: its image search came back empty) must not wedge the drain behind it. Reading
#: a row is one indexed query; only mints and image fetches are budgeted.
PRODUCTION_SCAN_LIMIT = 200

#: Fraction of a deck's notes that must be structurally recognition-only before
#: the tripwire fires. The measured shares sit far either side of it — Slovene
#: 7.2%, Norwegian 99.4% before its migration — so this is a wide gap, not a
#: tuned knob. See ``AnkiSync.warn_if_recognition_only_deck``.
RECOGNITION_ONLY_WARN_SHARE = 0.5


def _anki_moved(ds: DirectionState, anki_state: dict | None) -> bool:
    """True when Anki's card ``mod`` differs from the one TT last stored: another device wrote the card since TT
    last pulled it or (Layer 99) since TT's own push wrote it. An unknown ``mod`` counts as unchanged."""
    return anki_state is not None and anki_state.get("mod") is not None and anki_state["mod"] != ds.anki_card_mod


def _direction_differs(local: DirectionState, candidate: DirectionState) -> bool:
    """Return True only if a sync-relevant field changed between local and candidate.

    The compared set derives from the field registry
    (``app/srs/direction_fields.py`` — ``sync_comparable=True`` entries, with
    per-field reasons there). Excluded fields (e.g. last_synced_at,
    last_rating) don't trigger a write on their own, so benign bookkeeping
    updates stay no-ops. Never hand-enumerate fields here again — Layers
    17/35/37 were each a field missing from this list. A new card's placeholder
    ``due_at`` moving alone is not a change either (Layer 110, ``sync_diff``).
    """
    return sync_diff(local, candidate) is SyncDiff.CHANGED


def _resolve_prior_state(
    local_dir: DirectionState,
    new_state: SRSState,
    *,
    first_review_ms: int | None = None,
    today_start_ms: int | None = None,
) -> SRSState | None:
    """Return the `prior_state` to write on a sync-merged direction.

    On a state-class transition (e.g. NEW → LEARNING after Anki graded a fresh
    card), `prior_state` captures the local-side state before the transition so
    later queries can identify the event — most importantly
    `count_new_introduced_today`, which filters by `prior_state='new'` to mirror
    Anki's `newToday` counter. When state is unchanged (a no-op sync, or
    within-state grade), preserve `local_dir.prior_state` so earlier transition
    bookkeeping isn't clobbered.

    Self-heal: if Anki's first revlog for this card is today AND the card
    isn't currently in NEW state, force `prior_state='new'` regardless of
    the current value. This covers two cases:
      1. Pre-fix data where sync_pull didn't write prior_state at all.
      2. Cards introduced today that later graduated to REVIEW the same day —
         the LEARNING→REVIEW transition can clobber 'new' in the grade
         endpoint; this restores it. Matches Anki's `newToday` counter
         (sticky for the day, never decremented).
    """
    if new_state != local_dir.state:
        return local_dir.state

    if (
        new_state != SRSState.NEW
        and first_review_ms is not None
        and today_start_ms is not None
        and first_review_ms >= today_start_ms
    ):
        return SRSState.NEW

    return local_dir.prior_state


def _resolve_introduced_at(
    local_dir: DirectionState,
    new_state: SRSState,
    *,
    first_review_ms: int | None,
) -> datetime | None:
    """Return the `introduced_at` to write on a sync-merged direction.

    Layer 26: introduced_at is stamped exactly once per card's intro arc — on
    the first NEW→non-NEW transition observed in EITHER app. Preserves an
    already-set value (sticky for the card's lifetime). Else, if Anki shows
    the card has been graded (new_state != NEW) and we know when Anki's first
    revlog row landed, anchor to that timestamp so `count_new_introduced_today`
    reflects Anki-side introductions after sync.
    """
    if local_dir.introduced_at is not None:
        return local_dir.introduced_at
    if new_state == SRSState.NEW:
        return None
    if first_review_ms is None:
        return None
    return datetime.fromtimestamp(first_review_ms / 1000, tz=UTC)


def _anki_step_ahead(anki_left: int | None, local_left: int | None) -> bool:
    """Return True iff Anki's `total_remaining` is strictly less than TT's.

    Anki encodes `left = today_left * 1000 + total_remaining`; only the low 3
    digits drive the state machine (rslib/.../card/mod.rs:218). A smaller
    `total_remaining` in Anki means Anki has graded the card more times — it's
    further along the learning steps than TT. Used by sync_pull (Fix 2) and
    sync_push (Fix 3) to defer to whichever app has more progress.

    Returns False when either value is missing or zero — there's no "ahead"
    relationship to compare against.
    """
    anki_tr = _parse_left(anki_left)
    local_tr = _parse_left(local_left)
    return anki_tr > 0 and local_tr > 0 and anki_tr < local_tr


def _tt_memory_newer(local_dir: DirectionState, card_rec: CardRecord) -> bool:
    """True when TT's last grade postdates Anki's FSRS memory-state timestamp.

    Layer 70. ``card_rec.last_review`` is lrt-derived when ``cards.data`` has
    ``lrt`` (parse_fsrs_data prefers it) — i.e. the timestamp of the last grade
    Anki's stored s/d actually incorporate. A TT grade newer than that means
    Anki's memory state is stale relative to TT's: sync_push wrote scheduling +
    revlog for the grade but pull must not let Anki's pre-grade s/d win.
    Strict ``>`` so an equal timestamp (the same grade already round-tripped)
    keeps the take-Anki default; either side missing keeps it too.

    Layer 72: a midnight-UTC local ``last_review`` is `parse_fsrs_data`'s
    day-level reconstruction round-tripped back from a no-lrt Anki card, not
    a TT grade time (TT-native grades stamp sub-second ``now``). Day
    truncation can overshoot the real grade by up to 24h, so it may postdate
    Anki's lrt — without this check the guard protected a placeholder s/d
    against every future pull (the stuck upogniti card, 2026-06-12).

    Layer 96: compared in WHOLE SECONDS, the resolution ``lrt`` has. The push
    writes ``lrt = int(last_review.timestamp())`` while TT keeps microseconds,
    so a full-precision ``>`` stayed true after the grade had round-tripped:
    the guard was on for good on every card TT graded last, and an Anki
    recompute (Optimize, a weights change) never reached it and was never
    logged (tunatale-ta88; 1,422 Norwegian and 371 Cebuano directions held a
    stale stability when measured 2026-11-16).
    """
    return (
        local_dir.last_review is not None
        and not is_day_level_last_review(local_dir.last_review)
        and card_rec.last_review is not None
        and int(local_dir.last_review.timestamp()) > int(card_rec.last_review.timestamp())
    )


# Layer 35: bury_kind split (sched/user/None).
# Layer 39 (2026-05-17): queue=-2 now maps to 'sched', not 'user'.
# String-keyed map (TT state value → Anki cards.queue) used by the sync_push
# backfill, which iterates raw DB rows. Avoids re-parsing into the SRSState enum.
_STATE_VALUE_TO_ANKI_QUEUE: dict[str, int] = {
    SRSState.NEW.value: 0,
    SRSState.LEARNING.value: 1,
    SRSState.RELEARNING.value: 1,
    SRSState.REVIEW.value: 2,
}


def _bury_kind_from_queue(queue: int) -> str | None:
    """Return the bury kind for an Anki queue value, or None when not buried.

    Both ``queue=-2`` and ``queue=-3`` map to ``'sched'`` so the daily
    unbury sweep releases them at TT's rollover, matching Anki's own
    behavior (``unbury_on_day_rollover`` releases both, see
    ``rslib/storage/card/sqlwriter.rs:471-476``).

    The Anki *source* claims grade-time sibling-bury writes ``queue=-3``
    (sched) and only explicit UI actions write ``queue=-2`` (user). The
    Anki *binary* contradicts that: grading a card via
    ``col.sched.answerCard`` places the sibling at ``queue=-2``,
    verified 2026-05-17 against a copy of the user's collection. Per
    rule 13 (``.claude/rules/anki-queue-parity.md``), trust the binary.

    The previous mapping (``queue=-2 → 'user'``) left TT hoarding every
    sibling-bury indefinitely while Anki auto-released them at rollover —
    the 19-card cohort observed on 2026-05-17 and the earlier 140-row
    incident on 2026-05-16 (see ``docs/bury-kind-investigation-*``).
    """
    if queue in (-2, -3):
        return "sched"
    return None


def _derive_revlog_shape(
    ds: DirectionState,
    learn_steps: list[float],
    relearn_steps: list[float],
    col_crt: int | None = None,
) -> tuple[int, int, int]:
    """Compute (type_, ivl, last_ivl) for a revlog row reflecting the actual
    transition, from the post-answer state alone (the push's fallback when no
    tt_revlog row is there to send).

    The intervals come from the fsrs encoder that writes TT's own rows: a
    (re)learning interval from ``fsrs._learning_revlog_interval`` (the unfuzzed
    step, in days once it reaches the next cutoff from the answer time), a review
    one from ``fsrs._compute_revlog_interval``. ``revlog.type`` is the queue the
    card was *in* at rating time — the prior state, not the new state.

    A prior learning step is read with no rating, as Anki reads it: the step at the
    card's index, never the Hard delay (current.rs: current_delay_secs). What the
    fallback cannot know is a prior review's interval (it uses the prior stability).
    """
    stability_days = max(1, round(ds.stability))

    if ds.prior_state is None:
        # Pre-migration row: keep the legacy positive-ivl shape so the rating
        # at least lands in revlog. Future grades populate prior_state and use
        # the precise transition mapping below.
        if ds.state == SRSState.LEARNING:
            type_ = 0
        elif ds.state == SRSState.RELEARNING:
            type_ = 2
        else:
            type_ = 1
        return (type_, stability_days, stability_days)

    # prior_state='new' is sticky over the whole introduction arc (queue-parity
    # rule 7), so on its own it cannot say what the card was answered FROM. A prior
    # ``left`` marks a learning step. With none, the answer came from REVIEW when the
    # card was introduced before this answer: a review answered on the day the card
    # graduated (tunatale-4vik). A first answer is stamped ``introduced_at`` with
    # its own time, and a reset clears the stamp.
    answered_from = ds.prior_state
    if ds.prior_state == SRSState.NEW and ds.prior_left:
        answered_from = SRSState.LEARNING
    elif (
        ds.prior_state == SRSState.NEW
        and ds.introduced_at is not None
        and ds.last_review is not None
        and ds.introduced_at < ds.last_review
    ):
        answered_from = SRSState.REVIEW
    type_ = _compute_review_kind(answered_from)

    if ds.state in (SRSState.LEARNING, SRSState.RELEARNING):
        new_ivl = _learning_revlog_interval(
            ds.state, ds.left, ds.last_rating, learn_steps, relearn_steps, ds.last_review
        )
        if new_ivl is None:
            if ds.state == SRSState.RELEARNING and relearn_steps:
                new_ivl = revlog_secs_interval(
                    _step_secs(relearn_steps[0]), secs_until_rollover(ds.last_review) if ds.last_review else None
                )
            else:
                new_ivl = stability_days
    elif ds.last_review is not None:
        new_ivl = _compute_revlog_interval(ds, ds.last_review, learn_steps, relearn_steps, col_crt)
    else:
        new_ivl = stability_days

    if answered_from == SRSState.NEW:
        last_ivl = 0
    elif answered_from in (SRSState.LEARNING, SRSState.RELEARNING):
        prior = _learning_revlog_interval(
            answered_from, ds.prior_left, None, learn_steps, relearn_steps, ds.last_review
        )
        last_ivl = prior if prior is not None else 0
    elif answered_from == SRSState.REVIEW:
        last_ivl = max(1, round(ds.prior_stability)) if ds.prior_stability is not None else stability_days
    else:
        last_ivl = stability_days

    return (type_, new_ivl, last_ivl)


def _line_placement(rows: list[tuple[str, SRSItem, int]], anki_ords: list[int]) -> tuple[bool, list[int]]:
    """Where a line's new cards go: (is the note a course note, the ords that go to the FRONT anyway).

    A line with any course row is a course note, its cards placed in the course
    region; a row that is not the course's (a blank the learner mined,
    tunatale-h0q3.52) is a TT addition, and goes to the front like the rest of
    them (owner, 2026-11-10). Only the cards the note lacks are placed at all.

    A drill card is never a course note, whatever its row's ``source`` says: it
    goes to the front, untagged, so it is studied with its lesson rather than
    behind the course's backlog (tunatale-5i1p.8; measured live 2026-11-14,
    1,064 new cards ahead of the first one).
    """
    if any(is_drill_key(i.syntactic_unit.disambig_key) for _, i, _ in rows):
        return False, list(anki_ords)
    course = any(i.syntactic_unit.source == COURSE_SOURCE for _, i, _ in rows)
    front = [o for (_, i, _), o in zip(rows, anki_ords, strict=True) if i.syntactic_unit.source != COURSE_SOURCE]
    return course, front


def _on_sentence_note(unit) -> bool:
    """Whether *unit*'s card lives on a "TT Sentence" note: a lesson line's card, or a drill card (5i1p.5).

    A drill row is known by its KEY, not by whether its ``card_data`` reads: a row
    whose card stopped reading (a new required ``DrillCard`` field does that to every
    existing row) still belongs on its note, and ``_plan_sentence_line`` holds it
    there. Taken by the key alone it would fall into the plain-cloze branch.
    """
    return sentence_card(unit) is not None or is_drill_key(unit.disambig_key)


def _split_sentence_notes(records: list[NoteRecord]) -> list[NoteRecord]:
    """*records*, with each "TT Sentence" note split into one record per card (tunatale-h0q3.55)."""
    out: list[NoteRecord] = []
    for rec in records:
        if rec.sentence_note:
            out.extend(replace(rec, cards=[card]) for card in rec.cards)
        else:
            out.append(rec)
    return out


class VocabRosterError(RuntimeError):
    """The collection's vocab notetype lacks a field TT declares; see ``AnkiSync.check_vocab_notetype_roster``."""


class AnkiSync:
    """Orchestrate bidirectional sync between TunaTale and Anki."""

    def __init__(
        self,
        *,
        db: SRSDatabase,
        _reader=None,
        _writer=None,
        _anki_col_ver: int | None = None,
        _anki_col_crt: int,
        language_code: str | None = None,
    ) -> None:
        self._db = db
        # The language THIS reconcile is for. peer_sync hands main() a
        # per-language settings copy, but this module's `settings` is the
        # process-global one, whose target_language is the .env default: on an
        # instance defaulting to Norwegian, a Slovene or Tagalog sync keyed its
        # reverse-imported notes, guids and media as Norwegian (w4m7.8 finding,
        # pinned by test_anki_sync_language_scope.py). None keeps the global,
        # for callers that sync a single configured language.
        self._language_code = language_code if language_code is not None else settings.target_language
        self._anki_col_ver = _anki_col_ver
        # The collection's crt, which every col-day this engine names counts
        # from. Required (tunatale-oksv): sync.py::main always reads it from the
        # collection, and a None here used to send the push's interval math to a
        # UTC-calendar-date fallback that no production sync reaches.
        if _anki_col_crt is None:
            raise ValueError("_anki_col_crt is required")
        self._anki_col_crt = _anki_col_crt
        if _reader is not None:
            self._reader = _reader
        else:
            raise ValueError("_reader is required")

        if _writer is not None:
            self._writer = _writer
        else:
            raise ValueError("_writer is required")

        # Populated by detect_and_reset_orphans; consumed by sync_push to force
        # FSRS state onto cards that were just recreated.
        self._recovered_directions: set[tuple[str, str]] = set()

    def warn_if_guid_collisions(self) -> int:
        """Log a WARNING per group of Anki notes that collapse to one TT guid.

        A TT guid is ``(text, language, disambig_key)`` and TT stores the part of
        speech as disambig, so two notes sharing the same ``(text, POS)`` map to
        ONE collocation holding TWO candidate cards — nothing pins which one
        ``anki_card_id`` follows, and it can silently alternate between them
        (see ``db_sync.set_anki_ids``'s RELINK_TRACE). ``foran`` did exactly that
        from 2026-07-14, splitting one word's review history across both cards
        and leaving TT carrying a due date from the card it wasn't tracking; it
        surfaced only as a phantom "new" card on 2026-08-02.

        **The key must include the disambig.** POS homonyms — ``løfte``
        noun/verb, ``vår`` noun/determinative, ``om`` conj/adv/prep — are
        legitimate separate cards, correctly split by TT into separate pinned
        collocations. A tripwire keyed on the bare surface form would flag all
        17 in the Norwegian deck and be useless.

        Cheap sync-time tripwire, not a correctness gate: it reports, never
        blocks. Returns the number of colliding groups (0 = clean).
        """
        groups: dict[tuple[str, str], list[int]] = {}
        for rec in self._reader.get_note_records():
            if rec.sentence_note:
                continue  # keyed by its line, not its text; it has no l2_text to collide on
            key = (rec.l2_text.casefold(), rec.disambig_key.casefold())
            groups.setdefault(key, []).append(rec.anki_note_id)

        collisions = 0
        for (text, disambig), note_ids in sorted(groups.items()):
            if len(note_ids) > 1:
                collisions += 1
                _log.warning(
                    "GUID_COLLISION text=%r disambig=%r nids=%s — these Anki notes share one TT"
                    " guid, so one collocation has %d candidate cards and may alternate between"
                    " them; grave the redundant note or give them distinct parts of speech",
                    text,
                    disambig,
                    sorted(note_ids),
                    len(note_ids),
                )
        return collisions

    def check_vocab_notetype_roster(self) -> None:
        """Refuse a collection whose vocab notetype lacks a field TT declares for it (tunatale-fau0.1).

        ``create_note`` builds a note from the COLLECTION's field names, so a field TT
        writes and the notetype lacks is dropped without a word, and the pull reads the
        missing field as blank and heals it off TT's rows. That is the window between
        deploying a field and running its schema migration (review A1: 25 Cebuano cards
        lose their short-form line). The sync stops instead, before any phase, naming
        what to run. A collection without the notetype passes: its own migration makes it.
        """
        vocab = get_vocab_notetype(self._language_code)
        if vocab is None:
            return
        names = self._reader.get_notetype_field_names(vocab.name)
        if names is None:
            return
        missing = [f for f in vocab.field_names if f not in names]
        if missing:
            raise VocabRosterError(
                f"VOCAB_ROSTER {vocab.name!r} lacks {missing!r}, which TT writes and reads: a sync now would"
                " drop them silently. Run the schema migration that adds them with Anki closed"
                " (uv run python -m app.plugins.anki_sync.add_also_field), then Upload to AnkiWeb,"
                " normalize_usns and sync_orchestrator --bootstrap (.claude/rules/anki-sync.md)."
            )

    def warn_if_recognition_only_deck(self) -> float:
        """WARN when most of the deck's notes can only ever yield a recognition card.

        The failure this exists for was **silence**: Norwegian carried 2990 of
        3009 words with no production direction and every consumer degraded
        quietly — the transcript skipped the affordance, ``/inflection-clozes``
        returned a plausible 409, mastery computed over a shorter component
        list, the drill simply never served an L2-production card. The number
        surfaced only from an ad-hoc query, months later.

        Same genre as ``warn_if_guid_collisions``: reports, never blocks, runs
        on dry-runs too because it is a pure read of the collection. Returns the
        fraction (0.0 for an empty or unknown deck).

        It keys on the **root cause** — notes on a notetype with a single
        template, which can only ever make one card — rather than on the
        symptom, "collocations lacking a production direction". The symptom
        fires 77 legitimate false positives on Slovene: phonics notes on
        ``Basic`` and clozes, neither of which is a defect. Measured against the
        real collection (2026-08-17), the two languages sit far apart:
        Slovene 53/734 = 7.2%, Norwegian 2990/3009 = 99.4% before its migration
        and 0/3023 after. The threshold has a wide, empirically-checked gap to
        clear, so it does not need tuning.

        This is a net for the *next* deck imported from the community, which is
        why it is silent on both configured languages today. The seed import
        faithfully mirrors whatever notetype a shared deck used, so this will
        recur.
        """
        share = self._reader.get_recognition_only_share()
        if share.fraction < RECOGNITION_ONLY_WARN_SHARE:
            return share.fraction
        _log.warning(
            "RECOGNITION_ONLY_DECK %d of %d notes (%.1f%%) sit on notetypes with a single card"
            " template %s — those words can never get a production card, and every consumer"
            " (transcript affordance, inflection clozes, mastery, the drill) degrades silently."
            " Give the notetype a production template:"
            " uv run python -m app.plugins.anki_sync.add_production_template --notetype <name>",
            share.notes,
            share.total,
            share.fraction * 100,
            share.by_notetype,
        )
        return share.fraction

    def detect_and_reset_orphans(self) -> tuple[int, int]:
        """Reset TT pointers to Anki cards/notes that no longer exist.

        Runs at the top of a sync (before sync_create_new). Diffs the TT mirror
        against the live Anki collection — if a TT direction's `anki_card_id`
        is not in `live_card_ids`, the card was deleted ("Empty Cards", manual
        delete, or wiped by a force-full-download from AnkiWeb). Reset clears
        the dead pointer and (if `reps > 0`) flips `dirty_fsrs=1` so the next
        push writes a fresh revlog and force-FSRS into the recreated card.

        Aborts with `OrphanThresholdExceededError` when the orphan ratio
        exceeds 25% — usually a sign of a misconfigured `anki_collection_path`.

        Returns (direction_resets, note_resets) counts.
        """
        records = self._reader.get_note_records()
        live_note_ids = {r.anki_note_id for r in records}
        live_card_ids = {c.anki_card_id for r in records for c in r.cards}

        # Honor intentional deletes first: a TT collocation whose Anki note sits
        # in the graves table was deleted on purpose — hard-delete it instead of
        # resurrecting it below. A note missing *without* a grave falls through
        # to the recovery (reset + re-mint) path, preserving the
        # force-full-download safety net. Deleting here also removes the row's
        # cards from the orphan ratio, so a purge can't trip the threshold.
        deleted_guids = self._db.delete_collocations_for_graves(grave_note_ids=self._reader.get_grave_note_ids())
        if deleted_guids:
            _log.info(
                "Honored %d Anki note grave(s); hard-deleted TT collocations: %s", len(deleted_guids), deleted_guids
            )
        # Layer 111: one card of a live "TT Sentence" note deleted in Anki (its cloze
        # edited out of Text, then Empty Cards). MISSING and graved, both: card ids are
        # note_id + ord and graves are never pruned, so a blank re-added in TT can land
        # on a graved id and must survive. Sentence rows only; the line is not flagged,
        # since the learner's Text already lacks the cloze. A card missing without a
        # grave falls through to the put-back below.
        for line, card_id, collocation_id in self._db.delete_sentence_rows_for_card_graves(
            deleted_card_ids=self._reader.get_grave_card_ids() - live_card_ids
        ):
            _log.warning(
                "SENTENCE_CARD_DELETE_HONOURED key=%s cid=%d collocation=%d"
                " — deleted in Anki (card graved); TT row removed, the line's other cards kept",
                line,
                card_id,
                collocation_id,
            )

        tt_card_ids = self._db.list_anki_card_ids()
        if tt_card_ids:
            orphan_count = len(tt_card_ids - live_card_ids)
            if orphan_count / len(tt_card_ids) > 0.25:
                raise OrphanThresholdExceededError(
                    f"Refusing to reset {orphan_count} orphaned anki_card_ids "
                    f"({orphan_count / len(tt_card_ids):.0%} of {len(tt_card_ids)}). "
                    f"Check that anki_collection_path points at the right deck."
                )

        dir_resets, note_resets = self._db.reset_orphaned_anki_ids(
            live_card_ids=live_card_ids,
            live_note_ids=live_note_ids,
        )
        self._recovered_directions = {(guid, direction) for guid, direction in dir_resets}
        return len(dir_resets), len(note_resets)

    def _record_conflict(
        self,
        report: PullReport,
        *,
        guid: str,
        direction: str | None,
        field: str,
        local: str,
        remote: str,
        resolution: str,
        dry_run: bool,
    ) -> None:
        conflict = SyncConflict(
            guid=guid,
            direction=direction,
            field=field,
            local_value=local,
            remote_value=remote,
            resolution=resolution,
        )
        report.conflicts.append(conflict)
        # bd tunatale-resh. The COUNT of conflicts already reached SYNC_SOAK and
        # the CLI summary; WHICH card lost WHAT reached nothing — it went only to
        # `sync_conflicts`, a table no app code reads. This resolution DISCARDS an
        # unpushed local edit (the dirty flag is dropped, so it is never pushed),
        # so the line has to carry both values or it cannot tell you what was lost.
        #
        # ⚠️ Logged BEFORE the dry_run guard on purpose: a dry run writes no row,
        # which makes the log its only record, not a lesser one.
        _log.warning(
            "SYNC_CONFLICT guid=%s direction=%s field=%s resolution=%s local=%r remote=%r",
            guid,
            direction,
            field,
            resolution,
            local,
            remote,
        )
        if not dry_run:
            self._db.record_sync_conflict(
                guid=guid,
                direction=direction,
                field=field,
                local=local,
                remote=remote,
                resolution=resolution,
            )

    def _record_recompute_divergence(
        self,
        report: PullReport,
        *,
        collocation_id: int,
        direction: Direction,
        replay_stability: float,
        replay_difficulty: float,
        anki_stability: float,
        anki_difficulty: float,
    ) -> None:
        """Record an FSRS recompute-memory-state divergence event on PullReport.

        Called when the forward-step replay of tt_revlog produces
        stability/difficulty outside tolerance (0.01) from Anki's ``cards.data`` —
        indicating Anki ran ``recompute_memory_state`` between syncs. The
        divergence is surfaced via ``report.recompute_divergences`` and the sync
        summary log, but does NOT write to a DB table (it is a diagnostic signal,
        not a permanent record).
        """
        report.recompute_divergences.append(
            RecomputeDivergence(
                collocation_id=collocation_id,
                direction=direction.value,
                replay_stability=replay_stability,
                replay_difficulty=replay_difficulty,
                anki_stability=anki_stability,
                anki_difficulty=anki_difficulty,
            )
        )
        # Soak signal for the Stage-3b `new`-mode roll-out. Expected ≈0 per sync;
        # a non-zero count flags a genuine Anki recompute event (Optimize / FSRS
        # param / retention / FSRS-toggle / restore) the forward-step replay
        # cannot reproduce. WARNING so it surfaces even under the bare CLI (no
        # logging handler configured); grep server stderr / sync.log for
        # "RECOMPUTE_DIVERGENCE".
        _log.warning(
            "RECOMPUTE_DIVERGENCE cid=%s dir=%s replay_s=%.4f anki_s=%.4f replay_d=%.4f anki_d=%.4f",
            collocation_id,
            direction.value,
            replay_stability,
            anki_stability,
            replay_difficulty,
            anki_difficulty,
        )

    def _pull_unbury_sweep(self, dry_run: bool) -> None:
        """Anki-parity daily unbury sweep. Run BEFORE processing Anki records.

        The idempotency guard in ``unbury_if_needed`` prevents re-sweep within the
        same day, so state='buried' rows set by the current pull (today's sibling-
        buries from Anki) stick.

        Keyed by ``anki_today()`` (the 4 AM rollover), not local midnight — a
        pull in the ``[midnight, 4 AM)`` window is still the PRIOR Anki day, so
        keying on ``date.today()`` would fire the sweep up to 4 hours early.
        """
        if not dry_run:
            self._db.unbury_if_needed(anki_today())

    @staticmethod
    def _init_bury_stats() -> dict[str, int]:
        """Return an empty bury_stats accumulator for sync_pull."""
        return {
            "anki_queue_minus2_seen": 0,
            "anki_queue_minus3_seen": 0,
            "buried_to_released_writes": 0,
            "released_to_buried_writes": 0,
            "kind_only_flips_written": 0,
            "buried_state_match_no_write": 0,
        }

    @staticmethod
    def _compute_today_start_ms(now: datetime | None = None) -> int:
        """Return the START OF THE CURRENT ANKI DAY (4 AM rollover) in UTC ms.

        Used to infer ``prior_state='new'`` for cards whose first revlog is today
        but TT lost the transition (synced before sync_pull learned to write prior_state).

        Routes through ``anki_day_bounds_utc_dt`` so the boundary matches Anki's
        4 AM local rollover, not local midnight.
        """
        start, _ = anki_day_bounds_utc_dt(anki_today(now), now)
        return int(start.timestamp() * 1000)

    def _pull_merge_direction(
        self,
        card_rec: CardRecord,
        local_dir: DirectionState,
        direction: Direction,
        resolved_last_review: datetime | None,
        today_start_ms: int,
    ) -> DirectionState:
        """Compute the merged DirectionState for a single card during sync_pull.

        One take-Anki resolution with two keep-TT guards (the Layer-70 recency
        guard and fsrs_unknown), plus suspend/bury via ``queue_to_state`` /
        ``_bury_kind_from_queue``. The former ``dirty_fsrs`` branches were
        deleted: on a real sync the caller skips a direction still dirty
        (DIRTY_AT_PULL, Layers 98-99: changed while the sync ran, left for the
        next push), so a merge only ever sees clean state, except on a dry run. The caller owns
        BURY_TRACE, bury_stats, ``_direction_differs``, and the DB write.
        """
        # One take-Anki resolution with two keep-TT guards (suspend/bury fall out
        # of queue_to_state / _bury_kind_from_queue):
        #   - tt_newer (Layer 70): TT graded after Anki's stored memory state
        #     (cards.data lrt). sync_push writes scheduling + a revlog row for a
        #     TT grade but Anki's cards.data lags, so without this guard the
        #     take-Anki default reverts the grade's s/d/last_review to Anki's
        #     pre-grade values (the cid=428 lapse-arc loss, 2026-06-10; 165
        #     directions). Keep TT's memory state AND grade timestamp; scheduling
        #     stays pass-through from Anki (sync_push wrote it).
        #   - fsrs_unknown: Anki's cards.data has no real s/d (placeholder 1.0/5.0),
        #     so keep TT's memory state — but last_review still comes from Anki.
        #   - otherwise: Anki's cards.data is authoritative (take-Anki-verbatim).
        new_state = queue_to_state(card_rec.queue, card_rec.card_type, card_rec.reps)
        tt_newer = card_rec.fsrs_known and _tt_memory_newer(local_dir, card_rec)
        keep_local_memory = tt_newer or not card_rec.fsrs_known
        # Layer 96: a TT grade that has round-tripped is the SAME grade Anki's lrt
        # names, cut to the second. Its memory state now comes from cards.data
        # (so a recompute arrives), but its timestamp stays TT's own: replacing
        # it with the truncated one would rewrite every such row for nothing.
        keep_local_grade_time = tt_newer or (
            card_rec.fsrs_known
            and local_dir.last_review is not None
            and resolved_last_review is not None
            and int(local_dir.last_review.timestamp()) == int(resolved_last_review.timestamp())
        )
        return DirectionState(
            direction=direction,
            due_at=card_rec.due_at,
            stability=local_dir.stability if keep_local_memory else card_rec.stability,
            difficulty=local_dir.difficulty if keep_local_memory else card_rec.difficulty,
            reps=card_rec.reps,
            lapses=card_rec.lapses,
            state=new_state,
            prior_state=_resolve_prior_state(
                local_dir,
                new_state,
                first_review_ms=card_rec.first_review_ms,
                today_start_ms=today_start_ms,
            ),
            introduced_at=_resolve_introduced_at(
                local_dir,
                new_state,
                first_review_ms=card_rec.first_review_ms,
            ),
            dirty_fsrs=False,
            anki_card_id=card_rec.anki_card_id,
            anki_card_mod=card_rec.anki_card_mod,
            anki_due=card_rec.anki_due,
            last_review=local_dir.last_review if keep_local_grade_time else resolved_last_review,
            last_review_time_ms=local_dir.last_review_time_ms if keep_local_grade_time else 0,
            last_synced_at=datetime.now(UTC).isoformat(),
            last_rating=local_dir.last_rating if tt_newer else None,
            left=card_rec.left,
            bury_kind=_bury_kind_from_queue(card_rec.queue),
        )

    def _ingest_anki_revlog_for_card(
        self,
        anki_card_id: int,
        collocation_id: int,
        direction: Direction,
    ) -> None:
        """Copy Anki revlog rows for *anki_card_id* into tt_revlog (idempotent).

        Called from ``sync_pull`` for every card before the merge logic runs.

        Gap-proof: reconciles the card's *full* Anki revlog against the ids
        already in tt_revlog rather than trusting a wall-clock ``last_synced_at``
        watermark. A grade made during a multi-day sync gap can land *interior*
        to the ids TT already holds; an ``id > last_synced_at`` filter would skip
        it permanently and silently understate the event-sourced FSRS replay
        (Stage 3b soak finding, 2026-05-27 — gor/zahod missing a 05-25 Good).
        The held-id set keeps it cheap: no per-row query or write for grades we
        already have, so only genuinely-new rows touch the DB.
        """
        held_ids = self._db.get_tt_revlog_ids(collocation_id, direction)
        rows = self._reader.get_revlog_for_card(anki_card_id)
        anki_ids = {r["id"] for r in rows}
        for r in rows:
            if r["id"] in held_ids:
                continue
            # Skip if a TT-*written* row (same direction, ±5s, same ease) already
            # records this grade event — TT wrote it at grade time and the Anki
            # copy round-tripped with a bumped id. PK-equal matches go through
            # INSERT OR IGNORE; exclude the candidate's own id. ``ignore_ids`` =
            # this card's Anki revlog ids, so an already-ingested Anki row never
            # suppresses a distinct rapid grade a few seconds later (Layer 60).
            if self._db.has_revision_near(
                collocation_id,
                direction.value,
                r["id"],
                r["ease"],
                exclude_id=r["id"],
                ignore_ids=anki_ids,
            ):
                continue
            self._db.append_revlog(
                RevlogRow(
                    id=r["id"],
                    collocation_id=collocation_id,
                    direction=direction,
                    button_chosen=r["ease"],
                    interval=r["ivl"],
                    last_interval=r["lastIvl"],
                    factor=r["factor"],
                    taken_millis=r["time"],
                    review_kind=r["type"],
                    anki_card_id=anki_card_id,
                )
            )

    def _replay_incremental(
        self,
        collocation_id: int,
        direction: Direction,
        local_dir: DirectionState,
        since_id: int | None,
        params,
        col_crt: int | None,
    ) -> DirectionState:
        """Incremental forward-step replay for the recompute detector.

        Walks tt_revlog rows newer than ``since_id`` (all rows when None) from the
        stored ``local_dir`` starting state. With zero new rows returns ``local_dir``
        unchanged. A pure wrapper around ``rebuild_from_revlog``.
        """
        return self._db.rebuild_from_revlog(
            collocation_id,
            direction,
            params=params,
            col_crt=col_crt,
            anki_card_id=local_dir.anki_card_id,
            starting_state=local_dir,
            since_id=since_id,
        )

    def _pull_advance_learning_cutoff(self, max_revlog_ms: int, dry_run: bool) -> None:
        """Advance the learning cutoff to the most recent Anki revlog timestamp ingested.

        Anki-parity: without this, an Anki-only grading session would leave
        TT's cutoff frozen at the last *TT* grade, and intraday-learning cards that
        ticked past-due during the Anki session would never become eligible.
        """
        if not dry_run and max_revlog_ms > 0:
            from app.srs.anki_mirror.queue_stats import advance_learning_cutoff

            advance_learning_cutoff(self._db, datetime.fromtimestamp(max_revlog_ms / 1000, UTC))

    def _pull_rebuild_session_main_queue(self, dry_run: bool) -> None:
        """Invalidate and eagerly rebuild the frozen session_main_queue on sync completion.

        Anki's ``requires_study_queue_rebuild`` (rslib scheduler/queue/mod.rs:211-215)
        forces a queue rebuild after sync round-trip; mirroring it lazily (clear-only,
        rebuild-on-next-request) means TT freezes at a different moment than Anki's
        session-open rebuild, leading to off-by-N drift on the first-new-card position.
        The eager rebuild aligns the freeze moments. Layer 29.
        """
        if not dry_run:
            from app.srs.anki_mirror.queue_engine import build_and_freeze_main_queue
            from app.srs.anki_mirror.queue_stats import clear_session_main_queue

            clear_session_main_queue(self._db)
            build_and_freeze_main_queue(self._db)

    def _mark_imageless_notetype(self, guid: str) -> None:
        """Take a vocab word whose Anki notetype has no ``Image`` field off the
        image-repair queue, by marking its image unavailable.

        The repair queue (``list_production_cards_missing_images``) reads TT
        alone and assumed every production card is picture-fronted, which holds
        for TT's own notetypes. The Pimsleur notetype's production card is
        English -> Tagalog with no Image field, so the pre-stage fetched pictures
        for it and flagged them for a push that could not land (the first live
        tl sync, 2026-09-23). Idempotent; runs on the reverse-import and on
        every pull, which heals rows imported before this existed.
        """
        coll_id = self._db.get_collocation_id_by_guid(guid)
        if coll_id is None or self._db.is_image_unavailable(coll_id):
            return
        if self._db.get_collocation_by_guid(guid).syntactic_unit.card_type == "vocab":
            self._db.mark_image_unavailable(coll_id)

    def sync_pull(self, dry_run: bool = False) -> PullReport:
        """Pull Anki → TunaTale. Returns a PullReport summarising changes.

        Wrapped in one DB transaction so the hundreds of per-note/per-card reads
        reuse a single connection instead of opening+closing one each — the
        dominant cost of a sync (profiled at ~1.4s of connect/close churn on a
        no-op pull). Writes also become atomic; ``dry_run`` rolls back.
        """
        with self._db.begin_transaction(dry_run=dry_run):
            return self._run_sync_pull(dry_run)

    def _run_sync_pull(self, dry_run: bool = False) -> PullReport:
        report = PullReport()
        max_revlog_ms = 0
        bury_stats = self._init_bury_stats()

        # Forward-step replay runs on every sync purely as a recompute DETECTOR.
        # The merge writes Anki's cards.data verbatim (take-Anki), so a replay
        # that diverges signals a genuine Anki recompute event (Optimize /
        # FSRS-param / retention change / restore), not a stored-state choice.
        from app.srs.anki_mirror.queue_stats import resolve_fsrs_params

        replay_params = resolve_fsrs_params(self._db)[0]
        replay_col_crt = self._anki_col_crt

        self._pull_unbury_sweep(dry_run)

        today_start_ms = self._compute_today_start_ms()

        for rec in _split_sentence_notes(self._reader.get_note_records()):
            # Primary: stable pointer set by sync_create_new. Handles duplicate
            # computed-guid homonyms by ignoring the un-linked orphan Anki notes.
            # A "TT Sentence" note holds several rows' cards, so each of its cards
            # (split into its own record above) is resolved by card id.
            if rec.sentence_note:
                local_item = self._db.get_collocation_by_anki_card_id(rec.cards[0].anki_card_id)
                if local_item is None:
                    report.skipped_unknown_guid += 1
                    continue
                guid = local_item.guid
            elif (local_item := self._db.get_collocation_by_anki_note_id(rec.anki_note_id)) is None:
                # Fallback: row was never linked (e.g., imported before anki_note_id
                # column was populated). Validate guid before trusting it.
                expected_guid = compute_guid(rec.l2_text, self._language_code, rec.disambig_key)
                if rec.anki_guid != expected_guid:
                    report.skipped_unknown_guid += 1
                    continue
                local_item = self._db.get_collocation_by_guid(rec.anki_guid)
                if local_item is None:
                    continue
                # If the row is already linked to a different Anki note, this
                # record is an orphan — skip it.
                if local_item.anki_note_id is not None and local_item.anki_note_id != rec.anki_note_id:
                    continue
                guid = rec.anki_guid
            else:
                guid = local_item.guid
            if rec.image_field is False and not dry_run:
                self._mark_imageless_notetype(guid)
            local_dirty_fields = self._db.get_dirty_fields(guid)
            dirty_set = {f for f in local_dirty_fields.split(",") if f}

            local_translation = local_item.syntactic_unit.translation
            local_sent_trans = local_item.syntactic_unit.source_sentence_translation
            local_note = local_item.syntactic_unit.note
            local_article = local_item.syntactic_unit.article
            local_extras = local_item.syntactic_unit.extras
            note_changed = False
            # Article is Anki-sourced display data (never edited in TT). Heal it
            # whenever Anki's value differs — this also backfills every existing
            # row on the first sync after the article feature shipped. None ⇒
            # leave untouched, so we only write when there's an actual change.
            article_update = rec.article if rec.article != local_article else None
            # Extras (rich back-of-card fields) are likewise Anki-sourced and
            # display-only; heal when they differ, backfilling existing rows on
            # the first sync after the feature shipped. Pass the serialized JSON.
            extras_update = (
                serialize_extras(rec.extras) if rec.extras is not None and rec.extras != local_extras else None
            )
            new_dirty_fields = dirty_set.copy()
            if is_sentence_key(local_item.syntactic_unit.disambig_key):
                # TT authors a sentence card's content and builds the note's fields
                # from it (h0q3.42); read back, its Back Extra would parse into a
                # wrong translation. Anki gives this card its schedule, nothing else.
                rec = replace(rec, translation=local_translation, sentence_translation=local_sent_trans, note=None)
                article_update = extras_update = None

            if rec.translation != local_translation:
                note_changed = True
                if "translation" in dirty_set:
                    self._record_conflict(
                        report,
                        guid=guid,
                        direction=None,
                        field="translation",
                        local=local_translation,
                        remote=rec.translation,
                        resolution="anki_wins",
                        dry_run=dry_run,
                    )
                    new_dirty_fields.discard("translation")

            if rec.sentence_translation != local_sent_trans:
                note_changed = True

            if rec.note is not None and rec.note != local_note:
                note_changed = True

            if article_update is not None:
                note_changed = True

            if extras_update is not None:
                note_changed = True

            if note_changed:
                if not dry_run:
                    self._db.update_collocation_for_sync(
                        guid,
                        translation=rec.translation,
                        note=rec.note,
                        sentence_translation=rec.sentence_translation,
                        dirty_fields_str=",".join(sorted(new_dirty_fields)),
                        article=article_update,
                        extras=extras_update,
                    )
                report.notes_updated += 1

            for card_rec in rec.cards:
                if local_item.syntactic_unit.card_type == "cloze":
                    direction = Direction.PRODUCTION
                else:
                    # The reader resolved it from the notetype: ord 0 is not
                    # always recognition (Pimsleur, tunatale-w4m7.8).
                    direction = card_rec.direction
                local_dir = local_item.directions.get(direction)
                if local_dir is None:
                    continue

                # Stage 0: ingest Anki revlog for this card into tt_revlog.
                # `guid` came from local_item we just looked up → row always exists.
                coll_id = self._db.get_collocation_id_by_guid(guid)
                assert coll_id is not None
                # Stage 3b compare/new-mode: the incremental-replay boundary is the
                # newest tt_revlog id BEFORE this sync's ingest. Everything ≤ it
                # is already folded into the stored `local_dir` (TT-native grades
                # applied live, prior Anki grades applied at the last sync); the
                # rows ingested below (this sync's new Anki grades) are > it.
                # Layer 71: anchor by (collocation_id, direction) — the domain
                # the replay walks — not by anki_card_id, which misses pre-link
                # rows (anki_card_id=NULL) and re-minted card ids.
                pre_ingest_revlog_id = self._db.latest_revlog_id_for_direction(coll_id, direction)
                self._ingest_anki_revlog_for_card(
                    card_rec.anki_card_id,
                    coll_id,
                    direction,
                )

                anki_last_ms = card_rec.last_review_ms or 0
                if anki_last_ms > max_revlog_ms:
                    max_revlog_ms = anki_last_ms

                # A direction still dirty here on a real sync changed after sync_push
                # read its lists (a grade, undo, reset or (un)suspension made while the
                # sync ran): Layer 98 for one that was clean at the read, Layer 99
                # (GRADED_DURING_PUSH, logged by the push) for one already in them.
                # It is expected and handled: the row is left for the next push, never
                # merged (_pull_merge_direction has no dirty branches). A dry run still
                # merges, because its push cleans nothing. Pinned by
                # test_anki_sync_recency_guards; grep sync.log / stderr.
                if local_dir.dirty_fsrs and not dry_run:
                    _log.warning(
                        "DIRTY_AT_PULL cid=%s dir=%s state=%s — graded after sync_push read its list; "
                        "left for the next sync",
                        coll_id,
                        direction.value,
                        local_dir.state.value,
                    )
                    # Layer 98 (tunatale-47dg): the grade landed while this sync was
                    # running. Merging it as clean gave the row Anki's pre-grade due
                    # date and reps and marked it clean, so Anki's card never got the
                    # grade. Leave the row alone: it is still dirty, and the next
                    # sync's push carries it. Its Anki revlog was ingested above.
                    continue

                # The card's ord rides on every candidate (Layer 94): a merge write
                # must not drop it, and a card with nothing else to write learns it
                # through the targeted heal below.
                new_dir_state = replace(
                    self._pull_merge_direction(
                        card_rec,
                        local_dir,
                        direction,
                        card_rec.last_review,
                        today_start_ms,
                    ),
                    anki_ord=card_rec.ord,
                )

                # Recompute DETECTOR (take-Anki-verbatim, fork resolved 2026-06-02):
                # new_dir_state already holds Anki's cards.data, which IS the
                # authoritative write. The forward-step replay only DETECTS a
                # recompute event (Optimize / FSRS-param / retention change /
                # restore) it can't reproduce — recorded for diagnostics, Anki's
                # value kept. Stored state does NOT depend on f32 replay parity.
                # Layer 70: flag genuine recomputes only — skip placeholder s/d
                # (fsrs_known False, the every-sync noise cohort) and TT-newer
                # grades (a known-stale Anki value the recency guard declined, not
                # a recompute). Suspend/bury skip — queue_to_state owns them.
                if (
                    not dry_run
                    and card_rec.fsrs_known
                    and not _tt_memory_newer(local_dir, card_rec)
                    and new_dir_state.state
                    not in (
                        SRSState.SUSPENDED,
                        SRSState.BURIED,
                    )
                ):
                    replayed = self._replay_incremental(
                        coll_id,
                        direction,
                        local_dir,
                        pre_ingest_revlog_id,
                        replay_params,
                        replay_col_crt,
                    )
                    stab_diff = abs(card_rec.stability - replayed.stability)
                    diff_diff = abs(card_rec.difficulty - replayed.difficulty)
                    if stab_diff > _FSRS_REPLAY_TOLERANCE or diff_diff > _FSRS_REPLAY_TOLERANCE:
                        self._record_recompute_divergence(
                            report,
                            collocation_id=coll_id,
                            direction=direction,
                            replay_stability=replayed.stability,
                            replay_difficulty=replayed.difficulty,
                            anki_stability=card_rec.stability,
                            anki_difficulty=card_rec.difficulty,
                        )

                # Layer 110: a new card whose placeholder due_at alone moved (every new
                # card, on the day's first sync) is not written; it is counted on its own
                # soak field so pull_dirs means real changes.
                diff = sync_diff(local_dir, new_dir_state)
                differs = diff is SyncDiff.CHANGED
                if diff is SyncDiff.PLACEHOLDER_ONLY:
                    report.placeholder_dues += 1
                # Forensic trace for any direction whose Anki state OR TT state
                # touches BURIED. Lets future investigators reconstruct exactly
                # which queue value Anki returned (sched vs user vs released),
                # what TT had locally, and whether the diff actually fired.
                # Grep server stderr for "BURY_TRACE".
                bury_relevant = (
                    card_rec.queue in (-2, -3)
                    or local_dir.state == SRSState.BURIED
                    or new_dir_state.state == SRSState.BURIED
                )
                if bury_relevant:
                    _log.info(
                        "BURY_TRACE cid=%s text=%r dir=%s anki_queue=%d anki_mod=%s "
                        "local=(state=%s kind=%s last_review=%s) "
                        "candidate=(state=%s kind=%s last_review=%s) "
                        "diff=%s write=%s",
                        card_rec.anki_card_id,
                        local_item.syntactic_unit.text,
                        direction.value,
                        card_rec.queue,
                        card_rec.anki_card_mod,
                        local_dir.state.value,
                        local_dir.bury_kind,
                        local_dir.last_review.isoformat() if local_dir.last_review else None,
                        new_dir_state.state.value,
                        new_dir_state.bury_kind,
                        new_dir_state.last_review.isoformat() if new_dir_state.last_review else None,
                        differs,
                        differs and not dry_run,
                    )
                    if card_rec.queue == -2:
                        bury_stats["anki_queue_minus2_seen"] += 1
                    elif card_rec.queue == -3:
                        bury_stats["anki_queue_minus3_seen"] += 1
                    was_buried = local_dir.state == SRSState.BURIED
                    will_be_buried = new_dir_state.state == SRSState.BURIED
                    if differs and was_buried and not will_be_buried:
                        bury_stats["buried_to_released_writes"] += 1
                    if differs and not was_buried and will_be_buried:
                        bury_stats["released_to_buried_writes"] += 1
                    if (
                        differs
                        and local_dir.state == new_dir_state.state
                        and local_dir.bury_kind != new_dir_state.bury_kind
                    ):
                        bury_stats["kind_only_flips_written"] += 1
                    if not differs and was_buried and will_be_buried:
                        bury_stats["buried_state_match_no_write"] += 1
                if differs:
                    if not dry_run:
                        self._db.update_direction(guid, direction, new_dir_state)
                    report.directions_updated += 1
                elif local_dir.anki_ord != card_rec.ord and not dry_run:
                    self._db.set_anki_ord(coll_id, direction, card_rec.ord)

        self._pull_advance_learning_cutoff(max_revlog_ms, dry_run)
        self._pull_rebuild_session_main_queue(dry_run)

        _log.info("BURY_TRACE summary dry_run=%s %s", dry_run, bury_stats)
        return report

    def _capture_anki_card_state(self, card_id: int) -> dict | None:
        """Snapshot ``cards.{queue, type, left}`` for *card_id* before mutating it.

        Retained for the anki_ahead conflict-resolution check in sync_push.
        """
        if hasattr(self._writer, "get_current_card_state"):
            return self._writer.get_current_card_state(card_id)
        return None

    def _anki_changed_since_pull(self, ds: DirectionState, anki_state: dict | None) -> bool:
        """True when a graded direction's Anki card changed after TT's last pull of it.

        ``anki_card_mod`` is the ``cards.mod`` the last pull stored, and TT's own
        push is always followed by a pull, so a different ``mod`` now means
        another device wrote the card. Only a grade asks: a relabel, a forced
        write and a restore have their own rules (Layers 86-88).
        """
        return ds.last_rating is not None and ds.last_review is not None and _anki_moved(ds, anki_state)

    def _anki_reviewed_later(self, ds: DirectionState, anki_state: dict | None, *, forced: bool = False) -> bool:
        """True when Anki holds an answer on this card NEWER than TT's unpushed grade.

        Layer 97 (tunatale-p0rk). The push of a review-state grade stamps
        ``cards.mod`` with the sync time, so an old TT grade used to overwrite a
        later review or lapse made on another device. An answer is a revlog row
        of type 0-3; a manual or rescheduled row is not one.

        *forced*: a row whose write is forced by ``fsrs_force_next`` (an undo made during the last push, a
        restore) carries no grade marker, so it asks only whether Anki's card moved since TT last wrote or
        saw it (review R2): TT's own last push leaves ``mod`` where ``anki_card_mod`` recorded it.
        """
        if forced:
            changed = ds.last_review is not None and _anki_moved(ds, anki_state)
        else:
            changed = self._anki_changed_since_pull(ds, anki_state)
        if not changed:
            return False
        latest = self._latest_anki_answer_secs(ds)
        return latest is not None and latest > int(ds.last_review.timestamp())

    def _latest_anki_answer_secs(self, ds: DirectionState) -> int | None:
        """The time (epoch WHOLE seconds) of Anki's newest answer (revlog type 0-3) on this card; 0 when none.

        None when the writer cannot read the revlog. A write that is not an answer (a flag, a deck move, an
        Optimize's type-5 row, housekeeping) moves ``cards.mod`` but adds no answer here (Layers 97, 100).

        Whole seconds, compared with ``int(last_review.timestamp())``, as Layer 96 compares: a ``last_review``
        TT pulled from Anki comes from ``cards.data.lrt`` in whole seconds, while the revlog id of that same
        answer carries milliseconds, so a millisecond compare read TT's own copy of a phone answer as a later
        Anki answer (Layer 100, the #443 review's Q3). An Anki answer in the same second after a TT grade counts
        as not later.
        """
        if not hasattr(self._writer, "revlog_ids_for_card"):
            return None
        return max(self._writer.revlog_ids_for_card(ds.anki_card_id, reviews_only=True), default=0) // 1000

    def _recompute_anki_studied_today_all_decks(self) -> None:
        """Set every revlog-touched deck's ``new_today`` + ``review_today`` counters
        from revlog reality.

        Replaces per-push increment. Walks ``SELECT DISTINCT did`` for cards
        with any revlog ``id >= today_4am_ms``, then for each deck:
        - ``new_today`` = distinct cards whose *first* revlog id falls today
          (Anki's newToday semantic), and
        - ``review_today`` = today's interday-queue answers (Anki's revToday
          semantic — see `OfflineWriter.count_reviews_today_for_deck`),
        writing both back to ``deck.common``.

        Idempotent — running it twice in a row produces the same result.
        Eliminates the per-push double-count drift that the older increment
        approach was prone to (Anki grades a card → Anki bumps; TT pushes the
        same card → push bumped again). Layer 73 added ``review_today`` so the
        rollover branch no longer zeroes the reviews-done counter on AnkiWeb.

        No-op when the writer doesn't support the required methods (e.g., legacy
        AnkiConnect path, FakeReader-only tests).
        """
        required = (
            "list_decks_with_revlog_today",
            "count_first_grades_today_for_deck",
            "count_reviews_today_for_deck",
            "set_deck_studied_today",
        )
        if not all(hasattr(self._writer, m) for m in required):
            return
        # ⚠️ THESE TWO LINES MUST STAY IN THE SAME DAY DOMAIN. They are the
        # window the counts are gathered over and the stamp those counts are
        # filed under; Anki accepts the counts only when the stamp equals its own
        # `col.sched.today`. Until 2026-09-03 they disagreed — the window was
        # local-day (correct) and the stamp was `compute_anki_day_index`, which
        # turns over at local midnight for a real 4 AM-local col.crt. Inside
        # `[local midnight, 04:00)` that filed yesterday's counts under
        # tomorrow's stamp, Anki discarded them, and the deck's daily limits went
        # uncharged for work already done — so it served new cards over the cap
        # until its own next grade rewrote the field.
        # Pinned by tests/test_parity_studied_today_marker.py against real Anki.
        today_4am_ms = int(_local_today_4am().timestamp() * 1000)
        day_index = anki_today_col_day(self._anki_col_crt)
        for deck_id in self._writer.list_decks_with_revlog_today(today_4am_ms):
            new_count = self._writer.count_first_grades_today_for_deck(deck_id, today_4am_ms)
            review_count = self._writer.count_reviews_today_for_deck(deck_id, today_4am_ms)
            self._writer.set_deck_studied_today(deck_id, day_index, new_count, review_count)

    def _learning_push_due(self, guid: str, direction: Direction, ds: DirectionState) -> tuple[int, int]:
        """The ``(queue, due)`` a (re)learning card is pushed with.

        Day-level (its latest answer was, ``day_level_answer_sql``): queue 3 and the
        col-day its representative ``due_at`` stands for. Otherwise queue 1 and the
        epoch second.
        """
        coll_id = self._db.get_collocation_id_by_guid(guid)
        if coll_id is not None and (coll_id, direction) in self._db.day_level_directions([coll_id]):
            return 3, col_day_for_review_due_at(self._anki_col_crt, ds.due_at)
        return 1, int(ds.due_at.timestamp())

    def _push_revlog_for_direction(
        self, guid: str, direction: Direction, ds: DirectionState, *, manual: bool = False, behind_anki: bool = False
    ) -> bool:
        """Push unpushed tt_revlog rows for *direction* to Anki's revlog.

        Per-grade push: each tt_revlog row with id > MAX(revlog.id) for the
        card is inserted at its own grade-time id (Layer 74 collision guard).
        Verbatim row data replaces the old _derive_revlog_shape reconstruction,
        preserving intermediate grades (e.g. a lapse followed by a relearn
        step) that the old collapsed-per-direction approach lost.

        Reps/lapses are bumped once after all inserts with aggregated counts:
        reps += rows inserted, lapses += rows where review_kind=1 AND
        button_chosen=1 (lapse on a review-footing card).

        Falls back to _derive_revlog_shape when there are no candidate rows
        above the watermark (pre-Layer-78 history, test helpers, or the
        accepted phone-grade-newer edge where a phone grade empties the
        candidate set).

        Manual rows (``review_kind = 4``, Layer 88). A manual tt_revlog row is
        TunaTale's own record of a hand change and is never sent as it stands:
        the push writes Anki's manual row itself, from the card's interval before
        and after (``_log_manual_change``). The one exception is a recovered
        (re-minted) card, whose whole history is being restored and whose manual
        rows came from Anki in the first place. Either way a manual row is not a
        review, so it never counts towards ``reps``.

        *manual*: nothing was graded, so with no rows to send there is no review
        to derive either. Returns True when a row was written.

        *behind_anki* (Layer 97): Anki reviewed the card after TT's grade. TT's
        rows are picked by the newest row both sides hold, not by Anki's newest.
        """
        if ds.anki_card_id is None:
            return False
        coll_id = self._db.get_collocation_id_by_guid(guid)
        if coll_id is None:
            return False
        if behind_anki:
            # Anki holds rows NEWER than TT's unpushed grade, so the newest Anki id
            # is no watermark: it would hide the grade and send the collapsed
            # fallback row in its place (a grade ahead of due went up as type 1).
            # The watermark is the newest row both sides hold; TT's rows above it
            # that Anki lacks are the unpushed ones.
            anki_ids = self._writer.revlog_ids_for_card(ds.anki_card_id)
            shared = anki_ids & self._db.get_tt_revlog_ids(coll_id, direction)
            rows = [
                r
                for r in self._db.get_unpushed_revlog_rows(coll_id, direction, max(shared, default=0))
                if r.id not in anki_ids
            ]
        else:
            max_anki_id = self._writer.max_revlog_id_for_card(ds.anki_card_id)
            rows = self._db.get_unpushed_revlog_rows(coll_id, direction, max_anki_id)
        if (guid, direction.value) not in self._recovered_directions:
            rows = [r for r in rows if r.review_kind != MANUAL_REVIEW_KIND]
        if rows:
            reviews = sum(1 for r in rows if r.review_kind != MANUAL_REVIEW_KIND)
            lapse_count = sum(1 for r in rows if r.review_kind == 1 and r.button_chosen == 1)
            for i, row in enumerate(rows):
                is_last = i == len(rows) - 1
                self._writer.write_revlog(
                    cid=ds.anki_card_id,
                    ease=row.button_chosen,
                    ivl=row.interval,
                    last_ivl=row.last_interval,
                    factor=row.factor,
                    time_ms=row.taken_millis,
                    type_=row.review_kind,
                    preferred_id=row.id,
                    is_lapse=(row.review_kind == 1 and row.button_chosen == 1),
                    reps_bump=reviews if is_last else 0,
                    lapses_bump=lapse_count if is_last else 0,
                    ds_reps=ds.reps if is_last else None,
                    ds_lapses=ds.lapses if is_last else None,
                )
            drop_snapshot_if_pushed(self._db, item_id=coll_id, direction=direction, revlog_ids={r.id for r in rows})
            return True
        if manual:
            return False
        item = self._db.get_collocation_by_id(coll_id)
        if item is None or pushed_view(item[1].directions[direction]) != pushed_view(ds):
            # Layer 99, review R7: the row changed after the push read it. An undo deleted the grade's tt_revlog
            # row, so deriving one here would log a review the learner took back, and the next push would read
            # it as Anki answering later. The next push sends the row as it is now.
            return False
        learn_steps, _ = resolve_learning_steps(self._db)
        relearn_steps, _ = resolve_relearning_steps(self._db)
        type_, ivl, last_ivl = _derive_revlog_shape(ds, learn_steps, relearn_steps, self._anki_col_crt)
        ease = ds.last_rating if ds.last_rating is not None else 3
        # Anki writes factor = round(difficulty_shifted × 1000) where
        # difficulty_shifted = (difficulty − 1.0)/9.0 + 0.1 (rslib/src/card/mod.rs:115-125).
        # No clamp: Anki stores the raw shifted value; for real FSRS difficulty [1, 10]
        # the result is always in [100, 1100].
        difficulty_shifted = (ds.difficulty - 1.0) / 9.0 + 0.1
        factor = round(difficulty_shifted * 1000)
        preferred_id = int(ds.last_review.timestamp() * 1000) if ds.last_review else None
        if preferred_id is not None and preferred_id // 1000 in {
            i // 1000 for i in self._writer.revlog_ids_for_card(ds.anki_card_id)
        }:
            # The grade is already in Anki: an earlier push sent its tt_revlog row (a grade made during that
            # push, Layer 99), or the card was put back under its old id and its history re-attached (Layer
            # 111). Deriving another row would log the review twice. Compared at second precision: a grade
            # that came from the phone reaches TT as cards.data.lrt (whole seconds), while its revlog id has
            # a millisecond part, and the exact-ms test wrote a fake learn row a few hundred ms before it.
            if (guid, direction.value) in self._recovered_directions:
                # Nothing to push, but the put-back card was inserted with reps/lapses 0, and they reached
                # it only as a side effect of writing a row: the pull then copied 0/0 into TT, and a second
                # loss returned the card NEW in both apps.
                self._writer.restore_card_counts(ds.anki_card_id, reps=ds.reps, lapses=ds.lapses)
            return False
        is_lapse = ds.prior_state == SRSState.REVIEW and ds.last_rating == Rating.AGAIN.value
        self._writer.write_revlog(
            cid=ds.anki_card_id,
            ease=ease,
            ivl=ivl,
            last_ivl=last_ivl,
            factor=factor,
            time_ms=ds.last_review_time_ms,
            type_=type_,
            preferred_id=preferred_id,
            is_lapse=is_lapse,
            ds_reps=ds.reps,
            ds_lapses=ds.lapses,
        )
        return True

    def _log_manual_change(self, ds: DirectionState, before: dict) -> None:
        """Write Anki's manual revlog row if the push moved the card's schedule.

        Called once every card write of a push nobody graded is done, with the
        snapshot taken before the first of them. Anki logs its own Set Due Date
        as a ``type = 4`` row; a push that left ``due`` and ``ivl`` where they
        were changed no schedule, and logs nothing.
        """
        after = self._capture_anki_card_state(ds.anki_card_id)
        if after is None or (after.get("due"), after.get("ivl")) == (before.get("due"), before.get("ivl")):
            return
        row = manual_revlog_row(ivl_before=before["ivl"], ivl_after=after["ivl"], difficulty=ds.difficulty)
        self._writer.write_revlog(
            cid=ds.anki_card_id,
            ease=row["ease"],
            ivl=row["ivl"],
            last_ivl=row["lastIvl"],
            factor=row["factor"],
            time_ms=row["time"],
            type_=row["type"],
            reps_bump=0,
            lapses_bump=0,
        )

    def _push_sentence_line(self, line: str, note_id: int, report: PushReport, *, dry_run: bool) -> None:
        """Rebuild a "TT Sentence" note from its whole line, on any flag of any of its rows (h0q3.55).

        Every field comes from the line's cards, so no flag can be left with
        nothing to write. A row deleted since the last push is simply absent: its
        cloze leaves Text and its card is graved (``rewrite_sentence_note``).
        """
        from app.plugins.anki_sync.sync import _copy_tt_media_to_anki

        rows = [r for r in self._db.list_sibling_rows(line) if r[1].anki_note_id == note_id]
        plan = self._plan_sentence_line(line, rows, note_id)
        if plan is None:
            report.write_noop += 1  # held: the flags stay, and every sync says so until it is resolved
            return
        fields, media, anki_ords = plan
        if dry_run:
            report.notes_pushed += 1
            return
        for m in media:
            _copy_tt_media_to_anki(self._writer, m)
        course, front_ords = _line_placement(rows, anki_ords)
        if not self._writer.rewrite_sentence_note(note_id, fields, anki_ords, course=course, front_ords=front_ords):
            # Not in THIS collection (peer-sync writes tt_collection): keep the
            # flags for a later sync, as for any other note (tunatale-7p4f).
            report.write_noop += 1
            return
        card_ids = self._writer.get_cards_for_note(note_id)
        for (guid, _item, _), anki_ord in zip(rows, anki_ords, strict=True):
            self._db.set_anki_ids(guid, note_id, {Direction.PRODUCTION: card_ids[anki_ord]})
            self._db.set_dirty_fields(guid, "")
        report.notes_pushed += 1

    def _clean_pushed(self, guid: str, direction: Direction, ds: DirectionState) -> None:
        """Mark a pushed direction clean, unless it changed after the push read it (Layer 99).

        ``sync_push`` reads its lists once. A grade, undo, reset or (un)suspension made after that read is
        newer than what the push wrote; clearing the flag on it lost the change in both apps. The row is
        left dirty instead, the same sync's pull skips it (DIRTY_AT_PULL), and the next push carries it.
        """
        if not self._db.mark_direction_clean(guid, direction, read=ds):
            self._left_dirty.append((guid, direction, ds.anki_card_id))
            _log.warning(
                "GRADED_DURING_PUSH cid=%s card=%s dir=%s — the row changed after sync_push read it; "
                "left dirty for the next sync",
                self._db.get_collocation_id_by_guid(guid),
                ds.anki_card_id,
                direction.value,
            )

    def _record_own_writes(self) -> None:
        """Store the ``cards.mod`` this push left on each card whose row it left dirty (Layer 99, review R1-R3).

        The pull skips those rows (DIRTY_AT_PULL), so without this ``anki_card_mod`` still holds the mod from
        before TT's own write, and the next push read that write as "Anki changed since TT last saw the card":
        Layer 69's anki_ahead deferred a lapse whenever a second passed between the grade and the write. Read
        after the whole push, the Layer 47 bury backfill included. It is Anki's real mod, so the FNV tiebreak
        (Layer 37) reads the true value too.
        """
        for guid, direction, card_id in self._left_dirty:
            state = self._capture_anki_card_state(card_id)
            if state is not None and state.get("mod") is not None:
                self._db.set_anki_card_mod(guid, direction, state["mod"])

    def sync_push(self, dry_run: bool = False, force_fsrs: bool = False) -> PushReport:
        # Deferred: lives in app.plugins.anki_sync.sync so it reads the patched _MEDIA_DIR.
        from app.plugins.anki_sync.sync import _copy_tt_media_to_anki

        """Push TunaTale → Anki. Returns a PushReport summarising changes."""
        from app.srs.anki_mirror.queue_stats import resolve_fsrs_params

        report = PushReport()
        self._left_dirty: list[tuple[str, Direction, int]] = []
        # Layer 70: threaded into update_card_memory_state so a card whose
        # cards.data lacks `dr` (TT-only-graded — Anki never wrote it) still
        # sorts at its real R position in Anki's R-asc queue instead of the
        # SM2 fallback (oracle gotcha #1).
        push_desired_retention = resolve_fsrs_params(self._db)[0].desired_retention

        sibling_groups = self._db.sibling_groups()
        pushed_lines: set[str] = set()
        for guid, anki_note_id, dirty_fields_str, item, coll_id in self._db.list_dirty_field_edits():
            report.rows_considered += 1
            if anki_note_id is None:
                report.no_anki_id += 1
                continue
            line = sibling_groups.get(coll_id) if _on_sentence_note(item.syntactic_unit) else None
            if line is not None:
                if line not in pushed_lines:
                    pushed_lines.add(line)
                    self._push_sentence_line(line, anki_note_id, report, dry_run=dry_run)
                continue
            dirty_set = {f for f in dirty_fields_str.split(",") if f}
            fields: dict[str, str] = {}
            cloze_text_update: str | None = None
            card = sentence_card(item.syntactic_unit) if item.syntactic_unit.card_type == "cloze" else None
            if card is not None:
                # A sentence card's two fields are built from the card, together, on
                # ANY flag: every field of the note comes from the card, so no flag
                # can be left with nothing to write and pin the row dirty (h0q3.42).
                cue_audio = self._db.get_media_filename(coll_id, "audio_cue")
                answer_audio = self._db.get_sentence_audio_filename(coll_id)
                fields["Back Extra"] = card.back_extra(answer_audio)
                cloze_text_update = card.note_text(cue_audio)
                if not dry_run:
                    for media in (cue_audio, answer_audio, card.picture):
                        if media:
                            _copy_tt_media_to_anki(self._writer, media)
            elif item.syntactic_unit.card_type == "cloze":
                # Cloze notes: any of {translation, sentence_translation, note, audio}
                # dirty → rebuild Back Extra. Cloze has no separate "English" field.
                if dirty_set & {"translation", "sentence_translation", "note", "grammar", "audio"}:
                    sentence_audio = self._db.get_sentence_audio_filename(coll_id)
                    fields["Back Extra"] = build_cloze_back_extra(
                        item.syntactic_unit.translation,
                        item.syntactic_unit.source_sentence_translation,
                        note=item.syntactic_unit.note,
                        grammar=item.syntactic_unit.grammar,
                        sentence_audio_filename=sentence_audio,
                    )
                    if sentence_audio and not dry_run:
                        _copy_tt_media_to_anki(self._writer, sentence_audio)
                if "source_sentence" in dirty_set:
                    # The cloze front (Anki "Text" field) is the clozed sentence.
                    #
                    # Routed to `update_cloze_text`, NOT into `fields`: for a
                    # Cloze note "Text" is field 0, so it is also `sfld` (the
                    # browser's sort column and Anki's dupe-check input) and the
                    # source of `csum` and of the note's text-derived `guid`.
                    # `update_note_fields` writes `flds` alone, which left all
                    # three describing the previous sentence — invisible until a
                    # later cloze produced the same text, computed a guid nothing
                    # matched, and minted a duplicate note (tunatale-keb0).
                    #
                    # Through `cloze_note_text`, the same function the mint
                    # uses: a contrast card's field 0 is its grid above the
                    # sentence, and sending the sentence alone would erase it.
                    # For every other cloze it returns the sentence untouched.
                    cloze_text_update = cloze_note_text(
                        self._language_code, item.syntactic_unit, item.syntactic_unit.source_sentence or ""
                    )
            else:
                # Each role's field comes from the note's OWN notetype, through its
                # profile: TT's vocab names (English / Note / Image, the L2 in the
                # ord-0 field) are wrong for an imported deck. On Pimsleur's
                # Front/Back/Audio they put a text edit into the English side and
                # aborted the sync on Image (tunatale-w4m7.8). A role the notetype
                # has no field for is dropped, loudly, below.
                by_role = self._writer.note_fields_by_role(anki_note_id, language_code=self._language_code)
                if by_role is None:
                    # Not in this collection: keep the flags, as update_note_fields'
                    # False return does (tunatale-7p4f).
                    report.write_noop += 1
                    continue
                if "text" in dirty_set and "text" in by_role:
                    fields[by_role["text"]] = item.syntactic_unit.text
                if "translation" in dirty_set and "translation" in by_role:
                    fields[by_role["translation"]] = item.syntactic_unit.translation
                    # The dictionary's layers were picked by the old meaning. Left alone they
                    # stay on the note, and the pull copies them back into TT (tunatale-fau0.10).
                    unit = item.syntactic_unit
                    layers = note_layers_for_meaning(
                        self._language_code, unit.text, unit.translation, unit.disambig_key or ""
                    )
                    if layers:
                        vocab = get_vocab_notetype(self._language_code)
                        there = self._writer.field_names_on_notetype(anki_note_id, vocab.name)
                        fields.update({name: html for name, html in layers.items() if name in there})
                if "source_sentence" in dirty_set and "source_sentence" in by_role:
                    # Vocab example sentence lives in the Anki "Note" field.
                    fields[by_role["source_sentence"]] = item.syntactic_unit.source_sentence or ""
                if "also" in dirty_set and "also" in by_role:
                    # A same-meaning partner was minted after this note (tunatale-fau0.2):
                    # the line under the word names it.
                    fields[by_role["also"]] = also_line(item.syntactic_unit.extras) or ""
                if "image" in dirty_set and "image" in by_role:
                    # A TT-side image swap or removal. Write the Anki note's Image
                    # field so the media-refresh collapse (which runs LATER in
                    # run_full_sync) sees the new file referenced and preserves it
                    # instead of reverting the swap; copy the bytes into
                    # collection.media alongside, same as the sentence-audio path
                    # above. Removal (no TT image) clears the field to "".
                    img = self._db.get_image_filename(coll_id)
                    fields[by_role["image"]] = f'<img src="{img}">' if img else ""
                    if img and not dry_run:
                        _copy_tt_media_to_anki(self._writer, img)
                if "audio" in dirty_set and "audio" in by_role:
                    # The word's recording changed in TT after the note existed:
                    # the audio pre-stage rendered it late (metered TTS is not
                    # spent at mint on a card nobody has seen), or a repair
                    # replaced or dropped a wrong one. Same contract as the image
                    # above — the field AND the bytes, so the media refresh finds
                    # the file referenced. No TT audio clears the field.
                    audio = self._db.get_audio_filename(coll_id)
                    fields[by_role["audio"]] = f"[sound:{audio}]" if audio else ""
                    if audio and not dry_run:
                        _copy_tt_media_to_anki(self._writer, audio)
                unwritable = dirty_set & (
                    {"text", "translation", "source_sentence", "image", "audio", "also"} - by_role.keys()
                )
                if unwritable:
                    _log.warning(
                        "PUSH_FIELD_DROPPED nid=%d roles=%s — the note's notetype has no field for them",
                        anki_note_id,
                        ",".join(sorted(unwritable)),
                    )
                    if not fields and not dry_run:
                        self._db.set_dirty_fields(guid, ",".join(sorted(dirty_set - unwritable)))
                        report.stray_dropped += 1
            if not fields and cloze_text_update is None:
                # A cloze note has no Image field and no bare L2 field, so stray
                # "image"/"text" flags would never produce a field here and would
                # pin dirty_fields across every future sync (the create/push cycle
                # never clears them). Drop just those flags so the row goes clean.
                # (A vocab note's unwritable roles were dropped just above.)
                stray = dirty_set & {"image", "text"} if item.syntactic_unit.card_type == "cloze" else set()
                if stray and not dry_run:
                    self._db.set_dirty_fields(guid, ",".join(sorted(dirty_set - stray)))
                    report.stray_dropped += 1
                report.no_fields += 1
                continue
            if not dry_run:
                if cloze_text_update is not None:
                    # Before the Back Extra write, so a refused rewrite cannot
                    # leave a note whose answer text describes a sentence that
                    # never landed.
                    try:
                        wrote = self._writer.update_cloze_text(
                            anki_note_id, cloze_text_update, language_code=self._language_code
                        )
                    except DuplicateNoteError as exc:
                        # Another note already holds this sentence. Keep the flag
                        # — the regenerated text is still pending, and clearing
                        # would discard it silently (the tunatale-7p4f discipline).
                        _log.warning(
                            "CLOZE_TEXT_COLLISION nid=%d — %r already belongs to note %d; keeping the flag",
                            anki_note_id,
                            cloze_text_update,
                            exc.note_id,
                        )
                        report.write_noop += 1
                        continue
                    if not wrote:
                        report.write_noop += 1
                        continue
                try:
                    wrote = not fields or self._writer.update_note_fields(
                        anki_note_id, fields, language_code=self._language_code
                    )
                except DuplicateNoteError as exc:
                    # The edited field 0 would give this note another note's guid.
                    # Keep the flag, as for a cloze collision above.
                    _log.warning(
                        "NOTE_TEXT_COLLISION nid=%d — its new text's guid already belongs to note %d; keeping the flag",
                        anki_note_id,
                        exc.note_id,
                    )
                    report.write_noop += 1
                    continue
                if not wrote:
                    # The note is not in the collection being written — during
                    # peer-sync that is tt_collection, not the user's. Nothing
                    # reached Anki, so KEEP the flag for a later sync and do not
                    # count a push. Clearing here destroyed the edit silently.
                    report.write_noop += 1
                    continue
                self._db.set_dirty_fields(guid, "")
            report.notes_pushed += 1

        # First loop: dirty directions (TunaTale's grade is latest)
        recovered = self._recovered_directions
        for guid, direction, ds in self._db.list_dirty():
            if ds.anki_card_id is None:
                continue
            # Reset-to-new ("Forget"): a NEW-state dirty direction with no reps is
            # a TunaTale reset (reset_collocation / set_state_by_id→NEW). Propagate
            # it as an Anki forget rather than the default review-promoting
            # set_due_date, so both apps agree the card is new. Push runs before
            # pull, so once Anki is forgotten the subsequent pull reads queue=0 and
            # keeps NEW. Skip recovered directions — orphan re-mint already rebuilds
            # those fresh. Idempotent: no-op when Anki already has the card new.
            #
            # A card Anki holds as new AND suspended is the other thing this
            # branch must act on (Layer 86): un-suspending a never-reviewed card
            # in TT lands here too, and forget_card is skipped for a type-0 card,
            # so without the unsuspend the card stayed queue=-1, was marked clean,
            # and the pull below re-suspended it in TT.
            if ds.state == SRSState.NEW and ds.reps == 0 and (guid, direction.value) not in recovered:
                if not dry_run:
                    anki_state_before = self._capture_anki_card_state(ds.anki_card_id)
                    if anki_state_before is not None:
                        if anki_state_before["type"] != 0:
                            self._writer.forget_card(ds.anki_card_id)
                        elif anki_state_before["queue"] == -1:
                            self._writer.unsuspend([ds.anki_card_id])
                    self._clean_pushed(guid, direction, ds)
                report.directions_pushed += 1
                continue
            # Recovery: when detect_and_reset_orphans cleared this direction's
            # anki_card_id earlier in the run and sync_create_new just minted a
            # fresh one, force_fsrs writes the TT-side stability/difficulty into
            # the new card's data JSON regardless of the global flag.
            # ds.fsrs_force_next: a restored ("un-marked known") direction is in
            # review state, so it lacks the ds.state==KNOWN force signal; the
            # flag carries the force so its restored stability overwrites Anki's
            # still-inflated cards.data before the next take-Anki-verbatim pull.
            row_force_fsrs = (
                force_fsrs or (guid, direction.value) in recovered or ds.state == SRSState.KNOWN or ds.fsrs_force_next
            )
            # Anki's set-due-date interprets "days from today" against ITS rollover
            # day; computing the delta against calendar-today in [midnight, 4 AM)
            # lands the due date one day early.
            days_from_today = max(0, (ds.due_at.date() - anki_today()).days)
            days_str = str(days_from_today)
            # The interval that goes with that due date (Layer 89): last review to
            # due date, as Anki's own Set Due Date writes it. None when the
            # direction has never been reviewed.
            pushed_ivl = review_interval_for_due(ds.last_review, days_from_today, self._anki_col_crt)
            if not dry_run:
                # Snapshot Anki's pre-push card state for the anki_ahead
                # conflict-resolution check. Must be captured BEFORE
                # set_learning_state / set_due_date, which mutate cards.queue.
                anki_state_before = self._capture_anki_card_state(ds.anki_card_id)

                # A suspension is not a grade (Layers 86, 87). Everything below this
                # block is the GRADE push: set_due_date keeps a suspended card's
                # queue and type but still writes due and ivl, and the revlog
                # fallback, finding no tt_revlog row to send, invents one (ease 3).
                # So when the suspension is the whole change, stop here — which is
                # all Anki's own suspend and unsuspend do.
                #
                # `relabel`: nothing was graded since the last push (last_rating is
                # the grade marker; mark_direction_clean clears it), nothing forces
                # a schedule write, and Anki already holds this card with a schedule
                # of its own (type != 0), so TT has no schedule to add. A scheduled
                # TT direction over a type-0 Anki card is NOT a relabel: that is a
                # schedule Anki has never seen, and it takes the push below.
                #
                # `manual` is the wider fact the relabel is a case of (Layer 88):
                # nothing was graded and Anki holds a scheduled card, whether or not
                # something forces a schedule write. KNOWN and a restore are manual
                # and forced: they move the due date, and Anki logs that as a manual
                # row, not as a review. A recovered card is neither, because its
                # card was re-minted and the fallback is how it gets `reps` back.
                manual = (
                    ds.last_rating is None
                    and anki_state_before is not None
                    and anki_state_before["type"] != 0
                    and (guid, direction.value) not in recovered
                )
                relabel = manual and not row_force_fsrs
                in_steps = (
                    ds.state in (SRSState.LEARNING, SRSState.RELEARNING)
                    and ds.left is not None
                    and ds.due_at is not None
                )
                # Layer 97: Anki answered this card AFTER TT's grade (the phone
                # reviewed or lapsed it while TT's grade waited for a sync). The
                # later answer owns the card: TT's grade goes into the revlog at
                # its own time and the card is left for the pull. The steps branch
                # below has its own rule for this (Layer 69) and keeps it.
                # Only a force from fsrs_force_next alone (an undo made during the last push,
                # a restore) can yield, and only to an answer Anki took after TT last wrote
                # or saw the card (Layer 99, review R2).
                force_only_next = (
                    ds.fsrs_force_next
                    and not force_fsrs
                    and (guid, direction.value) not in recovered
                    and ds.state != SRSState.KNOWN
                )
                if (
                    not in_steps
                    and ds.state != SRSState.SUSPENDED
                    and (not row_force_fsrs or force_only_next)
                    and self._anki_reviewed_later(ds, anki_state_before, forced=row_force_fsrs)
                ):
                    _log.info(
                        "PUSH_DEFERRED_TO_LATER_ANKI_REVIEW cid=%s dir=%s tt_grade=%s",
                        ds.anki_card_id,
                        direction.value,
                        ds.last_review.isoformat(),
                    )
                    self._push_revlog_for_direction(
                        guid, direction, ds, behind_anki=True, manual=ds.last_rating is None
                    )
                    self._clean_pushed(guid, direction, ds)
                    report.directions_pushed += 1
                    continue
                # Layer 97, the owner's decision of 2026-11-15: a suspension made in
                # Anki AFTER TT's grade survives the push. The grade still reaches
                # the revlog and the schedule; the card stays suspended. A card
                # suspended BEFORE a grade TT made without knowing is not decided
                # and is un-suspended, as it always was.
                keep_suspended = (
                    ds.state != SRSState.SUSPENDED
                    and self._anki_changed_since_pull(ds, anki_state_before)
                    and anki_state_before["queue"] == -1
                    and anki_state_before["mod"] > ds.last_review.timestamp()
                )
                if ds.state == SRSState.SUSPENDED:
                    self._writer.suspend([ds.anki_card_id])
                    # No schedule at all (Layer 85's test): on a new card `due` is
                    # its place in the new queue, and set_due_date replaced it with
                    # today's day number.
                    queue_only = relabel or (ds.reps == 0 and ds.last_review is None)
                else:
                    if not keep_suspended:
                        self._writer.unsuspend([ds.anki_card_id])
                    # A relabel to REVIEW has nothing to add to a card Anki holds
                    # suspended (the un-suspension above is the whole change) or
                    # already holds as a review card (no change at all).
                    queue_only = (
                        relabel
                        and ds.state == SRSState.REVIEW
                        and (anki_state_before["queue"] == -1 or anki_state_before["type"] == 2)
                    )
                if queue_only:
                    self._clean_pushed(guid, direction, ds)
                    report.directions_pushed += 1
                    continue

                # Handle learning/relearning cards differently: update left and due (absolute timestamp)
                if in_steps:
                    # Fix 3: defer to Anki if Anki is further along. Push runs
                    # before pull in the sync flow, so without this guard a
                    # stale TT view would clobber Anki's correct step state /
                    # graduation. The matching pull-side defense (Fix 2) then
                    # carries Anki's view into TT and clears dirty_fsrs.
                    anki_now = anki_state_before
                    anki_ahead = False
                    if anki_now is not None:
                        if anki_now["queue"] == 2:
                            anki_ahead = True  # graduated
                        elif anki_now["queue"] in (1, 3) and _anki_step_ahead(anki_now["left"], ds.left):
                            anki_ahead = True
                        # Recency guard (Layer 69): "Anki is ahead" is a state-rank
                        # heuristic and must not discard a TT grade that is NEWER than
                        # Anki's last change. If TT graded after Anki's cards.mod
                        # (epoch secs), TT is the newer authority — e.g. a fresh TT
                        # lapse on a card Anki/AnkiWeb still shows graduated (the
                        # 'Imam dovolj časa' loss). Push instead of deferring.
                        if anki_ahead and ds.last_review is not None:
                            anki_mod = anki_now.get("mod")
                            if anki_mod is not None and ds.last_review.timestamp() > anki_mod:
                                anki_ahead = False
                        # Layer 99 (review R1, R3): a card Anki has not touched since TT last
                        # wrote or saw it cannot be ahead of TT's newer grade. cards.mod is
                        # whole seconds, so TT's own earlier push, a second after a grade made
                        # during it, failed the recency test above.
                        if anki_ahead and anki_now.get("mod") is not None and not _anki_moved(ds, anki_now):
                            anki_ahead = False
                        # Layer 100 (tunatale-t6zu): only an ANSWER puts Anki ahead. A flag, a deck move,
                        # an Optimize or housekeeping moves cards.mod past a TT lapse without one, and the
                        # recency guard above then read the stale graduated queue as ahead: the lapse was
                        # lost in both apps. A step can only advance by an answer, so this holds for both
                        # triggers. A revlog TT cannot read, or no TT grade time, keeps the
                        # conservative default above.
                        if anki_ahead and ds.last_review is not None:
                            latest = self._latest_anki_answer_secs(ds)
                            if latest is not None and latest <= int(ds.last_review.timestamp()):
                                anki_ahead = False

                    if not anki_ahead:
                        # type=1 for LEARNING, type=3 for RELEARNING (lapse). queue=3 with a
                        # col-day due when the step is day-level (Layer 109), else queue=1
                        # with a timestamp.
                        type_ = 3 if ds.state == SRSState.RELEARNING else 1
                        queue, due = self._learning_push_due(guid, direction, ds)
                        self._writer.set_learning_state(ds.anki_card_id, ds.left, due, type_=type_, queue=queue)
                    else:
                        # Skip both the card update and the revlog: TT's grade
                        # is being discarded in favour of Anki's. mark_direction_clean
                        # at end of loop drops the dirty flag so we don't keep
                        # retrying.
                        self._clean_pushed(guid, direction, ds)
                        report.directions_pushed += 1
                        continue
                else:
                    # Review/new cards: use set_due_date (days since col_crt)
                    self._writer.set_due_date([ds.anki_card_id], days_str, ivl=pushed_ivl)

                reviewed = ds.reps > 0 and self._push_revlog_for_direction(guid, direction, ds, manual=manual)
                schema_ok = self._anki_col_ver is None or self._anki_col_ver <= KNOWN_ANKI_SCHEMA_VER
                if schema_ok and (ds.reps > 0 or row_force_fsrs):
                    # Layer 70: every grade push carries the post-grade FSRS
                    # memory state (merge-update — preserves pos/decay/dr).
                    # Without this, Anki's s/d/lrt stay at their pre-grade
                    # values and the same sync's pull reverts the TT grade
                    # (the cid=428 lapse-arc loss, 2026-06-10).
                    self._writer.update_card_memory_state(
                        ds.anki_card_id,
                        stability=ds.stability,
                        difficulty=ds.difficulty,
                        last_review_secs=int(ds.last_review.timestamp()) if ds.last_review else None,
                        desired_retention=push_desired_retention,
                    )
                if row_force_fsrs and schema_ok:
                    factor_val = max(1300, min(13000, round(ds.difficulty * 1000)))
                    keys, new_values = ["factor"], [str(factor_val)]
                    # The interval is forced to round(stability) only where the push
                    # has nothing better: a direction never reviewed, or KNOWN, whose
                    # interval is the far-future one it was marked with. Otherwise
                    # set_due_date already wrote the real one (Layer 89), and
                    # round(stability) would replace a restored card's 21 with 16.
                    if pushed_ivl is None or ds.state == SRSState.KNOWN:
                        keys, new_values = ["ivl", *keys], [str(max(1, round(ds.stability))), *new_values]
                    self._writer.set_specific_value_of_card(ds.anki_card_id, keys=keys, new_values=new_values)
                if manual and ds.reps > 0 and not reviewed:
                    # Last, so the row carries the interval the card ends up with.
                    self._log_manual_change(ds, anki_state_before)
                if keep_suspended and in_steps:
                    # set_learning_state put the card back in the learning queue.
                    self._writer.suspend([ds.anki_card_id])
                self._clean_pushed(guid, direction, ds)
            report.directions_pushed += 1

        # Second loop: clean directions that need revlog (Anki won earlier by timestamp)
        for guid, direction, ds in self._db.list_recently_graded_clean():
            if ds.anki_card_id is None:
                continue
            if not dry_run:
                if ds.reps > 0:
                    self._push_revlog_for_direction(guid, direction, ds)
                # Clear last_rating so it doesn't re-fire next sync
                self._clean_pushed(guid, direction, ds)
            report.directions_pushed += 1

        # Layer 47: backfill sibling-bury for every today-graded direction.
        # Scans collocation_directions where last_review = today (local) and
        # fires writer.bury_siblings for each — regardless of dirty_fsrs, so
        # already-cleaned grades from earlier in the day also get propagated.
        # bury_siblings's WHERE filter on Anki's sibling queue makes this
        # idempotent: cards already at queue=-2 are no-ops.
        if not dry_run:
            self._backfill_bury_siblings_for_today_grades()
            self._recompute_anki_studied_today_all_decks()
            self._record_own_writes()

        return report

    def _backfill_bury_siblings_for_today_grades(self) -> None:
        """Replay sibling-bury for every TT direction graded today (local).

        Covers the case where a prior sync_push wrote the grade without
        firing bury (pre-Layer-47), AND the normal case where this sync
        just pushed a grade (idempotent re-bury). Reads deck config flags
        once and short-circuits when both are disabled.
        """
        bury_new, _ = resolve_bury_new(self._db)
        bury_review, _ = resolve_bury_review(self._db)
        if not (bury_new or bury_review):
            return
        today = anki_today()
        for anki_card_id, state_value in self._db.list_anki_cards_graded_today(today):
            graded_queue = _STATE_VALUE_TO_ANKI_QUEUE.get(state_value)
            if graded_queue is None:
                continue
            self._writer.bury_siblings(
                graded_card_id=anki_card_id,
                graded_queue=graded_queue,
                bury_new=bury_new,
                bury_reviews=bury_review,
            )

    def _sentence_line_fields(
        self, rows: list[tuple[str, SRSItem, int]], cards: list, ords: dict[str, int]
    ) -> tuple[list[str], list[str]]:
        """A line's note fields, and the media files they reference (``note_assembly.line_note_parts``)."""
        parts = line_note_parts(self._db, [c for _, _, c in rows], cards, ords)
        if NO_ANSWER_TAKE in parts.missing:
            _log.warning(
                "SENTENCE_CARD_NO_AUDIO key=%s — no lesson take attached; note written with no [sound:]",
                cards[0].line_key,
            )
        return parts.fields, parts.media

    def _sentence_line_ords(self, rows: list[tuple[str, SRSItem, int]], note_id: int | None) -> dict[str, int] | None:
        """Cloze numbers for a line's rows, or None when a row's card cannot be known (the line is held).

        A number names a card, and the card holds the review history, so a row is
        never numbered in a way that could hand it another blank's card (Layer 94):

        - a row linked to a card of the note keeps that card's number (ord + 1);
        - a row with no card of its own takes the number its blank already has in
          the note's ``Text``: a line whose rows lost their links, a blank removed
          and put back before a sync, a card deleted in Anki. The ``Text`` is read
          only for such a row, so an edit to a fully linked line still pushes;
        - if that ``Text`` is not this line (edited in Anki, or the line changed),
          nothing says which card is whose: None, and nothing is written;
        - a blank new to the note takes a number above every card the note still
          has, including the card of a row deleted in TT and not yet pushed.
        """
        cards = [sentence_card(i.syntactic_unit) for _, i, _ in rows]
        taken: dict[str, int] = {}
        above = 0
        if note_id is not None:
            ord_of = {cid: ord_ for ord_, cid in self._writer.get_cards_for_note(note_id).items()}
            above = max(ord_of.values(), default=-1) + 1
            for card, (_, item, _) in zip(cards, rows, strict=True):
                ds = item.directions.get(Direction.PRODUCTION)
                if ds is not None and ds.anki_card_id in ord_of:
                    taken[card.key] = ord_of[ds.anki_card_id] + 1
            text = self._writer.sentence_note_text(note_id) if len(taken) < len(cards) else None
            if text is not None:
                written = cloze_numbers_in(text, cards[0].text)
                if written is None:
                    return None
                for card in cards:
                    number = written.get(card.blank)
                    if card.key not in taken and number is not None and number not in taken.values():
                        taken[card.key] = number
        return cloze_ords(cards, taken, above)

    def _plan_sentence_line(
        self, line: str, rows: list[tuple[str, SRSItem, int]], note_id: int | None
    ) -> tuple[list[str], list[str], list[int]] | None:
        """What a line's note should hold: (fields, media, each row's Anki ord). None when the line is HELD.

        Held means nothing is written for this line and the rest of the sync goes
        on: its cards cannot be told apart (``_sentence_line_ords``), or its rows
        do not make a note (overlapping blanks, cloze syntax in the text). Those
        used to raise out of the whole sync, after the lines ahead had been written.

        A drill note has one card, so a drill line with more than one row (a
        corrected lesson re-minted beside the old row, tunatale-adxy) is held here,
        before anything is written: planning from one row wrote the note and then
        raised out of the sync when the rows were linked to its one card.
        """
        if is_drill_key(line) and len(rows) > 1:
            _log.warning(
                "DRILL_KEY_DUPLICATED key=%s rows=%s — a drill note has one card; held, nothing written",
                line,
                sorted(c for _, _, c in rows),
            )
            return None
        drill = drill_card(rows[0][1].syntactic_unit) if rows else None
        if drill is None and is_drill_key(line):
            # Held, never raised: mint, push and rotation all meet here (audit F1).
            _log.warning("DRILL_CARD_UNREADABLE key=%s — card_data is not a drill card; held, nothing written", line)
            return None
        cards = [sentence_card(i.syntactic_unit) for _, i, _ in rows]
        try:
            if drill is not None:
                return self._drill_line_plan(rows[0], drill)
            ords = self._sentence_line_ords(rows, note_id)
            if ords is not None:
                fields, media = self._sentence_line_fields(rows, cards, ords)
                return fields, media, [ords[c.key] - 1 for c in cards]
            reason = "the note's Text is not this line's, so a row with no card of its own cannot be matched to one"
        except ValueError as exc:
            reason = str(exc)
        _log.warning("SENTENCE_NOTE_HELD line=%s note=%s — %s; nothing written for this line", line, note_id, reason)
        return None

    def _drill_line_plan(
        self, row: tuple[str, SRSItem, int], drill: DrillCard
    ) -> tuple[list[str], list[str], list[int]]:
        """A drill note's plan: the step its passed steps call for (h0q3.73), on its one card (ord 0).

        A drill note has one card, always cloze 1, so a row that lost its card link
        is matched to it without reading ``Text``: that holds whatever step the note
        was last written at, and ``_sentence_line_ords`` would never find this step
        there. A part whose take is not in TT's media dir is written with no
        ``[sound:]``, said in the log, and the sync goes on: the next write after
        the take arrives puts it in.
        """
        import app.plugins.anki_sync.sync as sync_mod

        parts = drill_note_parts(self._db, row[2], drill, sync_mod._MEDIA_DIR)
        for kind in parts.missing:
            if kind == PICTURE_MEDIA:
                # An exercise's line art (h0q3.84): in the media list, or the note names a file the phone never gets.
                _log.warning(
                    "DRILL_CARD_NO_PICTURE key=%s picture=%s — not on disk; written with no picture",
                    drill.key,
                    drill.picture,
                )
            else:
                _log.warning(
                    "DRILL_CARD_NO_AUDIO key=%s part=%s — no take on disk; written with no [sound:] for it",
                    drill.key,
                    kind,
                )
        return parts.fields, parts.media, [0]

    def _mint_sentence_line(self, group: str, new_ids: list[int], deck_name: str) -> tuple[int, int, int]:
        """Mint a line's unlinked rows *new_ids* into the line's ONE "TT Sentence" note. Returns (created, linked, skipped).

        A line's rows share ``sibling_group``. A line with no note yet gets one, a
        card per row; a row joining a line whose note exists adds its card to that
        note, whose fields are rebuilt from the whole line. Each row is linked to
        its own card (ord = cloze number - 1), so pull and push resolve it by card.
        """
        from app.plugins.anki_sync.sync import _copy_tt_media_to_anki

        rows = [r for r in self._db.list_sibling_rows(group) if r[1].anki_note_id is not None or r[2] in new_ids]
        note_ids = {i.anki_note_id for _, i, _ in rows if i.anki_note_id is not None}
        if len(note_ids) > 1:
            _log.warning("SENTENCE_NOTE_SPLIT line=%s nids=%s — rows on two notes; held", group, sorted(note_ids))
            return 0, 0, len(new_ids)
        note_id = next(iter(note_ids), None)
        plan = self._plan_sentence_line(group, rows, note_id)
        if plan is None:
            return 0, 0, len(new_ids)
        fields, media, anki_ords = plan
        created = linked = 0
        if note_id is None:
            try:
                course, front_ords = _line_placement(rows, anki_ords)
                note_id = self._writer.create_sentence_note(
                    deck_name,
                    fields,
                    anki_ords,
                    guid=compute_guid(group, self._language_code, SENTENCE_NOTETYPE),
                    tags=["tunatale", "sentence", "drill"] if is_drill_key(group) else ["tunatale", "sentence"],
                    course=course,
                    front_ords=front_ords,
                )
                created = len(new_ids)
            except DuplicateNoteError as exc:
                # The line's note exists and no row is linked to it (a crash between
                # writing and linking, rows deleted and made again): adopt it, numbered
                # as the NOTE numbers its blanks, never from scratch.
                note_id = exc.note_id
                plan = self._plan_sentence_line(group, rows, note_id)
                if plan is None:
                    return 0, 0, len(new_ids)
                fields, media, anki_ords = plan
                course, front_ords = _line_placement(rows, anki_ords)
                self._writer.rewrite_sentence_note(
                    note_id, fields, anki_ords, deck_name=deck_name, course=course, front_ords=front_ords
                )
                linked = len(new_ids)
        else:
            course, front_ords = _line_placement(rows, anki_ords)
            self._writer.rewrite_sentence_note(
                note_id, fields, anki_ords, deck_name=deck_name, course=course, front_ords=front_ords
            )
            linked = len(new_ids)
        for m in media:
            _copy_tt_media_to_anki(self._writer, m)
        card_ids = self._writer.get_cards_for_note(note_id)
        for (guid, _item, _), anki_ord in zip(rows, anki_ords, strict=True):
            self._db.set_anki_ids(guid, note_id, {Direction.PRODUCTION: card_ids[anki_ord]})
        return created, linked, 0

    def mark_same_fronts(self, dry_run: bool = False) -> int:
        """Keep the Also line on the front of each card whose front another live card shares (tunatale-dqsl).

        The recognition front hides the line, because it gives the answer away, unless the
        field marks it (``vocab_notetype.mark_same_front``). Two notes share a front when
        everything it prints is the same: the word, its spelling and its word class. A note
        whose recognition card is suspended asks nothing, so it does not count.

        From state, never from a flag, and after the push, which writes the line unmarked: a
        partner minted or suspended today moves the older note's mark in the same sync, and
        a sync with nothing changed writes nothing. Returns how many notes needed a write.
        """
        fronts: dict[tuple[str, ...], list[tuple[int, str]]] = {}
        for note_id, front, line in self._writer.also_fronts(self._language_code):
            fronts.setdefault(front, []).append((note_id, line))
        changed = 0
        for notes in fronts.values():
            for note_id, held in notes:
                line = unmark_same_front(held)
                wanted = mark_same_front(line) if line and len(notes) > 1 else line
                if wanted == held:
                    continue
                changed += 1
                if not dry_run:
                    self._writer.update_note_fields(note_id, {ALSO_FIELD: wanted}, language_code=self._language_code)
        return changed

    def rotate_drill_notes(self, dry_run: bool = False) -> int:
        """Write each drill note the step its passed steps call for; return how many notes needed it (5i1p.5).

        The step counts the steps the row's answers have passed (``count_steps_passed``), read
        from ``tt_revlog``. A phase of its own in ``run_full_sync``, AFTER the pull:
        a review made in Anki reaches ``tt_revlog`` only there, so a note written in
        the push would lag one sync behind every Anki-side review.

        From state, never from a flag: a note whose stored fields already equal
        what its step calls for (and whose row is linked to its card) is not
        touched, so a sync with nothing changed writes nothing; and a note a phone
        edit put back to an old step, which flags nothing anywhere (measured
        2026-11-13), is repaired here. A question-and-answer step card's fields do
        not move, so it is never written. A row that lost its card
        link is relinked to the note's one card. A note not in this collection is
        skipped. ``dry_run`` counts and writes nothing. The write is the existing
        ``rewrite_sentence_note``: data-only, the card row untouched.
        """
        from app.plugins.anki_sync.sync import _copy_tt_media_to_anki

        rotated = 0
        for line in sorted({g for g in self._db.sibling_groups().values() if is_drill_key(g)}):
            rows = [r for r in self._db.list_sibling_rows(line) if r[1].anki_note_id is not None]
            if not rows:
                continue
            note_id = rows[0][1].anki_note_id
            held = self._writer.note_field_values(note_id)
            if held is None:
                continue
            plan = self._plan_sentence_line(line, rows, note_id)
            if plan is None:
                continue
            fields, media, anki_ords = plan
            guid, item, _ = rows[0]
            card_ids = self._writer.get_cards_for_note(note_id)
            if held == fields and item.directions[Direction.PRODUCTION].anki_card_id == card_ids.get(0):
                continue
            rotated += 1
            if dry_run:
                continue
            for m in media:
                _copy_tt_media_to_anki(self._writer, m)
            course, front_ords = _line_placement(rows, anki_ords)
            self._writer.rewrite_sentence_note(note_id, fields, anki_ords, course=course, front_ords=front_ords)
            self._db.set_anki_ids(guid, note_id, {Direction.PRODUCTION: self._writer.get_cards_for_note(note_id)[0]})
            _log.info(
                "DRILL_ROTATED key=%s step=%d",
                line,
                drill_card(item.syntactic_unit).step_at(self._db.count_steps_passed(rows[0][2])),
            )
        _log.info("DRILL_ROTATION notes=%d dry_run=%s", rotated, dry_run)
        return rotated

    def release_ui_cards(self, *, cards: list[UiCard] | None = None, dry_run: bool = False) -> UiRelease:
        """Bring in today's few UI-label cards (tunatale-xqqz.4); a phase of its own, BEFORE the mint.

        ``app.srs.ui_cards.release_ui_cards`` decides and writes TT's side: a word with
        no card becomes a NEW row, which ``sync_create_new`` then mints at the front in
        this same sync. A moved card's Understand side is written to the front here,
        while it is still new in the collection (``due`` is a position only on a new
        card), and TT's ``anki_due`` mirror follows at once. Its production sibling
        keeps its place: it waits on recognition anyway (Layer 65). *cards* defaults
        to the language's registered list; a language with none releases nothing.
        """
        if cards is None:
            path = get_ui_cards_path(self._language_code)
            cards = load_ui_cards(path) if path is not None else []
        release = release_ui_cards(
            self._db, cards, language_code=self._language_code, today=anki_today(), dry_run=dry_run
        )
        if dry_run:
            return release
        for collocation_id in release.moved:
            _, item, _ = self._db.get_collocation_by_id(collocation_id)
            card_id = item.directions[Direction.RECOGNITION].anki_card_id
            if card_id is None:
                continue  # not minted yet: the mint puts it at the front anyway
            due = self._writer.move_new_card_to_front(card_id)
            if due is not None:
                self._db.mirror_anki_due(card_id, due)
        _log.warning(
            "UI_CARDS added=%d moved=%d present=%d", len(release.added), len(release.moved), len(release.present)
        )
        return release

    def release_waiting_drills(self, *, dry_run: bool = False) -> DrillRelease:
        """Bring in today's few waiting drill cards (tunatale-h0q3.117); a phase of its own, BEFORE the mint.

        ``app.srs.waiting_drills`` decides and writes TT's side, sound included, so
        ``sync_create_new`` makes each note whole in this same sync. The lessons are
        in the deck's own database file; an in-memory deck has none beside it.
        """
        # Deferred: lives in app.plugins.anki_sync.sync so it reads the patched _MEDIA_DIR.
        from app.plugins.anki_sync import sync as sync_mod

        if self._db.path is None:
            return DrillRelease()
        release = release_waiting_drills(
            self._db,
            ContentStore(self._db.path),
            today=anki_today(),
            voice_map=get_language(self._language_code).tts_voice_map,
            cache_dir=settings.tts_cache_dir,
            media_dir=sync_mod._MEDIA_DIR,
            dry_run=dry_run,
        )
        _log.warning("WAITING_DRILLS added=%d waiting=%d dry_run=%s", len(release.added), release.waiting, dry_run)
        return release

    async def sync_create_new(
        self,
        *,
        deck_name: str,
        model_name: str,
        dry_run: bool = False,
        _media_fn=None,
    ) -> CreateNewReport:
        # Deferred: lives in app.plugins.anki_sync.sync so it reads the patched _MEDIA_DIR.
        from app.plugins.anki_sync.sync import _copy_tt_media_to_anki

        """Create Anki notes for SRS items that have no anki_note_id yet.

        Returns a CreateNewReport with created/linked/skipped counters.
        """
        items = list(self._db.list_items_without_anki_note())

        # Skip items whose directions are all suspended/buried — they were
        # ignored via "Ignore" (untrack) before ever reaching Anki, or orphan
        # recovery cleared their anki_note_id while they were suspended.
        _FILTER_OUT = {SRSState.SUSPENDED, SRSState.BURIED}
        items = [(g, i, c) for g, i, c in items if not all(ds.state in _FILTER_OUT for ds in i.directions.values())]

        # Hold back a card with NOTHING on its back. The lesson generator drops
        # words from its whole-dialogue gloss, so a card can be created with an
        # empty translation; `cards/gloss_llm` retries per word, but that retry
        # runs after the response and the free tier can exhaust. Without this
        # gate a failed retry ships an empty card to Anki, which is exactly how
        # `ferskt` reached the collection and was failed 12 times
        # (bd tunatale-1wiw).
        #
        # `extras` counts as a back: an imported card can carry IPA / Meaning /
        # Inflections with the translation column empty and still teach
        # something. Only the row with neither is held.
        #
        # VOCAB ONLY. A cloze card has no gloss BY DESIGN — its front is the
        # sentence with a blank and its back is the answer plus Back Extra, so
        # `translation` is empty on every one of them. Gating clozes on it holds
        # back the entire cloze pipeline; six pre-existing tests caught that on
        # the first cut of this filter (2026-08-22), which is why this reads
        # `card_type == "vocab"` rather than a general "has a back".
        #
        # HELD, not dropped — the row stays NEW and studiable in TT, and the next
        # listen retries the gloss. When one lands, this filter stops matching
        # and the ordinary push path mints the note with no special handling.
        items = [
            (g, i, c)
            for g, i, c in items
            if i.syntactic_unit.card_type != "vocab" or i.syntactic_unit.translation.strip() or i.syntactic_unit.extras
        ]

        if dry_run:
            return CreateNewReport(count=len(items))

        # Sort oldest-first so each successive item is allocated AHEAD of the
        # previous one by create_note's front-of-queue allocator, leaving the
        # freshest TT auto-add frontmost in the user's next review (Layer 24).
        # The sort direction is the same under either gather priority — the
        # allocator is what knows which end of the position range the front is
        # (Layer 83). It used to be MAX(due)+1 unconditionally, which is the front
        # only under HighestPosition; on a DECK-gather deck that put every fresh
        # add at the very back.
        # created_at has one-second precision, so a batch minted together ties;
        # the row id breaks the tie in insertion order, which for a course's card
        # list IS the course's order (tunatale-h0q3.43).
        items.sort(key=lambda gi: (self._db.get_created_at_by_guid(gi[0]) or "", gi[2]))
        # Drill cards go to the front, where each add lands AHEAD of the one before:
        # minted in card-list order they would serve last-first. So the drill rows
        # trade places among their own slots, mint in reverse, and serve in the card
        # list's order (tunatale-5i1p.8). Every other item keeps its slot.
        drill_slots = [n for n, (_g, i, _c) in enumerate(items) if is_drill_key(i.syntactic_unit.disambig_key)]
        for n, item in zip(drill_slots, [items[n] for n in reversed(drill_slots)], strict=True):
            items[n] = item

        # A lesson line's cards are minted together, as one "TT Sentence" note
        # (tunatale-h0q3.55), when the loop reaches the line's first row: so a
        # course's words still reach the deck ahead of the sentences using them.
        sibling_groups = self._db.sibling_groups()
        pending_lines: dict[str, list[int]] = {}
        for _g, i, c in items:
            if _on_sentence_note(i.syntactic_unit) and c in sibling_groups:
                pending_lines.setdefault(sibling_groups[c], []).append(c)
        minted_lines: set[str] = set()
        has_sentence_notetype = bool(pending_lines) and self._writer.has_sentence_notetype()

        used_image_urls: set[str] = set()
        created = 0
        linked = 0
        skipped = 0
        image_ok = 0
        image_no_results = 0
        image_failed = 0
        image_duplicate = 0
        no_notetype = 0
        held_used = 0
        media_fetched = 0
        sentence_lines_held: list[str] = []
        # The mint notetype's L2 (sort) field, resolved at the first vocab item.
        # "" means the notetype is not in the collection.
        mint_l2_field: str | None = None

        for guid, item, coll_id in items:
            if _on_sentence_note(item.syntactic_unit):
                group = sibling_groups.get(coll_id)
                if group is None:
                    # Every sentence row is grouped at insert, and v50 grouped the
                    # unlinked ones, so this is a bug to see, not a card to mint alone.
                    _log.warning(
                        "SENTENCE_CARD_NO_GROUP key=%s cid=%d — no sibling_group; held unlinked",
                        item.syntactic_unit.disambig_key,
                        coll_id,
                    )
                    skipped += 1
                elif group not in minted_lines:
                    minted_lines.add(group)
                    if has_sentence_notetype:
                        c, lk, sk = self._mint_sentence_line(group, pending_lines[group], deck_name)
                        created, linked, skipped = created + c, linked + lk, skipped + sk
                    else:
                        _log.warning(
                            "SENTENCE_NOTE_NO_NOTETYPE line=%s — the TT Sentence notetype is not in the "
                            "collection; held unlinked until add_sentence_notetype has run",
                            group,
                        )
                        skipped += len(pending_lines[group])
                        sentence_lines_held.append(group)
                continue
            if item.syntactic_unit.card_type == "cloze":
                # Two texts, and they differ only for a contrast card: the
                # sentence is what is SPOKEN, the note text is field 0, which
                # for a contrast card is its grid above the sentence.
                cloze_sentence = make_cloze_text(
                    item.syntactic_unit.text,
                    item.syntactic_unit.source_sentence or "",
                )
                cloze_text = cloze_note_text(self._language_code, item.syntactic_unit, cloze_sentence)
                sentence_audio = self._db.get_sentence_audio_filename(coll_id)
                if sentence_audio is None:
                    # tunatale-skyv. `_fallback_to_cloze` writes the TT row and stops
                    # ("Nothing is written to the collection here"), so a sync-minted
                    # cloze arrives here with no `audio_tts_sentence` media row and
                    # `build_cloze_back_extra` then omits the `[sound:]` part ENTIRELY.
                    # The audio was not late — it was never a candidate, and no later
                    # synthesis can reach a note whose Back Extra never referenced one.
                    # Measured 2026-09-05: 3 of 84 Norwegian cloze collocations, all
                    # already pushed to the sync server.
                    #
                    # This is the last moment before the note is written, and it is
                    # the RIGHT one: the vocab branch of this same loop already awaits
                    # `_media_fn` for Forvo/Pixabay when TT media is missing, and this
                    # function is already `async` — so no `asyncio.run` is needed here
                    # (the constraint that made the fix look blocked at the mint site,
                    # `_fallback_to_cloze`, which is sync code).
                    #
                    # Fail-OPEN, like `srs.py::_persist_new_card`: a TTS outage must
                    # not stop a cloze reaching Anki. Only the audio is lost, and the
                    # `backfill_cloze_tts` remedy still covers that.
                    try:
                        await synthesize_cloze_audios(
                            self._db,
                            coll_id,
                            uncloze_text(cloze_sentence),
                            item.syntactic_unit.text,
                            voice=get_tts_voice(self._language_code),
                        )
                        sentence_audio = self._db.get_sentence_audio_filename(coll_id)
                    except Exception:
                        # The grep string that did not exist. Before this, the cloze
                        # branch, `create_cloze_note`, `build_cloze_back_extra` and the
                        # whole of `sync_push` emitted NOTHING, so a soundless mint left
                        # no byte in any log — which is why skyv went unnoticed for 74
                        # notes. WARNING, not INFO: the dev server's level suppresses
                        # INFO, the same way it hid the `PRODUCTION_MINT` backlog.
                        _log.warning(
                            "CLOZE_MINT_NO_AUDIO text=%r cid=%d — TTS failed; note created with no [sound:]",
                            item.syntactic_unit.text,
                            coll_id,
                        )
                back_extra = build_cloze_back_extra(
                    item.syntactic_unit.translation,
                    item.syntactic_unit.source_sentence_translation,
                    grammar=item.syntactic_unit.grammar,
                    sentence_audio_filename=sentence_audio,
                )
                try:
                    note_id = self._writer.create_cloze_note(
                        deck_name,
                        cloze_text,
                        back_extra=back_extra,
                        tags=["tunatale", "cloze"],
                        language_code=self._language_code,
                        course=item.syntactic_unit.source == COURSE_SOURCE,
                    )
                    created += 1
                except DuplicateNoteError as exc:
                    note_id = exc.note_id
                    linked += 1

                if sentence_audio and not dry_run:
                    _copy_tt_media_to_anki(self._writer, sentence_audio)

                cards_by_ord = self._writer.get_cards_for_note(note_id)
                # Cloze notetype has exactly one template (ord=0)
                card_ids = {Direction.PRODUCTION: cards_by_ord[0]}
                self._db.set_anki_ids(guid, note_id, card_ids)
                continue

            word = item.syntactic_unit.text
            english = item.syntactic_unit.translation
            audio_tag = ""
            image_tag = ""

            # A language can be synced before its mint notetype exists in Anki
            # (Tagalog, until tunatale-w4m7.15 creates "Tagalog Vocabulary"). That
            # used to raise out of the whole sync, after the clozes ahead of it had
            # already been written. HOLD the word instead — it stays unlinked, so
            # the first sync after the notetype exists mints it — and do it before
            # the media fetch, which would otherwise buy nothing on every sync.
            if mint_l2_field is None:
                try:
                    mint_l2_field = self._writer.get_sort_field_name(model_name)
                except ValueError:
                    mint_l2_field = ""
            if not mint_l2_field:
                no_notetype += 1
                _log.warning(
                    "MINT_NO_NOTETYPE text=%r cid=%d — notetype %r is not in the collection; "
                    "held unlinked until it exists (tunatale-w4m7.15)",
                    word,
                    coll_id,
                    model_name,
                )
                continue

            # Reuse media already generated at card-creation time — the add-time
            # paths (POST /items, /listen, base/key-phrase) now fetch image+audio
            # inline (app.cards.media.vocab_media), so a card is complete in TT
            # before it ever syncs. Only *fetch* here for cards that still have no
            # TT media (legacy rows, seed imports, Anki-originated notes). This is
            # what keeps a card from getting a second, different Pixabay image.
            existing_audio = self._db.get_audio_filename(coll_id)
            existing_image = self._db.get_image_filename(coll_id)

            # A number or a spatial word is DRAWN, never searched for (w4m7.10,
            # hvj0). This path
            # used to be the one that did not ask: a base-list seed or any other
            # card minted here got a Pixabay photo for "five", while only words
            # promoted through the pre-stage got the counting picture. Stored
            # before the fetch so `_media_fn` is asked for audio alone and spends
            # no image query on a word whose picture is already known.
            picture = (
                drawn_picture(word, self._language_code, english, item.syntactic_unit.disambig_key or "")
                if existing_image is None
                else None
            )
            if picture is not None:
                _store_tt_media(self._db, coll_id, "image", picture.filename, picture.svg)
                existing_image = picture.filename

            media = None
            image_refused = False
            if _media_fn is not None and (existing_audio is None or existing_image is None):
                # A minted card is NEW and may not be seen for weeks, so a
                # METERED voice is not rendered here: the mint asks for Forvo
                # alone and `prestage_card_audio` renders the rest when the card
                # is about to be heard (tunatale-r8hk). Sent only when it narrows
                # the request, like `skip_image`.
                audio_mode = mint_audio_mode(self._language_code)
                # A UI-label card's media was fetched after the last sync, while
                # nobody waited (tunatale-xnv9.14). What is held is the answer to
                # this same question, so everything below treats it as one.
                media = held_media(self._db, guid, english)
                if media is None:
                    media_fetched += 1
                    media = await _media_fn(
                        word,
                        english,
                        source_sentence=item.syntactic_unit.source_sentence,
                        grammar=item.syntactic_unit.grammar,
                        used_image_urls=used_image_urls,
                        image_taken=_taken_by_another(self._db, coll_id),
                        **({"skip_image": True} if picture is not None else {}),
                        **({"audio": audio_mode} if audio_mode != "full" else {}),
                    )
                else:
                    held_used += 1
                    if media.image_url:
                        used_image_urls.add(media.image_url)

            if existing_audio is not None:
                _copy_tt_media_to_anki(self._writer, existing_audio)
                audio_tag = f"[sound:{existing_audio}]"
            elif media is not None and media.audio_bytes is not None:
                audio_filename = _audio_filename(word, media.audio_source, self._language_code, media.audio_bytes)
                self._writer.store_media_file(audio_filename, media.audio_bytes)
                audio_tag = f"[sound:{audio_filename}]"
                _store_tt_media(
                    self._db, coll_id, f"audio_{media.audio_source or 'tts'}", audio_filename, media.audio_bytes
                )

            if existing_image is not None:
                _copy_tt_media_to_anki(self._writer, existing_image)
                image_tag = f'<img src="{existing_image}">'
            elif media is not None and media.image_bytes is not None:
                # The same two guards as the add-time write and the pre-stage:
                # bytes another card already shows are refused and re-fetched
                # once with their URL barred, and the filename carries the
                # digest. This path had neither, so it stored exactly the
                # picture the add-time write had just refused (tunatale-t61w).

                async def _refetch(word=word, english=english, item=item, coll_id=coll_id):
                    return await _media_fn(
                        word,
                        english,
                        source_sentence=item.syntactic_unit.source_sentence,
                        grammar=item.syntactic_unit.grammar,
                        used_image_urls=used_image_urls,
                        audio="none",
                        image_taken=_taken_by_another(self._db, coll_id),
                    )

                image, owner = await _image_no_other_card_holds(
                    self._db, coll_id, media, used_image_urls=used_image_urls, refetch=_refetch
                )
                if image is None:
                    # Minted without a picture rather than with a shared one. Not
                    # marked unpicturable: the card is now in the image repair
                    # queue, which the pre-stage drains with its own retry.
                    image_refused = True
                    image_duplicate += 1
                    _log.warning(
                        "image for %r duplicates collocation %d — not stored; minted without a picture",
                        word,
                        owner,
                    )
                else:
                    img_filename = _image_filename(
                        english, image.image_bytes, image.image_ext, source=getattr(image, "image_source", None)
                    )
                    self._writer.store_media_file(img_filename, image.image_bytes)
                    image_tag = f'<img src="{img_filename}">'
                    _store_tt_media(self._db, coll_id, "image", img_filename, image.image_bytes)

            # Classify image fetch status into report counters
            if media is not None and not image_refused:
                img_status = getattr(media, "image_status", None)
                if img_status == "ok":
                    image_ok += 1
                elif img_status == "no_results":
                    image_no_results += 1
                elif img_status and img_status not in (None, "skipped"):
                    image_failed += 1
                    _log.warning(
                        "image fetch failed for %r: status=%s query=%s",
                        word,
                        img_status,
                        getattr(media, "image_query_used", None),
                    )

            # The L2 word lives in the mint notetype's sort field (ord 0) — "Slovene"
            # for Slovene Vocabulary, "Norwegian" for Norwegian Vocabulary.
            # A language with a dictionary adds its layers (Cebuano: Wolff,
            # tunatale-h0q3.2). Fields the notetype lacks are dropped by
            # create_note, so this is safe before the notetype is migrated.
            # The Also line has two authors: the dictionary's part is today's, not the one
            # the card was added with, and a same-meaning partner TT put there stays
            # (tunatale-fau0.2). The row is corrected too, because a partner minted before
            # this note leaves it flagged ``also``, and the push right after this phase
            # writes the row's line (tunatale-3a69). With no dictionary answer at all, the
            # card's own line is all there is.
            given = dictionary_note_fields(self._language_code, word, english, item.syntactic_unit.disambig_key or "")
            extras = self._db.refresh_dictionary_also(coll_id, given.get(ALSO_FIELD, "")) if given else None
            fields = {
                **given,
                ALSO_FIELD: also_line(item.syntactic_unit.extras if extras is None else extras) or "",
                mint_l2_field: word,
                "English": english,
                "Audio": audio_tag,
                "Image": image_tag,
                "Grammar": item.syntactic_unit.grammar or "",
                "Note": item.syntactic_unit.source_sentence or "",
                "DisambigKey": item.syntactic_unit.disambig_key or "",
            }

            try:
                note_id = self._writer.create_note(
                    deck_name,
                    model_name,
                    fields,
                    ["tunatale", UI_TAG] if item.syntactic_unit.source == UI_SOURCE else ["tunatale"],
                    language_code=self._language_code,
                    course=item.syntactic_unit.source == COURSE_SOURCE,
                )
                created += 1
            except DuplicateNoteError as exc:
                note_id = exc.note_id
                linked += 1

            cards_by_ord = self._writer.get_cards_for_note(note_id)
            _ORD_TO_DIR = {0: Direction.RECOGNITION, 1: Direction.PRODUCTION}
            card_ids = {_ORD_TO_DIR[ord_]: cid for ord_, cid in cards_by_ord.items() if ord_ in _ORD_TO_DIR}
            self._db.set_anki_ids(guid, note_id, card_ids)

        # A hold that is missed leaves the same notes and only a slower sync, which
        # reads as a slow day (tunatale-xnv9.14).
        if held_used or media_fetched:
            write_pass_summary(_log, f"HELD_MEDIA used={held_used} fetched={media_fetched}")

        count = created + linked + skipped

        # Reverse-import pass: mint new TT rows from Anki-only notes (Layer 22)
        records = self._reader.get_note_records()
        linked_anki_ids = self._db.list_linked_anki_note_ids()
        notes_created_from_anki = 0

        for rec in records:
            if rec.anki_note_id in linked_anki_ids:
                continue
            if rec.sentence_note:
                # TT authors these from card_data, which lives only in TT; a note
                # with no row (its rows deleted) has nothing to be rebuilt from.
                continue

            card_type = "cloze" if rec.is_cloze else "vocab"
            word_count = max(1, len(rec.l2_text.split()))
            unit = SyntacticUnit(
                text=rec.l2_text,
                translation=rec.translation,
                word_count=word_count,
                difficulty=1,
                source="anki",
                frequency=0,
                disambig_key=rec.disambig_key,
                # Collapse the reader's "no opinion" None to the creation
                # default. This is a CREATE, not a heal: there is no local value
                # for Anki to decline to overwrite, and both columns are NOT
                # NULL. The None sentinel is meaningful only in the heal block
                # above, where it distinguishes "Anki has no such field" from
                # "Anki's field is blank".
                article=rec.article or "",
                extras=rec.extras or (),
                lemma=headword_lemma(rec.l2_text, self._language_code) if word_count == 1 else None,
                source_sentence=rec.note or "",
                source_sentence_translation=rec.sentence_translation,
                card_type=card_type,
            )

            directions: dict[Direction, DirectionState] = {}
            cards_to_import = rec.cards[:1] if rec.is_cloze else rec.cards
            for card in cards_to_import:
                direction = Direction.PRODUCTION if rec.is_cloze else card.direction

                state = queue_to_state(card.queue, card.card_type, card.reps)

                directions[direction] = DirectionState(
                    direction=direction,
                    due_at=card.due_at,
                    stability=card.stability,
                    difficulty=card.difficulty,
                    reps=card.reps,
                    lapses=card.lapses,
                    state=state,
                    last_review=card.last_review,
                    anki_card_id=card.anki_card_id,
                    anki_due=card.anki_due or 0,
                    anki_card_mod=card.anki_card_mod,
                    anki_ord=card.ord,
                    left=card.left,
                    dirty_fsrs=False,
                    last_synced_at=datetime.now(UTC).isoformat(),
                    prior_state=None,
                    introduced_at=_resolve_introduced_at(
                        DirectionState(direction=direction, due_at=card.due_at),
                        state,
                        first_review_ms=card.first_review_ms,
                    ),
                )

            if not directions:
                continue

            self._db.upsert_by_guid(unit, self._language_code, directions, anki_note_id=rec.anki_note_id)
            if rec.image_field is False:
                self._mark_imageless_notetype(self._db.get_collocation_by_anki_note_id(rec.anki_note_id).guid)
            notes_created_from_anki += 1

        return CreateNewReport(
            count=count,
            created=created,
            linked=linked,
            skipped=skipped,
            notes_created_from_anki=notes_created_from_anki,
            image_ok=image_ok,
            image_no_results=image_no_results,
            image_failed=image_failed,
            image_duplicate=image_duplicate,
            no_notetype=no_notetype,
            sentence_lines_held=sentence_lines_held,
        )

    async def promote_production_cards(
        self,
        *,
        dry_run: bool = False,
        limit: int = PRODUCTIONS_PER_SYNC,
    ) -> PromotionReport:
        """Mint production cards for words whose recognition card has graduated.

        A deck imported recognition-only gains the *capability* to carry
        production cards from ``add_production_template``; this is where a word
        actually gets one, when it graduates. It makes NO network call: the image
        must already have been staged into TT by ``prestage_production_images``,
        and a word without one is counted in ``awaiting_image``, logged, and left
        for a later sync (tunatale-byw — fetching here cost a measured 10.0s per
        image and was 88-97%% of a 30-160s sync). It
        serves the forward trigger and the backlog drain through a single query
        (``list_words_awaiting_production``), because a word that graduated
        yesterday and one that graduated before the migration are the same
        thing: graduated recognition, no production direction.

        Paced at *limit* per sync (settled with the user 2026-08-15). The budget
        is spent on **work**, not rows: a word whose notetype cannot carry a
        production card costs one indexed read and is skipped, so the drain is
        never wedged behind an unservable head of the queue.

        Three things this must not do, each measured or observed rather than
        assumed:

        - mint into a notetype with no ``Production`` template (Slovene's
          ``Basic`` phonics notes and its clozes) — the card would be an orphan
          Check Database deletes;
        - mint against an empty ``Image`` — Anki calls that an *empty card* and
          offers to delete it, so those words are counted and left for the cloze
          fallback;
        - create a second collocation. These words already have one; a duplicate
          is the GUID-collision hazard (Layer 33/35).

        The image write and the card mint are one transaction inside
        ``OfflineWriter.mint_production_card`` — see its docstring for why the
        gap between them is the hazard.
        """
        from app.plugins.anki_sync.sync import _copy_tt_media_to_anki

        report = PromotionReport(awaiting=self._db.count_words_awaiting_production())
        if report.awaiting == 0:
            return report
        if dry_run:
            # WARNING, not INFO: start-dev.sh runs uvicorn at --log-level warning
            # and peer-sync only ever runs inside that dev server, so an info line
            # here is written nowhere a human will read it.
            _log.warning("PRODUCTION_MINT awaiting=%d (dry run — nothing minted)", report.awaiting)
            return report

        # The pacing budget. Before tunatale-byw this was `fetches_left`, spent on
        # live image fetches; the fetch is gone but the budget it imposed was
        # load-bearing and is kept exactly. A word settled as "cannot be pictured"
        # costs one unit, because turning a word into a cloze is real, irreversible
        # promotion work — 10 of those a sync is the settled pacing (2026-08-15),
        # and without this one sync could cloze all PRODUCTION_SCAN_LIMIT rows.
        # A closed-class word still costs nothing: it is routed before this point,
        # exactly as it was routed before the fetch.
        budget_left = limit
        for cand in self._db.list_words_awaiting_production(limit=PRODUCTION_SCAN_LIMIT):
            if report.minted + report.adopted >= limit or budget_left <= 0:
                break

            if not self._writer.production_capable(cand.anki_note_id):
                report.no_template += 1
                if cand.requested:
                    # Asked for, but this note can never carry the card: end the ask
                    # rather than read "asked" forever (PR #582 review F3).
                    self._db.decline_production_request(cand.collocation_id)
                continue

            unit = cand.item.syntactic_unit
            material = self._reader.get_cloze_material(cand.anki_note_id)

            # A DRAWN word — a number (tunatale-elrj) or a spatial word (hvj0) —
            # overtakes the closed-class fork below. For a number:
            # It does NOT loosen it: `fem` really is closed-class — the deck says
            # `determinative`, the profile maps that to DET, and DET is in the
            # language's closed-class set — but it is the one closed class with a
            # perfect, unambiguous picture, the quantity itself. A cloze is the
            # wrong shape for it in a way a preposition's is not: "jeg har ___
            # barn" admits every number, so the card constrains nothing and marks
            # a right answer wrong. Every other determinative (`denne`, `hver`,
            # `min`) still clozes, and a test holds that. A spatial word never
            # reaches the fork as closed-class at all (`is_function_word` vetoes
            # it); it is here for the stale-marker veto further down.
            #
            # The picture is DRAWN by `prestage_production_images`, never here —
            # this phase makes no network call and now makes no drawing either,
            # so its contract is unchanged: it mints from what is already staged.
            is_drawn = drawn_picture(unit.text, self._language_code, unit.translation, unit.disambig_key) is not None
            if not is_drawn and is_function_word(unit.text, self._language_code, upos=material.upos):
                # Closed-class words route to a cloze without spending a fetch: a
                # photo of "til" is noise, and minting a card with a meaningless
                # image is the failure mode this whole router exists to avoid. The
                # test goes through the language registry — the deck's own POS label
                # is mapped to a UPOS tag by its notetype profile — so this is the
                # same closed-class decision `/listen` makes, not a parallel one.
                self._serve_with_cloze(cand, material, report)
                continue

            filename = self._db.get_image_filename(cand.collocation_id)
            # `is_drawn` vetoes the marker as well. It records a verdict about a
            # PHOTO search — "Pixabay had nothing for 'five'" — and every drawn
            # word in the real deck predates the drawing, so letting that stale
            # verdict stand would permanently mis-shape exactly the words this
            # change exists to fix. A drawn word with no picture yet falls through to
            # `awaiting_image` below and waits for the pre-stage, which is the
            # correct reading of "not drawn yet".
            if not is_drawn and filename is None and self._db.is_image_unavailable(cand.collocation_id):
                # The pre-stage already looked and found nothing picturable, so
                # this is the settled "cannot be pictured" case, not an early one.
                # Same destination as before the fetch moved off the sync: a card
                # fronted by a meaningless picture is worse than a cloze. Costs a
                # budget unit, as the fetch that used to reach this verdict did.
                budget_left -= 1
                self._serve_with_cloze(cand, material, report)
                continue

            if filename is None:
                # ⚠️ THE SYNC MAKES NO NETWORK CALL. This used to fetch inline —
                # an LLM call plus a Pixabay search and download, serially, at a
                # measured 10.0s median per image and up to `limit` per sync. That
                # was 88-97%% of a 30-160s sync and the whole of tunatale-byw.
                # `prestage_production_images` does the fetching off the critical
                # path; when it has not reached a word yet, the sync says so and
                # moves on. The word is not lost — deck order is stable, so it is
                # still at the head next sync, by which time an image exists.
                #
                # Deliberately NOT a cloze fallback: "no image yet" and "cannot be
                # pictured" are different claims, and only the pre-stage can tell
                # them apart. Clozing here would permanently mis-shape a word that
                # was merely early.
                report.awaiting_image += 1
                _log.warning(
                    "PRODUCTION_MINT no pre-staged image for %r — skipped (pre-stage has not reached it yet)",
                    unit.text,
                )
                continue

            # Reuse the picture the card already has — a word imaged at add time
            # must not acquire a second, different one.
            _copy_tt_media_to_anki(self._writer, filename)

            minted = self._writer.mint_production_card(
                cand.anki_note_id, f'<img src="{filename}">', front=cand.requested
            )
            self._db.add_production_direction(
                cand.collocation_id,
                anki_card_id=minted.card_id,
                anki_due=minted.due,
            )
            if minted.recognition_card_id is not None and minted.recognition_due is not None:
                self._db.mirror_anki_due(minted.recognition_card_id, minted.recognition_due)
            if cand.requested:
                self._db.clear_production_request(cand.collocation_id)
            if minted.created:
                report.minted += 1
            else:
                report.adopted += 1

        # WARNING, not INFO — see the dry-run branch above. This is the only line
        # that reports what the phase DID, and its branch counters are what
        # separate "minted 10" from "skipped 200 as no_template" from "routed 200
        # to cloze". Suppressed at the dev server's log level, the Norwegian
        # backlog sat at 1435 with nothing minted since 2026-07-25 and the reason
        # was unreadable rather than unknown (tunatale-byw, 2026-08-19).
        _log.warning(
            "PRODUCTION_MINT awaiting=%d minted=%d adopted=%d clozed=%d unservable=%d no_template=%d awaiting_image=%d",
            report.awaiting,
            report.minted,
            report.adopted,
            report.clozed,
            report.unservable,
            report.no_template,
            report.awaiting_image,
        )
        return report

    def _serve_with_cloze(self, cand, material, report: PromotionReport) -> None:
        """The cloze route, plus what a word the learner asked for gets (tunatale-dvdm.4).

        When the cloze serves an asked-for word (made or adopted), the word's
        recognition card comes to the front, as the picture route brings it, and
        the request is cleared so it cannot revive when the cloze is retired
        (review F5). A declined cloze (``unservable``) keeps the request: a later
        sync may find a sentence for it (``cloze_prestage``).
        """
        served_before = report.clozed + report.adopted
        self._fallback_to_cloze(cand, material, report)
        if not cand.requested or report.clozed + report.adopted == served_before:
            return
        self._db.clear_production_request(cand.collocation_id)
        card_id = cand.item.directions[Direction.RECOGNITION].anki_card_id
        if card_id is not None:
            due = self._writer.move_new_card_to_front(card_id, ahead_of_band=True)
            if due is not None:
                self._db.mirror_anki_due(card_id, due)

    def _fallback_to_cloze(self, cand, material, report: PromotionReport) -> None:
        """Give *cand* a cloze production card built from the note's own fields.

        The word cannot be pictured — it is closed-class, or its image search
        came back empty — and a production card fronted by a meaningless picture
        is worse than none. A cloze is a **separate note** on Anki's built-in
        ``Cloze`` notetype, so this writes a TT collocation and stops: the next
        sync's ``sync_create_new`` mints the note, reads back the card id and
        links it, exactly as it does for a ``/listen`` cloze. Nothing is written
        to the collection here.

        Declines (counting ``unservable``) in two cases. When no example sentence
        can carry the cloze — the LLM tier that would serve those is not built.
        And when the word's own disambig is empty: a cloze collocation carries no
        disambig, so the two rows would share the ``(text, language, disambig)``
        identity, and ``add_collocation`` would merge into the vocab row and add
        a production direction with no Anki card behind it — the stranding shape,
        arriving by a different road. 28 rows in the real Norwegian deck have an
        empty ``Word class``; none is a candidate today, so this guard costs
        nothing measurable and the failure it prevents would be silent.
        """
        unit = cand.item.syntactic_unit
        # ONE answer for a variant-pair front (``fra, ifra`` → ``fra``, the more
        # common spelling: the user's call, 2026-09-25). It keys the cache, the
        # boundary check and the cloze row. Every one of those used to key on the
        # comma string, which no sentence contains, so the four variant-pair
        # words sat unservable on the live deck (tunatale-i0x6). For any other
        # word the answer IS unit.text and nothing below changes.
        answer = cloze_answer_spelling(self._language_code, unit.text)
        # The cloze row's identity. Empty for the word's shared cloze; `sense:<Word
        # class>` when another meaning of the same spelling already owns that one:
        # each meaning gets its own cloze (the user's call, 2026-09-27,
        # tunatale-umbu). The prefix keeps it from merging into the vocab row,
        # whose disambig is the bare Word class.
        cloze_disambig = ""
        existing_id = self._db.get_collocation_id_by_guid(compute_guid(answer, self._language_code, ""))
        existing = self._db.get_collocation_by_id(existing_id)[1].syntactic_unit if existing_id is not None else None
        if existing is not None and existing.card_type == "cloze":
            existing_base = self._db.get_base_collocation_id(existing_id)
            if existing_base is None:
                # A cloze of this word already exists — made from a lesson, which
                # never links (only this method calls set_base_collocation_id).
                # Minting would give the learner the same card twice; link the
                # existing one instead, and leave its own sentence alone.
                self._db.set_base_collocation_id(existing_id, cand.collocation_id)
                report.adopted += 1
                return
            if existing_base != cand.collocation_id:
                owner = self._db.get_collocation_by_id(existing_base)[1].syntactic_unit
                if existing.translation == unit.translation != owner.translation:
                    # A mint cloze copies the translation of the word it was made
                    # for, so this one is THIS meaning's. Before #229 every sync
                    # re-pointed a shared cloze to whichever homograph was
                    # uncovered, and the flip-flop left three on the wrong meaning
                    # (live 2026-09-27). Deterministic, so it moves once: the
                    # displaced meaning fails this test and gets its own cloze.
                    self._db.set_base_collocation_id(existing_id, cand.collocation_id)
                    report.adopted += 1
                    return
                cloze_disambig = f"sense:{unit.disambig_key.strip()}" if unit.disambig_key.strip() else ""
                if not cloze_disambig:
                    report.unservable += 1
                    _log.warning(
                        "PRODUCTION_MINT_UNSERVABLE text=%r cid=%d — its cloze %r covers cid=%d and this word"
                        " carries no disambig to tell its own apart",
                        unit.text,
                        cand.collocation_id,
                        answer,
                        existing_base,
                    )
                    return
        variants = card_surface_variants(self._language_code, unit.text)
        choice = choose_cloze_sentence(
            unit.text,
            material.examples,
            material.inflections,
            variants=[answer, *(v for v in variants if v != answer)],
        )
        if choice is None:
            # The LLM tier. `choose_cloze_sentence`'s docstring has always ended
            # "the word needs the LLM tier, which is not built" — this is where
            # its output arrives (tunatale-keb0). The sentence was generated and
            # judged OFF the critical path by `prestage_cloze_sentences`; nothing
            # here makes a network call.
            #
            # Second, not first: a deck-authored example is real language and
            # `Example sentences` is 98.7% populated, so preferring the cache
            # would swap almost the whole deck for model output — a far larger
            # change than the one this is for.
            cached = self._db.get_cached_cloze_sentence(
                cloze_cache_key(self._db, self._language_code, unit.text, unit.disambig_key, answer),
                self._language_code,
            )
            if (
                cached is not None
                # The judge never answered (a 429): nothing has looked at this
                # sentence, so it waits for the prestage to re-judge it. Live
                # 2026-09-28, an unjudged 'hun snakker om.' minted (tunatale-0xc7).
                # `underdetermined` still mints: the user's 2026-09-06 call.
                and cached.status != UNJUDGED
                and re.search(rf"\b{re.escape(answer)}\b", cached.sentence, re.IGNORECASE)
                # A row cached before the generator refused templates (live 'mot',
                # 2026-09-27) must stay inert rather than mint stray blanks.
                and not carries_a_blank(cached.sentence)
            ):
                # The boundary check is not redundant with the generator's. A
                # cached row can predate a prompt change, and a cloze whose
                # answer is absent from its own sentence blanks nothing —
                # `make_cloze_text` would store the sentence unmarked and Anki
                # would call the note an empty card.
                # ⚠️ `cached.sentence_translation`, NEVER `unit.translation`.
                # ClozeChoice.gloss is the SENTENCE's gloss — it lands in the
                # `<span class="st">` slot — while `unit.translation` is the
                # WORD's, which belongs in the `<i>` slot that
                # `build_cloze_back_extra` fills separately. Passing the word's
                # here wrote one string into BOTH, and 18 of 109 live cloze
                # cards rendered the same text twice: `Han ble reddet
                # {{c1::av}} legen.` showed `of` and `of` (tunatale-ml06).
                #
                # All 18 were function words, which is the tell rather than a
                # coincidence — they have no usable deck-authored example, so
                # they are exactly the words that reach this tier.
                #
                # Empty when the cache has none, which is a real and expected
                # state: an empty slot says nothing, while a duplicated gloss
                # READS as a translation of the sentence and is not. That is
                # why this survived four days unnoticed.
                choice = ClozeChoice(
                    sentence=cached.sentence,
                    gloss=cached.sentence_translation,
                    surface=answer,
                )

        if choice is None:
            report.unservable += 1
            # `cached` is always bound here: reaching this line means the first
            # `choice is None` block ran. Naming the unjudged case keeps the log
            # from saying "no staged sentence" about a row that exists.
            staged = (
                "staged sentence not yet judged"
                if cached is not None and cached.status == UNJUDGED
                else "no staged sentence"
            )
            _log.warning(
                "PRODUCTION_MINT_UNSERVABLE text=%r cid=%d — no image, no clozable example, %s",
                unit.text,
                cand.collocation_id,
                staged,
            )
            return

        if not unit.disambig_key.strip():
            report.unservable += 1
            _log.warning(
                "PRODUCTION_MINT_UNSERVABLE text=%r cid=%d — the word carries no disambig, so a cloze"
                " row would collide with its own vocab collocation",
                unit.text,
                cand.collocation_id,
            )
            return

        # Store the cloze pre-built, like `/listen` does: the surface to blank is
        # the sentence's own inflected form, which `sync_create_new` could not
        # re-derive from the headword. `make_cloze_text` is idempotent, so its
        # second pass there leaves this untouched.
        cloze_unit = SyntacticUnit(
            text=answer,
            translation=unit.translation,
            word_count=1,
            difficulty=unit.difficulty,
            source="anki",
            frequency=unit.frequency,
            lemma=answer.casefold(),
            disambig_key=cloze_disambig,
            card_type="cloze",
            source_sentence=make_cloze_text(choice.surface, choice.sentence),
            source_sentence_translation=choice.gloss,
        )
        self._db.add_collocation(cloze_unit, language_code=self._language_code)
        # Record WHICH word this cloze covers. The rows stay separate — sync maps
        # one Anki note to one collocation — but every reader now resolves the
        # word rather than whichever of the two the lemma index happened to
        # return, and the selection query excludes by this link rather than by a
        # text match that could not tell two homographs apart.
        #
        # Re-derive the id from the guid rather than from `add_collocation`, which
        # returns whether it created the row, not which row: on the idempotent
        # second pass there is no new id to return but the link still has to hold.
        cloze_id = self._db.get_collocation_id_by_guid(
            compute_guid(cloze_unit.text, self._language_code, cloze_unit.disambig_key or "")
        )
        self._db.set_base_collocation_id(cloze_id, cand.collocation_id)
        report.clozed += 1
