"""A card list's sentence item can name a PART of its scene line (tunatale-tegj.28).

Owner 2026-12-16: a long line is learned in parts, each its own card, and the
scene line is left whole. The xhigh list window's rule: the parts are whole
words, in order, and joined with one space they make the line (punctuation
stays on its word). Part 1's cue is the line before; part k's cue is part k-1.

Format: a ``sentence`` item gains ``"part": <int >= 1>``, and its ``spoken`` is
the part's piece of the line. Design: ``.beads-tasks/briefs/design-tegj28-part-key-2026-12-17.md``
(oracle rows O1-O6 here).
"""

import copy
import json

import pytest

from app.srs.lesson_cards import fill_cue_context, lesson_cards
from app.srs.sentence_card import SentenceCard, cue_key, sentence_card
from app.storage.lesson_io import validate_story

_HEI = {"speaker": "Kari", "role": "female-1", "text": "Hei!", "spoken": "Hei!", "english": "Hi!", "glosses": []}
_PART1 = {
    "speaker": "Per",
    "role": "male-1",
    "text": "Hei, Kari,",
    "spoken": "Hei, Kari,",
    "english": "Hi, Kari,",
    "glosses": [],
}
_PART2 = {
    "speaker": "Per",
    "role": "male-1",
    "text": "hvordan går det?",
    "spoken": "hvordan gar det?",
    "english": "how are you?",
    "glosses": [{"word": "går", "gloss": "goes"}],
}


def _story() -> dict:
    """Line 2 listed in two parts: part 1 cued by line 1, part 2 by part 1."""
    return {
        "title": "Hei",
        "key_phrases": [{"phrase": "Hei!", "translation": "Hi!"}],
        "scenes": [
            {
                "label": "On the street",
                "lines": [
                    {"speaker": "female-1", "text": "Hei!", "translation": "Hi!"},
                    {
                        "speaker": "male-1",
                        "text": "Hei, Kari, hvordan gar det?",
                        "translation": "Hi Kari, how are you?",
                    },
                ],
            }
        ],
        "cards": {
            "set": "test-01",
            "items": [
                {
                    "kind": "sentence",
                    "line": 2,
                    "part": 1,
                    **_PART1,
                    "cue": copy.deepcopy(_HEI),
                    "whole": True,
                    "blanks": [],
                },
                {
                    "kind": "sentence",
                    "line": 2,
                    "part": 2,
                    **_PART2,
                    "cue": copy.deepcopy(_PART1),
                    "whole": True,
                    "blanks": [{"form": "går", "gloss": "_goes_"}],
                },
            ],
        },
    }


def _items(story: dict) -> list[dict]:
    return story["cards"]["items"]


