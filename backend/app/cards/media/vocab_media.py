"""Generate + store vocab-card media (image + word audio) into TunaTale at
card-creation time.

The card-adding endpoints (``POST /items``, a Grade Save, the base-card and
key-phrase paths) create a collocation and then call ``generate_vocab_media`` so
the card is complete in ``/review`` immediately — image and word audio — without
waiting for a sync. Historically this media was fetched only inside
``sync_create_new``; a freshly-added vocab card therefore rendered blank until
its first sync (the nasvidenje report).

``sync_create_new`` now *reuses* whatever this stores (it attaches the existing
TT media to the Anki note instead of re-fetching), so a card ends up with
exactly one Pixabay image whether it was completed at add time or at sync. The
filename conventions here are kept byte-identical to the sync fetch path so the
two never diverge.

This module writes only to TT's media table + the frontend media dir
(``backend/media``, served at ``/api/srs/media/{filename}``). The Anki note is
populated later by sync from these same bytes.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, NamedTuple

import anyio

from app.cards.banded_picture import banded_filename, banded_svg
from app.cards.drawn_picture import drawn_picture
from app.config import settings

from .fingerprint import image_fingerprint, near_copy
from .pipeline import fetch_card_media
from .query_llm import generate_image_query

logger = logging.getLogger(__name__)

# The frontend serves this dir at /api/srs/media/{filename}. One setting shared
# with app.api.srs / app.plugins.anki_sync.sync / app.audio.cloze_tts — these were
# four independent __file__ walks (parent x3 and x4, from different depths) that
# all happened to land on backend/media. See Settings.media_dir.
_MEDIA_DIR = settings.media_dir


def safe_stem(word: str, prefix: str) -> str:
    """Sanitize word for use as a media filename stem: keep letters/digits/underscores."""
    sanitized = re.sub(r"[^\w\s]", "", word).replace(" ", "_")
    return f"{prefix}_{sanitized}"


def audio_filename(word: str, source: str | None, language_code: str, data: bytes) -> str:
    """A fetched clip's filename: ``<language>_<word>.mp3`` for a Forvo recording,
    ``tts_<word>_<digest8>.mp3`` for a render.

    One media dir serves every language and learner. A render named by its word
    alone was one file for Tagalog's and Cebuano's 'gusto', and the second voice
    replaced the first (tunatale-xj83); the digest is the pre-stage's own rule
    (``audio_prestage``). A Forvo name already carries its language.
    """
    if source == "forvo":
        return f"{safe_stem(word, language_code)}.mp3"
    return f"{safe_stem(word, 'tts')}_{hashlib.sha256(data).hexdigest()[:8]}.mp3"


def image_filename(english: str, data: bytes, ext: str | None, source: str | None = None) -> str:
    """A fetched picture's filename: ``img_<gloss>_<digest8>.<ext>``.

    The digest is what keeps two cards with one English gloss from resolving to
    one file — the bare ``img_<gloss>.<ext>`` had the second write replace the
    first card's picture on disk.
    """
    prefix = "lgk" if source == "langeek" else "img"
    return f"{safe_stem(english, prefix)}_{hashlib.sha256(data).hexdigest()[:8]}.{ext or 'jpg'}"


def _drop_image_rows(db: Any, coll_id: int, kind: str) -> None:
    """Delete (coll_id, kind)'s media rows. The FILES are never deleted.

    This used to unlink each old file once no other row in *db* referenced it.
    But one media dir is shared by every language DB and every learner's DB
    (``data/users/<id>/``), and a caller holds only one of them — so "nothing
    here uses it" never meant "nothing uses it". On 2026-09-28 the Cebuano
    picture repair deleted ``img_side.jpg`` while a Slovene card still showed
    it (tunatale-ja9q). An orphaned file costs disk; a wrongly deleted one
    breaks a card nobody was touching. Reclaiming orphans, if it is ever worth
    doing, is a sweep that reads every DB, not a side effect of a swap.
    """
    db.delete_all_media_for_kind(coll_id, kind)


def write_media_file(filename: str, data: bytes) -> None:
    """Write *data* to TT's media dir as *filename*, on no card yet. Served at ``/api/srs/media/{filename}``."""
    _MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    (_MEDIA_DIR / filename).write_bytes(data)


def record_media_file(db: Any, coll_id: int, kind: str, filename: str) -> None:
    """Put a file already in the media dir on a card: the media row ``store_tt_media`` would write."""
    store_tt_media(db, coll_id, kind, filename, (_MEDIA_DIR / filename).read_bytes())


