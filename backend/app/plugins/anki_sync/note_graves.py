"""Delete an Anki note through ``graves``, and the one ``col.mod`` bump after a batch.

A leaf module: ``tt-live``'s delete, ``merge_pair_cards`` and the cloze
migrations all write graves this way. Before tunatale-ux66.1 they imported it
from the ``migrate_number_clozes`` one-shot. Recipe: ``.claude/rules/anki-sync.md``
§ Deletes.
"""

from __future__ import annotations

import sqlite3
import time as _time

_GRAVE_KIND_CARD = 0
_GRAVE_KIND_NOTE = 1


def grave_cloze_note(anki_conn: sqlite3.Connection, note_id: int) -> int:
    """Delete one Cloze note through ``graves``. Returns the number of cards removed.

    Mirrors Anki's own ``remove_notes_inner``: one ``type=0`` grave per card plus
    one ``type=1`` grave for the note, every grave ``usn=-1``.

    A note that is not there is a no-op returning 0 — two of the eight point at
    Anki notes that do not exist and carry no grave, so there is nothing to
    delete and nothing to record.

    ⚠️ The caller bumps ``col.mod`` once after the batch. This does NOT touch
    ``col.usn`` (the sync anchor — Layer 61) and does NOT touch ``col.scm``:
    a delete is data-only and must not force a full upload.
    """
    card_ids = [r[0] for r in anki_conn.execute("SELECT id FROM cards WHERE nid = ?", (note_id,))]
    if not card_ids and anki_conn.execute("SELECT 1 FROM notes WHERE id = ?", (note_id,)).fetchone() is None:
        return 0
    for cid in card_ids:
        anki_conn.execute("INSERT OR REPLACE INTO graves (oid, type, usn) VALUES (?, ?, -1)", (cid, _GRAVE_KIND_CARD))
        anki_conn.execute("DELETE FROM cards WHERE id = ?", (cid,))
    anki_conn.execute("INSERT OR REPLACE INTO graves (oid, type, usn) VALUES (?, ?, -1)", (note_id, _GRAVE_KIND_NOTE))
    anki_conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
    return len(card_ids)


def bump_col_mod(anki_conn: sqlite3.Connection) -> None:
    """One ``col.mod`` bump after the batch. Never ``col.usn``, never ``col.scm``."""
    anki_conn.execute("UPDATE col SET mod = ?", (int(_time.time() * 1000),))
