"""The Grade page's backend: a lesson's grade plan, and a Save that applies an explicit grade set (tunatale-5i1p.2).

Contract and oracle: ``.beads-tasks/briefs/design-grade-page-2026-11.md`` § Slice 2.
Replaced the "Mark as Listened" popup's ``GET .../listen-preview`` and
``POST /listen``; the popup and both routes retired in tunatale-5i1p.16, so this
is the only way a lesson is marked studied.

Explicit grades only. A row the page does not send is untouched: no revlog row,
its direction row unchanged. That retired the popup's polarity, where an absent
row meant "Good".

Every grade goes through ``_apply_grade_now``, with one shared load balancer and
a monotonic grade clock across the batch. A grade on a REVIEW card that is not due logs Anki's
review-ahead kind (3) and does not charge today's review limit (owner,
2026-11-13: "Match Anki").

What a Save adds (word suggestions, contrast cards) and the study mark (the
lesson's own card list, one listen row) reuse the retired listen's helpers, fed
by the same ``_build_listen_plan`` read the plan makes, so a suggestion's
``will_create`` and what the Save creates cannot drift (the 6a5c718 class).

Sentence mining (tunatale-h0q3.66): the plan lists the lesson's lines
(``sentence_lines``), and a Save carries the learner's changes to them as
``sentence_edits``, applied through ``sentence_mining`` (the one write path;
design-sentence-mining-2026-11.md § 5).
"""

from __future__ import annotations

import dataclasses
import datetime
import re
from collections import Counter
from typing import Annotated

import anyio
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request

from app.api import app_state
from app.api.models import (
    DueCountsResponse,
    GradePlanResponse,
    GradeRequest,
    GradeResponse,
    SentenceLinesRequest,
    SentenceLinesResponse,
    SentenceLinesSaveResponse,
)
from app.api.srs import (
    _add_contrast_cards,
    _analyze_lesson_words,
    _apply_grade_now,
    _build_listen_plan,
    _create_ranked_words,
    _DeckIndexes,
    _drill_dict,
    _listen_day_window,
    _ListenPlan,
    _record_study_pass,
    _review_is_due,
    _schedule_listen_media,
    drill_view_dict,
)
from app.llm.translate import generate_word_gloss
from app.models.lesson import has_dialogue_pass
from app.models.srs_item import Direction, DirectionState, SRSItem, SRSState
from app.srs import sentence_mining
from app.srs.affix_drill_card import affix_card_key
from app.srs.anki_mirror.queue_stats import (
    advance_learning_cutoff,
    build_live_load_balancer,
    resolve_col_crt,
    resolve_fsrs_params,
    resolve_learning_steps,
    resolve_relearning_steps,
)
from app.srs.anki_mirror.rollover import anki_today
from app.srs.db_collocations import spelled_form
from app.srs.drill_card import DrillCard, drill_card, is_drill_key
from app.srs.lesson_card_mint import drill_suggestions, lesson_card_rows
from app.srs.lesson_cards import COURSE_SOURCE, LessonCard, lesson_cards
from app.srs.sentence_card import SENTENCE_KEY_PREFIX, SentenceCard, sentence_card
from app.srs.sentence_lines import line_set, sentence_lines
from app.srs.ui_cards import UI_SOURCE

router = APIRouter(prefix="/api/srs", tags=["srs"])

# A row the plan could have offered but which can no longer be graded: the
# page's plan is stale, so it refetches (409). Anything else wrong with a row
# is a bad request (422).
_STALE = {"graded_today", "not_ripe", "new", "suspended", "buried", "known"}


