"""When a UI label switches to the target language, and what a lapse does (tunatale-xqqz.4).

Design: .beads-tasks/briefs/design-xqqz4-switch-rule-2026-12.md, oracle S1-S7 and S12-S14.
The owner's four decisions (12-05): switch at the rail's "weeks" band; a word that
reached the line stays switched through a lapse (the latch); only a reset (NEW) or a
deleted card turns it back; function words never gate. The rule reads TT state only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.srs_item import Direction, DirectionState, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase
from app.srs.ui_switch import CardKey, label_gates, switched_keys, switches_at_once

LANG = "ceb"

# Owner 12-22: the 13 changed forms on screen that day, and no others.
FORMS_WITH_CARDS = {
    "adlawa",
    "gigradohan",
    "gisulti",
    "gradohan",
    "kaduha",
    "liksiyona",
    "makit-i",
    "mogawas",
    "nagbalik",
    "nagtrabaho",
    "nahibal-an",
    "nakit-an",
    "niini",
}


def _card(db: SRSDatabase, text: str, *, disambig: str = "", translation: str = "", lemma: str | None = None) -> int:
    unit = SyntacticUnit(
        text=text,
        translation=translation or f"t-{text}-{disambig}",
        word_count=len(text.split()),
        difficulty=1,
        source="test",
        disambig_key=disambig,
        lemma=lemma,
    )
    db.add_collocation(unit, language_code=LANG)
    with db._get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM collocations WHERE text = ? AND disambig_key = ?", (text, disambig)
        ).fetchone()
    return int(row["id"])


def _recognition(db: SRSDatabase, row_id: int, state: SRSState, stability: float = 1.0, reps: int = 3) -> None:
    db.update_direction_by_id(
        row_id,
        Direction.RECOGNITION,
        DirectionState(
            direction=Direction.RECOGNITION,
            state=state,
            due_at=datetime.now(UTC) + timedelta(days=2),
            last_review=datetime.now(UTC) - timedelta(days=1),
            stability=stability,
            difficulty=5.0,
            reps=reps,
        ),
    )


def _word(form: str, lemma: str, **extra) -> dict:
    return {"form": form, "lemma": lemma, "source": "wolff", **extra}


def _catalog(messages: dict[str, dict]) -> dict:
    return {"locale": "ceb", "messages": messages}


SIGE = {"text": "Sige", "words": [_word("Sige", "sige")]}
WALA_PA = {"text": "wala pa", "words": [_word("wala", "wala"), _word("pa", "pa", gates=False)]}
DAY_COUNT = {
    "text": {"one": "{count} ka adlaw", "other": "{count} ka adlaw"},
    "words": [_word("ka", "ka", gates=False), _word("adlaw", "adlaw")],
}
PROGRESS = {
    "text": "Sa dili pa ang sunod nga sumbanan",
    "phrase_cards": ["sa dili pa"],
    "words": [
        _word("Sa", "sa", gates=False),
        _word("dili", "dili", gates=False),
        _word("pa", "pa", gates=False),
        _word("ang", "ang", gates=False),
        _word("Sunod", "sunod"),
        _word("nga", "nga", gates=False),
        _word("sumbanan", "sumbanan"),
    ],
}
KNOWN_LABEL = {"text": "Nahibal-an", "words": [_word("Nahibal-an", "hibalo", form_card="nahibal-an")]}
READ = {"text": "Basa", "words": [_word("Basa", "basa", disambig_key="read")]}


@pytest.fixture
def db():
    with SRSDatabase(":memory:") as database:
        yield database


def _switched(db: SRSDatabase, messages: dict[str, dict]) -> set[str]:
    return switched_keys(db, _catalog(messages))


class TestLabelGates:
    def test_content_words_gate_function_words_do_not(self):
        assert label_gates(WALA_PA) == [CardKey("wala")]
        assert label_gates(DAY_COUNT) == [CardKey("adlaw")]

    def test_phrase_cards_gate_beside_the_content_words(self):
        assert label_gates(PROGRESS) == [CardKey("sunod"), CardKey("sumbanan"), CardKey("sa dili pa")]

    def test_a_sense_card_gates_by_its_disambig_key(self):
        assert label_gates(READ) == [CardKey("basa", "read")]

    def test_a_word_cited_twice_gates_once(self):
        twice = {"text": "Bag-o ug bag-o", "words": [_word("Bag-o", "bag-o"), _word("bag-o", "bag-o")]}
        assert label_gates(twice) == [CardKey("bag-o")]

    def test_a_form_with_a_card_of_its_own_gates_on_that_card(self):
        """tunatale-pep4 (owner 12-19): the root's card is not enough for a form nothing taught."""
        assert label_gates(KNOWN_LABEL) == [CardKey("nahibal-an")]

    def test_a_form_with_no_card_keeps_the_roots_gate(self):
        """Owner 12-22: form cards for the listed forms only."""
        assert label_gates({"text": "Gihatag", "words": [_word("Gihatag", "hatag")]}) == [CardKey("hatag")]

    def test_lemmas_are_casefolded(self):
        assert label_gates({"text": "X", "words": [_word("Bag-o", "Bag-o")]}) == [CardKey("bag-o")]