class TestValidateParts:
    def test_accepts_a_line_listed_in_two_parts(self, language_no):  # O1
        validate_story(_story(), language=language_no)

    def test_accepts_other_items_between_the_parts(self, language_no):
        story = _story()
        _items(story).insert(1, {"kind": "word", "form": "kari", "translation": "Kari"})
        validate_story(story, language=language_no)

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            ("Hei,", "hvordan gar det?"),  # drops a word
            ("Hei, Kari, Kari,", "hvordan gar det?"),  # adds one
            ("Hei, Ka", "ri, hvordan gar det?"),  # splits inside a word
            ("hvordan gar det?", "Hei, Kari,"),  # out of order
            ("Hei, Kari, ", "hvordan gar det?"),  # a second space at the join
        ],
    )
    def test_refuses_parts_that_do_not_join_into_the_line(self, language_no, first, second):  # O2
        story = _story()
        _items(story)[0]["spoken"] = first
        _items(story)[1]["spoken"] = second
        _items(story)[1]["cue"]["spoken"] = first
        with pytest.raises(ValueError, match=r"cards\.items\[\d\].*line 2"):
            validate_story(story, language=language_no)

    def test_refuses_part_two_cued_by_the_line_before(self, language_no):  # O3
        story = _story()
        _items(story)[1]["cue"] = copy.deepcopy(_HEI)
        with pytest.raises(ValueError, match=r"cards\.items\[1\]\.cue .*part 1"):
            validate_story(story, language=language_no)

    def test_refuses_part_two_cued_in_another_voice(self, language_no):
        story = _story()
        _items(story)[1]["cue"]["role"] = "female-1"
        with pytest.raises(ValueError, match=r"cards\.items\[1\]\.cue .*part 1"):
            validate_story(story, language=language_no)

    def test_refuses_a_cue_context_on_part_two(self, language_no):
        story = _story()
        _items(story)[1]["cue"]["before"] = [{**_HEI}]
        with pytest.raises(ValueError, match=r"cards\.items\[1\]\.cue\.before"):
            validate_story(story, language=language_no)

    def test_refuses_a_line_listed_whole_and_in_parts(self, language_no):  # O4
        story = _story()
        whole = {**_PART2, "text": "Hei, Kari, hvordan går det?", "spoken": "Hei, Kari, hvordan gar det?"}
        _items(story).append(
            {"kind": "sentence", "line": 2, **whole, "cue": copy.deepcopy(_HEI), "whole": True, "blanks": []}
        )
        with pytest.raises(ValueError, match=r"cards\.items\[2\]\.line 2"):
            validate_story(story, language=language_no)

    def test_refuses_a_part_listed_twice(self, language_no):
        story = _story()
        _items(story)[1]["part"] = 1
        with pytest.raises(ValueError, match=r"cards\.items\[1\]\.part 1 of line 2 is already listed"):
            validate_story(story, language=language_no)

    def test_refuses_a_gap_in_the_parts(self, language_no):
        story = _story()
        _items(story)[1]["part"] = 3
        with pytest.raises(ValueError, match=r"cards\.items\[1\]\.part 3 .*part 2"):
            validate_story(story, language=language_no)

    def test_refuses_a_line_whose_last_part_is_missing(self, language_no):
        story = _story()
        del _items(story)[1]
        with pytest.raises(ValueError, match=r"line 2"):
            validate_story(story, language=language_no)

    @pytest.mark.parametrize("part", [0, -1, "1", True, 1.0])
    def test_refuses_a_part_that_is_not_a_positive_integer(self, language_no, part):
        story = _story()
        _items(story)[0]["part"] = part
        with pytest.raises(ValueError, match=r"cards\.items\[0\]\.part must be a positive integer"):
            validate_story(story, language=language_no)

    def test_a_blank_is_found_in_its_part(self, language_no):  # V5
        story = _story()
        _items(story)[1]["blanks"] = [{"form": "Kari", "gloss": "Kari"}]
        with pytest.raises(ValueError, match=r"blanks\[0\]\.form 'Kari' is not in 'hvordan går det\?'"):
            validate_story(story, language=language_no)

    def test_refuses_part_two_with_no_cue(self, language_no):
        story = _story()
        _items(story)[1]["cue"] = None
        with pytest.raises(ValueError, match=r"cards\.items\[1\]\.cue must be part 1 of line 2"):
            validate_story(story, language=language_no)


class TestPartCards:
    def _cards(self) -> list[SentenceCard]:
        return [c for c in (sentence_card(card.unit) for card in lesson_cards(_story())) if c is not None]

    def test_each_part_is_keyed_by_its_line_and_part(self):  # O5
        part1, blank, part2 = self._cards()
        assert part1.key == "sent:test-01:2.1"
        assert part2.key == "sent:test-01:2.2"
        assert blank.key == "sent:test-01:2.2:8-11"
        assert blank.line_key == part2.line_key == "sent:test-01:2.2"
        assert (part1.line_part, part2.line_part) == (1, 2)

    def test_a_part_card_is_cued_by_its_part_and_speaks_its_part(self):
        part1, _, part2 = self._cards()
        assert part2.cue is not None and part2.cue.spoken == part1.spoken == "Hei, Kari,"
        assert part2.spoken == "hvordan gar det?"

    def test_a_part_round_trips_through_its_json(self):
        _, _, part2 = self._cards()
        assert SentenceCard.from_json(part2.to_json()) == part2
        assert json.loads(part2.to_json())["line_part"] == 2

    def test_a_whole_line_card_serialises_as_before(self):  # O6
        stored = (
            '{"lesson_id": "s", "line_index": 3, "speaker": "Per", "text": "Hei.", "spoken": "Hei.", '
            '"english": "Hi.", "glosses": [], "cue": null, "blank": null, "blank_gloss": "", "picture": ""}'
        )
        card = SentenceCard.from_json(stored)
        assert card is not None and card.line_part == 0
        assert card.key == card.line_key == "sent:s:3"
        assert card.to_json() == stored


