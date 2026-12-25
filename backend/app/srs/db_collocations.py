"""Collocation CRUD mixin for SRSDatabase.

Extracted verbatim from app/srs/database.py (god-module split, stage 4).
Row-level create/read/update/delete/list for collocations, including
upsert_by_guid — the card-adding contract entry point (see
.claude/rules/anki-sync.md "When building a new UI that adds cards").
"""

import re
import sqlite3
from typing import NamedTuple

from app.cards.dictionary_extras import (
    also_keeping_same_meaning,
    also_line,
    dictionary_extras,
    extras_for_new_meaning,
    set_also,
)
from app.cards.pronoun_picture import second_sense_starts_suspended
from app.cards.vocab_notetype import ALSO_FIELD
from app.common.guid import compute_guid
from app.languages import card_surface_variants, same_meaning_partners, zipf_for
from app.models.srs_item import Direction, DirectionState, SRSItem, SRSState
from app.models.syntactic_unit import BackField, SyntacticUnit, deserialize_extras, serialize_extras
from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc
from app.srs.db_base import FLAG_CARD_DATA_SQL, delete_collocation_rows
from app.srs.sense_match import sense_overlap
from app.srs.sentence_card import sibling_group


def _derived_lemma(language_code: str, text: str, word_count: int) -> str | None:
    """The lemma a card gets from its own front when nothing sets one explicitly.

    A single word is found by its casefolded text. A variant front (``mot, imot``)
    and a phrase carry none: the reader matches those per surface and per span.
    """
    if word_count == 1 and len(card_surface_variants(language_code, text)) == 1:
        return text.casefold()
    return None


def _strip_tags(html: str) -> str:
    return re.sub(r"<[^>]+>", "", html).strip()


def spelled_form(text: str, extras: tuple[BackField, ...]) -> str:
    """*text* as its card writes it: the dictionary's marked Spelling when it has one (serbésa)."""
    spelling = next((_strip_tags(f.html) for f in extras if f.label == "Spelling" and _strip_tags(f.html)), "")
    return spelling or text


#: ``dirty_fields`` with ``also`` added once: the next push writes the note's Also field.
_FLAG_ALSO_SQL = """CASE
    WHEN dirty_fields IS NULL OR dirty_fields = '' THEN 'also'
    WHEN (',' || dirty_fields || ',') LIKE '%,also,%' THEN dirty_fields
    ELSE dirty_fields || ',also' END"""


def _with_also_line(extras: tuple[BackField, ...], line: str) -> tuple[BackField, ...]:
    """*extras* with *line* on the Also line, after any line already there, once."""
    current = next((f for f in extras if f.label == ALSO_FIELD), None)
    if current is None:
        return (*extras, BackField(ALSO_FIELD, line, "headword"))
    if line in current.html:
        return extras
    joined = BackField(ALSO_FIELD, f"{current.html}; {line}" if current.html else line, current.tier)
    return tuple(joined if f is current else f for f in extras)


def _without_also_line(extras: tuple[BackField, ...], line: str) -> tuple[BackField, ...]:
    """*extras* with *line* taken off the Also line (its parts join with "; "); no Also field when none is left."""
    current = next((f for f in extras if f.label == ALSO_FIELD), None)
    if current is None:
        return extras
    parts = current.html.split("; ")
    if line not in parts:
        return extras
    rest = "; ".join(p for p in parts if p != line)
    if not rest:
        return tuple(f for f in extras if f is not current)
    joined = BackField(ALSO_FIELD, rest, current.tier)
    return tuple(joined if f is current else f for f in extras)


def _recorded_partners(conn, language_code: str, word: str) -> tuple[str, ...]:
    """The words the picture editor recorded as meaning the same as *word* (tunatale-fau0.5), both ways."""
    rows = conn.execute(
        "SELECT other AS partner FROM same_meaning_pairs WHERE language_code = ? AND kept = ? "
        "UNION SELECT kept FROM same_meaning_pairs WHERE language_code = ? AND other = ?",
        (language_code, word, language_code, word),
    ).fetchall()
    return tuple(sorted(r["partner"] for r in rows))


def _table_words(text: str, lemma: str | None) -> list[str]:
    """The words a card is looked up by in the same-meaning table: its front and its lemma."""
    return list(dict.fromkeys(w for w in (text.strip().casefold(), (lemma or "").casefold()) if w))


def _partner_cards(conn, language_code: str, partner: str) -> list[sqlite3.Row]:
    """The vocab cards of the listed word *partner*, by front or lemma, whose production card is live."""
    return conn.execute(
        """
        SELECT c.id, c.text, c.extras, c.translation, c.disambig_key FROM collocations c
        JOIN collocation_directions d ON d.collocation_id = c.id AND d.direction = 'production'
        WHERE c.language_code = ? AND (lower(c.text) = ? OR c.lemma = ?) AND c.card_type = 'vocab'
          AND d.state != 'suspended'
        ORDER BY c.id
        """,
        (language_code, partner, partner),
    ).fetchall()


def _live_same_meaning_partner(
    conn,
    language_code: str,
    *,
    text: str,
    lemma: str | None,
    translation: str,
    disambig_key: str,
    own_id: int | None = None,
) -> sqlite3.Row | None:
    """The card that a card shares its one meaning with, or None when that is not certain.

    A listed partner's card qualifies when its production card is live (not
    suspended), it is keyed by no sense, and its translation shares a content word
    with *translation*. A false pairing suspends a real production card, a missed one
    costs a duplicate, so anything less certain is no pairing (review F1, 12-02):
    Cebuano ``dayon`` is also "come in, go ahead", which ``gilayon`` is not.

    The table is read by the card's text and its lemma, and partners are matched
    on both, because the listen fronts a Norwegian verb ``å synes`` (lemma
    ``synes``) and the table lists ``synes`` (review F2). *own_id* is the card
    itself once it is stored: its text and lemma can be two listed words.
    """
    if disambig_key:
        return None
    for word in _table_words(text, lemma):
        listed = same_meaning_partners(language_code, word) + _recorded_partners(conn, language_code, word)
        for partner in dict.fromkeys(listed):
            for row in _partner_cards(conn, language_code, partner):
                if (
                    row["id"] != own_id
                    and not row["disambig_key"]
                    and sense_overlap(translation, row["translation"])[0] > 0
                ):
                    return row
    return None


