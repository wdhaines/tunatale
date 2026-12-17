"""A line given in parts reaches Anki as one "TT Sentence" note per part (tunatale-tegj.28, oracle row O13).

Each part is its own line key (``sent:<set>:<line>.<k>``), so its own sibling group, so its own
note: Anki buries the cards of one part together and never one part's cards with the other's.
Part 2's front plays part 1 as its cue. Fake collection only (``_make_dual_collection_conn``).
"""

from __future__ import annotations

from app.cards.sentence_notetype import NAME
from app.common.guid import compute_guid
from app.srs.database import SRSDatabase
from app.srs.sentence_card import Cue, SentenceCard
from app.srs.sentence_note import source_label
from tests.test_anki_sentence_note_sync import LANG, _add, _conn, _mint, _notes, _row_id, no_tts  # noqa: F401

PART1 = SentenceCard(
    "wolff-3",
    6,
    "Perla",
    "Aa, nia gud mi",
    "Aa, nia gud mi",
    "Oh, here we are",
    (),
    cue=Cue("Mrs. Abellana", "Oh! Perla, nia man lagi diay mo.", "Oh! Perla, nia man lagi diay mo.", "Oh! Perla!"),
    line_part=1,
)
PART2 = SentenceCard(
    "wolff-3",
    6,
    "Perla",
    "kay akong gidala si Mis Wilby nganhi.",
    "kay akong gidala si Mis Wilby nganhi.",
    "because I brought Miss Wilby here.",
    (),
    cue=Cue("Perla", PART1.text, PART1.spoken, PART1.english),
    line_part=2,
)


async def test_a_line_in_two_parts_is_two_notes_one_per_part(no_tts):  # noqa: F811
    db = SRSDatabase(":memory:")
    one, two = _add(db, PART1), _add(db, PART2)
    anki_conn = _conn()

    await _mint(db, anki_conn)

    notes = _notes(anki_conn)
    assert sorted(guid for _, _, guid, *_ in notes) == sorted(
        compute_guid(key, LANG, NAME) for key in ("sent:wolff-3:6.1", "sent:wolff-3:6.2")
    )
    by_guid = {guid: (note_id, flds) for note_id, _, guid, flds, *_ in notes}
    note1, flds1 = by_guid[compute_guid("sent:wolff-3:6.1", LANG, NAME)]
    note2, flds2 = by_guid[compute_guid("sent:wolff-3:6.2", LANG, NAME)]
    assert db.get_collocation_by_guid(one).anki_note_id == note1
    assert db.get_collocation_by_guid(two).anki_note_id == note2
    assert "Aa, nia gud mi" in flds2  # part 2 is cued by part 1
    assert "line 6, part 2" in flds2 and "line 6, part 1" in flds1
    assert _row_id(db, one) != _row_id(db, two)


def test_a_parts_source_names_its_part():
    assert source_label(PART2) == "Wolff 3 · line 6, part 2"
    assert source_label(SentenceCard("wolff-3", 6, "P", "x", "x", "x", ())) == "Wolff 3 · line 6"
