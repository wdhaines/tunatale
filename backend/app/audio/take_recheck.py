"""Hear the takes no check could hear, and replace the bad ones (tunatale-bcrf).

``unchecked_takes`` is the list; this works it off on a machine that has the
models. Each stored clip is put to the checks a fresh one would be
(``GeminiTTSService.hear``), which costs nothing. One that fails is drawn again
under the normal rules (re-draws, keep-the-best, the gave-up bead), but only when
the dearest outcome for the whole list fits the caller's *max_usd*: over it
nothing is drawn, and the bad takes stay listed for a run that allows more.

Where a new take goes: a lesson's clip to its place in the TTS cache, and every
lesson that plays it is rendered again; a card's to the media row that held the
old one, in every learner's deck, flagged ``audio`` for the next sync. The old
cache file is moved to ``tts-cache-rerolled`` beside the cache, as
``scripts/reroll_tts_clip.py`` does.
"""

from __future__ import annotations

import asyncio
import logging
import re
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from app.audio.model_pin import card_set_gemini_model, effective_gemini_model, pinned_model
from app.audio.render_cost import lesson_gemini_files, price_gemini_request
from app.audio.take_check import TAKE_CHECK_REROLLS
from app.audio.tts_router import RoutingTTSService
from app.audio.unchecked_takes import UncheckedTake, UncheckedTakes, sha256
from app.languages import get_take_check_for_tts_locale, get_tts_locale, get_tts_voice
from app.models.lesson import Lesson
from app.srs.database import SRSDatabase
from app.storage.store import ContentStore

logger = logging.getLogger(__name__)

_REROLLED = "tts-cache-rerolled"
_CONTENT_NAME = re.compile(r"_[0-9a-f]{8}$")


@dataclass(frozen=True)
class Deck:
    """One learner's decks and lessons in one language."""

    code: str
    srs_db: SRSDatabase
    store: ContentStore
    owner: bool


@dataclass
class FailedTake:
    text: str
    lesson: str | None
    failures: list[str]
    redrawn: bool = False


@dataclass
class RecheckReport:
    waiting: int = 0
    passed: int = 0
    gone: int = 0  # nothing plays the take any more
    unheard: int = 0  # a model was missing here too: still listed
    failed: list[FailedTake] = field(default_factory=list)
    max_usd: float = 0.0  # what drawing every failed take again costs at most
    cards: int = 0  # media rows given a new clip
    languages: list[str] = field(default_factory=list)  # the owner's decks with a card to sync
    lessons: list[str] = field(default_factory=list)
    lessons_not_rendered: list[str] = field(default_factory=list)


@dataclass
class _Clip:
    """One piece of a listed take, where it was found."""

    audio: bytes
    cached: Path | None
    rows: list[tuple[Deck, dict[str, Any]]]


def _read(path: Path, shas: list[str]) -> bytes | None:
    """*path*'s bytes if they are still the take listed, else None: a clip drawn since is not it."""
    audio = path.read_bytes() if path.is_file() else None
    return audio if audio is not None and sha256(audio) in shas else None


def _find(take: UncheckedTake, decks: list[Deck], cache_dir: Path, media_dir: Path) -> list[_Clip] | None:
    """Every piece of *take* with the places that play it, or None when a piece is nowhere."""
    clips = []
    for piece in take.pieces:
        shas = [s for s in piece["shas"] if s]
        cached = cache_dir / piece["file"] if piece["file"] else None
        audio = _read(cached, shas) if cached is not None else None
        if audio is None:
            cached = None
        rows = [(deck, row) for deck in decks for sha in shas for row in deck.srs_db.list_media_by_sha256(sha)]
        for _deck, row in rows:
            audio = audio if audio is not None else _read(media_dir / row["filename"], shas)
        if audio is None:
            return None
        clips.append(_Clip(audio, cached, rows))
    return clips


async def _draw(tts: RoutingTTSService, take: UncheckedTake, clips: list[_Clip]) -> list[bytes]:
    """A fresh take of *take*'s request, one clip per piece, under the normal rules."""
    with tempfile.TemporaryDirectory() as tmp, pinned_model(take.model, take.lesson or "an unchecked take"):
        out = Path(tmp) / "take.mp3"
        arguments = {k: v for k, v in take.request.items() if k != "text"}
        audios = []
        for i in range(len(clips)):
            if "ladder" in arguments:
                arguments["ladder_index"] = i
            await tts.synthesize(take.text, take.voice_id, out, **arguments)
            audios.append(out.read_bytes())
        return audios


def _aside(path: Path, cache_dir: Path) -> Path:
    """Move a replaced clip beside the cache, as the re-roll script does: it is the way back."""
    folder = cache_dir.parent / _REROLLED
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / path.name
    if target.exists():
        target = folder / f"{path.stem}.{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}{path.suffix}"
    path.rename(target)
    return target


def _replace_rows(
    take: UncheckedTake,
    piece: dict[str, Any],
    clip: _Clip,
    audio: bytes,
    normalize: Callable[[bytes], bytes],
    cache_dir: Path,
    media_dir: Path,
) -> None:
    """Give every card that plays *clip* the new *audio*, as each stores it (its loudness set, or the lesson's own)."""
    stored = {piece["shas"][0]: audio}
    if take.normalized and any(row["sha256"] == piece["shas"][1] for _d, row in clip.rows):
        stored[piece["shas"][1]] = normalize(audio)
    for deck, row in clip.rows:
        data = stored[row["sha256"]]
        digest = sha256(data)
        old = media_dir / row["filename"]
        name = f"{_CONTENT_NAME.sub('', old.stem)}_{digest[:8]}.mp3"
        (media_dir / name).write_bytes(data)
        deck.srs_db.replace_media_file(row["id"], filename=name, sha256=digest, size_bytes=len(data))
        deck.srs_db.add_dirty_field_by_id(row["collocation_id"], "audio")
        if not _CONTENT_NAME.search(old.stem) and old.exists():
            # A clip named by its request (a cloze's, a lesson take's) is what the next card asking for it
            # would be given. One named by its bytes is asked for by no one else, and a report may play it.
            _aside(old, cache_dir)


