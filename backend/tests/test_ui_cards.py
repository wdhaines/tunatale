"""UI label cards: the catalog's missing words, brought in a few a day (tunatale-xqqz.4, part 2).

Owner decisions 12-05 (findings-xqqz3-ui-label-cards-2026-12.md): card every word the phone
shows (27 notes), move the 6 base-list words that wait deep in the queue up, "a few a day"
(3, design-xqqz4 § the card half), spread by the 625 rule with opposite pairs on different
days. Cards go through the ordinary creation path, tagged, in the shared new-card budget.
"""

from __future__ import annotations

import itertools
import json
from datetime import UTC, date, datetime, timedelta

from app.cards.field_map import upos_for_disambig
from app.common.guid import compute_guid
from app.languages import get_ui_cards_path, get_ui_catalog_path
from app.models.srs_item import Direction, DirectionState, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.sync import AnkiSync
from app.plugins.anki_sync.sync_writer import OfflineWriter
from app.srs import base_list
from app.srs.database import SRSDatabase
from app.srs.ui_cards import PER_DAY, UI_SOURCE, UI_TAG, UiCard, load_ui_cards, release_ui_cards
from app.srs.ui_switch import CardKey, label_gates
from tests._helpers.anki_sync_create_new import FakeReader, _make_dual_collection_conn
from tests._helpers.col_crt import col_crt_of
from tests.test_ui_switch import FORMS_WITH_CARDS

LANG = "ceb"
DAY = date(2026, 12, 7)
OPPOSITES = [{"lisod", "sayon"}, {"pangutana", "tubag"}, {"padayon", "palong"}, {"siga", "palong"}]


def _cards() -> list[UiCard]:
    return load_ui_cards(get_ui_cards_path(LANG))


def _days(cards: list[UiCard]) -> list[list[UiCard]]:
    return [cards[i : i + PER_DAY] for i in range(0, len(cards), PER_DAY)]


def _serve_order(day: list[UiCard]) -> list[UiCard]:
    """The order a day's cards reach the learner: each lands ahead of the one before it.

    Moves land at release, adds at the mint later in the same sync, so the adds come
    first, newest first. TestReleasePhase pins this against a real collection.
    """
    adds = [c for c in day if c.planned == "new"]
    moves = [c for c in day if c.planned == "queued"]
    return adds[::-1] + moves[::-1]


