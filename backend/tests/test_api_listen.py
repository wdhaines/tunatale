"""Tests for listen endpoints."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from unittest.mock import AsyncMock

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.lesson import KeyPhraseInfo, Lesson, Phrase, Section, SectionType
from app.models.srs_item import Direction, SRSState
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401


class TestListenClozeIntegration:
    """Phase F: the Grade save as the recognition-exposure event (Layer 1 redesign)."""

    async def _setup_lesson(
        self,
        phrase_text: str = "Kje je banka?",
        language_code: str = "sl",
    ):
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        lesson = Lesson(
            title="Day 1",
            language_code=language_code,
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(
                            text=phrase_text,
                            voice_id="female-1",
                            language_code=language_code,
                            role="female-1",
                        ),
                    ],
                )
            ],
            key_phrases=[],
        )
        db = SRSDatabase(":memory:")
        store = ContentStore(":memory:")
        store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
        app.state.srs_db = db
        app.state.content_store = store
        return db

    async def test_save_creates_cloze_card_when_enabled(self):
        """Created cloze rows have state='new', reps=0, introduced_at IS NULL."""

        db = await self._setup_lesson()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert response.status_code == 200

        item_kje = db.get_collocation_by_lemma("kje")
        assert item_kje is not None
        assert item_kje.syntactic_unit.card_type == "cloze"
        prod = item_kje.directions[Direction.PRODUCTION]
        assert prod.state == SRSState.NEW
        assert prod.reps == 0
        assert prod.introduced_at is None

        item_je = db.get_collocation_by_lemma("je")
        assert item_je is not None
        assert item_je.syntactic_unit.card_type == "cloze"
        assert item_je.syntactic_unit.source_sentence == "Kje {{c1::je}} banka?"

    async def test_save_creates_no_cloze_for_biti_surface(self, monkeypatch):
        """A biti surface (lemma "biti") is clozes-only — no base cloze created by the save.
        biti's per-person conjugation clozes are created by click, not auto.
        Regression: Phase 2b surface-blanking test now reflects the special-case."""
        import app.api.srs as srs_mod

        def fake_lemmatize(surfaces, text, lemmatizer, language_code, db=None, model_version=""):
            return ["biti" if s.lower() == "sem" else s.lower() for s in surfaces]

        monkeypatch.setattr(srs_mod, "lemmatize_surfaces_in_context", fake_lemmatize)

        db = await self._setup_lesson(phrase_text="Sem doma.")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert response.status_code == 200

        # No base cloze should be created for biti
        item = db.get_collocation_by_lemma("biti")
        assert item is None

        # Other function words (e.g. "kje" if present) still get base clozes fine.
        # In this lesson ("Sem doma."), there are no other function words — just verify
        # no biti row was created regardless of surface.
        with db._get_conn() as conn:
            rows = conn.execute("SELECT * FROM collocations WHERE lemma = 'biti'").fetchall()
        assert len(rows) == 0

    async def test_save_skips_biti_via_pos_aux(self, monkeypatch):
        """A biti surface (ste → classla AUX) is a clozes-only verb — no base cloze
        created by the save. Without an analyzer 'ste' would fall through to
        standalone vocab, but even with POS detection biti is skipped."""
        import app.api.srs as srs_mod
        from tests._helpers.lemmatizer import StubLemmatizer

        stub = StubLemmatizer()
        stub.set_analysis("ste", "biti", upos="AUX")
        monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: stub)
        monkeypatch.setattr(srs_mod, "synthesize_cloze_audios", AsyncMock())

        db = await self._setup_lesson(phrase_text="Zdravo kje ste")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert response.status_code == 200

        # No base cloze for biti
        item = db.get_collocation_by_lemma("biti")
        assert item is None

        # Other function words (kje) still get base clozes
        item_kje = db.get_collocation_by_lemma("kje")
        assert item_kje is not None
        assert item_kje.syntactic_unit.card_type == "cloze"

    async def test_save_creates_no_base_cloze_for_biti(self, monkeypatch):
        """A lesson with biti surfaces creates NO base cloze — only click-triggered
        conjugation clozes. Regression for the biti clozes-only special case."""
        import app.api.srs as srs_mod
        from tests._helpers.lemmatizer import StubLemmatizer

        stub = StubLemmatizer()
        stub.set_lemma("ste", "biti")
        stub.set_lemma("sem", "biti")
        stub.set_analysis("ste", "biti", upos="AUX")
        stub.set_analysis("sem", "biti", upos="AUX")
        monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: stub)
        audio_mock = AsyncMock()
        monkeypatch.setattr(srs_mod, "synthesize_cloze_audios", audio_mock)

        db = await self._setup_lesson(phrase_text="Sem doma, kje ste")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert response.status_code == 200

        # biti should have NO base cloze (card_type='cloze', lemma='biti', empty disambig)
        with db._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM collocations WHERE lemma = 'biti' AND card_type = 'cloze' AND (disambig_key IS NULL OR disambig_key = '')"
            ).fetchall()
        assert len(rows) == 0, f"Expected no base cloze for biti, got {len(rows)}"

        # Other function words in the lesson (kje) should still get their base clozes
        with db._get_conn() as conn:
            kje_row = conn.execute("SELECT * FROM collocations WHERE lemma = 'kje'").fetchone()
        assert kje_row is not None

    async def test_save_cloze_audio_uses_surface_not_lemma(self, monkeypatch):
        """The answer-word audio for a plain cloze is synthesized from the surface
        that was blanked, not the dictionary lemma. Uses a non-biti function word
        (biti is clozes-only and no longer creates a base cloze)."""
        import app.api.srs as srs_mod

        # Use a mock lemmatizer that diverges lemma from surface for a non-biti
        # function word: "kje" maps to lemma "kje" (same), so we fake a different
        # scenario: surface "Kje" (capitalized) maps to "kje"
        audio_mock = AsyncMock()
        monkeypatch.setattr(srs_mod, "synthesize_cloze_audios", audio_mock)

        await self._setup_lesson(phrase_text="Kje je banka?")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert resp.status_code == 200

        # Cloze for kje — audio uses the surface that appears in the sentence
        words = [call.args[3] for call in audio_mock.await_args_list]
        assert "Kje" in words

    async def test_save_existing_cloze_surface_keyed(self, monkeypatch):
        """A cloze card keyed by surface (not lemma) is found via the surface
        fallback and does not crash on re-query — the id is carried from the
        initial lookup rather than re-queried by lemma."""
        import app.api.srs as srs_mod
        from app.models.syntactic_unit import SyntacticUnit

        def fake_lemmatize(surfaces, text, lemmatizer, language_code, db=None, model_version=""):
            return ["pozdrav" if s.lower() == "zdravo" else s.lower() for s in surfaces]

        monkeypatch.setattr(srs_mod, "lemmatize_surfaces_in_context", fake_lemmatize)
        audio_mock = AsyncMock()
        monkeypatch.setattr(srs_mod, "synthesize_cloze_audios", audio_mock)

        db = await self._setup_lesson(phrase_text="Zdravo svet")

        # Pre-create a cloze card keyed by the surface form, not the lemma
        pre_unit = SyntacticUnit(
            text="zdravo",
            translation="hello",
            word_count=1,
            difficulty=1,
            source="test",
            lemma="zdravo",
            card_type="cloze",
            source_sentence="Zdravo svet",
        )
        db.add_collocation(pre_unit, language_code="sl")
        pre_id, _ = db.get_collocation_by_lemma_with_id("zdravo")
        assert pre_id is not None

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert response.status_code == 200

        # No new card was created for the dictionary lemma (surface-keyed one was reused)
        assert db.get_collocation_by_lemma("pozdrav") is None

        # Audio was synthesized for the pre-existing card, not a new one
        assert audio_mock.await_args is not None
        call_ids = [call.args[1] for call in audio_mock.await_args_list]
        assert pre_id in call_ids

    async def test_save_creates_vocab_for_unknown_content_word(self):
        """Unknown content-word lemma → vocab row, state='new', both directions present."""

        db = await self._setup_lesson()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert response.status_code == 200

        item = db.get_collocation_by_lemma("banka")
        assert item is not None
        assert item.syntactic_unit.card_type == "vocab"
        assert Direction.RECOGNITION in item.directions
        assert Direction.PRODUCTION in item.directions
        assert item.directions[Direction.RECOGNITION].state == SRSState.NEW
        assert item.directions[Direction.RECOGNITION].reps == 0

    async def test_save_creates_no_morphology_clozes_after_phase_4b(self):
        """Phase 4b: the save on a lesson with inflected A1 surfaces creates zero morphology clozes."""
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        lesson = Lesson(
            title="Day 1",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(
                            text="Grem v Ljubljano. Sem v hotelu.",
                            voice_id="female-1",
                            language_code="sl",
                            role="female-1",
                        ),
                    ],
                )
            ],
            key_phrases=[],
            generation_metadata={
                "token_glosses": {},
                "sentence_translations": {
                    "Grem v Ljubljano. Sem v hotelu.": "I'm going to Ljubljana. I'm at the hotel."
                },
                "morphology_focus": [
                    {"lemma": "ljubljana", "surface": "Ljubljano", "feature": "noun:acc:sg", "gloss": "Ljubljana"},
                ],
            },
        )
        db = SRSDatabase(":memory:")
        store = ContentStore(":memory:")
        store.save_lesson("phase-4b-1", "curriculum-1", 1, lesson)
        app.state.srs_db = db
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/phase-4b-1/grade", json={})
        assert response.status_code == 200

        with db._get_conn() as conn:
            rows = conn.execute(
                "SELECT COUNT(*) AS cnt FROM collocations WHERE card_type = 'cloze' AND disambig_key LIKE 'morph:%'",
            ).fetchall()
        assert rows[0]["cnt"] == 0, "Phase 4b: the save should create zero morphology clozes"

    async def test_save_skips_cloze_and_non_slovene_content_still_created(self):
        """Non-Slovene lesson: content words created as vocab (no en function-word list)."""

        db = await self._setup_lesson(
            phrase_text="Where is the bank?",
            language_code="en",
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert response.status_code == 200

        # English words are all "content" (no function-word list for en) → created as vocab
        for lemma in ("where", "is", "the", "bank"):
            item = db.get_collocation_by_lemma(lemma)
            assert item is not None, f"{lemma} should be created as vocab"
            assert item.syntactic_unit.card_type == "vocab"
        # Cloze card type should not appear
        assert not any(
            db.get_collocation_by_lemma(lemma).syntactic_unit.card_type == "cloze"
            for lemma in ("where", "is", "the", "bank")
        )

    async def test_save_cloze_returns_card_type_and_source_sentence_via_api(self):
        """Cloze items expose card_type and source_sentence via the items API."""
        await self._setup_lesson()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/srs/content/lesson-1/grade", json={})

            response = await client.get("/api/srs/items", params={"limit": 50})
        assert response.status_code == 200
        items = {i["text"]: i for i in response.json()["items"]}

        kje = items.get("kje")
        assert kje is not None
        assert kje["card_type"] == "cloze"
        assert kje["source_sentence"] == "{{c1::Kje}} je banka?"

        banka = items.get("banka")
        assert banka is not None
        assert banka["card_type"] == "vocab"

    async def test_save_cloze_response_state_reflects_production_direction(self):
        """`_item_to_dict` for cloze items reads state from PRODUCTION."""

        db = await self._setup_lesson()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/srs/content/lesson-1/grade", json={})

            item = db.get_collocation_by_lemma("kje")
            assert item is not None
            item.directions[Direction.PRODUCTION].state = SRSState.LEARNING
            item.directions[Direction.PRODUCTION].reps = 2
            db.update_direction(item.guid, Direction.PRODUCTION, item.directions[Direction.PRODUCTION])

            response = await client.get("/api/srs/items", params={"limit": 50})
        assert response.status_code == 200
        items = {i["text"]: i for i in response.json()["items"]}
        kje = items["kje"]
        assert kje["state"] == "learning"
        assert kje["reps"] == 2

    async def test_save_no_longer_creates_key_phrase_cards(self):
        """Untracked key phrases are not created; only lemma cards are created."""
        from app.storage.store import ContentStore

        db = await self._setup_lesson()
        store: ContentStore = app.state.content_store
        lesson = store.get_lesson("lesson-1")
        assert lesson is not None
        lesson.key_phrases = [
            KeyPhraseInfo(phrase="dober dan", translation="good day"),
            KeyPhraseInfo(phrase="hvala lepa", translation="thank you very much"),
        ]
        store.save_lesson("lesson-1", "curriculum-1", 1, lesson)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert response.status_code == 200

        assert db.get_collocation("dober dan") is None
        assert db.get_collocation("hvala lepa") is None

        assert db.get_collocation_by_lemma("kje") is not None
        banka = db.get_collocation_by_lemma("banka")
        assert banka is not None
        assert banka.syntactic_unit.card_type == "vocab"

    # ── Key-phrase auto-grade tests ──────────────────────────────────────

    async def test_save_creates_cloze_with_sentence_translation_from_metadata(self):
        """New cloze uses sentence_translations from lesson.generation_metadata."""
        from app.storage.store import ContentStore

        db = await self._setup_lesson()
        store: ContentStore = app.state.content_store
        lesson = store.get_lesson("lesson-1")
        lesson.generation_metadata = {"sentence_translations": {"Kje je banka?": "Where is the bank?"}}
        store.save_lesson("lesson-1", "curriculum-1", 1, lesson)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/srs/content/lesson-1/grade", json={})

        item_kje = db.get_collocation_by_lemma("kje")
        assert item_kje is not None
        assert item_kje.syntactic_unit.source_sentence_translation == "Where is the bank?"

    async def test_save_creates_cloze_with_sentence_translation_from_translated_section(self):
        """When metadata is missing, the save falls back to deriving from TRANSLATED section."""
        from app.storage.store import ContentStore

        db = await self._setup_lesson()
        store: ContentStore = app.state.content_store
        lesson = store.get_lesson("lesson-1")
        # No sentence_translations in metadata; emulate pre-Layer-N stored lesson
        lesson.generation_metadata = {}
        lesson.sections.append(
            Section(
                section_type=SectionType.TRANSLATED,
                phrases=[
                    Phrase(text="Kje je banka?", voice_id="v", language_code="sl"),
                    Phrase(text="Where is the bank?", voice_id="v", language_code="en"),
                ],
            )
        )
        store.save_lesson("lesson-1", "curriculum-1", 1, lesson)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/srs/content/lesson-1/grade", json={})

        item_kje = db.get_collocation_by_lemma("kje")
        assert item_kje is not None
        assert item_kje.syntactic_unit.source_sentence_translation == "Where is the bank?"

    async def test_save_backfills_existing_cloze_sentence_translation(self):
        """Existing cloze with empty sentence_translation gets populated and marked dirty."""
        from app.storage.store import ContentStore

        db = await self._setup_lesson()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/srs/content/lesson-1/grade", json={})

        item_kje = db.get_collocation_by_lemma("kje")
        assert item_kje is not None
        assert item_kje.syntactic_unit.source_sentence_translation == ""

        # Simulate "card already in Anki" so sync_push will see it: stamp anki_note_id.
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET anki_note_id = 9999 WHERE guid = ?", (item_kje.guid,))
            conn.commit()

        # Re-load lesson with TRANSLATED section so the save has source data
        store: ContentStore = app.state.content_store
        lesson = store.get_lesson("lesson-1")
        lesson.generation_metadata = {"sentence_translations": {"Kje je banka?": "Where is the bank?"}}
        store.save_lesson("lesson-1", "curriculum-1", 1, lesson)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={"studied": True})
        assert response.status_code == 200

        item_kje = db.get_collocation_by_lemma("kje")
        assert item_kje.syntactic_unit.source_sentence_translation == "Where is the bank?"

        dirty = db.get_dirty_fields(item_kje.guid)
        assert "sentence_translation" in dirty.split(",")

    async def _cloze_with_own_sentence(self, own_sentence: str):
        """A `kje` cloze minted from an EARLIER lesson: empty translation, its own
        sentence, already in Anki (so a backfill marks it dirty for push)."""
        db = await self._setup_lesson()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/srs/content/lesson-1/grade", json={})
        item = db.get_collocation_by_lemma("kje")
        assert item.syntactic_unit.card_type == "cloze"
        with db._get_conn() as conn:
            conn.execute(
                "UPDATE collocations SET source_sentence = ?, sentence_translation = '', anki_note_id = 9999"
                " WHERE guid = ?",
                (own_sentence, item.guid),
            )
            conn.commit()
        return db, item.guid

    async def test_save_never_backfills_a_cloze_with_another_sentences_translation(self):
        """The cloze's own sentence is not in this lesson → its translation stays empty.

        Regression (tunatale-u8nz.19, 2026-09-26): the backfill looked up the
        translation of the lesson's FIRST sentence containing the lemma. For a
        cloze on a frequent word (`sa`, `ang`, `mga` in Cebuano) that is almost
        never the cloze's own sentence, so every save stamped an unrelated
        English line onto the card and marked it dirty for Anki.
        """
        from app.storage.store import ContentStore

        db, guid = await self._cloze_with_own_sentence("Zdravo, {{c1::kje}} ste?")
        store: ContentStore = app.state.content_store
        lesson = store.get_lesson("lesson-1")
        lesson.generation_metadata = {"sentence_translations": {"Kje je banka?": "Where is the bank?"}}
        store.save_lesson("lesson-1", "curriculum-1", 1, lesson)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert response.status_code == 200

        item = db.get_collocation_by_lemma("kje")
        assert item.syntactic_unit.source_sentence_translation == ""
        assert "sentence_translation" not in (db.get_dirty_fields(guid) or "").split(",")

    async def test_save_backfills_a_cloze_from_its_own_sentence_not_the_first(self):
        """The lemma's FIRST sentence in the lesson is a different one; the cloze
        gets the translation of the sentence it was made from."""
        from app.storage.store import ContentStore

        db, guid = await self._cloze_with_own_sentence("Zdravo, {{c1::kje}} ste")
        store: ContentStore = app.state.content_store
        lesson = store.get_lesson("lesson-1")
        lesson.sections[0].phrases.append(
            Phrase(text="Zdravo, kje ste?", voice_id="female-1", language_code="sl", role="female-1")
        )
        lesson.generation_metadata = {
            "sentence_translations": {
                "Kje je banka?": "Where is the bank?",
                "Zdravo, kje ste?": "Hello, where are you?",
            }
        }
        store.save_lesson("lesson-1", "curriculum-1", 1, lesson)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert response.status_code == 200

        item = db.get_collocation_by_lemma("kje")
        assert item.syntactic_unit.source_sentence_translation == "Hello, where are you?"
        assert "sentence_translation" in db.get_dirty_fields(guid).split(",")

    async def test_save_skips_key_phrase_when_cloze(self):
        """Key phrase existing as cloze (defensive) → skip, no crash."""
        from app.models.syntactic_unit import SyntacticUnit
        from app.storage.store import ContentStore

        db = await self._setup_lesson()
        store: ContentStore = app.state.content_store
        lesson = store.get_lesson("lesson-1")
        lesson.key_phrases = [KeyPhraseInfo(phrase="dober dan", translation="good day")]
        store.save_lesson("lesson-1", "curriculum-1", 1, lesson)

        unit = SyntacticUnit(text="dober dan", translation="good day", word_count=2, difficulty=1, source="test")
        db.add_collocation(unit, language_code="sl")

        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET card_type = 'cloze' WHERE text = 'dober dan'")
            conn.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert response.status_code == 200

        item = db.get_collocation("dober dan")
        assert item.syntactic_unit.card_type == "cloze"

    async def test_save_skips_key_phrase_without_recognition_direction(self):
        """Key phrase existing without RECOGNITION direction (defensive) → skip, no crash."""
        from app.models.syntactic_unit import SyntacticUnit
        from app.storage.store import ContentStore

        db = await self._setup_lesson()
        store: ContentStore = app.state.content_store
        lesson = store.get_lesson("lesson-1")
        lesson.key_phrases = [KeyPhraseInfo(phrase="dober dan", translation="good day")]
        store.save_lesson("lesson-1", "curriculum-1", 1, lesson)

        unit = SyntacticUnit(text="dober dan", translation="good day", word_count=2, difficulty=1, source="test")
        db.add_collocation(unit, language_code="sl")

        with db._get_conn() as conn:
            conn.execute(
                "DELETE FROM collocation_directions WHERE collocation_id = (SELECT id FROM collocations WHERE text = 'dober dan') AND direction = 'recognition'"
            )
            conn.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert response.status_code == 200

    async def test_save_skips_existing_cloze_with_populated_sentence_translation(self):
        """Existing cloze already has sentence_translation → no re-backfill, dirty_fields unchanged."""
        db = await self._setup_lesson()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/srs/content/lesson-1/grade", json={})

        # Manually set sentence_translation to simulate already-backfilled state
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET sentence_translation = 'already set' WHERE text = 'kje'")
            conn.commit()
        # Clear dirty fields to verify they aren't re-marked
        item = db.get_collocation_by_lemma("kje")
        db.set_dirty_fields(item.guid, "")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={"studied": True})
        assert response.status_code == 200

        item = db.get_collocation_by_lemma("kje")
        assert item.syntactic_unit.source_sentence_translation == "already set"
        dirty = db.get_dirty_fields(item.guid)
        assert dirty == ""  # not re-marked

    # ── Edge cases for _listen_grade_class ──

    async def test_save_skips_vocab_without_recognition_direction(self):
        """Line 314 via the save: vocab card without RECOGNITION direction → skip (no crash)."""

        db = await self._setup_lesson(phrase_text="testword")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/srs/content/lesson-1/grade", json={})

        with db._get_conn() as conn:
            conn.execute(
                "DELETE FROM collocation_directions WHERE collocation_id = (SELECT id FROM collocations WHERE lemma = 'testword') AND direction = 'recognition'",
            )
            conn.commit()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-1/grade", json={"studied": True})
        assert response.status_code == 200

    async def test_save_existing_cloze_audio_uses_raw_sentence(self, monkeypatch):
        """Existing cloze audio backfill reads the raw sentence, not the pre-clozed
        source_sentence (which contains {{c1::…}} markup under Phase-2b)."""
        from datetime import date

        import app.api.srs as srs_mod
        from app.models.srs_item import DirectionState
        from app.models.syntactic_unit import SyntacticUnit
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        db = SRSDatabase(":memory:")
        app.state.srs_db = db

        # Seed a cloze row with pre-clozed source_sentence (simulating Phase-2b
        # storage) and no sentence audio.
        cloze_unit = SyntacticUnit(
            text="je",
            translation="is",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="je",
            card_type="cloze",
            source_sentence="Kje {{c1::je}} banka?",
        )
        cloze_dir = {
            Direction.PRODUCTION: DirectionState(
                Direction.PRODUCTION,
                date.today(),
                state=SRSState.NEW,
            )
        }
        db.upsert_by_guid(cloze_unit, "sl", cloze_dir)

        audio_mock = AsyncMock()
        monkeypatch.setattr(srs_mod, "synthesize_cloze_audios", audio_mock)

        store = ContentStore(":memory:")
        app.state.content_store = store
        app.state.language = None
        lesson = Lesson(
            title="Day 1",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(text="Kje je banka?", voice_id="female-1", language_code="sl", role="female-1"),
                    ],
                )
            ],
            key_phrases=[],
        )
        store.save_lesson("lesson-a", "curriculum-1", 1, lesson)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-a/grade", json={})
        assert response.status_code == 200

        assert len(audio_mock.await_args_list) > 0
        for call in audio_mock.await_args_list:
            sent = call.args[2]
            assert isinstance(sent, str), f"sentence arg is not str: {sent!r}"
            assert "{{c1" not in sent, f"sentence arg contains cloze markup: {sent!r}"
            assert sent == "Kje je banka?"


class TestBumpGradeClock:
    """tt_revlog.id is a ms-epoch PK behind INSERT OR IGNORE — a multi-grade
    listen must never mint the same millisecond twice or rows silently drop."""

    def test_same_millisecond_calls_yield_strictly_increasing_unique_ids(self):
        from app.api.srs import _bump_grade_clock

        last = 0
        seen = []
        for _ in range(50):
            now, last = _bump_grade_clock(last)
            assert int(now.timestamp() * 1000) == last
            seen.append(last)
        assert len(set(seen)) == 50
        assert seen == sorted(seen)


class TestListenGradeClass:
    """Direct unit tests for _listen_grade_class edge cases."""

    def test_rec_is_none_returns_none(self):
        from datetime import date as _date

        from app.api.srs import _listen_grade_class
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(_date.today(), time.max).isoformat()
        assert _listen_grade_class(None, today_start, today_end, end_of_day_utc=end_of_day_utc) is None

    def test_legacy_date_last_review_returns_due(self):
        from datetime import date

        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(date.today(), time.max).isoformat()
        rec = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            state=SRSState.REVIEW,
            reps=5,
            last_review=date(2026, 5, 1),
        )
        assert _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) == "due"

    def test_review_future_due_returns_ahead(self):
        from datetime import date, timedelta

        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(date.today(), time.max).isoformat()
        rec = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=5), time(4, 0), tzinfo=UTC),
            state=SRSState.REVIEW,
            reps=5,
            last_review=datetime.now(UTC) - timedelta(days=10),
        )
        assert _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) == "ahead"

    def test_review_due_today_returns_due(self):
        from datetime import date, timedelta

        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(date.today(), time.max).isoformat()
        rec = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            state=SRSState.REVIEW,
            reps=5,
            last_review=datetime.now(UTC) - timedelta(days=10),
        )
        assert _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) == "due"

    def test_review_already_graded_today_returns_none(self):
        from datetime import date

        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(date.today(), time.max).isoformat()
        rec = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            state=SRSState.REVIEW,
            reps=5,
            last_review=datetime.now(UTC),
        )
        assert _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) is None

    def test_learning_returns_learning(self):
        from datetime import date

        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(date.today(), time.max).isoformat()
        rec = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            state=SRSState.LEARNING,
            reps=1,
        )
        assert _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) == "learning"

    def test_relearning_returns_learning(self):
        from datetime import date

        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(date.today(), time.max).isoformat()
        rec = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            state=SRSState.RELEARNING,
            reps=3,
        )
        assert _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) == "learning"

    def test_review_overdue_returns_due(self):
        from datetime import date, timedelta

        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(date.today(), time.max).isoformat()
        rec = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() - timedelta(days=7), time(4, 0), tzinfo=UTC),
            state=SRSState.REVIEW,
            reps=5,
            last_review=datetime.now(UTC) - timedelta(days=10),
        )
        assert _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) == "due"

    def test_review_future_due_already_graded_today_returns_none(self):
        """The once-per-day window applies to the ahead class too."""
        from datetime import date, timedelta

        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(date.today(), time.max).isoformat()
        rec = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=5), time(4, 0), tzinfo=UTC),
            state=SRSState.REVIEW,
            reps=5,
            last_review=datetime.now(UTC),
        )
        assert _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) is None

    def test_review_no_last_review_future_due_returns_ahead(self):
        """last_review gates only the once-per-day window — a card never
        graded locally (e.g. imported/synced) classifies by due_at, not
        as due-by-default."""
        from datetime import date, timedelta

        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(date.today(), time.max).isoformat()
        rec = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() + timedelta(days=5), time(4, 0), tzinfo=UTC),
            state=SRSState.REVIEW,
            reps=5,
            last_review=None,
        )
        assert _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) == "ahead"

    def test_review_no_last_review_past_due_returns_due(self):
        from datetime import date, timedelta

        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(date.today(), time.max).isoformat()
        rec = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today() - timedelta(days=1), time(4, 0), tzinfo=UTC),
            state=SRSState.REVIEW,
            reps=5,
            last_review=None,
        )
        assert _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) == "due"

    def test_review_null_due_at_returns_ahead(self):
        """count_review_due_collocations does not count NULL due_at as due,
        so the class boundary must not either."""
        from datetime import date, timedelta

        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(date.today(), time.max).isoformat()
        rec = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=None,
            state=SRSState.REVIEW,
            reps=5,
            last_review=datetime.now(UTC) - timedelta(days=10),
        )
        assert _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) == "ahead"

    def test_new_state_returns_new(self):
        """A NEW-state card is surfaced, not dropped (2026-08).

        This used to assert ``None``: a carded-but-never-introduced lemma was
        invisible to both the preview and the commit, so the lesson stats line
        counted it as "new" while the preview showed no row for it at all.
        Introduction is now offered, capped by the shared introduction budget.
        """
        from datetime import date

        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        today = anki_today()
        today_start, today_end = anki_day_bounds_utc_dt(today)
        end_of_day_utc = datetime.combine(date.today(), time.max).isoformat()
        rec = DirectionState(
            direction=Direction.RECOGNITION,
            due_at=datetime.combine(date.today(), time(4, 0), tzinfo=UTC),
            state=SRSState.NEW,
            reps=0,
        )
        assert _listen_grade_class(rec, today_start, today_end, end_of_day_utc=end_of_day_utc) == "new"


class TestListenWindowUsesAnkiRollover:
    """Regression (docs/master-cleanup-list-2026-07.md item 1): mark_lesson_listened's
    grade-eligibility window must anchor on Anki's 4 AM local rollover, not local
    midnight. A card graded late the previous evening is still within the SAME
    active Anki day when `now` sits in [midnight, 4 AM) local — Anki's rollover
    hasn't happened yet — so it must still block a same-Anki-day regrade.

    The old local-midnight window (`date.today()` + `combine(time(0))`) would
    wrongly treat that late-evening grade as "not today" once local midnight
    passed, re-eligible-izing a card Anki still considers freshly graded.
    """

    def test_late_evening_grade_still_blocks_regrade_before_rollover(self):
        """Zone-independent by construction — see the timedelta anchoring below.

        This test used to pin `now` and `last_review` as UTC literals (02:00 and
        the prior 23:00) while describing a scenario defined in LOCAL time. Those
        agree only while the host offset is under UTC+5: at +5 the 23:00 UTC
        "late prior evening" lands at or past the 04:00 local rollover and so
        belongs to the NEXT Anki day, at which point the fixture is asserting
        something it does not mean and the production code correctly disagrees.
        It failed from Asia/Tokyo eastward, and neither gate could see it because
        both ran inside the passing band (EDT locally, UTC in CI).
        """
        from app.api.srs import _listen_grade_class
        from app.models.srs_item import DirectionState
        from app.srs.anki_mirror.rollover import anki_day_bounds_utc_dt, anki_today

        # The scenario is defined in LOCAL wall-clock time, so build it that way
        # and let the rollover arithmetic do the UTC conversion.
        #
        # ⚠️ `now` must be LOCAL-aware, not UTC-aware, and that is not a style
        # choice — the two rollover helpers disagree when handed an aware `now`
        # in some other zone. `anki_day_bounds_utc_dt` does
        # `now.astimezone(local_tz)` and computes in local; `anki_today` ->
        # `local_today_rollover` promotes only NAIVE input and otherwise keeps
        # the datetime's own tz, so a UTC-aware `now` gets UTC-day arithmetic.
        # Feeding one UTC-aware `now` to both is what made the old fixture
        # zone-dependent: it took the day from UTC and the bounds from local, and
        # those stop agreeing at UTC+5. Deriving local_tz with the SAME
        # expression the production module uses means the test cannot disagree
        # with it about the zone.
        local_tz = datetime.now().astimezone().tzinfo

        # 02:00 local: after midnight, before the 04:00 rollover — the window
        # whose whole point is that Anki still calls it yesterday.
        now = datetime(2026, 5, 9, 2, 0, tzinfo=local_tz)
        # 23:00 local the prior evening — same Anki day, and the grade that must
        # still block a regrade.
        last_review = now - timedelta(hours=3)

        day = anki_today(now)
        day_start, day_end = anki_day_bounds_utc_dt(day, now)

        # Preconditions, asserted rather than assumed. Without these a future
        # change to the rollover arithmetic could quietly turn this into a
        # tautology about some other day and it would still pass.
        assert day == datetime(2026, 5, 8).date(), "02:00 local belongs to the PREVIOUS Anki day"
        assert day_start <= last_review < day_end, "last_review must be the SAME Anki day as now"
        assert day_start <= now.astimezone(UTC) < day_end, "now must be inside the Anki day under test"

        end_of_day_utc = datetime.combine(day, time.max).isoformat()

        rec = DirectionState(
            direction=Direction.RECOGNITION,
            state=SRSState.REVIEW,
            due_at=day_start,
            reps=5,
            last_review=last_review,
        )
        assert _listen_grade_class(rec, day_start, day_end, end_of_day_utc=end_of_day_utc) is None, (
            "a card graded late the prior evening is still 'today' by Anki's "
            "4 AM rollover and must not be regraded before rollover"
        )


async def test_save_repairs_an_existing_clozes_only_verb_cloze(monkeypatch):
    """A Save repairs an existing Slovene *biti* conjugation cloze, as /listen did.

    The plan skips a clozes-only lemma (it gets no base card), but its existing
    conjugation cloze still gets the lesson's sentence translation (marked dirty,
    so sync pushes it) and its missing sentence audio. PR #512 review F3: the
    first version of the Save's repairs skipped the lemma before looking for it.
    """
    import app.api.srs as srs_mod
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    monkeypatch.setattr(
        srs_mod,
        "lemmatize_surfaces_in_context",
        lambda surfaces, text, lemmatizer, language_code, db=None, model_version="": [
            "biti" if s.lower() == "sem" else s.lower() for s in surfaces
        ],
    )
    audio = AsyncMock()
    monkeypatch.setattr(srs_mod, "synthesize_cloze_audios", audio)
    lesson = Lesson(
        title="Day 1",
        language_code="sl",
        key_phrases=[],
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text="Sem doma.", voice_id="female-1", language_code="sl", role="female-1")],
            )
        ],
    )
    lesson.generation_metadata = {"sentence_translations": {"Sem doma.": "I am home."}}
    db, store = SRSDatabase(":memory:"), ContentStore(":memory:")
    store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
    app.state.srs_db, app.state.content_store = db, store
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        made = await c.post(
            "/api/srs/inflection-clozes",
            json={
                "surface": "sem",
                "lemma": "biti",
                "feature": "verb:1sg",
                "sentence": "Sem doma.",
                "language_code": "sl",
            },
        )
        assert made.status_code == 200, made.text
        cid = made.json()["id"]
        # A cloze made without the lesson's context: no translation, no sentence audio.
        with db._get_conn() as conn:
            conn.execute("UPDATE collocations SET sentence_translation = '', anki_note_id = 9999 WHERE id = ?", (cid,))
            conn.commit()
        assert db.get_sentence_audio_filename(cid) is None
        audio.reset_mock()

        saved = await c.post("/api/srs/content/lesson-1/grade", json={})
        assert saved.status_code == 200, saved.text

    _, item, _ = db.get_collocation_by_id(cid)
    assert item.syntactic_unit.source_sentence_translation == "I am home."
    assert "sentence_translation" in db.get_dirty_fields(item.guid)
    assert [call.args[1:3] for call in audio.call_args_list] == [(cid, "Sem doma.")]
