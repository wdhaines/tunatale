"""Shared Pydantic request models for API endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.exercises.types import ExerciseKind
from app.timing_log import TAP_ID

# ── SRS models ──────────────────────────────────────────────────────────────


class ImportListensRequest(BaseModel):
    lesson_ids: list[str]


class AffixCardPreview(BaseModel):
    """One card a listen would add for its affix drill.

    A contrast card (one root, one form of an affix pair left to say) or, for a
    pattern taught as sentences, a focus card (one whole sentence to say).
    """

    form: str  # what the card asks for, a form or a sentence; also how the listen request names the row
    english: str  # what the card asks for, in English
    root: str
    model: list[str]  # the root's other forms, shown beside the blank; empty for a focus card
    # False past the shared introduction budget, exactly as on a candidate row.
    will_create: bool


class DrillRequest(BaseModel):
    rating: str | None = None
    signal: str | None = None
    time_ms: int = 0


class TranslateRequest(BaseModel):
    text: str
    language_code: str


class CreateItemRequest(BaseModel):
    text: str
    language_code: str
    word_count: int
    translation: str = ""
    source_sentence: str = ""
    source_lesson_id: str | None = None
    source_line_index: int | None = None


class UpdateItemRequest(BaseModel):
    text: str
    translation: str


class BulkDeleteRequest(BaseModel):
    ids: list[int]


class SuspendRequest(BaseModel):
    suspended: bool
    direction: str | None = None


class SetStateRequest(BaseModel):
    state: str  # "new" | "learning" | "known" | "ignored"


class IgnoreLemmaRequest(BaseModel):
    lemma: str
    language_code: str


# ── Generation models ────────────────────────────────────────────────────────


class GenerateStoryRequest(BaseModel):
    curriculum_id: str
    day: int = 1
    strategy: Literal["WIDER", "DEEPER", "REVIEW"] = "WIDER"
    # None = inherit the curriculum's setting; a value overrides it.
    review_pressure: Literal["NATURAL", "BALANCED", "INSISTENT"] | None = None


class ImportLessonRequest(BaseModel):
    """Self-describing Story-JSON file (docs/lesson-authoring.md).

    Provide exactly one of ``story`` (pre-parsed dict) or ``raw`` (pasted text
    containing prose + fenced JSON, cleaned via ``parse_json_object``).
    """

    curriculum_id: str
    day: int
    story: dict | None = None
    raw: str | None = None
    #: The lesson this import corrects (an edit of its source). Only then does the new lesson keep
    #: that lesson's sentence-line keys and move the blanks mined on its corrected lines. A new
    #: story for the day (the manual-story paste) sends none, like regenerate (PR #449 review G1).
    replaces: str | None = None

    @model_validator(mode="after")
    def _exactly_one_story_or_raw(self):
        if (self.story is None) == (self.raw is None):
            msg = "Exactly one of 'story' or 'raw' must be provided"
            raise ValueError(msg)
        return self


# ── Audio models ────────────────────────────────────────────────────────────


class RenderAudioRequest(BaseModel):
    lesson_id: str


class SectionSelection(BaseModel):
    """Which sections a tools-menu re-render names (tunatale-9paa).

    ``section_types`` omitted or null means the whole lesson; a list names
    ``SectionType`` values. An empty list, an unknown value, or a section the
    lesson lacks is refused with 422 before any work.
    """

    section_types: list[str] | None = None


class LessonSectionSelection(SectionSelection):
    """Body of POST /api/audio/render-estimate and POST /api/audio/rerender."""

    lesson_id: str


class RenderEstimateResponse(BaseModel):
    """What a re-render would cost before the click (``render_cost.estimate_render``).

    ``billable_chars`` is Azure's billed unit, against ``monthly_allowance`` on
    the F0 tier; cached clips cost nothing. The lesson title's one clip is not
    counted.
    """

    billable_chars: int
    new_clips: int
    cached_clips: int
    gemini_usd: float
    monthly_allowance: int


# ── Curriculum models ────────────────────────────────────────────────────────


class ImportPlanRequest(BaseModel):
    """Self-describing plan file for curriculum authoring.

    ``days`` stays a free list — its schema is validated by
    ``plan_io.validate_plan_days`` so errors carry field paths.
    """

    id: str | None = None
    topic: str
    language_code: str
    cefr_level: str
    days: list


class StartPlanRequest(BaseModel):
    topic: str
    cefr_level: str = "A2"


class PlanTurnRequest(BaseModel):
    message: str
    # Mirrors the frontend clamp (clampBatchSize, 1..14) — 0 days is meaningless
    # and large values ask the LLM for more days than the token budget can hold.
    batch_size: int = Field(5, ge=1, le=14)
    pasted_response: str | None = None


class PlanFeedbackRequest(BaseModel):
    day: int
    note: str


class GenerationModeRequest(BaseModel):
    mode: Literal["auto", "manual"]


class ReviewPressureRequest(BaseModel):
    pressure: Literal["NATURAL", "BALANCED", "INSISTENT"]


class SetReviewPressureResponse(BaseModel):
    pressure: str


class InflectionClozeRequest(BaseModel):
    surface: str
    lemma: str
    feature: str
    sentence: str
    language_code: str
    # Optional lesson context: resolves the word gloss + sentence translation
    # from the lesson's generation_metadata (as a Grade Save does). Omitted by older
    # callers, in which case the cloze carries only its grammar hint.
    lesson_id: str = ""
    translation: str = ""


class PipelineRetryRequest(BaseModel):
    day: int


class PipelineRegenerateRequest(BaseModel):
    day: int
    strategy: Literal["WIDER", "DEEPER", "REVIEW"] = "WIDER"


class CreateBaseCardRequest(BaseModel):
    surface: str
    lemma: str
    sentence: str
    language_code: str
    translation: str = ""
    # The lesson or review session the sentence was read in: where a cloze's
    # sentence translation is looked up (tunatale-0ycs). Optional, so a caller
    # without one still creates the card, with an empty translation.
    lesson_id: str | None = None
    # Start learning it in the same request: a first Good on the direction the
    # card has, so no page can load the card between its creation and its grade
    # (tunatale-v7c4.3). A card already started is left alone.
    start: bool = False


class CreateSenseCardRequest(BaseModel):
    """Body of POST /api/srs/items/sense: a second card for a spelling's other meaning.

    ``item_id`` is the card the word resolved to, and ``translation`` the
    lesson's gloss that disagrees with it — the meaning the new card is for.
    ``surface`` and ``sentence`` are where it was met.
    """

    item_id: int
    surface: str
    sentence: str
    language_code: str
    translation: str


# ── Auth models ─────────────────────────────────────────────────────────────


class LoginRequest(BaseModel):
    """Request body for POST /api/auth/login."""

    email: str
    password: str


class LoginResponse(BaseModel):
    """Response of POST /api/auth/login.

    Deliberately does NOT carry the session token — it lives in ``Set-Cookie``
    only.  ``response_model_exclude_unset`` is not needed: every field is
    always set.
    """

    email: str


class InviteRedeemRequest(BaseModel):
    """Body of POST /api/auth/invite/redeem.

    ``email`` carries its own bounds rather than ``EmailStr`` (whose package is
    not installed); ``password`` is capped because the endpoint is
    unauthenticated and argon2 is slow — an unbounded password is a CPU-burn
    primitive.
    """

    token: str
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")
    password: str = Field(min_length=8, max_length=1024)


class InviteRedeemResponse(BaseModel):
    """Response of POST /api/auth/invite/redeem.

    The email and nothing else: redeeming creates the identity but sets no
    cookie, so the person signs in through ``/api/auth/login`` afterwards.
    """

    email: str


class MeResponse(BaseModel):
    """Response of GET /api/auth/me.

    Mirrors ``User`` without ``password_hash`` — that is a credential the
    store round-trips, not something to publish.
    """

    email: str


class AuthStatusResponse(BaseModel):
    """Response of GET /api/auth/status.

    One boolean, and it must stay one boolean.  The endpoint is unauthenticated
    by necessity — the SPA asks it before it has a session — so anything added
    here is published to anyone who can reach the port.  "Does this deployment
    require a login?" is safe; "how many users exist" or "has anyone been
    bootstrapped" is reconnaissance.  Pinned by
    ``test_status_leaks_nothing_beyond_the_flag``.
    """

    auth_enabled: bool


class LogoutResponse(BaseModel):
    """Response of POST /api/auth/logout.

    200 with a small model rather than 204: the repo is known-green on the
    200-plus-model path, and the locked test accepts either.
    """

    status: str


# ── Response models (BP ledger drain, bp-ledger-burndown-2026-07 stage 3) ────
# Each mirrors a handler that returns a single fixed key-set — no conditional
# keys, no delegation to a helper whose shape must be traced.


class HealthResponse(BaseModel):
    """Response of GET /api/health.

    ``checks`` maps a fixed dependency name to ``"ok"``/``"fail"``. Status only —
    the route is unauthenticated, so no paths, versions, counts or language names
    go in here. See ``app/api/health.py`` for why the names are aggregated.
    """

    status: str
    checks: dict[str, str]


class BackgroundJobFinished(BaseModel):
    """The most recent background job to finish."""

    kind: str
    ok: bool
    elapsed_s: float
    finished_ago_s: float


class BackgroundWorkResponse(BaseModel):
    """Response of GET /api/admin/background-work (tunatale-rwkz.6).

    Counts are keyed by job kind and cover this process's lifetime.
    """

    idle: bool
    inflight: dict[str, int]
    completed: dict[str, int]
    failed: dict[str, int]
    last_finished: BackgroundJobFinished | None


class ProductionRequestResponse(BaseModel):
    """POST /api/srs/items/{id}/request-production (tunatale-dvdm.4).

    ``requested`` on the first tap, ``already_requested`` on a repeat. The card
    itself is minted by the next sync."""

    status: Literal["requested", "already_requested"]


class StatusResponse(BaseModel):
    """Response of endpoints that return only a fixed ``status`` string:
    DELETE /api/srs/items/{id}, POST /api/srs/ignored-lemmas,
    DELETE /api/srs/ignored-lemmas."""

    status: str


class ClozeSentenceVerdict(BaseModel):
    """One cloze sentence and the blind judge's verdict on it (tunatale-keb0).

    ``status`` is ``"determined"`` (nothing else fits the blank),
    ``"underdetermined"`` (``competitors`` also fit), or ``"unknown"`` (the
    model said nothing usable — which is not the same as "the sentence is
    fine"). A cloze can legitimately be underdetermined: the words this feature
    exists for are the ones no short sentence fully constrains, so the
    competitor list, not the bare status, is what a reader judges by.

    ``translation`` is the English for THIS sentence. It travels with the
    sentence because the two are stored together and shown together on the card
    back; a sentence carrying its predecessor's translation is the defect that
    made the first version of this feature unsafe to confirm.
    """

    sentence: str
    translation: str
    status: str
    competitors: list[str]


class ProposeClozeResponse(BaseModel):
    """Response of POST /api/srs/items/{item_id}/cloze/propose.

    ⚠️ This endpoint WRITES NOTHING. It is one half of a confirm-before-write
    pair: the caller shows ``current`` beside ``candidate`` and the human picks,
    then ``PUT .../cloze/sentence`` stores the choice. The earlier one-shot
    version wrote immediately and marked the row dirty, so a sync firing before
    the learner could react had already rewritten the Anki note in place.

    ``candidate`` is null when the generator produced nothing usable — a real
    outcome on a rate-limited free tier, and one the caller must report rather
    than render as an empty suggestion.

    ``recommended`` is the machine's opinion only: true when the candidate has a
    better verdict, or the same verdict with fewer competitors. It labels a
    default; it does not gate the write. That is the point of the split.
    """

    current: ClozeSentenceVerdict
    candidate: ClozeSentenceVerdict | None
    recommended: bool


class SetClozeSentenceRequest(BaseModel):
    """Body of PUT /api/srs/items/{item_id}/cloze/sentence.

    Either form is accepted: a sentence already carrying ``{{c1::...}}`` (what
    ``propose`` returns) or a plain one (what a human types into the edit box).
    ``make_cloze_text`` is idempotent, so the server wraps the second and passes
    the first through. A sentence the word does not occur in is a 422 — it would
    blank nothing, and Anki calls such a note an empty card.
    """

    sentence: str


class SetClozeSentenceResponse(BaseModel):
    """Response of PUT /api/srs/items/{item_id}/cloze/sentence.

    ``sentence`` is what was actually stored (cloze-marked), which is not
    necessarily what was sent. ``translation`` is the English the server
    generated for it — empty when no LLM is configured or the call failed, which
    is honest where keeping the previous sentence's translation was not.
    """

    sentence: str
    translation: str


class DeleteCurriculumResponse(BaseModel):
    """Response of DELETE /api/curriculum/{curriculum_id}."""

    deleted: str


class DeleteDayResponse(BaseModel):
    """Response of DELETE /api/curriculum/{curriculum_id}/days/{day}."""

    deleted_day: int
    days: int


class PlanResetResponse(BaseModel):
    """Response of POST /api/curriculum/{curriculum_id}/plan/reset."""

    reply_count_cleared: int


class SetGenerationModeResponse(BaseModel):
    """Response of POST /api/curriculum/{curriculum_id}/generation-mode."""

    mode: str


class PlanTurnPromptResponse(BaseModel):
    """Response of POST /api/curriculum/{curriculum_id}/plan/turn/prompt."""

    system_prompt: str
    user_prompt: str


class GetLessonAudioResponse(BaseModel):
    """Response of GET /api/audio/lesson/{lesson_id}."""

    audio_id: str
    lesson_id: str
    sections: list
    cues: list | None = None
    # Studies to discount before rotating the Take a Role default (render_service.role_rotation_offset).
    role_rotation_offset: int = 0


class ImportCurriculumPlanResponse(BaseModel):
    """Response of POST /api/curriculum/import."""

    id: str
    topic: str
    language_code: str
    days: int


class StartPlanResponse(BaseModel):
    """Response of POST /api/curriculum/plan."""

    id: str
    topic: str
    language_code: str
    cefr_level: str
    days: int


class PlanTurnResponse(BaseModel):
    """Response of POST /api/curriculum/{curriculum_id}/plan/turn."""

    reply: str
    proposed: dict | None = None


class PlanCommitResponse(BaseModel):
    """Response of POST /api/curriculum/{curriculum_id}/plan/commit."""

    id: str
    days: int


class PlanFeedbackResponse(BaseModel):
    """Response of POST /api/curriculum/{curriculum_id}/plan/feedback."""

    feedback: list


class GenerateStoryResponse(BaseModel):
    """Response of POST /api/story/generate."""

    id: str
    title: str
    sections: list


class CreateReviewSessionRequest(BaseModel):
    """Body of POST /api/story/review-session — deliberately empty.

    ⚠️ ``extra="forbid"`` is the interface carrying the decision. A review
    session is drawn from the WHOLE language deck, so there is no curriculum to
    name and no day to pick; silently ignoring a ``curriculum_id`` would let a
    caller believe it had scoped the session to one plan. Rejecting it says so.
    """

    model_config = ConfigDict(extra="forbid")


class ImportReviewSessionRequest(BaseModel):
    """A dialogue written elsewhere, pasted back onto an existing session.

    Deliberately carries NO identifiers: the session id is in the path, and the
    date and the review request come from the stored row. A body field for any
    of them would be a way to make a paste silently become a different session,
    which is the thing this route exists to avoid — see ``ImportLessonRequest``,
    whose ``curriculum_id``/``day`` exist because a lesson genuinely is addressed
    that way.
    """

    story: dict | None = None
    raw: str | None = None

    @model_validator(mode="after")
    def _exactly_one_story_or_raw(self):
        if (self.story is None) == (self.raw is None):
            msg = "Exactly one of 'story' or 'raw' must be provided"
            raise ValueError(msg)
        return self


class CreateReviewSessionResponse(BaseModel):
    """Response of POST /api/story/review-session.

    Dated, not numbered — a session has no position in a sequence to report.
    """

    id: str
    session_date: str
    title: str
    review_requested: list[str]
    review_used: list[str]
    gloss_entry_count: int | None = None
    warnings: list[str]


class ReglossReviewSessionResponse(BaseModel):
    """Response of POST /api/review-sessions/{session_id}/regloss."""

    id: str
    gloss_entry_count: int
    warnings: list[str]


class ReglossLessonResponse(BaseModel):
    """Response of POST /api/story/{lesson_id}/regloss."""

    id: str
    gloss_entry_count: int
    warnings: list[str]


class ReviewSessionSummary(BaseModel):
    """One row of the dated list on the Lessons index.

    ⚠️ ``review_requested``/``review_used`` are OPTIONAL, and the ``None`` is
    load-bearing: it means "never measured" and renders as no readout at all,
    while ``[]`` is a measured zero. Defaulting them to ``[]`` here would put a
    permanent "reused 0 of 0" on any row that predates the meter — a grade where
    an observation belongs.
    """

    id: str
    language_code: str
    session_date: str
    title: str
    review_requested: list[str] | None = None
    review_used: list[str] | None = None


class ListReviewSessionsResponse(BaseModel):
    """Response of GET /api/review-sessions."""

    sessions: list[ReviewSessionSummary]


class GetStoryPromptResponse(BaseModel):
    """Response of GET /api/story/prompt."""

    system_prompt: str
    user_prompt: str


class GetReviewSessionDraftPromptResponse(BaseModel):
    """Response of GET /api/review-sessions/prompt — a prompt for a session that
    does not exist yet (bd tunatale-jmwb).

    ⚠️ ``review_words`` IS PART OF THE CONTRACT, not diagnostic decoration. No row
    exists to remember what was asked for, so the caller carries the list and hands
    it back to ``POST /api/review-sessions/import``. Dropping it would force that
    route to re-select, and a learner who wrote their dialogue overnight would have
    it scored against a set that had since decayed differently — the meter reading
    low for a reason nothing on screen explains.
    """

    system_prompt: str
    user_prompt: str
    review_words: list[str]


class CreateReviewSessionFromPasteRequest(BaseModel):
    """A hand-written dialogue that BECOMES a session, rather than replacing one.

    The sibling of ``ImportReviewSessionRequest``, which carries no identifiers
    because the session id is in the path. Here there is no path id and no stored
    row, so ``review_words`` must travel in the body — it is the pinned request
    ``GET /prompt`` just handed out, and the denominator the session's coverage
    line will be measured against.
    """

    story: dict | None = None
    raw: str | None = None
    review_words: list[str]

    @model_validator(mode="after")
    def _exactly_one_story_or_raw(self):
        if (self.story is None) == (self.raw is None):
            msg = "Exactly one of 'story' or 'raw' must be provided"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _review_words_not_empty(self):
        # Refused at the door rather than stored: a session with no request cannot
        # report coverage, and its own /prompt route would then 409 forever.
        if not self.review_words:
            msg = "'review_words' must not be empty"
            raise ValueError(msg)
        return self


class StorySection(BaseModel):
    """One element of ImportStoryResponse.sections / GenerateStoryResponse.sections."""

    type: str
    phrase_count: int


class ImportStoryResponse(BaseModel):
    """Response of POST /api/story/import."""

    id: str
    title: str
    sections: list[StorySection]


class LanguageItem(BaseModel):
    """One element of LanguagesResponse.languages."""

    code: str
    name: str


class LanguagesResponse(BaseModel):
    """Response of GET /api/languages."""

    languages: list[LanguageItem]
    active: str
    sync_available: bool


class LlmLastError(BaseModel):
    """Non-null value of LlmHealthResponse.last_error."""

    status: int
    message: str
    ago_s: float


class LlmHealthResponse(BaseModel):
    """Response of GET /api/llm/health."""

    healthy: bool
    consecutive_failures: int
    last_error: LlmLastError | None
    fallback_allowed: bool
    llm_mode: str


class LlmActivityResponse(BaseModel):
    """Response of GET /api/llm/activity.

    ``events`` is intentionally bare ``list``: ActivityLog.record_llm_call
    splats a caller-supplied ``info`` dict (``{**info, "seq", "kind"}``) whose
    keys vary by call site (success vs. 429 vs. pipeline events carry different
    fields), so there is no constant element key-set to model.
    """

    latest: int
    events: list


# ── Batch 5: SRS status returns and the lesson transcript ───────────────────
#
# Every model below was derived by reading its handler's return dict, not the
# underlying dataclass — the two differ (WordToken carries `collocation_is_due`,
# which get_lesson_transcript does not emit). `response_model=` FILTERS, so a
# field the model omits is silently deleted from the live payload; each of these
# is pinned by a key-set test written against the UNFILTERED handler output.


class SrsStatsResponse(BaseModel):
    """Response of GET /api/srs/stats."""

    total: int
    due_today: int


class BulkDeleteResponse(BaseModel):
    """Response of POST /api/srs/items/bulk-delete."""

    deleted: int


class BackfillTranslationsResponse(BaseModel):
    """Response of POST /api/srs/backfill-translations."""

    updated: int
    glosses_found: int


class TranslateResponse(BaseModel):
    """Response of POST /api/srs/translate."""

    translation: str


class TranslateMissingResponse(BaseModel):
    """Response of POST /api/srs/translate-missing.

    Two returns — the "nothing untranslated" early return and the batch loop's
    — but both carry exactly these keys, so there is no conditional key-set.
    Both branches are pinned by their own key-set test.
    """

    translated: int
    skipped: int


class ImportListensResponse(BaseModel):
    """Response of POST /api/srs/listens/import.

    Each list holds lesson ids, partitioned by what the import did with them.
    """

    imported: list[str]
    already_present: list[str]
    unknown: list[str]


class UndoGradeResponse(BaseModel):
    """Response of POST /api/srs/items/{item_id}/direction/{direction}/undo.

    ``restored_state`` is ``SRSState.value``; ``restored_due_at`` is an ISO-8601
    timestamp — both already stringified by the handler.
    """

    status: str
    direction: str
    restored_state: str
    restored_due_at: str


class ListenedLesson(BaseModel):
    """One element of ListensResponse.lessons.

    Shape declared at ``db_listens.py::get_listened_lessons``.
    """

    lesson_id: str
    listen_count: int
    last_listened_at: str


class ListensResponse(BaseModel):
    """Response of GET /api/srs/listens."""

    lessons: list[ListenedLesson]


class TranscriptKeyPhrase(BaseModel):
    """One element of LessonTranscriptResponse.key_phrases."""

    phrase: str
    translation: str


class TranscriptChartLink(BaseModel):
    """Where a reader word opens the verb chart (tunatale-h0q3.47): the chart row, the
    affixes to mark in it, and where the form stands in the chart's own words."""

    row: str
    affixes: list[str]
    label: str


class TranscriptWord(BaseModel):
    """One element of TranscriptDialogueLine.words.

    The 37 fields the handler projects out of ``transcript.WordToken``. Note
    that ``WordToken.collocation_is_due`` is deliberately NOT among them — it is
    computed but never serialized, and adding it here would not surface it (the
    model can only filter, never invent).
    """

    surface: str
    prefix_punct: str
    suffix_punct: str
    lemma: str
    srs_state: str
    srs_item_id: int | None
    translation: str | None
    gloss: str | None
    parts: str | None = None  # the word glossed by its parts (tunatale-h0q3.26)
    chart: TranscriptChartLink | None = None  # where the word opens the verb chart (tunatale-h0q3.47)
    collocation_span_id: int | None
    collocation_start: bool
    collocation_srs_state: str | None
    collocation_lemma: str | None
    collocation_translation: str | None
    collocation_progress: float | None
    card_type: str | None
    active_state: str
    active_direction: str | None
    is_due: bool
    progress: float | None
    inflectable: bool
    inflection_feature: str | None
    known_marked: bool
    recognition_reviewable: bool
    recognition_state: str | None
    recognition_is_due: bool
    production_due: bool
    well_known: bool
    understand_band: str | None
    produce_band: str | None
    understand_stability: float | None
    produce_stability: float | None
    understand_progress: float | None
    produce_progress: float | None
    overdue_ratio: float | None
    due_in_days: int | None
    collocation_understand_band: str | None
    collocation_produce_band: str | None
    # "offer" / "asked" / None: the reader's Make a production card (tunatale-dvdm.4).
    production_request: Literal["offer", "asked"] | None = None


class TranscriptDialogueLine(BaseModel):
    """One element of LessonTranscriptResponse.dialogue_lines."""

    role: str
    # The character saying the line, from the lesson's story (tunatale-h0q3.97);
    # None when the lesson names no one, and the reader falls back to a letter.
    character: str | None = None
    sentence: str
    words: list[TranscriptWord]


class LessonTranscriptResponse(BaseModel):
    """Response of GET /api/srs/lesson/{lesson_id}/transcript."""

    lesson_id: str
    key_phrases: list[TranscriptKeyPhrase]
    dialogue_lines: list[TranscriptDialogueLine]


# ── Batch 6a: the shared SRS item shape ─────────────────────────────────────
#
# Four element models + two envelopes, serving the 8 endpoints that serialize
# through ``srs.py::_item_to_dict`` / ``_direction_to_dict`` (create_item,
# list_items, patch_item, reset_item, restore_known_item, set_item_state,
# suspend_item, untrack_item). Every field below is the serializer's OUTPUT
# type (post ``.isoformat()`` / ``.value``), NOT the source dataclass type —
# ``SrsItemResponse.difficulty`` is a float because it rides the direction, not
# ``SyntacticUnit.difficulty`` (an int 1-5), and ``due_at``/``last_review`` are
# nullable on the item (``flat_src`` is None for single-template notes) though
# they are not on the direction.
#
# ``_direction_to_dict`` OMITS ``left`` when it is None; the field uses
# ``exclude_if=lambda v: v is None`` to omit the key from the payload.
# Same for ``untrack_item``'s short branch, which omits ``item``.


class DirectionStateResponse(BaseModel):
    """One direction of an SRS item; serves the 8 ``_item_to_dict`` endpoints.

    ``left`` is omitted when None (``srs.py::_direction_to_dict``); the field
    uses ``exclude_if=lambda v: v is None`` to omit the key from the payload.
    """

    state: str  # ds.state.value
    due_at: str  # ds.due_at.isoformat()
    stability: float
    difficulty: float
    reps: int
    lapses: int
    last_review: str | None
    last_review_time_ms: int
    anki_card_id: int | None
    left: int | None = Field(default=None, exclude_if=lambda v: v is None)  # omitted when None


class ItemExtra(BaseModel):
    """One element of SrsItemResponse.extras (a BackField → {label, html, tier})."""

    label: str
    html: str
    tier: str


class ItemDirections(BaseModel):
    """SrsItemResponse.directions; production is None for single-template notes."""

    recognition: DirectionStateResponse | None
    production: DirectionStateResponse | None


class ParadigmCell(BaseModel):
    form: str
    english: str
    blank: bool  # the one cell the card asks for


class ItemParadigm(BaseModel):
    """A contrast card's grid: one root across an affix pattern, one cell left to say.

    Built when the card is served (``app.srs.contrast_card.paradigm``), not
    stored: the card's own sentence is its lesson line, or the bare form.
    """

    root: str
    english: str
    cells: list[ParadigmCell]


class FocusRun(BaseModel):
    text: str
    bold: bool


class ItemFocus(BaseModel):
    """A focus card's two sides as runs of plain and bold text (tunatale-ve4p.9).

    Built when the card is served (``app.srs.focus_card.focus``), not stored.
    ``prompt`` is the English with the focus in bold, the front; ``answer`` is
    the sentence with the verb and the focus in bold, the back.
    """

    prompt: list[FocusRun]
    answer: list[FocusRun]


class DrillPart(BaseModel):
    """A piece of an exercise step's answer (tunatale-h0q3.45): a blank (``hidden``) or the text around it."""

    text: str
    hidden: bool


class ItemDrill(BaseModel):
    """A drill card's step view (tunatale-5i1p.4): the step its review count asks for.

    Built per request from the card's ``reps`` (``step = reps mod of``), so a
    card graded Again comes back on its next step. The front is ``before_cue``
    and ``before`` (the worked pair, or the sentence before; either may be
    absent), then ``cue``; the back is ``answer``, and ``english`` where the
    lesson gives one ("" otherwise). ``step`` counts from 1, as the page says
    it: "step 2 of 16". The Review card draws the step from ``sentence_note``
    (h0q3.81); the Grade page's "Say it" list reads this.

    An exercise card (tunatale-h0q3.45) adds what its front and back draw: a ``choice``
    step's ``choices`` and its answer split into ``parts`` (the blanks ``hidden``);
    ``cue`` is "" for a fill-in, whose sentence would say the answer. ``also`` is a
    second answer the book accepts, ``who`` who speaks to whom, ``where`` the book's
    place for the step, ``picture_url`` the exercise's picture. A drill carries them
    empty.
    """

    kind: ExerciseKind
    step: int
    of: int
    cue: str
    answer: str
    english: str
    before: str | None
    before_cue: str | None
    #: The prompt's English (tunatale-h0q3.79), revealed with the answer's: ``before``'s and
    #: ``before_cue``'s (None where the part is), and the cue's gloss ("" where none is authored).
    before_english: str | None
    before_cue_english: str | None
    cue_english: str
    parts: list[DrillPart]
    choices: list[str]
    also: str
    who: str
    where: str
    picture_url: str | None


class SrsItemResponse(BaseModel):
    """Response of create_item, patch_item, reset_item, restore_known_item,
    set_item_state, and suspend_item; the element of list_items and untrack_item.

    Exactly 32 keys, one per ``_item_to_dict`` output key.
    """

    id: int
    text: str
    translation: str
    word_count: int
    # ── the 8 **flat keys — from flat_src, which is None-able, so due_at and
    #    last_review are nullable here even though they are not on the direction
    state: str
    due_at: str | None
    stability: float
    difficulty: float
    reps: int
    lapses: int
    last_review: str | None
    # Whether ``due_at`` names a day (a day-level (re)learning step, Anki's queue 3), read by
    # its UTC date as a review's is, not as an instant (Layer 109, PR #570 review F3).
    due_day_level: bool
    # ── the rest
    language_code: str
    guid: str | None
    anki_note_id: int | None
    directions: ItemDirections
    card_type: str
    source_sentence: str
    source_sentence_translation: str
    image_url: str | None
    audio_url: str | None
    # Whether 'Sounds wrong?' can draw a different take (tunatale-mtmt): a Forvo
    # clip, or a Gemini take. An Azure re-draw returns the identical take.
    audio_redraws: bool
    grammar: str
    # Set on a contrast card only; the review screen draws it above the sentence.
    paradigm: ItemParadigm | None = None
    # Set on a focus card only; the review screen draws the prompt on the front.
    focus: ItemFocus | None = None
    lesson_line: bool = False  # a lesson line's card (h0q3.42): its text is the lesson's, so not editable
    # Set on a drill card only (5i1p.4): the step its review count asks for.
    drill: ItemDrill | None = None
    note: str
    article: str
    extras: list[ItemExtra]
    pos: str
    # The sentence the card was made from, only where another card shares its
    # spelling: what the recognition front shows beside the word (tunatale-p7ak).
    context_sentence: str


class ListItemsResponse(BaseModel):
    """Response of GET /api/srs/items."""

    items: list[SrsItemResponse]
    total: int


class UntrackItemResponse(BaseModel):
    """Response of POST /api/srs/items/{item_id}/untrack.

    Two branches — ``{"action": "deleted"}`` and ``{"action": "suspended",
    "item": ...}``. ``item`` is optional and left unset on the deleted branch;
    the field uses ``exclude_if=lambda v: v is None`` to omit the key.
    """

    action: str
    item: SrsItemResponse | None = Field(default=None, exclude_if=lambda v: v is None)


# ── Batch 6b: the due/new envelopes ─────────────────────────────────────────
#
# get_due_collocations / get_new_collocations serialize through the same
# ``srs.py::_item_to_dict`` / ``_direction_to_dict`` as 6a, so their element
# model is SrsItemResponse unchanged — only the envelopes are new. The nested
# DirectionStateResponse omits ``left`` when None via its field's ``exclude_if``.


class DueCollocationsResponse(BaseModel):
    """Response of GET /api/srs/due."""

    due: list[SrsItemResponse]


class NewCollocationsResponse(BaseModel):
    """Response of GET /api/srs/new."""

    new: list[SrsItemResponse]


# ── Batch 6c: the two queue routes ───────────────────────────────────────────
#
# ``get_review_queue`` serializes through ``srs.py::_queue_item_to_dict``, which
# is ``_item_to_dict``'s output plus ``direction`` and ``word_audio_url``, so the
# item model is composed from SrsItemResponse.
#
# The nested DirectionStateResponse omits ``left`` when None via its field's
# ``exclude_if``; no route-level flag is needed. Pinned by the nested-direction
# key-set assertions in ``test_api_srs.py::TestReviewQueueResponseShape``.


class SentenceNote(BaseModel):
    """The "TT Sentence" note a sentence, drill or exercise card is (tunatale-h0q3.81).

    ``fields`` by notetype field name, built by the same assembly sync writes the
    note with (``app.srs.note_assembly``); ``ord`` is the card's (its cloze number
    - 1). The Review card renders them through the notetype's own template, so it
    draws what Anki draws. Media are bare file names, as in the note.
    """

    fields: dict[str, str]
    ord: int


class QueueItemResponse(SrsItemResponse):
    """One served card: the 28 ``_item_to_dict`` keys + the 3 queue-only keys.

    The 7 flat per-direction keys inherited from SrsItemResponse are overwritten
    by ``_queue_item_to_dict`` with the *queued* direction's values, so their
    types are unchanged — only their provenance is.
    """

    direction: str  # Direction.value of the card actually being served
    word_audio_url: str | None  # cloze only; None for vocab (whose word audio is audio_url)
    audio_source: str | None  # where a word card's audio_url came from: 'forvo' or 'tts' (n4hj)
    sentence_note: SentenceNote | None  # sentence, drill and exercise cards only (h0q3.81)


class AudioReportCreatedResponse(BaseModel):
    """Response of POST /api/srs/items/{id}/audio-reports (tunatale-n4hj)."""

    id: int


class AudioCandidateResponse(BaseModel):
    """A new take drawn for a report, on no card until kept."""

    candidate_url: str
    candidate_source: str  # 'tts' (the app's voice) or 'forvo' (another speaker)


class AudioVerdictResponse(BaseModel):
    """The card's word audio after the learner's verdict."""

    audio_url: str | None
    audio_source: str | None


class ReviewQueueResponse(BaseModel):
    """Response of GET /api/srs/review-queue."""

    queue: list[QueueItemResponse]


# ── Batch 6d: the image-item response ────────────────────────────────────────
#
# The 5-key static literal returned bare by PUT /items/{id}/image, PUT
# /items/{id}/image/upload, and DELETE /items/{id}/image (``srs_images.py::
# _item_response``). No conditional keys — ``image_url`` is always emitted
# (null when the card has no image), so a plain ``response_model=`` suffices.


class ImageSharedWith(BaseModel):
    """Another card that already shows the picture just stored."""

    id: int
    text: str


class PictureBandLine(BaseModel):
    """A line that can go under a card's picture, its word blanked as ``___``."""

    line: str
    english: str


class PictureBandLines(BaseModel):
    """Response of POST /items/{id}/image/band/adapt."""

    suggestions: list[PictureBandLine]


class PictureBandResponse(PictureBandLines):
    """Response of GET /items/{id}/image/band (tunatale-fau0.7)."""

    #: The line under the picture now; null when it has none.
    line: str | None
    #: Whether the card has a dictionary example the model could shorten or reword.
    adaptable: bool


class PictureBandPreview(BaseModel):
    """The picture as the card front would show it, or what stops the line; one of the two is null."""

    svg: str | None
    problem: str | None


class ImageItemResponse(BaseModel):
    """Response of the three SRS image endpoints."""

    id: int
    text: str
    translation: str
    card_type: str
    image_url: str | None
    # The other card already showing this picture, set only when the learner
    # said the two words share one meaning (tunatale-fau0.5); without that
    # answer such a picture is refused with 409 ``picture_shown``. Always None
    # from DELETE.
    shared_with: ImageSharedWith | None
    # Which of the pair lost its production card to that answer, or None (one
    # was already suspended, or nothing was shared).
    production_suspended: ImageSharedWith | None = None


# ── Batch 6f: LLM rate-limit status ─────────────────────────────────────────
#
# GET /api/llm/rate-limit and POST /api/llm/rate-limit/probe both end in
# ``llm.py::_status_payload``, so they share one model. Nested objects are
# whole-or-None (built as full dict literals or left None), so a plain
# ``response_model=`` (no exclude_unset) is safe.


class RateLimitSnapshot(BaseModel):
    """Non-null value of RateLimitStatusResponse.snapshot."""

    age_s: float
    requests_limit: int | None
    requests_remaining: int | None
    requests_reset_in_s: float | None
    tokens_limit: int | None
    tokens_remaining: int | None
    tokens_reset_in_s: float | None


class Last429(BaseModel):
    """Non-null value of RateLimitStatusResponse.last_429."""

    ago_s: float
    retry_in_s: float | None


class RateLimitStatusResponse(BaseModel):
    """Response of GET /api/llm/rate-limit and POST /api/llm/rate-limit/probe."""

    provider: str
    model: str | None
    llm_mode: str
    snapshot: RateLimitSnapshot | None
    last_429: Last429 | None
    tokens_used_day: int | None
    tokens_per_day_limit: int
    tokens_day_reset_in_s: float | None
    requests_used_day: int | None
    requests_per_day_limit: int
    requests_day_reset_in_s: float | None
    # Token split observability (bead 6zzu2 Stage 1): None = unknown (legacy
    # 2-field ledger lines carry no split), never a guessed 0.
    # ⚠️ These are a flat rolling-24h SUM of spend and do NOT drain, so they do
    # not reconcile with the tokens_used_day / requests_used_day figures above,
    # which are continuous leaky-bucket FILL. Hence _24h rather than _day:
    # measured, 100k tokens spread evenly over a day gives tokens_used_day 0
    # beside a split summing to 100,000. Spend answers "which half to attack";
    # fill answers "how close is the cap".
    tokens_prompt_24h: int | None
    tokens_completion_24h: int | None
    tokens_reasoning_24h: int | None
    azure_tts_chars_used_month: int
    azure_tts_chars_per_month_limit: int
    azure_tts_month_reset_in_s: float


# ── Batch 7: curriculum listing/detail/progress/source + pipeline + image
#    candidates (BP ledger drain) ─────────────────────────────────────────
#
# Every field below is a fixed key — none of these handlers ever omit a key
# conditionally, so a plain ``response_model=`` suffices (no exclude_unset).
# Each is pinned by a key-set test written against the UNFILTERED handler
# output, per the drain recipe.


class CurriculumSummary(BaseModel):
    """One element of the response of GET /api/curriculum (``store.list_curricula``)."""

    id: str
    topic: str
    created_at: str


class CurriculumDayWithPosition(BaseModel):
    """One element of GetCurriculumResponse.days / .proposed.days.

    Mirrors ``CurriculumDay`` (``app/models/curriculum.py``) plus ``position``,
    the handler-computed contiguous display ordinal (``Curriculum.day_positions()``)
    — as opposed to ``day``, a stable but possibly-gappy key.
    """

    day: int
    title: str
    focus: str
    collocations: list[str]
    learning_objective: str
    story_guidance: str
    position: int
    # Defaults, because a proposal the planner made before kinds existed is
    # stored without them.
    kind: str = "thematic"
    pattern: str = ""
    # The book lesson this day belongs to (tunatale-cs3p); empty = ungrouped.
    # ``days`` already arrive in display order, so ``order`` is not repeated here.
    group: str = ""
    group_title: str = ""


class ProposedBatch(BaseModel):
    """Non-null value of GetCurriculumResponse.proposed: an uncommitted planner batch."""

    start_day: int
    days: list[CurriculumDayWithPosition]


class EffectiveLevelResponse(BaseModel):
    """The CEFR level in use and its source (``generation.course_level.EffectiveLevel``)."""

    level: str
    source: Literal["override", "course", "plan", "default"]
    label: str


class SetCefrLevelRequest(BaseModel):
    """Body of PUT /api/cefr-level: the learner's level, or null to follow the course again."""

    override: Literal["A1", "A2", "B1", "B2"] | None


class GetCurriculumResponse(BaseModel):
    """Response of GET /api/curriculum/{curriculum_id}."""

    id: str
    topic: str
    language_code: str
    cefr_level: str
    effective_level: EffectiveLevelResponse
    days: list[CurriculumDayWithPosition]
    proposed: ProposedBatch | None
    generation_mode: str
    review_pressure: str


class CurriculumProgressEntry(BaseModel):
    """One element of the response of GET /api/curriculum/{curriculum_id}/progress."""

    day: int
    lesson_id: str
    position: int


class DrillOutline(BaseModel):
    """One drill a story authored, and how many steps it runs.

    ``kind`` is ``substitution`` / ``transformation`` / ``question_answer``.
    Only a substitution has a ``model`` sentence; a transformation has an
    ``instruction``; either may be "".
    """

    kind: str
    model: str
    instruction: str
    steps: int


class CurriculumDayOutline(BaseModel):
    """One element of the response of GET /api/curriculum/{curriculum_id}/outline.

    What the day's latest lesson holds (``app.models.lesson.lesson_outline``):
    ``parts`` from ``key_phrases`` / ``dialogue`` / ``drill``, in lesson order.
    """

    day: int
    parts: list[str]
    drills: list[DrillOutline]


Familiarity = Literal["learning", "well", "by_heart"]


class DialogueSeconds(BaseModel):
    """How long each pass of a dialogue plays; null where the lesson has no such pass."""

    natural: float | None
    enunciated: float | None
    english: float | None


class CurriculumDialogue(BaseModel):
    """One element of the response of GET /api/curriculum/{curriculum_id}/dialogues."""

    day: int
    lesson_id: str
    title: str
    learned: bool
    familiarity: Familiarity
    seconds: DialogueSeconds


class DialogueFamiliarityRequest(BaseModel):
    """Body of PUT /api/curriculum/{curriculum_id}/dialogues/{day}."""

    familiarity: Familiarity


class DialogueFamiliarityResponse(BaseModel):
    """Response of PUT /api/curriculum/{curriculum_id}/dialogues/{day}: the answer as stored."""

    day: int
    familiarity: Familiarity


class CurriculumSourceDay(BaseModel):
    """One element of CurriculumSourceResponse.days.

    The raw ``CurriculumDay`` fields with no ``position`` — unlike
    ``CurriculumDayWithPosition``, ``export_plan`` is the editable plan file,
    not the UI-facing view.
    """

    day: int
    title: str
    focus: str
    collocations: list[str]
    learning_objective: str
    story_guidance: str
    kind: str
    pattern: str
    # Without these the plan editor's export -> import round trip would drop a
    # day's book grouping (tunatale-cs3p).
    group: str = ""
    group_title: str = ""
    order: int | None = None
    # The same, for the practice a day names (tunatale-frl5.4).
    practice: str = ""


class CurriculumSourceResponse(BaseModel):
    """Response of GET /api/curriculum/{curriculum_id}/source (``plan_io.export_plan``)."""

    id: str
    topic: str
    language_code: str
    cefr_level: str
    days: list[CurriculumSourceDay]


class PipelineDayStatus(BaseModel):
    """One element of PipelineStatusResponse.days (``LessonPipeline.status_for``)."""

    day: int
    position: int
    state: str
    lesson_id: str | None
    has_audio: bool
    error: str | None
    retryable: bool | None
    detail: str | None
    # Render progress (tunatale-hbnd). All three are None unless ``state`` is
    # "rendering": a queued day has no plan yet and a finished one has nothing
    # left to wait for. Defaults, not ``| None`` alone, so a caller that builds
    # this model by hand is not forced to state a field it has no reading for.
    clips_done: int | None = None
    clips_total: int | None = None
    eta_seconds: int | None = None


class PipelineStatusResponse(BaseModel):
    """Response of GET /api/curriculum/{curriculum_id}/pipeline."""

    active: bool
    days: list[PipelineDayStatus]


class ImageCandidate(BaseModel):
    """One element of ImageCandidatesResponse.candidates (a Pixabay hit)."""

    preview_url: str
    webformat_url: str
    tags: str
    width: int
    height: int
    likes: int


class ImageCandidatesResponse(BaseModel):
    """Response of GET /api/srs/items/{item_id}/image/candidates."""

    query: str
    status: str
    candidates: list[ImageCandidate]


class LangeekSenseCandidate(BaseModel):
    """One illustrated sense LanGeek offers for a card (tunatale-iiwm.3)."""

    sense_id: int
    pos: str
    definition: str
    photo_url: str


class LangeekCandidatesResponse(BaseModel):
    """Response of GET /api/srs/items/{item_id}/image/langeek.

    ``status`` is langeek.search_langeek's: ok, no_results, api_error, or
    disabled (the source switched off). ``term`` is the word looked up, empty
    when the card's gloss has none.
    """

    term: str
    status: str
    senses: list[LangeekSenseCandidate]


# ── Batch 8: story/audio/card response models (BP ledger drain) ──────────────
#
# get_lesson and get_lesson_by_day serialize through the same
# ``_serializers.serialize_lesson``, so they share ONE model — the brief
# explicitly forbids two near-duplicates. ``day`` is conditionally present
# (only get_lesson passes it); the field uses ``exclude_if=lambda v: v is None``
# to omit the key. render_audio's cues nest ``ref`` whose ``target_index`` is
# omitted on narration cues via its field's ``exclude_if``. create_base_card
# and create_inflection_cloze share the ``_persist_new_card`` tail, which nests
# the batch-6a SrsItemResponse (whose ``left`` field uses ``exclude_if``).


class LessonKeyPhrase(BaseModel):
    """One element of LessonResponse.key_phrases."""

    phrase: str
    translation: str


class LessonPhrase(BaseModel):
    """One element of LessonSection.phrases."""

    text: str
    role: str
    language_code: str
    voice_id: str


class LessonSection(BaseModel):
    """One element of LessonResponse.sections."""

    type: str
    phrases: list[LessonPhrase]


class LessonDrillForm(BaseModel):
    """One form of a drilled root, with its English."""

    form: str
    english: str


class LessonDrillRoot(BaseModel):
    """One root of a lesson's affix drill. ``new`` roots are asked without being modelled first."""

    root: str
    english: str
    new: bool
    forms: list[LessonDrillForm]


class LessonDrillProgress(BaseModel):
    """LessonDrill.progress: how far the learner is with the pattern, beside what the pace gate needs.

    ``pattern_gate.Progress.summary``. A word pattern or a review-only one
    needs drill days alone, so its card targets are 0. ``stuck`` is a pattern
    still short of the gate after five drill days.
    """

    drill_days: int
    drill_days_needed: int
    first_passes: int
    first_passes_needed: int
    reviews: int
    passes: int
    pass_rate_needed: float
    met: bool
    stuck: bool


class LessonDrill(BaseModel):
    """LessonResponse.drill: the pattern a lesson drills and the roots it drills it on.

    ``labels`` name the columns the forms are laid out in, one per form of a
    root and in the same order; empty for a pattern whose language names none.
    ``progress`` is present when the route had the learner's deck to read.
    """

    pattern: str
    title: str
    labels: list[str] = []
    roots: list[LessonDrillRoot]
    progress: LessonDrillProgress | None = Field(default=None, exclude_if=lambda v: v is None)


class LessonResponse(BaseModel):
    """Response of GET /api/story/{lesson_id} and
    GET /api/curriculum/{curriculum_id}/days/{day}/lesson
    (``_serializers.serialize_lesson``). ``day`` is omitted by the by-day
    route (serialized without one); the field uses ``exclude_if=lambda v: v is None``
    to omit the key.
    """

    id: str
    title: str
    language_code: str
    key_phrases: list[LessonKeyPhrase]
    sections: list[LessonSection]
    # What the generating prompt asked the model to reuse, and what the story
    # actually used. Empty is "unmeasurable", not "none landed".
    review_requested: list[str] = []
    review_used: list[str] = []
    gloss_entry_count: int | None = None
    day: int | None = Field(default=None, exclude_if=lambda v: v is None)  # omitted when unset
    # What the lesson's affix drill covers; omitted on a lesson with no drill.
    drill: LessonDrill | None = Field(default=None, exclude_if=lambda v: v is None)


class ReviewSessionResponse(LessonResponse):
    """Response of GET /api/review-sessions/{session_id}.

    A lesson read plus a date, MINUS the ``day`` it has no right to.
    ``serialize_lesson`` leaves that key out for a session; the inherited
    ``day`` field uses ``exclude_if=lambda v: v is None`` to omit the key.
    """

    session_date: str


class ReviewSessionRenderStatusResponse(BaseModel):
    """Response of GET /api/review-sessions/{session_id}/render-status.

    Whether a render is currently in flight for this session — the marker lives
    on the server in memory, not in a table, so nothing here survives a restart
    to lie about it. ``state`` tells a finished render (``idle``) from a failed
    one, whose ``error`` is kept until the session's next render starts.
    """

    rendering: bool
    state: Literal["idle", "rendering", "failed"]
    error: str | None


class DeleteReviewSessionResponse(BaseModel):
    """Response of DELETE /api/review-sessions/{session_id}.

    The id that was deleted and how many of its audio files the caller removed
    from disk — rows here, files by the caller, the same split delete_day uses.
    """

    deleted: str
    files_removed: int


class LessonSourceResponse(BaseModel):
    """Response of GET /api/story/{lesson_id}/source (``lesson_io.export_lesson``).

    ``story`` stays a bare dict on purpose: it is the raw editable Story-JSON
    file — heterogeneous, versioned, and already treated as opaque by both the
    import request model (``ImportLessonRequest.story``) and the frontend
    (``StorySourceResponse.story: Record<string, unknown>``).
    """

    curriculum_id: str
    day: int
    story: dict


class ReviewSessionSourceResponse(BaseModel):
    """Response of GET /api/review-sessions/{session_id}/source (``lesson_io.export_review_session``).

    The session mirror of ``LessonSourceResponse``: a session has no
    ``curriculum_id``/``day`` to export, so it is keyed by the session's own id
    and date — the two things regeneration preserves. ``story`` stays a bare
    dict for the same reason it does there: it is the raw editable Story-JSON
    file, heterogeneous, versioned, and already treated as opaque by
    ``ImportReviewSessionRequest.story`` and the frontend.
    """

    session_id: str
    session_date: str
    story: dict


class RenderCueRef(BaseModel):
    """Non-null value of RenderSectionCue.ref.

    ``target_index`` is omitted on narration cues (built as ``{"kind":
    "narration"}`` in ``cues.py``); the field uses ``exclude_if=lambda v: v is None``
    to omit the key.
    """

    kind: Literal["line", "key_phrase", "narration", "drill"]
    target_index: int | None = Field(default=None, exclude_if=lambda v: v is None)  # omitted when unset


class RenderSectionCue(BaseModel):
    """One element of RenderAudioResponse.cues (a full-manifest ``Cue``)."""

    index: int
    start_ms: int
    end_ms: int
    section_index: int | None
    section_type: str | None
    phrase_index: int
    role: str
    language_code: str
    text: str
    ref: RenderCueRef | None = None


class RenderAudioSection(BaseModel):
    """One element of RenderAudioResponse.sections."""

    audio_id: str
    section_index: int
    section_type: str
    title: str
    # A Take a Role section's character and cue form (tunatale-h0q3.12); None on every other section.
    role: str | None = None
    english_cue: bool | None = None
    # Whether the narrator names each speaker (tunatale-h0q3.92); None on every other section.
    names: bool | None = None


class RenderAudioResponse(BaseModel):
    """Response of POST /api/audio/render (``render_service.render_lesson_audio``)."""

    audio_id: str
    lesson_id: str
    sections: list[RenderAudioSection]
    cues: list[RenderSectionCue]
    # Studies to discount before rotating the Take a Role default (render_service.role_rotation_offset).
    role_rotation_offset: int = 0


class CreateCardResponse(BaseModel):
    """Response of POST /api/srs/items/base and POST /api/srs/inflection-clozes
    (``srs.py::_persist_new_card``); ``item`` is the batch-6a SrsItemResponse."""

    id: int
    was_created: bool
    item: SrsItemResponse


# ── Batch 9: badge / sync surfaces + the conditional-key grade response ──────
# Mechanically simple (single-return static literals) but load-bearing: these
# sit on the review badge and the Anki envelope, so a
# dropped key is a silently wrong number rather than a 500.


class QueueStatsResponse(BaseModel):
    """Response of GET /api/srs/queue-stats — the three badges plus the caps
    and their provenance.

    ``new``/``review`` are already MIN'd against the daily caps by the handler
    (see ``.claude/rules/anki-queue-parity.md`` rule 12); the ``*_source``
    fields report whether each cap came from the Anki cache, config, or the
    hardcoded default.
    """

    new: int
    learning: int
    review: int
    daily_new_cap: int
    cap_source: str
    daily_review_cap: int
    review_cap_source: str
    fsrs_source: str


class RefreshMediaResponse(BaseModel):
    """Response of POST /api/admin/refresh-media (counts from ``import_seed``).

    ``errors`` is fed by ``skipped_guid_collisions`` ALONE — a skipped
    non-vocab note is normal, not a failure, and must not inflate this.
    """

    updated: int
    unchanged: int
    new: int
    errors: int


class UncheckedTakeResponse(BaseModel):
    """One take no check has heard (``app.audio.unchecked_takes``)."""

    text: str
    lesson: str | None
    drawn_at: str


class UncheckedTakesResponse(BaseModel):
    """Response of GET /api/admin/unchecked-takes."""

    waiting: int
    takes: list[UncheckedTakeResponse]


class FailedTakeResponse(BaseModel):
    """A take the checks failed, and whether a new one took its place."""

    text: str
    lesson: str | None
    failures: list[str]
    redrawn: bool


class TakeRecheckResponse(BaseModel):
    """Response of POST /api/admin/unchecked-takes/check (``take_recheck.RecheckReport``)."""

    listed: int
    waiting: int
    passed: int
    gone: int
    unheard: int
    failed: list[FailedTakeResponse]
    max_usd: float
    cards: int
    languages: list[str]
    lessons: list[str]
    lessons_not_rendered: list[str]


class TtsCacheStatsResponse(BaseModel):
    """Response of GET /api/admin/tts-cache.

    ⚠️ No path field, ever: counts are fine on this authenticated route, but
    the cache location itself would leak the filesystem layout — the same
    reason ``app/api/health.py``'s body carries status only.
    """

    present: bool
    file_count: int
    total_bytes: int


class PeerSyncResponse(BaseModel):
    """Response of POST /api/anki/peer-sync (``PeerSyncReport``).

    ⚠️ ``pull_required``/``push_required`` are NOT booleans despite the names —
    they carry AnkiWeb's proto ``SyncCollectionResponse.ChangesRequired`` code
    (``0 NO_CHANGES``, ``1 NORMAL_SYNC``, ``2 FULL_SYNC``, …; see
    ``sync_orchestrator._full_sync_required``), and they are ``None`` on a leg
    that never ran — which is exactly what a dry run produces. Typing them
    ``bool`` made the dry-run path raise ResponseValidationError, i.e. a 500 on
    a working endpoint; caught by ``test_forwards_dry_run`` during this flip.
    ``tt_push_pull_exit`` is likewise ``None`` until the push leg runs.
    """

    auth_success: bool
    pull_required: int | None
    push_required: int | None
    tt_push_pull_exit: int | None
    dry_run: bool
    #: Lesson lines (line keys) the sync held because the collection has no "TT Sentence"
    #: notetype: the Sync button says so, so a mined line is never silently missing in Anki.
    held_sentence_lines: list[str] = []


class PresetChange(BaseModel):
    """Non-null value of ``PresetChangeResponse.change``.

    ``preset_watch.PresetChangeAlert`` minus ``dismissed_at_ms`` — the field the
    GET filters on, so a dismissed record is not a record as far as the UI is
    concerned. ``due_ratio_median_old``/``_new`` are ``None`` when the deck had
    no review rows to measure: that is "not measured", and it must never reach a
    caller as ``0.00`` — which is a real ratio, and a very different claim.
    """

    deck_name: str
    detected_at_ms: int
    desired_retention_old: float
    desired_retention_new: float
    weights_changed: bool
    due_ratio_median_old: float | None
    due_ratio_median_new: float | None


class PresetChangeResponse(BaseModel):
    """Response of GET /api/anki/preset-change and POST /api/anki/preset-change/dismiss.

    One nullable key, shared by both routes, and both are the cases the banner
    cares about: ``null`` is either "nothing was recorded" or "the user
    dismissed it" — indistinguishable on purpose, because the banner does the
    same thing about both.
    """

    change: PresetChange | None


class DrillFeedbackResponse(BaseModel):
    """Response of POST /api/srs/items/{id}/direction/{direction}/feedback.

    ``left`` is CONDITIONAL: ``drill_feedback`` appends it only when the new
    direction has a learning-step counter, so a REVIEW-state result omits the
    key entirely. The field uses ``exclude_if=lambda v: v is None`` to omit the key.
    Both branches are pinned in
    ``test_api_srs_directions.py::test_feedback_response_keys_match_model_both_branches``.
    """

    status: str
    direction: str
    new_due_at: str
    new_state: str
    left: int | None = Field(default=None, exclude_if=lambda v: v is None)


class ClientLogRequest(BaseModel):
    """Body for POST /api/client-log — a batch of already-formatted lines.

    Deliberately opaque strings rather than a typed event schema. The endpoint's
    job is to make browser-side evidence DURABLE, not to understand it; a schema
    here would have to change every time a new thing needs tracing, and the
    whole point is that the next mobile-only bug is one nobody predicted.
    """

    lines: list[str]


#: A SvelteKit route id ("/c/[curriculumId]/l/[lessonId]"): brackets where a path would have its ids.
_SCREEN = r"^/[A-Za-z0-9_/\[\]()=.-]*$"


class TapTiming(BaseModel):
    """One tap and the wait that followed. Route ids, numbers and fixed words only: no field can carry learner text."""

    id: str = Field(pattern=f"^{TAP_ID}$")
    at: int = Field(ge=0, le=4_102_444_800_000, description="When the tap was, in ms since 1970")
    action: Literal["open", "grade"]
    screen: str = Field(pattern=_SCREEN, max_length=120)
    to: str = Field(default="", pattern=f"{_SCREEN}|^$", max_length=120)
    ms: int = Field(ge=0, le=600_000, description="Until the screen had its data, or `end`")
    requests: int = Field(ge=0, le=10_000)
    end: Literal["done", "left", "gave-up"]
    # Both absent from an app opened before they were sent (tunatale-xnv9.22).
    freeze: int | None = Field(
        default=None,
        ge=0,
        le=600_000,
        description="The longest time the page was frozen, in ms; 0 for none over 50, null when the browser cannot say",
    )
    coarse: bool | None = Field(default=None, description="Tapped with a finger, not a mouse")


class TapLogRequest(BaseModel):
    """Body for POST /api/tap-log: the taps since the last send."""

    taps: list[TapTiming] = Field(max_length=50)


class TapLogResponse(BaseModel):
    """Response of POST /api/tap-log."""

    accepted: int


class MediaTraceRequest(BaseModel):
    """Body for POST /api/media-trace: the phone's media-button log as it stands.

    ``source`` is what the learner said was sending the buttons (car, headset,
    voice, phone): nothing in the platform tells them apart (mediaTrace.ts).
    """

    source: str = ""
    lines: list[str]


class MediaTraceResponse(BaseModel):
    """Response of POST /api/media-trace: how many lines were kept (a send is capped, not refused)."""

    accepted: int


class ClientLogResponse(BaseModel):
    """Response of POST /api/client-log.

    ``accepted`` is how many lines were actually written, which can be fewer
    than were sent — the endpoint caps a batch rather than rejecting it, so a
    client that oversends still gets its earliest (most relevant) entries
    persisted. Reported so a caller can tell truncation from success.
    """

    accepted: int


class VerbChartAffix(BaseModel):
    """One spelling of a verb-chart cell's affix, tagged with how well attested it is.

    ``kind`` is what the legend explains: standard / variant / literary /
    inferred. Mirrors a key of ``verb_chart.json``.
    """

    model_config = ConfigDict(extra="forbid")

    label: str
    kind: Literal["standard", "variant", "literary", "inferred"]


class VerbChartExample(BaseModel):
    """One attested example sentence for a verb-chart cell.

    ``ceb`` is the Handbook spelling TunaTale shows, ``source_spelling`` the
    spelling of the source it was quoted from (Wolff's 1972 one differs), and
    ``source`` which of the chart's ``sources`` it came from. Mirrors a key of
    ``verb_chart.json``.
    """

    model_config = ConfigDict(extra="forbid")

    ceb: str
    en: str
    source: Literal["W", "B", "P"]
    source_spelling: str


class VerbChartCell(BaseModel):
    """One cell of the verb chart: affix(es), and the examples that attest them.

    ``same_as_left`` means the affix of the cell to the left spans this cell
    too, so ``affixes`` is empty by contract. Mirrors a key of
    ``verb_chart.json``.
    """

    model_config = ConfigDict(extra="forbid")

    affixes: list[VerbChartAffix]
    same_as_left: bool
    examples: list[VerbChartExample]


class VerbChartRow(BaseModel):
    """One aspect row of a verb-chart group (perfective, progressive, …).

    ``volitional``/``potential`` hold the grid's two sides: a list of cells
    (``None`` where the side has no cell there), ``"above"`` where the whole
    side repeats the row above, or ``None`` when the side is absent. Mirrors a
    key of ``verb_chart.json``.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    aspect: str
    hint: str | None
    same_aspect_as_above: bool
    literary: bool
    footnote: int | None
    glosses: list[str]
    volitional: list[VerbChartCell | None] | None
    potential: list[VerbChartCell | None] | Literal["above"] | None


class VerbChartGroup(BaseModel):
    """One trigger band of the verb chart (agent, patient, …), holding its rows.

    Mirrors a key of ``verb_chart.json``.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    hint: str
    verb_type: Literal["dynamic", "stative"]
    footnote: int | None
    rows: list[VerbChartRow]


class VerbChartColumn(BaseModel):
    """One column header of a verb-chart mode (realis, irrealis, …).

    Mirrors a key of ``verb_chart.json``.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    hint: str
    footnote: int | None


class VerbChartMode(BaseModel):
    """One side of the verb chart's grid (volitional / potential) and its columns.

    Mirrors a key of ``verb_chart.json``.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    hint: str
    footnote: int | None
    columns: list[VerbChartColumn]


class VerbChartVerbType(BaseModel):
    """A verb type band of the chart: dynamic (someone does it) or stative.

    Mirrors a key of ``verb_chart.json``.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    hint: str


class VerbChartLegendItem(BaseModel):
    """One entry of the affix-kind legend below the chart.

    ``example`` is the affix spelling shown beside the label. Mirrors a key of
    ``verb_chart.json``.
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["standard", "variant", "literary", "inferred"]
    example: str
    label: str
    footnote: int | None


class VerbChartFootnote(BaseModel):
    """One numbered footnote the chart's superscripts resolve to.

    Mirrors a key of ``verb_chart.json``.
    """

    model_config = ConfigDict(extra="forbid")

    n: int
    title: str
    text: str


class VerbChartResponse(BaseModel):
    """Response of GET /api/reference/verb-chart — the chart file served whole.

    Mirrors the top level of ``verb_chart.json``; ``model_config`` forbids
    extras so the file and the response can never drift apart silently.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    intro: str
    modes: list[VerbChartMode]
    verb_types: list[VerbChartVerbType]
    legend: list[VerbChartLegendItem]
    sources: dict[str, str]
    groups: list[VerbChartGroup]
    footnotes: list[VerbChartFootnote]


class ReferencePage(BaseModel):
    """One page the Reference tab lists for the active language.

    ``id`` is the route segment under /api/reference (``verb-chart``).
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    title: str


class ReferencePagesResponse(BaseModel):
    """Response of GET /api/reference — the pages the active language offers.

    Empty (not a 404) when the language registers none: the frontend hides the
    tab on an empty list.
    """

    model_config = ConfigDict(extra="forbid")

    pages: list[ReferencePage]


# ── Grade page (tunatale-5i1p.2) ────────────────────────────────────────────


class GradeCue(BaseModel):
    """A sentence card's cue: the line before it, as its Anki front shows it."""

    speaker: str
    text: str


class GradePlanCard(BaseModel):
    """One gradable direction of one of the lesson's cards."""

    item_id: int
    direction: Literal["recognition", "production"]
    kind: Literal["word", "phrase", "sentence", "drill"]
    text: str
    gloss: str
    due_at: str
    # due = due by the end of today's Anki day; ahead = later (a grade logs
    # review-ahead, kind 3); learning = a (re)learning step that is already ripe.
    grade_class: Literal["due", "ahead", "learning"]
    # A sentence card's line, and its blank as a span of `text` (None = the whole line).
    line_key: str | None = None
    blank_start: int | None = None
    blank_end: int | None = None
    # A drill card's step view (5i1p.4); `text` is its answer, `gloss` its English.
    drill: ItemDrill | None = None
    # A sentence card's cue, the line before; None for a scene's opener and every other kind.
    cue: GradeCue | None = None


class GradePlanLater(BaseModel):
    """How many of the lesson's directions fall past the range, per direction."""

    recognition: int
    production: int


class GradeWordSuggestion(BaseModel):
    """A word the Save would add: an untracked lemma of the lesson."""

    key: str  # the lemma: what `declined` / `over_cap` name, and what the ignore list holds
    text: str  # the headword the card would carry
    gloss: str
    # False past the day's new-card budget: made only when named in `over_cap`.
    will_create: bool


class GradeDrillSuggestion(BaseModel):
    """A drill card of the lesson's list the Save would mint (tunatale-5i1p.12): an exercise or a drill."""

    key: str  # the card's key: what `declined` / `over_cap` name
    drill: ItemDrill  # the card at its first step, as a Say it row draws it
    instruction: str  # what the lesson says the drill asks; "" when it says nothing
    # False past the day's new-card budget: minted only when named in `over_cap`.
    will_create: bool
    # Turned off on an earlier Save (a not-wanted mark): shown off, never will_create, and
    # minted only when named in `over_cap`, which clears the mark (tunatale-5i1p.17).
    turned_off: bool


class SentenceLineToken(BaseModel):
    """One card of a lesson line: a written word's blank, or the whole line (tunatale-h0q3.66).

    ``start``/``end``: the word in the line's ``text``. ``part``: the span the
    lesson blanks inside the word (a linker suffix), which a tap toggles.
    ``state``: ``on`` (a card exists or the list mints it at study), ``off``, or
    ``declined`` (a list card turned off). ``origin``: ``lesson`` or ``mine``.
    """

    start: int
    end: int
    part: tuple[int, int] | None
    state: Literal["on", "off", "declined"]
    origin: Literal["lesson", "mine"]
    reviewed: bool
    gloss: str
    # A row holds the card. A listed card the deck lacks (deleted on the Cards page, or
    # minted at the next study) is ``on`` but not in the deck, and does not keep a
    # linked line in Anki (review F4).
    in_deck: bool
    # The word says a form of the day's pattern (tunatale-ve4p.37): Grade offers it as a blank,
    # on within ``sentence_budget``. Its state stays ``off`` until it is a card.
    suggested: bool
    # A word with a ``part``: the rest of it before the part, a card of its own that a tap on
    # the stem toggles (tunatale-h0q3.70). Null for every other token.
    stem: SentenceLineToken | None = None


class SentenceLine(BaseModel):
    """A lesson line the Grade page's New cards may mine (``app.srs.sentence_lines``)."""

    line_key: str
    speaker: str
    text: str
    english: str
    # Its note is in Anki: the line keeps at least one card.
    linked: bool
    tokens: list[SentenceLineToken]
    whole: SentenceLineToken
    # Read's Cloze… (tunatale-h0q3.69): the line's index in the transcript's dialogue_lines,
    # None when the voice does not say it; and the token of each spoken word, None when the
    # counts differ (the editor then opens with no word on).
    dialogue_index: int | None
    spoken_map: list[int] | None
    # A part of its scene line (tunatale-tegj.28): which part, 1-based, of how many; 0 and 0 for a
    # whole line. Not ``part``: a token's ``part`` is a span inside one word (h0q3.70).
    line_part: int = 0
    line_parts: int = 0


class SentenceLinesResponse(BaseModel):
    """Response of GET /api/srs/content/{id}/sentence-lines: the lines Read's Cloze… edits."""

    lines: list[SentenceLine]


class GradeBudgetUse(BaseModel):
    """Some of today's new cards, by where they came from (tunatale-h0q3.116). Each card is in one kind.

    ``labels``: words the app's own labels use. ``lesson``: another lesson's (or this one's) card
    list, named by ``title``. ``review``: cards made on an earlier day and started today. ``other``: the rest.
    """

    kind: Literal["labels", "lesson", "review", "other"]
    title: str | None  # the lesson's, without its bracket; None for every other kind
    count: int


class GradeBudget(BaseModel):
    """The day's new-card budget as this lesson finds it. ``used_by`` can add up to more than ``cap``:
    a lesson's sentence cards are minted outside the budget."""

    cap: int
    left: int
    used_by: list[GradeBudgetUse]  # largest first


class GradeSuggestions(BaseModel):
    words: list[GradeWordSuggestion]
    contrast: list[AffixCardPreview]
    # The list's drill cards, which draw on the budget after the contrast cards (owner, 2026-12-05).
    drills: list[GradeDrillSuggestion]
    sentences: list[SentenceLine]
    # How many suggested blanks the day's new-card budget reaches, in story order, after the word
    # creations, the contrast cards and the drill cards (owner, 2026-11-22: as word suggestions are).
    sentence_budget: int
    budget: GradeBudget


class GradePlanDialogue(BaseModel):
    """The dialogue a Grade page asks about: where its answer is stored, and the answer (tunatale-h0q3.121)."""

    curriculum_id: str
    day: int
    familiarity: Familiarity


class GradePlanResponse(BaseModel):
    """Response of GET /api/srs/content/{id}/grade-plan."""

    studied: bool
    # Whether today's study is already counted: a Save today records no more (tunatale-u3th, zkgh).
    studied_today: bool
    listen_count: int
    # The newest study pass's ISO stamp, or None before the first Save.
    last_studied_at: str | None
    range_days: int | None
    cards: list[GradePlanCard]
    later: GradePlanLater
    # Directions of the lesson's cards that exist and are still NEW: card
    # reviews introduce them, Grade does not.
    waiting_new: int
    # None for a lesson with no dialogue, and for a review session.
    dialogue: GradePlanDialogue | None
    suggestions: GradeSuggestions
    # A lesson line (as the transcript has it) -> the text its sentence card shows,
    # for the Say it list to draw the card's spelling (tunatale-sdhu).
    line_spellings: dict[str, str] = {}


class DueCountsResponse(BaseModel):
    """Response of GET /api/srs/due-counts: per lesson, how many rows its Grade page shows for the range."""

    counts: dict[str, int]


class CardGrade(BaseModel):
    item_id: int
    direction: Literal["recognition", "production"]
    # No "skip": a row the page does not send is untouched.
    rating: Literal["again", "hard", "good", "easy"]


class SuggestionKey(BaseModel):
    kind: Literal["word", "contrast", "drill"]
    key: str  # a word's lemma, a contrast card's form, or a drill card's key


class SentenceEdit(BaseModel):
    """One line's changes in a Save (``sentence_mining.plan_line_edits``): spans as ``[start, end]``, or ``"whole"``.

    ``confirm`` lets a reviewed card go (its history goes at the next sync).
    """

    line_key: str
    on: list[tuple[int, int] | Literal["whole"]] = []
    off: list[tuple[int, int] | Literal["whole"]] = []
    confirm: bool = False


class GradeRequest(BaseModel):
    """Body of POST /api/srs/content/{id}/grade. Explicit only: nothing absent is graded.

    ``extra="forbid"``: a field this model no longer has (``restored`` went in
    tunatale-p1ln) is a 422, not a Save that silently skips part of its body.
    """

    model_config = ConfigDict(extra="forbid")

    card_grades: list[CardGrade] = []
    declined: list[SuggestionKey] = []
    over_cap: list[SuggestionKey] = []
    sentence_edits: list[SentenceEdit] = []


class NotMadeBlank(BaseModel):
    """A blank a Save turned on and could not make: no gloss from the line or the model."""

    line_key: str
    start: int
    end: int
    word: str


class GradeResponse(BaseModel):
    """Response of POST /api/srs/content/{id}/grade."""

    status: str
    applied: int
    created: int
    listen_count: int
    # Whether this Save counted a study: a second one the same learner day does not (tunatale-zkgh).
    study_counted: bool
    # A blank turned on that could not be made; the page names each one.
    not_made: list[NotMadeBlank] = []


class SentenceLinesRequest(BaseModel):
    """Body of POST /api/srs/content/{id}/sentence-lines: Read's line edits, as a Grade Save carries them."""

    edits: list[SentenceEdit]


class SentenceLinesSaveResponse(BaseModel):
    """Response of POST /api/srs/content/{id}/sentence-lines."""

    status: str
    created: int
    # A blank turned on that could not be made; Read names each one.
    not_made: list[NotMadeBlank] = []


class UiCatalogResponse(BaseModel):
    """Response of GET /api/ui-catalog: the active language's labels, without their citations.

    ``locale`` is the BCP 47 tag the frontend gives ``Intl.PluralRules``. A
    plural label is a map from CLDR category (``one``, ``few``, ``other``...) to
    text; which categories a locale needs is data, checked per catalog by C3 in
    frontend/src/lib/i18n/catalogs.test.ts.
    """

    locale: str
    messages: dict[str, str | dict[str, str]]


class UiSwitchedResponse(BaseModel):
    """Response of GET /api/ui-catalog/switched: the label keys that show the target language now.

    Sorted. Computed from TT's own SRS state (``app.srs.ui_switch``, tunatale-xqqz.4);
    the frontend still keeps its never-switch keys English whatever this says.
    """

    keys: list[str]
