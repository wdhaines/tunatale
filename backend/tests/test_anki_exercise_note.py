"""An exercise step as a "TT Sentence" note (tunatale-h0q3.84, S3 of h0q3.45).

Design: ``.beads-tasks/briefs/design-h0q3.45-exercise-cards-2026-12.md`` § S3 and
§ Oracle rows S1-S5, P1-P2. Probe: ``briefs/tool-exercise-card-probe-2026-12.py``.

No new field or template, so no full sync. A ``choice`` step fills today's 12
fields: ``Text`` is the answer with EVERY blank as cloze 1 (two numbers make two
cards: P1's control) inside ``span.tt-fill``; ``Cue`` the question, if any, then
``div.tt-choices``; ``Speaker`` who speaks to whom; ``Picture`` an
``img.tt-lineart``; ``English`` the second answer, the English and where the item
is from. The picture goes in the plan's media list, so it reaches Anki's media
folder with the note. The CSS for those classes is the owner-approved mockup's,
and names nothing an existing note carries (P2).

Invented sentences only; ``no`` fixtures (``tests/test_exercise_card.py``).
"""

from __future__ import annotations

import copy
import logging
import re
import shutil
import sqlite3

import pytest

from app.cards.sentence_notetype import CSS, EXERCISE_CSS
from app.models.srs_item import Direction
from app.plugins.anki_sync.add_sentence_notetype import add_sentence_notetype
from app.plugins.anki_sync.sync import AnkiSync, OfflineWriter
from app.srs.database import SRSDatabase
from app.srs.drill_card import drill_card, drill_cards
from app.srs.lesson_card_mint import mint_lesson_cards
from app.srs.sentence_note import PICTURE_MEDIA, drill_note_fields, drill_source_label, sentence_note_fields
from tests._helpers.anki_sync_create_new import FakeReader
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401
from tests._helpers.col_crt import local_col_crt
from tests.anki_oracle.harness_fixtures import run_oracle
from tests.anki_oracle.synthetic_collection import SyntheticCollection
from tests.test_anki_drill_card_sync import (
    DECK,
    _card,
    _clean_note,
    _col,
    _grade_in_tt,
    _graves,
    _note,
    _row,
    _sync,
    no_tts,  # noqa: F401 - the fixture, used by name
)
from tests.test_anki_sentence_note_sync import _conn
from tests.test_drill_card import DRILLS
from tests.test_exercise_card import CHOICE, _install, _story

LANG = "no"
EX = "sent:test-01:ex-1"
CHOICES = '<div class="tt-choices"><span>her</span><span>der</span><span>hjemme</span></div>'


def _choice(exercise: dict | None = None):
    (card,) = drill_cards("test-01", 1, exercise or CHOICE, exercise=True)
    return card


def _fields(step: int, media: dict[str, str] | None = None, exercise: dict | None = None) -> list[str]:
    card = _choice(exercise)
    return drill_note_fields(card.view(step), media=media or {}, source=drill_source_label(card))


# --------------------------------------------------------------------------
# The fields
# --------------------------------------------------------------------------


