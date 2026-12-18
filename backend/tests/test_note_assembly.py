"""One assembly of a "TT Sentence" note's fields, for sync and the Review card (tunatale-h0q3.81).

Oracle 1: lifting the assembly out of ``sync_engine`` changes no note. Each
fixture row goes through the sync planner (``AnkiSync._plan_sentence_line``,
which every mint, push and rotation writes from) and the result is pinned as a
literal, measured on the pre-move code.

Oracle 2: the Review payload's ``note`` holds what sync writes for that row,
without reading the Anki collection (the request path never opens it).
"""

from __future__ import annotations

import pytest

from app.cards.sentence_notetype import FIELD_NAMES
from app.models.srs_item import Direction
from app.plugins.anki_sync.sync import AnkiSync, OfflineWriter
from app.srs.database import SRSDatabase
from app.srs.lesson_card_mint import mint_lesson_cards
from app.srs.sentence_card import Cue, SentenceCard
from tests._helpers.anki_sync_create_new import FakeReader
from tests._helpers.col_crt import col_crt_of
from tests.test_anki_sentence_note_sync import BA, NAA, WHOLE, _add, _conn, _row_id
from tests.test_exercise_card import _story as _exercise_story

SAME = SentenceCard(
    lesson_id="wolff-1",
    line_index=7,
    speaker="Inday",
    text="Ania na.",
    spoken="Ania na.",
    english="Here it is.",
    glosses=(),
    cue=Cue(speaker="Inday", text="Kadiyút.", spoken="Kadiyút.", english="Just a moment."),
)


def _attach(db: SRSDatabase, cid: int, files: dict[str, str], *, on_disk: bool = True) -> None:
    import app.plugins.anki_sync.sync as sync_mod

    for kind, name in files.items():
        if on_disk:
            (sync_mod._MEDIA_DIR / name).write_bytes(name.encode())
        db.add_media(
            collocation_id=cid,
            kind=kind,
            filename=name,
            path=f"media/{name}",
            anki_filename=name,
            sha256="x",
            size_bytes=1,
        )


def _sync_plan(db: SRSDatabase, group: str, lang: str) -> tuple[list[str], list[str], list[int]]:
    rows = db.list_sibling_rows(group)
    sync = AnkiSync(
        _anki_col_crt=col_crt_of(_conn()),
        db=db,
        _reader=FakeReader(),
        _writer=OfflineWriter(_conn()),
        language_code=lang,
    )
    plan = sync._plan_sentence_line(group, rows, None)
    assert plan is not None
    return plan


def _line_db() -> tuple[SRSDatabase, str]:
    """A line with a cue, two nested blanks and the whole line; the takes on the first blank's row."""
    db = SRSDatabase(":memory:")
    naa = _add(db, NAA)
    _add(db, BA)
    _add(db, WHOLE)
    _attach(db, _row_id(db, naa), {"audio_cue": "cue_take.mp3", "audio_tts_sentence": "answer_take.mp3"})
    return db, NAA.line_key


def _drill_db() -> tuple[SRSDatabase, str]:
    """A substitution drill at step 0 whose cue take is not on disk."""
    db = SRSDatabase(":memory:")
    from tests.test_anki_drill_card_sync import SUB, _minted

    cid = _minted(db)[SUB]
    _attach(db, cid, {"drill_model": "drill_model.mp3", "drill_answer_0": "drill_answer_0.mp3"})
    _attach(db, cid, {"drill_cue_0": "drill_cue_0.mp3"}, on_disk=False)
    return db, SUB


def _exercise_db() -> tuple[SRSDatabase, str]:
    """An exercise with its picture on disk."""
    import app.plugins.anki_sync.sync as sync_mod

    db = SRSDatabase(":memory:")
    ex = "sent:test-01:ex-1"
    cid = {c.unit.disambig_key: i for i, c in mint_lesson_cards(db, "no", _exercise_story())}[ex]
    _attach(db, cid, {"drill_answer_0": "drill_answer_0.mp3"})
    (sync_mod._MEDIA_DIR / "test_p21.png").write_bytes(b"png")
    return db, ex