@dataclasses.dataclass(frozen=True)
class _LessonCard:
    item_id: int
    kind: str
    item: SRSItem
    sentence: SentenceCard | None = None
    drill: DrillCard | None = None

    def text(self, passed: int) -> str:
        if self.drill is not None:
            return self.drill.view(passed).answer
        if self.sentence is not None:
            return self.sentence.text
        # As the card shows it: Wolff's marked Spelling (kiní), not the plain text (tunatale-40uw).
        unit = self.item.syntactic_unit
        return spelled_form(unit.text, unit.extras)

    def gloss(self, passed: int) -> str:
        if self.drill is not None:
            return self.drill.view(passed).english
        return self.sentence.english if self.sentence is not None else self.item.syntactic_unit.translation or ""


def _line_prefix(lesson, content_id: str) -> str:
    """The key prefix of the lesson's lines (``sentence_lines.line_set``)."""
    return f"{SENTENCE_KEY_PREFIX}{line_set(lesson, content_id)}:"


def _lesson_cards(db, lesson, plan: _ListenPlan, content_id: str) -> dict[int, _LessonCard]:
    """The lesson's cards by id: its words, its phrases (a phrase wins a shared card), its own sentence
    and drill cards, and its affix drill's card.

    Sentence cards are every row of every line under the lesson's key prefix
    (``sent:<set>:``, or ``sent:<content id>:`` with no list): the lines its card
    list names, blanks mined since (they join the line's sibling group), and lines
    mined that the list does not name (tunatale-h0q3.66). A drill
    card (5i1p.4) is its own sibling group, read at the step its passed steps ask for (h0q3.73).
    A function-word cloze is not a row: the popup never graded one.
    """
    cards: dict[int, _LessonCard] = {cid: _LessonCard(cid, "word", item) for cid, item in plan.word_cards.items()}
    cards.update({cid: _LessonCard(cid, "phrase", item) for cid, item in plan.phrase_cards.items()})
    story = lesson.generation_metadata.get("story") or {}
    lines: dict[str, None] = {}
    for card in lesson_cards(story):
        made = sentence_card(card.unit)
        if made is not None:
            lines.setdefault(made.line_key, None)
        elif drill_card(card.unit) is not None:
            lines.setdefault(card.unit.disambig_key, None)
    for line_key in db.list_sibling_groups(_line_prefix(lesson, content_id)):
        if not is_drill_key(line_key):
            lines.setdefault(line_key, None)
    # The pattern's affix drill card (5i1p.6), on every lesson that drills the pattern.
    affix_key = affix_card_key(lesson)
    if affix_key is not None:
        lines.setdefault(affix_key, None)
    for line_key in lines:
        for _guid, item, cid in db.list_sibling_rows(line_key):
            made = sentence_card(item.syntactic_unit)
            if made is not None:
                cards[cid] = _LessonCard(cid, "sentence", item, made)
            elif (drill := drill_card(item.syntactic_unit)) is not None:
                cards[cid] = _LessonCard(cid, "drill", item, drill=drill)
    return cards


@dataclasses.dataclass(frozen=True)
class _Window:
    """Today's Anki day, read once per request so every row is classified against the same instant."""

    today: datetime.date
    start: datetime.datetime
    end: datetime.datetime
    end_of_day_utc: str
    now: datetime.datetime

    @classmethod
    def read(cls) -> _Window:
        start, end, end_of_day_utc = _listen_day_window()
        return cls(anki_today(), start, end, end_of_day_utc, datetime.datetime.now(datetime.UTC))


def _as_utc(value: datetime.datetime) -> datetime.datetime:
    return value.replace(tzinfo=datetime.UTC) if value.tzinfo is None else value.astimezone(datetime.UTC)


