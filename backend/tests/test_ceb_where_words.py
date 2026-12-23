"""hain, diin and asa: three "where" words split by time, not one meaning (tunatale-fau0.8).

Wolff, Beginning Cebuano 2 A 2: hain asks where something is, diin where it was or
happened, asa where it is going or will be. Each card names the other two with their
time on its Also line, and says that asa is heard for all three today (Tanangkingsing
2009 p. 185).
"""

from __future__ import annotations

import pytest

from app.cards.spatial_picture import spatial_gloss, spatial_note, spatial_picture
from app.cards.vocab_notetype import ALSO_FIELD
from app.languages import dictionary_note_fields
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.apply_same_answer import load_plan
from app.srs.database import SRSDatabase

GLOSSES = {
    "hain": "where is (now)",
    "diin": "where (past); the place where",
    "asa": "where to; where (future)",
}
NOTES = {
    "hain": "past: dìín, going to: ása (today ása is often heard for all three)",
    "diin": "now: hâin, going to: ása (today ása is often heard for all three)",
    "asa": "now: hâin, past: dìín (today ása is often heard for all three)",
}


def _add(db: SRSDatabase, word: str) -> int:
    unit = SyntacticUnit(text=word, translation=GLOSSES[word], word_count=1, difficulty=1, source="user", lemma=word)
    db.add_collocation(unit, language_code="ceb")
    return db.get_vocab_ids_by_text("ceb", word)[0][0]


@pytest.mark.parametrize("word", GLOSSES)
def test_the_card_says_its_time(word):
    assert spatial_gloss(word, "ceb") == GLOSSES[word]


@pytest.mark.parametrize("word", GLOSSES)
def test_the_also_line_names_the_other_two(word):
    fields = dictionary_note_fields("ceb", word, GLOSSES[word])
    assert fields[ALSO_FIELD] == NOTES[word]
    # The marks are Wolff's, the ones the other cards show under their own word.
    for other in set(GLOSSES) - {word}:
        assert dictionary_note_fields("ceb", other, GLOSSES[other])["Spelling"] in fields[ALSO_FIELD]


def test_the_note_is_the_question_words_alone():
    """asa is also Wolff's 'hope': that card gets no line about "where"."""
    assert spatial_note("asa", "ceb", "hope") is None
    assert ALSO_FIELD not in dictionary_note_fields("ceb", "asa", "hope")
    assert spatial_note("balay", "ceb", "house") is None
    assert spatial_note("hus", "no", "house") is None


def test_the_three_production_fronts_differ():
    pictures = {spatial_picture(w, "ceb", g).filename for w, g in GLOSSES.items()}
    assert len(pictures) == 3


@pytest.mark.parametrize("order", [("asa", "diin", "hain"), ("hain", "diin", "asa")])
def test_all_three_mint_with_both_cards_live(order):
    db = SRSDatabase(":memory:")
    for word in order:
        _add(db, word)
    for word in order:
        item = db.get_collocation_by_id(db.get_vocab_ids_by_text("ceb", word)[0][0])[1]
        assert item.directions[Direction.PRODUCTION].state == SRSState.NEW
        assert "also: " not in "".join(f.html for f in item.syntactic_unit.extras if f.label == ALSO_FIELD)


def test_the_apply_plan_no_longer_pairs_them():
    words = {w for row in load_plan("ceb") for w in (row.kept, *row.others)}
    assert words.isdisjoint(GLOSSES)
