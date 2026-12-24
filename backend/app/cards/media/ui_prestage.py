"""Fetch the next study day's UI-label cards' media before the sync that makes them (tunatale-xnv9.14).

``release_ui_cards`` adds up to three label cards a study day, and ``sync_create_new``
mints them in the same sync, so nothing could be ready: 18 of 56 live syncs spent
14-108 s there while the learner waited. This pass runs after a sync. It asks the
release, as a dry run dated the next study day, which cards are coming, and fetches
each one's picture and sound.

**The cards themselves stay unmade.** The release day, the front position and the
daily budget are the release's business, so an early row would change what the learner
meets. TT's media rows need a row to hang on; what is fetched here waits instead under
the card's guid (``HELD_KEY`` in the state cache, the files in the media dir), and the
mint reads it with :func:`held_media` where it would have asked the network. Every
guard of the mint still runs on it, the shared-picture check included.

A card is held only when both halves have an answer. Anything else (a failed fetch, an
edited list, a lost file) leaves no hold, and the mint fetches as it always did.

Like the other pre-stages it never opens the Anki collection.
"""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from typing import Any, NamedTuple

from app.cards.drawn_picture import drawn_picture
from app.common.guid import compute_guid
from app.languages import get_ui_cards_path
from app.srs.anki_mirror.rollover import anki_today
from app.srs.ui_cards import UiCard, load_ui_cards, release_ui_cards

from .audio_prestage import mint_audio_mode
from .pipeline import MediaResult
from .prestage import MAX_FAILURE_REASONS, _failure_reason, write_pass_summary
from .vocab_media import (
    audio_filename,
    image_filename,
    image_no_other_card_holds,
    read_picture,
    taken_by_another,
    write_media_file,
)

logger = logging.getLogger(__name__)

#: The state-cache key: ``{guid: entry}``, pruned to the coming cards by every pass.
HELD_KEY = "held_ui_media"

#: Image outcomes that are about the word, so asking again would answer the same.
_IMAGE_ANSWERS = frozenset({"no_results", "skipped"})

#: Stands in for the collocation id of a card with no row yet: excludes no card from
#: the shared-picture check.
_NO_ROW = -1

#: DBs with a pass in flight, by ``id``, as in ``audio_prestage``: two quick syncs
#: would otherwise fetch the same three cards twice.
_RUNNING: set[int] = set()


class UiPreStageReport(NamedTuple):
    """What one pass did: cards coming, cards held afterwards, fetched now, left to the sync."""

    planned: int = 0
    held: int = 0
    fetched: int = 0
    missed: int = 0
    skipped_busy: bool = False
    failures: tuple[str, ...] = ()


class _Coming(NamedTuple):
    guid: str
    text: str
    english: str
    disambig: str
    source_sentence: str
    grammar: str
    coll_id: int
    wants_audio: bool
    wants_image: bool


def _read_hold(db: Any) -> dict[str, dict]:
    row = db.get_anki_state_cache(HELD_KEY)
    return json.loads(row[0]) if row is not None else {}


def _load(entry: dict | None, english: str) -> MediaResult | None:
    """*entry* as the fetch result it was, or None when it is for another gloss or a file is gone."""
    if entry is None or entry["english"] != english:
        return None
    try:
        audio, image = (read_picture(name) if name else None for name in (entry["audio_file"], entry["image_file"]))
    except FileNotFoundError:
        return None
    return MediaResult(audio_bytes=audio, image_bytes=image, **entry["result"])


def held_media(db: Any, guid: str, english: str) -> MediaResult | None:
    """What this pass fetched for the card *guid* glossed *english*, or None: fetch it now."""
    return _load(_read_hold(db).get(guid), english)


def _coming(db: Any, cards: list[UiCard], language_code: str, day: date) -> list[_Coming]:
    """The cards the release will bring in on *day* whose media the sync would have to fetch."""
    release = release_ui_cards(db, cards, language_code=language_code, today=day, dry_run=True)
    added = set(release.added)
    out = [
        _Coming(
            compute_guid(c.text, language_code, c.disambig), c.text, c.english, c.disambig, "", "", _NO_ROW, True, True
        )
        for c in cards
        if c.key in added
    ]
    for coll_id in release.moved:
        _, item, _ = db.get_collocation_by_id(coll_id)
        if item.anki_note_id is not None:
            continue  # already in Anki: the sync only moves it, and fetches nothing
        unit = item.syntactic_unit
        wants_audio = db.get_audio_filename(coll_id) is None
        wants_image = db.get_image_filename(coll_id) is None
        if wants_audio or wants_image:
            out.append(
                _Coming(
                    item.guid,
                    unit.text,
                    unit.translation,
                    unit.disambig_key or "",
                    unit.source_sentence or "",
                    unit.grammar or "",
                    coll_id,
                    wants_audio,
                    wants_image,
                )
            )
    return out