class TestUiCardsData:
    def test_the_plan_is_146_new_notes_and_8_moves(self):
        """27 new notes on 12-05, pass 4's six, pass 5's 62, pass 6's three, pass 7's 26 and pass 8's nine (tunatale-xqqz.8/.10, owner 12-07).

        Review 12-07 (tunatale-hc0x): pass 7's dautan became a move of the base list's daotan (R1), and
        galamiton 'device' got the row the owner's "add all 9" gives a cardless gate (R5). The review of
        PR #527 found pass 5's limpiyo the same case as dautan: a move of the base list's limpyo (N1).
        gradePage.held (tunatale-oj7x, 2026-12-11) adds hulat 'wait', the one word it gates on with no card.
        The 13 changed forms the labels showed on 12-22 (tunatale-pep4) get a card each.
        """
        cards = _cards()
        assert sum(c.planned == "new" for c in cards) == 146
        assert sorted(c.text for c in cards if c.planned == "queued") == [
            "daotan",
            "limpyo",
            "lisod",
            "paminaw",
            "pangutana",
            "sayon",
            "tibuok",
            "tubag",
        ]
        assert len({c.key for c in cards}) == len(cards)

    def test_no_day_serves_two_neighbours_of_one_category(self):
        for day in _days(_cards()):
            served = _serve_order(day)
            assert all(a.category != b.category for a, b in itertools.pairwise(served)), [c.text for c in served]

    def test_opposite_pairs_land_on_different_days(self):
        for day in _days(_cards()):
            texts = {c.text for c in day}
            assert all(len(pair & texts) < 2 for pair in OPPOSITES), texts

    def test_within_a_day_adds_come_before_moves(self):
        for day in _days(_cards()):
            kinds = [c.planned for c in day]
            assert kinds == sorted(kinds, key=lambda k: k != "new"), kinds

    def test_the_form_cards_come_next_not_last(self):
        """tunatale-pep4: 48 rows were out on 12-22. The forms' labels went back to English, so their
        cards follow at once (five days), not after the 93 rows still waiting (a month)."""
        texts = [c.text for c in _cards()]
        assert texts[47] == "gihapon"
        days = [set(texts[i : i + PER_DAY]) for i in range(48, 63, PER_DAY)]
        assert {"nahibal-an", "niini", "nakit-an"} == days[0]
        assert set().union(*days) >= FORMS_WITH_CARDS
        for pair in ({"gradohan", "gigradohan"}, {"makit-i", "nakit-an"}):
            assert all(len(pair & day) < 2 for day in days), pair

    def test_every_card_gates_a_label_that_stays(self):
        catalog = json.loads(get_ui_catalog_path(LANG).read_text(encoding="utf-8"))
        gates = {gate for key, entry in catalog["messages"].items() for gate in label_gates(entry)}
        for card in _cards():
            assert CardKey(card.text.casefold(), card.disambig) in gates, card

    def test_no_row_respells_a_base_list_word(self):
        """Review R1 and N2: rows dautan and limpiyo would have minted a second 'bad' and 'clean' beside
        the deck's waiting daotan and limpyo. A row must take the base list's spelling, so the release
        moves the waiting card instead of adding a duplicate."""
        assert _respelled(_cards()) == []

    def test_the_respelling_check_folds_spelling_and_not_case(self):
        """Folded: o/u, e/i, iy/y, uw/w, hyphen, case. compute_guid casefolds, so a row 'agosto' moves
        the base list's Agosto (card 454) and is no respelling; 'nobiyembre' would add a second November."""
        planted = [
            UiCard("agosto", "", "August", "noun", "queued"),
            UiCard("nobiyembre", "", "November", "noun", "new"),
        ]
        assert _respelled(planted) == [("nobiyembre", "Nobyembre")]

    def test_words_the_phone_never_shows_get_no_card(self):
        texts = {c.text for c in _cards()}
        assert not texts & {"patingog", "bahin", "laktaw"}


def _respell_fold(word: str) -> str:
    word = word.casefold().replace("iy", "y").replace("uw", "w").replace("-", "")
    return word.replace("o", "u").replace("e", "i")


def _respelled(cards: list[UiCard]) -> list[tuple[str, str]]:
    """Rows that fold onto a base-list word spelled differently (case aside)."""
    tsv = get_ui_cards_path(LANG).with_name("base625.tsv").read_text(encoding="utf-8").splitlines()
    base = {_respell_fold(w.text): w.text for w in base_list.load_base_list(tsv)}
    return [
        (c.text, base[_respell_fold(c.text)])
        for c in cards
        if _respell_fold(c.text) in base and base[_respell_fold(c.text)].casefold() != c.text.casefold()
    ]


# ── the release, TT side ──────────────────────────────────────────────────────

THREE = [
    UiCard("usab", "", "again", "adv", "new"),
    UiCard("human", "finished, done", "finished, done", "adj", "new"),
    UiCard("lisod", "", "difficult", "adj", "queued"),
    UiCard("sa dili pa", "", "before", "phrase", "new"),
    UiCard("basa", "read", "read", "verb", "new"),
]


def _db() -> SRSDatabase:
    return SRSDatabase(":memory:")


def _base_word(db: SRSDatabase, text: str, english: str, rank: int = 400) -> None:
    base_list.mint_base_words(
        db, [base_list.BaseWord(rank, "adj", english, text, "reviewed")], language_code=LANG, list_name="625"
    )


def _item(db: SRSDatabase, text: str, disambig: str = ""):
    return db.get_collocation_by_guid(compute_guid(text, LANG, disambig))


def _id(db: SRSDatabase, text: str, disambig: str = "") -> int:
    return db.get_collocation_id_by_guid(compute_guid(text, LANG, disambig))


