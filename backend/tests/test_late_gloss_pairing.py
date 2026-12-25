"""A card is paired with its same-meaning partner by the meaning it ends up with (tunatale-nzld).

``add_collocation`` pairs a new card with a listed partner that shares its meaning
(tunatale-fau0.2), and it looks once, at the insert. The reader's card has a
stand-in meaning then (tunatale-v7c4.3), so ``kagahapon`` beside ``gahapon``
"yesterday" was left with two production cards for one picture. The late write
looks again, and takes back a pair only the stand-in meaning supported.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.cards.dictionary_extras import also_line
from app.main import app
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.languages.ceb.handbook_spelling import strip_accents
from app.srs.database import SRSDatabase
from tests.test_api_base_cards import _stub_word

_PAIRED = ("suspended", True)
_NOT_PAIRED = ("new", False)


def _add(db: SRSDatabase, text: str, translation: str, code: str = "ceb", **kw) -> int:
    unit = SyntacticUnit(text=text, translation=translation, word_count=1, difficulty=1, source="user", **kw)
    db.add_collocation(unit, language_code=code)
    return db.get_collocation_id_by_guid(db.get_collocation(text).guid)


def _late(db: SRSDatabase, cid: int, gloss: str) -> None:
    db.set_translation_dirty(db.get_collocation_by_id(cid)[1].guid, gloss)


def _production(db: SRSDatabase, cid: int) -> tuple[str, bool]:
    d = db.get_collocation_by_id(cid)[1].directions[Direction.PRODUCTION]
    return d.state.value, d.dirty_fsrs


def _pairs(db: SRSDatabase, cid: int) -> list[str]:
    """The same-meaning parts of the card's Also line."""
    line = also_line(db.get_collocation_by_id(cid)[1].syntactic_unit.extras) or ""
    return [p for p in line.split("; ") if p.startswith("also: ")]


def _sql(db: SRSDatabase, query: str, *args) -> None:
    with db._get_conn() as conn:
        conn.execute(query, args)
        db._commit(conn)


def _flags(db: SRSDatabase, cid: int) -> set[str]:
    return set(db.get_dirty_fields(db.get_collocation_by_id(cid)[1].guid).split(",")) - {""}


@pytest.mark.parametrize(
    ("have", "have_en", "new", "pos", "lesson", "gloss"),
    [
        ("gahapon", "yesterday", "kagahapon", "NOUN", "yesterday", "yesterday"),  # the dictionary's "one's past" first
        ("dayon", "immediately", "gilayon", "ADV", "right away", "immediately"),  # the lesson's gloss stands in
        ("kotse", "car", "awto", "NOUN", "car", "car"),  # control: the stand-in agrees already
    ],
)
async def test_the_readers_card_is_paired_by_the_models_gloss(
    api_app_state, monkeypatch, have, have_en, new, pos, lesson, gloss
):
    import app.api.srs as srs_mod

    monkeypatch.setattr(srs_mod, "_generate_add_time_media", AsyncMock())
    db = api_app_state
    partner = _add(db, have, have_en)
    _stub_word(monkeypatch, new, new, pos)
    llm = AsyncMock()
    llm.complete.return_value = gloss
    app.state.llm = llm
    body = {"surface": new, "lemma": new, "sentence": f"{new} kini.", "language_code": "ceb", "translation": lesson}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/srs/items/base", json=body)

    cid = resp.json()["id"]
    assert db.get_collocation_by_id(cid)[1].syntactic_unit.translation == gloss
    assert _production(db, cid) == _PAIRED
    assert _production(db, partner) == _NOT_PAIRED
    assert len(_pairs(db, cid)) == len(_pairs(db, partner)) == 1