def _five_lines() -> dict:
    """Ja. / Hei! / line 3 in two parts / Ja. / Bra. (cued by line 4's Ja.)."""
    story = _story()
    story["scenes"][0]["lines"] = [
        {"speaker": "male-1", "text": "Ja.", "translation": "Yes."},
        {"speaker": "female-1", "text": "Hei!", "translation": "Hi!"},
        {"speaker": "male-1", "text": "Hei, Kari, hvordan gar det?", "translation": "Hi Kari, how are you?"},
        {"speaker": "female-1", "text": "Ja.", "translation": "Yes."},
        {"speaker": "male-1", "text": "Bra.", "translation": "Good."},
    ]
    for item in _items(story):
        item["line"] = 3
    ja = {"speaker": "Kari", "role": "female-1", "text": "Ja.", "spoken": "Ja.", "english": "Yes.", "glosses": []}
    _items(story).append(
        {
            "kind": "sentence",
            "line": 5,
            "speaker": "Per",
            "role": "male-1",
            "text": "Bra.",
            "spoken": "Bra.",
            "english": "Good.",
            "glosses": [],
            "cue": ja,
            "whole": True,
            "blanks": [],
        }
    )
    return story


class TestPartsInSharedCues:
    """``fill_cue_context`` (fo9q) keys its items by line, and a parted line has two items."""

    def test_part_one_is_told_apart_when_its_cue_is_shared(self, language_no):
        story = _five_lines()
        validate_story(story, language=language_no)

        assert fill_cue_context(story, {cue_key(["Hei!"]): {"sent:other:1"}}) == []

        part1, part2 = _items(story)[:2]
        assert [b["spoken"] for b in part1["cue"]["before"]] == ["Ja."]
        assert "before" not in part2["cue"]  # cued by part 1, which no other card shares
        validate_story(story, language=language_no)

    def test_a_parted_line_reached_back_to_is_the_whole_line(self, language_no):
        story = _five_lines()

        assert fill_cue_context(story, {cue_key(["Ja."]): {"sent:other:1"}}) == []

        assert _items(story)[2]["cue"]["before"] == [
            {
                "speaker": "Per",
                "role": "male-1",
                "text": "Hei, Kari, hvordan går det?",
                "spoken": "Hei, Kari, hvordan gar det?",
                "english": "Hi Kari, how are you?",
            }
        ]
        validate_story(story, language=language_no)


def _lesson(story: dict | None = None):
    from app.models.lesson import Lesson

    return Lesson(title="Hei", language_code="no", generation_metadata={"story": story or _story()})


def _mint(db, story: dict | None = None):
    from app.srs.lesson_card_mint import mint_lesson_cards

    return mint_lesson_cards(db, "no", {"cards": (story or _story())["cards"]})


