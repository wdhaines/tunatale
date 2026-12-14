"""Verb parts on an inflection cloze's back (tunatale-h0q3.35).

The owner's choice (option A, 2026-10-28, https://claude.ai/artifact/RYTh5inyV5z5SDv594fyjz):
on an inflection cloze the parts line REPLACES the grey grammar hint, and the root is
picked from the cloze's LEMMA, not its English. 'went' names no sense of ádto that the
English-agreement rule (PR 387) accepts, so miadto and mianhi were silent; the lemma
says which root the form is built on, so they get their line too.

The hint is the cloze's ``grammar`` field, which both apps draw: TT's Review back
(``DrillCard.svelte``'s ``.gram``) and the Anki note's Back Extra (``<span
class="grammar">``, rebuilt by ``sync_push`` when ``grammar`` is dirty). A cloze minted
before this change keeps its old hint until the refresh rewrites the field and flags it.

Expected lines are the reader's own parts lines for these words (``parts_line`` with no
English), the same Wolff entries ``test_ceb_gloss_parts.py`` pins.
"""

from __future__ import annotations

import pytest

from app.languages import cloze_parts_line
from app.models.srs_item import Direction
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.sync import AnkiSync
from app.srs.cloze_parts import refresh_cloze_parts
from app.srs.database import SRSDatabase
from app.srs.function_words import inflection_cloze_grammar
from tests._helpers.anki_sync_push import FakeReader, FakeWriter
from tests._helpers.col_crt import local_col_crt

ADTO = "ádto there (far away, future) · go, bring to a place"
ANHI = "ánhi here, in this place · come, bring here"
UBAN = "ubán companion, someone together with someone else · go with, accompany"


@pytest.mark.parametrize(
    ("word", "lemma", "english", "line"),
    [
        # the English agrees with no sense of the root: the lemma still names it
        ("miadto", "adto", "went", f"mi- did + {ADTO}"),
        ("mianhi", "anhi", "came", f"mi- did + {ANHI}"),
        # the English agrees: the same line the reader shows
        ("moadto", "adto", "will go", f"mo- will + {ADTO}"),
        ("milakaw", "lakaw", "walked", "mi- did + lakáw walk"),
        # the decoder's root is spelled inum; the lemma is the course's inom
        ("moinom", "inom", "will drink", "mo- will + inóm drink"),
        # a capital and a hyphen as the lesson wrote them
        ("Mag-uban", "uban", "will go together", f"mag- will be + {UBAN}"),
        ("Mobilar", "bilar", "will keep vigil", "mo- will + bilár vigil, esp. one of the dead · keep a wake"),
    ],
)
def test_a_cloze_reads_by_its_lemma(word, lemma, english, line):
    assert cloze_parts_line("ceb", word, lemma, english) == line


@pytest.mark.parametrize(
    ("word", "lemma"),
    [
        ("milakaw", "adto"),  # the decoder's root is not the cloze's lemma: no line
        ("nagpuyo", "puyo"),  # two stress words read it two ways: silent, as in the reader
        ("adto", "adto"),  # a bare root has no parts
        ("miadto", ""),  # no lemma, nothing to pick the root by
    ],
)
def test_silent_when_the_lemma_does_not_settle_it(word, lemma):
    assert cloze_parts_line("ceb", word, lemma, "went") is None


def test_a_language_with_no_dictionary_has_no_line():
    assert cloze_parts_line("sl", "Ljubljano", "ljubljana", "") is None


class TestTheHint:
    def test_the_parts_line_replaces_the_hint(self):
        assert inflection_cloze_grammar("miadto", "adto", "verb:mi", "ceb", "went") == f"mi- did + {ADTO}"

    def test_a_cloze_with_no_parts_keeps_its_hint(self):
        hint = inflection_cloze_grammar("nagpuyo", "puyo", "verb:nag", "ceb", "lived")
        assert hint.startswith("puyo — nag-")

    def test_another_language_keeps_its_hint(self):
        hint = inflection_cloze_grammar("Ljubljano", "ljubljana", "noun:acc:sg", "sl", "")
        assert hint == "ljubljana, accusative singular"


