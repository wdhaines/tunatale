"""The app picks a story lesson's one practice (tunatale-frl5.5; design-exercise-library-2026-12-22.md § S5, rows E1-E8).

The rule is a pure function of a snapshot, pinned first. Then the two callers: the prompt
that asks for the practice and the publish that builds it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.exercises.choose import NOTHING, RESTED_DAYS, ROLE, VERB, Snapshot, choose_practice
from app.generation.grammar_lesson import drill_table
from app.generation.story import StoryGenerator, build_lesson_from_story, build_story_prompts
from app.generation.story_pattern import add_day_drill, pattern_block
from app.generation.story_role import ROLE_BLOCK
from app.languages import get_a1_morphology, get_language
from app.models.curriculum import Curriculum, CurriculumDay
from app.models.lesson import SectionType
from app.models.strategy import ContentStrategy
from app.storage.store import ContentStore
from scripts.rebuild_lessons_from_story import rebuild
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.pattern_gate import FORMS, install_gate_lemmatizer, pass_word_pattern
from tests.test_api_grammar_lesson import _CID, _client, deck  # noqa: F401
from tests.test_grammar_lesson import _story_lesson
from tests.test_pattern_gate import _ON_GI_FOUR, _passed_focus

_CEB = get_language("ceb")
_PATTERNS = {p.key: p for p in get_a1_morphology("ceb").patterns}
_MO = frozenset({"mo-mi"})


@pytest.fixture(autouse=True)
def _gate_lemmatizer(monkeypatch):
    install_gate_lemmatizer(monkeypatch)


# --- E1: the rule, row by row -------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        # The table: the lesson before | a pattern not yet passed | the story suits a role
        ({"pattern": "mo-mi"}, (VERB, "mo-mi")),
        ({"pattern": "mo-mi", "suits_role": False}, (VERB, "mo-mi")),
        ({"pattern": "mo-mi", "before_role": True}, (VERB, "mo-mi")),
        ({"pattern": "mag-nag", "before_patterns": _MO}, (VERB, "mag-nag")),
        ({"pattern": "mo-mi", "before_patterns": _MO}, (ROLE, "")),
        ({"pattern": "mo-mi", "before_patterns": _MO, "suits_role": False}, (NOTHING, "")),
        ({"pattern": "mo-mi", "passed": True, "rested_days": 1}, (ROLE, "")),
        ({"pattern": "mo-mi", "passed": True, "rested_days": 90}, (ROLE, "")),
        ({"pattern": "mo-mi", "passed": True, "rested_days": RESTED_DAYS, "before_role": True}, (VERB, "mo-mi")),
        ({"pattern": "mo-mi", "passed": True, "rested_days": RESTED_DAYS - 1, "before_role": True}, (NOTHING, "")),
        ({"pattern": "mo-mi", "passed": True, "rested_days": 90, "suits_role": False}, (VERB, "mo-mi")),
        # Drilled the lesson before and not heard yet: still never two running.
        (
            {"pattern": "mo-mi", "passed": True, "rested_days": 90, "suits_role": False, "before_patterns": _MO},
            (NOTHING, ""),
        ),
        # A language with no patterns (E7).
        ({}, (ROLE, "")),
        ({"before_role": True}, (NOTHING, "")),
        ({"suits_role": False}, (NOTHING, "")),
        # Before the table.
        ({"is_story": False, "named": "mo-mi", "pattern": "mo-mi"}, (NOTHING, "")),
        ({"refuses": True, "named": "mo-mi", "recorded": "mo-mi"}, (NOTHING, "")),
        ({"own": True, "named": "mo-mi", "pattern": "mo-mi"}, (NOTHING, "")),
        ({"own": True, "recorded": "mo-mi"}, (VERB, "mo-mi")),
        ({"named": "ma-na", "recorded": "mo-mi", "asked": "mag-nag", "pattern": "mo-mi"}, (VERB, "ma-na")),
        ({"named": "take_role", "recorded": "mo-mi"}, (ROLE, "")),
        ({"recorded": "mo-mi", "asked": "take_role", "pattern": "mag-nag"}, (VERB, "mo-mi")),
        ({"recorded": "take_role", "pattern": "mo-mi"}, (ROLE, "")),
        ({"replaces": True, "pattern": "mo-mi"}, (NOTHING, "")),
        ({"replaces": True, "pattern": "mo-mi", "asked": "mo-mi"}, (VERB, "mo-mi")),
        ({"replaces": True, "recorded": "mo-mi"}, (VERB, "mo-mi")),
        ({"asked": "mo-mi", "pattern": "mag-nag"}, (VERB, "mo-mi")),
        ({"asked": "take_role", "pattern": "mo-mi"}, (ROLE, "")),
        ({"asked": "", "pattern": "mo-mi"}, (NOTHING, "")),
    ],
)
def test_e1_each_row_of_the_rule(given, expected):
    choice = choose_practice(Snapshot(**given))
    assert (choice.type, choice.focus) == expected
    assert choice.why


# --- the callers ----------------------------------------------------------------------

_LINES = [
    ("Moadto ko sa merkado.", "I will go to the market."),
    ("Miadto siya sa merkado.", "She went to the market."),
    ("Moanhi ko ugma.", "I will come tomorrow."),
    ("Mianhi siya.", "She came."),
]
_VOICES = {"Ana": "female-1", "Ben": "male-1"}


def _story(*, names: bool = True, title: str = "Sa merkado", lines=_LINES) -> dict:
    """Two scenes of ten lines that say two mo-/mi- roots in both forms, spoken by turns."""
    said = []
    for n in range(20):
        who = ("Ana", "Ben")[n % 2]
        text, english = lines[n % len(lines)]
        said.append(
            {"speaker": _VOICES[who], "text": text, "translation": english, **({"character": who} if names else {})}
        )
    return {
        "title": title,
        "key_phrases": [{"phrase": "Salamat.", "translation": "Thanks."}],
        "scenes": [{"label": "One", "lines": said[:10]}, {"label": "Two", "lines": said[10:]}],
        "dialogue_glosses": [{"word": "merkado", "translation": "market"}],
    }


def _day(n: int, **fields) -> CurriculumDay:
    return CurriculumDay(day=n, title=f"Day {n}", focus="f", collocations=["merkado"], learning_objective="o", **fields)


def _plan(*days: CurriculumDay, code: str = "ceb") -> tuple[ContentStore, Curriculum]:
    store = ContentStore(":memory:")
    curriculum = Curriculum(id="c", topic="t", language_code=code, cefr_level="A1", days=list(days))
    store.save_curriculum("c", curriculum)
    return store, curriculum


def _prompt(store, day: CurriculumDay, code: str = "ceb", srs_db=None, strategy=ContentStrategy.WIDER):
    return build_story_prompts(
        day,
        get_language(code),
        strategy,
        "A1",
        srs_db=srs_db,
        content_store=store,
        curriculum_id="c",
        owner=True,
    )


def _publish(store, curriculum, n: int, story: dict, code: str = "ceb", srs_db=None, asked: str | None = None):
    lesson = build_lesson_from_story(story, get_language(code))
    if asked is not None:
        curriculum.record_practice_request(n, asked)
    add_day_drill(lesson, get_language(code), curriculum, n, srs_db=srs_db, lemmatizer=None, store=store, owner=True)
    store.save_lesson(f"l{n}", "c", n, lesson)
    return lesson


def _kind(lesson) -> str:
    metadata = lesson.generation_metadata
    types = [s.section_type for s in lesson.sections]
    kind = (metadata.get("practice") or {}).get("type") or ("english" if "affix_drill" in metadata else "nothing")
    assert (SectionType.TAKE_ROLE in types) == (kind == "take_role")
    assert (SectionType.AFFIX_DRILL in types) == (kind in ("english", "time_words"))
    return kind


def _run(store, curriculum, *, names: bool, code: str = "ceb") -> list[str]:
    """Every day made in turn: its prompt, a story that follows it, its publish."""
    kinds = []
    for day in curriculum.days:
        prompts = _prompt(store, day, code)
        # A model that is asked for names gives them, unless this story cannot suit a role.
        story = _story(names=names and ROLE_BLOCK in prompts.user_prompt, title=f"Story {day.day}")
        kinds.append(_kind(_publish(store, curriculum, day.day, story, code, asked=prompts.practice)))
    return kinds


def _chosen(caplog) -> list[str]:
    return [m for r in caplog.records if (m := r.getMessage()).startswith("PRACTICE_CHOSEN ")]


def test_e4_the_verb_and_the_role_take_turns_and_only_the_first_verb_drill_asks_in_english():
    store, curriculum = _plan(*[_day(n) for n in range(1, 9)])
    assert _run(store, curriculum, names=True) == ["english", "take_role", *["time_words", "take_role"] * 3]


def test_e4_prompts_copied_ahead_of_their_stories_take_turns_too():
    """Four prompts copied, then four stories pasted: the course knows what each day was asked for, and the
    next prompt must read it, since the publish obeys the request (review of PR 681, F1)."""
    store, curriculum = _plan(*[_day(n) for n in range(1, 5)])
    prompts = []
    for day in curriculum.days:
        prompts.append(_prompt(store, day))
        curriculum.record_practice_request(day.day, prompts[-1].practice)  # as the export route does
        store.save_curriculum("c", curriculum)
    assert [p.practice for p in prompts] == ["mo-mi", "take_role", "mo-mi", "take_role"]
    kinds = [
        _kind(
            _publish(
                store,
                curriculum,
                day.day,
                _story(names=ROLE_BLOCK in prompt.user_prompt, title=f"Story {day.day}"),
                asked=prompt.practice,
            )
        )
        for day, prompt in zip(curriculum.days, prompts, strict=True)
    ]
    assert [kind == "take_role" for kind in kinds] == [False, True, False, True]
    assert "nothing" not in kinds


def test_a_day_asked_for_nothing_ends_the_look_back_and_one_never_asked_does_not():
    store, curriculum = _plan(_day(1), _day(2), _day(3))
    curriculum.record_practice_request(1, "mo-mi")
    store.save_curriculum("c", curriculum)
    assert _prompt(store, curriculum.days[2]).practice == "take_role"  # day 2 was never asked: day 1 counts
    curriculum.record_practice_request(2, "")
    store.save_curriculum("c", curriculum)
    assert _prompt(store, curriculum.days[2]).practice == "mo-mi"


def test_e5_with_no_story_that_suits_a_role_every_other_lesson_has_nothing():
    store, curriculum = _plan(*[_day(n) for n in range(1, 5)])
    assert _run(store, curriculum, names=False) == ["english", "nothing", "time_words", "nothing"]


def test_e7_a_language_with_no_patterns_gets_a_role_or_nothing():
    norwegian = [("Jeg går på butikken.", "I walk to the shop."), ("Hun kommer i morgen.", "She comes tomorrow.")]
    store, curriculum = _plan(_day(1), _day(2), _day(3), code="no")
    kinds = []
    for day in curriculum.days:
        asked = _prompt(store, day, "no")
        assert "Verb Pattern" not in asked.user_prompt
        kinds.append(_kind(_publish(store, curriculum, day.day, _story(lines=norwegian), "no", asked=asked.practice)))
    assert kinds == ["take_role", "nothing", "take_role"]


def test_the_lesson_before_is_the_one_the_page_lists_before_it():
    """``order`` moves a day; and a day with no lesson yet is passed over."""
    store, curriculum = _plan(_day(1, order=3), _day(2, order=1), _day(3, order=4), _day(4, order=5))
    _publish(store, curriculum, 1, _story())
    assert _prompt(store, curriculum.days[1]).practice == "mo-mi"  # listed first: nothing before it
    assert _prompt(store, curriculum.days[3]).practice == "take_role"  # day 3 has no lesson, day 1 drilled it


def test_a_books_own_drill_of_the_pattern_counts_as_the_practice_before():
    """Wolff's: a lesson that makes the learner choose the form, though no ``affix_drill`` says so."""
    cues = [("ugma", "Molakaw ko."), ("gahapon", "Milakaw ko."), ("ugma", "Moinom ko."), ("gahapon", "Miinom ko.")]
    drill = {
        "kind": "substitution",
        "model": "Mao ni.",
        "steps": [{"cue": cue, "answer": answer} for cue, answer in cues],
    }
    store, curriculum = _plan(_day(1), _day(2))
    first = _publish(store, curriculum, 1, {**_story(), "drills": [drill], "closing_drill": False})
    assert "affix_drill" not in first.generation_metadata
    assert _prompt(store, curriculum.days[1]).practice == "take_role"