class TestPartsMint:
    """O7: each part is its own note (sibling group); a part's update leaves the other alone."""

    def test_each_part_mints_into_its_own_sibling_group(self):
        from app.srs.database import SRSDatabase

        db = SRSDatabase(":memory:")
        _mint(db)

        assert db.list_sibling_groups("sent:test-01:") == ["sent:test-01:2.1", "sent:test-01:2.2"]
        keys = {
            g: sorted(i.syntactic_unit.disambig_key for _, i, _ in db.list_sibling_rows(g))
            for g in ("sent:test-01:2.1", "sent:test-01:2.2")
        }
        assert keys == {
            "sent:test-01:2.1": ["sent:test-01:2.1"],
            "sent:test-01:2.2": ["sent:test-01:2.2", "sent:test-01:2.2:8-11"],
        }

    def test_a_corrected_part_updates_only_its_own_rows(self):
        from app.srs.database import SRSDatabase

        db = SRSDatabase(":memory:")
        _mint(db)
        before = [(i.syntactic_unit.card_data) for _, i, _ in db.list_sibling_rows("sent:test-01:2.1")]
        story = _story()
        _items(story)[1]["english"] = "how is it going?"
        _mint(db, story)

        assert [(i.syntactic_unit.card_data) for _, i, _ in db.list_sibling_rows("sent:test-01:2.1")] == before
        englishes = {sentence_card(i.syntactic_unit).english for _, i, _ in db.list_sibling_rows("sent:test-01:2.2")}
        assert englishes == {"how is it going?"}


class TestPartsOnTheGradePage:
    """O11: the Grade page's lines (``sentence_lines``) give each part its own row, and no whole-line row."""

    def test_a_parted_line_is_one_row_per_part(self):
        from app.srs.database import SRSDatabase
        from app.srs.sentence_lines import sentence_lines

        lines = sentence_lines(SRSDatabase(":memory:"), _lesson(), "lesson-1")

        assert [(line.line_key, line.position, line.line_part, line.line_parts, line.text) for line in lines] == [
            ("sent:test-01:1", 1, 0, 0, "Hei!"),
            ("sent:test-01:2.1", 2, 1, 2, "Hei, Kari,"),
            ("sent:test-01:2.2", 2, 2, 2, "hvordan går det?"),
        ]

    def test_a_part_rows_tokens_are_its_own_words(self):
        from app.srs.database import SRSDatabase
        from app.srs.sentence_lines import sentence_lines

        part2 = sentence_lines(SRSDatabase(":memory:"), _lesson(), "lesson-1")[2]

        assert [(part2.text[t.start : t.end], t.state) for t in part2.tokens] == [
            ("hvordan", "off"),
            ("går", "on"),
            ("det", "off"),
        ]

    def test_a_parted_line_has_no_whole_line_card(self):
        from app.srs.sentence_lines import line_card

        assert line_card(_lesson(), 2, "lesson-1") is None
        assert line_card(_lesson(), 1, "lesson-1") is not None


_WHOLE_KEY = "sent:test-01:2"
_WHOLE_TEXT = "Hei, Kari, hvordan går det?"


def _whole_story() -> dict:
    """The same lesson with line 2 listed whole, one card and one blank (går)."""
    story = _story()
    item = copy.deepcopy(_items(story)[0])
    del item["part"]
    item.update(
        text=_WHOLE_TEXT,
        spoken=_WHOLE_TEXT,
        english="Hi Kari, how are you?",
        blanks=[{"form": "går", "gloss": "_goes_"}],
    )
    story["cards"]["items"] = [item]
    return story


def _no_line_2() -> dict:
    """The same lesson with a list that names line 1 only."""
    story = _whole_story()
    _items(story)[0].update(
        line=1, speaker="Kari", role="female-1", text="Hei!", spoken="Hei!", english="Hi!", cue=None, blanks=[]
    )
    _items(story)[0].pop("cue_role", None)
    return story