def _write_also(conn, row_id: int, extras: tuple[BackField, ...]) -> None:
    """Store *extras* on a card whose Also line changed, flagged so the next push writes it.

    Flagged even before its note exists (review F4): the run's create_new may mint it
    from an older snapshot, and the push after it clears the flag once linked. A row
    that never gets a note keeps it, and nothing reads it.
    """
    conn.execute(
        "UPDATE collocations SET extras = ?, updated_at = datetime('now'), "
        f"dirty_fields = {_FLAG_ALSO_SQL} WHERE id = ?",
        (serialize_extras(extras), row_id),
    )


def _name_each_other(conn, partner: sqlite3.Row, text: str, extras: tuple[BackField, ...]) -> tuple[BackField, ...]:
    """Write ``also: <text>`` on *partner*; returns *extras* with ``also: <partner>``, for the caller to store."""
    partner_extras = deserialize_extras(partner["extras"])
    extras = _with_also_line(extras, f"also: {spelled_form(partner['text'], partner_extras)}")
    _write_also(conn, partner["id"], _with_also_line(partner_extras, f"also: {spelled_form(text, extras)}"))
    return extras


def _unpair(conn, card: sqlite3.Row, extras: tuple[BackField, ...]) -> tuple[BackField, ...] | None:
    """Take back the pair the insert made for *card*: the line on its partner, and the one in the returned extras.

    None when there is no such pair. It shows as each card naming the other. A pair
    the learner recorded in the picture editor is their own word and is not taken back.
    """
    recorded = {
        p for w in _table_words(card["text"], card["lemma"]) for p in _recorded_partners(conn, card["language_code"], w)
    }
    mine = f"also: {spelled_form(card['text'], extras)}"
    for word in _table_words(card["text"], card["lemma"]):
        for listed in same_meaning_partners(card["language_code"], word):
            if listed in recorded:
                continue
            for partner in _partner_cards(conn, card["language_code"], listed):
                if partner["text"].casefold() in recorded:  # the record holds the front: "å mene", listed as "mene"
                    continue
                partner_extras = deserialize_extras(partner["extras"])
                without_mine = _without_also_line(partner_extras, mine)
                without_theirs = _without_also_line(extras, f"also: {spelled_form(partner['text'], partner_extras)}")
                if without_mine != partner_extras and without_theirs != extras:
                    _write_also(conn, partner["id"], without_mine)
                    return without_theirs
    return None


def extras_paired_again(conn, card: sqlite3.Row, translation: str) -> tuple[BackField, ...]:
    """*card*'s extras once its meaning is *translation*: layers, then same-meaning partner (tunatale-nzld).

    The insert picked both by the meaning the card had then. So the pair it made is
    taken back, and a partner is looked for again by this meaning. That leaves the
    production direction as the insert leaves it: suspended and dirty with a partner,
    new without. A production card that was seen, or suspended for another reason,
    keeps its state and its lines. Writes the partner and the direction; the caller
    stores the extras. Only for a vocab card with no Anki note.
    """
    code, disambig = card["language_code"], card["disambig_key"] or ""
    extras = deserialize_extras(card["extras"])
    production = conn.execute(
        "SELECT state, reps FROM collocation_directions WHERE collocation_id = ? AND direction = 'production'",
        (card["id"],),
    ).fetchone()
    unseen = production is not None and not production["reps"]
    look = unseen and production["state"] == SRSState.NEW.value
    held = False
    if unseen and production["state"] == SRSState.SUSPENDED.value:
        unpaired = _unpair(conn, card, extras)
        if unpaired is not None:
            # A partner the learner recorded still asks for this meaning, so the card stays
            # suspended whatever the gloss says (tunatale-fau0.10).
            held = any(
                _partner_cards(conn, code, partner)
                for word in _table_words(card["text"], card["lemma"])
                for partner in _recorded_partners(conn, code, word)
            )
            extras, look = unpaired, True
    extras = extras_for_new_meaning(code, card["text"], translation, disambig, extras)
    if not look:
        return extras
    partner = _live_same_meaning_partner(
        conn,
        code,
        text=card["text"],
        lemma=card["lemma"],
        translation=translation,
        disambig_key=disambig,
        own_id=card["id"],
    )
    state, dirty = (SRSState.NEW, 0) if partner is None and not held else (SRSState.SUSPENDED, 1)
    if state.value != production["state"]:
        conn.execute(
            "UPDATE collocation_directions SET state = ?, dirty_fsrs = ? "
            "WHERE collocation_id = ? AND direction = 'production'",
            (state.value, dirty, card["id"]),
        )
    return extras if partner is None else _name_each_other(conn, partner, card["text"], extras)


class ExtrasRow(NamedTuple):
    """A vocab card's identity and stored extras, for a TT-side extras backfill."""

    id: int
    text: str
    translation: str
    extras: tuple[BackField, ...]
    anki_note_id: int | None
    disambig_key: str = ""