def test_a_lesson_with_a_role_of_its_own_counts_as_a_role_before():
    store, curriculum = _plan(_day(1), _day(2), code="no")
    _publish(store, curriculum, 1, _story(), "no", asked="take_role")
    assert _prompt(store, curriculum.days[1], "no").practice == ""


def _passed(srs_db, store, pattern: str, days_ago: int) -> None:
    """*pattern* through the real gate: its drill last heard *days_ago*, and its cards passed."""
    heard = _story_lesson("Affix drill", [])
    heard.generation_metadata["affix_drill"] = {"pattern": pattern, "roots": [], "new_roots": []}
    store.save_lesson(f"heard-{pattern}", "elsewhere", 1, heard)
    now = datetime.now(UTC)
    for ago in (days_ago + 5, days_ago):
        srs_db.record_listen(f"heard-{pattern}", at=now - timedelta(days=ago))
    if pattern in FORMS:
        pass_word_pattern(srs_db, pattern)
    else:
        _passed_focus(srs_db, _ON_GI_FOUR)


@pytest.mark.parametrize(("days_ago", "practice"), [(20, "mo-mi"), (3, "")])
def test_all_passed_after_a_role_the_longest_unheard_pattern_comes_back_after_two_weeks(srs_db, days_ago, practice):
    store, curriculum = _plan(_day(1), _day(2))
    for pattern in _PATTERNS:
        _passed(srs_db, store, pattern, days_ago if pattern == "mo-mi" else 1)
    assert _prompt(store, curriculum.days[0], srs_db=srs_db).practice == "take_role"
    _publish(store, curriculum, 1, _story(), asked="take_role")
    assert _prompt(store, curriculum.days[1], srs_db=srs_db).practice == practice