class TestSwitchLine:
    """S1: REVIEW with stability >= 7.0, or KNOWN."""

    def test_below_the_line_stays_english(self, db):
        _recognition(db, _card(db, "sige"), SRSState.REVIEW, 6.99)
        assert _switched(db, {"common.ok": SIGE}) == set()

    def test_at_the_line_switches(self, db):
        _recognition(db, _card(db, "sige"), SRSState.REVIEW, 7.0)
        assert _switched(db, {"common.ok": SIGE}) == {"common.ok"}

    def test_known_switches(self, db):
        row = _card(db, "sige")
        db.mark_known(row, datetime.now(UTC) + timedelta(days=3650), 3650.0, Direction.RECOGNITION)
        assert _switched(db, {"common.ok": SIGE}) == {"common.ok"}

    def test_no_card_stays_english(self, db):
        assert _switched(db, {"common.ok": SIGE}) == set()

    def test_a_new_card_stays_english(self, db):
        _card(db, "sige")
        assert _switched(db, {"common.ok": SIGE}) == set()

    def test_production_alone_does_not_switch(self, db):
        row = _card(db, "sige")
        db.update_direction_by_id(
            row,
            Direction.PRODUCTION,
            DirectionState(
                direction=Direction.PRODUCTION,
                state=SRSState.REVIEW,
                due_at=datetime.now(UTC) + timedelta(days=9),
                stability=40.0,
                difficulty=5.0,
                reps=5,
            ),
        )
        assert _switched(db, {"common.ok": SIGE}) == set()

    def test_every_content_word_must_be_past_the_line(self, db):
        _recognition(db, _card(db, "sunod"), SRSState.REVIEW, 20.0)
        _recognition(db, _card(db, "sumbanan"), SRSState.REVIEW, 3.0)
        _recognition(db, _card(db, "sa dili pa"), SRSState.REVIEW, 20.0)
        assert _switched(db, {"drillForms.progressHeading": PROGRESS}) == set()

    def test_a_cloze_card_never_gates(self, db):
        """Function words have cloze cards with no Understand side; a cloze is not a word card."""
        unit = SyntacticUnit(
            text="sige", translation="ok", word_count=1, difficulty=1, source="test", card_type="cloze"
        )
        db.add_collocation(unit, language_code=LANG)
        assert _switched(db, {"common.ok": SIGE}) == set()


class TestFormCards:
    """tunatale-pep4: "Nahibal-an" waited only on hibalo, and switched before anything taught the form."""

    def test_the_root_no_longer_switches_it_even_when_latched(self, db):
        """No data step: the root's latch stays, and the label stops reading it."""
        root = {"text": "Hibalo", "words": [_word("Hibalo", "hibalo")]}
        _recognition(db, _card(db, "hibalo", lemma="hibalo"), SRSState.REVIEW, 30.0)
        assert _switched(db, {"x.root": root, "tooltip.known": KNOWN_LABEL}) == {"x.root"}

    def test_the_forms_own_card_switches_it_at_the_line(self, db):
        row = _card(db, "nahibal-an", lemma="nahibal-an")
        _recognition(db, row, SRSState.REVIEW, 6.99)
        assert _switched(db, {"tooltip.known": KNOWN_LABEL}) == set()
        _recognition(db, row, SRSState.REVIEW, 7.0)
        assert _switched(db, {"tooltip.known": KNOWN_LABEL}) == {"tooltip.known"}

    def test_the_forms_card_never_answers_for_the_root(self, db):
        root = {"text": "Hibalo", "words": [_word("Hibalo", "hibalo")]}
        _recognition(db, _card(db, "nahibal-an", lemma="nahibal-an"), SRSState.REVIEW, 30.0)
        assert _switched(db, {"x.root": root}) == set()


