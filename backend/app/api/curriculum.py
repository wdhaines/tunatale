"""Curriculum generation and retrieval endpoints, plus the pipeline's
status/retry/regenerate routes (they address the same ``/api/curriculum``
prefix, so they live on this router rather than a second one)."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.api import app_state
from app.api._serializers import serialize_lesson
from app.api.models import (
    CurriculumDayOutline,
    CurriculumDialogue,
    CurriculumProgressEntry,
    CurriculumSourceResponse,
    CurriculumSummary,
    DeleteCurriculumResponse,
    DeleteDayResponse,
    DialogueFamiliarityRequest,
    DialogueFamiliarityResponse,
    GenerationModeRequest,
    GetCurriculumResponse,
    ImportCurriculumPlanResponse,
    ImportPlanRequest,
    LessonResponse,
    PipelineRegenerateRequest,
    PipelineRetryRequest,
    PipelineStatusResponse,
    PlanCommitResponse,
    PlanFeedbackRequest,
    PlanFeedbackResponse,
    PlanResetResponse,
    PlanTurnPromptResponse,
    PlanTurnRequest,
    PlanTurnResponse,
    ReviewPressureRequest,
    SetGenerationModeResponse,
    SetReviewPressureResponse,
    StartPlanRequest,
    StartPlanResponse,
    StatusResponse,
)
from app.generation.course_level import plan_level
from app.generation.planner import CurriculumPlanner, PlannerError, build_turn_prompt, parse_turn
from app.models.curriculum import Curriculum, CurriculumDay
from app.models.lesson import DIALOGUE_PASSES, has_dialogue_pass, lesson_outline
from app.srs.planner_snapshot import build_learner_snapshot
from app.storage.plan_io import export_plan, get_planner_state, import_plan, mint_curriculum_id
from app.storage.user_dbs import pipeline_user_id

router = APIRouter(prefix="/api/curriculum")
# No router-level ``tags=``: the pipeline routes below share this prefix and
# carry ``tags=["pipeline"]``, and ``APIRouter.add_api_route`` always PREPENDS
# ``self.tags`` — a route-level tag extends the router's, it never replaces it.
# So the curriculum tag is declared per route instead.


def _turn_inputs(curriculum_id: str, request: Request) -> tuple:
    """Assemble the common inputs for ``plan_turn`` and the prompt export endpoint.

    Returns ``(store, curriculum, planner, snapshot, language, cefr_level)``.

    Shared helper so the exported prompt can never drift from what the Groq
    path sends — both handlers call this and pass the result to
    ``build_turn_prompt``.
    """
    store = request.state.content_store
    curriculum = _get_curriculum_or_404(store, curriculum_id)
    planner: CurriculumPlanner = request.app.state.curriculum_planner
    snapshot = build_learner_snapshot(request.state.srs_db)
    language = request.state.language
    level = plan_level(curriculum, store=store, srs_db=request.state.srs_db).level
    return store, curriculum, planner, snapshot, language, level


@router.post("/import", status_code=201, response_model=ImportCurriculumPlanResponse, tags=["curriculum"])
async def import_curriculum_plan(body: ImportPlanRequest, request: Request):
    store = request.state.content_store
    try:
        cid, curriculum = import_plan(store, body.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    return {
        "id": cid,
        "topic": curriculum.topic,
        "language_code": curriculum.language_code,
        "days": len(curriculum.days),
    }


def _get_curriculum_or_404(store, curriculum_id: str) -> Curriculum:
    curriculum = store.get_curriculum(curriculum_id)
    if curriculum is None:
        raise HTTPException(status_code=404, detail="Curriculum not found")
    return curriculum


@router.post("/plan", status_code=201, response_model=StartPlanResponse, tags=["curriculum"])
async def start_plan(body: StartPlanRequest, request: Request):
    """LLM-free: mint an id and save an empty curriculum with empty planner state."""
    store = request.state.content_store
    curriculum_id = mint_curriculum_id(body.topic)
    curriculum = Curriculum(
        id=curriculum_id,
        topic=body.topic,
        language_code=request.state.language_code,
        cefr_level=body.cefr_level,
        metadata={"planner": {"chat": [], "proposed": None, "feedback": []}},
    )
    store.save_curriculum(curriculum_id, curriculum)
    return {
        "id": curriculum_id,
        "topic": curriculum.topic,
        "language_code": curriculum.language_code,
        "cefr_level": curriculum.cefr_level,
        "days": 0,
    }


@router.post("/{curriculum_id}/plan/turn", status_code=200, response_model=PlanTurnResponse, tags=["curriculum"])
async def plan_turn(curriculum_id: str, body: PlanTurnRequest, request: Request):
    """One planner chat turn: snapshot → LLM / pasted response → append chat, set/replace proposed."""
    store, curriculum, planner, snapshot, language, cefr_level = _turn_inputs(curriculum_id, request)

    try:
        if body.pasted_response is not None:
            turn = parse_turn(
                body.pasted_response,
                curriculum=curriculum,
                batch_size=body.batch_size,
            )
            if turn.proposed_days is None:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "No plan JSON block found in the pasted reply — paste Claude's "
                        "complete final message including the JSON plan. Nothing was recorded."
                    ),
                )
        else:
            turn = await planner.turn(
                curriculum=curriculum,
                user_message=body.message,
                batch_size=body.batch_size,
                learner_snapshot=snapshot,
                language=language,
                cefr_level=cefr_level,
            )
    except PlannerError as e:
        # Nothing is persisted for a failed turn — the user retries.
        raise HTTPException(status_code=502, detail=str(e)) from e

    state = get_planner_state(curriculum)
    state["chat"].append({"role": "user", "content": body.message})
    state["chat"].append({"role": "planner", "content": turn.reply})
    if turn.proposed_days is not None:
        # A new proposing turn replaces any prior proposal (latest-wins);
        # a pure-chat/pure-prose turn leaves the existing proposal in place.
        state["proposed"] = {
            "start_day": turn.proposed_days[0].day,
            "days": [d.to_dict() for d in turn.proposed_days],
        }
    curriculum.metadata["planner"] = state
    store.save_curriculum(curriculum_id, curriculum)
    return {"reply": turn.reply, "proposed": state["proposed"]}


@router.post(
    "/{curriculum_id}/plan/turn/prompt", status_code=200, response_model=PlanTurnPromptResponse, tags=["curriculum"]
)
async def plan_turn_prompt(curriculum_id: str, body: PlanTurnRequest, request: Request):
    """Export the exact prompts for a planner turn, without calling any LLM.

    The system and user prompts returned are byte-identical to what the
    Groq path would send for the same inputs.  Persists nothing.
    """
    _, curriculum, _planner, snapshot, language, cefr_level = _turn_inputs(curriculum_id, request)
    system_prompt, user_prompt = build_turn_prompt(
        curriculum=curriculum,
        user_message=body.message,
        batch_size=body.batch_size,
        learner_snapshot=snapshot,
        language=language,
        cefr_level=cefr_level,
    )
    return {"system_prompt": system_prompt, "user_prompt": user_prompt}


@router.post("/{curriculum_id}/plan/commit", status_code=200, response_model=PlanCommitResponse, tags=["curriculum"])
async def plan_commit(curriculum_id: str, request: Request):
    """Append the proposed batch to the committed days and clear the proposal."""
    store = request.state.content_store
    curriculum = _get_curriculum_or_404(store, curriculum_id)
    state = get_planner_state(curriculum)
    proposed = state.get("proposed")
    if not proposed:
        raise HTTPException(status_code=409, detail="No proposed batch to commit")

    # The proposal was numbered against the day list at turn time; if the
    # committed days changed since (e.g. a plan re-import), appending it would
    # collide with or gap the existing day numbers.
    expected_start = max((d.day for d in curriculum.days), default=0) + 1
    if proposed["days"][0]["day"] != expected_start:
        raise HTTPException(
            status_code=409,
            detail="Proposed batch is stale — the committed days changed since it was proposed; ask the planner to re-propose",
        )

    days = [CurriculumDay(**d) for d in proposed["days"]]
    curriculum.days.extend(days)
    # Chat events read in positions, like every other learner-facing "Day N" —
    # the keys can be 4-5 for what the picker shows as days 3-4.
    positions = curriculum.day_positions()
    first, last = positions[days[0].day], positions[days[-1].day]
    label = f"day {first}" if first == last else f"days {first}-{last}"
    state["chat"].append({"role": "event", "content": f"Committed {label}."})
    state["proposed"] = None
    curriculum.metadata["planner"] = state
    store.save_curriculum(curriculum_id, curriculum)

    # Enqueue pipeline jobs for the newly committed days (gated on generation_mode)
    pipeline = app_state.pipeline(request)
    if pipeline is not None and curriculum.metadata.get("generation_mode", "auto") != "manual":
        for day_entry in days:
            pipeline.enqueue(
                request.state.language_code,
                curriculum_id,
                day_entry.day,
                "generate",
                user_id=pipeline_user_id(request.state),
            )

    return {"id": curriculum_id, "days": len(curriculum.days)}


@router.post("/{curriculum_id}/plan/reset", status_code=200, response_model=PlanResetResponse, tags=["curriculum"])
async def plan_reset(curriculum_id: str, request: Request):
    """Clear the planner chat and proposed batch (keeps feedback and committed days)."""
    store = request.state.content_store
    curriculum = _get_curriculum_or_404(store, curriculum_id)
    state = get_planner_state(curriculum)
    reply_count = sum(1 for m in state.get("chat", []) if m.get("role") == "planner")
    state["chat"] = []
    state["proposed"] = None
    curriculum.metadata["planner"] = state
    store.save_curriculum(curriculum_id, curriculum)
    return {"reply_count_cleared": reply_count}


@router.post(
    "/{curriculum_id}/plan/feedback", status_code=200, response_model=PlanFeedbackResponse, tags=["curriculum"]
)
async def plan_feedback(curriculum_id: str, body: PlanFeedbackRequest, request: Request):
    """Record listening feedback for a committed day; it enters the next turn's prompt."""
    store = request.state.content_store
    curriculum = _get_curriculum_or_404(store, curriculum_id)
    if body.day not in {d.day for d in curriculum.days}:
        raise HTTPException(status_code=404, detail=f"Unknown day {body.day}")
    state = get_planner_state(curriculum)
    state["feedback"].append({"day": body.day, "note": body.note})
    curriculum.metadata["planner"] = state
    store.save_curriculum(curriculum_id, curriculum)
    return {"feedback": state["feedback"]}