def test_a_story_with_no_names_gets_the_rested_pattern_when_every_pattern_has_passed(srs_db):
    """The publish asks whether THIS story suits a role; told yes, it would choose one and end with nothing."""
    store, curriculum = _plan(_day(1))
    for pattern in _PATTERNS:
        _passed(srs_db, store, pattern, 20 if pattern == "mo-mi" else 1)
    lesson = _publish(store, curriculum, 1, _story(names=False), srs_db=srs_db)
    assert lesson.generation_metadata["affix_drill"]["pattern"] == "mo-mi"


# --- E6: what the prompt asked for is what the lesson gets, or nothing --------------------


def test_e6_a_pattern_that_passes_between_the_prompt_and_the_publish_is_still_the_one_drilled(srs_db):
    store, curriculum = _plan(_day(1))
    asked = _prompt(store, curriculum.days[0], srs_db=srs_db)
    assert pattern_block("ceb", _PATTERNS["mo-mi"], srs_db=srs_db) in asked.user_prompt
    _passed(srs_db, store, "mo-mi", 1)
    # Control: asked again now, it is the next pattern.
    assert _prompt(store, curriculum.days[0], srs_db=srs_db).practice == "mag-nag"
    lesson = _publish(store, curriculum, 1, _story(), srs_db=srs_db, asked=asked.practice)
    assert lesson.generation_metadata["affix_drill"]["pattern"] == "mo-mi"