class TestFunctionWords:
    """S2: wala pa switches on wala; {count} ka adlaw on adlaw, whatever the pronoun card ka holds."""

    def test_wala_pa_switches_on_wala(self, db):
        _recognition(db, _card(db, "wala"), SRSState.REVIEW, 9.0)
        assert _switched(db, {"gradePage.none": WALA_PA}) == {"gradePage.none"}

    def test_day_count_ignores_the_pronoun_card_ka(self, db):
        _card(db, "ka", translation="you (one person)")  # NEW: would block if ka gated
        _recognition(db, _card(db, "adlaw"), SRSState.REVIEW, 16.5)
        assert _switched(db, {"curriculum.dayCount": DAY_COUNT}) == {"curriculum.dayCount"}

    def test_a_label_of_function_words_only_never_switches(self, db):
        only = {"text": "ug", "words": [_word("ug", "ug", gates=False)]}
        assert _switched(db, {"x.only": only}) == set()


class TestLoansAndNames:
    """Owner 12-07 (pass 8): a name or an app loan never blocks a label, so a label of loans, names and
    function words has nothing to wait on and shows in Cebuano from the first day."""

    LOAN = {"form": "setting", "lemma": "setting", "source": "loan", "gates": False}
    NAME = {"form": "AnkiWeb", "lemma": "ankiweb", "source": "name", "gates": False}

    def test_a_label_of_loans_switches_at_once(self, db):
        settings = {"text": "Mga setting", "words": [_word("Mga", "mga", gates=False), self.LOAN]}
        assert _switched(db, {"settings.heading": settings}) == {"settings.heading"}

    def test_a_label_of_a_name_switches_at_once(self, db):
        assert _switched(db, {"x.name": {"text": "AnkiWeb", "words": [self.NAME]}}) == {"x.name"}

    def test_a_loan_beside_a_content_word_still_waits_for_its_card(self, db):
        synced = {
            "text": "Na-sync sa AnkiWeb",
            "words": [self.LOAN, self.NAME, _word("sa", "sa", gates=False), _word("Natipig", "tipig")],
        }
        assert _switched(db, {"cards.synced": synced}) == set()
        _recognition(db, _card(db, "tipig"), SRSState.REVIEW, 20.0)
        assert _switched(db, {"cards.synced": synced}) == {"cards.synced"}


class TestPhraseCard:
    """S3: drillForms.progressHeading also needs the sa dili pa phrase card."""

    def test_content_words_alone_do_not_switch_it(self, db):
        _recognition(db, _card(db, "sunod"), SRSState.REVIEW, 20.0)
        _recognition(db, _card(db, "sumbanan"), SRSState.REVIEW, 20.0)
        assert _switched(db, {"drillForms.progressHeading": PROGRESS}) == set()

    def test_with_the_phrase_card_it_switches(self, db):
        _recognition(db, _card(db, "sunod"), SRSState.REVIEW, 20.0)
        _recognition(db, _card(db, "sumbanan"), SRSState.REVIEW, 20.0)
        _recognition(db, _card(db, "Sa dili pa"), SRSState.REVIEW, 8.0)
        assert _switched(db, {"drillForms.progressHeading": PROGRESS}) == {"drillForms.progressHeading"}