class TestFields:
    def test_a_fill_in_with_two_blanks_a_picture_and_who_fills_twelve_fields(self):
        fields = _fields(0, {"drill_answer_0": "a0.mp3", PICTURE_MEDIA: "test_p21.png"})
        assert fields == [
            '<span class="tt-fill">{{c1::Hán}} er {{c1::hér}} nå.</span>',
            "C → A",
            '<span class="tt-step">1 / 3</span>',
            CHOICES,
            "",
            "[sound:a0.mp3]",
            '<img class="tt-lineart" src="test_p21.png">',
            '<div class="tt-also">also der</div>He is here now.'
            '<div class="tt-where">Test 1 · exercise IV, item 1 · grammar 1 A 2</div>',
            "",
            "",
            "",
            "Test 1 · exercise IV",
        ]

    def test_every_blank_is_cloze_one(self):
        """Two numbers would make two cards (P1's control); a rotating card is one."""
        assert set(re.findall(r"\{\{c(\d+)::", _fields(0)[0])) == {"1"}

    def test_a_question_step_shows_and_plays_its_question_before_the_choices(self):
        fields = _fields(2, {"drill_cue_2": "q2.mp3", "drill_answer_2": "a2.mp3"})
        assert fields[0] == '<span class="tt-fill">{{c1::Nei.}}</span>'
        assert fields[3] == "<span>Er han hjemme?</span>" + CHOICES
        assert (fields[4], fields[5]) == ("[sound:q2.mp3]", "[sound:a2.mp3]")
        assert fields[1] == ""  # no picture, so no "who"

    def test_a_fill_in_has_no_cue_audio_even_if_a_take_were_listed(self):
        assert _fields(1, {"drill_cue_1": "x.mp3", "drill_answer_1": "a1.mp3"})[4] == ""

    def test_a_blank_ending_inside_a_word_adds_no_space(self):
        exercise = {**copy.deepcopy(CHOICE), "steps": [{"answer": "[Kádto]ng balay."}]}
        assert _fields(0, exercise=exercise)[0] == '<span class="tt-fill">{{c1::Kádto}}ng balay.</span>'

    def test_a_picture_not_on_disk_is_left_out(self):
        assert _fields(0, {})[6] == ""

    def test_no_also_and_no_where_leave_only_the_english(self):
        exercise = {**copy.deepcopy(CHOICE), "title": "", "grammar": "", "steps": [{"answer": "[Ja.]"}]}
        assert _fields(0, exercise=exercise)[7] == ""
        exercise["steps"][0]["english"] = "Yes."
        assert _fields(0, exercise=exercise)[7] == "Yes."

    def test_every_text_is_escaped(self):
        exercise = copy.deepcopy(CHOICE)
        exercise["choices"] = ["<b>", "a&b"]
        exercise["picture"] = 'p"q.png'
        exercise["steps"] = [
            {"cue": "Er <i>han</i>?", "answer": "[a<b] & c", "also": "<x>", "who": "A > B", "english": "x & y"}
        ]
        fields = _fields(0, {PICTURE_MEDIA: 'p"q.png'}, exercise=exercise)
        assert fields[0] == '<span class="tt-fill">{{c1::a&lt;b}} &amp; c</span>'
        assert fields[1] == "A &gt; B"
        assert (
            fields[3]
            == '<span>Er &lt;i&gt;han&lt;/i&gt;?</span><div class="tt-choices"><span>&lt;b&gt;</span><span>a&amp;b</span></div>'
        )
        assert fields[6] == '<img class="tt-lineart" src="p&quot;q.png">'
        assert fields[7].startswith('<div class="tt-also">also &lt;x&gt;</div>x &amp; y')

    @pytest.mark.parametrize(
        "change",
        [
            {"answer": "[a{{b]"},
            {"answer": "[a] b}}"},
            {"answer": "[a] b::c"},
            {"cue": "q {{c1::x}}?"},
            {"also": "a::b"},
            {"who": "{{A}}"},
            {"english": "x }} y"},
            {"choices": ["a", "b::c"]},
        ],
    )
    def test_cloze_syntax_in_any_text_is_refused(self, change):
        exercise = copy.deepcopy(CHOICE)
        if "choices" in change:
            exercise["choices"] = change["choices"]
        else:
            exercise["steps"] = [{"answer": "[a] b", **change}]
        with pytest.raises(ValueError, match="cloze syntax"):
            _fields(0, exercise=exercise)

    def test_the_control_the_same_step_without_it_is_built(self):
        exercise = {**copy.deepcopy(CHOICE), "steps": [{"answer": "[a] b", "cue": "q?", "also": "c", "who": "A"}]}
        assert _fields(0, exercise=exercise)[0] == '<span class="tt-fill">{{c1::a}} b</span>'

    def test_a_drill_kind_exercise_says_where_it_is_from_and_a_drill_does_not(self):
        """Review R1: 2-VI, a transformation exercise, goes through the drill fields; its back names its place."""
        from tests.test_exercise_card import TRANSFORM

        (card,) = drill_cards("test-01", 2, TRANSFORM, exercise=True)
        fields = drill_note_fields(card.view(0), media={}, source=drill_source_label(card))
        assert fields[7] == '<div class="tt-where">Test 1 · exercise VI</div>'
        assert fields[11] == "Test 1 · exercise VI"
        (drill,) = drill_cards("test-01", 1, DRILLS[1])  # the control: a lesson drill has no place line
        assert "tt-where" not in "".join(drill_note_fields(drill.view(0), media={}, source="x"))

    def test_a_drill_keeps_its_source_label_and_an_exercise_names_its_title(self):
        (drill,) = drill_cards("test-01", 1, DRILLS[0])
        assert drill_source_label(drill) == "Test 01 · drill 1"
        assert drill_source_label(_choice()) == "Test 1 · exercise IV"