class TestTheLateMeaningMakesAPair:
    @pytest.mark.parametrize(
        ("code", "have", "new", "meaning"),
        [("no", "mene", "synes", "think"), ("ceb", "dayon", "gilayon", "immediately")],
    )
    def test_it_ends_as_the_insert_would_have_made_it(self, code, have, new, meaning):
        at_insert, late = SRSDatabase(":memory:"), SRSDatabase(":memory:")
        a_have, a_new = _add(at_insert, have, meaning, code), _add(at_insert, new, meaning, code)
        b_have, b_new = _add(late, have, meaning, code), _add(late, new, "zzz", code)
        assert _production(late, b_new) == _NOT_PAIRED

        _late(late, b_new, meaning)

        for a, b in ((a_have, b_have), (a_new, b_new)):
            want, got = at_insert.get_collocation_by_id(a)[1], late.get_collocation_by_id(b)[1]
            assert got.syntactic_unit.extras == want.syntactic_unit.extras != ()
            assert _production(late, b) == _production(at_insert, a)
        assert _production(late, b_new) == _PAIRED
        assert _flags(late, b_have) == {"also"}
        assert _flags(late, b_new) == {"also", "translation"}  # a sync may be minting its note from the old line

    def test_a_verb_front_is_paired_by_its_lemma(self):
        db = SRSDatabase(":memory:")
        mene = _add(db, "å mene", "to think, believe", "no", lemma="mene")
        synes = _add(db, "å synes", "", "no", lemma="synes")
        _late(db, synes, "to think")
        assert _production(db, synes) == _PAIRED
        assert (_pairs(db, synes), _pairs(db, mene)) == (["also: å mene"], ["also: å synes"])

    def test_a_card_linked_to_anki_is_left_alone(self):
        db = SRSDatabase(":memory:")
        mene, synes = _add(db, "mene", "think", "no"), _add(db, "synes", "", "no")
        ids = {Direction.RECOGNITION: 11, Direction.PRODUCTION: 12}
        db.set_anki_ids(db.get_collocation_by_id(synes)[1].guid, 1, ids)
        _late(db, synes, "think")
        assert _production(db, synes) == _NOT_PAIRED
        assert _pairs(db, synes) == _pairs(db, mene) == []

    def test_a_production_card_already_seen_is_left_alone(self):
        db = SRSDatabase(":memory:")
        mene, synes = _add(db, "mene", "think", "no"), _add(db, "synes", "", "no")
        db.set_state_by_id(synes, SRSState.LEARNING, direction=Direction.PRODUCTION)
        _late(db, synes, "think")
        assert _production(db, synes)[0] == "learning"
        assert _pairs(db, synes) == _pairs(db, mene) == []

    def test_a_card_keyed_by_a_sense_is_not_paired(self):
        """One of several senses, so which one the table means is not certain; the same rule as at the insert."""
        db = SRSDatabase(":memory:")
        dayon, gilayon = _add(db, "dayon", "immediately"), _add(db, "gilayon", "zzz", disambig_key="sense2")
        _late(db, gilayon, "immediately")
        assert _production(db, gilayon) == _NOT_PAIRED
        assert _pairs(db, gilayon) == _pairs(db, dayon) == []

    def test_a_card_with_no_production_row_still_gets_its_meaning(self):
        db = SRSDatabase(":memory:")
        dayon, gilayon = _add(db, "dayon", "immediately"), _add(db, "gilayon", "zzz")
        _sql(db, "DELETE FROM collocation_directions WHERE collocation_id = ? AND direction = 'production'", gilayon)
        _late(db, gilayon, "immediately")
        assert db.get_collocation_by_id(gilayon)[1].syntactic_unit.translation == "immediately"
        assert _pairs(db, gilayon) == _pairs(db, dayon) == []

    def test_a_card_the_learner_suspended_is_left_alone(self):
        db = SRSDatabase(":memory:")
        mene, synes = _add(db, "mene", "think", "no"), _add(db, "synes", "", "no")
        db.set_suspended(synes, True)
        _late(db, synes, "think")
        assert _production(db, synes)[0] == "suspended"
        assert _pairs(db, synes) == _pairs(db, mene) == []

    def test_a_card_is_never_its_own_partner(self):
        """Its text and its lemma can be the two listed words; at the insert it was not there to be found."""
        db = SRSDatabase(":memory:")
        ngadto = _add(db, "ngadto", "there, yonder", lemma="didto")
        _late(db, ngadto, "there")
        assert _production(db, ngadto) == _NOT_PAIRED
        assert _pairs(db, ngadto) == []