class TestRelease:
    def test_first_day_adds_three_new_cards_on_the_ordinary_path(self):
        db = _db()
        out = release_ui_cards(db, THREE[:2] + THREE[3:], language_code=LANG, today=DAY)
        assert out.added == ["usab|", "human|finished, done", "sa dili pa|"]
        for text, disambig in [("usab", ""), ("human", "finished, done"), ("sa dili pa", "")]:
            item = _item(db, text, disambig)
            assert item.syntactic_unit.source == UI_SOURCE
            assert item.anki_note_id is None
            assert {d: ds.state for d, ds in item.directions.items()} == {
                Direction.RECOGNITION: SRSState.NEW,
                Direction.PRODUCTION: SRSState.NEW,
            }
        assert _item(db, "basa", "read") is None  # the fourth waits for tomorrow

    def test_the_switch_rule_finds_each_card_by_its_lemma_or_phrase(self):
        db = _db()
        _base_word(db, "basa", "wet")  # the deck's basà: never the Read toggle's card
        release_ui_cards(db, THREE[3:], language_code=LANG, today=DAY)
        found = db.ui_word_cards([("sa dili pa", ""), ("basa", "read"), ("basa", "")])
        assert found[("sa dili pa", "")] == [_id(db, "sa dili pa")]
        assert found[("basa", "read")] == [_id(db, "basa", "read")]
        assert found[("basa", "")] == [_id(db, "basa")]

    def test_a_form_card_is_keyed_by_the_form(self):
        """tunatale-pep4: its lemma is its own spelling, so it never answers for the root's card."""
        db = _db()
        form = UiCard("nahibal-an", "", "known, found out", "verb", "new")
        release_ui_cards(db, [form], language_code=LANG, today=DAY)
        found = db.ui_word_cards([("nahibal-an", ""), ("hibalo", "")])
        assert found == {("nahibal-an", ""): [_id(db, "nahibal-an")], ("hibalo", ""): []}

    def test_a_sense_card_starts_with_its_understand_side_live(self):
        """ocv3 suspends a second sense's recognition; that would keep Read English forever."""
        db = _db()
        _base_word(db, "basa", "wet")
        release_ui_cards(db, [THREE[4]], language_code=LANG, today=DAY)
        assert _item(db, "basa", "read").directions[Direction.RECOGNITION].state == SRSState.NEW

    def test_three_a_day_then_three_the_next(self):
        db = _db()
        cards = [UiCard(f"w{i}", "", f"e{i}", "noun", "new") for i in range(7)]
        assert len(release_ui_cards(db, cards, language_code=LANG, today=DAY).added) == 3
        assert release_ui_cards(db, cards, language_code=LANG, today=DAY).added == []
        assert release_ui_cards(db, cards, language_code=LANG, today=DAY + timedelta(days=1)).added == [
            "w3|",
            "w4|",
            "w5|",
        ]

    def test_a_waiting_base_list_card_is_moved_and_leaves_the_list(self):
        db = _db()
        _base_word(db, "lisod", "difficult")
        out = release_ui_cards(db, [THREE[2]], language_code=LANG, today=DAY)
        item = _item(db, "lisod")
        assert out.moved == [_id(db, "lisod")]
        # The list's --position owns only its own cards: this one keeps the front.
        assert item.syntactic_unit.source == UI_SOURCE
        words = [base_list.BaseWord(400, "adj", "difficult", "lisod", "reviewed")]
        assert list(base_list._waiting_slots(db, words, LANG)) == []

    def test_a_move_spends_the_days_budget(self):
        db = _db()
        _base_word(db, "lisod", "difficult")
        out = release_ui_cards(db, THREE, language_code=LANG, today=DAY)
        assert out.added == ["usab|", "human|finished, done"]
        assert len(out.moved) == 1

    def test_a_card_already_studied_is_left_alone_and_costs_nothing(self):
        db = _db()
        _base_word(db, "lisod", "difficult")
        db.update_direction_by_id(
            _id(db, "lisod"),
            Direction.RECOGNITION,
            DirectionState(
                direction=Direction.RECOGNITION, state=SRSState.REVIEW, due_at=datetime.now(UTC), stability=3.0, reps=4
            ),
        )
        dry = release_ui_cards(db, [THREE[2]], language_code=LANG, today=DAY, dry_run=True)
        assert dry.present == ["lisod|"]
        assert db.ui_cards_released() == {}
        out = release_ui_cards(db, [THREE[2], *THREE[:2], THREE[3]], language_code=LANG, today=DAY)
        assert out.present == ["lisod|"]
        assert out.moved == []
        assert out.added == ["usab|", "human|finished, done", "sa dili pa|"]
        assert _item(db, "lisod").syntactic_unit.source == base_list.SOURCE
        # Recorded: tomorrow does not look at it again.
        assert release_ui_cards(db, [THREE[2]], language_code=LANG, today=DAY + timedelta(days=1)).present == []

    def test_a_waiting_card_from_elsewhere_moves_but_keeps_its_source(self):
        db = _db()
        db.add_collocation(
            SyntacticUnit(text="usab", translation="again", word_count=1, difficulty=1, source="user"), LANG
        )
        out = release_ui_cards(db, [THREE[0]], language_code=LANG, today=DAY)
        assert out.moved == [_id(db, "usab")]
        assert _item(db, "usab").syntactic_unit.source == "user"

    def test_a_dry_run_writes_nothing(self):
        db = _db()
        _base_word(db, "lisod", "difficult")
        out = release_ui_cards(db, THREE, language_code=LANG, today=DAY, dry_run=True)
        assert out.added == ["usab|", "human|finished, done"]
        assert _item(db, "usab") is None
        assert _item(db, "lisod").syntactic_unit.source == base_list.SOURCE
        assert release_ui_cards(db, THREE, language_code=LANG, today=DAY).added == ["usab|", "human|finished, done"]