def store_tt_media(db: Any, coll_id: int, kind: str, filename: str, data: bytes) -> int:
    """Write media bytes to TT's canonical media dir and record the media row.

    The single place vocab/word media lands in TunaTale, used by both the
    add-time path here and ``sync_create_new`` (via the ``_store_tt_media``
    alias). Served by the frontend at ``/api/srs/media/{filename}``.
    """
    write_media_file(filename, data)
    return db.add_media(
        coll_id,
        kind,
        filename,
        f"media/{filename}",
        filename,
        hashlib.sha256(data).hexdigest(),
        len(data),
    )


def replace_item_image(db: Any, coll_id: int, english: str, data: bytes, ext: str, source: str | None = None) -> str:
    """Replace a card's TT image: delete old media row, store new, flag dirty.

    Returns the new filename.
    """
    filename = image_filename(english, data, ext, source=source)
    _drop_image_rows(db, coll_id, "image")
    store_tt_media(db, coll_id, "image", filename, data)
    db.add_dirty_field_by_id(coll_id, "image")
    return filename


def read_picture(filename: str) -> bytes:
    """A stored picture's bytes. Raises ``FileNotFoundError``."""
    return (_MEDIA_DIR / filename).read_bytes()


def put_band(db: Any, coll_id: int, base_filename: str, line: str) -> None:
    """Show *line* under the card's picture *base_filename*: a new file, its row, and the push (tunatale-fau0.7)."""
    picture = read_picture(base_filename)
    svg = banded_svg(picture, base_filename, line)
    _drop_image_rows(db, coll_id, "image")
    row = store_tt_media(db, coll_id, "image", banded_filename(base_filename, svg), svg)
    db.set_picture_band(row, band=line, base_filename=base_filename, base_sha256=hashlib.sha256(picture).hexdigest())
    db.add_dirty_field_by_id(coll_id, "image")


def take_off_band(db: Any, coll_id: int, base_filename: str) -> None:
    """Show the card's picture as it was before its band."""
    picture = read_picture(base_filename)
    _drop_image_rows(db, coll_id, "image")
    store_tt_media(db, coll_id, "image", base_filename, picture)
    db.add_dirty_field_by_id(coll_id, "image")


def is_langeek(media: Any) -> bool:
    """Did *media*'s picture come from LanGeek? Only those are compared by drawing."""
    return getattr(media, "image_source", None) == "langeek"


#: One fill at a time, process-wide: the pre-stage checks 5 cards at once, and each
#: used to fingerprint every unfilled drawing itself (review of #492, 2026-12-04).
_FILL_LOCK = threading.Lock()


class FillReport(NamedTuple):
    """What a fill did: drawings fingerprinted, files not found, files ffmpeg could not read."""

    filled: int
    missing: int
    unreadable: int


def fill_langeek_fingerprints(db: Any, *, media_dir: Path | None = None) -> FillReport:
    """Fingerprint every held LanGeek drawing that has none, from its file.

    The deploy runs it right after the migration that adds the column
    (``scripts/prewarm_image_fingerprints.py``), so no live path pays the first
    fill: 1,275 Norwegian drawings cost about 80 s of ffmpeg. ``image_owner``
    calls it too, for drawings stored since. Single-flight: a caller that waited
    on another's fill re-reads and finds nothing left to do.

    Only a file ffmpeg cannot read is recorded as unreadable (``''``), which is
    a verdict and not retried. A MISSING file stays NULL and is tried again: a
    run pointed at the wrong media dir once recorded every drawing as unreadable
    and silently turned the check off for good (review of #492, 2026-12-04).
    """
    root = _MEDIA_DIR if media_dir is None else media_dir
    with _FILL_LOCK:
        unfilled = [
            (i, f) for i, _coll, f, fp in db.langeek_image_fingerprints(exclude_collocation_id=-1) if fp is None
        ]
        computed: dict[int, str] = {}
        missing = 0
        for media_id, filename in unfilled:
            path = root / filename
            if not path.is_file():
                missing += 1
                continue
            computed[media_id] = image_fingerprint(path.read_bytes()) or ""
        if computed:
            db.set_media_fingerprints(computed)
    unreadable = sum(1 for fp in computed.values() if not fp)
    report = FillReport(len(computed) - unreadable, missing, unreadable)
    if computed or missing:
        logger.info("LanGeek fingerprints: %d filled, %d missing, %d unreadable", *report)
    return report