@pytest.mark.parametrize("asked", ["mag-nag", "take_role", ""])
def test_e6_a_story_that_did_not_follow_its_prompt_gets_nothing_and_not_another_practice(asked):
    """It says mo-/mi- roots and gives nobody a name, so only a drill of mo-/mi- could be built."""
    store, curriculum = _plan(_day(1))
    assert _kind(_publish(store, curriculum, 1, _story(names=False), asked=asked)) == "nothing"


def test_a_request_for_a_pattern_the_language_no_longer_has_is_not_one():
    store, curriculum = _plan(_day(1))
    assert _kind(_publish(store, curriculum, 1, _story(), asked="um-in")) == "english"


def test_a_review_prompt_asks_for_no_practice_and_says_so(srs_db):
    """REVIEW is built from the due words alone. ``None``, not "": the publish then chooses for itself."""
    store, curriculum = _plan(_day(1))
    curriculum.record_practice_request(1, "take_role")
    curriculum.record_practice_request(1, None)
    assert curriculum.practice_request(1) is None
    curriculum.record_practice_request(1, None)  # nothing to forget
    assert Curriculum.from_json(curriculum.to_json()).practice_request(1) is None


class _Llm:
    """Answers any prompt with one story."""

    async def complete(self, *args, **kwargs) -> str:
        import json

        return json.dumps(_story())


