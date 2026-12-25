"""OfflineWriter — write notes/cards/config/media into collection.anki2 via raw sqlite3.

Moved verbatim out of ``app/anki/sync.py`` (Phase 9 mechanical split).
``app.plugins.anki_sync.sync`` re-exports ``OfflineWriter``, so existing imports keep working.
"""

from __future__ import annotations

import json as _json
import re
import sqlite3
import time as _time
from collections.abc import Collection
from contextlib import closing, suppress
from pathlib import Path
from typing import NamedTuple

from app.cards.field_map import get_profile, profiles_carrying
from app.cards.sentence_notetype import NAME as SENTENCE_NOTETYPE
from app.cards.vocab_notetype import ALSO_FIELD
from app.common.guid import compute_guid
from app.plugins.anki_sync.production_card import IMAGE_FIELD, PRODUCTION_TEMPLATE
from app.plugins.anki_sync.sqlite_reader import find_deck_id
from app.plugins.anki_sync.sync_common import DuplicateNoteError
from app.srs.anki_mirror.protobuf_wire import (
    find_varint_field,
    pb_remove_field,
    pb_replace_or_insert_varint,
)
from app.srs.anki_mirror.rollover import anki_today

#: The field of TT's own vocab notetypes that holds the word's recording
#: (``app.cards.vocab_notetype``). An imported notetype without a field of this
#: name simply has no ``audio`` role.
AUDIO_FIELD = "Audio"

_FIELD_SEP = "\x1f"


class MintedCard(NamedTuple):
    """The production card a mint landed on.

    ``created`` distinguishes a card this mint inserted from one it *adopted* —
    Anki's own generator, or an earlier mint, having got there first. Callers
    report the two separately: a run that is all adoptions means the phase is
    re-walking work already done, which is idempotency, not progress.
    """

    card_id: int
    due: int
    created: bool
    #: With ``front=True`` (a word the learner asked for, tunatale-dvdm.4): the
    #: recognition card moved to the front with it, and its new position.
    recognition_card_id: int | None = None
    recognition_due: int | None = None


#: Reserved position band for TT-minted production cards, used when the deck gathers
#: new cards in ASCENDING position. It sits below every imported card (the Norwegian
#: deck's new cards start at 1518) so minted production drains before new vocabulary,
#: and it fills UPWARD so mint order and serve order agree — which is what keeps
#: tunatale-qf6.11's frequency-ordered minting visible to the learner. Allocating
#: downward from the frontier instead would serve the most recently minted card
#: first, silently reintroducing the bug qf6.11 exists to fix.
#:
#: Negative positions are not a trick: ``cards.due`` is an i32 and Anki's scheduler
#: orders them correctly — pinned against the binary in
#: ``tests/test_parity_front_positions.py``.
_PRODUCTION_BAND_FLOOR = -1_000_000
_PRODUCTION_BAND_CEILING = 0

#: A course's card list (tunatale-h0q3.43) must reach the deck in ITS order, which
#: the front allocator reverses: newest frontmost. A course note carries this tag,
#: and its cards go first-in-first-out from a region opened ``COURSE_REGION_GAP``
#: ahead of every new card in the collection (``_next_course_position``). Later TT
#: front adds still land ahead of the region; the frequency deck stays behind it.
#: The gap is room for ~1,800 Wolff cards fifty times over; the tag is how a later
#: sync finds the course's newest position again.
COURSE_TAG = "tt-course"
COURSE_REGION_GAP = 100_000
#: A card placed at the FRONT on a course note (a blank the learner mined,
#: tunatale-h0q3.52) is not the course's: the note carries ``tt-mined-c<N>`` for
#: it (N = its cloze number, ord + 1), and ``_next_course_position`` skips it.
#: Without that, a mined card still new after the line's course cards were
#: learned became the course's anchor, and every later course card followed it
#: through ordinary new-card positions (owner chose the tag, 2026-11-10). The
#: prefix has no ``_`` or ``%``, so it is safe inside LIKE.
MINED_TAG_PREFIX = "tt-mined-c"
#: TT's tag exactly as TT writes it: the prefix, then a cloze number with no
#: leading zero. Anything else that merely starts with the prefix is the
#: learner's own tag (``tt-mined-check``): never parsed, never removed. A bare
#: ``startswith`` once ran ``int()`` on such a tag and stopped the sync.
_MINED_TAG = re.compile(re.escape(MINED_TAG_PREFIX) + r"([1-9][0-9]*)")


def _mined_ord(tag: str) -> int | None:
    """The card ord a ``tt-mined-c<N>`` tag names (N - 1), or ``None`` for any other tag."""
    match = _MINED_TAG.fullmatch(tag)
    return int(match.group(1)) - 1 if match else None


def _with_course_tag(tags: list[str] | None, course: bool) -> list[str]:
    """*tags*, plus ``COURSE_TAG`` once when the note is a course card."""
    tags = list(tags or [])
    if course and COURSE_TAG not in tags:
        tags.append(COURSE_TAG)
    return tags


def _strip_markup(field: str) -> str:
    """A field as its sort value: tags removed, trimmed (how ``create_note`` derives ``sfld``)."""
    return re.sub(r"<[^>]+>", "", field).strip()


def bump_col_mod(conn: sqlite3.Connection) -> None:
    """Mark the collection changed: ``col.mod`` = now, in MILLISECONDS.

    ``col.mod`` is Anki's ``TimestampMillis`` (rslib ``SyncMeta.modified``), unlike
    ``cards.mod``/``notes.mod``, which are seconds. Writing the seconds stamp here
    (tunatale-6zoc) left a 10-digit value below the 13-digit ``col.ls``, and rslib
    then reads the collection as NOT newer than the server:
    ``compared_to_remote`` sets ``local_is_newer = local.modified > remote.modified``
    (false, so the client withholds its config), and ``collection_changed_since_sync``
    (``mod > ls``) reports no local changes over rows TT just dirtied.

    Clamped above both the current value and ``col.ls``. After a sync ``mod == ls ==
    the server's modified``; a server clock ahead of this machine would make plain
    ``now`` smaller than that, and a value EQUAL to it would make rslib answer
    NoChanges and skip the push. ``MAX(now, mod + 1, ls + 1)`` can equal neither.

    Never touches ``col.usn`` — it is the sync anchor, not a dirty flag (Layer 61).
    """
    now_ms = int(_time.time() * 1000)
    conn.execute("UPDATE col SET mod = MAX(?, mod + 1, ls + 1)", (now_ms,))