async def image_owner(db: Any, coll_id: int, data: bytes, *, langeek: bool) -> int | None:
    """Which OTHER card already shows this picture? Its collocation id, or ``None``.

    Exact bytes for any picture (``image_digest_owner``). A LanGeek drawing is
    also refused when another card shows the same drawing under other bytes:
    LanGeek re-serves one drawing for near-identical senses, and kasamtangan's
    'currently' came back as karon's 'now' on a lighter ground (tunatale-iiwm.15).
    Only LanGeek pictures are compared that way, because the threshold was
    measured on its drawings (``fingerprint`` module docstring).

    The deploy fingerprints the held drawings ahead of time
    (:func:`fill_langeek_fingerprints`); one stored since is filled here, in a
    worker thread, so ffmpeg never blocks the loop.
    """
    owner = db.image_digest_owner(hashlib.sha256(data).hexdigest(), exclude_collocation_id=coll_id)
    if owner is not None or not langeek:
        return owner
    held = db.langeek_image_fingerprints(exclude_collocation_id=coll_id)
    if not held:
        return None
    if any(fp is None for *_rest, fp in held):
        await anyio.to_thread.run_sync(fill_langeek_fingerprints, db)
        held = db.langeek_image_fingerprints(exclude_collocation_id=coll_id)
    mine = await anyio.to_thread.run_sync(image_fingerprint, data)
    return next((coll for _id, coll, _filename, fp in held if near_copy(mine, fp)), None)


def taken_by_another(db: Any, coll_id: int) -> Callable[[bytes], Awaitable[bool]]:
    """The LanGeek walk's question for *coll_id*: does another card already show this drawing?"""

    async def taken(data: bytes) -> bool:
        return await image_owner(db, coll_id, data, langeek=True) is not None

    return taken


async def image_no_other_card_holds(
    db: Any,
    coll_id: int,
    media: Any,
    *,
    used_image_urls: set[str],
    refetch: Callable[[], Awaitable[Any]],
) -> tuple[Any, int | None]:
    """Settle which fetched picture, if any, *coll_id* may store.

    Returns ``(media, owner)``. ``media`` is the fetch result whose image no
    other card holds, or ``None`` when every picture tried was a duplicate;
    ``owner`` is the collocation holding the picture refused last, or ``None``
    when nothing was refused. *media* must carry ``image_bytes``.

    Two cards must not show one photograph: a production front shows the picture
    and asks for the word, so a shared picture admits more than one right answer
    (see ``image_digest_owner``). Refusing the duplicate is half of that. The
    other half is what the pre-stage's pass 4 does, and what the add-time write
    and the sync mint lacked until tunatale-t61w: bar the URL that produced it
    and ask once more, so the pipeline's own filter hands back the NEXT hit.
    Without the retry a refusal just left the card imageless — measured
    2026-10-06 on the owner's Cebuano deck, where `anhi` "come" and `kanus-a`
    "when" were refused the pictures `bisita` and `petsa` already showed.

    *refetch* is the caller's own fetch, asked for a picture alone, and must
    search with *used_image_urls* — the set this bars the URL in. ONE retry: a
    loop would spend the free-tier budget on a query whose hits are exhausted.
    A result with no ``image_url`` is not retried at all, because there is
    nothing to bar and the same query would return the same top hit.
    """
    owner = await image_owner(db, coll_id, media.image_bytes, langeek=is_langeek(media))
    if owner is None:
        return media, None
    if not media.image_url:
        return None, owner
    used_image_urls.add(media.image_url)
    try:
        retry = await refetch()
    except Exception as exc:  # noqa: BLE001 — media is best-effort; a failed retry is a missing picture
        logger.warning("image retry failed after a duplicate of collocation %d: %s", owner, exc)
        return None, owner
    if retry is None or retry.image_bytes is None:
        return None, owner
    retry_owner = await image_owner(db, coll_id, retry.image_bytes, langeek=is_langeek(retry))
    if retry_owner is not None:
        return None, retry_owner
    return retry, None