class TestLatch:
    """S4-S6, S12, S13."""

    def test_a_lapse_after_the_line_keeps_the_label(self, db):
        row = _card(db, "sige")
        _recognition(db, row, SRSState.REVIEW, 10.0)
        assert _switched(db, {"common.ok": SIGE}) == {"common.ok"}
        _recognition(db, row, SRSState.RELEARNING, 2.0)
        assert _switched(db, {"common.ok": SIGE}) == {"common.ok"}
        _recognition(db, row, SRSState.REVIEW, 3.0)
        assert _switched(db, {"common.ok": SIGE}) == {"common.ok"}

    def test_a_card_that_never_reached_the_line_is_not_latched(self, db):
        row = _card(db, "sige")
        _recognition(db, row, SRSState.REVIEW, 6.0)
        assert _switched(db, {"common.ok": SIGE}) == set()
        _recognition(db, row, SRSState.RELEARNING, 2.0)
        assert _switched(db, {"common.ok": SIGE}) == set()

    def test_a_reset_unswitches_and_relearning_does_not_bring_it_back(self, db):
        row = _card(db, "sige")
        _recognition(db, row, SRSState.REVIEW, 10.0)
        assert _switched(db, {"common.ok": SIGE}) == {"common.ok"}
        db.reset_collocation(row)
        assert _switched(db, {"common.ok": SIGE}) == set()
        _recognition(db, row, SRSState.LEARNING, 0.5)
        assert _switched(db, {"common.ok": SIGE}) == set()

    def test_a_deleted_card_unswitches(self, db):
        row = _card(db, "sige")
        _recognition(db, row, SRSState.REVIEW, 10.0)
        assert _switched(db, {"common.ok": SIGE}) == {"common.ok"}
        db.delete_collocation(row)
        assert _switched(db, {"common.ok": SIGE}) == set()
        with db._get_conn() as conn:
            assert conn.execute("SELECT COUNT(*) FROM ui_word_latch").fetchone()[0] == 0

    def test_a_card_reminted_after_delete_starts_unlatched(self, db):
        row = _card(db, "sige")
        _recognition(db, row, SRSState.REVIEW, 10.0)
        _switched(db, {"common.ok": SIGE})
        db.delete_collocation(row)
        again = _card(db, "sige")
        _recognition(db, again, SRSState.REVIEW, 3.0)
        assert _switched(db, {"common.ok": SIGE}) == set()

    def test_suspending_a_latched_card_keeps_the_label(self, db):
        row = _card(db, "sige")
        _recognition(db, row, SRSState.REVIEW, 10.0)
        _switched(db, {"common.ok": SIGE})
        db.set_state_by_id(row, SRSState.SUSPENDED, Direction.RECOGNITION)
        assert _switched(db, {"common.ok": SIGE}) == {"common.ok"}

    def test_suspending_a_card_below_the_line_keeps_it_english(self, db):
        row = _card(db, "sige")
        _recognition(db, row, SRSState.REVIEW, 4.0)
        db.set_state_by_id(row, SRSState.SUSPENDED, Direction.RECOGNITION)
        assert _switched(db, {"common.ok": SIGE}) == set()

    def test_relearned_in_anki_between_syncs_stays_latched(self, db):
        """The accepted gap (S12): a pull brings REVIEW below 7 with no NEW in between."""
        row = _card(db, "sige")
        _recognition(db, row, SRSState.REVIEW, 10.0)
        _switched(db, {"common.ok": SIGE})
        _recognition(db, row, SRSState.REVIEW, 1.5)
        assert _switched(db, {"common.ok": SIGE}) == {"common.ok"}

    def test_known_is_live_but_never_latched(self, db):
        """S13: KNOWN switches; restore_known below 7 turns it back."""
        row = _card(db, "sige")
        _recognition(db, row, SRSState.REVIEW, 3.0)
        db.mark_known(row, datetime.now(UTC) + timedelta(days=3650), 3650.0, Direction.RECOGNITION)
        assert _switched(db, {"common.ok": SIGE}) == {"common.ok"}
        db.restore_known(row, Direction.RECOGNITION)
        assert _switched(db, {"common.ok": SIGE}) == set()

    def test_the_latch_table_is_written_once_per_card(self, db):
        row = _card(db, "sige")
        _recognition(db, row, SRSState.REVIEW, 10.0)
        _switched(db, {"common.ok": SIGE, "other": SIGE})
        _switched(db, {"common.ok": SIGE})
        with db._get_conn() as conn:
            rows = conn.execute("SELECT collocation_id FROM ui_word_latch").fetchall()
        assert [r[0] for r in rows] == [row]

    def test_writes_no_direction_row(self, db):
        """S14: row count and max(rowid) of collocation_directions unchanged."""
        row = _card(db, "sige")
        _recognition(db, row, SRSState.REVIEW, 10.0)
        _card(db, "wala")
        with db._get_conn() as conn:
            before = conn.execute("SELECT COUNT(*), MAX(rowid) FROM collocation_directions").fetchone()
            snapshot = conn.execute("SELECT * FROM collocation_directions ORDER BY rowid").fetchall()
        _switched(db, {"common.ok": SIGE, "gradePage.none": WALA_PA})
        with db._get_conn() as conn:
            assert conn.execute("SELECT COUNT(*), MAX(rowid) FROM collocation_directions").fetchone() == before
            after = conn.execute("SELECT * FROM collocation_directions ORDER BY rowid").fetchall()
        assert [tuple(r) for r in after] == [tuple(r) for r in snapshot]


