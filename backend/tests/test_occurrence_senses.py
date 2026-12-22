"""A line can say which sense each of its words has, by position (tunatale-iiwm.19).

A lesson glosses a SPELLING once, so on 'Drayber, paduong ba na sa Banawa?' the reader
showed na as "now, already; also: that" over the 'already' card, and rated ka in 'sa ka
Doktor Fernandez' ("at ___'s place") on the card for ka 'you'. A story line's ``senses``
([word position from 0, gloss], written by the Wolff importer) now decides, for the
reader and the Grade page alike.
"""

from __future__ import annotations

import logging

import pytest

from app.api.srs import _analyze_lesson_words, _resolve_card_for_lemma
from app.generation.drill_lines import admitted_lines
from app.languages import get_language, get_lemma_table_path
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase
from app.srs.function_words import is_function_word_for, sense_lemmas
from app.srs.lemma_table import TableLemmatizer
from app.srs.sentence_card import Gloss
from app.srs.sentence_lines import line_card, sentence_lines
from app.srs.transcript import extract_transcript
from app.storage.lesson_io import validate_story
from tests.test_transcript import _make_lesson

NA_LINE = "Di na na mahangyo?"
KA_LINE = "Mohatod ba ni ngadto sa ka Doktor Fernandez?"
COUNT_LINE = "Pila man mo ka buok?"


@pytest.fixture(scope="module")
def ceb():
    lemmatizer = TableLemmatizer("ceb", get_lemma_table_path("ceb"))
    yield lemmatizer
    lemmatizer.close()


@pytest.fixture
def db():
    """The live deck's shape: na 'already' is a cloze, ka 'you' a word card, and kana has none."""
    with SRSDatabase(":memory:") as database:
        for text, english, card_type in [("na", "already", "cloze"), ("ka", "you (one person)", "vocab")]:
            database.add_collocation(
                SyntacticUnit(
                    text=text,
                    translation=english,
                    word_count=1,
                    difficulty=1,
                    source="test",
                    lemma=text,
                    card_type=card_type,
                ),
                language_code="ceb",
            )
        yield database


def _lesson(*lines: tuple[str, list | None], story_lines: list[str] | None = None):
    lesson = _make_lesson([("female-1", text) for text, _ in lines], lang="ceb")
    texts = story_lines or [text for text, _ in lines]
    lesson.generation_metadata = {
        "token_glosses": {"na": "now, already; also: that (near you)", "ka": "you (one person)"},
        "story": {
            "scenes": [
                {
                    "label": "Scene",
                    "lines": [
                        {
                            "speaker": "female-1",
                            "text": text,
                            "translation": "-",
                            **({"senses": senses} if senses else {}),
                        }
                        for text, (_, senses) in zip(texts, lines, strict=True)
                    ],
                }
            ]
        },
    }
    return lesson


def _add(db, text: str, english: str, **unit):
    db.add_collocation(
        SyntacticUnit(text=text, translation=english, word_count=1, difficulty=1, source="test", **unit),
        language_code="ceb",
    )


def _words(lesson, db, ceb, surface: str):
    return [
        w for line in extract_transcript(lesson, db, ceb).dialogue_lines for w in line.words if w.surface == surface
    ]


def _id(db, lemma: str) -> int:
    return db.get_collocation_by_lemma_with_id(lemma)[0]


NA_SENSES = [[1, "already, any more"], [2, "that (just mentioned)"]]