# ── the release phase against a collection ────────────────────────────────────


def _link_waiting_card(db: SRSDatabase, conn, text: str, nid: int, due: int) -> int:
    """A base-list word minted long ago: its note and both cards wait deep in the new queue."""
    _base_word(db, text, "difficult")
    conn.execute(
        "INSERT INTO notes (id, guid, mid, mod, usn, tags, flds, sfld, csum, flags, data) "
        "VALUES (?, ?, 1000001, 0, 0, ' tunatale ', ?, ?, 0, 0, '')",
        (nid, f"g-{text}", text, text),
    )
    for ord_ in (0, 1):
        conn.execute(
            "INSERT INTO cards (id, nid, did, ord, mod, usn, type, queue, due, ivl, factor, reps, lapses, left,"
            " odue, odid, flags, data) VALUES (?, ?, 12345, ?, 0, 0, 0, 0, ?, 0, 0, 0, 0, 0, 0, 0, 0, '')",
            (nid * 10 + ord_, nid, ord_, due + ord_),
        )
    conn.commit()
    item = _item(db, text)
    db.set_anki_ids(item.guid, nid, {Direction.RECOGNITION: nid * 10, Direction.PRODUCTION: nid * 10 + 1})
    return nid * 10


def _sync(db: SRSDatabase, conn) -> AnkiSync:
    return AnkiSync(
        _anki_col_crt=col_crt_of(conn), db=db, _reader=FakeReader(), _writer=OfflineWriter(conn), language_code=LANG
    )