class TestSenseCards:
    """S7: basa 'read' resolves by disambig_key; the deck's basa 'wet' never switches Read."""

    def test_the_wet_card_does_not_switch_read(self, db):
        _recognition(db, _card(db, "basa", translation="wet"), SRSState.REVIEW, 30.0)
        assert _switched(db, {"readingToggle.read": READ}) == set()

    def test_the_read_sense_card_switches_read(self, db):
        _card(db, "basa", translation="wet")
        _recognition(db, _card(db, "basa", disambig="read", translation="read"), SRSState.REVIEW, 8.0)
        assert _switched(db, {"readingToggle.read": READ}) == {"readingToggle.read"}

    def test_a_plain_word_does_not_take_a_sense_card(self, db):
        """kita 'see' gates Sige-like labels; kita 'we' (pronoun) does not stand in for it."""
        see = {"text": "Kita", "words": [_word("Kita", "kita")]}
        _card(db, "kita", translation="see")
        _recognition(db, _card(db, "kita", disambig="pronoun", translation="we"), SRSState.REVIEW, 30.0)
        assert _switched(db, {"x.see": see}) == set()


class TestPartOfSpeechKeys:
    """xqqz.9: a deck that keys every plain word by part of speech (the Norwegian deck: nå|adverb).

    The language says so (``disambig_pos_keyed``); then a gate with no sense also takes a
    card keyed by one of the deck's part-of-speech labels. A sense gate stays exact, and a
    language that keys senses (Cebuano kita|pronoun 'we') never takes a POS-named sense.
    """

    def test_a_pos_keyed_card_switches_its_label(self, db):
        now = {"text": "nå", "words": [_word("nå", "nå")]}
        _recognition(db, _card(db, "nå", disambig="adverb", lemma="nå"), SRSState.REVIEW, 30.0)
        assert switched_keys(db, _catalog({"x.now": now}), pos_keyed=True) == {"x.now"}

    def test_below_the_line_it_stays_english(self, db):
        now = {"text": "nå", "words": [_word("nå", "nå")]}
        _recognition(db, _card(db, "nå", disambig="adverb", lemma="nå"), SRSState.REVIEW, 3.0)
        assert switched_keys(db, _catalog({"x.now": now}), pos_keyed=True) == set()

    def test_any_of_a_words_pos_cards_counts(self, db):
        """fange noun and fange verb are one word to a label that cites fange."""
        catch = {"text": "Fange", "words": [_word("Fange", "fange")]}
        _card(db, "fange", disambig="noun", lemma="fange")
        _recognition(db, _card(db, "fange", disambig="verb", lemma="fange"), SRSState.REVIEW, 30.0)
        assert switched_keys(db, _catalog({"x.catch": catch}), pos_keyed=True) == {"x.catch"}

    def test_a_plain_card_still_counts(self, db):
        word = {"text": "Ja", "words": [_word("Ja", "ja")]}
        _recognition(db, _card(db, "ja"), SRSState.REVIEW, 30.0)
        assert switched_keys(db, _catalog({"x.yes": word}), pos_keyed=True) == {"x.yes"}

    def test_a_sense_gate_never_takes_a_pos_card(self, db):
        _recognition(db, _card(db, "basa", disambig="verb", lemma="basa"), SRSState.REVIEW, 30.0)
        assert switched_keys(db, _catalog({"readingToggle.read": READ}), pos_keyed=True) == set()

    def test_a_key_that_is_no_part_of_speech_is_a_sense(self, db):
        """Slovene keys senses by gloss (star 'old (≠young)'); a plain gate never takes one."""
        old = {"text": "Star", "words": [_word("Star", "star")]}
        _recognition(db, _card(db, "star", disambig="old (≠young)", lemma="star"), SRSState.REVIEW, 30.0)
        assert switched_keys(db, _catalog({"x.old": old}), pos_keyed=True) == set()

    def test_a_language_that_keys_senses_stays_exact(self, db):
        """Cebuano kita|pronoun is the sense 'we': with pos_keyed off it never stands in for kita."""
        see = {"text": "Kita", "words": [_word("Kita", "kita")]}
        _recognition(db, _card(db, "kita", disambig="pronoun", translation="we"), SRSState.REVIEW, 30.0)
        assert _switched(db, {"x.see": see}) == set()

    def test_the_registry_says_which_languages_key_by_part_of_speech(self):
        from app.languages import get_disambig_pos_keyed

        assert get_disambig_pos_keyed("no") is True
        assert get_disambig_pos_keyed("ceb") is False
        assert get_disambig_pos_keyed("sl") is False
        assert get_disambig_pos_keyed("xx") is False


