"""The Cards page search puts the card you typed first (tunatale-5j33).

The owner, 2026-12-15, on the Norwegian deck: searching 'ta' listed
statsbudsjett and statsminister above the ta card, because a search ordered
by the sort column alone. Now a search ranks first by how the card matches:
0 the card is the word, 1 its lemma is, 2 its text starts with it, 3 a
later word of it does, 4 its text holds it, 5 only its English does. The
chosen sort orders cards within a rank.
"""

from __future__ import annotations

import pytest

from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase

CARDS = [
    ("statsbudsjett", "state budget", None),
    ("statsminister", "prime minister", None),
    ("anta", "assume", None),
    ("sett deg", "take a seat", None),
    ("på taket", "on the roof", None),
    ("tak", "roof", None),
    ("tar", "takes", "ta"),
    ("ta", "take", "ta"),
    ("hus", "house", None),
]


@pytest.fixture
def db():
    db = SRSDatabase(":memory:")
    for text, english, lemma in CARDS:
        db.add_collocation(
            SyntacticUnit(
                text=text, translation=english, word_count=len(text.split()), difficulty=1, source="corpus", lemma=lemma
            ),
            language_code="no",
        )
    return db


def _texts(rows) -> list[str]:
    return [item.syntactic_unit.text for _, item, _ in rows]


def test_the_card_you_typed_comes_first_then_by_how_it_matches(db):
    rows, total = db.list_collocations(search="ta")

    assert _texts(rows) == ["ta", "tar", "tak", "på taket", "anta", "statsbudsjett", "statsminister", "sett deg"]
    assert total == 8


def test_descending_sorts_within_a_rank_and_keeps_the_ranks(db):
    rows, _ = db.list_collocations(search="ta", order_dir="desc")

    assert _texts(rows) == ["ta", "tar", "tak", "på taket", "statsminister", "statsbudsjett", "anta", "sett deg"]


def test_the_exact_card_is_on_page_one(db):
    rows, total = db.list_collocations(search="ta", limit=2, offset=0)

    assert _texts(rows) == ["ta", "tar"]
    assert total == 8


def test_pages_follow_the_same_order(db):
    """The guard on pagination: pages are slices of the ranked list, and the total is every match."""
    full, _ = db.list_collocations(search="ta")
    pages = [db.list_collocations(search="ta", limit=3, offset=o) for o in (0, 3, 6)]

    assert [t for rows, _ in pages for t in _texts(rows)] == _texts(full)
    assert {total for _, total in pages} == {8}


def test_case_does_not_matter(db):
    assert _texts(db.list_collocations(search="TA")[0])[0] == "ta"


def test_no_search_keeps_the_sort_order(db):
    """The guard: browsing without a search is ordered by the sort column as before."""
    rows, total = db.list_collocations()

    assert _texts(rows) == sorted(text for text, _, _ in CARDS)
    assert total == len(CARDS)


def test_a_search_still_sorts_by_another_column_within_a_rank(db):
    rows, _ = db.list_collocations(search="ta", order_by="translation")

    assert _texts(rows)[:2] == ["ta", "tar"]
    assert _texts(rows)[-1] == "sett deg"