class TestReleasePhase:
    async def test_a_day_reaches_the_learner_in_the_planned_serve_order(self):
        db = _db()
        conn = _make_dual_collection_conn()
        conn.execute("UPDATE col SET usn = 77")
        # Other waiting cards: the front is below them all.
        lisod_card = _link_waiting_card(db, conn, "lisod", 501, due=1_000_800)
        _link_waiting_card(db, conn, "tubag", 502, due=5)
        sync = _sync(db, conn)

        day = [THREE[0], THREE[1], THREE[2]]  # add, add, move
        report = sync.release_ui_cards(cards=day)
        assert len(report.moved) == 1
        await sync.sync_create_new(deck_name="0. Slovene", model_name="Slovene Vocabulary")

        rows = conn.execute(
            "SELECT n.sfld, c.due FROM cards c JOIN notes n ON n.id = c.nid WHERE c.ord = 0 AND c.type = 0 ORDER BY c.due"
        ).fetchall()
        served = [r["sfld"] for r in rows]
        assert served[:4] == [c.text for c in _serve_order(day)] + ["tubag"]

        moved = conn.execute("SELECT due, usn, mod FROM cards WHERE id = ?", (lisod_card,)).fetchone()
        assert moved["usn"] == -1 and moved["mod"] > 0
        assert conn.execute("SELECT usn FROM col").fetchone()[0] == 77  # never col.usn (Layer 61)
        # The production sibling keeps its place: it waits on recognition anyway.
        assert conn.execute("SELECT due FROM cards WHERE id = ?", (lisod_card + 1,)).fetchone()[0] == 1_000_801
        # TT's mirror follows at once, so TT serves the same order before the next pull.
        assert _item(db, "lisod").directions[Direction.RECOGNITION].anki_due == moved["due"]

        tags = {r["sfld"]: r["tags"].split() for r in conn.execute("SELECT sfld, tags FROM notes")}
        assert UI_TAG in tags["usab"] and UI_TAG in tags["human"]
        assert UI_TAG not in tags["tubag"]

    async def test_the_registered_list_is_read_when_none_is_given(self):
        db = _db()
        conn = _make_dual_collection_conn()
        report = _sync(db, conn).release_ui_cards()
        assert report.added == [c.key for c in _cards()[:PER_DAY]]

    async def test_a_language_with_no_list_releases_nothing(self):
        db = SRSDatabase(":memory:")
        conn = _make_dual_collection_conn()
        sync = AnkiSync(
            _anki_col_crt=col_crt_of(conn), db=db, _reader=FakeReader(), _writer=OfflineWriter(conn), language_code="tl"
        )  # Tagalog has no list
        report = sync.release_ui_cards()
        assert report.added == report.moved == report.present == []

    async def test_a_dry_run_moves_nothing_in_the_collection(self):
        db = _db()
        conn = _make_dual_collection_conn()
        card = _link_waiting_card(db, conn, "lisod", 501, due=1_000_800)
        before = conn.execute("SELECT due, usn, mod FROM cards WHERE id = ?", (card,)).fetchone()
        col_mod = conn.execute("SELECT mod FROM col").fetchone()[0]
        _sync(db, conn).release_ui_cards(cards=[THREE[2]], dry_run=True)
        assert tuple(conn.execute("SELECT due, usn, mod FROM cards WHERE id = ?", (card,)).fetchone()) == tuple(before)
        assert conn.execute("SELECT mod FROM col").fetchone()[0] == col_mod

    async def test_a_card_not_yet_minted_is_left_to_the_mint(self):
        """Moved in TT but with no Anki card yet: the mint puts it at the front anyway."""
        db = _db()
        conn = _make_dual_collection_conn()
        _base_word(db, "lisod", "difficult")
        col_mod = conn.execute("SELECT mod FROM col").fetchone()[0]
        report = _sync(db, conn).release_ui_cards(cards=[THREE[2]])
        assert report.moved == [_id(db, "lisod")]
        assert conn.execute("SELECT mod FROM col").fetchone()[0] == col_mod

    async def test_a_card_anki_already_introduced_is_not_repositioned(self):
        """`due` is a position only on a new card; on any other it is a schedule."""
        db = _db()
        conn = _make_dual_collection_conn()
        card = _link_waiting_card(db, conn, "lisod", 501, due=1_000_800)
        conn.execute("UPDATE cards SET type = 2, queue = 2, due = 140 WHERE id = ?", (card,))
        conn.commit()
        _sync(db, conn).release_ui_cards(cards=[THREE[2]])
        assert conn.execute("SELECT due FROM cards WHERE id = ?", (card,)).fetchone()[0] == 140