class TestNorwegianAndSloveneCatalogs:
    """F3: function words never gate in no and sl either, except as a label's only word."""

    @pytest.mark.parametrize(
        ("code", "function_lemmas"),
        [
            ("no", {"av", "etter", "for", "før", "i", "og", "om", "på", "som", "til", "en", "det", "ikke"}),
            ("sl", {"do", "na", "nad", "od", "pred", "v", "za", "čez", "in", "kot", "še", "ne"}),
        ],
    )
    def test_function_words_are_marked(self, code, function_lemmas):
        import json

        from app.languages import get_ui_catalog_path

        catalog = json.loads(get_ui_catalog_path(code).read_text(encoding="utf-8"))
        for key, entry in catalog["messages"].items():
            content = [w for w in entry["words"] if w["lemma"] not in function_lemmas]
            for word in entry["words"]:
                if word["lemma"] in function_lemmas and content:
                    assert word.get("gates") is False, f"{code} {key}: {word['form']} gates"
            assert label_gates(entry) or switches_at_once(entry), f"{code} {key}: no word gates it"

    def test_a_label_that_is_only_a_function_word_keeps_it(self):
        import json

        from app.languages import get_ui_catalog_path

        catalog = json.loads(get_ui_catalog_path("no").read_text(encoding="utf-8"))
        assert label_gates(catalog["messages"]["lessonPlayer.off"]) == [CardKey("av")]
        assert label_gates(catalog["messages"]["grade.dueToday"]) == [CardKey("dag")]