@router.post(
    "/{curriculum_id}/generation-mode", status_code=200, response_model=SetGenerationModeResponse, tags=["curriculum"]
)
async def set_generation_mode(curriculum_id: str, body: GenerationModeRequest, request: Request):
    """Set the generation mode for a curriculum: 'auto' (default, Groq pipeline) or 'manual' (copy/paste)."""
    store = request.state.content_store
    curriculum = _get_curriculum_or_404(store, curriculum_id)
    curriculum.metadata["generation_mode"] = body.mode
    store.save_curriculum(curriculum_id, curriculum)
    return {"mode": body.mode}


@router.post(
    "/{curriculum_id}/review-pressure", status_code=200, response_model=SetReviewPressureResponse, tags=["curriculum"]
)
async def set_review_pressure(curriculum_id: str, body: ReviewPressureRequest, request: Request):
    """Set how hard this plan's stories push to use the learner's review words.

    One dial for the whole curriculum (bd tunatale-po5s). It is what the PIPELINE
    reads, which is the path most lessons take — the two HTTP generation entry
    points inherit it and an explicit parameter on those overrides it.
    """
    store = request.state.content_store
    curriculum = _get_curriculum_or_404(store, curriculum_id)
    curriculum.metadata["review_pressure"] = body.pressure
    store.save_curriculum(curriculum_id, curriculum)
    return {"pressure": body.pressure}