class TestMoveIsDurable:
    """A move must reach the collection file on its own (review F1, 2026-12-06).

    safe_open closes the connection without committing, so an uncommitted move
    survives only when a later phase of the same sync commits. On a moves-only day
    with nothing else to write it was lost, while TT had already recorded it.
    """

    def test_a_moves_only_release_survives_closing_without_a_commit(self, tmp_path):
        import sqlite3

        path = tmp_path / "collection.anki2"
        mem = _make_dual_collection_conn()
        disk = sqlite3.connect(path)
        mem.backup(disk)
        disk.close()
        mem.close()

        db = _db()
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        card = _link_waiting_card(db, conn, "lisod", 501, due=1_000_800)
        _sync(db, conn).release_ui_cards(cards=[THREE[2]])
        conn.close()  # what safe_open's finally does: no commit

        reopened = sqlite3.connect(path)
        due, usn = reopened.execute("SELECT due, usn FROM cards WHERE id = ?", (card,)).fetchone()
        reopened.close()
        assert usn == -1
        assert due == _item(db, "lisod").directions[Direction.RECOGNITION].anki_due
        assert due < 1_000_800


def test_a_row_with_no_understand_side_is_left_alone():
    """Nothing to move and nothing to switch on: present, not moved (review F8)."""
    db = _db()
    db.add_collocation(
        SyntacticUnit(
            text="usab",
            translation="again",
            word_count=1,
            difficulty=1,
            source="test",
            card_type="cloze",
            source_sentence="Usab ta.",
        ),
        LANG,
    )
    assert _item(db, "usab") is not None
    out = release_ui_cards(db, [THREE[0]], language_code=LANG, today=DAY)
    assert out.present == ["usab|"]
    assert out.moved == []


# ── Norwegian (tunatale-ka0f) ─────────────────────────────────────────────────

NO = "no"
# Measured 2026-12-07 and again 12-08 on an APFS copy of the live tunatale_no.db: 95/144 labels
# switched; the other 49 wait on these 26 words. 17 have no card; 9 have an Understand card never seen.
NO_ADDS = {
    "avbryte", "bøyning", "deaktivere", "forfalle", "frase", "gjenkjenning", "håndfri", "ignorere", "kursplan",
    "leksjon", "repetere", "repetisjon", "sletting", "steg", "teksting", "tilbakestille", "uskarp",
}  # fmt: skip
NO_MOVES = {"gjenta", "hastighet", "lytte", "læring", "mønster", "oppslag", "setning", "synlig", "øvelse"}
# The second catalog pass (tunatale-aam8.2), measured 2026-12-09 on a copy of the live tunatale_no.db:
# 231/421 labels switched; the other 190 wait on 81 words beyond the 26. These 31 have no card and these
# 13 an Understand card never seen. Eleven more get none: they gate only labels the phone never shows
# (titles, aria, the keyboard hint, which touch screens hide), the ?ui-preview banner, or the media-button
# debug panel: etikett fane forhåndsvisning hodetelefon mellomrom oppføring oversette rekkefølge stikkord
# tømme videre.
NO_ADDS_2 = {
    "aktivere", "app", "brukbar", "forteller", "gjenbruke", "gjenopprette", "historikk", "idiomatisk", "imens",
    "importere", "introdusere", "kafé", "kortstokk", "ledetekst", "luke", "minst", "mislykkes", "nedlasting",
    "nettleser", "ordrett", "oversettelse", "oversetting", "replikk", "strek", "synkronisere", "synkronisering",
    "tidsrom", "tilkobling", "valgfri", "økt", "øve",
}  # fmt: skip
NO_MOVES_2 = {
    "angre", "grå", "kopiere", "logge", "nedenfor", "nåværende", "oppdatere", "opptak", "ovenfor", "trådløs",
    "utseende", "utvide", "verktøy",
}  # fmt: skip
NO_OPPOSITES = [
    {"synlig", "uskarp"},  # the caption modes, Visible and Blurred
    {"ovenfor", "nedenfor"},
    {"aktivere", "deaktivere"},
    {"oversettelse", "oversetting"},  # near twins: 'translation' and 'translating'
    {"synkronisere", "synkronisering"},
]


def _no_cards() -> list[UiCard]:
    return load_ui_cards(get_ui_cards_path(NO))


