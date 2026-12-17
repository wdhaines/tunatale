"""Audio generation and streaming endpoints."""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response

from app.api import app_state, rerender
from app.api.models import (
    GetLessonAudioResponse,
    LessonSectionSelection,
    RenderAudioRequest,
    RenderAudioResponse,
    RenderEstimateResponse,
)
from app.audio.paths import resolve_audio_path
from app.audio.render_service import render_lesson_audio, role_rotation_offset, take_role_fields
from app.audio.transcode import EXT_MEDIA_TYPE
from app.generation.section_builder import SECTION_TITLES
from app.models.lesson import Lesson, Section, SectionType, lesson_story, story_drill_spellings

router = APIRouter(prefix="/api/audio", tags=["audio"])


def _stores_to_search(request: Request) -> list:
    """The request's content store first, then every other language's.

    An ``<audio src>`` or a download link cannot send ``X-TT-Language``, so it
    always resolves to the DEFAULT language's store — and a lesson in any other
    language 404'd from the player (the first Tagalog lesson, 2026-09-23).
    Audio ids are UUIDs and lesson ids carry a random suffix, so a hit in
    another language's store is the right row, not a collision.
    """
    first = request.state.content_store
    if not request.state.is_owner:
        # app.state.content_stores are the OWNER's (tunatale-3k8). Another
        # account's lesson ids would never match there, but a guessed or leaked
        # one would serve the owner's audio to them.
        return [first]
    others = app_state.content_stores(request) or {}
    return [first] + [s for s in others.values() if s is not first]


def _sanitize_filename(name: str) -> str:
    """Strip filesystem-illegal characters and collapse whitespace to underscores."""
    name = re.sub(r'[/\\:*?"<>|]', "", name)
    name = re.sub(r"\s+", "_", name.strip())
    return name or "audio"


def _section_title(section_type: str) -> str:
    """Resolve a section type string to a human-readable title, falling back raw."""
    try:
        st = SectionType(section_type)
        return SECTION_TITLES.get(st, section_type)
    except ValueError:
        return section_type


def _resolve_topic_day(store, lesson_id: str) -> tuple[str, int]:
    """Resolve (topic, day) for a lesson, falling back to ('audio', 1)."""
    topic = "audio"
    day = 1
    lesson_row = store.get_lesson_row(lesson_id)
    if lesson_row is not None:
        day = lesson_row["day"]
        curriculum = store.get_curriculum(lesson_row["curriculum_id"])
        if curriculum is not None:
            topic = curriculum.topic
        else:
            lesson = store.get_lesson(lesson_id)
            topic = lesson.title
    return topic, day


def _build_section_filename(topic: str, day: int, section_index: int, section_type: str, ext: str = ".wav") -> str:
    """Build a context-rich section filename: {Topic}_Day{DD}_{NN}_{Title}{ext}."""
    safe_topic = _sanitize_filename(topic)
    title = _section_title(section_type)
    safe_title = _sanitize_filename(title)
    return f"{safe_topic}_Day{day:02d}_{section_index + 1:02d}_{safe_title}{ext}"