class TestCebuanoCatalog:
    """The shipped catalog carries the gating annotations xqqz.3 decided."""

    def test_function_words_are_marked(self):
        import json

        from app.languages import get_ui_catalog_path

        catalog = json.loads(get_ui_catalog_path("ceb").read_text(encoding="utf-8"))
        gates = {key: label_gates(entry) for key, entry in catalog["messages"].items()}
        assert gates["gradePage.rangeDays"] == [CardKey("adlaw")]
        assert gates["drillForms.progressHeading"] == [CardKey("sunod"), CardKey("sumbanan"), CardKey("sa dili pa")]
        # The function-word policy itself, not a copy of xqqz.3's seven (review R3: o, og, para and ra
        # gated 25 labels on cloze cards, which ui_word_cards never reads, so they could never switch).
        policy = json.loads(
            (Path(__file__).resolve().parents[1] / "app/plugins/languages/ceb/data/function_words.json").read_text()
        )
        function_lemmas = set(policy["include"])
        assert {"ang", "sa", "nga", "mga", "na", "pa", "ug", "o", "og", "para", "ra"} <= function_lemmas
        for key, entry in catalog["messages"].items():
            for word in entry["words"]:
                if word["lemma"] in function_lemmas:
                    assert word.get("gates") is False, f"{key}: {word['form']} gates"
                if word.get("entry") == "ka_2":
                    assert word.get("gates") is False, f"{key}: linker ka gates"
            assert gates[key] or switches_at_once(entry), f"{key}: no word gates it"
        # Pass 8 (owner 12-07): 14 labels of loans and names only (I-reset, Mga setting, Akawnt ...);
        # September and November left them (owner 12-07, review R4): Wolff has both, so all 12 months gate.
        # Mister Abaya and Mister Gamelo (h0q3.101): a title no card is filed under, and a name.
        # Awtomatiko, a loan, three times: the level's Auto button, where an auto level came from
        # (tunatale-ny9k), and an auto level with no plan behind it (tunatale-3qfx).
        assert sum(switches_at_once(e) for e in catalog["messages"].values()) == 17
        assert switches_at_once(catalog["messages"]["speaker.mrAbaya"])
        assert gates["speaker.drFernandez"] == [CardKey("doktor")]
        assert gates["speaker.dodongsWife"] == [CardKey("asawa")]
        assert gates["speaker.womanAtTheDoor"] == [CardKey("babaye"), CardKey("pultahan")]
        assert gates["reviewSessions.september"] == [CardKey("septiyembre")]
        assert gates["reviewSessions.november"] == [CardKey("nobyembre")]

    def test_sense_words_carry_their_disambig_key(self):
        import json

        from app.languages import get_ui_catalog_path

        catalog = json.loads(get_ui_catalog_path("ceb").read_text(encoding="utf-8"))
        keys = {k for entry in catalog["messages"].values() for k in label_gates(entry)}
        assert CardKey("basa", "read") in keys
        assert CardKey("human", "finished, done") in keys
        assert CardKey("basa") not in keys
        assert CardKey("human") not in keys
        # The pronoun ka (Sigurado ka?) still gates; only the numeral linker does not.
        assert CardKey("ka") in keys

    def test_every_use_of_a_form_with_a_card_waits_on_that_card(self):
        """tunatale-pep4: a new label that uses one of the listed forms must name its card, linker or not
        (niining, nakit-ang), and no label may name a form card the list does not bring in."""
        import json

        from app.languages import get_ui_cards_path, get_ui_catalog_path
        from app.srs.ui_cards import load_ui_cards

        listed = {c.text for c in load_ui_cards(get_ui_cards_path("ceb")) if not c.disambig}
        words = [
            (key, word)
            for key, entry in json.loads(get_ui_catalog_path("ceb").read_text(encoding="utf-8"))["messages"].items()
            for word in entry["words"]
        ]
        forms = {word["form_card"] for _, word in words if "form_card" in word}
        assert forms == FORMS_WITH_CARDS
        assert forms <= listed
        for key, word in words:
            form = word["form"].casefold()
            bare = next((b for b in (form, form.removesuffix("ng"), form.removesuffix("y")) if b in forms), None)
            assert word.get("form_card") == bare, f"{key}: {word['form']}"

    def test_the_shipped_known_label_waits_on_its_form(self, db):
        import json

        from app.languages import get_ui_catalog_path

        catalog = json.loads(get_ui_catalog_path("ceb").read_text(encoding="utf-8"))
        _recognition(db, _card(db, "hibalo", lemma="hibalo"), SRSState.REVIEW, 30.0)
        assert "tooltip.known" not in switched_keys(db, catalog)
        _recognition(db, _card(db, "nahibal-an", lemma="nahibal-an"), SRSState.REVIEW, 8.0)
        assert "tooltip.known" in switched_keys(db, catalog)