class TestNorwegianList:
    def test_the_plan_is_the_26_measured_words_then_the_second_passes_44(self):
        """The second pass's rows follow the first's, so the release order of the 26 is unchanged."""
        cards = _no_cards()
        assert {c.text for c in cards[:26] if c.planned == "new"} == NO_ADDS
        assert {c.text for c in cards[:26] if c.planned == "queued"} == NO_MOVES
        assert {c.text for c in cards[26:] if c.planned == "new"} == NO_ADDS_2
        assert {c.text for c in cards[26:] if c.planned == "queued"} == NO_MOVES_2
        assert len(cards) == 70
        assert len({c.key for c in cards}) == len(cards)

    def test_every_word_gates_a_label_the_phone_shows(self):
        """A card cannot make an unseen label switch (findings-xqqz3 § Seen on the phone)."""
        catalog = json.loads(get_ui_catalog_path(NO).read_text(encoding="utf-8"))
        unseen = {
            "lessonPlayer.handsFree.title", "drillCard.keyHint", "uiPreview.banner", "lessonPlayer.role.title",
            "lessonPlayer.role.englishTitle", "review.openInCardsTitle", "transcript.translateWithAi",
            "settings.mediaTraceHeading", "settings.mediaTraceCount", "settings.mediaTraceCopy",
            "settings.mediaTraceClear", "settings.mediaTraceTurnOff",
        }  # fmt: skip
        seen_gates = {
            gate for key, entry in catalog["messages"].items() if key not in unseen for gate in label_gates(entry)
        }
        for card in _no_cards():
            assert CardKey(card.text.casefold()) in seen_gates, card

    def test_every_row_is_keyed_by_a_part_of_speech_the_deck_uses(self):
        """The deck keys plain words by Word class (nå|adverb). An add keyed '' would mint a card the
        pos-keyed gate never finds, and a move keyed '' would miss the waiting card's guid and add a
        duplicate beside it."""
        for card in _no_cards():
            assert upos_for_disambig(card.disambig) is not None, card

    def test_every_card_gates_a_label(self):
        catalog = json.loads(get_ui_catalog_path(NO).read_text(encoding="utf-8"))
        gates = {gate for entry in catalog["messages"].values() for gate in label_gates(entry)}
        for card in _no_cards():
            assert CardKey(card.text.casefold()) in gates, card

    def test_no_day_serves_two_neighbours_of_one_category(self):
        for day in _days(_no_cards()):
            served = _serve_order(day)
            assert all(a.category != b.category for a, b in itertools.pairwise(served)), [c.text for c in served]

    def test_opposite_pairs_land_on_different_days(self):
        for day in _days(_no_cards()):
            texts = {c.text for c in day}
            assert all(len(pair & texts) < 2 for pair in NO_OPPOSITES), texts

    def test_within_a_day_adds_come_before_moves(self):
        for day in _days(_no_cards()):
            kinds = [c.planned for c in day]
            assert kinds == sorted(kinds, key=lambda k: k != "new"), kinds

    def test_an_added_card_and_a_moved_one_are_found_by_the_labels_gate(self):
        """The bead's trap: the gate must find its own card in a pos-keyed deck."""
        db = _db()
        waiting = SyntacticUnit(
            text="lytte", translation="listen", word_count=1, difficulty=1, source="anki",
            lemma="lytte", disambig_key="verb",
        )  # fmt: skip
        db.add_collocation(waiting, NO)
        rows = [UiCard("steg", "noun", "step", "noun", "new"), UiCard("lytte", "verb", "listen", "verb", "queued")]
        out = release_ui_cards(db, rows, language_code=NO, today=DAY)
        assert out.added == ["steg|noun"]
        lytte_id = db.get_collocation_id_by_guid(compute_guid("lytte", NO, "verb"))
        assert out.moved == [lytte_id]
        found = db.ui_word_cards([("steg", ""), ("lytte", "")], pos_keyed=True)
        assert found[("steg", "")] == [db.get_collocation_id_by_guid(compute_guid("steg", NO, "noun"))]
        assert found[("lytte", "")] == [lytte_id]

    async def test_the_sync_reads_norwegians_registered_list(self):
        db = SRSDatabase(":memory:")
        sync = AnkiSync(
            _anki_col_crt=col_crt_of(_make_dual_collection_conn()),
            db=db,
            _reader=FakeReader(),
            _writer=OfflineWriter(_make_dual_collection_conn()),
            language_code=NO,
        )
        report = sync.release_ui_cards(dry_run=True)
        first = _no_cards()[:PER_DAY]
        # A fresh deck has none of the words, so the first day adds its three, moves included.
        assert report.added == [c.key for c in first]