async def _fetch(
    db: Any, media_fn: Any, card: _Coming, language_code: str, used_image_urls: set[str]
) -> MediaResult | None:
    """Ask for what the mint would ask for. None when either half has no answer yet."""
    audio_mode = mint_audio_mode(language_code) if card.wants_audio else "none"
    # A drawn word's picture is made at the mint, from no request at all.
    wants_image = card.wants_image and drawn_picture(card.text, language_code, card.english, card.disambig) is None

    async def ask(audio: str) -> Any:
        return await media_fn(
            card.text,
            card.english,
            source_sentence=card.source_sentence,
            grammar=card.grammar,
            used_image_urls=used_image_urls,
            image_taken=taken_by_another(db, card.coll_id),
            skip_image=not wants_image,
            audio=audio,
        )

    media = await ask(audio_mode)
    # Forvo alone is an answer either way: the audio pre-stage renders the rest.
    if audio_mode == "full" and media.audio_bytes is None:
        return None
    if media.image_bytes is None:
        return media if media.image_status in _IMAGE_ANSWERS else None
    image, _owner = await image_no_other_card_holds(
        db, card.coll_id, media, used_image_urls=used_image_urls, refetch=lambda: ask("none")
    )
    if image is None:
        return None
    return MediaResult(
        audio_bytes=media.audio_bytes,
        audio_source=media.audio_source,
        image_bytes=image.image_bytes,
        image_ext=image.image_ext,
        image_url=image.image_url,
        image_status=image.image_status,
        image_source=image.image_source,
    )


def _store(card: _Coming, media: MediaResult, language_code: str) -> dict:
    """Write *media*'s files under the names the mint will give them; return the hold's entry."""
    audio_file = image_file = None
    if media.audio_bytes is not None:
        audio_file = audio_filename(card.text, media.audio_source, language_code, media.audio_bytes)
        write_media_file(audio_file, media.audio_bytes)
    if media.image_bytes is not None:
        image_file = image_filename(card.english, media.image_bytes, media.image_ext, source=media.image_source)
        write_media_file(image_file, media.image_bytes)
    return {
        "english": card.english,
        "audio_file": audio_file,
        "image_file": image_file,
        "result": {
            "audio_source": media.audio_source,
            "image_ext": media.image_ext,
            "image_url": media.image_url,
            "image_status": media.image_status,
            "image_source": media.image_source,
        },
    }


async def prestage_ui_cards(
    db: Any,
    media_fn: Any,
    *,
    language_code: str,
    cards: list[UiCard] | None = None,
    today: date | None = None,
) -> UiPreStageReport:
    """Hold the media of the label cards the study day after *today* will bring in.

    *media_fn* is the generator the sync itself uses. *cards* defaults to the
    language's registered list; a language with none does nothing.
    """
    if cards is None:
        path = get_ui_cards_path(language_code)
        if path is None:
            return UiPreStageReport()
        cards = load_ui_cards(path)
    if id(db) in _RUNNING:
        return UiPreStageReport(skipped_busy=True)
    _RUNNING.add(id(db))
    try:
        day = (today or anki_today()) + timedelta(days=1)
        report = await _run_pass(db, media_fn, language_code, _coming(db, cards, language_code, day))
    finally:
        _RUNNING.discard(id(db))
    line = (
        f"PRESTAGE_UI_CARDS planned={report.planned} held={report.held} fetched={report.fetched} missed={report.missed}"
    )
    if report.failures:
        line += " failures=" + " | ".join(report.failures)
    write_pass_summary(logger, line)
    return report


async def _run_pass(db: Any, media_fn: Any, language_code: str, coming: list[_Coming]) -> UiPreStageReport:
    before = _read_hold(db)
    hold = {c.guid: before[c.guid] for c in coming if _load(before.get(c.guid), c.english) is not None}
    used_image_urls = {e["result"]["image_url"] for e in hold.values() if e["result"]["image_url"]}
    fetched = missed = 0
    failures: list[str] = []
    # One at a time: three cards, nobody waiting, and each must see the pictures the
    # ones before it took.
    for card in coming:
        if card.guid in hold:
            continue
        try:
            media = await _fetch(db, media_fn, card, language_code, used_image_urls)
        except Exception as exc:  # noqa: BLE001 — one bad fetch must not cost the others
            missed += 1
            reason = _failure_reason(exc)
            if reason not in failures:
                failures.append(reason)
            continue
        if media is None:
            missed += 1
            continue
        hold[card.guid] = _store(card, media, language_code)
        fetched += 1
    if hold != before:
        db.set_anki_state_cache(HELD_KEY, json.dumps(hold, ensure_ascii=False))
    return UiPreStageReport(
        planned=len(coming),
        held=len(hold),
        fetched=fetched,
        missed=missed,
        failures=tuple(failures[:MAX_FAILURE_REASONS]),
    )