class DbCollocationsMixin:
    """Collocation CRUD. Mixed into SRSDatabase; relies on SRSDatabaseBase infra."""

    def add_collocation(self, unit: SyntacticUnit, language_code: str | None = None) -> bool:
        """Insert a new collocation; if it already exists, backfill an empty translation.

        New rows get both recognition and production direction rows (defaults),
        except that a new vocab row which is a word's second sense
        (:func:`second_sense_starts_suspended`) starts its recognition direction SUSPENDED and
        dirty, so the mint's sync_push carries ``queue = -1`` to Anki: its front is
        the bare word the first sense already shows (tunatale-ocv3).
        A new vocab row whose listed same-meaning partner has a live production card
        starts its PRODUCTION direction suspended and dirty, for the same reason: a
        picture-only front with two right answers (tunatale-fau0.2). Both rows get an
        ``also: <other>`` line in their Also extras, and the partner is flagged
        ``also`` so the next push writes its note's Also field.
        A new vocab row with no extras of its own gets the language's dictionary
        layers (:func:`dictionary_extras`) here, at creation, rather than waiting
        for the mint and the pull (the owner) or a backfill (a learner with no
        Anki): the mint writes the same note fields, so the pull's extras equal these.
        Single-word units without an explicit lemma get lemma = casefolded text
        so that get_collocation_by_lemma_with_id lookups succeed. Empty strings
        count as missing — pre-Phase-F sync paths sometimes wrote empties.

        Returns True if a new row was inserted, False if it already existed.
        """
        if language_code is None:
            from app.config import settings

            language_code = settings.target_language
        if not unit.lemma:
            unit.lemma = _derived_lemma(language_code, unit.text, unit.word_count) or unit.lemma
        disambig = unit.disambig_key
        guid = compute_guid(unit.text, language_code, disambig)
        is_new = False
        with self._get_conn() as conn:
            # Identity is the case-normalized guid; legacy rows may carry a
            # stale guid that no longer matches the current compute_guid output,
            # so check guid first, then fall back to (text, language_code,
            # disambig_key) which is the actual UNIQUE constraint enforced by
            # the schema. Heal a stale guid in place when the fallback matches.
            existing = conn.execute(
                "SELECT id, guid, translation FROM collocations WHERE guid = ?",
                (guid,),
            ).fetchone()
            if existing is None:
                existing = conn.execute(
                    """
                    SELECT id, guid, translation FROM collocations
                    WHERE text = ? AND language_code = ? AND disambig_key = ?
                    """,
                    (unit.text, language_code, disambig),
                ).fetchone()
            partner = None
            if existing is None:
                is_new = True
                extras = unit.extras
                if not extras and unit.card_type == "vocab":
                    extras = dictionary_extras(language_code, unit.text, unit.translation, disambig)
                # A same-meaning word whose partner has a live production card (tunatale-fau0.2):
                # both notes name the other, and this one's production starts suspended below.
                if unit.card_type == "vocab":
                    partner = _live_same_meaning_partner(
                        conn,
                        language_code,
                        text=unit.text,
                        lemma=unit.lemma,
                        translation=unit.translation,
                        disambig_key=disambig,
                    )
                if partner is not None:
                    extras = _name_each_other(conn, partner, unit.text, extras)
                conn.execute(
                    """
                    INSERT INTO collocations
                        (text, translation, language_code, word_count, unit_difficulty,
                         source, corpus_frequency, lemma, guid, disambig_key, article, extras, grammar, note,
                         source_sentence, sentence_translation, source_lesson_id, source_line_index, card_type,
                         card_data, sibling_group)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        unit.text,
                        unit.translation,
                        language_code,
                        unit.word_count,
                        unit.difficulty,
                        unit.source,
                        unit.frequency,
                        unit.lemma,
                        guid,
                        disambig,
                        unit.article,
                        serialize_extras(extras),
                        unit.grammar,
                        unit.note,
                        unit.source_sentence,
                        unit.source_sentence_translation,
                        unit.source_lesson_id,
                        unit.source_line_index,
                        unit.card_type,
                        unit.card_data,
                        sibling_group(unit),
                    ),
                )
                coll_id = conn.execute(
                    "SELECT id FROM collocations WHERE guid = ?",
                    (guid,),
                ).fetchone()["id"]
            else:
                coll_id = existing["id"]
                if existing["translation"] == "" and unit.translation:
                    conn.execute(
                        "UPDATE collocations SET translation = ? WHERE id = ?",
                        (unit.translation, coll_id),
                    )
                if existing["guid"] != guid:
                    conn.execute(
                        "UPDATE collocations SET guid = ? WHERE id = ?",
                        (guid, coll_id),
                    )
            if unit.card_type == "cloze":
                directions = [Direction.PRODUCTION]
            else:
                directions = [Direction.RECOGNITION, Direction.PRODUCTION]
            today_due_at = due_at_rollover_utc(anki_today()).isoformat()
            suspended = (
                {Direction.RECOGNITION}
                if is_new
                and unit.card_type == "vocab"
                and second_sense_starts_suspended(unit.text, language_code, disambig)
                else set()
            )
            if partner is not None:
                suspended.add(Direction.PRODUCTION)
            for direction in directions:
                state, dirty = (SRSState.SUSPENDED, 1) if direction in suspended else (SRSState.NEW, 0)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO collocation_directions
                        (collocation_id, direction, due_at, state, dirty_fsrs)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (coll_id, direction.value, today_due_at, state.value, dirty),
                )
            self._commit(conn)
        return is_new

    def get_vocab_ids_by_text(self, language_code: str, text: str) -> list[tuple[int, str]]:
        """``(id, disambig_key)`` of every *language_code* vocab card whose front is *text*, case ignored."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT id, disambig_key FROM collocations "
                "WHERE language_code = ? AND card_type = 'vocab' AND lower(text) = lower(?) ORDER BY id",
                (language_code, text),
            ).fetchall()
        return [(r["id"], r["disambig_key"] or "") for r in rows]

    def add_also_line(self, row_id: int, line: str) -> bool:
        """Put *line* on the card's Also line (after any line there) and flag it for the push.

        Returns False, writing nothing, when the line is already there.
        """
        with self._get_conn() as conn:
            row = conn.execute("SELECT extras FROM collocations WHERE id = ?", (row_id,)).fetchone()
            extras = deserialize_extras(row["extras"])
            updated = _with_also_line(extras, line)
            if updated == extras:
                return False
            conn.execute(
                f"UPDATE collocations SET extras = ?, updated_at = datetime('now'), dirty_fields = {_FLAG_ALSO_SQL} "
                "WHERE id = ?",
                (serialize_extras(updated), row_id),
            )
            self._commit(conn)
        return True

    def refresh_dictionary_also(self, row_id: int, given: str) -> tuple[BackField, ...]:
        """Make the dictionary's part of the card's Also line *given*, keeping any same-meaning part; returns the extras.

        No push flag: the mint calls this as it writes the note itself (tunatale-3a69).
        """
        with self._get_conn() as conn:
            row = conn.execute("SELECT extras FROM collocations WHERE id = ?", (row_id,)).fetchone()
            extras = deserialize_extras(row["extras"])
            updated = set_also(extras, also_keeping_same_meaning(given, also_line(extras) or ""))
            if updated != extras:
                conn.execute(
                    "UPDATE collocations SET extras = ?, updated_at = datetime('now') WHERE id = ?",
                    (serialize_extras(updated), row_id),
                )
                self._commit(conn)
        return updated

    def record_same_meaning(self, row_id: int, shown_on_id: int) -> int | None:
        """Record that card *row_id* means what card *shown_on_id* means, and give the pair ONE production card.

        The picture editor's "same meaning" (tunatale-fau0.5): *row_id* takes the
        picture *shown_on_id* already shows. The pair goes in ``same_meaning_pairs``,
        which the mint rule reads beside the shipped table, and both notes get
        ``also: <other>``. A picture-only production front then has one right
        answer: the card with more production reviews keeps its production card,
        a tie goes to the commoner word, and a full tie to the card that showed the
        picture first (design same-answer-words § Appendix). The other card is
        suspended through :meth:`set_suspended`, TT's normal suspend, so the next
        push writes ``queue = -1``. When either production card is already
        suspended, or one card has none (a single-template note), nothing more
        is suspended, and the card that has one counts as the kept card.

        Returns the id whose production card this suspended, or None.
        """
        with self._get_conn() as conn:
            rows = {
                r["id"]: r
                for r in conn.execute(
                    "SELECT c.id, c.text, c.language_code, c.extras, d.state, d.reps FROM collocations c "
                    "LEFT JOIN collocation_directions d ON d.collocation_id = c.id AND d.direction = 'production' "
                    "WHERE c.id IN (?, ?)",
                    (row_id, shown_on_id),
                ).fetchall()
            }
        new, shown = rows[row_id], rows[shown_on_id]
        code = shown["language_code"]
        zipf = zipf_for(code) or (lambda _word: 0.0)

        def standing(row) -> tuple[bool, int, float, bool]:
            return (row["state"] is not None, row["reps"] or 0, zipf(row["text"].casefold()), row["id"] == shown_on_id)

        kept, other = (shown, new) if standing(shown) >= standing(new) else (new, shown)
        with self._get_conn() as conn:
            known = conn.execute(
                "SELECT kept FROM same_meaning_pairs WHERE language_code = ? AND "
                "((kept = ? AND other = ?) OR (kept = ? AND other = ?))",
                (code, *(w.casefold() for w in (kept["text"], other["text"], other["text"], kept["text"]))),
            ).fetchone()
            if known is None:
                conn.execute(
                    "INSERT INTO same_meaning_pairs (language_code, kept, other, recorded_at) "
                    "VALUES (?, ?, ?, datetime('now'))",
                    (code, kept["text"].casefold(), other["text"].casefold()),
                )
                self._commit(conn)
        for this, that in ((kept, other), (other, kept)):
            self.add_also_line(this["id"], f"also: {spelled_form(that['text'], deserialize_extras(that['extras']))}")
        if other["state"] in (None, SRSState.SUSPENDED.value) or kept["state"] == SRSState.SUSPENDED.value:
            return None
        self.set_suspended(other["id"], True, direction=Direction.PRODUCTION)
        return other["id"]

    def remove_also_line(self, row_id: int, line: str) -> bool:
        """Take *line* off the card's Also line (the field goes when nothing is left) and
        flag it for the push, which then writes the shorter line, or an empty field.

        Returns False, writing nothing, when *line* is not one of the line's parts.
        """
        with self._get_conn() as conn:
            row = conn.execute("SELECT extras FROM collocations WHERE id = ?", (row_id,)).fetchone()
            extras = deserialize_extras(row["extras"])
            updated = _without_also_line(extras, line)
            if updated == extras:
                return False
            conn.execute(
                f"UPDATE collocations SET extras = ?, updated_at = datetime('now'), dirty_fields = {_FLAG_ALSO_SQL} "
                "WHERE id = ?",
                (serialize_extras(updated), row_id),
            )
            self._commit(conn)
        return True

    def get_untranslated_collocations(self) -> list[tuple[str, str]]:
        """Return (text, language_code) for all rows with an empty translation."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT text, language_code FROM collocations WHERE translation = ''",
            ).fetchall()
        return [(row["text"], row["language_code"]) for row in rows]

    def backfill_translations(self, glosses: dict[str, str]) -> int:
        """Update rows with empty translations using the provided gloss map."""
        if not glosses:
            return 0
        updated = 0
        with self._get_conn() as conn:
            for text, translation in glosses.items():
                if not translation:
                    continue
                cursor = conn.execute(
                    "UPDATE collocations SET translation = ?, updated_at = datetime('now') "
                    "WHERE text = ? AND translation = ''",
                    (translation, text),
                )
                updated += cursor.rowcount
            self._commit(conn)
        return updated

    def list_vocab_for_extras(self, language_code: str) -> list[ExtrasRow]:
        """Every vocab card of *language_code*, with its extras (tunatale-h0q3.2)."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT id, text, translation, extras, anki_note_id, disambig_key FROM collocations "
                "WHERE language_code = ? AND card_type = 'vocab' ORDER BY id",
                (language_code,),
            ).fetchall()
        return [
            ExtrasRow(
                r["id"],
                r["text"],
                r["translation"],
                deserialize_extras(r["extras"]),
                r["anki_note_id"],
                r["disambig_key"] or "",
            )
            for r in rows
        ]

    def list_drill_card_data(self, language_code: str) -> list[tuple[str, str | None]]:
        """``(disambig_key, card_data)`` of every sentence-keyed row of *language_code*; the caller keeps the drills."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT disambig_key, card_data FROM collocations WHERE language_code = ? AND disambig_key LIKE 'sent:%'",
                (language_code,),
            ).fetchall()
        return [(r["disambig_key"], r["card_data"]) for r in rows]

    def set_extras(self, collocation_id: int, extras: tuple[BackField, ...]) -> None:
        """Replace a card's extras. Only for a deck with no Anki: on a linked card the pull owns them."""
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE collocations SET extras = ?, updated_at = datetime('now') WHERE id = ?",
                (serialize_extras(extras), collocation_id),
            )
            self._commit(conn)

    def get_collocation(self, text: str) -> SRSItem | None:
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM collocations WHERE text = ?", (text,)).fetchone()
            if row is None:
                return None
            return self._row_to_item(conn, row)

    def get_collocation_by_guid(self, guid: str) -> SRSItem | None:
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM collocations WHERE guid = ?", (guid,)).fetchone()
            if row is None:
                return None
            return self._row_to_item(conn, row)

    def get_collocation_id_by_guid(self, guid: str) -> int | None:
        """Return the collocation row id for a guid, or None."""
        with self._get_conn() as conn:
            row = conn.execute("SELECT id FROM collocations WHERE guid = ?", (guid,)).fetchone()
            return row[0] if row else None

    def get_guid_by_collocation_id(self, collocation_id: int) -> str | None:
        """Return the guid for a collocation row id, or None."""
        with self._get_conn() as conn:
            row = conn.execute("SELECT guid FROM collocations WHERE id = ?", (collocation_id,)).fetchone()
            return row["guid"] if row else None

    def get_collocation_by_anki_card_id(self, anki_card_id: int) -> SRSItem | None:
        """The row one of whose directions is linked to Anki card *anki_card_id*.

        How a card of a shared "TT Sentence" note finds its row (tunatale-h0q3.55):
        the note id names several rows, the card id exactly one.
        """
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT c.* FROM collocations c JOIN collocation_directions d ON d.collocation_id = c.id "
                "WHERE d.anki_card_id = ? LIMIT 1",
                (anki_card_id,),
            ).fetchone()
            return None if row is None else self._row_to_item(conn, row)

    def get_collocation_by_anki_note_id(self, anki_note_id: int) -> SRSItem | None:
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM collocations WHERE anki_note_id = ? LIMIT 1", (anki_note_id,)).fetchone()
            if row is None:
                return None
            return self._row_to_item(conn, row)

    def set_base_collocation_id(self, cloze_id: int, base_id: int) -> None:
        """Record that the base cloze *cloze_id* carries production for *base_id*.

        TT-local bookkeeping: no USN, no Anki write, no guid change. The two rows
        stay separate because sync maps one Anki note to one collocation, but
        this is what stops the reader treating them as two different words.
        """
        with self._get_conn() as conn:
            conn.execute("UPDATE collocations SET base_collocation_id = ? WHERE id = ?", (base_id, cloze_id))
            self._commit(conn)

    def get_base_collocation_id(self, cloze_id: int) -> int | None:
        """The word a base cloze covers, or None when it covers none."""
        with self._get_conn() as conn:
            row = conn.execute("SELECT base_collocation_id FROM collocations WHERE id = ?", (cloze_id,)).fetchone()
        return None if row is None else row["base_collocation_id"]

    def get_covering_cloze(self, base_id: int) -> tuple[int, SRSItem] | None:
        """The base cloze that carries production for *base_id*, if one exists.

        This is the whole point of the link: one call answers "does this word
        have a production card?" for a word whose production card lives on a
        separate Cloze note. Callers that ask it of the vocab row alone get
        ``None`` for the production direction and conclude, wrongly, that the
        word has no production track at all.
        """
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM collocations WHERE base_collocation_id = ? AND card_type = 'cloze' LIMIT 1",
                (base_id,),
            ).fetchone()
            if row is None:
                return None
            return row["id"], self._row_to_item(conn, row)

    def get_created_at_by_guid(self, guid: str) -> str | None:
        """Return the ISO timestamp from collocations.created_at for the given guid,
        or None if no row matches. Used by sync_create_new to sort items so newer
        cards get higher cards.due.

        ⚠️ That ordering surfaces the newest card FIRST only under Descending
        position gather, which is the Slovene deck's setting and not the Norwegian
        one's (Layer 83). Under DECK gather the same allocation puts fresh adds
        last. Unresolved here on purpose — the fix is the mint/add allocator, in
        tunatale-uze6's second half, not this accessor.
        """
        with self._get_conn() as conn:
            row = conn.execute("SELECT created_at FROM collocations WHERE guid = ?", (guid,)).fetchone()
            return row["created_at"] if row else None

    def rewrite_lesson_rows(
        self, updates: list[tuple[int, SyntacticUnit, bool]], drop_media: dict[int, set[str]]
    ) -> None:
        """Rewrite lesson rows from their corrected cards, all in ONE transaction (tunatale-adxy).

        Each row's text, translation, sentence, word count, ``card_data`` and key
        follow its unit; its guid, source, sibling group and review state stay. The
        guid of a lesson row is TT-internal: it is never recomputed from the text,
        so it is not moved (``update_collocation_fields`` would move it). A row whose
        flag is set gets ``card_data`` in ``dirty_fields``, so the next push rebuilds
        its note. ``drop_media`` deletes those media kinds of each row: a take of a
        text the card no longer says.
        """
        with self._get_conn() as conn:
            for row_id, unit, flag in updates:
                conn.execute(
                    "UPDATE collocations SET text = ?, translation = ?, source_sentence = ?, word_count = ?, "
                    "card_data = ?, disambig_key = ?, updated_at = datetime('now') WHERE id = ?",
                    (
                        unit.text,
                        unit.translation,
                        unit.source_sentence,
                        unit.word_count,
                        unit.card_data,
                        unit.disambig_key,
                        row_id,
                    ),
                )
                if flag:
                    conn.execute(f"UPDATE collocations SET dirty_fields = {FLAG_CARD_DATA_SQL} WHERE id = ?", (row_id,))
            for row_id, kinds in drop_media.items():
                for kind in sorted(kinds):
                    conn.execute("DELETE FROM media WHERE collocation_id = ? AND kind = ?", (row_id, kind))
            self._commit(conn)

    def get_collocation_by_id(self, row_id: int) -> tuple[int, SRSItem, str] | None:
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM collocations WHERE id = ?", (row_id,)).fetchone()
            if row is None:
                return None
            return (row["id"], self._row_to_item(conn, row), row["language_code"])

    def update_collocation_fields(self, row_id: int, *, text: str, translation: str) -> None:
        """Update text and translation for a collocation by id.

        When `text` changes, the computed guid updates accordingly.
        Changed fields are appended to dirty_fields for sync tracking.

        A rename also moves the lemma when that lemma came from the old text, so
        a lesson finds the card under its new spelling (Cebuano ``sayis`` renamed
        ``sais`` kept lemma ``sayis`` and stopped matching ``sais``). A lemma set
        apart from the text (an inflected card under its root) is left alone. The
        cached phrase ``lemma_key`` is dropped; the reader rebuilds a NULL one.
        """
        try:
            with self._get_conn() as conn:
                cur = conn.execute(
                    "SELECT language_code, text, translation, dirty_fields, disambig_key, lemma, lemma_key, word_count"
                    " FROM collocations WHERE id = ?",
                    (row_id,),
                ).fetchone()
                if cur is None:
                    return
                disambig = cur["disambig_key"] if cur["disambig_key"] is not None else ""
                new_guid = compute_guid(text, cur["language_code"], disambig)
                changed: set[str] = set()
                if text != cur["text"]:
                    changed.add("text")
                if translation != cur["translation"]:
                    changed.add("translation")
                existing = {f for f in (cur["dirty_fields"] or "").split(",") if f}
                merged = ",".join(sorted(existing | changed))
                lemma, lemma_key = cur["lemma"], cur["lemma_key"]
                if "text" in changed:
                    lemma_key = None
                    language, word_count = cur["language_code"], cur["word_count"]
                    if not lemma or lemma == _derived_lemma(language, cur["text"], word_count):
                        lemma = _derived_lemma(language, text, word_count)
                conn.execute(
                    "UPDATE collocations SET text = ?, translation = ?, guid = ?, lemma = ?, lemma_key = ?, "
                    "dirty_fields = ?, updated_at = datetime('now') WHERE id = ?",
                    (text, translation, new_guid, lemma, lemma_key, merged, row_id),
                )
                self._commit(conn)
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"text already exists: {text!r}") from exc

    def relabel_collocation(self, row_id: int, *, text: str, disambig_key: str) -> None:
        """Give a row the text and key its Anki note was ALREADY renamed to. No dirty flag.

        For a writer that renamed the note itself in the same envelope
        (``merge_pair_cards``): the guid follows both, and the lemma follows the
        text as in :meth:`update_collocation_fields`. Raises ``ValueError`` if the
        new guid belongs to another row.
        """
        try:
            with self._get_conn() as conn:
                cur = conn.execute(
                    "SELECT language_code, text, lemma, word_count FROM collocations WHERE id = ?", (row_id,)
                ).fetchone()
                language, word_count = cur["language_code"], cur["word_count"]
                lemma = cur["lemma"]
                if not lemma or lemma == _derived_lemma(language, cur["text"], word_count):
                    lemma = _derived_lemma(language, text, word_count)
                conn.execute(
                    "UPDATE collocations SET text = ?, disambig_key = ?, guid = ?, lemma = ?, lemma_key = NULL, "
                    "updated_at = datetime('now') WHERE id = ?",
                    (text, disambig_key, compute_guid(text, language, disambig_key), lemma, row_id),
                )
                self._commit(conn)
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"text already exists: {text!r}") from exc

    def set_cloze_sentence(self, row_id: int, sentence: str, translation: str) -> None:
        """Replace a cloze collocation's sentence AND its translation, flagged for sync.

        The Cards viewer's "Cloze sentence…" control (tunatale-keb0) rewrites a
        cloze whose blank admitted more than one right answer. It stops here: the
        row is written and marked dirty, and ``sync_push`` carries it into Anki
        via ``OfflineWriter.update_cloze_text``. Nothing on a request path may
        open the collection (``.claude/rules/anki-safety-core.md``).

        ⚠️ ``translation`` is REQUIRED, not optional, and that is the whole
        reason this signature changed. The first version wrote ``source_sentence``
        alone, which left ``sentence_translation`` describing the sentence that
        had just been replaced — an English line under a Norwegian sentence it
        does not translate, on both the ``/review`` back and the Anki note's Back
        Extra. Passing ``""`` to mean "no translation available" is deliberate
        and correct; there is no overload that means "leave the old one".

        ⚠️ The guid is deliberately NOT recomputed. Unlike the Anki note's guid,
        which ``create_cloze_note`` derives from the cloze TEXT, a collocation's
        guid is built from its ``text`` — the word — so the sentence is not part
        of it. Recomputing would strand the row's ``anki_note_id`` link and the
        ``base_collocation_id`` link to the word this cloze covers.

        Both dirty flags are needed and they do different jobs: ``source_sentence``
        routes to ``update_cloze_text`` (field 0, so also ``sfld``/``csum``/guid),
        while ``sentence_translation`` is what rebuilds Back Extra — and Back Extra
        is also where the sentence ``[sound:]`` is re-emitted, so a re-synthesized
        clip reaches the note through this same flag.

        Dirty flags are merged, never replaced: a sentence rewrite must not
        discard a translation edit still waiting to push.
        """
        with self._get_conn() as conn:
            cur = conn.execute("SELECT dirty_fields FROM collocations WHERE id = ?", (row_id,)).fetchone()
            if cur is None:
                return
            existing = {f for f in (cur["dirty_fields"] or "").split(",") if f}
            merged = ",".join(sorted(existing | {"source_sentence", "sentence_translation"}))
            conn.execute(
                "UPDATE collocations SET source_sentence = ?, sentence_translation = ?, dirty_fields = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (sentence, translation, merged, row_id),
            )
            self._commit(conn)

    def set_grammar(self, row_id: int, grammar: str) -> None:
        """Replace a row's grammar hint, flagged so ``sync_push`` rebuilds the cloze's Back
        Extra (tunatale-h0q3.35). Dirty flags are merged, never replaced."""
        with self._get_conn() as conn:
            cur = conn.execute("SELECT dirty_fields FROM collocations WHERE id = ?", (row_id,)).fetchone()
            existing = {f for f in (cur["dirty_fields"] or "").split(",") if f}
            conn.execute(
                "UPDATE collocations SET grammar = ?, dirty_fields = ?, updated_at = datetime('now') WHERE id = ?",
                (grammar, ",".join(sorted(existing | {"grammar"})), row_id),
            )
            self._commit(conn)

    def delete_collocation(self, row_id: int) -> None:
        with self._get_conn() as conn:
            row = conn.execute("SELECT text FROM collocations WHERE id = ?", (row_id,)).fetchone()
            if row is not None:
                _flag_line_of_deleted(conn, [row_id])
                conn.execute("DELETE FROM violations WHERE collocation_text = ?", (row["text"],))
                delete_collocation_rows(conn, [row_id])
                self._commit(conn)

    def delete_collocations(self, row_ids: list[int]) -> int:
        if not row_ids:
            return 0
        placeholders = ",".join("?" * len(row_ids))
        with self._get_conn() as conn:
            rows = conn.execute(f"SELECT text FROM collocations WHERE id IN ({placeholders})", row_ids).fetchall()
            texts = [r["text"] for r in rows]
            if texts:
                text_ph = ",".join("?" * len(texts))
                conn.execute(f"DELETE FROM violations WHERE collocation_text IN ({text_ph})", texts)
            _flag_line_of_deleted(conn, row_ids)
            delete_collocation_rows(conn, row_ids)
            self._commit(conn)
        return len(texts)

    def untrack_collocation(self, row_id: int) -> dict[str, str]:
        """Remove a collocation from the user's learning queue.

        If the row was never pushed to Anki (anki_note_id IS NULL), delete it
        outright (cascade deletes both direction rows). Otherwise suspend both
        directions and mark dirty_fsrs=1 so the next Anki push suspends the card.

        Returns {"action": "deleted"} or {"action": "suspended"}.
        """
        with self._get_conn() as conn:
            row = conn.execute("SELECT anki_note_id FROM collocations WHERE id = ?", (row_id,)).fetchone()
            if row is None:
                return {"action": "deleted"}
            if row["anki_note_id"] is None:
                conn.execute(
                    "DELETE FROM violations WHERE collocation_text = (SELECT text FROM collocations WHERE id = ?)",
                    (row_id,),
                )
                delete_collocation_rows(conn, [row_id])
                self._commit(conn)
                return {"action": "deleted"}
            conn.execute(
                "UPDATE collocation_directions SET state = 'suspended', dirty_fsrs = 1 WHERE collocation_id = ?",
                (row_id,),
            )
            conn.execute(
                "UPDATE collocations SET updated_at = datetime('now') WHERE id = ?",
                (row_id,),
            )
            self._commit(conn)
            return {"action": "suspended"}

    def list_collocations(
        self,
        limit: int = 50,
        offset: int = 0,
        search: str | None = None,
        state: SRSState | None = None,
        order_by: str = "text",
        order_dir: str = "asc",
        order_direction: Direction = Direction.RECOGNITION,
    ) -> tuple[list[tuple[int, SRSItem, str]], int]:
        """Paginated browse for the admin UI. Returns (rows, total_count)."""
        parent_columns = {"text", "translation"}
        direction_columns = {
            "state": "state",
            "due_date": "due_at",
            "due_at": "due_at",
            "fsrs_difficulty": "fsrs_difficulty",
            "reps": "reps",
            "lapses": "lapses",
            "last_review": "last_review",
        }
        _VALID_ORDER_DIR = {"asc", "desc"}

        if order_by not in parent_columns and order_by not in direction_columns:
            raise ValueError(f"Invalid order_by: {order_by!r}")
        if order_dir not in _VALID_ORDER_DIR:
            raise ValueError(f"Invalid order_dir: {order_dir!r}")

        conditions: list[str] = []
        params: list = []

        if search:
            conditions.append("(c.text LIKE ? OR c.translation LIKE ?)")
            params.extend([f"%{search}%", f"%{search}%"])
        if state is not None:
            conditions.append("d_filter.state = ?")
            params.append(state.value)

        # d_filter is a direction row used for state filter + ordering by direction columns.
        # It is always joined on the requested order_direction.
        join = "LEFT JOIN collocation_directions d_filter ON d_filter.collocation_id = c.id AND d_filter.direction = ?"
        join_params = [order_direction.value]

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

        order_expr = f"c.{order_by}" if order_by in parent_columns else f"d_filter.{direction_columns[order_by]}"
        # A search ranks by how a card matches before the chosen sort (tunatale-5j33):
        # 0 the card is the word, 1 its lemma is, 2 its text starts with it, 3 a
        # later word does, 4 its text holds it, 5 only its English does. Searching
        # 'ta' on the Norwegian deck listed statsbudsjett above the ta card.
        rank_expr, rank_params = "", []
        if search:
            rank_expr = (
                "CASE WHEN lower(c.text) = lower(?) THEN 0 WHEN lower(c.lemma) = lower(?) THEN 1"
                " WHEN c.text LIKE ? THEN 2 WHEN c.text LIKE ? THEN 3 WHEN c.text LIKE ? THEN 4 ELSE 5 END, "
            )
            rank_params = [search, search, f"{search}%", f"% {search}%", f"%{search}%"]

        count_sql = f"SELECT COUNT(*) FROM collocations c {join} {where}"
        # Content-based tie-breakers: without them, which tied rows survive the
        # LIMIT depends on rowid (insertion) order — nondeterministic for callers
        # like build_learner_snapshot that need a pure function of DB contents.
        rows_sql = (
            f"SELECT c.* FROM collocations c {join} {where} "
            f"ORDER BY {rank_expr}{order_expr} {order_dir}, c.text ASC, c.id ASC LIMIT ? OFFSET ?"
        )

        with self._get_conn() as conn:
            total = conn.execute(count_sql, join_params + params).fetchone()[0]
            rows = conn.execute(rows_sql, join_params + params + rank_params + [limit, offset]).fetchall()
            result = [(r["id"], self._row_to_item(conn, r), r["language_code"]) for r in rows]
        return result, total

    def count_vocab_with_text(self, text: str, language_code: str) -> int:
        """How many VOCAB rows in *language_code* carry exactly *text*.

        More than one means homographs: one spelling, several words, told apart
        by disambig (the deck's Word class). Each gets its own cloze
        (tunatale-umbu), so anything keyed by the spelling alone must know.
        """
        with self._get_conn() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM collocations WHERE text = ? AND language_code = ? AND card_type = 'vocab'",
                (text, language_code),
            ).fetchone()[0]

    def count_collocations(self) -> int:
        with self._get_conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM collocations").fetchone()[0]

    # ── Anki-surface methods ───────────────────────────────────────────

    def upsert_by_guid(
        self,
        unit: SyntacticUnit,
        language_code: str,
        directions: dict[Direction, DirectionState],
        anki_note_id: int | None = None,
    ) -> int:
        """Insert parent row if new, else update parent scalar fields.

        Per-direction idempotency: if an existing direction has reps > 0,
        only update anki_card_id (preserve TunaTale-local review progress).
        If reps == 0, refresh all FSRS fields from the supplied state.
        Returns the collocation id.
        """
        guid = compute_guid(unit.text, language_code, unit.disambig_key)
        # Backfill missing single-word lemma so by-lemma lookups keep working;
        # mirrors add_collocation. Empty strings count as missing. Variant fronts
        # ('mot, imot') are exempt — matched via the reader's per-surface index.
        if not unit.lemma:
            unit.lemma = _derived_lemma(language_code, unit.text, unit.word_count) or unit.lemma
        with self._get_conn() as conn:
            row = conn.execute("SELECT id, lemma FROM collocations WHERE guid = ?", (guid,)).fetchone()
            if row is None:
                cursor = conn.execute(
                    """
                    INSERT INTO collocations
                        (text, translation, language_code, word_count, unit_difficulty,
                         source, corpus_frequency, lemma, guid, anki_note_id, disambig_key,
                         article, extras, grammar, note, source_sentence, sentence_translation,
                         source_lesson_id, source_line_index, card_type, card_data, sibling_group)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        unit.text,
                        unit.translation,
                        language_code,
                        unit.word_count,
                        unit.difficulty,
                        unit.source,
                        unit.frequency,
                        unit.lemma,
                        guid,
                        anki_note_id,
                        unit.disambig_key,
                        unit.article,
                        serialize_extras(unit.extras),
                        unit.grammar,
                        unit.note,
                        unit.source_sentence,
                        unit.source_sentence_translation,
                        unit.source_lesson_id,
                        unit.source_line_index,
                        unit.card_type,
                        unit.card_data,
                        sibling_group(unit),
                    ),
                )
                coll_id = cursor.lastrowid
                for direction, state in directions.items():
                    conn.execute(
                        """
                        INSERT INTO collocation_directions
                            (collocation_id, direction, stability, fsrs_difficulty, due_at,
                             reps, lapses, state, last_review, anki_card_id, anki_due, left)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            coll_id,
                            direction.value,
                            state.stability,
                            state.difficulty,
                            state.due_at.isoformat(),
                            state.reps,
                            state.lapses,
                            state.state.value,
                            state.last_review.isoformat() if state.last_review else None,
                            state.anki_card_id,
                            state.anki_due,
                            state.left,
                        ),
                    )
            else:
                coll_id = row["id"]
                # Preserve an existing non-empty lemma if the incoming row is empty.
                resolved_lemma = unit.lemma if unit.lemma else row["lemma"]
                conn.execute(
                    """
                    UPDATE collocations SET
                        translation = ?, word_count = ?, unit_difficulty = ?,
                        source = ?, corpus_frequency = ?, lemma = ?,
                        anki_note_id = COALESCE(?, anki_note_id),
                        updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (
                        unit.translation,
                        unit.word_count,
                        unit.difficulty,
                        unit.source,
                        unit.frequency,
                        resolved_lemma,
                        anki_note_id,
                        coll_id,
                    ),
                )
                for direction, state in directions.items():
                    dir_row = conn.execute(
                        "SELECT reps FROM collocation_directions WHERE collocation_id = ? AND direction = ?",
                        (coll_id, direction.value),
                    ).fetchone()
                    if dir_row is None:
                        conn.execute(
                            """
                            INSERT INTO collocation_directions
                                (collocation_id, direction, stability, fsrs_difficulty, due_at,
                                 reps, lapses, state, last_review, anki_card_id, anki_due, left)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                coll_id,
                                direction.value,
                                state.stability,
                                state.difficulty,
                                state.due_at.isoformat(),
                                state.reps,
                                state.lapses,
                                state.state.value,
                                state.last_review.isoformat() if state.last_review else None,
                                state.anki_card_id,
                                state.anki_due,
                                state.left,
                            ),
                        )
                    elif dir_row["reps"] > 0:
                        conn.execute(
                            """
                            UPDATE collocation_directions SET
                                state = ?, due_at = ?, anki_card_id = ?,
                                anki_due = ?, left = ?
                            WHERE collocation_id = ? AND direction = ?
                            """,
                            (
                                state.state.value,
                                state.due_at.isoformat(),
                                state.anki_card_id,
                                state.anki_due,
                                state.left,
                                coll_id,
                                direction.value,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE collocation_directions SET
                                stability = ?, fsrs_difficulty = ?, due_at = ?,
                                reps = ?, lapses = ?, state = ?, last_review = ?,
                                anki_card_id = ?, anki_due = ?, left = ?
                            WHERE collocation_id = ? AND direction = ?
                            """,
                            (
                                state.stability,
                                state.difficulty,
                                state.due_at.isoformat(),
                                state.reps,
                                state.lapses,
                                state.state.value,
                                state.last_review.isoformat() if state.last_review else None,
                                state.anki_card_id,
                                state.anki_due,
                                state.left,
                                coll_id,
                                direction.value,
                            ),
                        )
            self._commit(conn)
        return coll_id


def _flag_line_of_deleted(conn: sqlite3.Connection, row_ids: list[int]) -> None:
    """Flag the linked siblings of rows about to be deleted (tunatale-h0q3.55).

    The rows of a line are cards of one "TT Sentence" note. A deleted row's
    cloze must leave that note and its card be graved, which the next push does
    when it rebuilds the note from the line's remaining rows; this flag is what
    makes it rebuild. A line deleted whole leaves its note in Anki, as a deleted
    vocab row leaves its note (nothing here reaches Anki).
    """
    placeholders = ",".join("?" * len(row_ids))
    conn.execute(
        f"""
        UPDATE collocations SET dirty_fields = {FLAG_CARD_DATA_SQL}
        WHERE anki_note_id IS NOT NULL
          AND id NOT IN ({placeholders})
          AND sibling_group IN (
            SELECT sibling_group FROM collocations WHERE id IN ({placeholders}) AND sibling_group IS NOT NULL
          )
        """,
        [*row_ids, *row_ids],
    )
