"""Course cards reach the deck in the course's order (tunatale-h0q3.43).

TT's own additions go to the very FRONT of the new queue, newest first
(``_next_front_position``, Layers 24/83): right for a word the learner just met,
wrong for a lesson's card list. Measured on the live Cebuano collection
(2026-11-06): DECK gather, every add at ``MIN(due) - slots``. Wolff 1's ~60
cards minted that way would serve in REVERSE (its last sentence first, the
sentences before the words they use), and a later lesson would overtake an
earlier lesson's remainder.

So a course card (``source == "course"``) is written with ``course=True``: the
note is tagged ``tt-course``, and its cards go FIFO. The first course card opens
a region ``COURSE_REGION_GAP`` ahead of every new card in the collection; each
later one goes right after the highest course card still new. The frequency
deck stays behind the course; a word TT adds from a listen still lands ahead of
everything, as before.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.plugins.anki_sync.add_sentence_notetype import add_sentence_notetype
from app.plugins.anki_sync.sync import AnkiSync, OfflineWriter
from app.plugins.anki_sync.sync_writer import COURSE_REGION_GAP, COURSE_TAG, MINED_TAG_PREFIX
from app.srs.database import SRSDatabase
from app.srs.sentence_card import SentenceCard
from tests._helpers.anki_sync_create_new import FakeReader, _make_dual_collection_conn
from tests._helpers.col_crt import col_crt_of


def _make_db() -> SRSDatabase:
    return SRSDatabase(":memory:")


def _seed_new_card(conn, nid: int, due: int, *, card_type: int = 0) -> None:
    conn.execute(
        "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
        "VALUES (?, ?, 1000002, 0, 0, '', 'x', 'x', 0, 0, '')",
        (nid, f"seed{nid}"),
    )
    conn.execute(
        "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, factor, reps, lapses, left, "
        "odue, odid, flags, data) VALUES (?, ?, 12345, 0, 0, 0, ?, ?, ?, 0, 0, 0, 0, 0, 0, 0, 0, '')",
        (nid * 10, nid, card_type, card_type, due),
    )
    conn.commit()


def _dues(conn, nid: int) -> list[int]:
    return [r["due"] for r in conn.execute("SELECT due FROM cards WHERE nid = ? ORDER BY ord", (nid,))]


def _tags(conn, nid: int) -> str:
    return conn.execute("SELECT tags FROM notes WHERE id = ?", (nid,)).fetchone()["tags"]


def _cloze(writer: OfflineWriter, text: str, *, course: bool) -> int:
    return writer.create_cloze_note("0. Slovene", text, language_code="no", course=course)


class TestWriterCoursePosition:
    def test_the_first_course_card_opens_a_region_ahead_of_every_new_card(self):
        conn = _make_dual_collection_conn()
        _seed_new_card(conn, 1, 5)
        _seed_new_card(conn, 2, -40)
        nid = _cloze(OfflineWriter(conn), "{{c1::Hei}}!", course=True)
        assert _dues(conn, nid) == [-40 - COURSE_REGION_GAP]
        assert COURSE_REGION_GAP == 100_000

    def test_course_cards_follow_each_other_first_in_first_out(self):
        conn = _make_dual_collection_conn()
        _seed_new_card(conn, 1, 5)
        writer = OfflineWriter(conn)
        a = _cloze(writer, "{{c1::En}}", course=True)
        b = _cloze(writer, "{{c1::To}}", course=True)
        c = _cloze(writer, "{{c1::Tre}}", course=True)
        first = 5 - COURSE_REGION_GAP
        assert [_dues(conn, n) for n in (a, b, c)] == [[first], [first + 1], [first + 2]]

    def test_a_course_vocab_note_keeps_its_templates_contiguous_and_in_order(self):
        conn = _make_dual_collection_conn()
        _seed_new_card(conn, 1, 5)
        writer = OfflineWriter(conn)
        a = _cloze(writer, "{{c1::En}}", course=True)
        word = writer.create_note(
            "0. Slovene",
            "Slovene Vocabulary",
            {"Slovene": "takk", "English": "thanks"},
            ["tunatale"],
            language_code="no",
            course=True,
        )
        base = _dues(conn, a)[0]
        assert _dues(conn, word) == [base + 1, base + 2]

    def test_a_front_add_still_goes_ahead_of_the_course(self):
        conn = _make_dual_collection_conn()
        _seed_new_card(conn, 1, 5)
        writer = OfflineWriter(conn)
        course = _cloze(writer, "{{c1::En}}", course=True)
        front = _cloze(writer, "{{c1::ord}}", course=False)
        assert _dues(conn, front)[0] < _dues(conn, course)[0]

    def test_a_later_course_card_is_not_overtaken_by_a_front_add_between(self):
        """Lesson 2's cards go behind lesson 1's remainder, whatever was added in between."""
        conn = _make_dual_collection_conn()
        _seed_new_card(conn, 1, 5)
        writer = OfflineWriter(conn)
        a = _cloze(writer, "{{c1::En}}", course=True)
        _cloze(writer, "{{c1::ord}}", course=False)
        b = _cloze(writer, "{{c1::To}}", course=True)
        assert _dues(conn, b) == [_dues(conn, a)[0] + 1]

    def test_only_new_course_cards_anchor_the_next_one(self):
        """A course card already studied is not in the queue; the next course card starts a fresh region."""
        conn = _make_dual_collection_conn()
        _seed_new_card(conn, 1, 5)
        writer = OfflineWriter(conn)
        a = _cloze(writer, "{{c1::En}}", course=True)
        conn.execute("UPDATE cards SET type = 2, queue = 2, due = 30 WHERE nid = ?", (a,))
        _seed_new_card(conn, 2, -7)
        b = _cloze(writer, "{{c1::To}}", course=True)
        assert _dues(conn, b) == [-7 - COURSE_REGION_GAP]

    def test_course_notes_carry_the_course_tag_and_others_do_not(self):
        conn = _make_dual_collection_conn()
        writer = OfflineWriter(conn)
        course = _cloze(writer, "{{c1::En}}", course=True)
        other = _cloze(writer, "{{c1::ord}}", course=False)
        assert COURSE_TAG == "tt-course"
        assert f" {COURSE_TAG} " in _tags(conn, course)
        assert COURSE_TAG not in _tags(conn, other)

    def test_the_course_tag_alone_is_not_added_twice(self):
        conn = _make_dual_collection_conn()
        nid = OfflineWriter(conn).create_cloze_note(
            "0. Slovene", "{{c1::En}}", tags=["tunatale", COURSE_TAG], language_code="no", course=True
        )
        assert _tags(conn, nid).split() == ["tunatale", COURSE_TAG]

    def test_under_highest_position_gather_the_course_runs_downward(self):
        """Descending gather serves the highest position first, so FIFO means each later card one LOWER."""
        conn = _make_dual_collection_conn()
        _seed_new_card(conn, 1, 5)
        writer = OfflineWriter(conn, gather_descending=True)
        a = _cloze(writer, "{{c1::En}}", course=True)
        b = _cloze(writer, "{{c1::To}}", course=True)
        assert _dues(conn, a) == [5 + COURSE_REGION_GAP]
        assert _dues(conn, b) == [5 + COURSE_REGION_GAP - 1]

    def _sentence_note(self, writer, conn, *, front_ords):
        add_sentence_notetype(conn)
        return writer.create_sentence_note(
            "0. Slovene", ["x"] * 5, [1, 2, 0], guid="g", tags=[], course=True, front_ords=front_ords
        )

    def test_a_front_ord_on_a_course_note_goes_ahead_of_everything(self):
        """A blank mined on a course line (tunatale-h0q3.52): its card is a TT addition, at the front."""
        conn = _make_dual_collection_conn()
        _seed_new_card(conn, 1, 5)
        nid = self._sentence_note(OfflineWriter(conn), conn, front_ords=[2])
        course_base = 5 - COURSE_REGION_GAP
        assert _dues(conn, nid) == [course_base + 1, course_base, course_base - 1]  # ords 0, 1, 2
        assert f" {COURSE_TAG} " in _tags(conn, nid)

    def test_a_front_ord_under_highest_position_gather_goes_above_everything(self):
        conn = _make_dual_collection_conn()
        _seed_new_card(conn, 1, 5)
        nid = self._sentence_note(OfflineWriter(conn, gather_descending=True), conn, front_ords=[2])
        course_base = 5 + COURSE_REGION_GAP  # the region opens above every new card
        assert _dues(conn, nid) == [course_base + 1, course_base, course_base + 2]  # ord 2 highest: served first

    # A front-placed card on a course note is tagged ``tt-mined-c<N>`` (owner, 2026-11-10), so it
    # never anchors the course: the course would otherwise follow it through ordinary new-card
    # positions once it is the only course-note card still new (Fable's audit of PR #415).

    def test_a_front_ord_tags_the_note_with_its_cloze_number(self):
        conn = _make_dual_collection_conn()
        nid = self._sentence_note(OfflineWriter(conn), conn, front_ords=[2])
        assert MINED_TAG_PREFIX == "tt-mined-c"
        assert _tags(conn, nid).split() == [COURSE_TAG, "tt-mined-c3"]

    def test_no_front_ord_no_mined_tag(self):
        conn = _make_dual_collection_conn()
        nid = self._sentence_note(OfflineWriter(conn), conn, front_ords=[])
        assert _tags(conn, nid).split() == [COURSE_TAG]

    # Only ``tt-mined-c<N>`` as TT writes it (N = 1, 2, ... with no leading zero) is TT's tag.
    # ``int()`` on any tag with the prefix raised ValueError out of ``rewrite_sentence_note`` for a
    # hand-made ``tt-mined-check`` and stopped the sync (probed 2026-11-10, re-audit of PR #415);
    # the same prefix test also deleted such a tag whenever the mined set changed.

    @pytest.mark.parametrize(
        "foreign", ["tt-mined-check", "tt-mined-c", "tt-mined-c3x", "tt-mined-c0", "tt-mined-c03", "leech"]
    )
    def test_a_tag_that_only_looks_mined_is_left_alone(self, foreign):
        conn = _make_dual_collection_conn()
        # The rewrite drops a card, and a dropped card is a grave (anki-sync.md § graves).
        conn.execute(
            "CREATE TABLE graves (oid INTEGER NOT NULL, type INTEGER NOT NULL, usn INTEGER NOT NULL, "
            "PRIMARY KEY (oid, type))"
        )
        writer = OfflineWriter(conn)
        nid = self._sentence_note(writer, conn, front_ords=[2])
        conn.execute("UPDATE notes SET tags = ? WHERE id = ?", (f" {COURSE_TAG} tt-mined-c3 {foreign} ", nid))
        # The mined blank (ord 2) leaves the line: its card and its tag go, the learner's tag stays.
        assert writer.rewrite_sentence_note(nid, ["x"] * 5, [1, 0], course=True)
        assert sorted(_tags(conn, nid).split()) == sorted([COURSE_TAG, foreign])

    @pytest.mark.parametrize("foreign", ["tt-mined-check", "tt-mined-c03", "leech"])
    def test_a_tag_that_only_looks_mined_does_not_stop_a_new_mined_tag(self, foreign):
        conn = _make_dual_collection_conn()
        writer = OfflineWriter(conn)
        nid = self._sentence_note(writer, conn, front_ords=[])
        conn.execute("UPDATE notes SET tags = ? WHERE id = ?", (f" {COURSE_TAG} {foreign} ", nid))
        assert writer.rewrite_sentence_note(nid, ["x"] * 5, [1, 2, 0, 3], course=True, front_ords=[3])
        assert sorted(_tags(conn, nid).split()) == sorted([COURSE_TAG, foreign, "tt-mined-c4"])

    def _learn(self, conn, nid, ords):
        conn.execute(
            f"UPDATE cards SET type = 2, queue = 2 WHERE nid = ? AND ord IN ({','.join('?' * len(ords))})",
            (nid, *ords),
        )

    def test_a_mined_card_left_new_does_not_anchor_the_course(self):
        conn = _make_dual_collection_conn()
        _seed_new_card(conn, 1, 5)
        writer = OfflineWriter(conn)
        nid = self._sentence_note(writer, conn, front_ords=[2])
        mined_due = _dues(conn, nid)[2]
        assert mined_due == 5 - COURSE_REGION_GAP - 1
        self._learn(conn, nid, [0, 1])
        nxt = _cloze(writer, "{{c1::Neste}}", course=True)
        assert _dues(conn, nxt) == [mined_due - COURSE_REGION_GAP]

    def test_a_mined_card_left_new_does_not_anchor_the_course_under_highest_position(self):
        conn = _make_dual_collection_conn()
        _seed_new_card(conn, 1, 5)
        writer = OfflineWriter(conn, gather_descending=True)
        nid = self._sentence_note(writer, conn, front_ords=[2])
        mined_due = _dues(conn, nid)[2]
        assert mined_due == 5 + COURSE_REGION_GAP + 2
        self._learn(conn, nid, [0, 1])
        nxt = _cloze(writer, "{{c1::Neste}}", course=True)
        assert _dues(conn, nxt) == [mined_due + COURSE_REGION_GAP]

    def test_the_lines_new_course_cards_still_anchor_the_next_course_card(self):
        conn = _make_dual_collection_conn()
        _seed_new_card(conn, 1, 5)
        writer = OfflineWriter(conn)
        nid = self._sentence_note(writer, conn, front_ords=[2])
        nxt = _cloze(writer, "{{c1::Neste}}", course=True)
        assert _dues(conn, nxt) == [max(_dues(conn, nid)) + 1]

    def test_an_empty_collection_opens_the_region_from_position_one(self):
        conn = _make_dual_collection_conn()
        nid = _cloze(OfflineWriter(conn), "{{c1::En}}", course=True)
        assert _dues(conn, nid) == [1 - COURSE_REGION_GAP]


def _course_sentence(line: int, text: str) -> SentenceCard:
    return SentenceCard(
        lesson_id="test-01",
        line_index=line,
        speaker="Kari",
        text=text,
        spoken=text,
        english="-",
        glosses=(),
    )


class TestSyncCreateNewCourse:
    async def test_course_cards_are_created_in_mint_order_behind_each_other(self):
        db = _make_db()
        for line, text in [(1, "Hei!"), (2, "Hvordan går det?"), (3, "Bra, takk.")]:
            db.add_collocation(replace(_course_sentence(line, text).unit(), source="course"), language_code="no")
        conn = _make_dual_collection_conn()
        add_sentence_notetype(conn)
        _seed_new_card(conn, 1, 5)
        await AnkiSync(
            _anki_col_crt=col_crt_of(conn), db=db, _reader=FakeReader(), _writer=OfflineWriter(conn)
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        rows = conn.execute(
            "SELECT n.flds, c.due FROM notes n JOIN cards c ON c.nid = n.id WHERE n.tags LIKE ? ORDER BY c.due",
            (f"% {COURSE_TAG} %",),
        ).fetchall()
        firsts = [r["flds"] for r in rows]
        assert ["Hei!" in firsts[0], "Hvordan" in firsts[1], "Bra, takk" in firsts[2]] == [True, True, True]
        assert [r["due"] for r in rows] == [5 - COURSE_REGION_GAP + i for i in range(3)]

    async def test_a_word_listed_before_a_sentence_reaches_the_deck_before_it(self):
        """n+1: a lesson lists the words a sentence uses before the sentence. A line is minted
        as one note when the mint reaches its FIRST row, so a word between two of its rows (or
        before it) keeps its place: word, the line's cards, then the next word."""
        from app.models.syntactic_unit import SyntacticUnit

        db = _make_db()
        base = _course_sentence(1, "Hei, Kari!")
        blank = base.with_blank((0, 3), "hi")

        def word(text):
            return SyntacticUnit(text=text, translation="-", word_count=1, difficulty=1, source="course", lemma=text)

        for unit in (word("hei"), blank.unit(), base.unit(), word("takk")):
            db.add_collocation(replace(unit, source="course"), language_code="no")
        with db._get_conn() as c:
            c.execute("UPDATE collocations SET created_at = '2026-11-09 10:00:00'")
        conn = _make_dual_collection_conn()
        add_sentence_notetype(conn)
        await AnkiSync(
            _anki_col_crt=col_crt_of(conn), db=db, _reader=FakeReader(), _writer=OfflineWriter(conn)
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        rows = conn.execute(
            "SELECT n.sfld, c.ord FROM notes n JOIN cards c ON c.nid = n.id ORDER BY c.due, c.ord"
        ).fetchall()
        # A vocab note brings two cards (recognition, production); the line, its blank (ord 1)
        # then its whole card (ord 0).
        assert [(r["sfld"].split("::")[0][:6], r["ord"]) for r in rows] == [
            ("hei", 0),
            ("hei", 1),
            ("{{c1", 1),
            ("{{c1", 0),
            ("takk", 0),
            ("takk", 1),
        ]

    async def test_a_course_word_is_a_course_note(self):
        db = _make_db()
        from app.models.syntactic_unit import SyntacticUnit

        db.add_collocation(
            SyntacticUnit(text="takk", translation="thanks", word_count=1, difficulty=1, source="course", lemma="takk"),
            language_code="no",
        )
        conn = _make_dual_collection_conn()
        await AnkiSync(
            _anki_col_crt=col_crt_of(conn), db=db, _reader=FakeReader(), _writer=OfflineWriter(conn)
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        (note,) = conn.execute("SELECT id, tags FROM notes").fetchall()
        assert COURSE_TAG in note["tags"].split()
        assert _dues(conn, note["id"]) == [1 - COURSE_REGION_GAP, 2 - COURSE_REGION_GAP]

    async def test_a_non_course_word_is_not(self):
        db = _make_db()
        from app.models.syntactic_unit import SyntacticUnit

        db.add_collocation(
            SyntacticUnit(text="takk", translation="thanks", word_count=1, difficulty=1, source="llm", lemma="takk"),
            language_code="no",
        )
        conn = _make_dual_collection_conn()
        await AnkiSync(
            _anki_col_crt=col_crt_of(conn), db=db, _reader=FakeReader(), _writer=OfflineWriter(conn)
        ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")
        (note,) = conn.execute("SELECT tags FROM notes").fetchall()
        assert COURSE_TAG not in note["tags"].split()


# --- a blank mined on a list line before its lesson is studied (tunatale-h0q3.66, finding M3) ---
#
# The mined blank makes the line's note first, untagged and at the front. At study the list's
# cards join it in a fresh course region. The note must then carry ``tt-course``, or
# ``_next_course_position`` cannot see those cards and the next lesson opens another region
# 100,000 positions ahead of them. It must also tag the mined card ``tt-mined-c<N>``: with the
# course tag alone, the mined card (due 4) counts as a course card and the next lesson lands
# behind it, tied with the frequency deck. Probed 2026-11-20 (briefs/findings-sentence-mining-
# m3-probe-2026-11-20.py), each candidate fix emulated by hand.

_LINE = SentenceCard(
    lesson_id="test-01",
    line_index=2,
    speaker="Per",
    text="Jeg tar en kaffe, takk.",
    spoken="Jeg tar en kaffe, takk.",
    english="I'll have a coffee, thanks.",
    glosses=(),
)
_MINED = _LINE.with_blank((4, 7), "take(s)")  # "tar"; unit() source is "user"
_LIST_BLANK = _LINE.with_blank((11, 16), "coffee")  # "kaffe"
_NEXT_LESSON = SentenceCard(
    lesson_id="test-02",
    line_index=1,
    speaker="Kari",
    text="Hva koster det?",
    spoken="Hva koster det?",
    english="What does it cost?",
    glosses=(),
)


def _as_course(card: SentenceCard):
    return replace(card.unit(), source="course")


_LATE = _LINE.with_blank((18, 22), "thanks")  # "takk": a list card that joins the line after a mined one
_FREQUENCY_DUE = 5  # the frequency deck's next new card (``_seed_new_card``)
_ORDERS = {
    "study_first": lambda study: [study, [_MINED.unit()]],
    "mined_first": lambda study: [[_MINED.unit()], study],
    # The normal order, then a course card placed later (a list blank turned back on in Grade, or
    # one a lesson correction adds): the writer placed course cards on a note holding a mined card.
    "study_mined_then_course": lambda study: [study, [_MINED.unit()], [_as_course(_LATE)]],
}


class TestMinedBeforeStudy:
    @staticmethod
    async def _run(order: str) -> dict:
        from app.common.guid import compute_guid
        from app.models.srs_item import Direction

        db = _make_db()
        conn = _make_dual_collection_conn()
        conn.execute(
            "CREATE TABLE IF NOT EXISTS graves (oid INTEGER NOT NULL, type INTEGER NOT NULL, "
            "usn INTEGER NOT NULL, PRIMARY KEY (oid, type))"
        )
        add_sentence_notetype(conn)
        _seed_new_card(conn, 1, _FREQUENCY_DUE)

        async def sync():
            await AnkiSync(
                _anki_col_crt=col_crt_of(conn),
                db=db,
                _reader=FakeReader(),
                _writer=OfflineWriter(conn),
                language_code="no",
            ).sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        def row(unit):
            return db.get_collocation_by_guid(compute_guid(unit.text, "no", unit.disambig_key))

        def due(unit):
            cid = row(unit).directions[Direction.PRODUCTION].anki_card_id
            return conn.execute("SELECT due, ord FROM cards WHERE id = ?", (cid,)).fetchone()

        study = [_as_course(_LIST_BLANK), _as_course(_LINE)]
        for units in _ORDERS[order](study):
            for unit in units:
                assert db.add_collocation(unit, "no")
            await sync()
        assert db.add_collocation(_as_course(_NEXT_LESSON), "no")
        await sync()
        return {
            "tags": _tags(conn, row(_MINED.unit()).anki_note_id).split(),
            "line_notes": {row(u).anki_note_id for u in [_MINED.unit(), *study]},
            "mined_ord": due(_MINED.unit())["ord"],
            "mined_due": due(_MINED.unit())["due"],
            "lesson1": [due(u)["due"] for u in study],
            "lesson2": due(_as_course(_NEXT_LESSON))["due"],
            "twice": conn.execute("SELECT nid, ord FROM cards GROUP BY nid, ord HAVING COUNT(*) > 1").fetchall(),
            "cards": conn.execute(
                "SELECT COUNT(*) FROM cards WHERE nid = ?", (row(_MINED.unit()).anki_note_id,)
            ).fetchone()[0],
        }

    @pytest.mark.parametrize("order", list(_ORDERS))
    async def test_the_line_note_is_a_course_note_with_its_mined_card_tagged(self, order):
        got = await self._run(order)
        assert len(got["line_notes"]) == 1 and None not in got["line_notes"]  # M2: one note, nothing held
        assert COURSE_TAG in got["tags"]
        assert f"{MINED_TAG_PREFIX}{got['mined_ord'] + 1}" in got["tags"]

    @pytest.mark.parametrize("order", list(_ORDERS))
    async def test_no_card_is_written_twice(self, order):
        """Review F1: the held mined ord was inserted again on every course placement. Anki's Check
        Database deletes the copy (it keeps the lower id) while TT relinks the row to it."""
        got = await self._run(order)
        assert [tuple(r) for r in got["twice"]] == []
        assert got["cards"] == (4 if order == "study_mined_then_course" else 3)

    @pytest.mark.parametrize("order", list(_ORDERS))
    async def test_this_lessons_course_cards_open_a_region_ahead_of_the_frequency_deck(self, order):
        """Review F2: the design's row (fix: tt-course + tt-mined-c<N>). The mined card is not the
        course's anchor, so lesson 1's cards are not placed level with the frequency deck."""
        got = await self._run(order)
        assert max(got["lesson1"]) < _FREQUENCY_DUE, got
        assert got["lesson1"] == [got["lesson1"][0], got["lesson1"][0] + 1], got

    @pytest.mark.parametrize("order", list(_ORDERS))
    async def test_the_next_lesson_lands_right_behind_this_lessons_course_cards(self, order):
        got = await self._run(order)
        expected = max(got["lesson1"]) + (2 if order == "study_mined_then_course" else 1)  # behind takk too
        assert got["lesson2"] == expected, got