class TestReader:
    def test_two_nas_in_one_line_each_show_their_own_gloss_and_card(self, db, ceb):
        already, that = _words(_lesson((NA_LINE, NA_SENSES)), db, ceb, "na")
        assert (already.gloss, already.lemma, already.srs_item_id) == ("already, any more", "na", _id(db, "na"))
        assert (that.gloss, that.lemma, that.srs_item_id) == ("that (just mentioned)", "kana", None)
        # No kana card yet: the word can be started, and nothing says "already".
        assert (that.translation, that.active_state) == ("that (just mentioned)", "unknown")

    def test_the_demonstrative_reads_the_kana_card_when_there_is_one(self, db, ceb):
        db.add_collocation(
            SyntacticUnit(text="kana", translation="that", word_count=1, difficulty=1, source="test", lemma="kana"),
            language_code="ceb",
        )
        _, that = _words(_lesson((NA_LINE, NA_SENSES)), db, ceb, "na")
        assert that.srs_item_id == _id(db, "kana")

    @pytest.mark.parametrize(
        ("line", "sense"),
        [(KA_LINE, [5, "___'s place"]), (COUNT_LINE, [3, "linker after a number"])],
    )
    def test_a_ka_that_is_not_you_has_no_card_and_cannot_start_one(self, db, ceb, line, sense):
        (ka,) = _words(_lesson((line, [sense])), db, ceb, "ka")
        assert (ka.gloss, ka.translation, ka.srs_item_id) == (sense[1], sense[1], None)
        assert ka.active_state == ka.srs_state == "card_free"

    def test_a_ka_that_is_you_keeps_its_card(self, db, ceb):
        (ka,) = _words(_lesson(("Asa ka?", [[1, "you"]])), db, ceb, "ka")
        assert (ka.gloss, ka.srs_item_id, ka.active_state) == ("you", _id(db, "ka"), "new")

    def test_a_word_with_no_sense_of_its_own_keeps_the_spellings_gloss(self, db, ceb):
        """The control: a lesson not yet marked reads as before."""
        (ka,) = _words(_lesson((KA_LINE, None)), db, ceb, "ka")
        assert (ka.gloss, ka.srs_item_id) == ("you (one person)", _id(db, "ka"))

    def test_a_sense_on_any_other_word_only_changes_its_gloss(self, db, ceb):
        (word,) = _words(_lesson(("Unya lakaw.", [[0, "and next"]])), db, ceb, "Unya")
        assert (word.gloss, word.lemma, word.active_state) == ("and next", "unya", "unknown")

    def test_a_card_free_use_never_reads_an_inflection_card_of_its_spelling(self, db, ceb):
        _add(db, "ka", "you", lemma="ka", card_type="cloze", disambig_key="morph:x")
        (ka,) = _words(_lesson((KA_LINE, [[5, "___'s place"]])), db, ceb, "ka")
        assert (ka.srs_item_id, ka.active_state) == (None, "card_free")

    def test_a_card_free_use_does_not_keep_a_line_out_of_the_drill(self, db, ceb):
        lesson = _lesson((KA_LINE, [[5, "___'s place"]]))
        rest = {"mohatod", "ba", "ni", "ngadto", "sa", "doktor", "fernandez"}
        assert admitted_lines(lesson, srs_db=db, lemmatizer=ceb, taught=rest) == {KA_LINE}
        # The control: ka 'you' is a card the learner has not met.
        assert admitted_lines(_lesson((KA_LINE, None)), srs_db=db, lemmatizer=ceb, taught=rest) == set()


class TestClozeAndGradesSayItList:
    """Cloze… and Grade's "Say it" list read the line through ``sentence_lines`` (review of #644, F1)."""

    def test_each_use_offers_the_gloss_the_popover_shows(self, db):
        (line,) = sentence_lines(db, _lesson((NA_LINE, NA_SENSES)), "c")
        assert [t.gloss for t in line.tokens if line.text[t.start : t.end] == "na"] == [
            "already, any more",
            "that (just mentioned)",
        ]

    def test_the_card_lists_a_spelling_once_per_use_only_when_its_uses_differ(self):
        assert line_card(_lesson((NA_LINE, NA_SENSES)), 1, "c").glosses == (
            Gloss("na", "already, any more"),
            Gloss("na", "that (just mentioned)"),
        )
        same = _lesson((NA_LINE, [[1, "already"], [2, "already"]]))
        assert line_card(same, 1, "c").glosses == (Gloss("na", "already"),)

    def test_a_third_use_does_not_shift_the_second(self, db):
        lesson = _lesson(("Na, na, na!", [[0, "already"], [1, "that"], [2, "already"]]))
        (line,) = sentence_lines(db, lesson, "c")
        assert [t.gloss for t in line.tokens] == ["already", "that", "already"]

    def test_the_cue_carries_its_own_lines_senses(self):
        lesson = _lesson((KA_LINE, [[5, "___'s place"]]), ("Oo.", None))
        assert line_card(lesson, 2, "c").cue.glosses == (Gloss("ka", "___'s place"),)

    def test_a_line_with_no_senses_reads_as_before(self, db):
        (line,) = sentence_lines(db, _lesson((NA_LINE, None)), "c")
        assert [t.gloss for t in line.tokens][1:3] == ["now, already; also: that (near you)"] * 2

    def test_a_stored_position_past_the_end_of_its_line_is_passed_over(self, db):
        (line,) = sentence_lines(db, _lesson(("Asa ka?", [[9, "you"]])), "c")
        assert line.tokens[-1].gloss == "you (one person)"

    def test_a_position_counts_the_words_the_reader_counts(self, db):
        """A dash alone is no word, and one written word with a dash inside is one."""
        lesson = _lesson(("Aa -- ari-na, na!", [[2, "already"]]))
        (line,) = sentence_lines(db, lesson, "c")
        assert line.tokens[-1].gloss == "already"
        assert line.tokens[-2].gloss == ""