# ── Slovene (tunatale-ka0f) ───────────────────────────────────────────────────

SL = "sl"
# Measured 2026-12-09 on an APFS copy of the live tunatale_sl.db: 5/143 labels switched; the other 138
# wait on 111 gate words: 7 known, 4 studied but not yet known (dobro kartica nov poslušati, left to the
# learner), none waiting in the queue, and these 96 with no card. Four more had none and get none: they
# gate only labels the phone never shows or that never switch (as Cebuano's patingog).
SL_NEVER_SHOWN = {"prejšnji", "premor", "predvajati", "brisanje"}
SL_OPPOSITES = [
    {"viden", "zakriti"}, {"vklop", "izklop"}, {"vklop", "izklopiti"}, {"prej", "potem"}, {"prikazati", "skriti"},
    {"enostavno", "zahteven"}, {"prepoznavanje", "tvorjenje"}, {"razumevanje", "govorjenje"},
    {"vprašanje", "odgovor"}, {"potrditi", "preklicati"},
]  # fmt: skip


def _sl_cards() -> list[UiCard]:
    return load_ui_cards(get_ui_cards_path(SL))


class TestSloveneList:
    def test_the_plan_is_94_new_cards_and_no_moves(self):
        """96 until tunatale-xnv9.12 (2026-12-21) drew the loading lines as placeholders: no screen says
        Nalaganje any more, so its row gated nothing. 95 until tunatale-h0q3.116 (2026-12-21) retired "Over
        budget", the one label that said omejitev."""
        cards = _sl_cards()
        assert len(cards) == 94
        assert all(c.planned == "new" for c in cards)
        assert len({c.key for c in cards}) == len(cards)
        assert {"tudi", "vaja", "stavek", "zapasti", "spregatev"} <= {c.text for c in cards}

    def test_words_the_phone_never_shows_get_no_card(self):
        assert not {c.text for c in _sl_cards()} & SL_NEVER_SHOWN

    def test_rows_are_plain_words_as_the_deck_keys_them(self):
        """The Slovene deck does not key words by part of speech, so an add keyed 'noun' would mint a
        card the label's plain gate never finds."""
        assert all(c.disambig == "" for c in _sl_cards())

    def test_every_card_gates_a_label(self):
        catalog = json.loads(get_ui_catalog_path(SL).read_text(encoding="utf-8"))
        gates = {gate for entry in catalog["messages"].values() for gate in label_gates(entry)}
        for card in _sl_cards():
            assert CardKey(card.text.casefold()) in gates, card

    def test_every_card_has_an_english_back(self):
        assert all(c.english.strip() for c in _sl_cards())

    def test_no_day_serves_two_neighbours_of_one_category(self):
        for day in _days(_sl_cards()):
            served = _serve_order(day)
            assert all(a.category != b.category for a, b in itertools.pairwise(served)), [c.text for c in served]

    def test_opposite_pairs_land_on_different_days(self):
        for day in _days(_sl_cards()):
            texts = {c.text for c in day}
            assert all(len(pair & texts) < 2 for pair in SL_OPPOSITES), texts

    def test_an_added_card_is_found_by_the_labels_gate(self):
        db = _db()
        out = release_ui_cards(db, _sl_cards()[:PER_DAY], language_code=SL, today=DAY)
        assert len(out.added) == PER_DAY
        found = db.ui_word_cards([CardKey(c.text) for c in _sl_cards()[:PER_DAY]])
        assert all(found[CardKey(c.text)] for c in _sl_cards()[:PER_DAY]), found

    async def test_the_sync_reads_slovenes_registered_list(self):
        db = SRSDatabase(":memory:")
        sync = AnkiSync(
            _anki_col_crt=col_crt_of(_make_dual_collection_conn()),
            db=db,
            _reader=FakeReader(),
            _writer=OfflineWriter(_make_dual_collection_conn()),
            language_code=SL,
        )
        report = sync.release_ui_cards(dry_run=True)
        assert report.added == [c.key for c in _sl_cards()[:PER_DAY]]