async def recheck(
    log: UncheckedTakes,
    tts: RoutingTTSService,
    decks: list[Deck],
    *,
    cache_dir: Path,
    media_dir: Path,
    max_usd: float,
    render_lesson: Callable[[Deck, str, Lesson], Awaitable[Any]],
    normalize: Callable[[bytes], bytes],
) -> RecheckReport:
    """Hear every listed take; clear the good, replace the bad when *max_usd* covers the dearest outcome."""
    takes = log.all()
    report = RecheckReport(waiting=len(takes))
    bad: list[tuple[UncheckedTake, list[_Clip], FailedTake]] = []
    for take in takes:
        clips = await asyncio.to_thread(_find, take, decks, cache_dir, media_dir)
        if clips is None:
            report.gone += 1
            log.remove(take)
            continue
        failures, unheard = await tts.hear([c.audio for c in clips], take.voice_id, take.model, take.request)
        if unheard:
            report.unheard += 1
        elif failures:
            bad.append((take, clips, FailedTake(take.text, take.lesson, failures)))
        else:
            report.passed += 1
            log.remove(take)
    report.failed = [failed for _t, _c, failed in bad]
    report.max_usd = sum(
        price_gemini_request(t.voice_id, t.model, t.request) * (1 + TAKE_CHECK_REROLLS) for t, _c, _f in bad
    )
    if report.max_usd > max_usd:
        return report

    replaced: set[str] = set()
    # Cached clips first: a card's word asked for next may be the same request, and is then given the new take.
    for take, clips, failed in sorted(bad, key=lambda b: b[1][0].cached is None):
        moved = [(_aside(c.cached, cache_dir), c.cached) for c in clips if c.cached is not None]
        try:
            audios = await _draw(tts, take, clips)
        except Exception as exc:  # noqa: BLE001 — one failed draw must not cost the others
            for aside, home in moved:
                aside.rename(home)
            logger.warning("UNCHECKED_TAKE_REDRAW_FAILED %r: %s", take.text, exc)
            continue
        for piece, clip, audio in zip(take.pieces, clips, audios, strict=True):
            await asyncio.to_thread(_replace_rows, take, piece, clip, audio, normalize, cache_dir, media_dir)
            report.cards += len(clip.rows)
            changed = [d.code for d, _row in clip.rows if d.owner]
            report.languages = list(dict.fromkeys(report.languages + changed))
        replaced |= {home.name for _aside_path, home in moved}
        failed.redrawn = True
        log.remove(take)
    if replaced:
        await _render_lessons(decks, replaced, cache_dir, render_lesson, report)
    return report


async def _render_lessons(
    decks: list[Deck],
    replaced: set[str],
    cache_dir: Path,
    render_lesson: Callable[[Deck, str, Lesson], Awaitable[Any]],
    report: RecheckReport,
) -> None:
    """Render again each lesson whose stored audio was joined from a replaced clip; every other clip is a hit."""
    for deck in decks:
        lessons = {lesson_id: lesson for lesson_id, _c, _d, lesson in deck.store.list_lessons()}
        for lesson_id in deck.store.lesson_ids_with_audio(list(lessons)):
            lesson = lessons[lesson_id]
            plays = await asyncio.to_thread(partial(lesson_gemini_files, lesson, cache_dir=cache_dir))
            if not plays & replaced:
                continue
            try:
                await render_lesson(deck, lesson_id, lesson)
            except Exception as exc:  # noqa: BLE001 — the take is replaced; name the lesson and go on
                logger.warning("UNCHECKED_TAKE_LESSON_NOT_RENDERED %r: %s", lesson.title, exc)
                report.lessons_not_rendered.append(lesson.title)
            else:
                report.lessons.append(lesson.title)


def backfill(log: UncheckedTakes, decks: list[Deck], since: str) -> int:
    """List the word clips stored since *since* (UTC, ``YYYY-MM-DD HH:MM:SS``); return how many were new.

    For takes drawn where the checks could not run before the list existed: each
    card's request is built again as the card pipeline builds it. Listing a take
    that was checked after all costs only another hearing.
    """
    from app.cards.media.pipeline import card_word_request

    known = {sha for take in log.all() for piece in take.pieces for sha in piece["shas"]}
    added = 0
    for deck in decks:
        if get_take_check_for_tts_locale(get_tts_locale(deck.code) or "") is None:
            continue
        for row in deck.srs_db.list_word_tts_since(since):
            if row["sha256"] in known:
                continue
            _id, item, _lang = deck.srs_db.get_collocation_by_id(row["collocation_id"])  # type: ignore[misc]
            unit = item.syntactic_unit
            request = card_word_request(unit.text, deck.code, unit.translation)
            card_set = unit.source_lesson_id
            model = card_set_gemini_model(deck.store, card_set) if card_set else None
            log.add(
                UncheckedTake(
                    pieces=[{"shas": ["", row["sha256"]], "file": None}],
                    voice_id=get_tts_voice(deck.code),
                    model=effective_gemini_model(model),
                    lesson=card_set,
                    text=request["text"],
                    request={k: v for k, v in request.items() if v is not None},
                    at=row["created_at"].replace(" ", "T") + "+00:00",
                )
            )
            known.add(row["sha256"])
            added += 1
    return added
