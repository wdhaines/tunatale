"""Sync-coordination mixin for SRSDatabase.

Extracted verbatim from app/srs/database.py (god-module split, stage 5).
Dirty-FSRS / dirty-field tracking, Anki ID mapping, orphan/grave
handling — the TT side of the sync seam. Anki-parity danger zone — see
.claude/rules/anki-queue-parity.md and .claude/rules/anki-sync.md
before changing anything here.
"""

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, NamedTuple

from app.cards.dictionary_extras import also_line
from app.cards.field_map import upos_for_disambig
from app.models.srs_item import Direction, DirectionState, SRSItem
from app.models.syntactic_unit import deserialize_extras, serialize_extras
from app.srs.db_base import _DIR_COLUMNS, FLAG_CARD_DATA_SQL, delete_collocation_rows, direction_state_from_row
from app.srs.db_collocations import extras_paired_again
from app.srs.lesson_cards import COURSE_SOURCE


def pushed_view(ds: DirectionState) -> tuple:
    """What a push reads and acts on for one direction (Layer 99): a grade, an undo, a reset or an
    (un)suspension made after the read changes at least one of these."""
    return (ds.last_review, ds.reps, ds.state, ds.due_at, ds.left)


if TYPE_CHECKING:
    from app.srs.sentence_card import SentenceCard

logger = logging.getLogger(__name__)


class ProductionCandidate(NamedTuple):
    """A word whose recognition card has graduated and which has no production card."""

    guid: str
    item: SRSItem
    collocation_id: int
    anki_note_id: int
    #: Asked for from the reader (tunatale-dvdm.4): the mint brings it to the front.
    requested: bool = False


#: Candidate selection for the just-in-time production mint.
#:
#: ``state = 'review'`` is the "graduated" test, and it is deliberately NARROWER
#: than the Layer 65 introduction gate in ``get_new_items`` (which accepts any
#: state outside new/learning/relearning). The two answer different questions:
#: that gate asks "may this existing card be introduced", this asks "should a
#: new card be created". Creating one for a word the user has suspended, buried
#: or marked known would resurrect it, so active review is the bar —
#: ``sync_create_new`` filters suspended/buried items for the same reason.
#:
#: The one way past that bar is the learner's own ask from the reader
#: (tunatale-dvdm.4): a requested word in new/learning/relearning/review/known
#: state is a candidate. Owner 2026-12-14 (PR #582 review F4): KNOWN counts, as
#: an explicit ask for a word the learner knows; suspended and buried never do.
#:
#: A word already covered by a **base cloze** is excluded. A cloze is a separate
#: note on Anki's ``Cloze`` notetype, so it adds no production direction to the
#: vocab collocation — without this clause the drain would return the same
#: unimageable word every sync forever, and mint it a second cloze each time.
#:
#: The key is the RECORDED LINK (``base_collocation_id``), set when the cloze is
#: minted. Three earlier keys were tried against this and each was wrong:
#:
#: - ``z.lemma = c.lemma`` was **origin-blind**: an inflection cloze carries the
#:   base lemma too (``create_inflection_cloze``), so a word that got one would
#:   silently lose its production card forever — while a base cloze IS the word's
#:   production card and an inflection cloze is not.
#: - ``z.lemma`` also **could not match a NULL lemma**. ``upsert_by_guid``, the
#:   Anki import path every candidate arrives by, leaves ``lemma`` NULL for a
#:   multi-token headword; 10 of the real deck's 1550 candidates are that shape
#:   (``mot, imot``, ``fra, ifra``, ``selv, sjøl``).
#: - ``z.text = c.text`` fixed both but **could not tell two homographs apart**.
#:   ``løfte`` is a noun and a verb — 17 such pairs in the deck — two
#:   collocations sharing one front, so a base cloze for either silenced the
#:   other's mint permanently.
#:
#: A recorded link has none of those failure modes because it is not an
#: inference: the mint knows exactly which word it is covering, so it says so.
#:
#: The ordering IS the forward trigger: the most recently graduated word is
#: promoted first, so a word that graduated since the last sync jumps the
#: backlog of words that were already in review when the notetype gained its
#: production capability. Both populations are described by this one query.
#:
#: ``_PRODUCTION_LACKING_WHERE`` is the shape without the graduation clause: a
#: linked word with no production card that no live cloze serves. It is what the
#: reader's *Make a production card* is offered for (tunatale-dvdm.4), so a word
#: the button is offered for is exactly a word the mint can serve once asked.
_PRODUCTION_LACKING_WHERE = """
    FROM collocations c
    JOIN collocation_directions r ON r.collocation_id = c.id AND r.direction = 'recognition'
    LEFT JOIN production_requests pr ON pr.collocation_id = c.id
    WHERE c.anki_note_id IS NOT NULL
      AND pr.declined_at IS NULL
      -- Owner 2026-12-14 (review F4): a suspended or buried word is not offered;
      -- a known one is. A graduated word is 'review', so the mint's own clause
      -- below is unchanged by this.
      AND r.state IN ('new', 'learning', 'relearning', 'review', 'known')
      AND NOT EXISTS (
        SELECT 1 FROM collocation_directions p
        WHERE p.collocation_id = c.id AND p.direction = 'production'
      )
      AND NOT EXISTS (
        SELECT 1 FROM collocations z
        WHERE z.card_type = 'cloze' AND z.base_collocation_id = c.id
          -- STATE-AWARE (tunatale-fwe5). A cloze only silences the word while it
          -- is actually serving it. Suspending a cloze is how one is retired
          -- WITHOUT losing its review history (a grave would discard the revlog),
          -- and a state-blind exclusion made that impossible: suspending the Anki
          -- card does not delete this TT collocation row, so the word stayed out
          -- of the production queue forever and "mint the new card, suspend the
          -- old cloze" could not work in either order.
          --
          -- SUSPENDED only, never BURIED: buried is until tomorrow, suspended is
          -- until a human says otherwise. Treating a burial as retirement would
          -- mint an image card for every clozed word the sibling-burier touched,
          -- silently and in bulk.
          --
          -- Written as "no suspended production direction" rather than "state !=
          -- suspended" so a cloze with NO production direction at all still
          -- excludes. That row is malformed rather than retired, and the
          -- conservative reading costs one image while the other double-mints.
          AND NOT EXISTS (
            SELECT 1 FROM collocation_directions zp
            WHERE zp.collocation_id = z.id
              AND zp.direction = 'production'
              AND zp.state = 'suspended'
          )
      )
"""