class OfflineWriter:
    """Write changes directly into a raw sqlite3.Connection to collection.anki2.

    Every mutation sets ``usn = -1`` and bumps ``mod`` on the touched row plus
    ``col`` so AnkiWeb's next sync sees the change as local-dirty. See
    ``.claude/rules/anki-sync.md`` for the full contract.

    ``media_dir``: path to ``collection.media/`` directory on disk (optional).
        Required for ``store_media_file`` to actually write files.
    ``media_db_path``: explicit path to ``collection.media.db`` (optional).
        Defaults to ``media_dir/../collection.media.db`` when media_dir is set.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        media_dir: Path | None = None,
        media_db_path: Path | None = None,
        *,
        gather_descending: bool = False,
    ) -> None:
        self._conn = conn
        self._media_dir = media_dir
        self._media_db_path = media_db_path
        # The deck's mirrored NewCardGatherPriority (Layer 83). It decides which END
        # of the position range is the front of the new queue, and therefore where a
        # newly written card has to go to be seen. Defaults to Anki's own app default
        # (DECK, ascending); the Slovene deck is the one on HighestPosition.
        self._gather_descending = gather_descending

    def _next_front_position(self, slots: int = 1) -> int:
        """Base position for ``slots`` consecutive cards at the FRONT of the new queue.

        "Front" is whichever end the deck gathers from, so this is `MAX(due)+1` under
        HighestPosition and `MIN(due)-slots` under DECK. Cards are then written at
        ``base + ord``, which keeps a note's templates contiguous and in ord order.

        Used for TunaTale's own additions, whose whole point is to surface
        immediately (Layer 24/25): the caller adds oldest-first, each addition lands
        ahead of the previous one, and the freshest ends up frontmost under either
        gather direction.

        ⚠️ Before Layer 83 this was unconditionally `MAX(due)+1`, which is the front
        only under HighestPosition. On the Norwegian deck — DECK gather — it put
        every fresh /listen add at the very BACK, behind 1400+ imported words.
        """
        if self._gather_descending:
            row = self._conn.execute("SELECT IFNULL(MAX(due), 0) FROM cards WHERE type = 0").fetchone()
            return int(row[0] or 0) + 1
        row = self._conn.execute("SELECT MIN(due) FROM cards WHERE type = 0").fetchone()
        lowest = int(row[0]) if row is not None and row[0] is not None else 1
        return lowest - slots

    def _front_ahead_of_band(self, slots: int = 1) -> int:
        """``_next_front_position``, and under DECK gather never behind the production band.

        A word the learner asked for (tunatale-dvdm.4) must be served before the
        band's FIFO, even when the band has no card yet and gains its first later
        in the same sync (a band card takes ``_PRODUCTION_BAND_FLOOR``). Under
        HighestPosition there is no band, so the front is the front.
        """
        base = self._next_front_position(slots)
        if self._gather_descending:
            return base
        return min(base, _PRODUCTION_BAND_FLOOR - slots)

    def _next_course_position(self, slots: int = 1) -> int:
        """Base position for a course note's ``slots`` cards: right after the course's newest new card.

        FIFO in the deck's gather direction: one past the highest course position
        under DECK gather, ``slots`` below the lowest under HighestPosition. With no
        course card still new, it opens a region ``COURSE_REGION_GAP`` ahead of every
        new card, so a course is never behind the frequency deck it is meant to
        precede. Cards are then written at ``base + ord``, like the front allocator.
        A card its note tags as mined (``MINED_TAG_PREFIX``) is not a course card here.
        """
        course_sql = (
            "SELECT {agg}(c.due) FROM cards c JOIN notes n ON n.id = c.nid "
            "WHERE c.type = 0 AND (' ' || n.tags || ' ') LIKE ? "
            f"AND (' ' || n.tags || ' ') NOT LIKE '% {MINED_TAG_PREFIX}' || (c.ord + 1) || ' %'"
        )
        like = f"% {COURSE_TAG} %"
        if self._gather_descending:
            row = self._conn.execute(course_sql.format(agg="MIN"), (like,)).fetchone()
            if row[0] is not None:
                return int(row[0]) - slots
            row = self._conn.execute("SELECT IFNULL(MAX(due), 0) FROM cards WHERE type = 0").fetchone()
            return int(row[0]) + COURSE_REGION_GAP
        row = self._conn.execute(course_sql.format(agg="MAX"), (like,)).fetchone()
        if row[0] is not None:
            return int(row[0]) + 1
        row = self._conn.execute("SELECT IFNULL(MIN(due), 1) FROM cards WHERE type = 0").fetchone()
        return int(row[0]) - COURSE_REGION_GAP

    def _next_production_position(self) -> int:
        """Next position in the reserved production band — FIFO, ahead of the deck.

        Production cards want the opposite growth direction from ``_next_front_position``:
        the band fills toward the deck so that the FIRST card minted is the first
        served, preserving mint order across syncs rather than serving the newest
        batch first.

        Under HighestPosition there is no band — `MAX(due)+1` is already both the
        front of the queue and this writer's pre-existing behaviour, and the Slovene
        deck (the only one on that setting) does not mint production cards in
        practice, its notes having carried both templates since import. Documented
        residual: cross-batch order there is newest-first.
        """
        if self._gather_descending:
            row = self._conn.execute("SELECT IFNULL(MAX(due), 0) FROM cards WHERE type = 0").fetchone()
            return int(row[0] or 0) + 1
        row = self._conn.execute(
            "SELECT MAX(due) FROM cards WHERE type = 0 AND due >= ? AND due < ?",
            (_PRODUCTION_BAND_FLOOR, _PRODUCTION_BAND_CEILING),
        ).fetchone()
        if row is None or row[0] is None:
            return _PRODUCTION_BAND_FLOOR
        nxt = int(row[0]) + 1
        if nxt >= _PRODUCTION_BAND_CEILING:
            # A million minted cards against a 3009-word deck: unreachable, and if it
            # is reached something upstream is minting in a loop. Fail loudly rather
            # than hand out a position that collides with the imported deck.
            raise ValueError(
                f"production position band [{_PRODUCTION_BAND_FLOOR}, {_PRODUCTION_BAND_CEILING}) is exhausted"
            )
        return nxt

    def move_new_card_to_front(self, card_id: int, *, ahead_of_band: bool = False) -> int | None:
        """Give a still-new card the next FRONT position; return it, or ``None`` if the card is not new.

        ``due`` is a queue position only on a new card (type 0); on any other it is a
        schedule, and writing a position there would corrupt it. Dirty row, ``col.mod``
        only (Layer 61), committed. Used by the UI-cards release (tunatale-xqqz.4).
        """
        row = self._conn.execute("SELECT type FROM cards WHERE id = ?", (card_id,)).fetchone()
        if row is None or row[0] != 0:
            return None
        due = self._front_ahead_of_band() if ahead_of_band else self._next_front_position()
        ts = int(_time.time())
        self._conn.execute("UPDATE cards SET due = ?, mod = ?, usn = -1 WHERE id = ?", (due, ts, card_id))
        self._bump_col(ts)
        # Committed here, like every sibling write: safe_open closes without a commit,
        # and TT has already recorded the move, so a move left to a later phase's
        # commit was lost on a sync that had nothing else to write (review F1).
        self._conn.commit()
        return due

    def _bump_col(self, ts: int) -> None:
        # Bump col.mod (so Anki sees the collection changed) but DO NOT touch col.usn.
        # col.usn is the sync ANCHOR — the server's last USN — not a per-row dirty flag.
        # Clobbering it to -1 made AnkiWeb demand a full sync whenever another device
        # (e.g. the phone) advanced the server's USN (Layer 61; reproduced 2026-05-29).
        # The content rows we touch (cards/notes/revlog/decks) carry their own usn=-1,
        # which is what actually pushes on the next incremental sync.
        #
        # *ts* is the SECONDS stamp the caller wrote to cards.mod/notes.mod and is
        # deliberately NOT used here: col.mod is milliseconds (tunatale-6zoc).
        del ts
        bump_col_mod(self._conn)

    def _field_names_for_mid(self, mid: int) -> list[str]:
        """Field names (ord order) for the notetype *mid*, read from the collection.

        The ``fields`` table is authoritative — this works for any notetype
        (Slovene/Norwegian Vocabulary, Cloze's ["Text", "Back Extra"], …) without
        hardcoding. Raises ``ValueError`` when the mid has no field rows (or the
        collection has no ``fields`` table): Anki never produces a note like
        that, and the old fallback — the Slovene Vocabulary roster — would have
        written any other language's note by Slovene field positions
        (tunatale-w4m7.2).
        """
        try:
            rows = self._conn.execute("SELECT name FROM fields WHERE ntid = ? ORDER BY ord", (mid,)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        if not rows:
            raise ValueError(f"no fields for notetype {mid} in this collection")
        return [r["name"] for r in rows]

    def field_names_on_notetype(self, note_id: int, notetype: str) -> frozenset[str]:
        """Note *note_id*'s field names when it is of *notetype*, else none.

        For a field that only means something on one notetype: an imported deck's own
        "Meaning" is not the dictionary's (tunatale-fau0.10).
        """
        row = self._conn.execute(
            "SELECT nt.id, nt.name FROM notes n JOIN notetypes nt ON nt.id = n.mid WHERE n.id = ?", (note_id,)
        ).fetchone()
        if row is None or row["name"] != notetype:
            return frozenset()
        return frozenset(self._field_names_for_mid(row["id"]))

    def note_fields_by_role(self, note_id: int, *, language_code: str) -> dict[str, str] | None:
        """The Anki field each TT-editable role of *note_id* lives in.

        Roles are TT's names for what ``sync_push`` writes back: ``text`` (the
        L2), ``translation``, ``source_sentence``, ``image`` and ``audio`` (the
        word's own recording). A notetype with
        a field-role profile (read for *language_code*) says where its L2 and
        gloss live; one without keeps TT's own vocab layout (the L2 in the ord-0
        field, then ``English``). A role whose field the notetype does not have
        is LEFT OUT, so the caller can drop that edit instead of writing a
        field that is not there.

        This exists because ``sync_push`` used TT's vocab names on every note:
        on the Pimsleur notetype (Front / Back / Audio) a text edit landed in
        Front — the English — and an image or translation edit raised and
        aborted the whole sync (tunatale-w4m7.8, the first live tl sync).
        ``None`` when the note is not in this collection.
        """
        row = self._conn.execute("SELECT mid FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row is None:
            return None
        field_names = self._field_names_for_mid(row["mid"])
        name_row = None
        with suppress(sqlite3.OperationalError):  # no notetypes table (legacy test collections): no profile
            name_row = self._conn.execute("SELECT name FROM notetypes WHERE id = ?", (row["mid"],)).fetchone()
        profile = get_profile(name_row["name"], language_code) if name_row is not None else None
        wanted = {
            "text": profile.l2 if profile else field_names[0],
            "translation": profile.translation if profile else "English",
            "source_sentence": "Note",
            "image": IMAGE_FIELD,
            "audio": AUDIO_FIELD,
            "also": ALSO_FIELD,
        }
        return {role: name for role, name in wanted.items() if name in field_names}

    def also_fronts(self, language_code: str) -> list[tuple[int, tuple[str, ...], str]]:
        """``(note id, what its recognition front prints, its Also field)`` for each note asked about.

        Every note of a notetype whose profile reads the Also line, with a recognition card
        that is not suspended.
        """
        out = []
        for name, profile in profiles_carrying(ALSO_FIELD).items():
            if get_profile(name, language_code) != profile:
                continue  # another language's notetype
            row = None
            with suppress(sqlite3.OperationalError):  # no notetypes table (legacy test collections)
                row = self._conn.execute("SELECT id FROM notetypes WHERE name = ?", (name,)).fetchone()
            names = self._field_names_for_mid(row[0]) if row else []
            if ALSO_FIELD not in names:
                continue  # not in this collection, or from before the field
            printed = [names.index(f) for f in (profile.l2, "Spelling", "Word class") if f in names]
            for note_id, flds in self._conn.execute(
                "SELECT n.id, n.flds FROM notes n JOIN cards c ON c.nid = n.id"
                " WHERE n.mid = ? AND c.ord = ? AND c.queue != -1 ORDER BY n.id",
                (row[0], profile.recognition_ord),
            ).fetchall():
                values = flds.split(_FIELD_SEP)
                front = (name, *(values[i].strip().casefold() for i in printed))
                out.append((note_id, front, values[names.index(ALSO_FIELD)]))
        return out

    def update_note_fields(self, note_id: int, fields: dict[str, str], *, language_code: str) -> bool:
        """Write *fields* into *note_id*. Returns whether anything was written.

        A note absent from THIS collection returns ``False`` rather than raising:
        peer-sync writes ``tt_collection``, and a note the user deleted there is
        a recoverable state, not an error. But the caller must be able to TELL —
        returning ``None`` either way let ``sync_push`` clear ``dirty_fields``
        and count a push for a write that never happened (tunatale-7p4f).

        A write that changes field 0 also moves what Anki derives from it, as
        ``create_note`` does: ``csum`` (always the first field's checksum),
        ``sfld`` when the note sorts by field 0, and the ``guid`` when it is
        text-derived (``compute_guid`` of field 0, ``language_code`` and
        ``DisambigKey``). Writing ``flds`` alone left a renamed word card
        (sayis -> sais, 2026-10-03) sorted, duplicate-checked and identified as
        the old word — the defect ``update_cloze_text`` fixed for clozes. A note
        from the user's own deck keeps the guid Anki gave it. Raises
        :class:`DuplicateNoteError`, writing nothing, when the new guid belongs
        to a DIFFERENT note.
        """
        import hashlib

        row = self._conn.execute("SELECT flds, mid, sfld, guid FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row is None:
            return False
        field_names = self._field_names_for_mid(row["mid"])
        parts = row["flds"].split("\x1f")
        name_to_idx = {name: i for i, name in enumerate(field_names)}
        disambig_idx = name_to_idx.get("DisambigKey")

        def _disambig() -> str:
            return parts[disambig_idx] if disambig_idx is not None else ""

        old_first, old_disambig = _strip_markup(parts[0]), _disambig()
        for name, value in fields.items():
            idx = name_to_idx.get(name)
            if idx is None:
                raise ValueError(f"Unknown field name {name!r} for note {note_id}")
            parts[idx] = value
        new_first, new_disambig = _strip_markup(parts[0]), _disambig()
        sfld, guid = row["sfld"], row["guid"]
        csum = None
        if new_first != old_first:
            csum = int(hashlib.sha1(new_first.encode()).hexdigest()[:8], 16)
            if str(sfld) == old_first:
                sfld = new_first
        # The key is folded into a text-derived guid, so an edit to either moves it.
        # The old guid is checked against the OLD key (tunatale-h0q3.71: ko[genitive] -> nako).
        if (new_first, new_disambig) != (old_first, old_disambig) and guid == compute_guid(
            old_first, language_code, old_disambig
        ):
            guid = compute_guid(new_first, language_code, new_disambig)
            clash = self._conn.execute("SELECT id FROM notes WHERE guid = ? AND id != ?", (guid, note_id)).fetchone()
            if clash is not None:
                raise DuplicateNoteError(clash[0])
        ts = int(_time.time())
        self._conn.execute(
            "UPDATE notes SET flds = ?, sfld = ?, csum = COALESCE(?, csum), guid = ?, mod = ?, usn = -1 WHERE id = ?",
            ("\x1f".join(parts), sfld, csum, guid, ts, note_id),
        )
        self._bump_col(ts)
        self._conn.commit()
        return True

    def update_cloze_text(self, note_id: int, cloze_text: str, *, language_code: str) -> bool:
        """Rewrite a minted cloze's sentence in place. Returns whether anything was written.

        The ``/review`` "try again" control regenerates a cloze whose blank the
        learner found underdetermined (tunatale-keb0). Rewriting in place — not
        graving and re-minting — is what keeps the card's ``due``, ``ivl`` and
        revlog, which is the whole point: the history is worth more than the
        sentence it was earned on.

        ⚠️ **Why a cloze rewrite had its own method.** ``update_note_fields``
        wrote ``flds``/``mod``/``usn`` only (it now moves the derived columns
        too, since 2026-10-03), and a cloze's ``Text`` is field 0, from which
        ``create_cloze_note`` derives three more columns:

        - ``sfld`` — the browser's sort column and Anki's duplicate-check input.
          Left stale, the browser lists the note under a sentence it no longer
          has.
        - ``csum`` — the checksum OF ``sfld``. Stale together with it.
        - ``guid`` — ``compute_guid(cloze_text, language_code, "")``. This is the
          one with teeth: ``create_cloze_note`` looks a note up by that hash
          before inserting, so a stale guid means a later cloze producing this
          same sentence finds nothing and mints a SECOND note for text already
          in the deck.

        Rewriting ``notes.guid`` is inside the envelope, not a new liberty:
        ``.claude/rules/anki-sync.md`` records that a guid rewrite "stays within
        incremental-sync territory", and the retired ``backfill_guids`` migration
        did exactly this to every note in a deck. Its AnkiWeb full-sync warning
        was about rewriting thousands at once; one note carrying ``usn = -1``
        pushes incrementally like any edited note.

        Raises :class:`DuplicateNoteError` when the new text belongs to a
        DIFFERENT note, leaving this one untouched — two notes sharing a guid is
        the collision hazard ``warn_if_guid_collisions`` exists to catch, and
        ``create_cloze_note`` refuses it on the insert path for the same reason.
        """
        import hashlib

        row = self._conn.execute("SELECT flds, mid FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row is None:
            # Same contract as `update_note_fields` (tunatale-7p4f): the note is
            # absent from THIS collection — during peer-sync that is
            # `tt_collection` — which is recoverable, but the caller must be able
            # to tell so it does not clear a dirty flag for a write that never
            # landed.
            return False

        new_guid = compute_guid(cloze_text, language_code, "")
        clash = self._conn.execute("SELECT id FROM notes WHERE guid = ? AND id != ?", (new_guid, note_id)).fetchone()
        if clash is not None:
            raise DuplicateNoteError(clash[0])

        field_names = self._field_names_for_mid(row["mid"])
        parts = row["flds"].split("\x1f")
        try:
            text_idx = field_names.index("Text")
        except ValueError:
            raise ValueError(f"Note {note_id} has no 'Text' field — not a Cloze note") from None
        parts[text_idx] = cloze_text

        ts = int(_time.time())
        self._conn.execute(
            "UPDATE notes SET flds = ?, sfld = ?, csum = ?, guid = ?, mod = ?, usn = -1 WHERE id = ?",
            (
                "\x1f".join(parts),
                cloze_text,
                int(hashlib.sha1(cloze_text.encode()).hexdigest()[:8], 16),
                new_guid,
                ts,
                note_id,
            ),
        )
        self._bump_col(ts)
        self._conn.commit()
        return True

    def suspend(self, card_ids: list[int]) -> None:
        ts = int(_time.time())
        placeholders = ",".join("?" * len(card_ids))
        self._conn.execute(
            f"UPDATE cards SET queue = -1, mod = ?, usn = -1 WHERE id IN ({placeholders})",
            (ts, *card_ids),
        )
        self._bump_col(ts)
        self._conn.commit()

    def unsuspend(self, card_ids: list[int]) -> None:
        ts = int(_time.time())
        placeholders = ",".join("?" * len(card_ids))
        # Restore queue from type: new→0, learning/relearning→1, review→2.
        self._conn.execute(
            f"""
            UPDATE cards
            SET queue = CASE
                WHEN type = 0 THEN 0
                WHEN type = 1 THEN 1
                WHEN type = 3 THEN 1
                ELSE 2
            END,
            mod = ?, usn = -1
            WHERE id IN ({placeholders}) AND queue = -1
            """,
            (ts, *card_ids),
        )
        self._bump_col(ts)
        self._conn.commit()

    def set_due_date(self, card_ids: list[int], days: str, ivl: int | None = None) -> None:
        """Make *card_ids* review cards due *days* from today.

        *ivl* is the interval to store (Layer 89): the caller knows the last
        review and passes ``review_interval_for_due``. Without it the interval
        falls back to the days from today, which is right only when the card was
        reviewed today.
        """
        days_int = int(days)
        col_row = self._conn.execute("SELECT crt FROM col LIMIT 1").fetchone()
        col_crt = int(col_row[0] if isinstance(col_row, (tuple, list)) else col_row["crt"] or 0)
        # THE set_due_date midnight-4am BUG (fixed 2026-07-29). This was
        #     days_since_crt = (date.today() - date.fromtimestamp(col_crt)).days
        # `date.today()` ignores the 04:00 rollover, so a push between midnight and
        # 04:00 computed a day one AHEAD and wrote pushed due dates a day late.
        # `anki_today()` is the rollover-aware "which Anki day is it?" answer.
        #
        # MEASURED, do not "improve" this to compute_anki_day_index(col_crt): with a
        # 04:00-anchored crt that helper returns the SAME index at 01:00, 03:00 and
        # 12:00 (940/940/940) — identical to date.today() — so it does NOT fix this
        # bug, while anki_today() correctly yields 939 before rollover. Whether the
        # helper is right for a differently-anchored crt is an open question about
        # the real collection's crt convention; it is not resolvable without reading
        # production data, so the minimal fix keeps the original arithmetic and only
        # makes its day input rollover-aware.
        from datetime import date as _date

        days_since_crt = (anki_today() - _date.fromtimestamp(col_crt)).days
        new_due = days_since_crt + days_int
        new_ivl = ivl if ivl is not None else max(1, days_int)
        ts = int(_time.time())
        placeholders = ",".join("?" * len(card_ids))
        # Preserve suspension (queue=-1): only update due/ivl/mod/usn.
        # For other states, promote to review (queue=2, type=2).
        self._conn.execute(
            f"""
            UPDATE cards
            SET due = ?,
                ivl = ?,
                queue = CASE WHEN queue = -1 THEN queue ELSE 2 END,
                type  = CASE WHEN queue = -1 THEN type  ELSE 2 END,
                left  = CASE WHEN queue = -1 THEN left ELSE 0 END,
                mod = ?,
                usn = -1
            WHERE id IN ({placeholders})
            """,
            (new_due, new_ivl, ts, *card_ids),
        )
        self._bump_col(ts)
        self._conn.commit()

    def forget_card(self, card_id: int) -> None:
        """Reset a card to NEW — Anki's "Forget".

        Clears the schedule and FSRS memory so the card is genuinely new in
        Anki, mirroring TT's ``reset_collocation``. sync_push calls this when a
        TT reset marks a NEW-state direction dirty, so a reset in TunaTale
        forgets the card in Anki too instead of silently diverging (Anki keeping
        the graduated review while TT shows a fresh NEW card; 2026-06-04).

        Places the card at the tail of the new queue (``MAX(due)+1`` over
        existing new cards) and drops ``data`` to ``{}`` so it carries no FSRS
        ``s``/``d`` — NULL-R, like any never-graded card.

        This is Anki's Forget with "reset repetition and lapse counts" ticked,
        and like it, it logs the reset (Layer 90): a revlog row with ``type = 4``
        and ``factor = 0``, ``lastIvl`` = the interval the card had. That row is
        ``RevlogEntry::is_reset``, the marker Anki's FSRS code reads to ignore the
        reviews before it; without it a recompute from the revlog would give a
        card both apps call new its old memory state back. Pinned against the
        binary by tests/test_parity_forget.py. A card that is missing is left
        alone, row and all.
        """
        ts = int(_time.time())
        before = self._conn.execute("SELECT ivl FROM cards WHERE id = ?", (card_id,)).fetchone()
        if before is None:
            return
        row = self._conn.execute("SELECT IFNULL(MAX(due), 0) FROM cards WHERE type = 0").fetchone()
        new_due = int(row[0] or 0) + 1
        self._conn.execute(
            """
            UPDATE cards
            SET type = 0, queue = 0, due = ?, ivl = 0, factor = 0,
                reps = 0, lapses = 0, odue = 0, odid = 0, data = '{}',
                mod = ?, usn = -1
            WHERE id = ?
            """,
            (new_due, ts, card_id),
        )
        # write_revlog bumps col.mod and commits.
        self.write_revlog(
            cid=card_id,
            ease=0,
            ivl=0,
            last_ivl=int(before[0] or 0),
            factor=0,
            time_ms=0,
            type_=4,
            reps_bump=0,
            lapses_bump=0,
        )

    def get_current_card_state(self, card_id: int) -> dict | None:
        """Return Anki's current `queue`/`type`/`left`/`mod`/`due`/`ivl` for the card,
        or None if the card doesn't exist. Used by sync_push (Fix 3) to skip writes
        when Anki has more progress than TT; `mod` (epoch secs of Anki's last change)
        lets the recency guard avoid discarding a NEWER TT grade (Layer 69). `due`
        and `ivl` are how the push tells whether a change nobody graded moved the
        schedule, and so whether Anki gets a manual revlog row for it (Layer 88).
        """
        row = self._conn.execute(
            "SELECT queue, type, IFNULL(left, 0), mod, due, ivl FROM cards WHERE id = ?",
            (card_id,),
        ).fetchone()
        if row is None:
            return None
        return {"queue": row[0], "type": row[1], "left": row[2], "mod": row[3], "due": row[4], "ivl": row[5]}

    def set_learning_state(self, card_id: int, left: int, due_at: int, *, type_: int = 1, queue: int = 1) -> None:
        """Update a learning/relearning card's left, due, queue, type.

        ``type_``: 1 for LEARNING (new card walking through learn_steps),
        3 for RELEARNING (review card lapsed and walking through relearn_steps).
        ``queue``: 1 (intraday learning, ``due_at`` an epoch-seconds timestamp) or 3
        (DayLearn, ``due_at`` a col-day number), Anki's choice when the step reaches
        the next cutoff (Layer 109; TT wrote 1 for both until then).

        Suspended cards (queue=-1) keep their suspension; left/due/type/mod still
        update so the card resumes correctly when later unsuspended.
        """
        ts = int(_time.time())
        self._conn.execute(
            """
            UPDATE cards
            SET left = ?,
                due = ?,
                queue = CASE WHEN queue = -1 THEN queue ELSE ? END,
                type = ?,
                mod = ?,
                usn = -1
            WHERE id = ?
            """,
            (left, due_at, queue, type_, ts, card_id),
        )
        self._bump_col(ts)
        self._conn.commit()

    def _revlog_id_exists(self, revlog_id: int) -> bool:
        """True if a revlog row already uses *revlog_id* (PK-collision probe)."""
        return self._conn.execute("SELECT 1 FROM revlog WHERE id = ? LIMIT 1", (revlog_id,)).fetchone() is not None

    def max_revlog_id_for_card(self, card_id: int) -> int:
        """Return MAX(id) from revlog for *card_id*, or 0 if no rows exist.

        Used by sync_push to find the watermark for per-grade tt_revlog row
        selection: any tt_revlog row with id > this value is unpushed.
        """
        row = self._conn.execute("SELECT MAX(id) FROM revlog WHERE cid = ?", (card_id,)).fetchone()
        return row[0] if row and row[0] is not None else 0

    def revlog_ids_for_card(self, card_id: int, *, reviews_only: bool = False) -> set[int]:
        """The ids of *card_id*'s revlog rows; with *reviews_only*, answers only.

        An answer is ``type`` 0-3. Type 4 (manual: Set Due Date, Forget) and
        type 5 (rescheduled, which an Optimize writes for every card it moves)
        are not reviews, and the push must not read one as "Anki reviewed this
        card after TT did" (tunatale-p0rk).
        """
        where = " AND type IN (0, 1, 2, 3)" if reviews_only else ""
        return {r[0] for r in self._conn.execute(f"SELECT id FROM revlog WHERE cid = ?{where}", (card_id,))}

    def restore_card_counts(self, card_id: int, *, reps: int, lapses: int) -> None:
        """Raise a card's ``reps``/``lapses`` to TT's, writing no revlog row (Layer 111).

        For a card put back under its old id: its revlog survived the delete, so
        there is no review to send, only the counts the re-insert left at 0. Never
        lowers a count, and touches the row (usn -1, mod now) only when one moves.
        """
        ts = int(_time.time())
        cur = self._conn.execute(
            "UPDATE cards SET reps = MAX(reps, ?), lapses = MAX(lapses, ?), mod = ?, usn = -1"
            " WHERE id = ? AND (reps < ? OR lapses < ?)",
            (reps, lapses, ts, card_id, reps, lapses),
        )
        if cur.rowcount:
            self._bump_col(ts)
            self._conn.commit()

    def write_revlog(
        self,
        *,
        cid: int,
        ease: int,
        ivl: int,
        last_ivl: int,
        factor: int,
        time_ms: int,
        type_,
        preferred_id=None,
        is_lapse: bool = False,
        ds_reps: int | None = None,
        ds_lapses: int | None = None,
        reps_bump: int | None = None,
        lapses_bump: int | None = None,
    ) -> None:
        max_row = self._conn.execute("SELECT MAX(id) FROM revlog").fetchone()
        max_id = (max_row[0] or 0) if max_row else 0
        base = preferred_id if preferred_id is not None else int(_time.time() * 1000)
        # Layer 74: insert at the exact grade-time id (preferred_id) when it's
        # free, instead of always bumping past max_id. Two reasons:
        #  1. Temporal honesty — a TT grade made *before* a later (e.g. phone)
        #     grade should sort before it in the revlog, not get shoved after.
        #  2. Self-echo suppression — preferred_id equals the id of TT's own
        #     `tt_revlog` grade row (both are int(last_review*1000)). Landing the
        #     Anki copy at that same id lets sync_pull's ingest recognise it via
        #     `held_ids` (get_tt_revlog_ids) and NOT re-ingest it as a duplicate
        #     "Anki" grade. The old unconditional `max(base, max_id+1)` bumped the
        #     id off the grade time whenever any later revlog row existed, so the
        #     echo landed outside has_revision_near's ±5s window and was counted
        #     twice (inflated reviews_today after a parallel-graded card synced).
        # Only bump on a genuine PK collision (preferred_id already taken).
        if preferred_id is not None and not self._revlog_id_exists(preferred_id):
            rid = preferred_id
        else:
            rid = max(base, max_id + 1)
        self._conn.execute(
            "INSERT INTO revlog (id, cid, usn, ease, ivl, lastIvl, factor, time, type) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (rid, cid, -1, ease, ivl, last_ivl, factor, time_ms, type_),
        )
        ts = int(_time.time())
        reps_inc = reps_bump if reps_bump is not None else 1
        lapse_inc = lapses_bump if lapses_bump is not None else (1 if is_lapse else 0)
        self._conn.execute(
            "UPDATE cards SET reps = MAX(reps + ?, ?), lapses = MAX(lapses + ?, ?), mod = ?, usn = -1 WHERE id = ?",
            (reps_inc, ds_reps or 0, lapse_inc, ds_lapses or 0, ts, cid),
        )
        self._bump_col(ts)
        self._conn.commit()

    def bury_siblings(
        self,
        *,
        graded_card_id: int,
        graded_queue: int,
        bury_new: bool = False,
        bury_reviews: bool = False,
        bury_interday_learning: bool = False,
    ) -> int:
        """Replicate Anki's grade-time sibling-bury for a TT-graded card.

        Anki's ``answer_card`` calls ``maybe_bury_siblings`` → ``bury_siblings`` →
        ``all_siblings_for_bury`` (rslib/.../bury_and_suspend.rs:132 +
        siblings_for_bury.sql). TT's ``sync_push`` writes the grade directly into
        the cards/revlog tables and never hits ``answer_card``, so without this
        method TT-graded notes leave their siblings unburied on the Anki side —
        Anki then keeps the sibling in today's review pool, diverging from TT
        which excludes the whole note via the ``last_review=today`` filter.

        ``graded_queue`` is the card's queue AFTER the grade. The
        ``exclude_earlier_gathered_queues`` rule then drops bury flags whose
        target queue has a higher ``gather_ord`` than the graded card:
        Learn/PreviewRepeat=0, DayLearn=1, Review=2, New=3. Concretely:

        - graded Review (gather_ord=2): bury_interday_learning (queue=3 has
          gather_ord=1) gets dropped — wait, 1 ≤ 2 so it's KEPT under the
          Anki rule ``self.bury_X &= queue.gather_ord() <= X.gather_ord()``.

        Re-check: the Anki rule is keep-if `queue.gather_ord() <= X.gather_ord()`.
        So ``bury_interday_learning`` (X=DayLearn=1) is kept only when graded
        gather_ord ≤ 1. Review-graded has gather_ord=2, so interday is dropped.
        ``bury_reviews`` (X=Review=2) is kept when graded gather_ord ≤ 2 (all
        Learn/DayLearn/Review grades). ``bury_new`` (X=New=3) is kept when
        graded gather_ord ≤ 3 — always true for any of these queues.

        Only siblings at queue ∈ {0 (New), 2 (Review), 3 (DayLearn)} are
        eligible; queue=1 (intra-day Learn) and queue=-1/-2/-3 (suspended /
        already-buried) are never touched.

        Writes queue=-2 (sched-buried) + ``mod``/``usn=-1`` on each affected
        sibling, then bumps ``col``. Returns the count of buried siblings.
        """
        queue_to_gather_ord = {0: 3, 1: 0, 2: 2, 3: 1, 4: 0}
        graded_gather_ord = queue_to_gather_ord.get(graded_queue, 255)
        if graded_gather_ord > 1:
            bury_interday_learning = False
        if graded_gather_ord > 2:
            bury_reviews = False
        if graded_gather_ord > 3:
            bury_new = False

        allowed_queues: list[int] = []
        if bury_new:
            allowed_queues.append(0)
        if bury_reviews:
            allowed_queues.append(2)
        if bury_interday_learning:
            allowed_queues.append(3)
        if not allowed_queues:
            return 0

        row = self._conn.execute("SELECT nid FROM cards WHERE id = ?", (graded_card_id,)).fetchone()
        if row is None:
            return 0
        nid = row[0] if isinstance(row, (tuple, list)) else row["nid"]

        ts = int(_time.time())
        placeholders = ",".join("?" * len(allowed_queues))
        cursor = self._conn.execute(
            f"""
            UPDATE cards
            SET queue = -2, mod = ?, usn = -1
            WHERE nid = ?
              AND id != ?
              AND queue IN ({placeholders})
            """,
            (ts, nid, graded_card_id, *allowed_queues),
        )
        count = cursor.rowcount
        if count > 0:
            self._bump_col(ts)
        self._conn.commit()
        return count

    # Card columns the force_fsrs path is allowed to set directly. Restricting the
    # set guards the dynamic column-name interpolation below against typos/injection.
    _SETTABLE_CARD_COLS = frozenset({"data", "ivl", "factor", "due", "queue", "type", "reps", "lapses", "left"})

    def set_specific_value_of_card(self, card_id: int, keys: list[str], new_values: list[str]) -> None:
        """Write arbitrary card columns (used by the force_fsrs path to persist data/ivl/factor).

        Mirrors set_due_date's write contract: stamps ``usn=-1`` and ``mod=now`` on the
        row and bumps ``col.mod`` (never ``col.usn`` — Layer 61). Numeric-looking values
        are coerced to int so INTEGER columns (ivl/factor/…) store integers; the JSON
        ``data`` blob (non-numeric) stays text.
        """
        if not keys:
            return
        unknown = set(keys) - self._SETTABLE_CARD_COLS
        if unknown:
            raise ValueError(f"set_specific_value_of_card: disallowed card column(s) {sorted(unknown)}")

        coerced: list[object] = []
        for v in new_values:
            try:
                coerced.append(int(v))
            except ValueError, TypeError:
                coerced.append(v)

        ts = int(_time.time())
        set_clause = ", ".join(f"{k} = ?" for k in keys) + ", mod = ?, usn = -1"
        self._conn.execute(
            f"UPDATE cards SET {set_clause} WHERE id = ?",
            (*coerced, ts, card_id),
        )
        self._bump_col(ts)
        self._conn.commit()

    def update_card_memory_state(
        self,
        card_id: int,
        *,
        stability: float,
        difficulty: float,
        last_review_secs: int | None = None,
        desired_retention: float | None = None,
    ) -> None:
        """Merge FSRS memory state into ``cards.data`` (Layer 70).

        Every TT grade push must carry the post-grade memory state, like Anki's
        own sync would — otherwise Anki's stored s/d/lrt go stale for TT-graded
        cards and the next pull's take-Anki reverts the grade (the cid=428
        lapse-arc loss, 2026-06-10). Merge, never replace: ``data`` also holds
        ``pos`` (new-card position), ``decay``, and ``dr``, which this write
        must not drop. ``dr`` is set only when absent (Anki's own grade-time
        value wins); ``lrt`` only when the grade has a timestamp. Same dirty
        contract as every card write: ``usn=-1``, ``mod=now``, ``col.mod`` bump.
        """
        row = self._conn.execute("SELECT data FROM cards WHERE id = ?", (card_id,)).fetchone()
        if row is None:
            return
        raw = row[0] or ""
        try:
            data = _json.loads(raw) if raw.strip() else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        data["s"] = float(stability)
        data["d"] = float(difficulty)
        if last_review_secs is not None:
            data["lrt"] = int(last_review_secs)
        if desired_retention is not None and "dr" not in data:
            data["dr"] = float(desired_retention)
        ts = int(_time.time())
        self._conn.execute(
            "UPDATE cards SET data = ?, mod = ?, usn = -1 WHERE id = ?",
            (_json.dumps(data), ts, card_id),
        )
        self._bump_col(ts)
        self._conn.commit()

    def get_sort_field_name(self, model_name: str) -> str:
        """Return the name of *model_name*'s sort field (field ord 0 = the L2 word).

        Lets callers build the ``fields`` dict with the right L2 key per notetype
        (e.g. "Slovene" vs "Norwegian") without hardcoding it.
        """
        row = self._conn.execute(
            "SELECT f.name FROM fields f JOIN notetypes n ON f.ntid = n.id WHERE n.name = ? ORDER BY f.ord LIMIT 1",
            (model_name,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Notetype {model_name!r} has no fields")
        return row["name"]

    def create_note(
        self, deck_name: str, model_name: str, fields: dict, tags: list, *, language_code: str, course: bool = False
    ) -> int:
        """Insert a new note + cards into the collection.

        The note's field layout is read from the collection's ``fields`` table
        for *model_name* (ord order), so any TT vocab notetype works — the L2
        word lives in field ord 0 (the sort field) and ``fields`` is keyed by
        the notetype's Anki field names. ``language_code`` folds into the GUID.

        ``course=True`` tags the note ``COURSE_TAG`` and places its cards after the
        course's earlier cards (``_next_course_position``) instead of at the front.

        Raises DuplicateNoteError if the computed GUID already exists.
        No col.scm change — data-only insert against an existing notetype.
        """
        import hashlib

        mid_row = self._conn.execute("SELECT id FROM notetypes WHERE name = ?", (model_name,)).fetchone()
        if mid_row is None:
            raise ValueError(f"Notetype {model_name!r} not found in notetypes table")
        mid = mid_row[0]

        did = find_deck_id(self._conn, deck_name)
        if did is None:
            raise ValueError(f"Deck {deck_name!r} not found")

        # Field order is authoritative from the collection; ord 0 = the L2/sort field.
        field_names = [
            r["name"] for r in self._conn.execute("SELECT name FROM fields WHERE ntid = ? ORDER BY ord", (mid,))
        ]
        sort_field = field_names[0]
        sfld = _strip_markup(fields.get(sort_field, ""))
        disambig = fields.get("DisambigKey", "")
        anki_guid = compute_guid(sfld, language_code, disambig)

        existing = self._conn.execute("SELECT id FROM notes WHERE guid = ?", (anki_guid,)).fetchone()
        if existing:
            raise DuplicateNoteError(existing[0])

        # Anki convention: ms-epoch IDs; bump past existing max in case the clock hasn't caught up
        ts_ms = int(_time.time() * 1000)
        max_row = self._conn.execute("SELECT MAX(id) FROM notes").fetchone()
        note_id = max(ts_ms, (max_row[0] or 0) + 1)

        flds = "\x1f".join(fields.get(name, "") for name in field_names)
        csum = int(hashlib.sha1(sfld.encode()).hexdigest()[:8], 16)
        ts = int(_time.time())
        tags = _with_course_tag(tags, course)
        tags_str = f" {' '.join(tags)} " if tags else ""

        self._conn.execute(
            "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
            "VALUES (?, ?, ?, ?, -1, ?, ?, ?, ?, 0, '')",
            (note_id, anki_guid, mid, ts, tags_str, flds, sfld, csum),
        )

        tmpl_rows = self._conn.execute("SELECT ord FROM templates WHERE ntid = ? ORDER BY ord", (mid,)).fetchall()
        slots = len(tmpl_rows) or 1
        next_due = self._next_course_position(slots) if course else self._next_front_position(slots=slots)

        for (ord_,) in tmpl_rows:
            card_id = note_id + ord_
            while self._conn.execute("SELECT 1 FROM cards WHERE id = ?", (card_id,)).fetchone():
                card_id += 1
            self._conn.execute(
                "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, "
                "factor, reps, lapses, left, odue, odid, flags, data) "
                "VALUES (?, ?, ?, ?, ?, -1, 0, 0, ?, 0, 0, 0, 0, 0, 0, 0, 0, '')",
                (card_id, note_id, did, ord_, ts, next_due + ord_),
            )

        self._bump_col(ts)
        self._conn.commit()
        return note_id

    def create_cloze_note(
        self,
        deck_name: str,
        cloze_text: str,
        back_extra: str = "",
        tags: list[str] | None = None,
        *,
        language_code: str,
        course: bool = False,
    ) -> int:
        """Insert a new Cloze note + cards into the collection.

        Cloze notetype is Anki built-in: fields are Text + Back Extra. One card
        per c1, c2, ... cloze number. For Phase F we use c1 only → one card per note.
        ``language_code`` folds into the GUID (so Slovene and Norwegian clozes of
        the same surface don't collide).

        ``course=True``: as for ``create_note``.

        Raises DuplicateNoteError if the computed GUID already exists.
        Raises ValueError if the Cloze notetype is not found.
        No col.scm change.
        """
        import hashlib

        mid_row = self._conn.execute("SELECT id FROM notetypes WHERE name = 'Cloze'").fetchone()
        if mid_row is None:
            raise ValueError("Cloze notetype not found in collection")
        mid = mid_row[0]

        did = find_deck_id(self._conn, deck_name)
        if did is None:
            raise ValueError(f"Deck {deck_name!r} not found")

        sfld = cloze_text
        anki_guid = compute_guid(cloze_text, language_code, "")

        existing = self._conn.execute("SELECT id FROM notes WHERE guid = ?", (anki_guid,)).fetchone()
        if existing:
            raise DuplicateNoteError(existing[0])

        ts_ms = int(_time.time() * 1000)
        max_row = self._conn.execute("SELECT MAX(id) FROM notes").fetchone()
        note_id = max(ts_ms, (max_row[0] or 0) + 1)

        flds = f"{cloze_text}\x1f{back_extra}"
        csum = int(hashlib.sha1(sfld.encode()).hexdigest()[:8], 16)
        ts = int(_time.time())
        tags = _with_course_tag(tags, course)
        tags_str = f" {' '.join(tags)} " if tags else ""

        self._conn.execute(
            "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
            "VALUES (?, ?, ?, ?, -1, ?, ?, ?, ?, 0, '')",
            (note_id, anki_guid, mid, ts, tags_str, flds, sfld, csum),
        )

        tmpl_rows = self._conn.execute("SELECT ord FROM templates WHERE ntid = ? ORDER BY ord", (mid,)).fetchall()
        slots = len(tmpl_rows) or 1
        next_due = self._next_course_position(slots) if course else self._next_front_position(slots=slots)

        for (ord_,) in tmpl_rows:
            card_id = note_id + ord_
            while self._conn.execute("SELECT 1 FROM cards WHERE id = ?", (card_id,)).fetchone():
                card_id += 1
            self._conn.execute(
                "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, "
                "factor, reps, lapses, left, odue, odid, flags, data) "
                "VALUES (?, ?, ?, ?, ?, -1, 0, 0, ?, 0, 0, 0, 0, 0, 0, 0, 0, '')",
                (card_id, note_id, did, ord_, ts, next_due + ord_),
            )

        self._bump_col(ts)
        self._conn.commit()
        return note_id

    def _sentence_mid(self) -> int:
        row = self._conn.execute("SELECT id FROM notetypes WHERE name = ?", (SENTENCE_NOTETYPE,)).fetchone()
        if row is None:
            raise ValueError(f"notetype {SENTENCE_NOTETYPE!r} is not in the collection")
        return row[0]

    def has_sentence_notetype(self) -> bool:
        """Whether the "TT Sentence" notetype exists (``add_sentence_notetype`` creates it)."""
        return self._conn.execute("SELECT 1 FROM notetypes WHERE name = ?", (SENTENCE_NOTETYPE,)).fetchone() is not None

    def sentence_note_text(self, note_id: int) -> str | None:
        """The ``Text`` field (field 0) of note *note_id* as the collection holds it, or None if it has no such note."""
        row = self._conn.execute("SELECT flds FROM notes WHERE id = ?", (note_id,)).fetchone()
        return None if row is None else row[0].split(_FIELD_SEP)[0]

    def note_field_values(self, note_id: int) -> list[str] | None:
        """Every field of note *note_id* as the collection holds it, in order, or None if it has no such note."""
        row = self._conn.execute("SELECT flds FROM notes WHERE id = ?", (note_id,)).fetchone()
        return None if row is None else row[0].split(_FIELD_SEP)

    def _add_sentence_cards(
        self, note_id: int, did: int, ords: list[int], *, course: bool, ts: int, front_ords: Collection[int] = ()
    ) -> None:
        """Insert a card for each of *ords* (in that order) the note lacks, at consecutive new positions.

        On a course note, the ords in *front_ords* still go to the FRONT of the new
        queue, where TT's own additions go: a blank the learner mined on a course
        line (tunatale-h0q3.52, owner 2026-11-10). The rest go to the course region.

        Placing a course card makes the note a course note even when a mined blank
        made it first, untagged (finding M3, tunatale-h0q3.66): before the course cards
        are placed, it gains ``COURSE_TAG`` and every front ord it already holds is
        tagged mined. Without the course tag the next lesson's region opens 100,000
        positions ahead of this one; with it alone, or with the mined tag written only
        after the placement, ``_next_course_position`` anchors on the mined card (at
        the front) and places the course's cards level with the frequency deck
        (review F2). The held ords are tagged, never inserted again (review F1).
        """
        have = {r[0] for r in self._conn.execute("SELECT ord FROM cards WHERE nid = ?", (note_id,))}
        missing = [o for o in ords if o not in have]
        if course:
            front = [o for o in missing if o in front_ords]
            placed_course = [o for o in missing if o not in front_ords]
            if placed_course:
                self._add_course_tag(note_id, ts=ts)
                held = [o for o in front_ords if o in have]
                self._tag_mined_cards(note_id, front=held, course=[], ts=ts)
            self._insert_sentence_cards(note_id, did, placed_course, course=True, ts=ts)
        else:
            front, placed_course = missing, []
        self._insert_sentence_cards(note_id, did, front, course=False, ts=ts)
        self._tag_mined_cards(note_id, front=front, course=placed_course, ts=ts)

    def _add_course_tag(self, note_id: int, *, ts: int) -> None:
        tags = self._conn.execute("SELECT tags FROM notes WHERE id = ?", (note_id,)).fetchone()[0].split()
        if COURSE_TAG not in tags:
            updated = _with_course_tag(tags, True)
            self._conn.execute(
                "UPDATE notes SET tags = ?, mod = ?, usn = -1 WHERE id = ?", (f" {' '.join(updated)} ", ts, note_id)
            )

    def _tag_mined_cards(self, note_id: int, *, front: list[int], course: list[int], ts: int) -> None:
        """Keep a course note's ``tt-mined-c<N>`` tags true: one per front-placed card it still has.

        Keyed on the NOTE's tag, not the caller's ``course``: a line whose course
        rows were all deleted is placed as ``course=False`` and is still a course
        note. A tag goes when its card goes, and when a course card is placed at
        its ord, because ords are reused (a new blank numbers above the cards the
        note still has). Written only on a change; the note row is already
        ``usn = -1`` in both callers, and is stamped again here.
        """
        tags = self._conn.execute("SELECT tags FROM notes WHERE id = ?", (note_id,)).fetchone()[0].split()
        if COURSE_TAG not in tags:
            return
        cards = {r[0] for r in self._conn.execute("SELECT ord FROM cards WHERE nid = ?", (note_id,))}
        mined = {o for t in tags if (o := _mined_ord(t)) is not None}
        mined = ((mined - set(course)) | set(front)) & cards
        kept = [t for t in tags if _mined_ord(t) is None]
        updated = kept + [f"{MINED_TAG_PREFIX}{o + 1}" for o in sorted(mined)]
        if updated != tags:
            self._conn.execute(
                "UPDATE notes SET tags = ?, mod = ?, usn = -1 WHERE id = ?", (f" {' '.join(updated)} ", ts, note_id)
            )

    def _insert_sentence_cards(self, note_id: int, did: int, missing: list[int], *, course: bool, ts: int) -> None:
        if not missing:
            return
        slots = len(missing)
        base = self._next_course_position(slots) if course else self._next_front_position(slots=slots)
        for i, ord_ in enumerate(missing):
            card_id = note_id + ord_
            while self._conn.execute("SELECT 1 FROM cards WHERE id = ?", (card_id,)).fetchone():
                card_id += 1
            self._conn.execute(
                "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, "
                "factor, reps, lapses, left, odue, odid, flags, data) "
                "VALUES (?, ?, ?, ?, ?, -1, 0, 0, ?, 0, 0, 0, 0, 0, 0, 0, 0, '')",
                (card_id, note_id, did, ord_, ts, base + i),
            )

    def create_sentence_note(
        self,
        deck_name: str,
        fields: list[str],
        ords: list[int],
        *,
        guid: str,
        tags: list[str],
        course: bool = False,
        front_ords: Collection[int] = (),
    ) -> int:
        """Insert a "TT Sentence" note (tunatale-h0q3.55) with one card per Anki ord in *ords*.

        *fields* are in the notetype's field order (``sentence_note_fields``);
        *ords* are card ords (cloze number - 1) in the order the cards should
        reach the deck: each takes the next new position, so a line's blanks can
        come before its whole-line card although the whole line is ord 0.

        *guid* is the caller's (from the line, never the text, so an edited line
        keeps its note). ``course``/``front_ords``: as for ``_add_sentence_cards``. Raises DuplicateNoteError if a note already has it,
        ValueError if the notetype or deck is missing. No col.scm change.
        """
        mid = self._sentence_mid()
        did = find_deck_id(self._conn, deck_name)
        if did is None:
            raise ValueError(f"Deck {deck_name!r} not found")
        existing = self._conn.execute("SELECT id FROM notes WHERE guid = ?", (guid,)).fetchone()
        if existing:
            raise DuplicateNoteError(existing[0])

        ts_ms = int(_time.time() * 1000)
        max_row = self._conn.execute("SELECT MAX(id) FROM notes").fetchone()
        note_id = max(ts_ms, (max_row[0] or 0) + 1)
        ts = int(_time.time())
        tags = _with_course_tag(tags, course)
        tags_str = f" {' '.join(tags)} " if tags else ""
        sfld, csum = self._sort_field(fields[0])
        self._conn.execute(
            "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
            "VALUES (?, ?, ?, ?, -1, ?, ?, ?, ?, 0, '')",
            (note_id, guid, mid, ts, tags_str, _FIELD_SEP.join(fields), sfld, csum),
        )
        self._add_sentence_cards(note_id, did, ords, course=course, ts=ts, front_ords=front_ords)
        self._bump_col(ts)
        self._conn.commit()
        return note_id

    def rewrite_sentence_note(
        self,
        note_id: int,
        fields: list[str],
        ords: list[int],
        *,
        deck_name: str | None = None,
        course: bool = False,
        front_ords: Collection[int] = (),
    ) -> bool:
        """Make *note_id* hold *fields* and exactly the cards *ords*. Returns whether the note exists.

        Every field is written together, ``sfld``/``csum`` with ``Text`` (keb0: never
        ``flds`` alone); the guid stays. A card for an ord the note lacks is added
        (a row joining the line); a card whose ord is not in *ords* is DELETED
        through a card grave, because its cloze has left ``Text`` and Anki would
        otherwise keep an empty card (a row deleted in TT). The note itself is
        never graved here. Data-only: rows ``usn = -1``, ``col.mod`` bumped, never
        ``col.usn`` (Layer 61).
        """
        row = self._conn.execute("SELECT mid FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row is None:
            return False
        if row[0] != self._sentence_mid():
            raise ValueError(f"note {note_id} is not a {SENTENCE_NOTETYPE!r} note")
        ts = int(_time.time())
        sfld, csum = self._sort_field(fields[0])
        self._conn.execute(
            "UPDATE notes SET flds = ?, sfld = ?, csum = ?, mod = ?, usn = -1 WHERE id = ?",
            (_FIELD_SEP.join(fields), sfld, csum, ts, note_id),
        )
        for card_id, ord_ in self._conn.execute("SELECT id, ord FROM cards WHERE nid = ?", (note_id,)).fetchall():
            if ord_ not in ords:
                self._conn.execute("INSERT OR REPLACE INTO graves (oid, type, usn) VALUES (?, 0, -1)", (card_id,))
                self._conn.execute("DELETE FROM cards WHERE id = ?", (card_id,))
        sibling = self._conn.execute("SELECT did FROM cards WHERE nid = ? LIMIT 1", (note_id,)).fetchone()
        if sibling is not None:
            did = sibling[0]
        elif deck_name is None or (did := find_deck_id(self._conn, deck_name)) is None:
            raise ValueError(f"note {note_id} has no card to take a deck from, and deck {deck_name!r} is not found")
        self._add_sentence_cards(note_id, did, ords, course=course, ts=ts, front_ords=front_ords)
        self._bump_col(ts)
        self._conn.commit()
        return True

    @staticmethod
    def _sort_field(text: str) -> tuple[str, int]:
        import hashlib

        sfld = _strip_markup(text)
        return sfld, int(hashlib.sha1(sfld.encode()).hexdigest()[:8], 16)

    def _production_ord(self, mid: int) -> int | None:
        """The ord of *mid*'s ``Production`` template, or None if it has none."""
        row = self._conn.execute(
            "SELECT ord FROM templates WHERE ntid = ? AND name = ?",
            (mid, PRODUCTION_TEMPLATE),
        ).fetchone()
        return row["ord"] if row is not None else None

    def production_capable(self, note_id: int) -> bool:
        """True if *note_id*'s notetype can carry a production card.

        The promotion phase's filter, and the reason it can run against a mixed
        collection: a single-template notetype (Anki's ``Basic``, used for the
        Slovene phonics notes) and ``Cloze`` can never carry a second card, so
        their notes must be skipped rather than minted into. TT's own
        ``card_type`` is not a usable substitute — those rows are stored as
        ``vocab``, and the answer lives in the collection anyway.
        """
        row = self._conn.execute("SELECT mid FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row is None:
            return False
        return self._production_ord(row["mid"]) is not None and IMAGE_FIELD in self._field_names_for_mid(row["mid"])

    def mint_production_card(self, note_id: int, image_tag: str, *, front: bool = False) -> MintedCard:
        """Write *image_tag* into the note's ``Image`` field and land its production card.

        The just-in-time half of the recognition-only migration: a word whose
        recognition card has graduated gets one production card, with the image
        that fronts it fetched at that moment. Both writes land in a **single
        transaction**, and that is the whole point — a note carrying a non-empty
        ``Image`` with no production card is a window Anki fills itself on the
        user's next Check Database, minting a card with an id TT never recorded
        and stranding the production direction (measured against the real binary;
        ``tests/test_parity_cardgen.py``).

        **Adopt-or-create.** If a card already exists at the production ord, its
        id is adopted rather than a second one inserted — which makes the mint
        idempotent *and* self-heals a note Anki already generated for. Anki never
        duplicates an existing ord, so an adopted card is the only card.

        The ord comes from the notetype's own ``Production`` template (both the
        migrated community notetypes and TT's own vocab notetypes name it that),
        never a hardcoded 1: a card at an ord with no template is an orphan that
        Check Database deletes.

        **front** (a word the learner asked for from the reader, tunatale-dvdm.4):
        the card goes to the FRONT of the new queue, not into the reserved band.
        If the note's recognition card is still new it comes too: both take one
        front base, at ``base + ord``, the shape ``create_note`` gives every
        TT-added note. A recognition card that is not new keeps its schedule
        (``due`` is a position only on a new card). Owner 2026-12-14, after the
        PR #582 review: in the band, a never-seen word's production card was
        served by Anki ahead of the deck while TT's Layer 65 gate held it.

        Raises ``ValueError`` — before writing anything — when *image_tag* is
        blank (Anki classifies an image-less production card as an *empty card*,
        so that word belongs on the cloze branch instead), when the note or its
        notetype's production capability is missing, or when the note has no
        existing card to inherit a deck from.
        """
        if not image_tag.strip():
            raise ValueError(f"refusing to mint an empty production card for note {note_id}: image_tag is empty")

        note = self._conn.execute("SELECT mid, flds FROM notes WHERE id = ?", (note_id,)).fetchone()
        if note is None:
            raise ValueError(f"Note {note_id} not found")
        mid = note["mid"]

        field_names = self._field_names_for_mid(mid)
        if IMAGE_FIELD not in field_names:
            raise ValueError(
                f"Notetype {mid} of note {note_id} has no {IMAGE_FIELD!r} field to front a production card"
            )

        prod_ord = self._production_ord(mid)
        if prod_ord is None:
            raise ValueError(
                f"Notetype {mid} of note {note_id} has no {PRODUCTION_TEMPLATE!r} template — "
                "run add_production_template first"
            )

        sibling = self._conn.execute("SELECT did FROM cards WHERE nid = ? ORDER BY ord LIMIT 1", (note_id,)).fetchone()
        if sibling is None:
            raise ValueError(f"Note {note_id} has no cards — nothing to take a deck from")

        # ── Everything above is a read. From here it is one transaction. ──
        ts = int(_time.time())
        changed = False

        parts = note["flds"].split(_FIELD_SEP)
        # A note that missed the migration's separator sweep carries too few
        # fields; pad rather than raise, which is what Anki's own dbcheck does.
        parts += [""] * (len(field_names) - len(parts))
        image_idx = field_names.index(IMAGE_FIELD)
        if parts[image_idx] != image_tag:
            parts[image_idx] = image_tag
            self._conn.execute(
                "UPDATE notes SET flds = ?, mod = ?, usn = -1 WHERE id = ?",
                (_FIELD_SEP.join(parts), ts, note_id),
            )
            changed = True

        existing = self._conn.execute(
            "SELECT id, due FROM cards WHERE nid = ? AND ord = ?", (note_id, prod_ord)
        ).fetchone()
        if existing is not None:
            minted = MintedCard(card_id=existing["id"], due=existing["due"], created=False)
        else:
            moved: tuple[int, int] | None = None
            if not front:
                next_due = self._next_production_position()
            else:
                rec = self._conn.execute(
                    "SELECT id, ord, type FROM cards WHERE nid = ? AND ord != ? ORDER BY ord LIMIT 1",
                    (note_id, prod_ord),
                ).fetchone()
                if rec is not None and rec["type"] == 0:
                    base = self._front_ahead_of_band(slots=max(prod_ord, rec["ord"]) + 1)
                    next_due = base + prod_ord
                    moved = (rec["id"], base + rec["ord"])
                    self._conn.execute(
                        "UPDATE cards SET due = ?, mod = ?, usn = -1 WHERE id = ?", (moved[1], ts, moved[0])
                    )
                else:
                    next_due = self._front_ahead_of_band()
            # Anki's id convention, same as create_note: nid + ord, bumped past
            # any collision with an unrelated note's card.
            card_id = note_id + prod_ord
            while self._conn.execute("SELECT 1 FROM cards WHERE id = ?", (card_id,)).fetchone():
                card_id += 1
            self._conn.execute(
                "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, "
                "factor, reps, lapses, left, odue, odid, flags, data) "
                "VALUES (?, ?, ?, ?, ?, -1, 0, 0, ?, 0, 0, 0, 0, 0, 0, 0, 0, '')",
                (card_id, note_id, sibling["did"], prod_ord, ts, next_due),
            )
            minted = MintedCard(
                card_id=card_id,
                due=next_due,
                created=True,
                recognition_card_id=moved[0] if moved else None,
                recognition_due=moved[1] if moved else None,
            )
            changed = True

        if changed:
            self._bump_col(ts)
        self._conn.commit()
        return minted

    def store_media_file(self, filename: str, data: bytes) -> None:
        """Write media file to collection.media dir and register in collection.media.db."""
        if self._media_dir is None:
            return
        (self._media_dir / filename).write_bytes(data)

        if self._media_db_path:
            media_db = self._media_db_path
        else:
            # Modern Anki (≥2.1.55) renamed the media DB to collection.media.db2
            media_db2 = self._media_dir.parent / "collection.media.db2"
            media_db = media_db2 if media_db2.exists() else (self._media_dir.parent / "collection.media.db")
        if not media_db.exists():
            return
        import hashlib

        csum = hashlib.sha1(data).hexdigest()
        mtime = int(_time.time())
        try:
            # closing(): a failed INSERT must not leave the handle open until GC
            # (tunatale-zcgs — close() used to run on the success line only).
            with closing(sqlite3.connect(str(media_db))) as mconn:
                mconn.execute(
                    "INSERT OR REPLACE INTO media (fname, csum, mtime, dirty) VALUES (?, ?, ?, 1)",
                    (filename, csum, mtime),
                )
                mconn.commit()
        except sqlite3.Error:
            pass  # non-fatal: Anki's Check Media will register the file on next open

    def get_cards_for_note(self, note_id: int) -> dict[int, int]:
        rows = self._conn.execute("SELECT ord, id FROM cards WHERE nid = ? ORDER BY ord", (note_id,)).fetchall()
        return {row[0]: row[1] for row in rows}

    # ── Protobuf field numbers in decks.common ──────────────────────────────
    _DECKS_COMMON_LAST_DAY_STUDIED = 3
    _DECKS_COMMON_NEW_TODAY = 4
    _DECKS_COMMON_REVIEW_TODAY = 5
    _DECKS_COMMON_SECONDS_TODAY = 7

    def bump_deck_new_today(self, deck_id: int, today_day_index: int) -> None:
        """Increment the "new studied today" counter for *deck_id*.

        Mirrors Anki's ``update_counters_after_answering_card``: reads/writes
        ``decks.common`` protobuf blob.

        review_today is recomputed alongside new_today on the recompute path
        (`set_deck_studied_today`, Layer 73); seconds_today still follows the
        same protobuf path and is dropped on rollover — extend if it ever drifts.
        """
        row = self._conn.execute("SELECT common FROM decks WHERE id = ?", (deck_id,)).fetchone()
        if row is None:
            return
        blob = bytes(row[0]) if row[0] else b""

        last_day = find_varint_field(blob, self._DECKS_COMMON_LAST_DAY_STUDIED) or 0
        current_new = find_varint_field(blob, self._DECKS_COMMON_NEW_TODAY) or 0
        if last_day < today_day_index:
            blob = pb_remove_field(blob, self._DECKS_COMMON_NEW_TODAY)
            blob = pb_remove_field(blob, self._DECKS_COMMON_REVIEW_TODAY)
            blob = pb_remove_field(blob, self._DECKS_COMMON_SECONDS_TODAY)
            blob = pb_replace_or_insert_varint(blob, self._DECKS_COMMON_LAST_DAY_STUDIED, today_day_index)
            current_new = 0
        blob = pb_replace_or_insert_varint(blob, self._DECKS_COMMON_NEW_TODAY, current_new + 1)
        now_ts = int(_time.time())
        self._conn.execute(
            "UPDATE decks SET common = ?, mtime_secs = ?, usn = -1 WHERE id = ?",
            (blob, now_ts, deck_id),
        )
        self._bump_col(now_ts)
        self._conn.commit()

    def list_decks_with_revlog_today(self, today_4am_ms: int) -> list[int]:
        """Return distinct deck IDs that have at least one revlog entry since *today_4am_ms*.

        Used by `AnkiSync._recompute_anki_studied_today_all_decks` to know which
        decks need their newToday/revToday counters rewritten.
        """
        try:
            rows = self._conn.execute(
                "SELECT DISTINCT c.did FROM revlog r JOIN cards c ON c.id = r.cid WHERE r.id >= ?",
                (today_4am_ms,),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [r[0] for r in rows]

    def count_first_grades_today_for_deck(self, deck_id: int, today_4am_ms: int) -> int:
        """Count distinct cards in *deck_id* whose first-ever revlog id >= *today_4am_ms*.

        Mirrors Anki's "newToday" semantic: a card transitions NEW→non-NEW on
        its first revlog entry, and that's the moment newToday increments.
        Subsequent grades of the same card do not bump it.

        A first entry that is manual (``type = 4``: a reset, a hand reschedule)
        is not an answer and does not count. ``first_type`` is the type of the
        ``MIN(id)`` row: SQLite takes a bare column from the row that supplied the
        aggregate's minimum.
        """
        try:
            row = self._conn.execute(
                """
                SELECT COUNT(*) FROM (
                    SELECT r.cid, MIN(r.id), r.type AS first_type
                    FROM revlog r JOIN cards c ON c.id = r.cid AND c.did = ?
                    GROUP BY r.cid HAVING MIN(r.id) >= ?
                ) WHERE first_type != 4
                """,
                (deck_id, today_4am_ms),
            ).fetchone()
        except sqlite3.OperationalError:
            return 0
        return row[0] if row else 0

    def count_reviews_today_for_deck(self, deck_id: int, today_4am_ms: int) -> int:
        """Count review answers in *deck_id* since *today_4am_ms*, mirroring Anki's
        per-deck ``review_today`` studied counter.

        Anki increments ``review_today`` from the card's **pre-answer queue**, not
        the revlog type: ``CardQueue::Review | CardQueue::DayLearn => review_delta += 1``
        (``rslib/src/scheduler/answering/mod.rs`` ``update_deck_stats_from_answer``,
        verified against the user's Anki **25.09**). ``DayLearn`` is the *interday*
        (re)learning queue — interday learning and interday relearning both count;
        *intraday* learning/relearning (``CardQueue::Learn``) does not.

        A revlog-only reconstruction reads the pre-answer queue off the card's
        previous answer (Layer 108, tunatale-01y8). A review row (type 1) is always
        answered from the Review queue and always charged, even with ``lastIvl`` 0
        (Set Due Date "0" on a new card under FSRS; PR #567 review F2). A (re)learning row (type 0
        or 2) was in DayLearn exactly when the previous row's ``ivl`` is positive:
        ``apply_learning_state`` queues DayLearn when the step went through
        ``maybe_as_days`` as ``InDays``, the same decision that writes the row's
        ``ivl`` in days. The row's own ``lastIvl`` is not that decision: it is
        ``maybe_as_days`` at the *current* answer's time, so an intraday step answered
        once it reached the cutoff reads 1 (Anki does not charge it) and a DayLearn
        step answered the next day reads negative seconds (Anki charges it). With
        no previous row (history cut short) the row's ``lastIvl`` decides. A
        (re)learning row with ``lastIvl = 0`` was answered from New and is never
        charged: after TT's Cards-page reset no Forget row reaches Anki, so the
        pre-reset review is still the previous row (PR #567 review F1).
        A preview answer (type 3, factor 0, Anki's own
        ``RevlogEntry::is_cramming()``, rslib/src/revlog/mod.rs) is never the
        previous row: emptying the no-reschedule filtered deck puts the card
        back in the home queue it had before (PR #567 review F3, measured on
        the binary).
        ``type IN (0, 1, 2)`` excludes manual rows (4), which are no answers, and
        filtered-deck rows (3), which Anki charges to the filtered deck and its
        ancestors rather than to the home deck this counts for (a filtered deck
        nested under it is a known gap, PR #568 review (c)).
        Three filtered-deck gaps are dormant, since the live collection had no
        filtered deck on 2026-12-13 (tunatale-kjv0): Grade Now on a suspended or
        buried card (Anki charges nothing; both twins count 1); a type-3 answer in a
        filtered deck nested under the home deck (Anki charges home; both twins one
        short); any answer in a top-level rescheduling filtered deck (Anki charges
        the filtered deck; both twins one over). A type-3 row with a real factor on
        a home-deck card is TT's own review-ahead grade
        (``api/srs.py::_review_ahead_kind``), deliberately uncharged: Anki never
        logs type 3 from a normal deck, because ``current.rs::current_card_state``
        clamps a review card's due to today there.
        Counts **rows** (per-answer), matching
        Anki's per-button increment, not distinct cards. TT's own mirror is
        ``db_counts.count_reviews_completed_today``; keep the two in step.
        """
        try:
            row = self._conn.execute(
                """
                SELECT COUNT(*) FROM revlog r
                JOIN cards c ON c.id = r.cid AND c.did = ?
                WHERE r.id >= ? AND r.type IN (0, 1, 2)
                  AND CASE
                    WHEN r.type = 1 THEN 1
                    WHEN r.lastIvl = 0 THEN 0
                    ELSE COALESCE(
                      (SELECT p.ivl > 0 FROM revlog p
                       WHERE p.cid = r.cid AND p.id < r.id
                         AND NOT (p.type = 3 AND p.factor = 0)
                       ORDER BY p.id DESC LIMIT 1),
                      r.lastIvl >= 1)
                  END
                """,
                (deck_id, today_4am_ms),
            ).fetchone()
        except sqlite3.OperationalError:
            return 0
        return row[0] if row else 0

    def set_deck_studied_today(self, deck_id: int, today_day_index: int, new_today: int, review_today: int) -> None:
        """Set ``deck.common`` ``new_today`` **and** ``review_today`` to explicit
        values (recompute path).

        Unlike `bump_deck_new_today`, this writes known counts rather than
        incrementing. Used by `_recompute_anki_studied_today_all_decks` to align
        both deck counters with revlog reality on every sync, eliminating
        per-push counting drift.

        Layer 73: the old `set_deck_new_today` rewrote only ``new_today`` and, on
        the rollover branch (``last_day_studied`` older than today), *removed*
        ``review_today`` without recomputing it — writing ``review_today=0`` with
        ``usn=-1``. That pushed to AnkiWeb and reset the reviews-done counter on
        other devices (AnkiDroid's "reviews due" jumping back up after a TT sync).
        Both branches now write the recomputed ``review_today``. (``seconds_today``
        is still dropped on rollover — it drives only the time-studied stat, no due
        badge, and revlog-reconstructing it is out of scope.)
        """
        row = self._conn.execute("SELECT common FROM decks WHERE id = ?", (deck_id,)).fetchone()
        if row is None:
            return
        blob = bytes(row[0]) if row[0] else b""

        last_day = find_varint_field(blob, self._DECKS_COMMON_LAST_DAY_STUDIED) or 0
        if last_day < today_day_index:
            blob = pb_remove_field(blob, self._DECKS_COMMON_NEW_TODAY)
            blob = pb_remove_field(blob, self._DECKS_COMMON_REVIEW_TODAY)
            blob = pb_remove_field(blob, self._DECKS_COMMON_SECONDS_TODAY)
            blob = pb_replace_or_insert_varint(blob, self._DECKS_COMMON_LAST_DAY_STUDIED, today_day_index)
        blob = pb_replace_or_insert_varint(blob, self._DECKS_COMMON_NEW_TODAY, new_today)
        blob = pb_replace_or_insert_varint(blob, self._DECKS_COMMON_REVIEW_TODAY, review_today)
        now_ts = int(_time.time())
        self._conn.execute(
            "UPDATE decks SET common = ?, mtime_secs = ?, usn = -1 WHERE id = ?",
            (blob, now_ts, deck_id),
        )
        self._bump_col(now_ts)
        self._conn.commit()
