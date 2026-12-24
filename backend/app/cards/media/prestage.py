"""Pre-stage production-card images OUTSIDE the sync (tunatale-6xa).

``promote_production_cards`` mints ``PRODUCTIONS_PER_SYNC`` cards per sync and,
for each candidate with no TT image, fetches one **inline** — an LLM call for the
image query plus a Pixabay search and download, serially, while the user waits.
Measured 2026-08-17 on the real decks: 1487 Norwegian words await production and
**every one of them lacks an image**, so ~149 consecutive syncs each pay 10 live
network chains. That is the "sync takes way too long" report.

This module removes the fetch from the critical path rather than making it
faster. When it has run, ``get_image_filename`` answers for the next candidates,
promotion takes its ``else`` branch, and the mint is a local file copy.

**The 10-per-sync pacing is deliberately untouched.** It was settled with the
user on 2026-08-15 as a pedagogical decision — at a 3 new-cards/day introduction
cap there is nothing to gain from minting ahead of what the learner can meet.
This is a latency fix, not a throughput one; if a change here starts minting more
cards per sync, it has misunderstood the problem.

Two properties make this safe to run in the background, and both are load-bearing:

1. **It never opens the Anki collection.** Writes go to TT's media table and
   media dir through ``store_tt_media``. So it stays outside the Anki safety
   envelope — no ``safe_open``, no lock probe, no second sync sequence, nothing
   that can collide with Anki desktop being open. Anything added here that
   reaches for the collection breaks that property and belongs in the sync
   instead.
2. **Disagreeing with promotion is harmless.** The closed-class test below runs
   without ``upos``, because that comes from the Anki reader this must not touch,
   so it is strictly weaker than promotion's. Promotion tests closed-class
   *before* it looks for an image, so a pre-staged image for a function word is
   wasted work — never a wrong card.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from app.cards.drawn_picture import drawn_picture
from app.srs.function_words import is_function_word

from .vocab_media import image_filename, image_owner, is_langeek, store_tt_media, taken_by_another

logger = logging.getLogger(__name__)

#: Rows to read before giving up on finding *limit* fetchable candidates. The
#: budget is on live fetches; scanning past skippable rows is cheap and must not
#: wedge the drain behind a run of function words.
SCAN_LIMIT = 200

#: How many image fetches may be in flight at once. A fetch is an LLM call plus a
#: Pixabay search and download, measured at a 10.0s median on the real deck
#: (2026-08-23), so refilling a 20-image buffer serially takes ~200s — and the
#: sync that emptied it typically came back in ~2 minutes. The refill has to
#: outrun the user, so the fetches overlap.
#:
#: Capped rather than unbounded because both ends of the chain are rate-limited
#: (Groq free tier, Pixabay); fanning out 20 at once would trade a latency
#: problem for a 429 problem. Five is a deliberate compromise, not a measurement:
#: ~40s for a full refill, comfortably inside the gap between two syncs.
PRESTAGE_CONCURRENCY = 5

#: Live fetches per pass spent on the REPAIR queue
#: (``list_production_cards_missing_images``), on top of ``limit`` rather than
#: inside it.
#:
#: On top, because sharing would make the repair inert: the mint queue is 1487
#: rows deep on the Norwegian deck and fills ``limit`` on every pass, so a repair
#: that waited its turn would never get one. Small, because the queue it drains
#: is normally one or two rows — a card reaches it only by acquiring a production
#: direction outside the mint router AND losing its single add-time fetch, which
#: has happened twice across both decks (`den gangen`, `janez`). If it is ever
#: deep, the count in PRESTAGE_IMAGES says so, which is the property that was
#: missing: this population used to be invisible, not merely unserved.
IMAGE_REPAIR_LIMIT = 3


#: How many DISTINCT failure reasons ride the durable log line, and how much of
#: each. The pre-stage runs after every sync, so an unbounded tail here fills the
#: one file the operator greps. Reasons are de-duplicated first: a systematic
#: fault produces twenty copies of one message, and ``failed=20`` already carries
#: the multiplicity — the list is there for the KIND, not the count.
MAX_FAILURE_REASONS = 3
MAX_FAILURE_REASON_CHARS = 80

#: Redactions applied before a failure message is written to disk. The fetch
#: chain is an LLM call plus a Pixabay request, so an exception that echoes its
#: request URL would persist the API key into ~/.tunatale/logs/sync.log.
#: Truncation is NOT a defence — a key sits comfortably inside 80 characters.
#:
#: ⚠️ BOUNDED, deliberately. This catches the two shapes a credential actually
#: takes in an exception message — a URL query string and a `key=VALUE`
#: assignment — and NOT an arbitrary high-entropy token sitting bare in prose.
#: Chasing that would mean guessing which words are secrets and mangling the
#: diagnostic text to do it. The real containment is upstream: only the
#: exception's own message is ever written, capped, and never the request or a
#: traceback frame.
_URL_QUERY = re.compile(r"(https?://[^\s?]+)\?\S*")
_KEYED_SECRET = re.compile(r"\b((?:api[-_]?key|key|token|secret|password)\s*[=:]\s*)\S+", re.IGNORECASE)


def _failure_reason(exc: BaseException) -> str:
    """A one-line, redacted, length-capped description of a failed fetch.

    Keeps the exception TYPE, which is the part that decides things — a 429 says
    PRESTAGE_CONCURRENCY is at its limit, a timeout says something else entirely
    (tunatale-ouk.11). The message is best-effort context after that.
    """
    message = _URL_QUERY.sub(r"\1?<redacted>", " ".join(str(exc).split()))
    message = _KEYED_SECRET.sub(r"\1<redacted>", message)
    return f"{type(exc).__name__}:{message[:MAX_FAILURE_REASON_CHARS]}"


class PreStageReport(NamedTuple):
    """What one pre-stage pass did. Counts, so a log line can be read at a glance."""

    fetched: int = 0
    already_had_image: int = 0
    skipped_function_word: int = 0
    no_image: int = 0
    #: Number words DRAWN rather than searched for (tunatale-elrj). Counted apart
    #: from ``fetched`` because that name means "a live network chain was spent",
    #: and this costs none — no LLM call, no Pixabay search, no download. A pass
    #: that draws 30 pictures and fetches 0 has done no network work at all, and
    #: folding the two together would hide that from the only line anyone reads.
    rendered_number: int = 0
    #: Fetches that could not reach a verdict — raised, or returned a TRANSIENT
    #: image_status (`rate_limited`/`api_error`/unset), or produced no result to
    #: read. Counted apart from ``no_image`` on purpose: that one means "searched,
    #: nothing picturable" and drives ``mark_image_unavailable``, which routes the
    #: word to a permanent cloze. A 429 or a timeout is not about the word, so a
    #: fetch in this bucket must never reach that marker — it stays at the head
    #: and is retried next pass (tunatale-fwe5).
    failed: int = 0
    #: The subset of ``failed`` whose reason came back as an image_status rather
    #: than an exception — "could not search", as opposed to "searched, nothing
    #: there" (which is ``no_image``) or "raised" (the difference between the two
    #: is ``failed - transient``). The durable line would otherwise read a
    #: rate-limit as if the word had been searched and found wanting.
    transient: int = 0
    #: Images acquired for the REPAIR queue — production cards that already exist
    #: in Anki with no image and no cloze. Counted apart from ``fetched`` because
    #: they are a different claim: ``fetched`` staged a picture for a card not yet
    #: minted, this one repaired a card the learner is already being shown. It is
    #: also the only number that says the repair queue is being drained at all.
    repaired: int = 0
    #: Repair candidates seen this pass, whether or not a picture was found. A
    #: standing non-zero here with ``repaired=0`` is the signal to look: the queue
    #: is not draining.
    repair_queue: int = 0
    #: Fetches that came back with bytes ANOTHER card already holds. Counted, not
    #: stored: identical bytes hash to one filename, so storing would point two
    #: cards at one picture and leave a production front that admits more than one
    #: right answer. Each one is re-fetched once with the offending URL excluded;
    #: this counts the collisions detected, not the words left imageless.
    duplicate_image: int = 0
    #: Collisions the single re-fetch resolved. ``duplicate_image - recovered`` is
    #: the number of words still waiting, and a standing gap there means Pixabay
    #: has nothing else for that query — a real signal, not noise.
    recovered_duplicate: int = 0
    #: Up to MAX_FAILURE_REASONS distinct redacted reasons, so the durable line
    #: names the CAUSE and not merely the count. Empty on a clean pass.
    failures: tuple[str, ...] = ()


def write_pass_summary(log: logging.Logger, line: str) -> None:
    """Emit one pre-stage pass's summary *line* to *log* and append it to the sync log.

    Best-effort: a logging failure must never take down the pass. The line's first
    word names the pass.
    """
    log.warning(line)
    try:
        from app.config import settings

        path = Path(settings.sync_log)
        path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().isoformat(timespec="seconds")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{ts} {line}\n")
    except Exception:  # noqa: BLE001 — observability must never break the pass
        log.warning("%s could not be persisted to the sync log", line.split()[0], exc_info=True)


def _log_prestage_summary(report: PreStageReport) -> None:
    """Emit the pass summary to BOTH the logger and ~/.tunatale/logs/sync.log.

    ⚠️ ALWAYS emitted, including the all-zero pass. The emit used to be guarded
    on ``if fetched or missing``, which made "ran and found nothing to do" and
    "never ran at all" produce identical evidence — and those are exactly the two
    hypotheses a reader is trying to separate when the mint reports
    awaiting_image high and minted 0 (tunatale-ouk.10).

    ⚠️ WARNING, not INFO, and persisted rather than logged. start-dev.sh runs
    uvicorn at ``--log-level warning`` and redirects it nowhere, so an INFO line
    was filtered out and, even at warning, would only reach a terminal that
    scrolls. Measured before this change: ``grep -c PRESTAGE
    ~/.tunatale/logs/sync.log`` -> 0, for the entire life of the counter.

    This is the same defect fixed for PRODUCTION_MINT in b7211aa, one component
    over, and the same remedy: persist beside SYNC_SOAK and grep the file.
    The pre-stage owns its own append rather than reusing
    ``anki_sync._write_sync_soak_log`` because it runs AFTER the sync as a
    background task, and because this module must not import the sync plugin —
    the layering that keeps it outside the Anki safety envelope.

    Best-effort by construction: a logging failure must never take down a
    pre-stage pass, so every error here is swallowed deliberately.
    """
    line = (
        f"PRESTAGE_IMAGES fetched={report.fetched} drawn={report.rendered_number} "
        f"already={report.already_had_image} "
        f"function_word={report.skipped_function_word} no_image={report.no_image} "
        f"transient={report.transient} failed={report.failed} "
        f"repair_queue={report.repair_queue} repaired={report.repaired} "
        f"duplicate={report.duplicate_image} recovered={report.recovered_duplicate}"
    )
    # Only when there ARE failures: `failed=0` already says a pass was clean, and
    # a dangling empty field just invites the reader to wonder what it means.
    if report.failures:
        line += " failures=" + " | ".join(report.failures)
    write_pass_summary(logger, line)


async def prestage_production_images(
    db: Any,
    media_fn: Any,
    *,
    language_code: str,
    limit: int,
) -> PreStageReport:
    """Fetch and store TT images for up to *limit* words awaiting production.

    *media_fn* is the same generator the sync uses, injected rather than imported
    so this module has no opinion about LLM or Pixabay wiring.
    """
    fetched = already = skipped = missing = 0
    # One shared set across the run, exactly as promote_production_cards does —
    # without it two words fetched in the same pass can be handed the same
    # picture. Under concurrency it is necessary but no longer SUFFICIENT: every
    # in-flight call sees the set as it was when it started, so two words with a
    # shared English gloss can still come back with identical bytes. The digest
    # guard below is what actually closes that hole.
    used_image_urls: set[str] = set()

    # Pass 1 — pick the candidates, serially. These filters are pure DB reads and
    # a curated word list, so there is nothing here worth overlapping; doing it up
    # front means the fetch batch is exactly the words that need a live call.
    failed = 0
    failure_reasons: list[str] = []
    drawn = 0
    transient = 0
    repaired = 0
    duplicate_image = 0
    recovered_duplicate = 0
    wanted = []
    #: Collocation ids whose picture must be flagged dirty once stored. A mint
    #: candidate needs no flag — `mint_production_card` writes the Image field
    #: itself when it creates the card. A REPAIR candidate's Anki card already
    #: exists, so `store_tt_media` alone would leave the picture visible in TT and
    #: absent from Anki forever: `sync_push`'s vocab branch only writes `Image`
    #: when "image" is in the row's dirty set.
    repair_ids: set[int] = set()

    def _triage(cand, *, repair: bool) -> None:
        """Sort one candidate into fetch / draw / skip. Shared by both queues.

        Both queues get the SAME filters, deliberately. A repair candidate that
        is a function word is left alone for the reason the mint router leaves
        one alone — a picture of "foran" is noise, and this queue has no cloze
        fallback to offer instead, so the choice is a meaningless picture or the
        English-only front it has today. The quieter of the two wins.
        """
        nonlocal already, drawn, skipped
        unit = cand.item.syntactic_unit

        if db.get_image_filename(cand.collocation_id) is not None:
            already += 1
            return

        # A number or spatial word is DRAWN, not searched for (tunatale-elrj, hvj0). Checked before
        # every other filter below, and deliberately so in two directions:
        #
        # - before the unpicturable marker, because that marker records a verdict
        #   about a *photo search* ("Pixabay had nothing for 'five'"), and every
        #   number word in the real deck predates this feature. Letting a stale
        #   photo verdict veto a render would permanently mis-shape exactly the
        #   words this change exists to fix.
        # - before the closed-class test, which is what sends numbers to a cloze
        #   in the first place: the Norwegian deck labels them `determinative`,
        #   which is a truthful DET. The word IS closed-class; it just happens to
        #   be the one closed class with a perfect picture.
        #
        # It costs nothing against `limit`, which bounds live network chains and
        # this is not one. `drawn_picture` returns None for anything it will not
        # draw — not a number or spatial word, excluded, zero, too large, or a
        # spatial homograph whose gloss names its other sense — so those words
        # fall through to exactly the routing they had before.
        picture = drawn_picture(unit.text, language_code, unit.translation, unit.disambig_key)
        if picture is not None:
            store_tt_media(db, cand.collocation_id, "image", picture.filename, picture.svg)
            if repair:
                db.add_dirty_field_by_id(cand.collocation_id, "image")
            drawn += 1
            return

        if db.is_image_unavailable(cand.collocation_id):
            # Already searched, already came back empty. Without this the same
            # unpicturable word costs a live fetch on every pass forever; the mint
            # reads the same marker and clozes the word instead of minting it.
            # For a repair candidate the query itself already excludes these, so
            # this is the mint queue's guard — kept shared rather than branched.
            already += 1
            return

        if is_function_word(unit.text, language_code):
            skipped += 1
            return

        if repair:
            repair_ids.add(cand.collocation_id)
        wanted.append(cand)

    for cand in db.list_words_awaiting_production(limit=SCAN_LIMIT):
        if len(wanted) >= limit:
            break
        _triage(cand, repair=False)

    # The repair queue, on its own budget. See IMAGE_REPAIR_LIMIT for why it is
    # additive rather than carved out of `limit`, and
    # `_PRODUCTION_MISSING_IMAGE_WHERE` for how a card gets here at all.
    repair_start = len(wanted)
    for cand in db.list_production_cards_missing_images(limit=IMAGE_REPAIR_LIMIT):
        _triage(cand, repair=True)
    repair_queued = len(wanted) - repair_start

    semaphore = asyncio.Semaphore(PRESTAGE_CONCURRENCY)

    async def _fetch(cand):
        unit = cand.item.syntactic_unit
        async with semaphore:
            return cand, await media_fn(
                unit.text,
                unit.translation,
                source_sentence=unit.source_sentence or "",
                grammar=unit.grammar or "",
                used_image_urls=used_image_urls,
                # A picture alone. The default also made a Forvo request and a
                # TTS render for every image, and both were thrown away.
                audio="none",
                image_taken=taken_by_another(db, cand.collocation_id),
            )

    # Pass 2 — fetch concurrently. Safe here for the reason in the module
    # docstring: this never opens the Anki collection, so there is no lock and no
    # ordering to preserve.
    #
    # ⚠️ This was `return_exceptions=False`, whose stated reason — a failure must
    # not be "silently counted as no image and turned into a cloze by the mint" —
    # is RIGHT and is preserved below by counting failures apart from `no_image`.
    # What it got wrong is where the exception goes. The only caller schedules
    # this via `background_tasks.add_task` (app/api/anki.py), where an escaped
    # exception is swallowed: it does not surface, it abandons the whole batch
    # mid-flight, pass 3 never runs, and the pass leaves the DB and the log
    # exactly as it found them — indistinguishable from never having run.
    #
    # Measured consequence on the real deck (tunatale-ouk.10): awaiting_image=173
    # with minted=0 across six syncs, ~4 images stored in a day against a limit
    # of 20 PER SYNC, and image_unavailable_at set on 0 of 3100 collocations.
    # One bad fetch was discarding up to 19 good ones, invisibly.
    results = await asyncio.gather(*(_fetch(c) for c in wanted), return_exceptions=True)

    # Pass 3 — store serially, in deck order, so the writes are deterministic and
    # the digest guard sees a stable sequence.
    seen_digests: set[str] = set()
    duplicates: list = []

    def _bar_url(media) -> None:
        """Exclude the URL that produced a duplicate from every later search.

        The set is the pipeline's own filter (``h["webformatURL"] not in
        used_urls``), and ``fetch_card_media`` reports the URL it downloaded, so
        the retry below asks the same query and is handed the NEXT candidate.
        """
        if media.image_url:
            used_image_urls.add(media.image_url)

    def _store(cand, media, digest_full: str) -> None:
        """Write one accepted picture and account for it. Shared by passes 3 and 4."""
        nonlocal fetched, repaired
        unit = cand.item.syntactic_unit
        seen_digests.add(digest_full[:8])
        # Hash-suffixed, matching promote_production_cards and replace_item_image.
        # The bare `img_<gloss>.<ext>` form that add-time used to write is gone
        # (2026-09-06): a shared English gloss is common ("beslutning" and
        # "avgjørelse" are both "decision") and the bare form had the second write
        # overwrite the first word's picture in place, silently changing a card
        # the learner already knew.
        filename = image_filename(
            unit.translation,
            media.image_bytes,
            media.image_ext,
            source=getattr(media, "image_source", None),
        )
        store_tt_media(db, cand.collocation_id, "image", filename, media.image_bytes)
        if cand.collocation_id in repair_ids:
            # The card is already in Anki with an empty Image field, so the
            # picture reaches it only through `sync_push`'s vocab branch, which
            # writes `Image` only for a row flagged "image". Without this the
            # repair is visible in TT and invisible in Anki — the shape of the
            # bug it exists to fix, one layer along.
            db.add_dirty_field_by_id(cand.collocation_id, "image")
            repaired += 1
        else:
            fetched += 1

    for cand, result in zip(wanted, results, strict=True):
        unit = cand.item.syntactic_unit
        if isinstance(result, BaseException):
            # Counted, logged with its traceback, and pointedly NOT passed to
            # mark_image_unavailable — see PreStageReport.failed. The word stays
            # at the head and is retried next pass.
            failed += 1
            reason = _failure_reason(result)
            if reason not in failure_reasons:
                failure_reasons.append(reason)
            logger.warning(
                "PRESTAGE_IMAGES fetch failed for %r: %s: %s",
                unit.text,
                type(result).__name__,
                result,
                exc_info=result,
            )
            continue
        media = result[1]
        if media is None:
            # No result object at all — no bytes, and no image_status to say why.
            # Not a settled verdict; the word stays at the head and is retried
            # next pass rather than being stamped unpicturable with no evidence.
            failed += 1
            transient += 1
            continue
        if media.image_bytes is None:
            if media.image_status in ("skipped", "no_results"):
                # Not an error, and this is the ONLY place the fact is discoverable:
                # the mint no longer fetches, so without this marker it could not tell
                # "cannot be pictured" (cloze it) from "not staged yet" (wait). Record
                # it, and the next mint routes the word to a cloze.
                db.mark_image_unavailable(cand.collocation_id)
                missing += 1
                logger.warning(
                    "PRESTAGE_IMAGES no image for %r: image_status=%s",
                    unit.text,
                    media.image_status,
                )
            else:
                # `rate_limited`, `api_error`, or an unset status — nothing the
                # searches could not find, but something that never RAN. The same
                # treatment as a raised fetch above: counted, not marked. The word
                # stays at the head and is retried next pass.
                failed += 1
                transient += 1
            continue

        # Hash-suffixed, matching promote_production_cards and replace_item_image
        # and NOT the bare `img_<gloss>.<ext>` used at add time. A shared English
        # gloss is common ("beslutning" and "avgjørelse" are both "decision"), and
        # the bare form has the second write overwrite the first word's picture in
        # place — silently changing a card the learner already knows.
        digest_full = hashlib.sha256(media.image_bytes).hexdigest()
        if digest_full[:8] in seen_digests:
            # Two words came back with the SAME picture WITHIN this pass.
            # Identical bytes hash to one filename, so storing both would point
            # two cards at one image — the duplicate-image bug `used_image_urls`
            # exists to prevent, which concurrency can slip past.
            duplicates.append(cand)
            _bar_url(media)
            duplicate_image += 1
            continue

        owner = await image_owner(db, cand.collocation_id, media.image_bytes, langeek=is_langeek(media))
        if owner is not None:
            # ...and the same picture ACROSS passes, which `seen_digests` cannot
            # see: it lives for one run, and so does `used_image_urls`, so two
            # words fetched in different passes were each handed the same top hit
            # and nothing noticed. Measured 2026-09-06: 16 Norwegian image files
            # each shown on two or more different words, every one with a live
            # production card.
            duplicates.append(cand)
            _bar_url(media)
            duplicate_image += 1
            logger.warning(
                "PRESTAGE_IMAGES duplicate image for %r — collocation %d already holds those bytes",
                unit.text,
                owner,
            )
            continue

        _store(cand, media, digest_full)

    # Pass 4 — one re-fetch per collision, serially.
    #
    # This is what makes the skip CONVERGE. `used_image_urls` now carries the URL
    # that produced each duplicate, so the search filters it out and the chooser
    # takes the next candidate. Without it the skip is a permanent no-op: the set
    # starts empty every pass, Pixabay returns the same top hit, and the word is
    # refused forever — a quieter version of the bug it replaced.
    #
    # Serial and bounded to ONE attempt each: a collision is rare (16 files across
    # a 1034-image deck), so there is nothing to overlap, and a loop would spend
    # the whole free-tier budget on a query whose results are simply exhausted.
    # A word that is still duplicate after its retry stays imageless and shows up
    # as `duplicate - recovered` in the summary line.
    for cand in duplicates:
        try:
            media = await _fetch(cand)
        except Exception as exc:  # noqa: BLE001 — one word's retry must not end the pass
            failed += 1
            reason = _failure_reason(exc)
            if reason not in failure_reasons:
                failure_reasons.append(reason)
            continue
        media = media[1]
        if media is None or media.image_bytes is None:
            continue
        digest_full = hashlib.sha256(media.image_bytes).hexdigest()
        if digest_full[:8] in seen_digests:
            continue
        if await image_owner(db, cand.collocation_id, media.image_bytes, langeek=is_langeek(media)) is not None:
            continue
        _store(cand, media, digest_full)
        recovered_duplicate += 1

    report = PreStageReport(
        fetched=fetched,
        already_had_image=already,
        skipped_function_word=skipped,
        no_image=missing,
        rendered_number=drawn,
        failed=failed,
        transient=transient,
        repaired=repaired,
        repair_queue=repair_queued,
        duplicate_image=duplicate_image,
        recovered_duplicate=recovered_duplicate,
        failures=tuple(failure_reasons[:MAX_FAILURE_REASONS]),
    )
    _log_prestage_summary(report)
    return report