#: The mint's candidates: a graduated recognition (the forward trigger and the
#: backlog), or a word the learner asked for from the reader (tunatale-dvdm.4).
_AWAITING_PRODUCTION_WHERE = _PRODUCTION_LACKING_WHERE + "  AND (r.state = 'review' OR pr.collocation_id IS NOT NULL)\n"

#: The blind spot of the predicate above, stated as its own query.
#:
#: ``_AWAITING_PRODUCTION_WHERE`` excludes any row that ALREADY has a production
#: direction, which is right for minting — a second mint would double the card —
#: and wrong for image acquisition, because the pre-stage walks the same list.
#: A vocab row can acquire its production direction WITHOUT passing the mint
#: router at all: ``upsert_by_guid`` creates whatever directions the Anki
#: collection reports, so a note the user made in Anki with both templates
#: arrives complete. Its one and only image attempt was the add-time fetch in
#: ``generate_vocab_media``, which is best-effort and records nothing on a miss —
#: no media row, and no ``image_unavailable_at`` either. Nothing retried it and
#: nothing counted it.
#:
#: Found 2026-09-06 on the Norwegian deck: `den gangen`, 1 of 815 vocab
#: production cards, imageless and clozeless since 2026-08-31. Its three
#: batch-mates, added in the same two seconds, all got pictures; it lost its
#: candidates to the shared ``used_image_urls`` set and no second look existed.
#:
#: ⚠️ The cloze fallback is NOT an alternative remedy for this population.
#: ``_fallback_to_cloze`` is reachable only from the mint router, which by
#: construction never sees these rows. An image is the only front they can get,
#: which is why this query exists rather than a widening of the one above.
#:
#: ``image_unavailable_at IS NULL`` is what terminates the drain: a word searched
#: and found unpicturable drops out here, exactly as it does for the mint queue.
_PRODUCTION_MISSING_IMAGE_WHERE = """
    FROM collocations c
    JOIN collocation_directions p ON p.collocation_id = c.id AND p.direction = 'production'
    WHERE c.card_type = 'vocab'
      AND c.anki_note_id IS NOT NULL
      AND c.image_unavailable_at IS NULL
      AND NOT EXISTS (
        SELECT 1 FROM media m WHERE m.collocation_id = c.id AND m.kind = 'image'
      )
      AND NOT EXISTS (
        SELECT 1 FROM collocations z
        WHERE z.card_type = 'cloze' AND z.base_collocation_id = c.id
      )
"""


