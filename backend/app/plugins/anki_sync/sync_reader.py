"""OfflineReader — read NoteRecords from a raw sqlite3 connection to collection.anki2.

Moved verbatim out of ``app/anki/sync.py`` (Phase 9 mechanical split).
``app.plugins.anki_sync.sync`` re-exports ``OfflineReader``, so existing imports keep working.
"""

from __future__ import annotations

import sqlite3
from contextlib import suppress

from app.cards.field_map import get_profile
from app.cards.sentence_notetype import NAME as SENTENCE_NOTETYPE
from app.languages import get_l2_css_class, get_l2_scorer
from app.models.syntactic_unit import BackField
from app.plugins.anki_sync.production_card import IMAGE_FIELD
from app.plugins.anki_sync.sqlite_reader import (
    extract_disambig_from_fields,
    extract_l2_from_fields,
    extract_translation,
    extract_via_profile,
    fetch_cards_for_notes,
    fetch_notes_for_deck_tree,
)
from app.plugins.anki_sync.sync_common import (
    CardRecord,
    ClozeMaterial,
    NoteRecord,
    _ms_to_datetime,
    extract_cloze_note,
    extract_cloze_sentence_translation,
    extract_cloze_translation,
)


class OfflineReader:
    """Read NoteRecords from a raw sqlite3.Connection to collection.anki2."""

    def __init__(self, conn: sqlite3.Connection, deck_name: str, *, language_code: str) -> None:
        self._conn = conn
        self._deck_name = deck_name
        # Decides which notetype profiles apply (a language may own one) and so
        # what each card's ord means — see field_map.get_profile.
        self._language_code = language_code
        # The L2 markup class the field parsers look for. Resolved once here (not
        # per note) and never a literal — a Slovene class read against a Norwegian
        # deck silently returns the English gloss as the L2. See get_l2_css_class.
        self._l2_css_class = get_l2_css_class(language_code)
        # Language-specific: see get_l2_scorer. None makes the reader RAISE
        # rather than score a note with another language's letters.
        self._l2_scorer = get_l2_scorer(language_code)

    def get_revlog_for_card(self, card_id: int, after_ms: int = 0) -> list[sqlite3.Row]:
        """Return revlog rows for *card_id* with id > *after_ms*.

        Used by Stage 0 to ingest Anki revlog into tt_revlog during sync_pull.
        """
        return self._conn.execute(
            "SELECT id, ease, ivl, lastIvl, factor, time, type FROM revlog WHERE cid = ? AND id > ? ORDER BY id",
            (card_id, after_ms),
        ).fetchall()

    def get_cloze_material(self, note_id: int) -> ClozeMaterial:
        """Everything the cloze fallback needs from *note_id*, resolved by profile.

        Keeps deck field names and the deck's own part-of-speech vocabulary in
        the reader — the same place ``extract_via_profile`` already resolves
        them — so the promotion phase works in plain data. A notetype with no
        profile, or one that declares no cloze source, yields empty strings and
        no UPOS, which routes the word to the (unbuilt) LLM tier rather than to
        a guess.
        """
        row = self._conn.execute("SELECT flds, mid FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row is None:
            return ClozeMaterial("", "", None)
        name_row = self._conn.execute("SELECT name FROM notetypes WHERE id = ?", (row["mid"],)).fetchone()
        profile = get_profile(name_row["name"], self._language_code) if name_row is not None else None
        if profile is None:
            return ClozeMaterial("", "", None)

        names = [r[0] for r in self._conn.execute("SELECT name FROM fields WHERE ntid = ? ORDER BY ord", (row["mid"],))]
        parts = row["flds"].split("\x1f")

        def _field(field_name: str | None) -> str:
            if field_name is None or field_name not in names:
                return ""
            idx = names.index(field_name)
            return parts[idx] if idx < len(parts) else ""

        upos = profile.disambig_upos.get(_field(profile.disambig).strip().casefold())
        return ClozeMaterial(_field(profile.examples), _field(profile.inflections), upos)

    def get_recognition_only_share(self):
        """How much of this reader's deck sits on recognition-only notetypes.

        A pure read, delegated to ``recognition_only_share`` — the reader owns
        the deck name and the connection, so the tripwire on ``AnkiSync`` does
        not have to be handed either.
        """
        from app.plugins.anki_sync.production_card import recognition_only_share

        return recognition_only_share(self._conn, self._deck_name)

    def get_notetype_field_names(self, name: str) -> tuple[str, ...] | None:
        """The field names of notetype *name* in ord order, or ``None`` when the collection has no such
        notetype (or no notetypes table: minimal/synthetic collections)."""
        try:
            row = self._conn.execute("SELECT id FROM notetypes WHERE name = ?", (name,)).fetchone()
        except sqlite3.OperationalError:
            return None
        if row is None:
            return None
        return tuple(r[0] for r in self._conn.execute("SELECT name FROM fields WHERE ntid = ? ORDER BY ord", (row[0],)))

    def get_grave_note_ids(self) -> set[int]:
        """Return the note ids in Anki's ``graves`` table (``type=1``).

        A grave is Anki's tombstone for a deleted row (``type``: 0=card,
        1=note, 2=deck). `detect_and_reset_orphans` uses note graves to tell an
        *intentional* delete (honor it — hard-delete the TT collocation) from a
        card merely missing after a wipe (recover it). Returns an empty set when
        the table is absent (minimal/synthetic collections).
        """
        try:
            rows = self._conn.execute("SELECT oid FROM graves WHERE type = 1").fetchall()
        except sqlite3.OperationalError:
            return set()
        return {int(r[0]) for r in rows}

    def get_grave_card_ids(self) -> set[int]:
        """Return the card ids in Anki's ``graves`` table (``type=0``).

        `detect_and_reset_orphans` honours a card grave only for a sentence row
        whose card is also missing (Layer 111): the learner edited its cloze out
        and ran Empty Cards. Card ids are ``note_id + ord`` and graves are never
        pruned, so a grave alone does not mean the card is gone. Returns an empty
        set when the table is absent (minimal/synthetic collections).
        """
        try:
            rows = self._conn.execute("SELECT oid FROM graves WHERE type = 0").fetchall()
        except sqlite3.OperationalError:
            return set()
        return {int(r[0]) for r in rows}

    def get_note_records(self) -> list[NoteRecord]:
        # The whole tree: a language's cards may live only in subdecks
        # (tunatale-w4m7.8). A deck with no subdecks reads exactly as before.
        notes = fetch_notes_for_deck_tree(self._conn, self._deck_name)
        if not notes:
            return []

        note_ids = [n.id for n in notes]
        cards = fetch_cards_for_notes(self._conn, note_ids, language_code=self._language_code)

        # Fetch last review timestamp from revlog for each card
        cid_list = [c.id for c in cards]
        last_revlog_ms: dict[int, int] = {}
        first_revlog_ms: dict[int, int] = {}
        if cid_list:  # pragma: no branch
            placeholders = ",".join("?" * len(cid_list))
            rows = self._conn.execute(
                f"SELECT cid, MIN(id), MAX(id) FROM revlog WHERE cid IN ({placeholders}) GROUP BY cid",
                cid_list,
            ).fetchall()
            for cid, min_ms, max_ms in rows:
                first_revlog_ms[cid] = min_ms
                last_revlog_ms[cid] = max_ms

        cards_by_note: dict[int, list] = {}
        for c in cards:
            cards_by_note.setdefault(c.note_id, []).append(c)

        # Detect Cloze notetype — its back_extra field (fields[1]) is HTML, not plain text
        cloze_mid = None
        try:
            cloze_mid_row = self._conn.execute("SELECT id FROM notetypes WHERE name = 'Cloze'").fetchone()
            cloze_mid = cloze_mid_row[0] if cloze_mid_row else None
        except sqlite3.OperationalError:
            pass  # notetypes table may not exist in test/minimal collections

        # The "TT Sentence" notetype (tunatale-h0q3.55): TT authors every field of
        # it from the row's card_data, so nothing is parsed back; the record only
        # carries the cards' schedules, which sync_pull resolves card by card.
        sentence_mid = None
        with suppress(sqlite3.OperationalError):
            row = self._conn.execute("SELECT id FROM notetypes WHERE name = ?", (SENTENCE_NOTETYPE,)).fetchone()
            sentence_mid = row[0] if row else None

        records = []
        for note in notes:
            is_cloze = cloze_mid is not None and note.mid == cloze_mid
            is_sentence_note = sentence_mid is not None and note.mid == sentence_mid
            if is_sentence_note:
                translation = sentence_translation = l2_text = disambig_key = ""
                note_text = None
                article = None
                extras = None
            elif is_cloze:
                back_extra = note.fields[1] if len(note.fields) > 1 else ""
                translation = extract_cloze_translation(back_extra)
                sentence_translation = extract_cloze_sentence_translation(back_extra)
                note_text = extract_cloze_note(back_extra)
                # The Cloze notetype puts the sentence in Text (fields[0]) by
                # construction; Back Extra is the English and the answer. Scoring
                # both demanded an L2 scorer, which Tagalog does not have, so a
                # Tagalog sync died on TT's own clozes (2026-09-23).
                l2_text = extract_l2_from_fields(note.fields[:1], self._l2_css_class, self._l2_scorer)
                disambig_key = ""
                article = None
                extras: tuple[BackField, ...] | None = None
            else:
                profile_result = extract_via_profile(note, self._l2_css_class, self._language_code)
                if profile_result is not None:
                    l2_text, translation, disambig_key, article, extras = profile_result
                else:
                    l2_text = extract_l2_from_fields(note.fields, self._l2_css_class, self._l2_scorer)
                    translation = extract_translation(note.fields[1]) if len(note.fields) > 1 else ""
                    disambig_key = extract_disambig_from_fields(note.fields)
                    article = None
                    extras = None
                note_text = None
            card_records = [
                CardRecord(
                    anki_card_id=c.id,
                    ord=c.ord,
                    direction=c.direction,
                    queue=c.queue,
                    reps=c.reps,
                    lapses=c.lapses,
                    card_type=c.card_type,
                    stability=c.fsrs_state.stability,
                    difficulty=c.fsrs_state.difficulty,
                    due_at=c.fsrs_state.due_at,
                    anki_due=c.fsrs_state.anki_due,
                    anki_card_mod=c.mod,
                    # Learning/relearning cards (queue=1) have no day-level FSRS
                    # last_review, and a `data={}`/no-`lrt` card (the biti-cloze
                    # cohort) has none from data either — fall back to the latest
                    # revlog timestamp so a just-graded card is never left NULL.
                    last_review=c.fsrs_state.last_review or _ms_to_datetime(last_revlog_ms.get(c.id)),
                    last_review_ms=last_revlog_ms.get(c.id),
                    first_review_ms=first_revlog_ms.get(c.id),
                    left=c.fsrs_state.left,
                    # When Anki's data has no real FSRS state (lrt-only / empty),
                    # the stability/difficulty above are placeholder defaults —
                    # mark fsrs_known=False so sync_pull preserves TT's values
                    # instead of clobbering them (the 'stuck at 1.0' bug).
                    fsrs_known=c.fsrs_known,
                )
                for c in cards_by_note.get(note.id, [])
            ]
            records.append(
                NoteRecord(
                    anki_note_id=note.id,
                    anki_guid=note.anki_guid,
                    l2_text=l2_text,
                    translation=translation,
                    sentence_translation=sentence_translation if is_cloze or is_sentence_note else "",
                    note=note_text,
                    disambig_key=disambig_key,
                    article=article,
                    extras=extras,
                    mod=note.mod,
                    cards=card_records,
                    is_cloze=is_cloze or is_sentence_note,
                    sentence_note=is_sentence_note,
                    image_field=IMAGE_FIELD in note.field_names if note.field_names else None,
                )
            )
        return records
