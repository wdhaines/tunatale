"""A pattern's drill from its second lesson on: Cebuano time words ask, not English (tunatale-frl5.3).

The owner, 2026-12-22: English the first time, then Cebuano. The drill is a
substitution drill in the story file's own shape, kept in
``generation_metadata["practice"]`` and never in the story, so it is voiced and
drawn by what plays Wolff's drills. Oracle rows C3-C7 of
``.beads-tasks/briefs/design-exercise-library-2026-12-22.md`` § S3; the chain
itself (C1, C2) is the plugin's, in ``test_ceb_time_word_chain.py``.

Cebuano throughout: an affix pattern is a facet only its plugin registers.
"""

from __future__ import annotations

import re
from dataclasses import replace

import pytest

from app.generation.drill_instructions import switch_instructions
from app.generation.grammar_lesson import drill_table
from app.generation.section_builder import DRILL_NOW_YOU, STORY_DRILL_TITLE
from app.generation.story import build_lesson_from_story
from app.generation.story_pattern import add_closing_drill, add_day_drill
from app.languages import get_a1_morphology, get_language
from app.models.lesson import SectionType, lesson_drills, lesson_outline
from app.plugins.languages.ceb import affix_patterns
from app.srs.affix_drill_card import affix_card_key, affix_drill_card, mint_affix_drill_card
from app.storage.lesson_io import export_lesson
from app.storage.store import ContentStore
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests.test_api_grammar_lesson import _CID, _client, deck  # noqa: F401
from tests.test_api_story_pattern import _story
from tests.test_grammar_lesson import _BURIAL, _WAKE, _story_lesson, owner  # noqa: F401
from tests.test_story_pattern import _curriculum, _day, _gate_lemmatizer, _stored, _with_authored_drills  # noqa: F401

_CEB = get_language("ceb")
_PATTERNS = {p.key: p for p in get_a1_morphology("ceb").patterns}
_MO_MI = _PATTERNS["mo-mi"]


def _drilled(curriculum, day, store, title="An Evening Wake", lines=_WAKE):
    lesson = _story_lesson(title, lines)
    add_day_drill(lesson, _CEB, curriculum, day, srs_db=None, lemmatizer=None, store=store, owner=True)
    return lesson


def _two_days(pattern: str = "mo-mi", lines=_WAKE):
    """Day 1's lesson, stored, and day 2's, both on *pattern*."""
    store = ContentStore(":memory:")
    curriculum = _curriculum([_day(1, pattern=pattern), _day(2, pattern=pattern)])
    first = _drilled(curriculum, 1, store, lines=lines)
    _stored(store, curriculum, 1, first)
    return store, curriculum, first, _drilled(curriculum, 2, store, "The Burial Morning", lines)


def _time_words(title="An Evening Wake", lesson=None):
    lesson = lesson or _story_lesson(title, _WAKE)
    add_closing_drill(lesson, _CEB, _MO_MI, srs_db=None, lemmatizer=None, time_words=True)
    return lesson


# --- which drill a day gets ------------------------------------------------------


def test_the_first_lesson_asks_in_english_and_the_second_in_cebuano():
    _, _, first, second = _two_days()

    assert "practice" not in first.generation_metadata
    assert {p.language_code for p in first.sections[-1].phrases if p.role == "prompt"} == {"en"}
    assert {p.language_code for p in second.sections[-1].phrases if p.role == "prompt"} == {"ceb"}
    assert second.generation_metadata["practice"]["type"] == "time_words"


def test_an_earlier_lesson_that_never_said_what_the_forms_are_for_leaves_it_to_the_english_drill():
    store = ContentStore(":memory:")
    curriculum = _curriculum([_day(1, pattern="mo-mi"), _day(2, pattern="mo-mi")])
    silent = _story_lesson("An Evening Wake", _WAKE)
    silent.generation_metadata["affix_drill"] = {"pattern": "mo-mi", "roots": ["adto", "anhi"], "new_roots": []}
    _stored(store, curriculum, 1, silent)

    assert "practice" not in _drilled(curriculum, 2, store).generation_metadata


