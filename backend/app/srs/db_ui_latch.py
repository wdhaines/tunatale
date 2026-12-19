"""The UI switch line's memory: which words' Understand cards have reached it (tunatale-xqqz.4).

``ui_word_latch`` holds one row per word card whose recognition side reached the
rail's weeks band. ``ui_switch.switched_keys`` is its only writer. TT-only: never
synced, never read from the collection.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.cards.field_map import upos_for_disambig
from app.models.srs_item import SRSState
from app.srs.db_base import _DIR_COLUMNS, direction_state_from_row
from app.srs.mastery import direction_band
from app.srs.ui_cards import UI_SOURCE

if TYPE_CHECKING:
    from collections.abc import Iterable

# The rail's bands at or past the switch line (design-xqqz4 § 1): stability >= 7 days.
# KNOWN reads "solid". A suspended card reads "suspended" and so counts only if latched.
SWITCH_BANDS = frozenset({"weeks", "months", "solid"})


class DbUiLatchMixin:
    """ui_word_latch accessors. Mixed into SRSDatabase."""

    def ui_word_cards(
        self, keys: Iterable[tuple[str, str]], *, pos_keyed: bool = False
    ) -> dict[tuple[str, str], list[int]]:
        """The vocab cards each ``(lemma, disambig_key)`` names, by id.

        A card is found by its lemma, or by its casefolded text when it has none (a
        phrase card such as *Way sapayan*). The disambig_key must match exactly, so a
        plain word never takes a sense card's place, nor a sense card a plain word's.
        With *pos_keyed* (a deck that keys plain words by part of speech, as the
        Norwegian deck's ``nå|adverb``), a gate with no sense also takes a card whose
        key is a part-of-speech label; a sense gate stays exact (tunatale-xqqz.9).
        Clozes are not word cards: they have no Understand side.

        One read of the cards for all the keys: this runs after every grade, and a scan
        per key cost 0.5 s on the live Norwegian deck (tunatale-xnv9.6).
        """
        found: dict[tuple[str, str], list[int]] = {(lemma, disambig): [] for lemma, disambig in keys}
        wanted = {lemma for lemma, _ in found}
        by_name: dict[str, list[tuple[int, str]]] = {}
        with self._get_conn() as conn:
            for card_id, name, disambig in conn.execute(
                "SELECT id, lower(COALESCE(NULLIF(lemma, ''), text)), COALESCE(disambig_key, '') "
                "FROM collocations WHERE card_type = 'vocab' ORDER BY id"
            ):
                if name in wanted:
                    by_name.setdefault(name, []).append((int(card_id), disambig))
        for (lemma, disambig), ids in found.items():
            ids.extend(
                card_id
                for card_id, d in by_name.get(lemma, [])
                if d == disambig or (pos_keyed and not disambig and upos_for_disambig(d) is not None)
            )
        return found

    def ui_counted_cards(self, card_ids: Iterable[int]) -> set[int]:
        """Of *card_ids*, the ones whose labels may switch; updates the latch.

        1. live: the recognition side's rail band is weeks, months or solid.
        2. latch every live card that is not KNOWN (KNOWN is live but never latched,
           so undoing Known on a card that never got there turns it back).
        3. unlatch every card whose recognition side is NEW again (a reset in TT, or
           a Forget pulled from Anki), and every latch whose card is gone.
        4. a card counts when it is live or latched.
        Reads and writes no ``collocation_directions`` row.
        """
        ids = sorted(set(card_ids))
        with self._get_conn() as conn:
            conn.execute(
                "DELETE FROM ui_word_latch WHERE collocation_id NOT IN (SELECT id FROM collocations) "
                "OR collocation_id IN (SELECT collocation_id FROM collocation_directions "
                "WHERE direction = 'recognition' AND state = 'new')"
            )
            live: set[int] = set()
            to_latch: list[int] = []
            if ids:
                placeholders = ",".join("?" * len(ids))
                rows = conn.execute(
                    f"SELECT collocation_id, direction, {', '.join(_DIR_COLUMNS)} FROM collocation_directions "
                    f"WHERE direction = 'recognition' AND collocation_id IN ({placeholders})",
                    ids,
                ).fetchall()
                for row in rows:
                    state = direction_state_from_row(row)
                    if direction_band(state) in SWITCH_BANDS:
                        live.add(int(row["collocation_id"]))
                        if state.state != SRSState.KNOWN:
                            to_latch.append(int(row["collocation_id"]))
            conn.executemany(
                "INSERT OR IGNORE INTO ui_word_latch (collocation_id, reached_at) VALUES (?, datetime('now'))",
                [(i,) for i in to_latch],
            )
            latched = {int(r[0]) for r in conn.execute("SELECT collocation_id FROM ui_word_latch").fetchall()}
            self._commit(conn)
        return {i for i in ids if i in live or i in latched}

    # ── ui_card_release: the daily step that brings in the labels' cards ──────

    def ui_cards_released(self) -> dict[str, tuple[str, str]]:
        """``card_key -> (released_on, action)`` for every list entry the release phase has handled."""
        with self._get_conn() as conn:
            rows = conn.execute("SELECT card_key, released_on, action FROM ui_card_release").fetchall()
        return {r["card_key"]: (r["released_on"], r["action"]) for r in rows}

    def record_ui_release(
        self, card_key: str, released_on: str, action: str, *, moved_id: int | None = None, leaves: str = ""
    ) -> None:
        """Record one handled entry; a move whose card came from the list *leaves* takes it out of that list.

        Its source becomes ``ui-label``, so the list's ``--position`` (which owns only
        its own cards, base_list module doc) no longer sends it back to its slot. A
        card from anywhere else keeps its source.
        """
        with self._get_conn() as conn:
            conn.execute(
                "INSERT INTO ui_card_release (card_key, released_on, action) VALUES (?, ?, ?)",
                (card_key, released_on, action),
            )
            if moved_id is not None:
                conn.execute(
                    "UPDATE collocations SET source = ? WHERE id = ? AND source = ?", (UI_SOURCE, moved_id, leaves)
                )
            self._commit(conn)

    def mirror_anki_due(self, anki_card_id: int, due: int) -> None:
        """Point TT's ``anki_due`` mirror at a position just written to the collection (as ``mirror_positions_to_tt``)."""
        with self._get_conn() as conn:
            conn.execute("UPDATE collocation_directions SET anki_due = ? WHERE anki_card_id = ?", (due, anki_card_id))
            self._commit(conn)
