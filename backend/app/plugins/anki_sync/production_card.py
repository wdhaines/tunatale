"""The production card's names, and the recognition-only measure sync reads.

A leaf module: the sync reader and writer and ``import_seed`` need these names,
and before tunatale-ux66.1 they imported them from the ``add_production_template``
CLI (a schema migration). That migration now imports them from here too.
"""

from __future__ import annotations

import sqlite3
from typing import NamedTuple

from app.plugins.anki_sync.sqlite_reader import find_deck_id
from app.srs.anki_mirror.protobuf_wire import find_varint_field

#: Field this migration adds to front the production card with. Matches the
#: field name TT's own vocab notetypes use, so the media pipeline writes to the
#: same place regardless of which notetype a card ended up on.
IMAGE_FIELD = "Image"

#: Template name that marks a notetype as already migrated.
PRODUCTION_TEMPLATE = "Production"


def find_recognition_only_notetypes(conn: sqlite3.Connection, deck_name: str) -> list[tuple[int, str, int]]:
    """Return ``(ntid, name, note_count)`` for single-template notetypes in *deck_name*.

    This is the root-cause signal behind the whole recognition-only problem: a
    notetype with one template can only ever yield recognition cards, so every
    note on it is missing a production direction *structurally* rather than by
    accident. Reported, never acted on automatically — a ``col.scm`` bump
    against the user's collection is an explicit choice.

    Anki's built-in ``Cloze`` notetype also has a single template but generates
    one card per cloze deletion; it is **not** filtered out here — callers that
    care use ``recognition_only_share``, which drops cloze-kind notetypes by
    reading their config. Returns ``[]`` when the deck does not exist.
    """
    deck_id = find_deck_id(conn, deck_name)
    if deck_id is None:
        return []

    rows = conn.execute(
        "SELECT nt.id, nt.name, COUNT(DISTINCT n.id) AS notes "
        "FROM notetypes nt "
        "JOIN notes n ON n.mid = nt.id "
        "JOIN cards c ON c.nid = n.id "
        "WHERE c.did = ? "
        "  AND (SELECT COUNT(*) FROM templates t WHERE t.ntid = nt.id) = 1 "
        "GROUP BY nt.id, nt.name "
        "ORDER BY notes DESC, nt.id ASC",
        (deck_id,),
    ).fetchall()
    return [(r[0], r[1], r[2]) for r in rows]


class RecognitionOnlyShare(NamedTuple):
    """How much of a deck sits on notetypes that can only ever make one card."""

    notes: int
    total: int
    by_notetype: list[tuple[str, int]]

    @property
    def fraction(self) -> float:
        """*notes* over *total*, or 0.0 for an empty/unknown deck."""
        return self.notes / self.total if self.total else 0.0


#: Field 1 of Anki's ``NotetypeConfig`` protobuf: 0 = normal, 1 = cloze. A normal
#: notetype omits it entirely (protobuf drops zero-valued scalars), so "absent"
#: reads as normal. Verified against the real collection, where ``Cloze`` **and**
#: ``Image Occlusion`` both report 1 — which is why this reads the config rather
#: than matching the name ``Cloze``.
_NOTETYPE_CONFIG_KIND = 1
_NOTETYPE_KIND_CLOZE = 1


def recognition_only_share(conn: sqlite3.Connection, deck_name: str) -> RecognitionOnlyShare:
    """What fraction of *deck_name*'s notes can only ever yield a recognition card.

    Counts notes on single-template notetypes, **excluding cloze-kind ones**: a
    cloze notetype has one template but generates a card per deletion, so it is
    not recognition-only. Everything else with one template structurally is.

    This is the root-cause measure behind the whole recognition-only problem,
    and it is deliberately not "collocations lacking a production direction" —
    that symptom fires 77 legitimate false positives on Slovene.
    """
    deck_id = find_deck_id(conn, deck_name)
    if deck_id is None:
        return RecognitionOnlyShare(0, 0, [])

    total = conn.execute(
        "SELECT COUNT(DISTINCT n.id) FROM notes n JOIN cards c ON c.nid = n.id WHERE c.did = ?",
        (deck_id,),
    ).fetchone()[0]

    by_notetype: list[tuple[str, int]] = []
    notes = 0
    for ntid, name, count in find_recognition_only_notetypes(conn, deck_name):
        row = conn.execute("SELECT config FROM notetypes WHERE id = ?", (ntid,)).fetchone()
        config = bytes(row[0]) if row is not None and row[0] else b""
        if find_varint_field(config, _NOTETYPE_CONFIG_KIND) == _NOTETYPE_KIND_CLOZE:
            continue
        by_notetype.append((name, count))
        notes += count
    return RecognitionOnlyShare(notes, total, by_notetype)