def test_a_lesson_made_again_keeps_the_drill_it_has():
    """Day 2 was made in English before this drill existed; a rebuild must not swap what the learner has heard."""
    store, curriculum, _, second = _two_days()
    english = _story_lesson("The Burial Morning", _WAKE)
    add_closing_drill(english, _CEB, _MO_MI, srs_db=None, lemmatizer=None)
    _stored(store, curriculum, 2, english)
    assert "practice" not in _drilled(curriculum, 2, store, "The Burial Morning").generation_metadata

    _stored(store, curriculum, 2, second)
    assert _drilled(curriculum, 2, store, "The Burial Morning") == second


_ALL_FIVE = [
    *_WAKE,
    ("Naglakaw ko. Magluto ko. Nagluto siya.", "I'm walking. I'll cook. They're cooking."),
    ("Matulog ko. Natulog siya. Malipay ko.", "I'll sleep. They're asleep. I'll be glad."),
    ("Imnon ko ang kape. Gikaon niya ang pan.", "I'll drink the coffee. They ate the bread."),
]


def test_c4_a_pattern_with_no_frames_keeps_todays_english_drill(monkeypatch):
    """The same call with the time words asked for and not: byte for byte one lesson."""
    monkeypatch.delitem(affix_patterns._TIME_FRAMES, "mag-nag")
    today, asked = _story_lesson("An Evening Wake", _ALL_FIVE), _story_lesson("An Evening Wake", _ALL_FIVE)
    add_closing_drill(today, _CEB, _PATTERNS["mag-nag"], srs_db=None, lemmatizer=None)
    add_closing_drill(asked, _CEB, _PATTERNS["mag-nag"], srs_db=None, lemmatizer=None, time_words=True)

    assert asked.to_json() == today.to_json()
    assert "practice" not in asked.generation_metadata


def test_a_story_that_used_one_root_gets_no_time_word_drill_either():
    lesson = _story_lesson("The Burial Morning", _BURIAL)
    sections = len(lesson.sections)
    assert len(_time_words(lesson=lesson).sections) == sections
    assert "practice" not in lesson.generation_metadata


def test_g7_the_focus_pattern_is_told_in_two_halves_and_then_asked_in_time_words():
    """Each half has a note of its own, so the third day is the first that owes the learner none."""
    store = ContentStore(":memory:")
    curriculum = _curriculum([_day(n, pattern="on-gi") for n in (1, 2, 3, 4)])
    made = []
    for day in (1, 2, 3, 4):
        lesson = _drilled(curriculum, day, store, f"Day {day}", _ALL_FIVE)
        _stored(store, curriculum, day, lesson)
        made.append(lesson.generation_metadata)
    assert [(m["affix_drill"].get("half"), "practice" in m) for m in made] == [
        (0, False),
        (1, False),
        (None, True),
        (None, True),
    ]
    # Over both halves: gi- and -on, and what each stands against.
    [drill] = made[2]["practice"]["drills"]
    said = " ".join(step["answer"] for step in drill["steps"])
    assert re.search(r"\bGi\w+ ko ang", said) and re.search(r"\w+on ko ang", said) and " og " in said
    # Made again, day 3 is the same drill.
    assert _drilled(curriculum, 3, store, "Day 3", _ALL_FIVE).generation_metadata["practice"] == made[2]["practice"]


@pytest.mark.parametrize("pattern", ["mag-nag", "ma-na", "on-gi"])
def test_g6_a_study_of_the_new_drills_makes_no_affix_card(pattern, owner):  # noqa: F811
    """Only a pattern in the card's own chains has one; the control is mo-/mi-, in C6 below."""
    db, store = owner
    lesson = _story_lesson("An Evening Wake", _ALL_FIVE)
    add_closing_drill(lesson, _CEB, _PATTERNS[pattern], srs_db=db, lemmatizer=None, time_words=True)
    assert "practice" in lesson.generation_metadata
    assert affix_drill_card(db, store, lesson) is None
    assert mint_affix_drill_card(db, store, lesson) is None