# --------------------------------------------------------------------------
# P2: the CSS names nothing an existing note carries
# --------------------------------------------------------------------------

NEW_CLASSES = ("tt-fill", "tt-choices", "tt-lineart", "tt-also", "tt-where")


class TestCss:
    def test_the_exercise_rules_are_in_the_notetypes_css(self):
        assert CSS.endswith(EXERCISE_CSS)

    def test_p2_every_exercise_rule_selects_only_an_exercise_class(self):
        rules = re.findall(r"([^{}]+)\{[^}]*\}", EXERCISE_CSS)
        assert len(rules) >= 10
        for selector in rules:
            for one in selector.split(","):
                assert any(c in one for c in NEW_CLASSES), one

    def test_p2_no_existing_note_carries_an_exercise_class(self):
        """The rules select only these classes, so a note and template without them render as before."""
        from app.cards.sentence_notetype import AFMT, QFMT
        from tests.test_sentence_note import LINE

        sentence = sentence_note_fields(LINE, cue_audio="c.mp3", answer_audio="a.mp3", source="Wolff 1 · line 4")
        drills = [drill_note_fields(d.view(s), media={}, source="x") for d in _drills() for s in range(len(d.steps))]
        existing = QFMT + AFMT + "".join(sentence) + "".join("".join(f) for f in drills)
        assert not any(c in existing for c in NEW_CLASSES)
        assert all(c in "".join(_fields(0, {PICTURE_MEDIA: "p.png"})) for c in NEW_CLASSES)  # the control

    def test_the_line_art_inverts_in_both_of_ankis_night_classes(self):
        assert ".nightMode .tt-lineart" in EXERCISE_CSS and ".night_mode .tt-lineart" in EXERCISE_CSS


def _drills():
    return [card for d in DRILLS for card in drill_cards("test-01", 1, d)]


# --------------------------------------------------------------------------
# S1-S5: through the sync
# --------------------------------------------------------------------------


def _minted(db: SRSDatabase) -> dict[str, int]:
    return {card.unit.disambig_key: cid for cid, card in mint_lesson_cards(db, LANG, _story())}


def _expected(db: SRSDatabase, cid: int, step: int, media: dict[str, str] | None = None) -> str:
    card = drill_card(_row(db, cid).syntactic_unit)
    return "\x1f".join(drill_note_fields(card.view(step), media=media or {}, source=drill_source_label(card)))


def _media(db: SRSDatabase, cid: int, kinds: list[str]) -> None:
    import app.plugins.anki_sync.sync as sync_mod

    for kind in kinds:
        name = f"{kind}.mp3"
        (sync_mod._MEDIA_DIR / name).write_bytes(b"x")
        db.add_media(
            collocation_id=cid,
            kind=kind,
            filename=name,
            path=f"media/{name}",
            anki_filename=name,
            sha256="x",
            size_bytes=1,
        )


def _picture_on_disk() -> None:
    import app.plugins.anki_sync.sync as sync_mod

    (sync_mod._MEDIA_DIR / CHOICE["picture"]).write_bytes(b"\x89PNG")


