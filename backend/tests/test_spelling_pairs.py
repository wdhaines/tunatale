"""Spelling pairs: a listed variant finds its main card (tunatale-fau0.2, design O6-O8).

Norwegian's table is generated from the frequency deck's dictionary headings
(``scripts/build_norwegian_spelling_variants.py``); Cebuano's is hand-kept. Either
way, a lesson's ``frem`` must reach the ``fram`` card once the comma front
``fram, frem`` is renamed, and ``og`` must never reach the ``òg`` card.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from app.languages import card_surface_variants, spelling_main
from app.main import app
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc
from app.srs.database import SRSDatabase
from app.srs.transcript import choose_lemma_card
from scripts.build_norwegian_spelling_variants import FREQUENCY_NOTETYPE, OUTPUT, TT_NOTETYPE, collect, render
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401


def _table_rows() -> list[tuple[str, str]]:
    lines = OUTPUT.read_text(encoding="utf-8").splitlines()
    body = [line for line in lines if line and not line.startswith("#") and not line.startswith("variant\t")]
    return [(line.split("\t")[0], line.split("\t")[1]) for line in body]


# ── O6: the generated Norwegian table ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("variant", "main"),
    [("frem", "fram"), ("sein", "sen"), ("syv", "sju"), ("trett", "trøtt"), ("veg", "vei"), ("gammal", "gammel")],
)
def test_the_table_holds_the_designs_pairs(variant, main):
    assert dict(_table_rows())[variant] == main


@pytest.mark.parametrize("variant", ["og", "en", "én", "band", "viss", "annen", "bu", "rein", "inklusiv"])
def test_no_homograph_or_other_cards_front_is_a_variant(variant):
    """'òg I, og' is homograph numbering: og -> òg would redirect every lesson's 'and'."""
    assert variant not in dict(_table_rows())


def test_the_table_is_a_sane_size_and_has_no_chains():
    rows = _table_rows()
    assert 100 <= len(rows) <= 130
    variants = [v for v, _ in rows]
    assert len(variants) == len(set(variants))
    assert not {m for _, m in rows} & set(variants), "a main spelling is itself a variant"


def test_the_committed_table_is_what_the_script_renders():
    """Hand edits would be lost on the next rebuild: the file is the script's output."""
    rows = [(v, m) for v, m in _table_rows()]
    text = OUTPUT.read_text(encoding="utf-8")
    notes = [
        line.split("\t")[3] for line in text.splitlines()[text.splitlines().index("variant\tmain\tkind\tnote") + 1 :]
    ]
    assert render([(v, m, n) for (v, m), n in zip(rows, notes, strict=True)]) == text


# ── the generator's hand-check rules, on tiny inputs ──────────────────────────


def _entry(heading: str) -> str:
    return f"<div><b>{heading}</b></div><div>Adjective</div>"


def test_a_heading_names_a_spelling_of_the_cards_front():
    rows = collect([(FREQUENCY_NOTETYPE, "vei", _entry("vei, veg"))])
    assert rows == sorted([("veg", "vei", "deck heading 'vei, veg'"), *_merges()])


def test_homograph_numbering_is_stripped_but_another_cards_front_never_maps():
    notes = [
        (FREQUENCY_NOTETYPE, "òg", _entry("òg I, og")),
        (FREQUENCY_NOTETYPE, "og", ""),
        (FREQUENCY_NOTETYPE, "tro", _entry("tro IV, tru III")),
    ]
    assert [r[:2] for r in collect(notes)] == sorted([("tru", "tro"), *[m[:2] for m in _merges()]])


def test_a_tt_minted_front_counts_as_another_card():
    notes = [(FREQUENCY_NOTETYPE, "bånd", _entry("bånd, band I")), (TT_NOTETYPE, "band", "")]
    assert [r[:2] for r in collect(notes)] == [m[:2] for m in _merges()]


def test_the_main_is_the_cards_front_when_the_heading_leads_with_the_other_form():
    rows = collect([(FREQUENCY_NOTETYPE, "fremtid", _entry("framtid, fremtid"))])
    assert ("framtid", "fremtid") in [r[:2] for r in rows]


def test_a_comma_front_lists_its_own_spellings_and_the_first_is_main():
    rows = collect([(FREQUENCY_NOTETYPE, "fram, frem", _entry("fram, frem"))])
    assert ("frem", "fram", "the card's own front lists both") in rows


@pytest.mark.parametrize("heading", ["utover, ut over", "tv, TV"])
def test_a_spaced_or_case_only_form_is_not_a_row(heading):
    front = heading.split(",")[0]
    assert collect([(FREQUENCY_NOTETYPE, front, _entry(heading))]) == _merges()


def test_a_dropped_row_and_an_abbreviated_front_stay_out():
    notes = [(FREQUENCY_NOTETYPE, "jamførejf.", _entry("jamføre, jevnføre")), (FREQUENCY_NOTETYPE, "x", "")]
    assert collect(notes) == _merges()


def _merges() -> list[tuple[str, str, str]]:
    from scripts.build_norwegian_spelling_variants import MERGES

    return sorted((v, m, n) for v, (m, n) in MERGES.items())


# ── spelling_main: the registry's answer ──────────────────────────────────────


