"""Which UI labels show the target language (tunatale-xqqz.4).

Design: .beads-tasks/briefs/design-xqqz4-switch-rule-2026-12.md. A label switches
when every word that gates it has an Understand card at or past the rail's weeks
band, or one that got there before and has not been reset since (the latch,
``db_ui_latch``). Its gates come from the catalog's own citations:

- a cited word gates on its lemma's word card, unless the catalog marks it
  ``"gates": false`` (a function word, or a word read only as part of a phrase);
- a word with a ``disambig_key`` gates on that sense card only (*basa* 'read',
  never the deck's *basa* 'wet'); a word with none gates on its plain card, and,
  in a deck that keys plain words by part of speech (Norwegian ``nå|adverb``),
  on any of its part-of-speech cards (tunatale-xqqz.9);
- a word whose changed form has a card of its own (``"form_card": "nahibal-an"``) gates on
  that card and not on its root's: knowing *hibalo* did not teach the form (tunatale-pep4,
  owner 12-19; forms with no card keep the root's gate, owner 12-22). The form's card is
  keyed by its own spelling (``ui_cards``), so neither card answers for the other;
- each of the entry's ``phrase_cards`` gates too (*sa dili pa* 'before').

A label nothing gates never switches, unless every word in it is a name or a loan
(``switches_at_once``: no card to wait on, so it switches at once). Interpolated labels switch key by key, so
*Sabot: Weeks* can occur while *Mga semana* waits: that is expected.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from app.srs.database import SRSDatabase


class CardKey(NamedTuple):
    """The card a gate names: a casefolded lemma (or phrase) and the sense's disambig_key."""

    lemma: str
    disambig: str = ""


def label_gates(entry: dict) -> list[CardKey]:
    """The cards one catalog entry waits on, in citation order, then its phrase cards."""
    gates: list[CardKey] = []
    for word in entry["words"]:
        if word.get("gates", True) is False:
            continue
        form = word.get("form_card")
        key = CardKey(form) if form else CardKey(word["lemma"].casefold(), word.get("disambig_key", ""))
        if key not in gates:
            gates.append(key)
    gates.extend(CardKey(phrase.casefold()) for phrase in entry.get("phrase_cards", []))
    return gates


def switches_at_once(entry: dict) -> bool:
    """A label of names and app loans (with any function words) waits on no card: it shows from day one.

    Owner 12-07 (tunatale-xqqz.10 pass 8): a name or a loan never blocks a label. A label of function
    words alone still never switches, since it carries no word of its own.
    """
    return not label_gates(entry) and any(w.get("source") in {"name", "loan"} for w in entry["words"])


def switched_keys(db: SRSDatabase, catalog: dict, *, pos_keyed: bool = False) -> set[str]:
    """The catalog keys whose every gate is met; updates the latch as it reads.

    *pos_keyed*: the language's deck keys plain words by part of speech
    (``get_disambig_pos_keyed``), so a gate with no sense takes such a card too.
    """
    gates = {key: label_gates(entry) for key, entry in catalog["messages"].items()}
    cards = db.ui_word_cards({gate for key_gates in gates.values() for gate in key_gates}, pos_keyed=pos_keyed)
    counted = db.ui_counted_cards(card_id for ids in cards.values() for card_id in ids)
    met = {gate for gate, ids in cards.items() if any(i in counted for i in ids)}
    return {
        key
        for key, key_gates in gates.items()
        if (key_gates and all(g in met for g in key_gates)) or switches_at_once(catalog["messages"][key])
    }