def _grade_class(rec: DirectionState, window: _Window, day_level: bool = False) -> tuple[str | None, str | None]:
    """``(grade_class, None)`` when the page may grade *rec* now, else ``(None, reason)``.

    REVIEW: once per Anki day (graded today → refused), then due or ahead by
    the same boundary ``count_review_due_collocations`` uses. (Re)learning: only
    once its step is ripe: an intraday step at its instant, a *day_level* one
    (``db.day_level_directions``, Anki's queue 3) on its date, as Anki gathers
    ``due <= today`` from 04:00 local (Layer 109; the instant made a card due
    today wait for 04:00 UTC east of UTC+3). Every other state (new, suspended, buried, known) is
    never a row. A REVIEW or (re)learning row with no due date is not either:
    ``due_at`` is NOT NULL in a fresh schema, but migration 451 added it
    nullable and the live decks were built through it.
    """
    gradable = (SRSState.REVIEW, SRSState.LEARNING, SRSState.RELEARNING)
    if rec.state in gradable and rec.due_at is None:
        return None, "no_due_date"
    if rec.state in (SRSState.LEARNING, SRSState.RELEARNING):
        due = _as_utc(rec.due_at)
        if (due.date() <= window.today) if day_level else (due <= window.now):
            return "learning", None
        return None, "not_ripe"
    if rec.state == SRSState.REVIEW:
        lr = rec.last_review
        if isinstance(lr, datetime.datetime) and window.start <= _as_utc(lr) < window.end:
            return None, "graded_today"
        return ("due" if _review_is_due(rec, window.end_of_day_utc) else "ahead"), None
    return None, rec.state.value


def _lesson_plan(db, store, lesson, content_id: str, indexes: _DeckIndexes | None = None):
    """The read behind the Grade page and the lesson list's badge: one, so the two cannot disagree (tunatale-mmcl)."""
    # Anki releases yesterday's sibling-buries at rollover; TT does it here and on
    # the card-review path. Without it a card buried yesterday is missing from the
    # plan, and refused by a Save, until card reviews are next opened.
    db.unbury_if_needed(anki_today())
    words = _analyze_lesson_words(lesson, db, indexes)
    return words, _build_listen_plan(db, store, lesson, content_id, words, indexes)