@pytest.mark.parametrize(
    ("pattern", "roots"),
    [
        ("mag-nag", ["luto", "ampo", "hulat", "trabaho", "tuon"]),
        ("ma-na", ["tulog", "ligo", "suko", "pildi"]),
        ("on-gi", ["inom", "kaon", "dala"]),
    ],
)
def test_the_table_lists_every_root_a_new_drill_says(pattern, roots):
    """Some are worded only for this drill, and must not drop out of the list under it."""
    lesson = _story_lesson("An Evening Wake", _ALL_FIVE)
    add_closing_drill(lesson, _CEB, _PATTERNS[pattern], srs_db=None, lemmatizer=None, time_words=True)
    table = drill_table(lesson)
    assert sorted(row["root"] for row in table["roots"]) == sorted(roots)
    assert all(len(row["forms"]) == len(table["labels"]) for row in table["roots"])


def test_the_tables_english_is_the_drills_own():
    """The English drill words nag- as "is cooking"; this one says "I was cooking"."""
    lesson = _story_lesson("An Evening Wake", _ALL_FIVE)
    add_closing_drill(lesson, _CEB, _PATTERNS["mag-nag"], srs_db=None, lemmatizer=None, time_words=True)
    luto = next(row for row in drill_table(lesson)["roots"] if row["root"] == "luto")
    assert [f["english"] for f in luto["forms"]] == ["will be cooking", "was cooking"]


# --- the drill --------------------------------------------------------------------


def test_the_drill_is_a_stories_own_shape_and_opens_on_the_storys_roots():
    lesson = _time_words()
    practice = lesson.generation_metadata["practice"]
    [drill] = practice["drills"]

    assert (drill["kind"], drill["shown"], len(drill["steps"])) == ("substitution", 2, 18)
    assert drill["model"] == "Moanhi ko ugma."  # adto comes first in the story, and no frame can say it
    assert drill["shown_english"] == "I'll come tomorrow."
    assert drill["instruction_note"] == " ".join(_MO_MI.notes)
    assert drill["steps"][0] == {
        "cue": "gahapon",
        "answer": "Mianhi ko gahapon.",
        "english": "I came yesterday.",
        "cue_english": "yesterday",
    }
    assert (practice["pattern"], practice["roots"]) == ("mo-mi", ["anhi", "inom"])
    assert practice["new_roots"] == ["lakaw", "balik"]


def test_c5_no_english_after_now_you():
    phrases = _time_words().sections[-1].phrases
    turn = next(i for i, p in enumerate(phrases) if p.text == DRILL_NOW_YOU)

    assert phrases[0].text == STORY_DRILL_TITLE
    assert {p.language_code for p in phrases[turn + 1 :]} == {"ceb"}
    assert sum(p.role == "prompt" for p in phrases) == 16


def test_the_pattern_is_recorded_as_the_english_drill_records_it():
    """The gate, the meters and the pattern's card all read ``affix_drill``."""
    english = _story_lesson("An Evening Wake", _WAKE)
    add_closing_drill(english, _CEB, _MO_MI, srs_db=None, lemmatizer=None)

    assert _time_words().generation_metadata["affix_drill"] == english.generation_metadata["affix_drill"] | {
        "note": True
    }


def test_the_table_under_the_steps_lists_the_roots_the_drill_says():
    table = drill_table(_time_words())
    assert [(row["root"], row["new"]) for row in table["roots"]] == [
        ("anhi", False),
        ("inom", False),
        ("lakaw", True),
        ("balik", True),
    ]


def test_the_curriculum_row_lists_the_drill():
    lesson = _time_words()
    assert lesson_outline(lesson)["drills"] == [
        {
            "kind": "substitution",
            "model": "Moanhi ko ugma.",
            "instruction": "Say it with the new word.",
            "steps": 16,
        }
    ]


def test_the_storys_own_drills_come_first_in_the_one_section():
    lesson = _with_authored_drills()
    lesson.generation_metadata["story"] = {"drills": [{"kind": "true_false", "steps": []}]}
    before = [p.text for p in lesson.sections[-1].phrases]
    _time_words(lesson=lesson)

    [section] = [s for s in lesson.sections if s.section_type is SectionType.AFFIX_DRILL]
    said = [p.text for p in section.phrases]
    assert said[: len(before)] == before
    # Its instruction follows at once: a second title would read as one more drill.
    assert said[len(before) : len(before) + 2] == ["Say it with the new word.", "Moanhi ko ugma."]
    assert [d["kind"] for d in lesson_drills(lesson)] == ["true_false", "substitution"]


