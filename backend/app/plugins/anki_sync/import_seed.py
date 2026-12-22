"""Stage 2a orchestrator: read-only Anki → TunaTale import.

Usage:
    uv run python -m app.plugins.anki_sync.import_seed --deck "0. Slovene" [--dry-run]

All TunaTale writes are wrapped in a single transaction: --dry-run issues
ROLLBACK, real mode issues COMMIT, any exception triggers ROLLBACK.
The Anki safety backup runs before the TunaTale transaction opens.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import logging
import re
from pathlib import Path
from typing import Any

from app.common.guid import compute_guid
from app.config import settings
from app.languages import card_surface_variants, get_deck_id, get_l2_css_class, get_l2_scorer, resolve_db_path
from app.media.importer import compute_sha256, copy_media_file, infer_kind
from app.models.srs_item import Direction, DirectionState
from app.models.syntactic_unit import BackField, SyntacticUnit
from app.plugins.anki_sync.production_card import IMAGE_FIELD
from app.plugins.anki_sync.safety import safe_open
from app.plugins.anki_sync.sqlite_reader import (
    AnkiCard,
    AnkiNote,
    extract_disambig_from_fields,
    extract_gloss_from_fields,
    extract_inline_images,
    extract_l2,
    extract_l2_from_fields,
    extract_translation,
    extract_via_profile,
    fetch_cards_for_notes,
    fetch_notes_for_deck_tree,
    find_deck_id,
    list_media_refs,
    resolve_deck_name,
)
from app.plugins.anki_sync.sync_common import (
    extract_cloze_note,
    extract_cloze_sentence_translation,
    extract_cloze_translation,
)
from app.srs.contrast_card import note_unit
from app.srs.database import SRSDatabase
from app.srs.drill_card import is_drill_media
from app.srs.lemmatizer import headword_lemma

_log = logging.getLogger("app.anki.sync")

_NS_PER_S = 1_000_000_000


def _same_mtime(stored_ns: int | None, current_ns: int) -> bool:
    """Whether a stored modification time and a file's are the same one.

    ``switch.sh`` copies media with rsync, which carries whole seconds: after a switch
    every time differs from its stored one by the lost fraction, and the first sync re-read
    and hashed every file (tunatale-qr3o). So a side with no fraction is compared by the
    second. When both have one, they must be equal, which still catches a file changed
    twice within a second.
    """
    if stored_ns is None:
        return False
    if stored_ns % _NS_PER_S and current_ns % _NS_PER_S:
        return stored_ns == current_ns
    return stored_ns // _NS_PER_S == current_ns // _NS_PER_S


def _refresh_media_for_collocation(
    anki_media_path: Path,
    note_fields: list[str],
    coll_id: int,
    media_dir: Path,
    db: SRSDatabase,
    results: dict[str, Any],
    *,
    preloaded_media: dict[tuple[int, str], dict[str, Any]] | None = None,
    image_pending: bool = False,
) -> None:
    """Copy media files for one collocation from Anki media dir to TT media dir.

    Handles SHA256 comparison for unchanged detection, copy for updates, and
    stale-file cleanup (collapse) per kind. Accumulates counters into `results`.

    Inline ``data:`` URI images are materialized into ``media_dir`` under a
    content-addressed ``inline_<sha[:16]>.<ext>`` filename — Anki stores the
    bytes inside the note itself, so there is no source file in
    ``collection.media/`` to copy. Identity for dedupe is the synthetic
    filename, which doubles as ``anki_filename`` for the cleanup pass.

    Cleanup iterates the union of kinds touched in this pass AND kinds
    already recorded on the collocation, so a kind that disappears from the
    note (e.g. its image field is removed entirely) collapses its stale rows
    instead of persisting forever — see the kratek incident (2026-05-21).

    A file the note names but the media folder lacks keeps its TT row: a media sync
    that failed is not a removal, and the row holds what no file does, the line of a
    sentence band (tunatale-fau0.7).

    ``image_pending``: the card's picture was edited in TT and not pushed yet, so the
    note still shows the old one. Its pictures are left alone until the push.
    """
    if not anki_media_path.exists():
        return
    import shutil

    current_by_kind: dict[str, set[str]] = {}
    for filename in list_media_refs(note_fields):
        if image_pending and infer_kind(filename) == "image":
            continue
        src = anki_media_path / filename
        if preloaded_media is not None:
            existing_row = preloaded_media.get((coll_id, filename))
        else:
            existing_row = db.find_media_by_anki_filename(filename, collocation_id=coll_id)
        if not src.exists():
            if existing_row is not None:
                current_by_kind.setdefault(existing_row["kind"], set()).add(filename)
            continue
        if existing_row is not None:
            stat = src.stat()
            if existing_row["bytes"] == stat.st_size and _same_mtime(existing_row["mtime_ns"], stat.st_mtime_ns):
                results["unchanged_media"] = results.get("unchanged_media", 0) + 1
                current_by_kind.setdefault(existing_row["kind"], set()).add(filename)
                continue
            current_sha = compute_sha256(src)
            if current_sha == existing_row["sha256"]:
                db.update_media_stat(existing_row["id"], mtime_ns=stat.st_mtime_ns, size_bytes=stat.st_size)
                results["unchanged_media"] = results.get("unchanged_media", 0) + 1
                current_by_kind.setdefault(existing_row["kind"], set()).add(filename)
                continue
            dest_path = media_dir / filename
            shutil.copy2(src, dest_path)
            db.update_media_file(
                existing_row["id"], sha256=current_sha, size_bytes=stat.st_size, mtime_ns=stat.st_mtime_ns
            )
            results["updated_media"] += 1
            current_by_kind.setdefault(existing_row["kind"], set()).add(filename)
            continue
        copy_result = copy_media_file(src, media_dir)
        stat = src.stat()
        db.add_media(
            coll_id,
            kind=copy_result.kind,
            filename=copy_result.dest_path.name,
            path=str(copy_result.dest_path),
            anki_filename=filename,
            sha256=copy_result.sha256,
            size_bytes=copy_result.size_bytes,
            mtime_ns=stat.st_mtime_ns,
        )
        results["new_media"] += 1
        current_by_kind.setdefault(copy_result.kind, set()).add(filename)

    inline_images = [] if image_pending else extract_inline_images(note_fields)
    if inline_images:
        media_dir.mkdir(parents=True, exist_ok=True)
    for inline in inline_images:
        sha = hashlib.sha256(inline.data).hexdigest()
        fname = f"inline_{sha[:16]}.{inline.ext}"
        existing_row = db.find_media_by_sha256(coll_id, "image", sha)
        if existing_row is not None:
            results["unchanged_media"] = results.get("unchanged_media", 0) + 1
            current_by_kind.setdefault("image", set()).add(existing_row["anki_filename"])
            continue
        dest_path = media_dir / fname
        dest_path.write_bytes(inline.data)
        db.add_media(
            coll_id,
            kind="image",
            filename=fname,
            path=str(dest_path),
            anki_filename=fname,
            sha256=sha,
            size_bytes=len(inline.data),
        )
        results["new_media"] += 1
        current_by_kind.setdefault("image", set()).add(fname)

    existing_kinds = db.list_media_kinds_for_collocation(coll_id)
    for kind in set(current_by_kind) | existing_kinds:
        if image_pending and kind == "image":
            continue
        if is_drill_media(kind):
            # A drill note shows one step's clips; the rest are TT's, kept for the
            # steps it will show next (tunatale-5i1p.9: a refresh deleted 30 of 33).
            continue
        keep = current_by_kind.get(kind, set())
        if keep:
            removed = db.delete_stale_media_for_kind(coll_id, kind, keep)
        else:
            removed = db.delete_all_media_for_kind(coll_id, kind)
        if removed:
            results["collapsed_media"] = results.get("collapsed_media", 0) + removed


def refresh_media_from_conn(
    conn,
    *,
    deck_name: str,
    anki_media_path: Path,
    media_dir: Path,
    db: SRSDatabase,
) -> dict[str, Any]:
    """Refresh TT media for every linked note in `deck_name`, reading note fields
    from an already-open collection `conn`.

    The Anki→TT media-propagation engine, used by the peer-sync reconcile
    (``tt_collection``, Anki-open-safe). Copies from ``anki_media_path`` (where the
    collection's media lives) into ``media_dir`` (TT's frontend-served dir) and
    updates the TT ``media`` table — so an image swapped in Anki shows up in TT.
    """
    results: dict[str, Any] = {"new_media": 0, "updated_media": 0, "unchanged_media": 0, "collapsed_media": 0}

    if find_deck_id(conn, deck_name) is None:
        return results
    # The whole tree: a deck may keep every card in subdecks (tunatale-w4m7.8).
    notes = fetch_notes_for_deck_tree(conn, deck_name)

    linked = db.list_linked_anki_note_ids()
    preloaded_media = db.list_media_by_collocation_and_filename()
    # Before the first file, so a long run says what it is doing.
    _log.info("MEDIA_REFRESH start deck=%r notes=%d stored_files=%d", deck_name, len(notes), len(preloaded_media))
    with db.begin_transaction():
        # Read here, not before: an edit saved since this sync's push must be seen.
        image_pending = db.list_image_pending_ids()
        for note in notes:
            coll_id = linked.get(note.id)
            if coll_id is None:
                continue
            _refresh_media_for_collocation(
                anki_media_path,
                note.fields,
                coll_id,
                media_dir,
                db,
                results,
                preloaded_media=preloaded_media,
                image_pending=coll_id in image_pending,
            )

    _log.info(
        "MEDIA_REFRESH done new=%d updated=%d unchanged=%d collapsed=%d",
        results["new_media"],
        results["updated_media"],
        results["unchanged_media"],
        results["collapsed_media"],
    )
    return results


def _build_directions(
    cards: list[AnkiCard],
) -> dict[Direction, DirectionState]:
    """Build a {Direction: DirectionState} map from the cards for one note.

    Only directions that have an actual card in Anki are returned. Single-
    template notetypes (e.g. Anki's "Basic" used for phonics) only ever have
    a recognition card, and TT used to invent a phantom production direction
    with `anki_card_id=None` for them — polluting the learning count and
    leaving orphan rows the sync layer couldn't reconcile.
    """
    directions: dict[Direction, DirectionState] = {}
    for card in cards:
        directions[card.direction] = card.fsrs_state
    return directions


CLOZE_NOTETYPE = "Cloze"  # Anki's built-in, which create_cloze_note writes: Text + Back Extra
_BLANK = re.compile(r"\{\{c1::(.*?)\}\}", re.S)
_GRAMMAR = re.compile(r'<span class="grammar">(.*?)</span>', re.S)
_TAGS = re.compile(r"<[^>]+>")


def _cloze_unit(note: AnkiNote, language_code: str) -> SyntacticUnit | None:
    """A Cloze note as the cloze row ``sync_create_new`` minted it from (tunatale-p7z1), or ``None``.

    A contrast or focus note's field 0 is its grid or its bold English, so it is read back
    through ``contrast_card.note_unit``, which keeps its ``morph:pair-``/``morph:focus-`` key.
    Any other cloze is its sentence with the blank marked: the blank is the row's text, and the
    translations and note come from Back Extra. ``None`` when field 0 has no ``c1`` blank.
    """
    text_field = note.fields[0]
    back = note.fields[1] if len(note.fields) > 1 else ""
    grammar_match = _GRAMMAR.search(back)
    grammar = grammar_match.group(1).strip() if grammar_match else ""
    sentence_translation = extract_cloze_sentence_translation(back)
    unit = note_unit(language_code, text_field, grammar=grammar, sentence_translation=sentence_translation)
    if unit is not None:
        return dataclasses.replace(unit, source="anki")
    blank = _BLANK.search(text_field)
    if blank is None:
        return None
    text = _TAGS.sub("", blank.group(1)).strip()
    if not text:
        return None
    words = len(text.split())
    return SyntacticUnit(
        text=text,
        translation=extract_cloze_translation(back),
        word_count=words,
        difficulty=1,
        source="anki",
        frequency=0,
        lemma=headword_lemma(text, language_code) if words == 1 else None,
        card_type="cloze",
        source_sentence=text_field,
        source_sentence_translation=sentence_translation,
        note=extract_cloze_note(back),
        grammar=grammar,
    )


def import_seed(
    deck_name: str | None = None,
    deck_id: int | None = None,
    anki_collection_path: Path | None = None,
    anki_media_path: Path | None = None,
    anki_backup_dir: Path | None = None,
    tunatale_db_path: str | None = None,
    media_dir: Path | None = None,
    fallback_log_path: Path | None = None,
    language_code: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Import an Anki deck into TunaTale.

    ``language_code`` tags the imported collocations (and is folded into their
    GUIDs); defaults to ``settings.target_language``. One DB per language, so a
    Norwegian import (`language_code="no"`) lands in its own ``tunatale_no.db``.

    ``deck_id`` names the deck by Anki id, which survives a rename; its current
    name is looked up once the collection is open, and it wins over
    ``deck_name``. With neither, ``settings.anki_deck_name`` is read.

    Returns a summary dict with counts: new_parents, new_directions,
    new_media, skipped_guid_collisions.
    """
    if deck_name is None and deck_id is None:
        deck_name = settings.anki_deck_name
    if language_code is None:
        language_code = settings.target_language
    if anki_collection_path is None:
        anki_collection_path = settings.anki_collection_path
    if anki_media_path is None:
        anki_media_path = settings.anki_media_path
    if anki_backup_dir is None:
        anki_backup_dir = settings.anki_backup_dir
    if tunatale_db_path is None:
        # Registry-resolved, not settings.database_url: the singular setting names
        # one fixed language, so importing the Norwegian deck would seed the
        # Slovene db (and vice versa). language_code is already resolved above.
        tunatale_db_path = str(resolve_db_path(language_code, settings))
    if media_dir is None:
        media_dir = settings.media_dir
    if fallback_log_path is None:
        fallback_log_path = settings.anki_fallback_log
    # The L2 markup class for the deck being imported — registry-resolved, never a
    # literal. Reading a Norwegian deck with the Slovene class skips the markup
    # pass and the Slovene-char scorer can hand back the English gloss as the L2.
    l2_css_class = get_l2_css_class(language_code)

    results: dict[str, Any] = {
        "new_parents": 0,
        "new_directions": 0,
        "new_media": 0,
        "updated_media": 0,
        "unchanged_media": 0,
        "skipped_guid_collisions": 0,
        "skipped_non_vocab": 0,
    }

    # Safety envelope: backup + read-only open (before TunaTale transaction)
    with safe_open(anki_collection_path, backup_dir=anki_backup_dir) as ctx:
        if deck_id is not None:
            deck_name = resolve_deck_name(ctx.conn, deck_id)
        if find_deck_id(ctx.conn, deck_name) is None:
            raise RuntimeError(f"Deck '{deck_name}' not found in {anki_collection_path}")

        # The whole tree: the Pimsleur Tagalog deck keeps all 1,218 cards in
        # lesson subdecks and none in the parent (tunatale-w4m7.8).
        notes = fetch_notes_for_deck_tree(ctx.conn, deck_name)
        note_ids = [n.id for n in notes]
        cards = fetch_cards_for_notes(
            ctx.conn, note_ids, fallback_log_path=fallback_log_path, language_code=language_code
        )

    # Build lookup: note_id -> cards list
    card_map: dict[int, list[AnkiCard]] = {}
    for card in cards:
        card_map.setdefault(card.note_id, []).append(card)

    # All TunaTale writes in one transaction
    db = SRSDatabase(tunatale_db_path)
    with db.begin_transaction(dry_run=dry_run):
        for note in notes:
            if note.notetype_name == CLOZE_NOTETYPE:
                _import_cloze(db, note, card_map.get(note.id, []), language_code, results)
                continue
            # Notetypes with a field-role profile (e.g. Norwegian's 17-field deck)
            # read L2/translation/disambig by field name; everything else (the
            # Slovene decks) falls back to the positional/HTML heuristics.
            # NOT the `None` "no opinion" sentinel the reader uses: this value
            # flows into a SyntacticUnit and then a NOT NULL column, because
            # import_seed CREATES rows rather than healing them. There is no
            # local value here for Anki to overwrite, so "no opinion" is not a
            # state that can arise.
            article = ""
            extras: tuple[BackField, ...] = ()
            profile_result = extract_via_profile(note, l2_css_class, language_code)
            if profile_result is not None:
                l2_text, translation, disambig, profile_article, extras = profile_result
                article = profile_article or ""  # a create: "no opinion" lands as the default
            else:
                l2_text = extract_l2_from_fields(note.fields, l2_css_class, get_l2_scorer(language_code))
                disambig = extract_disambig_from_fields(note.fields)
                # Layer 31: if a field uses the `<b>L2</b><br><i>EN</i>` pattern
                # (Pronunciation/Basic notetype), the English gloss lives inside
                # the same field as the L2 word — recover it directly. Otherwise
                # translation lives in the field that isn't the L2 field. For
                # inverse-layout notes the L2 text is in fields[1], so read
                # translation from fields[0].
                gloss = extract_gloss_from_fields(note.fields)
                if gloss is not None:
                    translation = gloss
                else:
                    l2_idx = next(
                        (i for i, f in enumerate(note.fields) if extract_l2(f, l2_css_class) == l2_text and l2_text),
                        0,
                    )
                    other_idx = 1 - l2_idx if len(note.fields) > 1 else 0
                    translation = extract_translation(note.fields[other_idx]) if len(note.fields) > 1 else ""
            # A comma-front listing alternate spellings of one word (Norwegian
            # 'mot, imot') is a single lexical item, not a multi-word collocation —
            # count it as one word so the reader's single-word/variant lookup matches.
            variant_surfaces = card_surface_variants(language_code, l2_text)
            is_variant_front = len(variant_surfaces) > 1
            word_count = 1 if is_variant_front else len(l2_text.split())
            if word_count < 1:
                # Extractor returned empty/whitespace — nothing to import.
                # Reference/Q&A notes with long English questions are now
                # imported as-is (no upper bound); only genuinely empty L2
                # text falls into the skipped-non-vocab bucket.
                print(
                    f"SKIP non-vocab: nid={note.id} words={word_count} text={l2_text[:60]!r}",
                    flush=True,
                )
                results["skipped_non_vocab"] += 1
                continue
            guid = compute_guid(l2_text, language_code, disambig)

            # GUID collision check: if existing row has different (text, disambig_key), skip
            existing = db.get_collocation_by_guid(guid)
            if existing is not None and (
                existing.syntactic_unit.text != l2_text or existing.syntactic_unit.disambig_key != disambig
            ):
                print(
                    f"SKIP guid collision: guid={guid} existing={existing.syntactic_unit.text!r} incoming={l2_text!r}",
                    flush=True,
                )
                results["skipped_guid_collisions"] += 1
                continue

            # Fallback: if guid lookup misses, check by anki_note_id to prevent creating a
            # duplicate when DisambigKey was cleared or the Slovene field was edited after import.
            if existing is None:
                existing = db.get_collocation_by_anki_note_id(note.id)
                if existing is not None:
                    print(
                        f"SKIP anki_note_id match: nid={note.id} existing guid={existing.guid!r} incoming guid={guid!r}",
                        flush=True,
                    )
                    results["skipped_guid_collisions"] += 1
                    continue

            unit = SyntacticUnit(
                text=l2_text,
                translation=translation,
                word_count=word_count,
                difficulty=1,
                source="anki",
                frequency=0,
                disambig_key=disambig,
                article=article,
                extras=extras,
                # Variant fronts keep lemma unset — matched via the reader's
                # per-surface variant index, not a single lemma column.
                lemma=headword_lemma(l2_text, language_code) if (word_count == 1 and not is_variant_front) else None,
            )
            note_cards = card_map.get(note.id, [])
            directions = _build_directions(note_cards)

            is_new = existing is None
            coll_id = db.upsert_by_guid(unit, language_code, directions, anki_note_id=note.id)
            # A notetype with no Image field can never show a picture: keep the
            # word off the image-repair queue (see AnkiSync._mark_imageless_notetype).
            if note.field_names and IMAGE_FIELD not in note.field_names and not db.is_image_unavailable(coll_id):
                db.mark_image_unavailable(coll_id)

            if is_new:
                results["new_parents"] += 1
                results["new_directions"] += len(directions)

            _refresh_media_for_collocation(anki_media_path, note.fields, coll_id, media_dir, db, results)

    return results


def _import_cloze(
    db: SRSDatabase, note: AnkiNote, cards: list[AnkiCard], language_code: str, results: dict[str, Any]
) -> None:
    """One Cloze note as a production-only cloze row, never through the vocab field readers.

    A cloze has one card, which the reader names RECOGNITION by its ord 0 (Cloze has no field
    profile); TT reviews a cloze as PRODUCTION only, so the card's state is keyed there.
    """
    unit = _cloze_unit(note, language_code)
    if unit is None:
        print(f"SKIP cloze with no c1 blank: nid={note.id}", flush=True)
        results["skipped_non_vocab"] += 1
        return
    guid = compute_guid(unit.text, language_code, unit.disambig_key)
    existing = db.get_collocation_by_guid(guid) or db.get_collocation_by_anki_note_id(note.id)
    if existing is not None and existing.guid != guid:
        print(f"SKIP anki_note_id match: nid={note.id} existing guid={existing.guid!r} incoming guid={guid!r}")
        results["skipped_guid_collisions"] += 1
        return
    # A cloze has one card; the comprehension is the card's, keyed PRODUCTION (none if the reader dropped it).
    directions = {
        Direction.PRODUCTION: dataclasses.replace(card.fsrs_state, direction=Direction.PRODUCTION)  # noqa: B035
        for card in cards[:1]
    }
    db.upsert_by_guid(unit, language_code, directions, anki_note_id=note.id)
    if existing is None:
        results["new_parents"] += 1
        results["new_directions"] += len(directions)


def _cli() -> None:
    parser = argparse.ArgumentParser(description="Import Anki deck into TunaTale (Stage 2a)")
    parser.add_argument("--deck", default=None, help="Anki deck name (default: the language's registered deck id)")
    parser.add_argument("--language", default=None, help="language code (default: target_language setting)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse + backup but do not commit to TunaTale. Note: the fallback log is still written.",
    )
    args = parser.parse_args()

    language_code = args.language or settings.target_language
    # --deck is a name; without it, the registered deck id (which survives renames).
    deck_id = None if args.deck else get_deck_id(language_code)
    result = import_seed(deck_name=args.deck, deck_id=deck_id, language_code=language_code, dry_run=args.dry_run)

    mode = "DRY RUN" if args.dry_run else "IMPORTED"
    print(
        f"\n[{mode}] {result['new_parents']} parents, {result['new_directions']} directions, "
        f"{result['new_media']} media, {result['skipped_guid_collisions']} guid-skipped, "
        f"{result['skipped_non_vocab']} non-vocab-skipped"
    )


if __name__ == "__main__":  # pragma: no cover
    _cli()