async def test_the_generated_lesson_carries_the_request_to_its_publish_and_keeps_none_of_it():
    store, curriculum = _plan(_day(1), _day(2))
    _publish(store, curriculum, 1, _story())
    lesson = await StoryGenerator(_Llm()).generate(
        curriculum.days[1], _CEB, ContentStrategy.WIDER, "A1", content_store=store, curriculum_id="c", owner=True
    )
    assert lesson.generation_metadata["practice_asked"] == "take_role"
    curriculum.record_practice_request(2, "mo-mi")  # an older export: this lesson's own prompt speaks for it
    add_day_drill(lesson, _CEB, curriculum, 2, srs_db=None, lemmatizer=None, store=store, owner=True)
    assert "practice_asked" not in lesson.generation_metadata
    assert _kind(lesson) == "take_role"


async def test_an_exported_prompt_and_its_pasted_story_agree_through_the_real_routes(deck):  # noqa: F811
    store, _, _ = deck
    curriculum = store.get_curriculum(_CID)
    curriculum.days = [_day(1), _day(2)]
    store.save_curriculum(_CID, curriculum)
    made = []
    async with _client() as client:
        for day in (1, 2):
            exported = await client.get(f"/api/story/prompt?curriculum_id={_CID}&day={day}")
            assert exported.status_code == 200, exported.text
            made.append(ROLE_BLOCK in exported.json()["user_prompt"])
            response = await client.post(
                "/api/story/import", json={"curriculum_id": _CID, "day": day, "story": _story()}
            )
            assert response.status_code == 201, response.text
    assert made == [False, True]
    kinds = [_kind(store.get_latest_lesson_by_day(_CID, day)[1]) for day in (1, 2)]
    assert kinds == ["english", "take_role"]


# --- E2, E3 and the review of PR 675 (F2): a rebuild -----------------------------------------


def _rebuilt(store, curriculum, n: int):
    curriculum.record_practice_request(n, "mo-mi")  # an export since is not about this lesson; the story says it
    store.save_curriculum("c", curriculum)
    return rebuild(store, store.get_latest_lesson_by_day("c", n)[1], n, "c", _CEB, srs_db=None, owner=True)


def test_a_corrected_story_of_a_lesson_with_no_practice_still_has_none():
    """Four live Wolff dialogues say neither ``closing_drill`` nor a role, and name their speakers."""
    store, curriculum = _plan(_day(1))
    _publish(store, curriculum, 1, _story(), asked="")
    curriculum.record_practice_request(1, None)
    assert _kind(_publish(store, curriculum, 1, _story(title="Sa merkado, corrected"))) == "nothing"
    # Control: the prompt for that day, asked for again, chooses again.
    assert _prompt(store, curriculum.days[0]).practice == "mo-mi"


@pytest.mark.parametrize("asked", ["mo-mi", "take_role", ""])
def test_a_rebuild_keeps_the_practice_a_lesson_has_or_has_none(asked):
    store, curriculum = _plan(_day(1))
    made = _publish(store, curriculum, 1, _story(), asked=asked)
    curriculum.metadata.clear()
    again = _rebuilt(store, curriculum, 1)
    assert _kind(again) == _kind(made)
    assert again.sections == made.sections