@router.get("", status_code=200, response_model=list[CurriculumSummary], tags=["curriculum"])
async def list_curricula(request: Request):
    store = request.state.content_store
    return store.list_curricula()


@router.get("/{curriculum_id}", status_code=200, response_model=GetCurriculumResponse, tags=["curriculum"])
async def get_curriculum(curriculum_id: str, request: Request):
    store = request.state.content_store
    curriculum = store.get_curriculum(curriculum_id)
    if curriculum is None:
        raise HTTPException(status_code=404, detail="Curriculum not found")
    positions = curriculum.day_positions()
    days = [asdict(d) for d in curriculum.ordered_days()]
    for entry in days:
        entry["position"] = positions[entry["day"]]

    # An uncommitted batch is numbered off the highest committed day key, so its
    # positions continue the committed sequence rather than matching those keys.
    proposed = get_planner_state(curriculum)["proposed"]
    if proposed is not None:
        proposed = {
            **proposed,
            "days": [{**d, "position": len(days) + i} for i, d in enumerate(proposed["days"], start=1)],
        }

    return {
        "id": curriculum_id,
        "topic": curriculum.topic,
        "language_code": curriculum.language_code,
        "cefr_level": curriculum.cefr_level,
        "effective_level": plan_level(curriculum, store=store, srs_db=request.state.srs_db)._asdict(),
        "days": days,
        "proposed": proposed,
        "generation_mode": curriculum.metadata.get("generation_mode", "auto"),
        "review_pressure": curriculum.review_pressure().name,
    }