def _cloze(db: SRSDatabase, text: str, lemma: str, english: str, key: str, grammar: str) -> int:
    unit = SyntacticUnit(
        text=text,
        translation=english,
        word_count=1,
        difficulty=1,
        source="llm",
        lemma=lemma,
        disambig_key=key,
        card_type="cloze",
        source_sentence=f"{{{{c1::{text}}}}}",
        grammar=grammar,
    )
    db.add_collocation(unit, language_code="ceb")
    with db._get_conn() as conn:
        return conn.execute("SELECT id FROM collocations WHERE text = ? AND disambig_key = ?", (text, key)).fetchone()[
            0
        ]


@pytest.fixture
def db():
    return SRSDatabase(":memory:")


def _row(db, row_id):
    with db._get_conn() as conn:
        return conn.execute("SELECT grammar, dirty_fields FROM collocations WHERE id = ?", (row_id,)).fetchone()


class TestRefresh:
    """The live clozes minted before the change: the owner's 12 (10 contrast, 2 Inflect)."""

    def test_dry_run_reports_and_writes_nothing(self, db):
        rid = _cloze(db, "miadto", "adto", "went", "morph:pair-verb-mi", "adto · go")
        changes = refresh_cloze_parts(db, "ceb", apply=False)
        assert [(c.row_id, c.old, c.new) for c in changes] == [(rid, "adto · go", f"mi- did + {ADTO}")]
        assert tuple(_row(db, rid)) == ("adto · go", "")

    def test_apply_rewrites_the_hint_and_flags_it_for_the_push(self, db):
        rid = _cloze(db, "Mag-uban", "uban", "will go together", "morph:verb-mag", "uban — mag-: will do")
        db.set_dirty_fields(db.get_collocation_by_id(rid)[1].guid, "note")
        refresh_cloze_parts(db, "ceb", apply=True)
        grammar, dirty = _row(db, rid)
        assert grammar == f"mag- will be + {UBAN}"
        assert set(dirty.split(",")) == {"note", "grammar"}  # merged, never replaced

    def test_a_second_run_changes_nothing(self, db):
        _cloze(db, "mianhi", "anhi", "came", "morph:pair-verb-mi", "anhi · come")
        refresh_cloze_parts(db, "ceb", apply=True)
        assert refresh_cloze_parts(db, "ceb", apply=True) == []

    def test_a_cloze_with_no_parts_and_other_cards_are_left_alone(self, db):
        silent = _cloze(db, "nagpuyo", "puyo", "lived", "morph:verb-nag", "puyo — nag-: did")
        sentence = _cloze(db, "miadto", "adto", "went", "", "")  # a sentence cloze, not an inflection's
        assert refresh_cloze_parts(db, "ceb", apply=True) == []
        assert tuple(_row(db, silent)) == ("puyo — nag-: did", "")
        assert tuple(_row(db, sentence)) == ("", "")

    def test_the_push_carries_it_to_the_back_extra(self, db):
        rid = _cloze(db, "miadto", "adto", "went", "morph:pair-verb-mi", "adto · go")
        guid = db.get_collocation_by_id(rid)[1].guid
        db.set_anki_ids(guid, 7777, {Direction.PRODUCTION: 70001})
        refresh_cloze_parts(db, "ceb", apply=True)

        writer = FakeWriter()
        AnkiSync(_anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=writer).sync_push()

        call = next(c for c in writer.calls if c[0] == "update_note_fields")
        assert call[1] == 7777
        back = call[2]["Back Extra"]
        assert f'<span class="grammar">mi- did + {ADTO}</span>' in back
        assert "adto · go" not in back
        assert db.get_dirty_fields(guid) == ""