@pytest.mark.parametrize(
    ("own", "asked"),
    [({"closing_drill": False}, "mo-mi"), ({"closing_drill": False}, "take_role")],
)
def test_e2_a_story_that_refuses_a_practice_gets_none(own, asked):
    store, curriculum = _plan(_day(1))
    assert _kind(_publish(store, curriculum, 1, {**_story(), **own}, asked=asked)) == "nothing"


def test_e2_a_story_with_drills_of_its_own_gets_no_second_practice():
    drill = {"kind": "substitution", "model": "Moadto ko.", "steps": [{"cue": "siya", "answer": "Moadto siya."}]}
    store, curriculum = _plan(_day(1))
    lesson = _publish(store, curriculum, 1, {**_story(), "drills": [drill]})
    assert "affix_drill" not in lesson.generation_metadata
    assert "practice" not in lesson.generation_metadata


@pytest.mark.parametrize(
    ("first", "then", "kind"),
    [
        ({"pattern": "mo-mi"}, {"practice": "take_role"}, "take_role"),
        ({"practice": "take_role"}, {"pattern": "mo-mi"}, "english"),
    ],
)
def test_f2_a_lesson_whose_day_changes_its_practice_keeps_only_the_new_ones_record(first, then, kind):
    store, _ = _plan(_day(1, **first))
    made = _publish(store, store.get_curriculum("c"), 1, _story())
    made.generation_metadata["take_offset"] = 1  # what a render wrote survives, as ever
    store.save_lesson("l1", "c", 1, made)
    curriculum = Curriculum(id="c", topic="t", language_code="ceb", cefr_level="A1", days=[_day(1, **then)])
    again = _rebuilt(store, curriculum, 1)
    assert _kind(again) == kind
    assert ("affix_drill" in again.generation_metadata) == (kind == "english")
    assert (drill_table(again) is None) == (kind == "take_role")
    assert again.generation_metadata["take_offset"] == 1


def test_f2_a_stored_lesson_that_holds_both_records_still_has_a_page():
    """A role's record names no roots: the table is the verb drill's own."""
    store, curriculum = _plan(_day(1))
    lesson = _publish(store, curriculum, 1, _story())
    alone = drill_table(lesson)
    lesson.generation_metadata["practice"] = {"type": "take_role", "characters": ["Ana"], "scenes": ["One"]}
    assert drill_table(lesson) == alone


# --- E8: the log -------------------------------------------------------------------------------


def test_e8_each_lesson_says_once_what_it_got_and_why(caplog):
    caplog.set_level("INFO")
    store, curriculum = _plan(*[_day(n) for n in range(1, 5)], _day(5, kind="grammar"))
    _run(store, curriculum, names=True)
    lines = _chosen(caplog)
    assert [line.split(" why=")[0] for line in lines] == [
        "PRACTICE_CHOSEN lesson='Story 1' day=1 type=affix_drill focus=mo-mi",
        "PRACTICE_CHOSEN lesson='Story 2' day=2 type=take_role focus=Ana,Ben",
        "PRACTICE_CHOSEN lesson='Story 3' day=3 type=time_words focus=mo-mi",
        "PRACTICE_CHOSEN lesson='Story 4' day=4 type=take_role focus=Ana,Ben",
        "PRACTICE_CHOSEN lesson='Story 5' day=5 type=nothing focus=-",
    ]
    assert all(line.split(" why=")[1] for line in lines)


def test_e8_a_practice_the_story_could_not_carry_says_which_one(caplog):
    caplog.set_level("INFO")
    store, curriculum = _plan(_day(1), _day(2))
    _publish(store, curriculum, 1, _story(names=False), asked="mag-nag")
    _publish(store, curriculum, 2, _story(names=False), asked="take_role")
    first, second = _chosen(caplog)
    assert "type=nothing focus=-" in first and "mag-nag" in first
    assert "type=nothing focus=-" in second and "take_role" in second
    assert "PRACTICE_ROLE_REFUSED" in caplog.text