def _same_db() -> tuple[SRSDatabase, str]:
    db = SRSDatabase(":memory:")
    _add(db, SAME)
    return db, SAME.line_key


CASES = {
    "line": (_line_db, "ceb"),
    "same": (_same_db, "ceb"),
    "drill": (_drill_db, "no"),
    "exercise": (_exercise_db, "no"),
}

#: Each case's (fields, media, anki ords) as the sync planner returned them BEFORE the assembly moved
#: (measured 2026-12-03 on the h0q3.81 branch, step label included).
PINNED = {
    "line": (
        [
            "{{c1::{{c2::Nâa}} {{c3::ba}} si Místir Abáya?}}",
            "Ínting",
            "Inday",
            "Únsa may átò?",
            "[sound:cue_take.mp3]",
            "[sound:answer_take.mp3]",
            "",
            "Is Mr. Abaya there?",
            '<div class="tt-bg" data-c="2"><b>Nâa</b> there (near you)</div>'
            '<div class="tt-bg" data-c="3"><b>ba</b> yes/no question particle</div>',
            '<div class="tt-w">ba</div><div class="tt-g">question particle</div>',
            '<div class="tt-en">What can I do for you?</div>',
            "Wolff 1 · line 4",
        ],
        ["cue_take.mp3", "answer_take.mp3"],
        [1, 2, 0],
    ),
    "same": (
        [
            "{{c1::Ania na.}}",
            "Inday",
            '<span class="tt-same">Inday</span>',
            "Kadiyút.",
            "",
            "",
            "",
            "Here it is.",
            "",
            "",
            '<div class="tt-en">Just a moment.</div>',
            "Wolff 1 · line 7",
        ],
        [],
        [0],
    ),
    "drill": (
        [
            "{{c1::Hun er her.}}",
            "",
            '<span class="tt-step">1 / 4</span>',
            # Layout A (tunatale-h0q3.105): the parts as rows, each with its clip; CueAudio empty.
            '<div class="tt-part">[sound:drill_model.mp3]<div><div>Han er her.</div></div></div>'
            '<div class="tt-part tt-sub"><div><div>+ hun</div></div></div>',
            "",
            "[sound:drill_answer_0.mp3]",
            "",
            "",
            "",
            "",
            "",
            "Test 01 · drill 1",
        ],
        ["drill_model.mp3", "drill_answer_0.mp3"],
        [0],
    ),
    "exercise": (
        [
            '<span class="tt-fill">{{c1::Hán}} er {{c1::hér}} nå.</span>',
            "C → A",
            '<span class="tt-step">1 / 3</span>',
            '<div class="tt-choices"><span>her</span><span>der</span><span>hjemme</span></div>',
            "",
            "[sound:drill_answer_0.mp3]",
            '<img class="tt-lineart" src="test_p21.png">',
            '<div class="tt-also">also der</div>He is here now.'
            '<div class="tt-where">Test 1 · exercise IV, item 1 · grammar 1 A 2</div>',
            "",
            "",
            "",
            "Test 1 · exercise IV",
        ],
        ["drill_answer_0.mp3", "test_p21.png"],
        [0],
    ),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_oracle1_the_sync_planner_writes_what_it_wrote_before_the_move(case):
    make, lang = CASES[case]
    db, group = make()
    fields, media, ords = _sync_plan(db, group, lang)
    assert (fields, media, ords) == PINNED[case]


def _payload(db: SRSDatabase, row_id: int, lang: str) -> dict:
    from app.api.srs import _queue_item_to_dict

    _id, item, _lang = db.get_collocation_by_id(row_id)
    return _queue_item_to_dict(row_id, item, lang, Direction.PRODUCTION, db)


@pytest.mark.parametrize("case", sorted(CASES))
def test_oracle2_each_rows_review_payload_holds_the_note_sync_writes(case):
    """Every row of the group: the fields sync writes, and the ord of the row's own card."""
    make, lang = CASES[case]
    db, group = make()
    fields, _media, ords = _sync_plan(db, group, lang)
    rows = db.list_sibling_rows(group)
    served = [_payload(db, c, lang)["sentence_note"] for _, _, c in rows]
    assert served == [{"fields": dict(zip(FIELD_NAMES, fields, strict=True)), "ord": o} for o in ords]


def test_oracle2_a_take_missing_from_disk_has_no_sound_in_the_payload_either():
    db, group = _drill_db()
    [(_g, _i, cid)] = db.list_sibling_rows(group)
    assert "drill_cue_0" not in _payload(db, cid, "no")["sentence_note"]["fields"]["CueAudio"]


def test_oracle2_a_linked_line_keeps_the_numbers_its_cards_carry():
    """A pulled row's ``anki_ord`` is its card's: the payload numbers the line by it, not afresh."""
    db, group = _line_db()
    naa, ba, whole = (c for _, _, c in db.list_sibling_rows(group))
    for cid, ord_ in ((naa, 2), (ba, 1), (whole, 0)):  # Nâa is cloze 3 and ba cloze 2 in this note
        db.set_anki_ord(cid, Direction.PRODUCTION, ord_)
    note = _payload(db, naa, "ceb")["sentence_note"]
    assert note["ord"] == 2
    assert note["fields"]["Text"] == "{{c1::{{c3::Nâa}} {{c2::ba}} si Místir Abáya?}}"
    assert _payload(db, ba, "ceb")["sentence_note"]["ord"] == 1


def test_oracle2_a_line_whose_rows_make_no_note_serves_none():
    """Overlapping blanks: sync holds the line (ValueError), and the Review card has no note."""
    db = SRSDatabase(":memory:")
    first = _add(db, BA)
    _add(db, NAA.with_blank((0, 6), "Nâa ba, together"))  # overlaps ba
    assert _payload(db, _row_id(db, first), "ceb")["sentence_note"] is None


def test_oracle2_a_vocabulary_card_has_no_note():
    from app.common.guid import compute_guid
    from app.models.syntactic_unit import SyntacticUnit

    db = SRSDatabase(":memory:")
    unit = SyntacticUnit(text="hus", translation="house", word_count=1, difficulty=1, source="t")
    assert db.add_collocation(unit, "no")
    cid = _row_id(db, compute_guid(unit.text, "no", unit.disambig_key))
    assert _payload(db, cid, "no")["sentence_note"] is None


def test_oracle2_the_request_path_never_loads_the_sync_plugin():
    """The payload's assembly lives outside ``app.plugins.anki_sync``, so it cannot open the collection."""
    import subprocess
    import sys

    probe = (
        "import sys, app.srs.note_assembly; "
        "bad = [m for m in sys.modules if m.startswith('app.plugins.anki_sync')]; "
        "assert not bad, bad"
    )
    subprocess.run([sys.executable, "-c", probe], check=True)


def test_oracle2_a_drill_whose_note_cannot_be_built_serves_none():
    """Cloze syntax in a step: sync holds the note (ValueError), and the Review queue still answers."""
    from app.common.guid import compute_guid
    from app.srs.drill_card import drill_cards

    db = SRSDatabase(":memory:")
    drill = {"kind": "true_false", "steps": [{"cue": "Ja?", "answer": "{{c2::Ja}}"}]}
    (card,) = drill_cards("test-01", 1, drill)
    unit = card.unit()
    assert db.add_collocation(unit, "no")
    cid = _row_id(db, compute_guid(unit.text, "no", unit.disambig_key))
    assert _payload(db, cid, "no")["sentence_note"] is None


def test_oracle2_a_row_minted_before_sibling_groups_is_its_own_line():
    """``sibling_group`` NULL (rows minted before h0q3.55): the row alone makes the note, as sync numbers it."""
    db = SRSDatabase(":memory:")
    naa = _row_id(db, _add(db, NAA))
    with db._get_conn() as conn:
        conn.execute("UPDATE collocations SET sibling_group = NULL WHERE id = ?", (naa,))
    note = _payload(db, naa, "ceb")["sentence_note"]
    assert note["ord"] == 1
    assert note["fields"]["Text"] == "{{c2::Nâa}} ba si Místir Abáya?"