@pytest.fixture
def switch_app():
    """Cebuano, Tagalog and Norwegian, each with its own DB, as the middleware picks them."""
    from app.languages import get_language
    from app.storage.store import ContentStore

    dbs = {code: SRSDatabase(":memory:") for code in ("ceb", "tl", "no")}
    app.state.srs_dbs = dbs
    app.state.content_stores = {code: ContentStore(":memory:") for code in dbs}
    app.state.languages = {code: get_language(code) for code in dbs}
    app.state.srs_db = dbs["ceb"]
    app.state.content_store = app.state.content_stores["ceb"]
    app.state.language = get_language("ceb")
    try:
        yield dbs["ceb"]
    finally:
        for db in dbs.values():
            db.close()
        for attr in ("srs_dbs", "content_stores", "languages", "srs_db", "content_store", "language"):
            if hasattr(app.state, attr):
                delattr(app.state, attr)


async def _get_switched(language: str):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get("/api/ui-catalog/switched", headers={"X-TT-Language": language})


@pytest.mark.anyio
class TestRoute:
    async def test_cebuano_lists_the_switched_keys(self, switch_app):
        _recognition(switch_app, _card(switch_app, "sige"), SRSState.REVIEW, 243.0)
        resp = await _get_switched("ceb")
        assert resp.status_code == 200
        assert "confirmDialog.confirm" in resp.json()["keys"]
        assert resp.json()["keys"] == sorted(resp.json()["keys"])

    async def test_norwegian_switches_on_a_pos_keyed_card(self, switch_app):
        no_db = app.state.srs_dbs["no"]
        unit = SyntacticUnit(
            text="nå", translation="now", word_count=1, difficulty=1, source="test", disambig_key="adverb", lemma="nå"
        )
        no_db.add_collocation(unit, language_code="no")
        with no_db._get_conn() as conn:
            row_id = int(conn.execute("SELECT id FROM collocations WHERE text = 'nå'").fetchone()["id"])
        _recognition(no_db, row_id, SRSState.REVIEW, 30.0)
        resp = await _get_switched("no")
        assert "gradePage.rangeNow" in resp.json()["keys"]

    async def test_a_language_with_no_catalog_switches_nothing(self, switch_app, monkeypatch):
        """Every registered language has a catalog since aam8.4, so Tagalog stands in with its facet turned off."""
        from app.languages import _CONFIGS

        monkeypatch.setattr(_CONFIGS["tl"], "ui_catalog_path", None)
        resp = await _get_switched("tl")
        assert resp.json() == {"keys": []}


class TestCost:
    """The route runs after every grade, so its cost must not grow with the catalog (tunatale-xnv9.6).

    Measured 2026-12-19 on a copy of the live Norwegian DB: 0.5 s per call, one scan of the
    card table for each word the catalog gates on.
    """

    @staticmethod
    def _statements(db, keys) -> tuple[int, dict]:
        seen: list[str] = []
        db._conn.set_trace_callback(seen.append)
        try:
            found = db.ui_word_cards(keys)
        finally:
            db._conn.set_trace_callback(None)
        return len(seen), found

    def test_thirty_words_read_the_cards_as_often_as_one(self, db):
        ids = [_card(db, f"pulong{i}") for i in range(30)]
        one, _ = self._statements(db, [CardKey("pulong0")])
        thirty, found = self._statements(db, [CardKey(f"pulong{i}") for i in range(30)])
        assert one == thirty > 0
        assert found == {(f"pulong{i}", ""): [ids[i]] for i in range(30)}

    def test_each_word_keeps_its_own_cards_in_id_order(self, db):
        """Lemma before text, senses apart, text only for a card with no lemma, and [] for a word with no card."""
        plain = _card(db, "Basa")
        read = _card(db, "basa", disambig="read")
        inflected = _card(db, "mobasa", lemma="BASA")
        other = _card(db, "tubig", lemma="inom")
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET lemma = NULL WHERE id = ?", (plain,))
            conn.execute("UPDATE collocations SET lemma = '' WHERE id = ?", (read,))
        found = db.ui_word_cards([CardKey("basa"), CardKey("basa", "read"), CardKey("tubig"), CardKey("inom")])
        assert found == {
            ("basa", ""): [plain, inflected],
            ("basa", "read"): [read],
            ("tubig", ""): [],
            ("inom", ""): [other],
        }
