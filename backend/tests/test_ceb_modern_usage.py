"""Where today's Cebuano differs from Wolff's, the card says so on its back (tunatale-h0q3.112).

The rows and their wording were decided from sources in tunatale-h0q3.111 (off-repo). Wolff's answer
stays the right one in his drills, so a note never reaches a front, in either app.
"""

from __future__ import annotations

import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from app.cards.dictionary_extras import dictionary_extras
from app.cards.vocab_notetype import ALSO_FIELD, CEBUANO_VOCAB
from app.languages import dictionary_note_fields
from app.main import app
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.sync import AnkiSync, OfflineReader, OfflineWriter
from app.plugins.languages.ceb.modern_usage import _notes, modern_usage_note
from app.srs.database import SRSDatabase
from tests.anki_oracle.synthetic_collection import SyntheticCollection


def _pair(short: str, sa: str) -> str:
    return f"Mostly written today. In talk: {short} or {sa}"


# (word, its card's English) -> (the note, the English of a card for another sense of the word)
ROWS = {
    ("ikuha", "get (something) for (someone)"): (
        'Today: kuhai ko … ("get me …"). i- now marks the thing, not the person',
        "be taken",
    ),
    ("naa", "be there (near you); there is"): (
        'Today also "there was", and with any place: naa siya didto',
        "be menstruating",
    ),
    ("kini", "this (near you and me)"): ("Today also for what is near me only (Wolff's kiri)", "he, she"),
    ("diri", "here (near me, not you)"): (
        "In talk diri and dinhi mean the same, and diri is the usual one. "
        'First in the sentence it can also mean now, not only "was here"',
        "or else",
    ),
    ("dinhi", "here (near you and me)"): (
        'Same place as diri today, more in writing. First in the sentence it can also mean now, not only "was here"',
        "in former times",
    ),
    ("diha", "there (near you)"): (
        'First in the sentence it can also mean now, not only "was there"',
        "how are you",
    ),
    ("didto", "over there"): ('First in the sentence it can also mean now, not only "was there"', "at that time"),
    ("kanako", "to me, for me; me"): (_pair("nako", "sa ako"), "own"),
    ("kanimo", "to you, for you (one person); you"): (_pair("nimo", "sa imo"), "own"),
    ("kaniya", "to him / her, for him / her; him, her"): (_pair("niya", "sa iya"), "own"),
    ("kanato", "to us, for us (including you); us"): (_pair("nato", "sa ato"), "own"),
    ("kanamo", "to us, for us (not including you); us"): (_pair("namo", "sa amo"), "own"),
    ("kaninyo", "to you, for you (plural); you"): (_pair("ninyo", "sa inyo"), "own"),
    ("kanila", "to them, for them; them"): (_pair("nila", "sa ila"), "own"),
    ("ako", "my, mine; by me"): ("Today also akoa", "I"),
    ("imo", "your, yours (one person); by you"): ("Today also imoha", "do it all by oneself"),
    ("iya", "his / her, his / hers; by him or her"): ("Today also iyaha", "older woman"),
    ("gusto", "want; like"): (
        "Also heard: ganahan. In quick talk the -ng after it is often dropped",
        "zest",
    ),
    ("kinahanglan", "need"): ("In quick talk the -ng after it is often dropped", "poverty"),
    ("pwede", "can"): ("Same as Wolff's mahimo, and pwede is the usual one in talk", "it is very possible"),
    ("aduna", "there is, have"): ("In talk usually naa", "rich"),
    ("kanus-a", "when"): ('Works for every "when". Wolff\'s anus-a is rare today', "never"),
    ("kawhaan", "twenty"): ("Today people say baynte", "two"),
    ("katloan", "thirty"): ("Today people say traynta", "three"),
    ("kap-atan", "forty"): ("Today people say kwarenta", "four"),
    ("kalim-an", "fifty"): ("Today people say singkwenta", "five"),
}


@pytest.mark.parametrize(("card", "expected"), ROWS.items(), ids=lambda v: v[0] if v in ROWS else "")
def test_the_note_is_on_its_sense_and_on_no_other(card, expected):
    word, english = card
    note, other_sense = expected
    line = dictionary_note_fields("ceb", word, english)[ALSO_FIELD]
    assert line.split("; ")[-1] == note
    assert note not in dictionary_note_fields("ceb", word, other_sense).get(ALSO_FIELD, "")


def test_the_table_holds_these_rows_and_no_more():
    assert set(_notes()) == {word for word, _ in ROWS}
    # "; " is the line's own separator, and "also: " marks a pairing TT wrote.
    assert not [n for n, _ in _notes().values() if "; " in n or n.startswith("also: ")]


def test_the_note_joins_the_line_the_card_has():
    assert dictionary_note_fields("ceb", "kini", "this (near you and me)")[ALSO_FIELD] == (
        "short form: ni; Today also for what is near me only (Wolff's kiri)"
    )
    assert dictionary_note_fields("ceb", "aduna", "there is, have")[ALSO_FIELD] == (
        "short form: dúna; in the app: Adunay sayop (Something went wrong); In talk usually naa"
    )


def test_a_word_with_no_row_and_another_words_card_say_nothing():
    assert modern_usage_note("balay", "house") is None
    assert "Today also ako" not in dictionary_note_fields("ceb", "ako", "I")[ALSO_FIELD]
    # The where-words carry their own note (tunatale-fau0.8), written once.
    assert not {"asa", "diin", "hain"} & set(_notes())


CARDS = [*ROWS, ("ako", "I")]


@pytest.mark.asyncio
async def test_tts_front_never_shows_a_note(api_app_state):
    """Every noted card at once, with the other ``ako``: a line stays on a front only where two fronts are the same."""
    for word, english in CARDS:
        unit = SyntacticUnit(
            text=word,
            translation=english,
            word_count=1,
            difficulty=1,
            source="test",
            disambig_key="possessive" if english.startswith("my") else "",
            extras=dictionary_extras("ceb", word, english),
        )
        api_app_state.add_collocation(unit, language_code="ceb")
    assert api_app_state.get_same_front_ids("ceb") == set()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        queue = (await client.get("/api/srs/review-queue?session_start=1")).json()["queue"]
    tiers = {(c["text"], e["tier"]) for c in queue for e in c["extras"] if e["label"] == ALSO_FIELD}
    assert tiers and {tier for _, tier in tiers} == {"answer"}


def test_ankis_front_never_shows_a_note(tmp_path):
    """Anki's front shows only a line the sync marked; it marks none of these."""
    coll = SyntheticCollection(tmp_path / "collection.anki2")
    coll.set_deck("Deck", 1)
    coll.add_notetype(1, CEBUANO_VOCAB.name, CEBUANO_VOCAB.field_names, template_count=2)
    for nid, (word, english) in enumerate(CARDS, start=100):
        values = {"Cebuano": word, "English": english, **dictionary_note_fields("ceb", word, english)}
        coll.add_note(nid, f"g{nid}", [values.get(name, "") for name in CEBUANO_VOCAB.field_names], 1)
        coll.add_card(nid, nid, ord=0)
    coll.save()
    conn = sqlite3.connect(str(coll.path))
    conn.row_factory = sqlite3.Row
    sync = AnkiSync(
        db=SRSDatabase(":memory:"),
        _reader=OfflineReader(conn, "Deck", language_code="ceb"),
        _writer=OfflineWriter(conn),
        _anki_col_crt=0,
        language_code="ceb",
    )
    assert sync.mark_same_fronts() == 0
    conn.close()