@pytest.mark.usefixtures("no_tts")
class TestSync:
    async def test_s1_a_new_exercise_row_is_one_note_one_card_with_its_picture_in_ankis_media(
        self,
        tmp_path,
    ):
        anki_media = tmp_path / "anki-media"
        anki_media.mkdir()
        db = SRSDatabase(":memory:")
        cid = _minted(db)[EX]
        _media(db, cid, ["drill_answer_0"])
        _picture_on_disk()
        anki = _conn()

        await AnkiSync(
            _anki_col_crt=local_col_crt(),
            db=db,
            _reader=FakeReader(),
            _writer=OfflineWriter(anki, media_dir=anki_media),
            language_code=LANG,
        ).sync_create_new(deck_name=DECK, model_name="Slovene Vocabulary")

        note = _note(anki, db, cid)
        assert note["flds"] == _expected(
            db, cid, 0, {"drill_answer_0": "drill_answer_0.mp3", PICTURE_MEDIA: "test_p21.png"}
        )
        assert '<img class="tt-lineart" src="test_p21.png">' in note["flds"]
        assert [r[0] for r in anki.execute("SELECT ord FROM cards WHERE nid = ?", (note["id"],))] == [0]
        assert sorted(p.name for p in anki_media.iterdir()) == ["drill_answer_0.mp3", "test_p21.png"]

    async def test_s1_a_picture_missing_from_disk_is_logged_and_the_note_written_without_it(
        self,
        caplog,
    ):
        db = SRSDatabase(":memory:")
        cid = _minted(db)[EX]
        anki = _conn()
        with caplog.at_level(logging.WARNING):
            await _sync(db, anki)
        assert _note(anki, db, cid)["flds"] == _expected(db, cid, 0)
        assert f"DRILL_CARD_NO_PICTURE key={EX} picture=test_p21.png" in caplog.text

    async def test_s2_passed_once_the_note_holds_step_two_data_only(self):
        db = _install(_story())
        cid = _minted(db)[EX]
        anki = _conn()
        await _sync(db, anki)
        scm = _col(anki)[0]
        card_id = _card(anki, db, cid)["id"]
        _clean_note(anki, _row(db, cid).anki_note_id)

        await _grade_in_tt(cid, 2)  # Good, Good: it graduates, one step passed
        await _sync(db, anki)

        assert db.count_steps_passed(cid) == 1
        note = _note(anki, db, cid)
        assert note["flds"] == _expected(db, cid, 1) != _expected(db, cid, 0)
        assert note["flds"].startswith('<span class="tt-fill">Hun er {{c1::der}}.</span>')
        assert note["usn"] == -1
        assert _col(anki)[0] == scm and _graves(anki) == []
        assert [r[0] for r in anki.execute("SELECT id FROM cards WHERE nid = ?", (note["id"],))] == [card_id]

    async def test_s3_a_second_sync_with_nothing_changed_writes_nothing(self):
        db = _install(_story())
        cid = _minted(db)[EX]
        anki = _conn()
        await _sync(db, anki)
        _clean_note(anki, _row(db, cid).anki_note_id)
        before = _note(anki, db, cid)

        assert await _sync(db, anki) == 0

        after = _note(anki, db, cid)
        assert (after["mod"], after["usn"]) == (before["mod"], before["usn"]) == (before["mod"], 7)

    async def test_s4_a_row_that_lost_its_card_link_is_relinked_to_ord_0_at_its_step(
        self,
        caplog,
    ):
        db = _install(_story())
        cid = _minted(db)[EX]
        anki = _conn()
        await _sync(db, anki)
        card_id = _card(anki, db, cid)["id"]
        await _grade_in_tt(cid, 2)
        guid = _row(db, cid).guid
        db.set_anki_ids(guid, _row(db, cid).anki_note_id, {Direction.PRODUCTION: None})

        with caplog.at_level(logging.WARNING):
            await _sync(db, anki)

        assert _row(db, cid).directions[Direction.PRODUCTION].anki_card_id == card_id
        assert _note(anki, db, cid)["flds"] == _expected(db, cid, 1)
        assert "SENTENCE_NOTE_HELD" not in caplog.text

    async def test_s5_cloze_syntax_in_a_stored_row_is_held_and_the_rest_written(
        self,
        caplog,
    ):
        story = _story()
        story["exercises"][0]["steps"][0]["english"] = "He {{is}} here."
        db = SRSDatabase(":memory:")
        minted = {card.unit.disambig_key: cid for cid, card in mint_lesson_cards(db, LANG, story)}
        anki = _conn()
        with caplog.at_level(logging.WARNING):
            await _sync(db, anki)
        assert _row(db, minted[EX]).anki_note_id is None
        assert f"SENTENCE_NOTE_HELD line={EX}" in caplog.text and "cloze syntax" in caplog.text
        assert all(_row(db, c).anki_note_id is not None for k, c in minted.items() if k != EX)