@router.get("/{curriculum_id}/progress", response_model=list[CurriculumProgressEntry], tags=["curriculum"])
async def get_curriculum_progress(curriculum_id: str, request: Request):
    store = request.state.content_store
    curriculum = store.get_curriculum(curriculum_id)
    if curriculum is None:
        raise HTTPException(status_code=404, detail="Curriculum not found")
    # Fall back to the day key for a lesson whose day is no longer in the plan —
    # it has no position, but a stale label beats a missing one.
    positions = curriculum.day_positions()
    return [
        {**entry, "position": positions.get(entry["day"], entry["day"])}
        for entry in store.get_lesson_days(curriculum_id)
    ]


@router.get("/{curriculum_id}/outline", response_model=list[CurriculumDayOutline], tags=["curriculum"])
async def get_curriculum_outline(curriculum_id: str, request: Request):
    """What each day's lesson holds, in display order, for rows that open in place.

    Separate from ``/progress`` because it reads every lesson's body, and the
    home page's Continue card polls progress for a single lesson id.
    """
    store = request.state.content_store
    curriculum = _get_curriculum_or_404(store, curriculum_id)
    lesson_ids = {entry["day"]: entry["lesson_id"] for entry in store.get_lesson_days(curriculum_id)}
    out = []
    for day in curriculum.ordered_days():
        lesson_id = lesson_ids.get(day.day)
        lesson = store.get_lesson(lesson_id) if lesson_id else None
        if lesson is not None:
            out.append({"day": day.day, **lesson_outline(lesson)})
    return out


def _dialogue_seconds(audio_rows: list[dict]) -> dict[str, float | None] | None:
    """How long each dialogue pass plays, or None for a lesson the player has no pass of to play.

    The player switches between recordings only when every section has its cues
    (``LessonPlayer.svelte::hasSectionCues``); short of that it plays the old
    full-lesson file, which has no passes.
    """
    sections = [r for r in audio_rows if r["section_index"] is not None]
    cues = {r["section_type"]: json.loads(r["cues_json"] or "[]") for r in sections}
    if not all(cues.values()):
        return None
    seconds = {
        name: cues[kind.value][-1]["end_ms"] / 1000 if kind.value in cues else None
        for name, kind in DIALOGUE_PASSES.items()
    }
    return seconds if any(s is not None for s in seconds.values()) else None


