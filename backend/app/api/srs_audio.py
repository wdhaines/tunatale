"""The Review card's 'Sounds wrong?' report: label a card's word take, draw a new one, keep one (tunatale-n4hj).

Three steps, each its own request, because the middle one takes seconds:

1. ``POST /items/{id}/audio-reports`` saves what the learner heard wrong against
   the take the card plays (or, after 'Still wrong, again', against the take
   they just rejected). Nothing on the card changes.
2. ``POST /audio-reports/{id}/draw`` draws a candidate: the app's voice, through
   the same prompt and take checks the card pipeline uses, or the word's next
   Forvo speaker. The file is written to the media dir but is on no card, so no
   sync carries it anywhere.
3. ``POST /audio-reports/{id}/verdict`` records the learner's call. ``keep_new``
   swaps the card's word audio and flags the note's audio field, so the one sync
   path (``run_full_sync``) pushes it like any other audio change. The old file
   is never deleted: it is the labelled take.

Owner decisions on the mockup, 2026-12-04: the bead's comments.
"""

from __future__ import annotations

import hashlib
from functools import partial
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.models import AudioCandidateResponse, AudioReportCreatedResponse, AudioVerdictResponse
from app.cards.media import vocab_media
from app.cards.media.forvo import ForvoOutcome, ForvoResult, fetch_forvo_pronunciation
from app.cards.media.normalize import normalize_audio
from app.cards.media.pipeline import fetch_card_media

router = APIRouter(prefix="/api/srs", tags=["srs-audio"])

#: What the learner can say happened. The first four are the app voice's faults the
#: take checks look for; the next two are a recording's. Stored as given.
Label = Literal["stress", "sound", "twice", "english", "wrong_word", "bad_recording", "other"]
_WORD_AUDIO_KINDS = ("audio_forvo", "audio_tts")


class CardTakeSource:
    """Where a new take comes from. The network boundary: tests replace it via ``get_take_source``."""

    def __init__(self, fetch=fetch_card_media, forvo=fetch_forvo_pronunciation, normalize=normalize_audio) -> None:
        self._fetch = fetch
        self._forvo = forvo
        self._normalize = normalize

    async def app_voice(self, word: str, language_code: str) -> bytes | None:
        """A fresh take in the card's voice: the card pipeline's own TTS half (stress prompt, take checks,
        loudness), never Forvo and never an image. Card-word TTS is not cached, so every call is a new draw."""
        media = await self._fetch(
            word,
            "",
            pixabay_key="",
            language_code=language_code,
            forvo_enabled=False,
            audio="full",
            want_image=False,
        )
        return media.audio_bytes

    async def forvo_speaker(self, word: str, language_code: str, index: int) -> ForvoResult:
        """The word's *index*-th Forvo speaker, loudness-normalized as the pipeline stores a recording."""
        result = await anyio.to_thread.run_sync(partial(self._forvo, word, language_code=language_code, index=index))
        if result.outcome is not ForvoOutcome.FOUND or result.audio is None:
            return result
        audio = await anyio.to_thread.run_sync(self._normalize, result.audio)
        return ForvoResult(ForvoOutcome.FOUND, audio=audio)


def get_take_source() -> CardTakeSource:
    return CardTakeSource()


class _ReportBody(BaseModel):
    letters: list[int] = Field(default_factory=list)
    what: list[Label] = Field(default_factory=list)
    heard: str = ""
    previous_report_id: int | None = None


class _DrawBody(BaseModel):
    source: Literal["tts", "forvo"]


class _VerdictBody(BaseModel):
    verdict: Literal["keep_new", "keep_old", "again"]


def _word_card(db, item_id: int):
    found = db.get_collocation_by_id(item_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Item not found")
    coll_id, item, lang = found
    if item.syntactic_unit.card_type != "vocab":
        raise HTTPException(status_code=409, detail="Only a word card's audio can be reported")
    return coll_id, item, lang


def _open_report(db, report_id: int):
    report = db.get_audio_report(report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    if report.verdict is not None:
        raise HTTPException(status_code=409, detail="This report is already decided")
    return report


def _media_url(filename: str | None) -> str | None:
    return f"/api/srs/media/{filename}" if filename else None


@router.post("/items/{item_id}/audio-reports", status_code=201, response_model=AudioReportCreatedResponse)
async def report_audio(item_id: int, body: _ReportBody, request: Request):
    db = request.state.srs_db
    coll_id, item, _lang = _word_card(db, item_id)
    word = item.syntactic_unit.text
    if any(not 0 <= i < len(word) for i in body.letters):
        raise HTTPException(status_code=422, detail=f"A letter index is outside {word!r}")
    reported = db.get_audio_filename(coll_id)
    if body.previous_report_id is not None:
        previous = db.get_audio_report(body.previous_report_id)
        if previous is None or previous.collocation_id != coll_id:
            raise HTTPException(status_code=409, detail="The previous report is not this card's")
        reported = previous.candidate_filename
    report_id = db.add_audio_report(
        coll_id, word=word, reported_filename=reported, letters=body.letters, what=list(body.what), heard=body.heard
    )
    return {"id": report_id}


@router.post("/audio-reports/{report_id}/draw", status_code=200, response_model=AudioCandidateResponse)
async def draw_take(
    report_id: int, body: _DrawBody, request: Request, takes: Annotated[CardTakeSource, Depends(get_take_source)]
):
    db = request.state.srs_db
    report = _open_report(db, report_id)
    _coll_id, _item, lang = _word_card(db, report.collocation_id)
    forvo_index: int | None = None
    if body.source == "forvo":
        forvo_index = db.highest_forvo_index_tried(report.collocation_id) + 1
        result = await takes.forvo_speaker(report.word, lang, forvo_index)
        if result.is_failure:
            raise HTTPException(status_code=502, detail=f"Forvo did not answer: {result.detail}")
        if result.audio is None:
            raise HTTPException(status_code=409, detail="no_other_speaker")
        audio = result.audio
    else:
        voiced = await takes.app_voice(report.word, lang)
        if voiced is None:
            raise HTTPException(status_code=502, detail="The voice returned no take; see the warnings log")
        audio = voiced
    # Hash-suffixed like every card clip the pipeline writes: a new take never
    # overwrites a file another card or learner still plays.
    prefix = lang if body.source == "forvo" else "tts"
    filename = f"{vocab_media.safe_stem(report.word, prefix)}_{hashlib.sha256(audio).hexdigest()[:8]}.mp3"
    vocab_media.write_media_file(filename, audio)
    db.set_audio_report_candidate(report_id, filename=filename, source=body.source, forvo_index=forvo_index)
    return {"candidate_url": _media_url(filename), "candidate_source": body.source}


@router.post("/audio-reports/{report_id}/verdict", status_code=200, response_model=AudioVerdictResponse)
async def decide_take(report_id: int, body: _VerdictBody, request: Request):
    db = request.state.srs_db
    report = _open_report(db, report_id)
    coll_id = report.collocation_id
    if body.verdict == "keep_new":
        if report.candidate_filename is None:
            raise HTTPException(status_code=409, detail="No new take has been drawn")
        _word_card(db, coll_id)
        for kind in _WORD_AUDIO_KINDS:
            db.delete_all_media_for_kind(coll_id, kind)
        vocab_media.record_media_file(db, coll_id, f"audio_{report.candidate_source}", report.candidate_filename)
        db.add_dirty_field_by_id(coll_id, "audio")
    db.set_audio_report_verdict(report_id, body.verdict)
    return {"audio_url": _media_url(db.get_audio_filename(coll_id)), "audio_source": db.get_audio_source(coll_id)}