# --------------------------------------------------------------------------
# P1: Anki itself, through the pinned engine
# --------------------------------------------------------------------------


def _connect(path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _visible(html: str) -> str:
    html = re.sub(r"<style.*?</style>", "", html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


@pytest.mark.oracle
async def test_p1_anki_renders_each_kind_of_step_on_one_card(synthetic_collection: SyntheticCollection, tmp_path):
    """Three exercises, one per kind of step (two blanks; a blank inside a word; a question), minted
    by TT's own create path. Check Database is clean, each note is one card, the front hides every
    blank and shows the rest, the back shows them. Control: two cloze numbers ARE two cards."""
    deck = synthetic_collection.deck_name
    steps = [
        CHOICE["steps"][0],  # two blanks
        {"answer": "[Kádto]ng balay.", "english": "That house."},
        CHOICE["steps"][2],  # a question
    ]
    story = _story()
    story["exercises"] = [{**copy.deepcopy(CHOICE), "steps": [s]} for s in steps]
    story["cards"]["items"] = [{"kind": "exercise", "exercise": n, "role": "male-1"} for n in (1, 2, 3)]
    db = SRSDatabase(":memory:")
    mint_lesson_cards(db, LANG, story)
    with _connect(synthetic_collection.path) as conn:
        assert add_sentence_notetype(conn) == "created"
        scm = conn.execute("SELECT scm FROM col").fetchone()[0]
        await AnkiSync(
            _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=OfflineWriter(conn), language_code=LANG
        ).sync_create_new(deck_name=deck, model_name="unused")
        assert conn.execute("SELECT scm FROM col").fetchone()[0] == scm
        nids = [r[0] for r in conn.execute("SELECT id FROM notes ORDER BY id")]
    assert len(nids) == 3

    raw = run_oracle(
        synthetic_collection.path, [{"op": "check_database"}, {"op": "note_ords"}, {"op": "render_cards"}]
    ).raw()
    assert raw["check_database_0"]["ok"] and "Fixed" not in raw["check_database_0"]["report"], raw["check_database_0"]
    ords = raw["note_ords_1"]["ords"]
    assert sorted(ords.values()) == [[0], [0], [0]], ords
    cards = list(raw["render_cards_2"].values())
    fronts = sorted(_visible(c["question"]) for c in cards)
    backs = sorted(_visible(c["answer"]) for c in cards)

    two, joined, question = (
        next(f for f in fronts if "er" in f and "nå" in f),
        next(f for f in fronts if "balay" in f),
        next(f for f in fronts if "Er han hjemme?" in f),
    )
    assert two.count("[...]") == 2 and "Hán" not in two and "hér" not in two and "her der hjemme" in two
    assert re.search(r"\[\.\.\.\]\s*ng balay\.", joined) and "Kádto" not in joined
    assert "[...]" in question and "Nei." not in question
    assert any("Hán er hér nå." in b and "also der" in b for b in backs)
    assert any(re.search(r"Kádto\s*ng balay\.", b) for b in backs)
    assert any("Nei." in b for b in backs)

    # the control, on a copy: number the second blank 2 and Anki makes it a second card
    ctl = tmp_path / "ctl.anki2"
    shutil.copy(synthetic_collection.path, ctl)
    with _connect(ctl) as conn:
        flds = conn.execute("SELECT id, flds FROM notes WHERE flds LIKE '%{{c1::hér}}%'").fetchone()
        conn.execute("UPDATE notes SET flds = ? WHERE id = ?", (flds[1].replace("{{c1::hér}}", "{{c2::hér}}"), flds[0]))
    control = run_oracle(ctl, [{"op": "check_database"}, {"op": "note_ords"}]).raw()["note_ords_1"]["ords"]
    assert sorted(control.values()) == [[0], [0], [0, 1]], control