@pytest.mark.parametrize(
    ("code", "word", "main"),
    [
        ("no", "frem", "fram"),
        ("no", "Frem", "fram"),
        ("no", "sein", "sen"),
        ("no", "og", "og"),
        ("no", "fram", "fram"),
        ("ceb", "hospital", "ospital"),
        ("ceb", "puwede", "pwede"),
        ("sl", "frem", "frem"),
    ],
)
def test_spelling_main(code, word, main):
    assert spelling_main(code, word) == main


def test_norwegian_comma_fronts_stay_one_word_until_renamed():
    """The spelling table must not change which comma fronts are one word: 'hvis, viss'
    is one card although viss ("certain") is another card's front, so its row is not
    in the table."""
    assert card_surface_variants("no", "hvis, viss") == ["hvis", "viss"]
    assert card_surface_variants("no", "hei, hvordan går det") == ["hei, hvordan går det"]


# ── O7/O8: a lesson word finds the main card ──────────────────────────────────


def _card(db: SRSDatabase, text: str, code: str = "no") -> int:
    db.add_collocation(
        SyntacticUnit(text=text, translation=text, word_count=1, difficulty=1, source="test"), language_code=code
    )
    with db._get_conn() as conn:
        return conn.execute("SELECT id FROM collocations WHERE text = ?", (text,)).fetchone()[0]


@pytest.mark.parametrize(("token", "main"), [("frem", "fram"), ("sein", "sen"), ("veg", "vei")])
def test_a_variant_token_finds_the_renamed_main_card(token, main):
    db = SRSDatabase(":memory:")
    cid = _card(db, main)
    assert choose_lemma_card(db, token, None, None, "no").card[0] == cid


def test_the_main_card_wins_over_the_variants_own_suspended_card():
    """After the merge both cards exist; sein's are suspended, and a lesson's sein is sen."""
    db = SRSDatabase(":memory:")
    sen = _card(db, "sen")
    sein = _card(db, "sein")
    db.set_suspended(sein, suspended=True)
    assert choose_lemma_card(db, "sein", None, None, "no").card[0] == sen


def test_a_variant_with_no_main_card_still_finds_its_own():
    db = SRSDatabase(":memory:")
    sein = _card(db, "sein")
    assert choose_lemma_card(db, "sein", None, None, "no").card[0] == sein


def test_og_never_finds_the_og_with_a_grave_card():
    db = SRSDatabase(":memory:")
    _card(db, "òg")
    assert choose_lemma_card(db, "og", None, None, "no").card is None


@pytest.mark.parametrize("front", ["fram, frem", "fram"])
def test_control_fram_finds_fram_before_and_after_the_rename(front):
    from app.srs.transcript import _build_variant_index, _resolve_base_card

    db = SRSDatabase(":memory:")
    cid = _card(db, front)
    index = _build_variant_index(db, "no")
    for token in ("fram", "frem"):
        found = _resolve_base_card(db, token, token, {}, {}, index, {}, "no")
        assert found is not None and found[0] == cid, (front, token)


def test_cebuano_hospital_finds_ospital():
    db = SRSDatabase(":memory:")
    cid = _card(db, "ospital", "ceb")
    assert choose_lemma_card(db, "hospital", None, None, "ceb").card[0] == cid


def test_no_language_code_keeps_the_old_answer():
    db = SRSDatabase(":memory:")
    _card(db, "fram")
    assert choose_lemma_card(db, "frem", None, None).card is None


# ── the listen: a variant grades the main card and mints nothing ──────────────


def _setup_listen(db: SRSDatabase, line: str, monkeypatch) -> None:
    import app.api.srs as srs_mod
    from app.storage.store import ContentStore
    from tests._helpers.lemmatizer import StubLemmatizer

    lesson = Lesson(
        title="Day 1",
        language_code="no",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text=line, voice_id="female-1", language_code="no", role="female-1")],
            )
        ],
        key_phrases=[],
    )
    store = ContentStore(":memory:")
    store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    app.state.srs_db = db
    app.state.content_store = store
    monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: StubLemmatizer())


async def test_a_save_mints_no_second_card_for_a_variant(monkeypatch):
    """The lesson says ``frem``, a listed variant of the deck's ``fram``: a Grade
    Save must not mint a ``frem`` card (ported from the retired listen's test,
    whose staging half retired with it in tunatale-5i1p.16)."""
    db = SRSDatabase(":memory:")
    cid = _card(db, "fram")
    item = db.get_collocation_by_id(cid)[1]
    rec = item.directions[Direction.RECOGNITION]
    rec.state = SRSState.REVIEW
    rec.last_review = datetime.now(UTC) - timedelta(days=5)
    rec.due_at = due_at_rollover_utc(anki_today() - timedelta(days=1))
    rec.reps = 5
    db.update_collocation(item)
    db.set_anki_state_cache("daily_new_cap", "10")
    db.set_anki_state_cache("daily_review_cap", "10")
    _setup_listen(db, "frem", monkeypatch)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/srs/content/lesson-1/grade", json={})
    assert resp.status_code == 200, resp.text
    with db._get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM collocations WHERE text = 'frem'").fetchone()[0] == 0