@router.post(
    "/render",
    status_code=200,
    response_model=RenderAudioResponse,
)
async def render_audio(body: RenderAudioRequest, request: Request):
    store = request.state.content_store
    lesson = store.get_lesson(body.lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")

    try:
        return await render_lesson_audio(
            store=store,
            renderer=request.app.state.renderer,
            audio_dir=request.app.state.audio_dir,
            lesson_id=body.lesson_id,
            lesson=lesson,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


@router.post("/render-estimate", status_code=200, response_model=RenderEstimateResponse)
async def estimate_lesson_rerender(body: LessonSectionSelection, request: Request):
    """What re-rendering the chosen sections would cost (tunatale-9paa)."""
    lesson = request.state.content_store.get_lesson(body.lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    return rerender.estimate(lesson, body.section_types)


@router.post("/rerender", status_code=200, response_model=RenderAudioResponse)
async def rerender_lesson(body: LessonSectionSelection, request: Request):
    """Re-render the whole lesson, or only the chosen sections (tunatale-9paa)."""
    lesson = request.state.content_store.get_lesson(body.lesson_id)
    if lesson is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    return await rerender.rerender(
        request,
        body.lesson_id,
        lesson,
        body.section_types,
        app_state.lesson_renders(request.app),
        "A render is already in progress for this lesson",
    )


def _with_spellings(cues: list[dict], spellings: dict[str, str]) -> list[dict]:
    """*cues* with each drill cue's ``written`` beside its ``text``: the text stays the spoken one (tunatale-h0q3.82)."""
    return [
        {**c, "written": spellings[c["text"]]}
        if c.get("section_type") == "affix_drill" and c["text"] in spellings
        else c
        for c in cues
    ]


def _with_english(cues: list[dict], instructions: dict[str, str]) -> list[dict]:
    """*cues* with the English of each instruction the narrator says in the lesson's language (tunatale-h0q3.16)."""
    return [
        {**c, "english": instructions[c["text"]]} if c["role"] == "narrator" and c["text"] in instructions else c
        for c in cues
    ]


def _stored_section(lesson: Lesson | None, index: int, section_type: str) -> Section | None:
    """The lesson's section at *index*, if it is still the one this audio row was rendered from."""
    sections = lesson.sections if lesson is not None else []
    if index < len(sections) and sections[index].section_type.value == section_type:
        return sections[index]
    return None


@router.get("/lesson/{lesson_id}", status_code=200, response_model=GetLessonAudioResponse)
async def get_lesson_audio(lesson_id: str, request: Request):
    """Return the audio file list for a lesson (full + sections) without re-rendering."""
    store = request.state.content_store
    rows = store.list_audio_files_for_lesson(lesson_id)
    if not rows:
        raise HTTPException(status_code=404, detail="No audio found for this lesson")

    full_row = next((r for r in rows if r["section_index"] is None), None)
    if full_row is None:
        raise HTTPException(status_code=404, detail="Full lesson audio not found")

    section_rows = [r for r in rows if r["section_index"] is not None]

    lesson = store.get_readable_content(lesson_id)
    spellings = story_drill_spellings(lesson_story(lesson)) if lesson is not None else {}

    instructions = ((lesson.generation_metadata or {}) if lesson is not None else {}).get("instructions", {})

    def shown(raw: str) -> list[dict]:
        return _with_english(_with_spellings(json.loads(raw), spellings), instructions)

    sections = []
    for r in section_rows:
        section_type_str = r["section_type"] or ""
        title = _section_title(section_type_str)
        section_cues = shown(r["cues_json"]) if r["cues_json"] else None
        sections.append(
            {
                "audio_id": r["id"],
                "section_index": r["section_index"],
                "section_type": section_type_str,
                "title": title,
                "cues": section_cues,
                **take_role_fields(_stored_section(lesson, r["section_index"], section_type_str)),
            }
        )

    cues: list | None = None
    raw = full_row.get("cues_json")
    if raw is not None:
        cues = shown(raw)

    return {
        "audio_id": full_row["id"],
        "lesson_id": lesson_id,
        "sections": sections,
        "cues": cues,
        "role_rotation_offset": role_rotation_offset(lesson),
    }


@router.get(
    "/lesson/{lesson_id}/zip",
    status_code=200,
    response_class=Response,
    responses={200: {"content": {"application/zip": {}}}},
)
async def download_lesson_zip(lesson_id: str, request: Request):
    """Return a ZIP of all section WAVs for a lesson with context-rich filenames."""
    rows: list[dict] = []
    for store in _stores_to_search(request):
        rows = store.list_audio_files_for_lesson(lesson_id)
        if rows:
            break
    # A full-lesson row with NO file is the normal shape of a lesson rendered
    # since tunatale-guzo.3: the row keeps the timeline, the concatenation is
    # not encoded. It is dropped here, and with it the `_00_Full` member — a
    # legacy row that still has its file is zipped exactly as before.
    full_row = next((r for r in rows if r["section_index"] is None and r["file_path"]), None)
    section_rows = [r for r in rows if r["section_index"] is not None]

    if not section_rows:
        raise HTTPException(status_code=404, detail="No section audio files found for this lesson")

    # Validate all files exist before building the ZIP. Resolved the same way
    # as the single-file endpoint — a DB moved between machines records paths
    # that are correct for where they were WRITTEN, not for where they are read.
    all_rows = ([full_row] if full_row else []) + section_rows
    resolved = {id(r): resolve_audio_path(r["file_path"]) for r in all_rows}
    for r in all_rows:
        if not resolved[id(r)].exists():
            raise HTTPException(status_code=404, detail=f"Audio file missing: {r['file_path']}")

    topic, day = _resolve_topic_day(store, lesson_id)
    safe_topic = _sanitize_filename(topic)

    # Build ZIP in memory: full lesson file first (sorts as _00_), then sections
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_STORED) as zf:
        if full_row:
            full_ext = Path(full_row["file_path"]).suffix or ".wav"
            full_filename = f"{safe_topic}_Day{day:02d}_00_Full{full_ext}"
            zf.write(resolved[id(full_row)], arcname=full_filename)
        for r in sorted(section_rows, key=lambda x: x["section_index"]):
            ext = Path(r["file_path"]).suffix or ".wav"
            filename = _build_section_filename(topic, day, r["section_index"], r["section_type"] or "", ext)
            zf.write(resolved[id(r)], arcname=filename)

    zip_name = f"{_sanitize_filename(topic)}_Day{day:02d}.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{zip_name}"'},
    )


@router.get(
    "/{audio_id}",
    status_code=200,
    response_class=FileResponse,
    # Concrete type is per-file (EXT_MEDIA_TYPE: audio/ogg, audio/mp4,
    # audio/mpeg, audio/wav), so the schema documents the generic binary type.
    responses={200: {"content": {"application/octet-stream": {}}}},
)
async def get_audio(audio_id: str, request: Request):
    for store in _stores_to_search(request):
        row = store.get_audio_file_row(audio_id)
        if row is not None:
            break
    else:
        raise HTTPException(status_code=404, detail="Audio not found")

    # A full-lesson row with no file is served as missing, not as a crash:
    # `Path(None)` is a TypeError, and the row exists to carry the timeline,
    # not to be downloaded. Same 404 a genuinely absent file gets, because
    # from this endpoint's point of view the two are the same fact.
    if row["file_path"] is None:
        raise HTTPException(status_code=404, detail="Audio file missing")

    # Resolved, not taken literally: the recorded string may name another
    # machine's home directory or a CWD this process does not have. See
    # app/audio/paths.py — the existence check below is unchanged, so a render
    # that is genuinely absent still 404s.
    path = resolve_audio_path(row["file_path"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="Audio file missing")

    # Build a friendly download filename with curriculum context
    lesson_id = row["lesson_id"]
    topic, day = _resolve_topic_day(store, lesson_id)

    # Derive extension + media type from the actual stored file, so pre-existing
    # WAV files and newly-rendered compressed files both serve correctly.
    ext = path.suffix or ".wav"
    media_type = EXT_MEDIA_TYPE.get(ext, "application/octet-stream")

    if row["section_index"] is not None:
        filename = _build_section_filename(topic, day, row["section_index"], row["section_type"] or "", ext)
    else:
        filename = f"{_sanitize_filename(topic)}_Day{day:02d}_full{ext}"

    return FileResponse(
        str(path),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