def test_the_drill_is_said_by_a_voice_of_the_dialogue_that_does_not_give_the_instructions():
    """An opted-in lesson's instruction is the key-phrase voice's; the model must not be the same person."""
    lesson = _story_lesson("An Evening Wake", _WAKE)
    lesson.generation_metadata["story"] = {
        "scenes": [{"lines": [{"speaker": s, "text": "Oo."} for s in ("narration", "female-1", "male-1")]}]
    }
    language = replace(_CEB, tts_voice_map={**_CEB.tts_voice_map, "key-phrases": _CEB.tts_voice_map["female-1"]})
    add_closing_drill(lesson, language, _MO_MI, srs_db=None, lemmatizer=None, time_words=True)

    assert lesson.generation_metadata["practice"]["drills"][0]["speaker"] == "male-1"
    model = next(p for p in lesson.sections[-1].phrases if p.role == "model")
    assert model.voice_id == _CEB.tts_voice_map["male-1"]


def test_an_opted_in_lessons_built_drill_opens_on_the_language_own_line(srs_db):
    """With no word known the line stays the table's English, and the drill's note is left alone."""
    lesson = _story_lesson("An Evening Wake", _WAKE)
    lesson.generation_metadata["story"] = {"instructions_l2": True}
    _time_words(lesson=lesson)
    lesson.generation_metadata["practice"]["drills"][0]["instruction"] = "Change the sentence."
    lesson.sections[-1].phrases[1].text = "Change the sentence."

    switch_instructions(lesson, _CEB, srs_db=srs_db)

    assert lesson.sections[-1].phrases[1].text == "Say it with the new word."


# --- its card (C6) ------------------------------------------------------------------


def test_c6_a_study_mints_the_patterns_one_card_and_it_is_todays(owner):  # noqa: F811
    db, store = owner
    english = _story_lesson("An Evening Wake", _WAKE)
    add_closing_drill(english, _CEB, _MO_MI, srs_db=db, lemmatizer=None)
    lesson = _story_lesson("An Evening Wake", _WAKE)
    add_closing_drill(lesson, _CEB, _MO_MI, srs_db=db, lemmatizer=None, time_words=True)

    assert affix_drill_card(db, store, lesson) == affix_drill_card(db, store, english)
    assert affix_drill_card(db, store, lesson) is not None
    assert affix_card_key(lesson) == "sent:affix-mo-mi:drill-1"
    assert mint_affix_drill_card(db, store, lesson) is not None
    assert mint_affix_drill_card(db, store, lesson) is None


# --- out and in again (C7) ------------------------------------------------------------


async def test_c7_an_export_has_no_built_drill_and_its_import_has_the_same_one(deck):  # noqa: F811
    store, _, _ = deck
    curriculum = store.get_curriculum(_CID)
    store.save_curriculum(_CID, replace(curriculum, days=[_day(1, pattern="mo-mi"), _day(2, pattern="mo-mi")]))
    async with _client() as client:
        for day in (1, 2):
            body = {"curriculum_id": _CID, "day": day, "story": _story(_WAKE)}
            assert (await client.post("/api/story/import", json=body)).status_code == 201
        lesson_id, made = store.get_latest_lesson_by_day(_CID, 2)
        exported = export_lesson(store, lesson_id)
        assert "practice" in made.generation_metadata
        assert "drills" not in exported["story"]
        assert "practice" not in exported["story"]

        assert (await client.post("/api/story/import", json=exported)).status_code == 201
        again = store.get_latest_lesson_by_day(_CID, 2)[1]
        assert again.generation_metadata["practice"] == made.generation_metadata["practice"]
        assert again.sections[-1] == made.sections[-1]

        # What the Read page fetches: the pattern's table, on the roots the drill says.
        served = (await client.get(f"/api/story/{store.get_latest_lesson_by_day(_CID, 2)[0]}")).json()
    assert [r["root"] for r in served["drill"]["roots"]] == [
        *made.generation_metadata["practice"]["roots"],
        *made.generation_metadata["practice"]["new_roots"],
    ]


def test_a_lesson_with_no_practice_lists_only_its_own_drills():
    lesson = build_lesson_from_story(_story(_WAKE), language=_CEB)
    assert lesson_drills(lesson) == []
