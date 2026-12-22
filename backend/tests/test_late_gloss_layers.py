"""A card's dictionary layers follow the meaning it ends up with (tunatale-v7c4.5).

Since tunatale-v7c4.3 the reader's card is made with a stand-in meaning and the
model's gloss arrives after the response. ``add_collocation`` picked the layers
(Spelling, Meaning, Verb, Details) by the stand-in, and the late write changed
the translation alone: ``balay`` "house" kept no layers at all.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.cards.dictionary_extras import also_line, dictionary_extras, set_also
from app.main import app
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import BackField, SyntacticUnit
from app.srs.database import SRSDatabase
from tests.test_api_base_cards import _stub_word


@pytest.fixture
def media(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    import app.api.srs as srs_mod

    media = AsyncMock()
    monkeypatch.setattr(srs_mod, "_generate_add_time_media", media)
    return media


def _model_says(gloss: str) -> AsyncMock:
    llm = AsyncMock()
    llm.complete.return_value = gloss
    app.state.llm = llm
    return llm


def _body(word: str, sentence: str, **kw) -> dict:
    return {
        "surface": word,
        "lemma": word,
        "sentence": sentence,
        "language_code": "ceb",
        "translation": "lesson gloss",
        **kw,
    }


async def _post(*bodies: dict) -> list:
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return [await client.post("/api/srs/items/base", json=body) for body in bodies]


class TestTheReadersCard:
    @pytest.mark.parametrize(
        ("word", "pos", "sentence", "gloss"),
        [
            ("mahal", "ADJ", "Mahal kini.", "expensive"),
            ("gusto", "VERB", "Gusto ko ini.", "want; like"),
            ("trabaho", "NOUN", "Naa koy trabaho.", "job; work"),
            ("balay", "NOUN", "Dako ang balay.", "house"),
        ],
    )
    async def test_the_layers_match_the_models_gloss(
        self, api_app_state, monkeypatch, media, word, pos, sentence, gloss
    ):
        _stub_word(monkeypatch, word, word, pos)
        _model_says(gloss)

        (resp,) = await _post(_body(word, sentence))

        _, item, _ = api_app_state.get_collocation_by_id(resp.json()["id"])
        assert item.syntactic_unit.translation == gloss
        assert item.syntactic_unit.extras == dictionary_extras("ceb", word, gloss) != ()

    async def test_an_edited_card_keeps_its_layers_when_the_late_gloss_is_refused(
        self, api_app_state, monkeypatch, media
    ):
        _stub_word(monkeypatch, "mahal", "mahal", "ADJ")
        mine = (BackField("Spelling", "edited", "headword"),)

        async def edited_meanwhile(**kwargs):
            (row_id, item, _), *_ = api_app_state.list_collocations(limit=5, offset=0)[0]
            api_app_state.update_collocation_fields(row_id, text=item.syntactic_unit.text, translation="my own word")
            api_app_state.set_extras(row_id, mine)
            return "expensive"

        _model_says("").complete.side_effect = edited_meanwhile

        (resp,) = await _post(_body("mahal", "Mahal kini."))

        _, item, _ = api_app_state.get_collocation_by_id(resp.json()["id"])
        assert item.syntactic_unit.translation == "my own word"
        assert item.syntactic_unit.extras == mine


class TestAFailedFirstGrade:
    @pytest.fixture
    def first_grade_fails(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import app.api.srs as srs_mod

        real, calls = srs_mod.drill_feedback, []

        async def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("database is locked")
            return await real(*args, **kwargs)

        monkeypatch.setattr(srs_mod, "drill_feedback", flaky)

    async def test_the_card_is_still_completed(self, api_app_state, monkeypatch, media, first_grade_fails, caplog):
        """The learner may never tap again, so the failed request itself completes the card."""
        _stub_word(monkeypatch, "mahal", "mahal", "ADJ")
        _model_says("expensive")

        (resp,) = await _post(_body("mahal", "Mahal kini.", start=True))

        assert resp.status_code == 500
        assert resp.json() == {"detail": "The card was added, but its first grade failed"}
        assert "database is locked" in caplog.text
        ((_, item, _),) = api_app_state.list_collocations(limit=5, offset=0)[0]
        assert item.syntactic_unit.translation == "expensive"
        assert item.directions[Direction.RECOGNITION].state is SRSState.NEW
        assert media.await_count == 1

    async def test_the_retry_grades_it_and_completes_nothing_twice(
        self, api_app_state, monkeypatch, media, first_grade_fails
    ):
        _stub_word(monkeypatch, "mahal", "mahal", "ADJ")
        _model_says("expensive")
        body = _body("mahal", "Mahal kini.", start=True)

        first, second = await _post(body, body)

        assert (first.status_code, second.status_code) == (500, 200)
        _, item, _ = api_app_state.get_collocation_by_id(second.json()["id"])
        assert item.syntactic_unit.translation == "expensive"
        assert item.directions[Direction.RECOGNITION].state is SRSState.LEARNING
        assert media.await_count == 1


class TestTheLateWrite:
    """``set_translation_dirty``, which the Grade Save's gloss retry uses too."""

    @staticmethod
    def _add(db: SRSDatabase, text: str, translation: str, **kw) -> str:
        db.add_collocation(
            SyntacticUnit(text=text, translation=translation, word_count=1, difficulty=1, source="user", **kw),
            language_code="ceb",
        )
        return db.get_collocation(text).guid

    @staticmethod
    def _extras(db: SRSDatabase, text: str) -> tuple[BackField, ...]:
        return db.get_collocation(text).syntactic_unit.extras

    def test_a_card_saved_with_no_gloss_gets_its_layers_with_the_gloss(self):
        db = SRSDatabase(":memory:")
        guid = self._add(db, "balay", "")
        db.set_translation_dirty(guid, "house")
        assert self._extras(db, "balay") == dictionary_extras("ceb", "balay", "house") != ()

    def test_a_same_meaning_line_survives(self):
        db = SRSDatabase(":memory:")
        guid = self._add(db, "balay", "lesson gloss")
        row_id = db.get_collocation_id_by_guid(guid)
        stand_in = self._extras(db, "balay")
        db.set_extras(row_id, set_also(stand_in, f"{also_line(stand_in)}; also: kasa"))

        db.set_translation_dirty(guid, "house")

        assert "also: kasa" in also_line(self._extras(db, "balay")).split("; ")
        rest = [f for f in self._extras(db, "balay") if f.label != "Also"]
        assert rest == [f for f in dictionary_extras("ceb", "balay", "house") if f.label != "Also"] != []

    def test_the_layers_are_the_keyed_senses(self):
        """``ta`` is short for nátò in one sense and for kitá in another; the key says which."""
        db = SRSDatabase(":memory:")
        gloss = "our (including you); by us"
        guid = self._add(db, "ta", "lesson gloss", disambig_key="genitive")
        db.set_translation_dirty(guid, gloss)
        keyed = dictionary_extras("ceb", "ta", gloss, "genitive")
        assert self._extras(db, "ta") == keyed != dictionary_extras("ceb", "ta", gloss)

    def test_an_extra_that_is_not_a_layer_survives(self):
        db = SRSDatabase(":memory:")
        mine = BackField("Mnemonic", "from the learner", "summary")
        guid = self._add(db, "balay", "lesson gloss", extras=(mine,))
        db.set_translation_dirty(guid, "house")
        assert self._extras(db, "balay") == (mine, *dictionary_extras("ceb", "balay", "house"))

    def test_layers_the_new_meaning_does_not_settle_are_dropped(self):
        """Layers of a meaning the card no longer has are wrong, so none is better."""
        db = SRSDatabase(":memory:")
        guid = self._add(db, "tulo", "three")
        assert self._extras(db, "tulo") != ()
        db.set_translation_dirty(guid, "zzz")
        assert self._extras(db, "tulo") == dictionary_extras("ceb", "tulo", "zzz")

    def test_the_layers_follow_on_a_card_whose_production_is_suspended(self):
        db = SRSDatabase(":memory:")
        guid = self._add(db, "balay", "zzz")
        db.set_suspended(db.get_collocation_id_by_guid(guid), True, Direction.PRODUCTION)
        db.set_translation_dirty(guid, "house")
        assert self._extras(db, "balay") == dictionary_extras("ceb", "balay", "house") != ()

    def test_a_card_linked_to_anki_is_left_to_the_pull(self):
        """The note's fields are what the pull reads back, so TT's own answer would only flicker."""
        db = SRSDatabase(":memory:")
        guid = self._add(db, "tulo", "three")
        before = self._extras(db, "tulo")
        db.set_anki_ids(guid, 1, {Direction.RECOGNITION: 11, Direction.PRODUCTION: 12})
        db.set_translation_dirty(guid, "drip")
        assert db.get_collocation("tulo").syntactic_unit.translation == "drip"
        assert self._extras(db, "tulo") == before != dictionary_extras("ceb", "tulo", "drip")

    def test_a_cloze_gets_no_layers(self):
        db = SRSDatabase(":memory:")
        guid = self._add(db, "balay", "", card_type="cloze", source_sentence="Dako ang {{c1::balay}}.")
        db.set_translation_dirty(guid, "house")
        assert self._extras(db, "balay") == ()

    def test_a_language_with_no_dictionary_keeps_its_extras(self):
        db = SRSDatabase(":memory:")
        mine = (BackField("IPA", "hʉːs", "headword"),)
        db.add_collocation(
            SyntacticUnit(text="hus", translation="", word_count=1, difficulty=1, source="user", extras=mine),
            language_code="no",
        )
        db.set_translation_dirty(db.get_collocation("hus").guid, "house")
        assert self._extras(db, "hus") == mine