class TestGradePage:
    def test_only_the_uses_of_a_card_count_for_it(self, db):
        lesson = _lesson(
            (NA_LINE, NA_SENSES),
            (KA_LINE, [[5, "___'s place"]]),
            (COUNT_LINE, [[3, "linker after a number"]]),
        )
        words = _analyze_lesson_words(lesson, db)
        assert (words.occurrences["na"], words.occurrences["kana"], words.occurrences["ka"]) == (1, 1, 0)
        assert "ka" not in words.first_sentence
        # Looked up as kana: by its spelling, na, it would find the 'already' cloze again.
        assert words.surfaces["kana"] == {"kana"}
        assert words.first_surface["kana"] == "kana"
        assert _resolve_card_for_lemma(db, "kana", words.surfaces["kana"], language_code="ceb") is None

    def test_kana_said_as_na_is_not_a_function_word(self):
        """Else Start learning would make kana a cloze, because the particle na is one."""
        assert is_function_word_for("kana", {"na"}, "ceb") is False
        assert is_function_word_for("na", {"na"}, "ceb") is True


class TestTheRule:
    @pytest.mark.parametrize(
        ("word", "sense", "lemma"),
        [
            ("na", "already", "na"),
            ("na", "now, already", "na"),
            ("na", "any more", "na"),
            ("na", "that one, just mentioned", "kana"),
            ("na", "those ones, just mentioned", "kana"),
            ("na", "well (changing the subject)", None),
            ("ka", "you", "ka"),
            ("ka", "linker before a word that says how", None),
            ("na", "no longer", "na"),
            # The word named first decides, not the table's order.
            ("na", "already (by that time)", "na"),
            ("na", "well, now", None),
            ("na", "now (na lang: just, then)", "na"),
        ],
    )
    def test_the_sense_names_the_card(self, word, sense, lemma):
        assert sense_lemmas("ceb").card_lemma(word, sense) == lemma

    @pytest.mark.parametrize(
        ("word", "sense", "known"),
        [("na", "well", True), ("ka", "___'s place (sa ka: at ___'s)", True), ("na", "yonder", False)],
    )
    def test_no_card_is_something_the_table_says(self, word, sense, known):
        assert sense_lemmas("ceb").names_sense(word, sense) is known

    def test_no_card_is_not_a_lemma(self):
        assert sense_lemmas("ceb").lemmas("na") == {"na", "kana"}

    def test_a_language_without_the_table_has_no_such_words(self):
        assert "na" not in sense_lemmas("no")


class TestAStoryThatDoesNotMatchItsLines:
    def test_no_sense_lands_on_the_wrong_line_and_the_log_says_so(self, db, ceb, caplog):
        lesson = _lesson((KA_LINE, [[5, "___'s place"]]), story_lines=["Something else entirely."])
        with caplog.at_level(logging.WARNING):
            (ka,) = _words(lesson, db, ceb, "ka")
        assert ka.gloss == "you (one person)"
        assert "LINE_SENSES_UNREAD" in caplog.text

    def test_a_position_past_the_end_of_its_line_is_logged(self, db, ceb, caplog):
        with caplog.at_level(logging.WARNING):
            _words(_lesson(("Asa ka?", [[9, "you"]])), db, ceb, "ka")
        assert "LINE_SENSES_UNREAD" in caplog.text


class TestImport:
    """A malformed ``senses`` broke the reader, Grade and every badge asked for with it (review of #644, F2)."""

    LINE = "Banawa na man ni."

    def _check(self, senses, *, language="ceb", line=LINE):
        story = {
            "scenes": [
                {"label": "S", "lines": [{"speaker": "female-1", "text": line, "translation": "-", "senses": senses}]}
            ]
        }
        validate_story(story, language=get_language(language) if language else None)

    @pytest.mark.parametrize(
        "senses", [[[1, "now, already"]], [[1, "no longer"]], [[1, "well"]], [[1, "that"], [2, "but"]]]
    )
    def test_a_known_sense_is_accepted(self, senses):
        self._check(senses)

    @pytest.mark.parametrize(
        ("senses", "says"),
        [
            ([["na", "already"]], "position"),
            ([1, "already"], "position"),
            ({"1": "already"}, "must be a list"),
            (None, "must be a list"),
            ([[True, "already"]], "position"),
            ([[1, "already", "x"]], "position"),
            ([[1, None]], "position"),
            ([[1, " "]], "position"),
            ([[9, "already"]], "no word 9"),
            ([[-1, "already"]], "no word -1"),
            ([[1, "already"], [1, "that"]], "twice"),
            ([[1, "yonder"]], "'yonder'"),
            # One word off: man would be 'that', and na would keep its spelling's gloss.
            ([[2, "that (near you)"]], "'na'"),
        ],
    )
    def test_anything_else_is_refused_by_name(self, senses, says):
        with pytest.raises(ValueError, match=r"scenes\[0\]\.lines\[0\]\.senses") as err:
            self._check(senses)
        assert says in str(err.value)

    def test_without_a_language_only_the_shape_is_checked(self):
        self._check([[1, "yonder"]], language=None)
        with pytest.raises(ValueError, match="no word 9"):
            self._check([[9, "already"]], language=None)