@router.get("/{curriculum_id}/dialogues", response_model=list[CurriculumDialogue], tags=["curriculum"])
async def get_curriculum_dialogues(curriculum_id: str, request: Request):
    """The dialogues a run can play, in course order, each with the learner's answer (tunatale-h0q3.119).

    A dialogue is learned once ANY version of its day has a study: a corrected
    lesson gets a new id. One without audio is left out, because its page mounts
    no player and a run would stop there in silence. Separate from ``/progress``
    for the reason ``/outline`` is: it reads lesson bodies.
    """
    store = request.state.content_store
    db = request.state.srs_db
    curriculum = _get_curriculum_or_404(store, curriculum_id)
    lesson_ids = {entry["day"]: entry["lesson_id"] for entry in store.get_lesson_days(curriculum_id)}
    learned = set(store.days_of_lessons([entry["lesson_id"] for entry in db.get_listened_lessons()]))
    answers = db.dialogue_familiarity(curriculum_id)
    out = []
    for day in curriculum.ordered_days():
        lesson_id = lesson_ids.get(day.day)
        seconds = _dialogue_seconds(store.list_audio_files_for_lesson(lesson_id)) if lesson_id else None
        if seconds is None:
            continue
        out.append(
            {
                "day": day.day,
                "lesson_id": lesson_id,
                "title": store.get_lesson(lesson_id).title,
                "learned": (curriculum_id, day.day) in learned,
                "familiarity": answers.get(day.day, "learning"),
                "seconds": seconds,
            }
        )
    return out


@router.put(
    "/{curriculum_id}/dialogues/{day}", status_code=200, response_model=DialogueFamiliarityResponse, tags=["curriculum"]
)
async def set_dialogue_familiarity(curriculum_id: str, day: int, body: DialogueFamiliarityRequest, request: Request):
    """Store how well the learner knows one dialogue. Records no study: that is Grade's Save."""
    store = request.state.content_store
    _get_curriculum_or_404(store, curriculum_id)
    latest = store.get_latest_lesson_by_day(curriculum_id, day)
    if latest is None or not has_dialogue_pass(latest[1]):
        raise HTTPException(status_code=404, detail=f"No dialogue on day {day}")
    request.state.srs_db.set_dialogue_familiarity(curriculum_id, day, body.familiarity)
    return {"day": day, "familiarity": body.familiarity}