class TestReSplitLine:
    """tunatale-36i0: a line's cards minted in one shape, then listed in the other, stay in the deck. The
    edit holds and logs them, and the Grade page shows them, as it does a line the list drops."""

    def _edited(self, old: dict, new: dict, caplog):
        from app.srs.database import SRSDatabase
        from app.srs.lesson_card_mint import update_listed_lines, update_unlisted_lines

        db = SRSDatabase(":memory:")
        _mint(db, old)
        caplog.clear()
        update_listed_lines(db, new)
        return db, update_unlisted_lines(db, _lesson(new), "lesson-1")

    def test_a_whole_line_now_in_parts_is_held_and_logged(self, caplog):
        db, held = self._edited(_whole_story(), _story(), caplog)

        assert held == {_WHOLE_KEY}
        assert f"LESSON_LINE_UPDATE_HELD line={_WHOLE_KEY} " in caplog.text
        assert len(db.list_sibling_rows(_WHOLE_KEY)) == 2  # nothing deleted

    def test_a_parted_line_now_whole_is_held_and_logged(self, caplog):
        _db, held = self._edited(_story(), _whole_story(), caplog)

        assert held == {f"{_WHOLE_KEY}.1", f"{_WHOLE_KEY}.2"}
        assert f"LESSON_LINE_UPDATE_HELD line={_WHOLE_KEY}.2 " in caplog.text

    def test_a_parted_line_the_list_drops_is_held(self, caplog):
        _db, held = self._edited(_story(), _no_line_2(), caplog)
        assert held == {f"{_WHOLE_KEY}.1", f"{_WHOLE_KEY}.2"}

    def test_control_a_whole_line_the_list_drops_is_held(self, caplog):
        _db, held = self._edited(_whole_story(), _no_line_2(), caplog)
        assert held == {_WHOLE_KEY}

    def test_control_the_same_list_again_holds_nothing(self, caplog):
        for story in (_story(), _whole_story()):
            _db, held = self._edited(story, story, caplog)
            assert held == set()
            assert "HELD" not in caplog.text

    def test_the_grade_page_shows_the_left_over_card_beside_the_parts(self, caplog):
        from app.srs.sentence_lines import sentence_lines

        db, _ = self._edited(_whole_story(), _story(), caplog)
        _mint(db)
        lines = sentence_lines(db, _lesson(), "lesson-1")

        assert [(line.line_key, line.line_part, line.line_parts) for line in lines] == [
            ("sent:test-01:1", 0, 0),
            (_WHOLE_KEY, 0, 0),
            (f"{_WHOLE_KEY}.1", 1, 2),
            (f"{_WHOLE_KEY}.2", 2, 2),
        ]
        left = lines[1]
        assert left.text == _WHOLE_TEXT
        assert (left.whole.state, left.whole.in_deck) == ("on", True)
        assert [left.text[t.start : t.end] for t in left.tokens if t.state == "on"] == ["går"]

    def test_the_grade_page_can_turn_the_left_over_card_off(self, caplog):
        from app.srs import sentence_mining as mining
        from app.srs.sentence_lines import sentence_lines

        db, _ = self._edited(_whole_story(), _story(), caplog)
        lesson = _lesson()
        start = _WHOLE_TEXT.index("går")
        edit = {"line_key": _WHOLE_KEY, "on": [], "off": ["whole", [start, start + 3]]}
        plan = mining.plan_line_edits(db, lesson, "lesson-1", [edit])
        mining.write_marks(db, plan)
        mining.apply_rows(db, "no", lesson, plan, {}, studied=True)

        assert db.list_sibling_rows(_WHOLE_KEY) == []
        assert _WHOLE_KEY not in [line.line_key for line in sentence_lines(db, lesson, "lesson-1")]

    def test_replacing_the_stored_list_holds_it_too(self, caplog):
        """``replace_card_list``, the live-deck way to fix a list, says what it left behind."""
        from app.srs.database import SRSDatabase
        from app.srs.lesson_card_mint import replace_card_list
        from app.storage.store import ContentStore

        db, store = SRSDatabase(":memory:"), ContentStore(":memory:")
        _mint(db, _whole_story())
        store.save_lesson("lesson-1", "c1", 1, _lesson(_whole_story()))

        assert replace_card_list(store, db, "lesson-1", _story()["cards"]) == {_WHOLE_KEY}