async def _read_plan(request: Request, content_id: str):
    store = request.state.content_store
    lesson = store.get_readable_content(content_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    db = request.state.srs_db
    words, plan = await anyio.to_thread.run_sync(_lesson_plan, db, store, lesson, content_id)
    return db, lesson, words, plan


@router.get("/content/{content_id}/grade-plan", status_code=200, response_model=GradePlanResponse)
async def get_grade_plan(
    content_id: str,
    request: Request,
    range_days: int | None = Query(None, ge=0),
) -> dict:
    """The lesson's gradable cards, one row per direction, soonest first; plus what a Save would add.

    ``range_days`` keeps REVIEW rows due within that many days of today (0 =
    due today); omitted, every gradable row. Ripe (re)learning rows always
    show. Rows past the range, and unripe steps, are counted in ``later``.
    Read-only.
    """
    db, lesson, _words, plan = await _read_plan(request, content_id)
    rows, later, waiting_new = _plan_rows(db, lesson, plan, _Window.read(), range_days, content_id)
    drills = _drill_offers(db, lesson, plan)
    return {
        "studied": db.has_listen(content_id),
        "studied_today": db.studied_today(content_id),
        "listen_count": db.count_listens(content_id),
        "last_studied_at": db.last_listen_at(content_id),
        "range_days": range_days,
        "cards": rows,
        "later": later,
        "waiting_new": waiting_new,
        "dialogue": _dialogue(db, request.state.content_store, lesson, content_id),
        "suggestions": {
            "words": [
                {"key": c["lemma"], "text": c["text"], "gloss": c["translation"], "will_create": c["will_create"]}
                for c in plan.creates
            ],
            "contrast": plan.affix_cards,
            "drills": [_drill_suggestion(lesson, card, live, off) for card, live, off in drills],
            "sentences": [_line_dict(line) for line in sentence_lines(db, lesson, content_id)],
            "sentence_budget": max(0, plan.sentence_budget - sum(live for _, live, _ in drills)),
            "budget": {
                "cap": plan.new_cap,
                "left": plan.intro_budget,
                "used_by": _budget_used_by(db, request.state.content_store),
            },
        },
        "line_spellings": _line_spellings(db, lesson),
    }


def _dialogue(db, store, lesson, content_id: str) -> dict | None:
    """The dialogue *content_id* is, with the learner's answer; ``None`` for a drill lesson or a review session.

    The answer belongs to the course day, so a corrected lesson shows the one given
    before the correction (``PUT /api/curriculum/{id}/dialogues/{day}`` stores it).
    """
    days = store.days_of_lessons([content_id]) if has_dialogue_pass(lesson) else []
    if not days:
        return None
    ((curriculum_id, day),) = days
    answer = db.dialogue_familiarity(curriculum_id).get(day, "learning")
    return {"curriculum_id": curriculum_id, "day": day, "familiarity": answer}


def _line_spellings(db, lesson) -> dict[str, str]:
    """Each of the lesson's lines a sentence card spells, mapped to the card's text (tunatale-sdhu).

    The Say it list draws a word's line from the transcript, which is the
    lesson's spelling ("Kini si Mister Gamelo."); the line's card may show
    another ("Kiní si Místir Gamélo.", Wolff's marks). A card keeps the lesson's
    text as ``spoken``, so a line maps to the one text its cards show. A line
    spelled two ways by its cards is left out: neither is *the* card's.
    """
    spoken = sorted({phrase.text for section in lesson.sections for phrase in section.phrases})
    shown: dict[str, set[str]] = {}
    for raw in db.list_card_data_spoken(SENTENCE_KEY_PREFIX, spoken):
        card = SentenceCard.from_json(raw)
        if card is not None:
            shown.setdefault(card.spoken, set()).add(card.text)
    return {line: next(iter(texts)) for line, texts in shown.items() if len(texts) == 1}


#: The bracket a lesson title ends with, which places it in its course: "Where Is He (Wolff 1, part 1)".
_TITLE_BRACKET = re.compile(r"\s*\([^()]*\)$")


def _budget_used_by(db, store) -> list[dict]:
    """Who took today's new cards, largest first (``GradeBudgetUse``); the counts add up to what the budget was charged."""
    rows = db.list_new_cards_charged_today(anki_today())
    titles = store.current_titles_by_card_set(
        {card_set for made_today, source, card_set in rows if made_today and source == COURSE_SOURCE and card_set}
    )
    counts: Counter[tuple[str, str | None]] = Counter()
    for made_today, source, card_set in rows:
        if not made_today:
            counts["review", None] += 1
        elif source == UI_SOURCE:
            counts["labels", None] += 1
        elif source == COURSE_SOURCE and card_set in titles:
            counts["lesson", _TITLE_BRACKET.sub("", titles[card_set])] += 1
        else:
            counts["other", None] += 1
    return [{"kind": kind, "title": title, "count": n} for (kind, title), n in counts.most_common()]


def _drill_suggestion(lesson, card: LessonCard, live: bool, off: bool) -> dict:
    """A drill suggestion as the card opens: its first step, under the lesson's instruction for it."""
    drill = drill_card(card.unit)
    story = lesson.generation_metadata["story"]
    authored = story["exercises" if drill.exercise else "drills"][drill.drill - 1]
    return {
        "key": card.unit.disambig_key,
        "drill": drill_view_dict(drill.view(0)),
        # The braces mark a word for the narrator's voice (tunatale-h0q3.109); the page shows it plain.
        "instruction": re.sub(r"[{}]", "", authored.get("instruction") or ""),
        "will_create": live,
        "turned_off": off,
    }


def _drill_offers(db, lesson, plan: _ListenPlan) -> list[tuple[LessonCard, bool, bool]]:
    """The list's drill cards a Save may mint: ``(card, live, turned_off)`` (tunatale-5i1p.12).

    *live*: the day's budget reaches it. Called with the same arguments by the plan
    and the Save, so a row's ``will_create`` and what the Save does stay in step.
    They draw on what the words and the contrast cards leave (``plan.sentence_budget``);
    the pattern's sentence blanks get what they leave in turn. A card turned off on
    an earlier Save comes back flagged, never live: like a card past the budget, it
    draws on the budget only once turned back on (``over_cap``), so an off row shifts
    no other row's ``will_create`` (tunatale-5i1p.17).
    """
    story = lesson.generation_metadata.get("story") or {}
    offers: list[tuple[LessonCard, bool, bool]] = []
    charged = 0
    for card, off in drill_suggestions(db, story):
        live = not off and charged < plan.sentence_budget
        charged += not off
        offers.append((card, live, off))
    return offers


def _token_dict(token) -> dict:
    return {
        "start": token.start,
        "end": token.end,
        "part": token.part,
        "state": token.state,
        "origin": token.origin,
        "reviewed": token.reviewed,
        "gloss": token.gloss,
        "in_deck": token.in_deck,
        "suggested": token.suggested,
        "stem": _token_dict(token.stem) if token.stem is not None else None,
    }


def _line_dict(line) -> dict:
    return {
        "line_key": line.line_key,
        "speaker": line.speaker,
        "text": line.text,
        "english": line.english,
        "linked": line.linked,
        "tokens": [_token_dict(t) for t in line.tokens],
        "whole": _token_dict(line.whole),
        "dialogue_index": line.dialogue_index,
        "spoken_map": line.spoken_map,
        "line_part": line.line_part,
        "line_parts": line.line_parts,
    }


@router.get("/due-counts", status_code=200, response_model=DueCountsResponse)
async def get_due_counts(
    request: Request,
    content_id: Annotated[list[str] | None, Query()] = None,
    range_days: int | None = Query(None, ge=0),
) -> dict:
    """Per lesson, how many rows its Grade page shows for *range_days* (the lesson list's badge).

    Same reads and the same row rule as ``get_grade_plan``, so the badge and
    the page cannot disagree. An id with no readable lesson is left out.
    It writes what opening each Grade page would: the day's unbury, and the
    lemma cache of a lesson not analysed before. The deck-wide indexes are built
    once for all the lessons, in a worker thread (tunatale-5i1p.11): per lesson,
    12 lessons measured 0.6-0.8 s on the event loop.
    """
    store, db = request.state.content_store, request.state.srs_db
    window = _Window.read()

    def count_all() -> dict[str, int]:
        indexes = _DeckIndexes(db)
        counts: dict[str, int] = {}
        # One connection for the whole count, in this worker thread: the per-word
        # card lookups opened 3012 over 41 lessons (tunatale-38ke).
        with db.held_connection():
            for cid in content_id or []:
                lesson = store.get_readable_content(cid)
                if lesson is None:
                    continue
                _words, plan = _lesson_plan(db, store, lesson, cid, indexes)
                counts[cid] = len(_plan_rows(db, lesson, plan, window, range_days, cid)[0])
        return counts

    return {"counts": await anyio.to_thread.run_sync(count_all)}


def _plan_rows(db, lesson, plan: _ListenPlan, window: _Window, range_days: int | None, content_id: str):
    """The Grade page's rows for *range_days*, soonest first, with the ``later`` and ``waiting_new`` tallies."""
    horizon = (
        None
        if range_days is None
        else datetime.datetime.combine(
            window.today + datetime.timedelta(days=range_days), datetime.time.max
        ).isoformat()
    )
    rows: list[dict] = []
    later = {Direction.RECOGNITION.value: 0, Direction.PRODUCTION.value: 0}
    waiting_new = 0
    cards = _lesson_cards(db, lesson, plan, content_id)
    day_level = db.day_level_directions(cards)
    for card in cards.values():
        for direction, rec in card.item.directions.items():
            if rec.state == SRSState.NEW:
                waiting_new += 1
                continue
            grade_class, reason = _grade_class(rec, window, (card.item_id, direction) in day_level)
            if grade_class is None:
                if reason == "not_ripe":
                    later[direction.value] += 1
                continue
            if grade_class == "ahead" and horizon is not None and not _review_is_due(rec, horizon):
                later[direction.value] += 1
                continue
            blank = card.sentence.blank if card.sentence is not None else None
            passed = db.count_steps_passed(card.item_id) if card.drill is not None else 0
            rows.append(
                {
                    "item_id": card.item_id,
                    "direction": direction.value,
                    "kind": card.kind,
                    "text": card.text(passed),
                    "gloss": card.gloss(passed),
                    "due_at": rec.due_at.isoformat(),
                    "grade_class": grade_class,
                    "line_key": card.sentence.line_key if card.sentence is not None else None,
                    "blank_start": blank[0] if blank else None,
                    "blank_end": blank[1] if blank else None,
                    "drill": _drill_dict(card.item.syntactic_unit, db, card.item_id) if card.drill else None,
                    "cue": _cue_dict(card.sentence),
                }
            )
    rows.sort(key=lambda r: (r["due_at"], r["item_id"], r["direction"]))
    return rows, later, waiting_new


def _cue_dict(sentence: SentenceCard | None) -> dict | None:
    """A sentence row's cue: who said the line before, and what (owner, 2026-11-21: without it a whole
    line hidden cannot be recalled)."""
    if sentence is None or sentence.cue is None:
        return None
    return {"speaker": sentence.cue.speaker, "text": sentence.cue.text}


def _refusals(db, cards: dict[int, _LessonCard], body: GradeRequest, window: _Window) -> tuple[int, list[dict]]:
    """Every row of *body* that cannot be applied, in request order, and the status to refuse with (0 = none)."""
    rows: list[dict] = []
    seen: set[tuple[int, str]] = set()
    day_level = db.day_level_directions(cards)
    for grade in body.card_grades:
        key = (grade.item_id, grade.direction)
        reason = None
        if key in seen:
            reason = "duplicate"
        elif grade.item_id not in cards:
            reason = "unknown" if db.get_collocation_by_id(grade.item_id) is None else "not_in_lesson"
        else:
            rec = cards[grade.item_id].item.directions.get(Direction(grade.direction))
            day = (grade.item_id, Direction(grade.direction)) in day_level
            reason = "no_direction" if rec is None else _grade_class(rec, window, day)[1]
        seen.add(key)
        if reason is not None:
            rows.append({"item_id": grade.item_id, "direction": grade.direction, "reason": reason})
    if not rows:
        return 0, rows
    return (409 if all(r["reason"] in _STALE for r in rows) else 422), rows


@router.post("/content/{content_id}/grade", status_code=200, response_model=GradeResponse)
async def grade_lesson(
    content_id: str, body: GradeRequest, request: Request, background_tasks: BackgroundTasks
) -> dict:
    """Save the Grade page: apply the grades sent, add the suggestions left on, and mark the lesson studied.

    Order: validate every grade (any refusal applies nothing: 422 for a row
    that was never this lesson's to grade, else 409, the plan was stale and the
    page refetches), then the grades, then the creations, then the study mark.
    Creations come before the course list's mint, as on the listen: the mint
    skips a word the deck already has, so the other order could make a twin.

    ``declined`` words are skipped (each keeps its slot: nothing is promoted
    into it) and written to the ignore list, so they stay off. A declined contrast card is skipped for
    this Save only. ``over_cap`` opts a suggestion past the day's budget.

    The first Save of a lesson is its study mark whatever ``studied`` says; a
    later one records another listen only when ``studied`` is true. The mark
    mints the lesson's own card list. Media work runs after the response.
    """
    db, lesson, words, plan = await _read_plan(request, content_id)
    window = _Window.read()
    cards = _lesson_cards(db, lesson, plan, content_id)
    status, refused = _refusals(db, cards, body, window)
    if status:
        raise HTTPException(status_code=status, detail={"message": "Some grades cannot be applied", "rows": refused})
    edits, glosses = await _plan_sentence_edits(request, db, lesson, content_id, body.sentence_edits)

    applied = 0
    if body.card_grades:
        fsrs_params, _ = resolve_fsrs_params(db)
        learn_steps, _ = resolve_learning_steps(db)
        relearn_steps, _ = resolve_relearning_steps(db)
        col_crt = resolve_col_crt(db)
        balancer = build_live_load_balancer(db, now=window.now, col_crt=col_crt)
        last_ms = 0
        for grade in body.card_grades:
            dir_enum = Direction(grade.direction)
            now, last_ms = _apply_grade_now(
                db,
                grade.item_id,
                dir_enum,
                grade.rating,
                fsrs_params=fsrs_params,
                col_crt=col_crt,
                balancer=balancer,
                last_grade_ms=last_ms,
                learn_steps=learn_steps,
                relearn_steps=relearn_steps,
            )
            applied += 1
        # A batch is one grade event: the cutoff advances once, to the last grade.
        advance_learning_cutoff(db, now)

    kinds = ("word", "contrast", "drill")
    declined = {kind: {d.key for d in body.declined if d.kind == kind} for kind in kinds}
    over_cap = {kind: {d.key for d in body.over_cap if d.kind == kind} for kind in kinds}
    # Read before anything is minted: the creations above it would otherwise shrink its budget.
    drills = _drill_offers(db, lesson, plan)
    made = _create_ranked_words(
        db, lesson, words, plan.ranked, plan.live_creates, opted_in=over_cap["word"], skipped=declined["word"]
    )
    contrast = _add_contrast_cards(
        db, lesson.language_code, plan.offered, skipped=declined["contrast"], over_cap=over_cap["contrast"]
    )
    made.clozes += contrast

    sentence_mining.write_marks(db, edits)
    # A drill card turned off is marked not wanted, so no later mint makes it (as a list sentence card's is).
    for key in declined["drill"]:
        db.add_sentence_card_mark(key)
    wanted = {
        card.unit.disambig_key
        for card, live, _ in drills
        if card.unit.disambig_key not in declined["drill"] and (live or card.unit.disambig_key in over_cap["drill"])
    }
    # A card turned off on an earlier Save and turned back on now: its mark goes, so the mint makes it (5i1p.17).
    for card, _, off in drills:
        if off and card.unit.disambig_key in wanted:
            db.remove_sentence_card_mark(card.unit.disambig_key)
    left = frozenset(card.unit.disambig_key for card, _, _ in drills) - wanted
    # Every Save is a study pass (owner, 2026-12-06, tunatale-h0q3.72): the
    # first marks the lesson studied, one on a later day counts it again; more
    # Saves the same day count no more (owner, 2026-12-10, tunatale-u3th).
    course, voiced, affix, counted = _record_study_pass(db, request.state.content_store, lesson, content_id, skip=left)
    made.vocab += [(cid, card.unit, card.unit.lemma) for cid, card in course if card.unit.card_type == "vocab"]
    mined, mined_voiced = _apply_sentence_rows(db, lesson, content_id, edits, glosses)
    if mined.made:
        voiced = mined_voiced

    for lemma in declined["word"]:
        db.add_ignored_lemma(lesson.language_code, lemma)

    # The repairs every listen made to the lesson's existing cards, which the Save
    # took over when /listen retired (owner, 2026-12-06, tunatale-5i1p.16): an empty
    # cloze sentence translation (marked dirty, so the next sync pushes it), missing
    # cloze sentence audio, and a retry of a gloss an earlier creation left empty.
    for guid, translation in plan.sentence_backfills:
        db.set_sentence_translation_dirty(guid, translation)

    _schedule_listen_media(
        background_tasks,
        request,
        db,
        lesson,
        vocab=made.vocab,
        clozes=[*plan.cloze_audio, *made.clozes],
        reglosses=[*plan.reglosses, *made.reglosses],
        course=voiced,
        affix=affix,
    )
    return {
        "status": "ok",
        "applied": applied,
        "created": made.created + len(contrast) + len(course) + (affix is not None) + len(mined.made),
        "listen_count": db.count_listens(content_id),
        "study_counted": counted,
        "not_made": mined.not_made,
    }


async def _plan_sentence_edits(request: Request, db, lesson, content_id: str, sentence_edits) -> tuple:
    """Validate *sentence_edits* and fetch their glosses; nothing is written (design § 4).

    Grade's Save and Read's POST both start here, so a refusal reads the same on either screen.
    """
    try:
        edits = sentence_mining.plan_line_edits(db, lesson, content_id, [e.model_dump() for e in sentence_edits])
    except sentence_mining.NeedsConfirm as exc:
        raise HTTPException(status_code=exc.status, detail={"message": str(exc), "needs_confirm": exc.keys}) from exc
    except sentence_mining.MiningError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    glosses = await _blank_glosses(request, lesson.language_code, edits.needs_gloss)
    try:
        sentence_mining.check_glossed(edits, glosses)
    except sentence_mining.MiningError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return edits, glosses


def _apply_sentence_rows(db, lesson, content_id: str, edits, glosses) -> tuple:
    """Add and remove the rows of planned *edits*; returns the result and the rows whose takes to attach.

    The takes, when the edit added a row: the list's own, and each mined row's from its line and
    cue (a line no list names has no other source, h0q3.68). Empty when nothing was added.
    """
    mined = sentence_mining.apply_rows(
        db, lesson.language_code, lesson, edits, glosses, studied=db.has_listen(content_id)
    )
    if not mined.made:
        return mined, []
    story = lesson.generation_metadata["story"]
    listed = lesson_card_rows(db, story)
    return mined, listed + mined.voice


@router.get("/content/{content_id}/sentence-lines", status_code=200, response_model=SentenceLinesResponse)
async def get_sentence_lines(content_id: str, request: Request) -> dict:
    """The lesson's lines as Read's Cloze… edits them: Grade's ``suggestions.sentences``, same read model."""
    lesson = request.state.content_store.get_readable_content(content_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    return {"lines": [_line_dict(line) for line in sentence_lines(request.state.srs_db, lesson, content_id)]}


@router.post("/content/{content_id}/sentence-lines", status_code=200, response_model=SentenceLinesSaveResponse)
async def save_sentence_lines(
    content_id: str, body: SentenceLinesRequest, request: Request, background_tasks: BackgroundTasks
) -> dict:
    """Read's Cloze… Save: Grade's sentence sequence without the study pass (oracle R1).

    Validate → glosses → not-wanted marks → rows → the rows' takes. It never marks the lesson
    studied: a list card turned on before study still mints at study, as from Grade.
    """
    db = request.state.srs_db
    lesson = request.state.content_store.get_readable_content(content_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    edits, glosses = await _plan_sentence_edits(request, db, lesson, content_id, body.edits)
    sentence_mining.write_marks(db, edits)
    mined, voiced = _apply_sentence_rows(db, lesson, content_id, edits, glosses)
    _schedule_listen_media(background_tasks, request, db, lesson, vocab=[], clozes=[], reglosses=[], course=voiced)
    return {"status": "ok", "created": len(mined.made), "not_made": mined.not_made}


async def _blank_glosses(request: Request, language_code: str, needs) -> dict:
    """A gloss for each new blank: the line's own, else the model's; a blank with neither is left out.

    Fetched before anything is written (design § 4), so a failing model call writes nothing.
    """
    glosses: dict = {}
    llm = app_state.llm(request)
    for need in needs:
        gloss = need.own_gloss
        if not gloss and llm is not None:
            gloss = await generate_word_gloss(
                llm, surface=need.word, lemma=need.word, source_lang=language_code, sentence=need.sentence
            )
        if gloss:
            glosses[(need.line_key, need.span)] = gloss
    return glosses