@router.get("/{curriculum_id}/source", status_code=200, response_model=CurriculumSourceResponse, tags=["curriculum"])
async def get_curriculum_source(curriculum_id: str, request: Request):
    store = request.state.content_store
    try:
        return export_plan(store, curriculum_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Curriculum not found") from None


@router.delete("/{curriculum_id}", status_code=200, response_model=DeleteCurriculumResponse, tags=["curriculum"])
async def delete_curriculum(curriculum_id: str, request: Request):
    store = request.state.content_store
    orphaned = store.delete_curriculum(curriculum_id)
    if orphaned is None:
        raise HTTPException(status_code=404, detail="Curriculum not found")
    # Unlink as well as delete the rows — same split (and same leak) as delete_day.
    for file_path in orphaned:
        Path(file_path).unlink(missing_ok=True)
    request.state.srs_db.clear_dialogue_familiarity(curriculum_id)
    return {"deleted": curriculum_id}


@router.delete("/{curriculum_id}/days/{day}", status_code=200, response_model=DeleteDayResponse, tags=["curriculum"])
async def delete_day(curriculum_id: str, day: int, request: Request):
    """Delete a committed day: its lessons/audio are removed, the day itself is
    dropped from ``curriculum.days`` (no renumbering of later days). Existing
    SRS/Anki cards from a deleted lesson are untouched."""
    store = request.state.content_store
    curriculum = _get_curriculum_or_404(store, curriculum_id)
    if day not in {d.day for d in curriculum.days}:
        raise HTTPException(status_code=404, detail=f"Unknown day {day}")

    # Read the position before dropping the day — afterwards it has none, and the
    # event should name the day the way the UI did when the user deleted it.
    position = curriculum.day_positions()[day]
    curriculum.days = [d for d in curriculum.days if d.day != day]
    # Unlink as well as delete the rows: a row-only delete leaves the renders on
    # disk with nothing able to reach them. missing_ok because a file already
    # gone is the outcome we want, not an error worth 500-ing the request over.
    for file_path in store.delete_lessons_for_day(curriculum_id, day):
        Path(file_path).unlink(missing_ok=True)
    # A later day may take the number, and would open with this dialogue's answer.
    request.state.srs_db.clear_dialogue_familiarity(curriculum_id, day)

    state = get_planner_state(curriculum)
    state["chat"].append({"role": "event", "content": f"Deleted day {position}."})
    curriculum.metadata["planner"] = state
    store.save_curriculum(curriculum_id, curriculum)

    return {"deleted_day": day, "days": len(curriculum.days)}


@router.get(
    "/{curriculum_id}/days/{day}/lesson",
    status_code=200,
    response_model=LessonResponse,
    tags=["curriculum"],
)
async def get_lesson_by_day(curriculum_id: str, day: int, request: Request):
    store = request.state.content_store
    result = store.get_latest_lesson_by_day(curriculum_id, day)
    if result is None:
        raise HTTPException(status_code=404, detail=f"No lesson found for day {day}")
    lesson_id, lesson = result
    return serialize_lesson(lesson_id, lesson, srs_db=request.state.srs_db, store=store, owner=request.state.is_owner)


# ── Pipeline status and control ──────────────────────────────────────────────
# The pipeline's routes address the same /api/curriculum prefix, so they are
# declared on this router rather than in a second module that redeclares the
# prefix. They keep the ``pipeline`` tag they were registered with, and are
# registered LAST, so the OpenAPI snapshot and the match order are both what
# they were when this was a separate router included after this one.


def _pipeline(request: Request):
    pipeline = app_state.pipeline(request)
    return pipeline


@router.get("/{curriculum_id}/pipeline", status_code=200, response_model=PipelineStatusResponse, tags=["pipeline"])
async def pipeline_status(curriculum_id: str, request: Request):
    pipeline = _pipeline(request)
    if pipeline is None:
        return {"active": False, "days": []}

    language_code = request.state.language_code

    # 404 if curriculum doesn't exist
    store = request.state.content_store
    _get_curriculum_or_404(store, curriculum_id)

    user_id = pipeline_user_id(request.state)
    pipeline.reconcile(language_code, curriculum_id, user_id=user_id)
    return pipeline.status_for(language_code, curriculum_id, user_id=user_id)


@router.post("/{curriculum_id}/pipeline/retry", status_code=200, response_model=StatusResponse, tags=["pipeline"])
async def pipeline_retry(curriculum_id: str, body: PipelineRetryRequest, request: Request):
    pipeline = _pipeline(request)
    if pipeline is None:
        raise HTTPException(status_code=404, detail="Pipeline not available")

    language_code = request.state.language_code
    try:
        status = pipeline.retry(language_code, curriculum_id, body.day, user_id=pipeline_user_id(request.state))
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Day {body.day} not found in curriculum") from None
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"status": status}


@router.post("/{curriculum_id}/pipeline/regenerate", status_code=200, response_model=StatusResponse, tags=["pipeline"])
async def pipeline_regenerate(curriculum_id: str, body: PipelineRegenerateRequest, request: Request):
    pipeline = _pipeline(request)
    if pipeline is None:
        raise HTTPException(status_code=404, detail="Pipeline not available")

    language_code = request.state.language_code
    try:
        status = pipeline.regenerate(
            language_code, curriculum_id, body.day, strategy=body.strategy, user_id=pipeline_user_id(request.state)
        )
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Day {body.day} not found in curriculum") from None
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"status": status}