class DbSyncMixin:
    """Dirty tracking + Anki ID mapping. Mixed into SRSDatabase; relies on SRSDatabaseBase infra."""

    # ── Read operations ────────────────────────────────────────────────

    def list_linked_anki_note_ids(self) -> dict[int, int]:
        """Return {anki_note_id: collocation_id} for all linked notes.

        Used by sync_create_new to determine which Anki notes already have
        a TT row (reverse-import skips already-linked notes).
        """
        with self._get_conn() as conn:
            rows = conn.execute("SELECT id, anki_note_id FROM collocations WHERE anki_note_id IS NOT NULL").fetchall()
            return {row["anki_note_id"]: row["id"] for row in rows}

    def set_article(self, coll_id: int, article: str) -> None:
        """Set the gender/indefinite article (en/ei/et) on a collocation.

        Display-only: the headword ``text`` is untouched, so the GUID is stable.
        TT-local; no USN, no sync, no Anki write. Used by the article backfill and
        the Anki→TT reverse-import to keep existing rows current.
        """
        with self._get_conn() as conn:
            conn.execute("UPDATE collocations SET article = ? WHERE id = ?", (article, coll_id))

    def get_ambiguous_surfaces(self, language_code: str) -> set[str]:
        """Return casefolded surfaces sharing >=2 distinct parts of speech.

        A surface is "ambiguous" when two vocab collocations spell it the same
        but carry different ``disambig_key`` POS (e.g. "fange" noun vs verb) —
        the cards where the POS earns its keep as a disambiguator. Blank POS and
        ``morph:`` cloze keys don't count; grouping is by Python ``casefold`` so
        Norwegian æ/ø/å fold correctly (SQLite ``LOWER`` is ASCII-only).
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                """
                SELECT text, disambig_key FROM collocations
                WHERE language_code = ? AND card_type = 'vocab'
                  AND disambig_key != '' AND disambig_key NOT LIKE 'morph:%'
                """,
                (language_code,),
            ).fetchall()
        by_surface: dict[str, set[str]] = {}
        for row in rows:
            by_surface.setdefault(row["text"].casefold(), set()).add(row["disambig_key"])
        return {surface for surface, pos_set in by_surface.items() if len(pos_set) >= 2}

    def get_homograph_surfaces(self, language_code: str) -> set[str]:
        """Return casefolded surfaces carried by >=2 vocab cards, whatever their keys.

        Wider than :meth:`get_ambiguous_surfaces`, which counts distinct
        non-blank keys because it decides whether a word-class LABEL is worth
        printing. This one answers "is there a second card with this spelling?"
        — true of a reader-made card (no key) beside a sense card too (bd
        tunatale-p7ak). UNIQUE(text, disambig_key) makes each row its own card.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT text FROM collocations WHERE language_code = ? AND card_type = 'vocab'",
                (language_code,),
            ).fetchall()
        counts: dict[str, int] = {}
        for row in rows:
            surface = row["text"].casefold()
            counts[surface] = counts.get(surface, 0) + 1
        return {surface for surface, count in counts.items() if count >= 2}

    def get_same_front_ids(self, language_code: str) -> set[int]:
        """The vocab cards whose recognition front another live card shares (tunatale-dqsl).

        What a front prints: the word, its article, its spelling and its word class. A
        suspended or known recognition side asks nothing, so it does not count. These cards
        keep their Also line on the front; on every other it waits for the answer.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                """
                SELECT c.id, c.text, c.article, c.extras, c.disambig_key FROM collocations c
                JOIN collocation_directions d ON d.collocation_id = c.id AND d.direction = 'recognition'
                WHERE c.language_code = ? AND c.card_type = 'vocab' AND d.state NOT IN ('suspended', 'known')
                """,
                (language_code,),
            ).fetchall()
        by_word: dict[str, list] = {}
        for row in rows:
            by_word.setdefault(row["text"].casefold(), []).append(row)
        same: set[int] = set()
        for cards in by_word.values():
            if len(cards) < 2:
                continue
            fronts: dict[tuple, list[int]] = {}
            for row in cards:
                spelling = next((e.html for e in deserialize_extras(row["extras"]) if e.label == "Spelling"), "")
                key = row["disambig_key"] or ""
                word_class = key if upos_for_disambig(key) is not None else ""
                fronts.setdefault((row["article"] or "", spelling, word_class), []).append(row["id"])
            same.update(i for ids in fronts.values() if len(ids) > 1 for i in ids)
        return same

    def set_anki_ids(
        self,
        guid: str,
        note_id: int,
        card_ids: dict[Direction, int],
    ) -> None:
        """Set anki_note_id on the parent and anki_card_id on each direction row.

        **RELINK_TRACE.** Re-pointing an already-linked direction at a *different*
        Anki card is logged at WARNING. It is legitimate in some paths — orphan
        recovery re-mints pointers, and `cleanup_function_word_notes` converts a
        note to Cloze — so this traces rather than refuses; a hard failure here
        would break those recoveries.

        It is traced because a *silent* re-point is how `foran` split in two. The
        vulnerable shape is **two Anki notes sharing the same (text, POS)**: they
        collapse to one guid, so one collocation has two candidate cards and
        nothing pins which it references. Homonyms are NOT this — a different POS
        means a different `disambig_key`, hence a different guid and a separate
        collocation pinned to its own card (the Norwegian deck's 17 POS-homonyms,
        `løfte` noun/verb, `vår` noun/det, … are all correctly split).

        `foran` had both notes tagged `preposition`. On 2026-07-14 it re-pointed
        and then alternated for three weeks, splitting one word's review history
        across both cards and leaving TT holding a due date from the card it
        wasn't tracking; it surfaced only as a phantom "new" card on 2026-08-02.
        It is not the only one: `warn_if_guid_collisions` (sync_engine) is the
        standing detector, and on first run it found two more in the Slovene deck
        — duplicate *cloze* notes, whose guid text is the cloze body with an empty
        disambig. Grep `GUID_COLLISION` for the population and `RELINK_TRACE` when
        a card's history looks discontinuous.
        """
        with self._get_conn() as conn:
            row = conn.execute("SELECT id, anki_note_id FROM collocations WHERE guid = ?", (guid,)).fetchone()
            if row is None:
                return
            coll_id = row["id"]
            prev_note_id = row["anki_note_id"]
            for direction, card_id in card_ids.items():
                prev = conn.execute(
                    "SELECT anki_card_id FROM collocation_directions WHERE collocation_id = ? AND direction = ?",
                    (coll_id, direction.value),
                ).fetchone()
                prev_card_id = prev["anki_card_id"] if prev is not None else None
                if prev_card_id is not None and prev_card_id != card_id:
                    logger.warning(
                        "RELINK_TRACE cid=%s dir=%s card %s -> %s note %s -> %s",
                        coll_id,
                        direction.value,
                        prev_card_id,
                        card_id,
                        prev_note_id,
                        note_id,
                    )
            conn.execute(
                "UPDATE collocations SET anki_note_id = ? WHERE id = ?",
                (note_id, coll_id),
            )
            for direction, card_id in card_ids.items():
                conn.execute(
                    "UPDATE collocation_directions SET anki_card_id = ? WHERE collocation_id = ? AND direction = ?",
                    (card_id, coll_id, direction.value),
                )
            self._commit(conn)

    def list_anki_card_ids(self) -> set[int]:
        """Return all anki_card_ids currently linked on directions.

        Used by sync to diff against the Anki collection's live cards and detect
        orphans (TT rows pointing at cards that no longer exist in Anki).
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT anki_card_id FROM collocation_directions WHERE anki_card_id IS NOT NULL"
            ).fetchall()
            return {row["anki_card_id"] for row in rows}

    def delete_collocations_for_graves(self, *, grave_note_ids: set[int]) -> list[str]:
        """Hard-delete collocations whose Anki note is in the graves table.

        A note grave means the user deleted the note in Anki on purpose; honor
        it by removing the TT collocation (FK cascade also drops its directions
        and media) rather than resurrecting it on the next push. Counterpart to
        the recovery path in ``reset_orphaned_anki_ids`` — the caller routes a
        missing note here only when it carries a grave. Returns deleted guids.
        """
        if not grave_note_ids:
            return []
        placeholders = ",".join("?" * len(grave_note_ids))
        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT id, guid, text FROM collocations WHERE anki_note_id IN ({placeholders})",
                list(grave_note_ids),
            ).fetchall()
            if not rows:
                return []
            row_ids = [r["id"] for r in rows]
            texts = [r["text"] for r in rows]
            text_ph = ",".join("?" * len(texts))
            conn.execute(f"DELETE FROM violations WHERE collocation_text IN ({text_ph})", texts)
            delete_collocation_rows(conn, row_ids)
            self._commit(conn)
            return [r["guid"] for r in rows]

    def delete_sentence_rows_for_card_graves(self, *, deleted_card_ids: set[int]) -> list[tuple[str, int, int]]:
        """Hard-delete sentence rows whose card the learner deleted in Anki (Layer 111).

        *deleted_card_ids* are cards both missing from Anki and carrying a type-0
        grave; the caller builds that set. Only sentence rows (``sibling_group``
        set) are deleted, and the line is NOT flagged for a rewrite: the learner's
        Text already lacks the cloze, and the line's other rows keep their cards.
        Returns (sibling_group, card id, collocation id) for each deleted row.
        """
        if not deleted_card_ids:
            return []
        placeholders = ",".join("?" * len(deleted_card_ids))
        with self._get_conn() as conn:
            rows = conn.execute(
                f"""
                SELECT DISTINCT c.id, c.text, c.sibling_group, d.anki_card_id
                FROM collocations c JOIN collocation_directions d ON d.collocation_id = c.id
                WHERE c.sibling_group IS NOT NULL AND d.anki_card_id IN ({placeholders})
                ORDER BY c.id
                """,
                list(deleted_card_ids),
            ).fetchall()
            if not rows:
                return []
            delete_collocation_rows(conn, [r["id"] for r in rows])
            # A line's rows can share one text, so a violation goes only with the last row carrying it.
            texts = [r["text"] for r in rows]
            conn.execute(
                f"DELETE FROM violations WHERE collocation_text IN ({','.join('?' * len(texts))})"
                " AND collocation_text NOT IN (SELECT text FROM collocations)",
                texts,
            )
            self._commit(conn)
            return [(r["sibling_group"], r["anki_card_id"], r["id"]) for r in rows]

    def reset_orphaned_anki_ids(
        self,
        *,
        live_card_ids: set[int],
        live_note_ids: set[int],
    ) -> tuple[list[tuple[str, str]], list[str]]:
        """Clear anki_card_id / anki_note_id on rows whose Anki target is gone.

        Behaviour:
        - For each direction with `anki_card_id NOT IN live_card_ids`: set
          `anki_card_id`, `anki_card_mod`, `anki_ord`, `anki_due`, `last_synced_at` to NULL.
          A row that is one card of a shared note still in Anki (`sibling_group`)
          is also flagged `card_data`, so the next push puts its card back.
          If the row has `reps > 0`, also set `dirty_fsrs = 1` so the next
          `sync_push` rewrites the FSRS state (force_fsrs) and a revlog entry
          onto the freshly-created Anki card.
        - For each collocation with `anki_note_id NOT IN live_note_ids`: clear
          `anki_note_id` and `last_synced_at`. The next `sync_create_new` then
          creates a fresh Anki note.

        Returns (direction_resets, note_resets) where direction_resets is a list
        of (guid, direction_str) and note_resets is a list of guid.
        """
        direction_resets: list[tuple[str, str]] = []
        note_resets: list[str] = []
        with self._get_conn() as conn:
            dir_rows = conn.execute(
                """
                SELECT c.guid, d.direction, d.anki_card_id, d.collocation_id, d.reps,
                       c.sibling_group, c.anki_note_id
                FROM collocation_directions d
                JOIN collocations c ON c.id = d.collocation_id
                WHERE d.anki_card_id IS NOT NULL
                """,
            ).fetchall()
            for row in dir_rows:
                if row["anki_card_id"] in live_card_ids:
                    continue
                make_dirty = row["reps"] > 0
                conn.execute(
                    """
                    UPDATE collocation_directions SET
                      anki_card_id = NULL,
                      anki_card_mod = NULL,
                      anki_ord = NULL,
                      anki_due = NULL,
                      last_synced_at = NULL,
                      dirty_fsrs = CASE WHEN ? THEN 1 ELSE dirty_fsrs END
                    WHERE collocation_id = ? AND direction = ?
                    """,
                    (1 if make_dirty else 0, row["collocation_id"], row["direction"]),
                )
                direction_resets.append((row["guid"], row["direction"]))
                if row["sibling_group"] is not None and row["anki_note_id"] in live_note_ids:
                    # One card of a shared "TT Sentence" note is gone and the note
                    # is not, so the row is not unlinked and no mint will reach it.
                    # Flag its line: the push rebuilds the note and puts the card
                    # back at the number its blank still has (tunatale-h0q3.60).
                    conn.execute(
                        f"UPDATE collocations SET dirty_fields = {FLAG_CARD_DATA_SQL} WHERE id = ?",
                        (row["collocation_id"],),
                    )

            note_rows = conn.execute(
                "SELECT id, guid, anki_note_id FROM collocations WHERE anki_note_id IS NOT NULL"
            ).fetchall()
            for row in note_rows:
                if row["anki_note_id"] in live_note_ids:
                    continue
                conn.execute(
                    "UPDATE collocations SET anki_note_id = NULL, last_synced_at = NULL WHERE id = ?",
                    (row["id"],),
                )
                note_resets.append(row["guid"])

            self._commit(conn)
        return direction_resets, note_resets

    def list_dirty(
        self,
        direction: Direction | None = None,
    ) -> list[tuple[str, Direction, DirectionState]]:
        """Return (guid, direction, DirectionState) tuples for dirty FSRS rows.

        A row is dirty when dirty_fsrs=1 (set by schedule() after a review).
        Pass direction to restrict to one direction; omit for both.
        """
        with self._get_conn() as conn:
            if direction is None:
                rows = conn.execute(
                    f"""
                    SELECT c.guid, d.direction, {", ".join(f"d.{col}" for col in _DIR_COLUMNS)}
                    FROM collocations c
                    JOIN collocation_directions d ON d.collocation_id = c.id
                    WHERE d.dirty_fsrs = 1
                    """,
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT c.guid, d.direction, {", ".join(f"d.{col}" for col in _DIR_COLUMNS)}
                    FROM collocations c
                    JOIN collocation_directions d ON d.collocation_id = c.id
                    WHERE d.dirty_fsrs = 1 AND d.direction = ?
                    """,
                    (direction.value,),
                ).fetchall()
            result = []
            for row in rows:
                ds = direction_state_from_row(row)
                result.append((row["guid"], ds.direction, ds))
        return result

    def list_recently_graded_clean(
        self,
        direction: Direction | None = None,
    ) -> list[tuple[str, Direction, DirectionState]]:
        """Return (guid, direction, DirectionState) for clean rows that need revlog.

        These are directions where:
        - last_review > last_synced_at (a grade happened after last sync)
        - dirty_fsrs = 0 (already synced schedule)
        - last_rating IS NOT NULL (there is a grade to write)
        """
        with self._get_conn() as conn:
            if direction is None:
                rows = conn.execute(
                    f"""
                    SELECT c.guid, d.direction, {", ".join(f"d.{col}" for col in _DIR_COLUMNS)}
                    FROM collocations c
                    JOIN collocation_directions d ON d.collocation_id = c.id
                    WHERE d.dirty_fsrs = 0
                      AND d.last_rating IS NOT NULL
                    """,
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT c.guid, d.direction, {", ".join(f"d.{col}" for col in _DIR_COLUMNS)}
                    FROM collocations c
                    JOIN collocation_directions d ON d.collocation_id = c.id
                    WHERE d.dirty_fsrs = 0
                      AND d.last_rating IS NOT NULL
                      AND d.direction = ?
                    """,
                    (direction.value,),
                ).fetchall()
            result = []
            for row in rows:
                # SQL already filters: dirty_fsrs = 0 AND last_rating IS NOT NULL
                ds = direction_state_from_row(row)
                result.append((row["guid"], ds.direction, ds))
        return result

    # The columns behind pushed_view, pinned by their raw text in the compare-and-swap.
    _PUSHED_COLUMNS = ("last_review", "reps", "state", "due_at", "left")

    def mark_direction_clean(self, guid: str, direction: Direction, read: DirectionState | None = None) -> bool:
        """Clear dirty_fsrs and the grade marker, and stamp last_synced_at, for one direction.

        With ``read`` (the state ``sync_push`` listed and pushed), clear only while the row still holds it
        — a compare-and-swap on the stored values, so a write landing between the check and the clear
        also fails it. When the row has moved on (Layer 99: graded, undone, reset or (un)suspended after
        the push read its list), set it dirty instead and return False; the next push carries the newer
        state. An undo restores a clean pre-grade row, so leaving the flag alone would let the next pull
        take the undone grade back from Anki. Returns True when the row was cleared or no longer exists.

        Without ``read`` the clear is unconditional. ``sync_push`` always passes ``read``; the bare form is
        for tests that set a row up as already pushed.
        """
        with self._get_conn() as conn:
            row = conn.execute("SELECT id FROM collocations WHERE guid = ?", (guid,)).fetchone()
            if row is None:
                return True
            coll_id = row["id"]
            where, params = "collocation_id = ? AND direction = ?", [coll_id, direction.value]
            if read is not None:
                stored = conn.execute(
                    f"SELECT {', '.join(self._PUSHED_COLUMNS)} FROM collocation_directions WHERE {where}", params
                ).fetchone()
                now = self._load_directions(conn, coll_id).get(direction)
                if now is None:
                    return True
                if pushed_view(now) != pushed_view(read):
                    # A row that changed AND is clean was restored behind the push's back: an undo puts back
                    # the verbatim pre-grade row, dirty_fsrs=0 and no grade marker. Anki now holds the undone
                    # grade, so the next push must write the restored schedule over it, not relabel it.
                    force = "" if now.dirty_fsrs else ", fsrs_force_next = 1"
                    conn.execute(f"UPDATE collocation_directions SET dirty_fsrs = 1{force} WHERE {where}", params)
                    self._commit(conn)
                    return False
                where += "".join(f" AND {col} IS ?" for col in self._PUSHED_COLUMNS)
                params += [stored[col] for col in self._PUSHED_COLUMNS]
            cur = conn.execute(
                f"""
                UPDATE collocation_directions SET
                    dirty_fsrs = 0,
                    fsrs_force_next = 0,
                    last_rating = NULL,
                    last_synced_at = ?,
                    prior_state = NULL,
                    prior_left = NULL,
                    prior_stability = NULL
                WHERE {where}
                """,
                (datetime.now(UTC).isoformat(), *params),
            )
            if cur.rowcount == 0:  # pragma: no cover - a write between the compare above and this UPDATE
                conn.execute(
                    "UPDATE collocation_directions SET dirty_fsrs = 1 WHERE collocation_id = ? AND direction = ?",
                    (coll_id, direction.value),
                )
                self._commit(conn)
                return False
            self._commit(conn)
            return True

    def set_anki_card_mod(self, guid: str, direction: Direction, mod: int) -> None:
        """Store Anki's current ``cards.mod`` for one direction without touching anything else (Layer 99)."""
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE collocation_directions SET anki_card_mod = ?"
                " WHERE direction = ? AND collocation_id = (SELECT id FROM collocations WHERE guid = ?)",
                (mod, direction.value, guid),
            )
            self._commit(conn)

    def set_dirty_fields(self, guid: str, fields_str: str) -> None:
        """Set dirty_fields for the collocation identified by guid."""
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE collocations SET dirty_fields = ? WHERE guid = ?",
                (fields_str, guid),
            )
            self._commit(conn)

    def add_dirty_field(self, guid: str, field: str) -> None:
        """Append *field* to the comma-separated dirty_fields set (no dupes)."""
        with self._get_conn() as conn:
            row = conn.execute("SELECT dirty_fields FROM collocations WHERE guid = ?", (guid,)).fetchone()
            if row is None:
                return
            existing = {f for f in (row["dirty_fields"] or "").split(",") if f}
            existing.add(field)
            conn.execute(
                "UPDATE collocations SET dirty_fields = ? WHERE guid = ?",
                (",".join(sorted(existing)), guid),
            )
            self._commit(conn)

    def update_sentence_card(self, guid: str, card: SentenceCard) -> None:
        """Replace a sentence card's content and mark it for push (tunatale-h0q3.42).

        The row's translation and sentence follow the card, and ``card_data`` is
        flagged dirty, so the next ``sync_push`` rebuilds both note fields from it.

        A course card (a lesson card list's own row) is refused: the next Grade
        Save or import rebuilds it from the lesson's stored list and would undo
        the edit silently (tunatale-lb8r). Change it with
        ``lesson_card_mint.replace_card_list``. So is a blank the learner mined
        on a line that holds a course card: the Grade Save rewrites every row of
        that line from the list (``_update_line``), the mined one included
        (tunatale-p3io). A line whose list cards the learner turned off in Grade
        (a not-wanted mark) has no course row left but is still rewritten, so a
        mark on the line refuses the edit too. One gap stays: a course row
        deleted on the Cards page leaves no row and no mark until the next Grade
        Save mints it again, and an edit made in between is reverted by it.
        A mined row on a line no list has minted keeps the edit.
        """
        with self._get_conn() as conn:
            row = conn.execute("SELECT source, sibling_group FROM collocations WHERE guid = ?", (guid,)).fetchone()
            if row is not None and row["source"] == COURSE_SOURCE:
                raise ValueError(
                    f"{guid} is a lesson card list's own row: a direct edit is undone by the next Grade Save; "
                    "use app.srs.lesson_card_mint.replace_card_list"
                )
            if (
                row is not None
                and row["sibling_group"]
                and (
                    conn.execute(
                        "SELECT 1 FROM collocations WHERE sibling_group = ? AND source = ? LIMIT 1",
                        (row["sibling_group"], COURSE_SOURCE),
                    ).fetchone()
                    or conn.execute(
                        "SELECT 1 FROM sentence_card_marks WHERE card_key = ? OR substr(card_key, 1, ?) = ? LIMIT 1",
                        (row["sibling_group"], len(row["sibling_group"]) + 1, row["sibling_group"] + ":"),
                    ).fetchone()
                )
            ):
                raise ValueError(
                    f"{guid} is a blank mined on {row['sibling_group']}, a line of a lesson card list: the next "
                    "Grade Save rebuilds it from the list; use app.srs.lesson_card_mint.replace_card_list"
                )
            conn.execute(
                "UPDATE collocations SET card_data = ?, translation = ?, source_sentence = ?, "
                "updated_at = datetime('now') WHERE guid = ?",
                (card.to_json(), card.english, card.cloze(), guid),
            )
            self._commit(conn)
        self.add_dirty_field(guid, "card_data")

    def add_dirty_field_by_id(self, collocation_id: int, field: str) -> None:
        """Append *field* to the comma-separated dirty_fields set (no dupes), by row id."""
        with self._get_conn() as conn:
            row = conn.execute("SELECT dirty_fields FROM collocations WHERE id = ?", (collocation_id,)).fetchone()
            if row is None:
                return
            existing = {f for f in (row["dirty_fields"] or "").split(",") if f}
            existing.add(field)
            conn.execute(
                "UPDATE collocations SET dirty_fields = ? WHERE id = ?",
                (",".join(sorted(existing)), collocation_id),
            )
            self._commit(conn)

    def get_dirty_fields(self, guid: str) -> str:
        """Return dirty_fields for the collocation identified by guid, or ''."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT dirty_fields FROM collocations WHERE guid = ?",
                (guid,),
            ).fetchone()
        return (row["dirty_fields"] or "") if row else ""

    def set_translation_dirty(self, guid: str, translation: str, *, unless_changed_from: str | None = None) -> bool:
        """Backfill `translation` for `guid` and append it to dirty_fields.

        The gloss-retry path (``cards/gloss_llm``): a word the lesson generator
        failed to gloss gets its meaning from a targeted call later, and the card
        may already be in Anki with an empty back — so the write must be marked
        for push. ``translation`` is an existing dirty field (``sync_engine``
        rewrites the note's gloss field when it is set), which is why this needs
        no new sync plumbing.

        Deliberately does NOT recompute the guid, unlike
        ``update_collocation_fields``: the guid is keyed on the card's FRONT, and
        a gloss arriving late must not re-key a row that Anki already links to.

        With *unless_changed_from*, the meaning the card had when the gloss was
        asked for, a card that says something else by now was edited and is kept
        (tunatale-v7c4.3). Returns whether it wrote.

        A vocab card's dictionary layers were picked by the meaning it had, so they
        are picked again by this one, in the same write (tunatale-v7c4.5), and so is
        its same-meaning partner (:func:`extras_paired_again`). Not on a card linked
        to Anki: there the pull owns the extras. A changed Also line is flagged too:
        a sync may be minting the note from the old line right now, and the pull
        would copy that back.
        """
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT id, text, lemma, language_code, disambig_key, card_type, anki_note_id, extras, translation, "
                "dirty_fields "
                "FROM collocations WHERE guid = ?",
                (guid,),
            ).fetchone()
            if row is None or (unless_changed_from is not None and row["translation"] != unless_changed_from):
                return False
            existing = {f for f in (row["dirty_fields"] or "").split(",") if f}
            existing.add("translation")
            extras = row["extras"]
            if row["card_type"] == "vocab" and row["anki_note_id"] is None:
                paired = extras_paired_again(conn, row, translation)
                if also_line(paired) != also_line(deserialize_extras(extras)):
                    existing.add("also")
                extras = serialize_extras(paired)
            conn.execute(
                "UPDATE collocations SET translation = ?, extras = ?, dirty_fields = ?, "
                "updated_at = datetime('now') WHERE guid = ?",
                (translation, extras, ",".join(sorted(existing)), guid),
            )
            self._commit(conn)
        return True

    def set_sentence_translation_dirty(self, guid: str, sentence_translation: str) -> None:
        """Update sentence_translation for `guid` and append `sentence_translation` to dirty_fields.

        Called by the /listen backfill path and the one-shot backfill script.
        Marks dirty so sync_push will rewrite the cloze note's Back Extra field
        on the next push.
        """
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT dirty_fields FROM collocations WHERE guid = ?",
                (guid,),
            ).fetchone()
            if row is None:
                return
            existing = {f for f in (row["dirty_fields"] or "").split(",") if f}
            existing.add("sentence_translation")
            conn.execute(
                "UPDATE collocations SET sentence_translation = ?, dirty_fields = ?, "
                "updated_at = datetime('now') WHERE guid = ?",
                (sentence_translation, ",".join(sorted(existing)), guid),
            )
            self._commit(conn)

    def update_collocation_for_sync(
        self,
        guid: str,
        *,
        translation: str,
        note: str | None,
        sentence_translation: str = "",
        dirty_fields_str: str,
        article: str | None = None,
        extras: str | None = None,
    ) -> None:
        """Update translation, note, sentence_translation, and dirty_fields after a sync pull.

        ``article`` and ``extras`` are Anki-sourced display data (never edited in
        TT) — when provided each is set unconditionally (Anki wins). ``None``
        leaves that stored column untouched; so does ``note=None``, which is
        what a vocab notetype (no Note field) reports (tunatale-rcol). ``extras`` is the serialized JSON
        string (see ``serialize_extras``), not a ``BackField`` tuple.
        """
        now_iso = datetime.now(UTC).isoformat()
        # Always-written columns, then any Anki-sourced display columns that were
        # actually provided (None ⇒ leave untouched, so we don't clobber on a sync
        # whose reader didn't supply that field).
        set_cols = ["translation = ?", "sentence_translation = ?"]
        params: list[object] = [translation, sentence_translation]
        for col, value in (("note", note), ("article", article), ("extras", extras)):
            if value is not None:
                set_cols.append(f"{col} = ?")
                params.append(value)
        set_cols += ["dirty_fields = ?", "last_synced_at = ?", "updated_at = ?"]
        params += [dirty_fields_str, now_iso, now_iso, guid]
        with self._get_conn() as conn:
            conn.execute(f"UPDATE collocations SET {', '.join(set_cols)} WHERE guid = ?", params)
            self._commit(conn)

    def list_items_without_anki_note(self) -> list[tuple[str, SRSItem, int]]:
        """Return (guid, SRSItem, id) for collocations with no anki_note_id set."""
        with self._get_conn() as conn:
            rows = conn.execute("SELECT * FROM collocations WHERE anki_note_id IS NULL").fetchall()
            return [(row["guid"], self._row_to_item(conn, row), row["id"]) for row in rows]

    def list_sibling_rows(self, sibling_group: str) -> list[tuple[str, SRSItem, int]]:
        """(guid, SRSItem, id) for every row of *sibling_group*, linked or not, by row id.

        Row-id order is the line's card order (``lesson_cards`` inserts the blanks
        before the whole line), which ``cloze_ords`` numbers new blanks in.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM collocations WHERE sibling_group = ? ORDER BY id", (sibling_group,)
            ).fetchall()
            return [(row["guid"], self._row_to_item(conn, row), row["id"]) for row in rows]

    def list_card_data_spoken(self, prefix: str, spoken: list[str]) -> list[str]:
        """The ``card_data`` of every row keyed under *prefix* whose card says one of the *spoken* lines.

        A sentence card's JSON keeps the lesson's text for its line as ``spoken``
        (``SentenceCard``); the Grade plan reads the cards that spell its lines
        (tunatale-sdhu). A prefix, not LIKE, as in :meth:`list_sibling_groups`.
        """
        marks = ", ".join("?" * len(spoken))  # none is a valid ``IN ()``: no rows
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT card_data FROM collocations WHERE substr(disambig_key, 1, ?) = ? "
                f"AND json_valid(card_data) AND json_extract(card_data, '$.spoken') IN ({marks}) ORDER BY id",
                (len(prefix), prefix, *spoken),
            ).fetchall()
            return [r[0] for r in rows]

    def list_sibling_groups(self, prefix: str) -> list[str]:
        """Every sibling group whose name starts with *prefix*, in the order its first row was added.

        A lesson's lines are ``sent:<set>:<line>``, so ``sent:<set>:`` reads every
        line of it that has a row, the lines its list names and the lines mined since
        (tunatale-h0q3.66). A prefix, not LIKE: a content id may hold ``_``.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT sibling_group FROM collocations WHERE substr(sibling_group, 1, ?) = ? "
                "GROUP BY sibling_group ORDER BY MIN(id)",
                (len(prefix), prefix),
            ).fetchall()
            return [r[0] for r in rows]

    def count_words_awaiting_production(self) -> int:
        """How many linked words have a graduated recognition and no production card.

        The drain's denominator — logged each sync so the backlog's progress is
        visible rather than inferred. See ``_AWAITING_PRODUCTION_WHERE``.
        """
        with self._get_conn() as conn:
            return conn.execute(f"SELECT COUNT(*) {_AWAITING_PRODUCTION_WHERE}").fetchone()[0]

    def request_production(self, collocation_id: int) -> str:
        """Record the learner's ask for *collocation_id*'s production card (tunatale-dvdm.4).

        ``"requested"`` when recorded, ``"already_requested"`` on a second tap,
        ``"ineligible"`` when the word is not one the mint could serve (it has a
        production card, a live cloze serves it, or it has no Anki note), and
        ``"missing"`` for an unknown id. Writes nothing to the collection:
        ``promote_production_cards`` mints the card at a later sync, bringing the word to the front.
        """
        with self._get_conn() as conn:
            if conn.execute("SELECT 1 FROM collocations WHERE id = ?", (collocation_id,)).fetchone() is None:
                return "missing"
            row = conn.execute(
                f"SELECT pr.collocation_id AS asked {_PRODUCTION_LACKING_WHERE} AND c.id = ?", (collocation_id,)
            ).fetchone()
            if row is None:
                return "ineligible"
            if row["asked"] is not None:
                return "already_requested"
            conn.execute(
                "INSERT INTO production_requests (collocation_id, requested_at) VALUES (?, ?)",
                (collocation_id, datetime.now(UTC).isoformat()),
            )
            self._commit(conn)
        return "requested"

    def clear_production_request(self, collocation_id: int) -> None:
        """Drop the request once the mint has served the word (review F5: a kept row revived with a retired cloze)."""
        with self._get_conn() as conn:
            conn.execute("DELETE FROM production_requests WHERE collocation_id = ?", (collocation_id,))
            self._commit(conn)

    def decline_production_request(self, collocation_id: int) -> None:
        """End a request the mint can never serve (its notetype has no production template).

        The word is then neither offered nor a candidate, instead of reading "asked"
        forever (review F3).
        """
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE production_requests SET declined_at = ? WHERE collocation_id = ?",
                (datetime.now(UTC).isoformat(), collocation_id),
            )
            self._commit(conn)

    def production_request_states(self) -> dict[int, bool]:
        """Every word *Make a production card* may be offered for, and whether it was asked.

        Keyed by collocation id. One query for the whole reader: the eligible set is
        the mint's own predicate minus its graduation clause.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT c.id AS id, pr.collocation_id IS NOT NULL AS asked {_PRODUCTION_LACKING_WHERE}"
            ).fetchall()
        return {int(r["id"]): bool(r["asked"]) for r in rows}

    def list_words_awaiting_production(self, limit: int) -> list[ProductionCandidate]:
        """Return up to *limit* candidates for the production mint, in DECK order.

        Words the learner asked for from the reader come first, in the order asked
        (tunatale-dvdm.4); ``requested_at`` is written once, so the key stays
        immutable for the pre-stage below.

        Deck order is ``anki_note_id`` ascending — the same rule
        ``reposition_production_cards`` uses to lay out the reserved production
        band, so mint order and serve order cannot diverge. For the imported deck
        that is frequency order: ``Spearman(note_id, zipf) = -0.706`` (n=2987,
        re-measured 2026-08-23, reproducing 30dd0ec's -0.701).

        ⚠️ Do NOT order by ``c.id``. It looks like a free tiebreaker for deck
        order and is measurably the REVERSE of it (Spearman +0.514), which mints
        the rarest words first — the qf6.11 complaint. ``corpus_frequency`` is no
        substitute either: 100% populated, every value 0. And measure note ids
        with a RANK correlation; they are epoch millis spanning ~9e10, so Pearson
        on raw values reads -0.019 and looks like no signal at all.

        ⚠️ The ordering key must be IMMUTABLE, which is the other half of why this
        is not ``last_review``. The pre-stage (``prestage_production_images``)
        fetches images for this queue's head off the sync's critical path, and the
        mint then consumes them. Under "freshest first" any review session
        rewrote the head, so the mint asked for words the pre-stage never saw and
        fetched inline instead — a measured 10.0s median per image, up to 10 per
        sync, which was 88-97%% of a 30-160s sync (tunatale-byw). Ordering on
        something a review cannot touch is what makes that buffer hit.

        Note this cannot filter on whether the word's Anki notetype can actually
        carry a production card — that lives in the collection, not here. The
        phase asks the writer per candidate (``production_capable``), which is
        what keeps Slovene's 77 ``Basic``/``Cloze`` rows out. ``card_type`` is
        NOT a usable substitute: those rows are stored as ``vocab``.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                f"""
                SELECT c.*, pr.collocation_id IS NOT NULL AS requested_flag {_AWAITING_PRODUCTION_WHERE}
                ORDER BY pr.requested_at IS NULL, pr.requested_at, c.anki_note_id ASC, c.id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [
                ProductionCandidate(
                    row["guid"],
                    self._row_to_item(conn, row),
                    row["id"],
                    row["anki_note_id"],
                    requested=bool(row["requested_flag"]),
                )
                for row in rows
            ]

    def list_production_cards_missing_images(self, limit: int) -> list[ProductionCandidate]:
        """Return up to *limit* production cards that have no image and no cloze.

        The repair queue. These rows are NOT mint candidates — they already hold
        a production direction, which is exactly why the mint queue cannot see
        them and why they were never retried. See
        ``_PRODUCTION_MISSING_IMAGE_WHERE`` for how a row gets into this state.

        Ordered by ``anki_note_id`` for the same reason
        ``list_words_awaiting_production`` is: the key must be IMMUTABLE, or a
        review session rewrites the head between the pass that fetches and the
        one that reads. Frequency order is a free side benefit here, not the
        point — this queue is normally a handful of rows deep.

        Returns the same ``ProductionCandidate`` shape as the mint queue so the
        pre-stage can run both through one fetch loop.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                f"""
                SELECT c.* {_PRODUCTION_MISSING_IMAGE_WHERE}
                ORDER BY c.anki_note_id ASC, c.id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [
                ProductionCandidate(row["guid"], self._row_to_item(conn, row), row["id"], row["anki_note_id"])
                for row in rows
            ]

    def list_dirty_field_edits(self) -> list[tuple[str, int | None, str, SRSItem, int]]:
        """Return (guid, anki_note_id, dirty_fields_str, SRSItem, id) for rows with non-empty dirty_fields."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM collocations WHERE dirty_fields IS NOT NULL AND dirty_fields != ''"
            ).fetchall()
            return [
                (row["guid"], row["anki_note_id"], row["dirty_fields"], self._row_to_item(conn, row), row["id"])
                for row in rows
            ]