async def generate_vocab_media(
    db: Any,
    coll_id: int,
    word: str,
    english: str,
    *,
    llm: Any,
    pixabay_key: str,
    language_code: str | None = None,
    source_sentence: str = "",
    grammar: str = "",
    used_image_urls: set[str] | None = None,
    disambig: str = "",
    _query_fn: Any = None,
    _fetch_fn: Any = None,
) -> dict[str, str]:
    """Fetch and store image + word audio for a freshly-created vocab card.

    Returns ``{"image": filename, "audio": filename}`` for whatever was stored
    (either key may be absent). Best-effort: never raises and never blocks card
    creation on an LLM/Pixabay/network hiccup — a missing image is recoverable,
    a failed POST is not.

    No-ops when ``pixabay_key`` is unset (media isn't configured), which also
    keeps the test suite free of outbound HTTP.
    """
    if not pixabay_key:
        return {}

    if language_code is None:
        language_code = settings.target_language

    query_fn = _query_fn or generate_image_query
    fetch_fn = _fetch_fn or fetch_card_media
    stored: dict[str, str] = {}

    # A number or a spatial word is DRAWN, not searched for (tunatale-w4m7.10,
    # hvj0): a counting picture, a clock, a peso amount, or a box and a ball —
    # right by construction. Stored
    # first so the fetch below is asked for audio alone ("" skips the image).
    picture = drawn_picture(word, language_code, english, disambig)
    if picture is not None:
        store_tt_media(db, coll_id, "image", picture.filename, picture.svg)
        stored["image"] = picture.filename
    try:
        image_query = (
            ""
            if picture is not None
            else await query_fn(
                word,
                english,
                llm=llm,
                db=db,
                source_sentence=source_sentence,
                grammar=grammar,
            )
        )
        media = await fetch_fn(
            word,
            english,
            pixabay_key=pixabay_key,
            language_code=language_code,
            used_image_urls=used_image_urls,
            image_query=image_query,
            llm=llm,
            source_sentence=source_sentence,
            want_image=picture is None,
            image_taken=taken_by_another(db, coll_id),
        )
    except Exception as exc:  # noqa: BLE001 — media is best-effort; never block card creation
        logger.warning("vocab media generation failed for %r: %s", word, exc)
        return stored

    if media is None:
        return stored

    if media.audio_bytes is not None:
        audio_name = audio_filename(word, media.audio_source, language_code, media.audio_bytes)
        store_tt_media(db, coll_id, f"audio_{media.audio_source or 'tts'}", audio_name, media.audio_bytes)
        stored["audio"] = audio_name

    if media.image_bytes is not None:
        retry_urls = used_image_urls if used_image_urls is not None else set()

        async def _refetch() -> Any:
            # A picture alone: the audio is settled, and asking again would cost
            # a second Forvo request and a second TTS render.
            return await fetch_fn(
                word,
                english,
                pixabay_key=pixabay_key,
                language_code=language_code,
                used_image_urls=retry_urls,
                image_query=image_query,
                llm=llm,
                audio="none",
                source_sentence=source_sentence,
                image_taken=taken_by_another(db, coll_id),
            )

        image, owner = await image_no_other_card_holds(db, coll_id, media, used_image_urls=retry_urls, refetch=_refetch)
        if image is None:
            # Every picture tried is one another card already shows. Left
            # imageless on purpose: the word is then a candidate for the
            # pre-stage (mint queue, or the repair queue if its production card
            # already exists), which runs the same bar-and-retry on a later pass.
            logger.warning(
                "image for %r duplicates collocation %d — not stored; the word stays imageless for the pre-stage",
                word,
                owner,
            )
            # A separate key, NOT `image_status`: that one describes the FETCH,
            # which succeeded ("ok"), and the block below would overwrite this
            # anyway. Two different facts — "Pixabay answered" and "we declined
            # to store what it sent" — and one key cannot hold both.
            stored["image_duplicate_of"] = owner
        else:
            # Hash-suffixed, matching the pre-stage, `promote_production_cards`
            # and `replace_item_image`. This used to be the BARE `img_<gloss>.<ext>`
            # and a shared English gloss is common, so the second card glossed
            # "note" overwrote the first's picture in place, silently changing a
            # card the learner already knew. Measured 2026-09-06: 3 Slovene files
            # whose bytes no longer matched their recorded sha256, all three
            # bare-named.
            img_filename = image_filename(
                english, image.image_bytes, image.image_ext, source=getattr(image, "image_source", None)
            )
            store_tt_media(db, coll_id, "image", img_filename, image.image_bytes)
            stored["image"] = img_filename

    audio_status = getattr(media, "audio_status", None)
    if audio_status is not None:
        stored["audio_status"] = audio_status
        # Only a real failure warns. "nobody recorded this word" is the common
        # case and warning on it would bury the signal we actually want — and
        # "disabled" is a configuration the operator chose (production runs
        # TTS-only because Forvo blocks datacenter IPs), so it is not news
        # either. `blocked` still warns: that one means Forvo refused a call we
        # expected to work.
        if audio_status not in ("found", "no_pronunciation", "disabled"):
            logger.warning(
                "Forvo unavailable for %r: status=%s — card got TTS audio instead",
                word,
                audio_status,
            )

    img_status = getattr(media, "image_status", None)
    if img_status is not None:
        stored["image_status"] = img_status
        if media.image_bytes is None and img_status not in (None, "skipped"):
            logger.warning(
                "image fetch failed for %r: status=%s query=%s",
                word,
                img_status,
                getattr(media, "image_query_used", None),
            )

    return stored