class TestTheStandInMadeAPair:
    def test_a_pair_the_final_meaning_does_not_support_is_undone(self):
        """A false pair suspends a real production card, so it goes, from both cards."""
        db = SRSDatabase(":memory:")
        dayon, gilayon = _add(db, "dayon", "come in"), _add(db, "gilayon", "come in")
        assert _production(db, gilayon) == _PAIRED

        _late(db, gilayon, "immediately")

        assert _production(db, gilayon) == _NOT_PAIRED
        assert _pairs(db, gilayon) == _pairs(db, dayon) == []
        assert "also" in _flags(db, dayon)  # its note may carry the line already, so the push rewrites it

    def test_a_pair_the_final_meaning_supports_too_stays(self):
        db = SRSDatabase(":memory:")
        dayon, gilayon = _add(db, "dayon", "immediately, at once"), _add(db, "gilayon", "at once")
        before = _pairs(db, gilayon), _pairs(db, dayon)
        _late(db, gilayon, "immediately")
        assert _production(db, gilayon) == _PAIRED
        assert (_pairs(db, gilayon), _pairs(db, dayon)) == before
        assert all(before)

    def test_a_pair_the_learner_recorded_stays(self):
        """ "Same meaning" in the picture editor is the learner's word, whatever the gloss says."""
        db = SRSDatabase(":memory:")
        dayon, gilayon = _add(db, "dayon", "come in"), _add(db, "gilayon", "come in")
        db.record_same_meaning(gilayon, dayon)
        before = _pairs(db, gilayon), _pairs(db, dayon)
        _late(db, gilayon, "immediately")
        assert _production(db, gilayon) == _PAIRED
        assert (_pairs(db, gilayon), _pairs(db, dayon)) == before
        assert all(before)

    @pytest.mark.parametrize("listed_too", [False, True], ids=["recorded only", "recorded and listed"])
    @pytest.mark.parametrize("gloss", ["now", "zzz"], ids=["fits the recorded partner", "fits neither"])
    def test_a_recorded_partner_holds_the_card_when_the_listed_one_goes(self, listed_too, gloss):
        """tunatale-fau0.10: taking the listed pair back turned the card on again beside the recorded partner's."""
        db = SRSDatabase(":memory:")
        if listed_too:
            dayon = _add(db, "dayon", "come in")
        karon, gilayon = _add(db, "karon", "now"), _add(db, "gilayon", "come in")
        db.record_same_meaning(gilayon, karon)
        assert _production(db, gilayon) == _PAIRED

        _late(db, gilayon, gloss)

        assert _production(db, gilayon) == _PAIRED
        assert _production(db, karon) == _NOT_PAIRED
        assert (_pairs(db, gilayon), _pairs(db, karon)) == (["also: karón"], ["also: gilayón"])
        if listed_too:
            assert _pairs(db, dayon) == []

    @pytest.mark.parametrize("recorded", [False, True], ids=["listed only", "listed and recorded"])
    @pytest.mark.parametrize("gloss", ["immediately", "right away, immediately"])
    def test_a_gloss_that_still_fits_the_listed_partner_keeps_their_lines(self, recorded, gloss):
        """The recorded partner holds the card's state only; the listed pair is looked for again (review of PR 687)."""
        db = SRSDatabase(":memory:")
        dayon, karon = _add(db, "dayon", "immediately, right away"), _add(db, "karon", "now")
        gilayon = _add(db, "gilayon", "right away")
        if recorded:
            db.record_same_meaning(gilayon, karon)

        def lines() -> list[list[str]]:
            """Without accents: the late meaning settles gilayon's spelling, so its line may gain one."""
            return [sorted(strip_accents(p) for p in _pairs(db, cid)) for cid in (gilayon, dayon, karon)]

        want = [
            ["also: dayon", *(["also: karon"] if recorded else [])],
            ["also: gilayon"],
            ["also: gilayon"] * recorded,
        ]
        assert lines() == want, "control: paired at the insert"
        _late(db, gilayon, gloss)
        assert lines() == want
        assert _production(db, gilayon) == _PAIRED

    def test_a_recorded_partner_no_longer_asked_does_not_hold_the_card(self):
        """Suspended itself, it asks for nothing, so with the listed pair gone the card is the only one left."""
        db = SRSDatabase(":memory:")
        _add(db, "dayon", "come in")
        karon, gilayon = _add(db, "karon", "now"), _add(db, "gilayon", "come in")
        db.record_same_meaning(gilayon, karon)
        db.set_suspended(karon, True, Direction.PRODUCTION)
        _late(db, gilayon, "zzz")
        assert _production(db, gilayon) == _NOT_PAIRED

    def test_a_recorded_pair_of_verb_fronts_stays(self):
        """The record holds the fronts ("å mene"), the table the words ("mene")."""
        db = SRSDatabase(":memory:")
        mene, synes = _add(db, "å mene", "say", "no", lemma="mene"), _add(db, "å synes", "say", "no", lemma="synes")
        db.record_same_meaning(synes, mene)
        _late(db, synes, "think")
        assert _production(db, synes) == _PAIRED
        assert (_pairs(db, synes), _pairs(db, mene)) == (["also: å mene"], ["also: å synes"])

    def test_a_pair_recorded_by_its_bare_words_stays_for_verb_fronts(self):
        """The record outlives the cards it was made on, so it can hold "mene" for a card fronted "å mene"."""
        db = SRSDatabase(":memory:")
        _sql(
            db,
            "INSERT INTO same_meaning_pairs (language_code, kept, other, recorded_at) "
            "VALUES ('no', 'mene', 'synes', '2026-12-01')",
        )
        mene, synes = _add(db, "å mene", "say", "no", lemma="mene"), _add(db, "å synes", "say", "no", lemma="synes")
        _late(db, synes, "think")
        assert _production(db, synes) == _PAIRED
        assert (_pairs(db, synes), _pairs(db, mene)) == (["also: å mene"], ["also: å synes"])

    def test_a_false_pair_of_verb_fronts_is_undone(self):
        db = SRSDatabase(":memory:")
        mene, synes = _add(db, "å mene", "say", "no", lemma="mene"), _add(db, "å synes", "say", "no", lemma="synes")
        assert _production(db, synes) == _PAIRED
        _late(db, synes, "think")
        assert _production(db, synes) == _NOT_PAIRED
        assert _pairs(db, synes) == _pairs(db, mene) == []

    def test_a_line_on_one_card_only_is_not_the_inserts_pair(self):
        db = SRSDatabase(":memory:")
        dayon, gilayon = _add(db, "dayon", "come in"), _add(db, "gilayon", "come in")
        assert db.remove_also_line(dayon, _pairs(db, dayon)[0])
        before = _pairs(db, gilayon)
        _late(db, gilayon, "immediately")
        assert _production(db, gilayon)[0] == "suspended"
        assert _pairs(db, gilayon) == before != []

    def test_a_production_card_with_reviews_keeps_its_state(self):
        db = SRSDatabase(":memory:")
        _add(db, "dayon", "come in")
        gilayon = _add(db, "gilayon", "come in")
        _sql(
            db,
            "UPDATE collocation_directions SET reps = 5 WHERE collocation_id = ? AND direction = 'production'",
            gilayon,
        )
        _late(db, gilayon, "immediately")
        assert _production(db, gilayon)[0] == "suspended"

    def test_a_production_card_the_learner_turned_on_again_stays_on(self):
        db = SRSDatabase(":memory:")
        _add(db, "dayon", "come in")
        gilayon = _add(db, "gilayon", "come in")
        db.set_suspended(gilayon, False, Direction.PRODUCTION)
        _late(db, gilayon, "immediately")
        assert _production(db, gilayon)[0] == "new"


@pytest.mark.parametrize(
    ("stand_in", "gloss", "before", "after"),
    [("zzz", "immediately", True, False), ("immediately", "zzz", False, True)],
)
async def test_todays_frozen_queue_follows_the_late_pairing(api_app_state, stand_in, gloss, before, after):
    db = api_app_state
    _add(db, "dayon", "immediately")
    gilayon = _add(db, "gilayon", stand_in)
    db.set_suspended(gilayon, True, Direction.RECOGNITION)  # its sibling would hide the production card
    db.set_anki_state_cache("daily_new_cap", "20")
    db.set_anki_state_cache("daily_review_cap", "200")

    async def served(**params) -> bool:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/srs/review-queue", params={"language_code": "ceb", **params})
        return (gilayon, "production") in {(i["id"], i["direction"]) for i in resp.json()["queue"]}

    assert await served(session_start=1) is before
    _late(db, gilayon, gloss)
    assert await served() is after
