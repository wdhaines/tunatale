"""Tests for listen creation endpoints."""

from __future__ import annotations

from datetime import UTC, datetime

from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.lesson import KeyPhraseInfo, Lesson, Phrase, Section, SectionType
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401


class TestRankListenCandidates:
    """_rank_listen_candidates (plan D2): untracked key phrases first (lesson
    order), then untracked lemmas by in-lesson occurrence count descending,
    ties broken by first appearance (the order of the input list)."""

    def test_key_phrases_before_lemmas(self):
        from app.api.srs import _rank_listen_candidates

        ranked = _rank_listen_candidates(["kp1", "kp2"], ["a", "b"], {"a": 5, "b": 1})
        assert ranked == [("kp", "kp1"), ("kp", "kp2"), ("lemma", "a"), ("lemma", "b")]

    def test_lemmas_sorted_by_occurrence_desc(self):
        from app.api.srs import _rank_listen_candidates

        ranked = _rank_listen_candidates([], ["a", "b", "c"], {"a": 1, "b": 3, "c": 2})
        assert ranked == [("lemma", "b"), ("lemma", "c"), ("lemma", "a")]

    def test_ties_keep_first_appearance_order(self):
        from app.api.srs import _rank_listen_candidates

        ranked = _rank_listen_candidates([], ["x", "y", "z"], {"x": 2, "y": 2, "z": 2})
        assert ranked == [("lemma", "x"), ("lemma", "y"), ("lemma", "z")]

    def test_empty_inputs(self):
        from app.api.srs import _rank_listen_candidates

        assert _rank_listen_candidates([], [], {}) == []


class TestListenStagedCreation:
    """Staged, budget-capped creation through the Grade save (plan Step 3).

    Budget = max(0, daily_new_cap − introduced_today − created_today_still_new);
    candidates ranked by _rank_listen_candidates. Grading and backfills of
    existing cards stay unconditional (plan D5)."""

    def _lesson(self, phrases, key_phrases=None, language_code="sl"):
        return Lesson(
            title="Day 1",
            language_code=language_code,
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(text=t, voice_id="female-1", language_code=language_code, role="female-1")
                        for t in phrases
                    ],
                )
            ],
            key_phrases=key_phrases or [],
        )

    def _setup(self, lesson):
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        db = SRSDatabase(":memory:")
        store = ContentStore(":memory:")
        store.save_lesson("lesson-1", "curriculum-1", 1, lesson)
        app.state.srs_db = db
        app.state.content_store = store
        return db

    async def _save(self, body: dict | None = None):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/srs/content/lesson-1/grade", json=body or {})
        assert resp.status_code == 200
        return resp.json()

    async def test_save_no_longer_creates_key_phrase_cards(self):
        """Untracked key phrases are skipped; only lemmas are created."""
        db = self._setup(
            self._lesson(
                ["banka banka banka"],
                key_phrases=[KeyPhraseInfo(phrase="dober dan", translation="good day")],
            )
        )
        db.set_anki_state_cache("daily_new_cap", "10")

        data = await self._save()

        assert db.get_collocation("dober dan") is None
        assert data["created"] == 1
        assert db.get_collocation_by_lemma("banka") is not None

    async def test_same_day_resave_creates_zero(self):
        db = self._setup(self._lesson(["banka center hotel kava mesto"]))
        db.set_anki_state_cache("daily_new_cap", "2")

        first = await self._save()
        assert first["created"] == 2
        assert first["listen_count"] == 1

        second = await self._save({})
        assert second["created"] == 0
        assert second["listen_count"] == 1  # one study a day (tunatale-u3th)
        assert db.count_collocations() == 2

    async def test_introduced_today_netting_shrinks_budget(self):
        from app.models.syntactic_unit import SyntacticUnit

        db = self._setup(self._lesson(["banka center hotel kava mesto"]))
        db.set_anki_state_cache("daily_new_cap", "3")
        # One collocation introduced today (left NEW, introduced_at stamped):
        # charges the budget via introduced_today, not created_today_still_new.
        db.add_collocation(
            SyntacticUnit(text="stara", translation="old", word_count=1, difficulty=1, source="llm"),
            language_code="sl",
        )
        now_iso = datetime.now(UTC).isoformat()
        with db._get_conn() as conn:
            conn.execute(
                "UPDATE collocation_directions SET state='learning', introduced_at=?"
                " WHERE collocation_id=(SELECT id FROM collocations WHERE text='stara')",
                (now_iso,),
            )
            conn.commit()

        data = await self._save()

        assert data["created"] == 2

    async def test_fully_acquired_lesson_creates_and_remains_zero(self):
        db = self._setup(self._lesson(["banka center"]))
        db.set_anki_state_cache("daily_new_cap", "10")

        first = await self._save()
        assert first["created"] == 2

        second = await self._save({})
        assert second["created"] == 0
        assert second["listen_count"] == 1  # one study a day (tunatale-u3th)

    async def test_backfills_still_run_at_budget_zero(self):
        from app.storage.store import ContentStore

        db = self._setup(self._lesson(["Kje je banka?"]))
        db.set_anki_state_cache("daily_new_cap", "10")
        await self._save()
        kje = db.get_collocation_by_lemma("kje")
        assert kje is not None
        assert kje.syntactic_unit.source_sentence_translation == ""

        db.set_anki_state_cache("daily_new_cap", "0")
        store: ContentStore = app.state.content_store
        lesson = store.get_lesson("lesson-1")
        lesson.generation_metadata = {"sentence_translations": {"Kje je banka?": "Where is the bank?"}}
        store.save_lesson("lesson-1", "curriculum-1", 1, lesson)

        data = await self._save({})

        assert data["created"] == 0
        kje = db.get_collocation_by_lemma("kje")
        assert kje.syntactic_unit.source_sentence_translation == "Where is the bank?"

    async def test_single_word_key_phrase_shared_with_lemma_not_double_created(self):
        db = self._setup(self._lesson(["banka"], key_phrases=[KeyPhraseInfo(phrase="banka", translation="bank")]))
        db.set_anki_state_cache("daily_new_cap", "10")

        data = await self._save()

        assert data["created"] == 1
        assert db.count_collocations() == 1

    async def test_duplicate_key_phrase_not_double_created(self):
        db = self._setup(
            self._lesson(
                ["banka"],
                key_phrases=[
                    KeyPhraseInfo(phrase="dober dan", translation="good day"),
                    KeyPhraseInfo(phrase="dober dan", translation="good day"),
                ],
            )
        )
        db.set_anki_state_cache("daily_new_cap", "10")

        data = await self._save()

        assert data["created"] == 1
        assert db.count_collocations() == 1

    async def test_norwegian_verb_lemma_gets_infinitive_marker(self, monkeypatch):
        """A Norwegian VERB creation candidate fronts as "å " + lemma."""
        import app.api.srs as srs_mod
        from app.srs.lemmatizer import TokenAnalysis
        from tests._helpers.lemmatizer import StubLemmatizer

        stub = StubLemmatizer()
        stub.set_sentence(
            "Jeg lyver",
            [
                TokenAnalysis(surface="Jeg", lemma="jeg", upos="PRON"),
                TokenAnalysis(surface="lyver", lemma="lyve", upos="VERB"),
            ],
        )
        monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: stub)

        db = self._setup(self._lesson(["Jeg lyver"], language_code="no"))
        db.set_anki_state_cache("daily_new_cap", "10")

        data = await self._save()

        assert data["created"] == 2
        coll = db.get_collocation_by_lemma("lyve")
        assert coll is not None
        assert coll.syntactic_unit.text == "å lyve"
        assert coll.syntactic_unit.card_type == "vocab"

    async def test_norwegian_verb_media_fetch_uses_bare_lemma(self, monkeypatch):
        """The Forvo/Pixabay fetch in the save path stays keyed on the bare lemma."""
        import app.api.srs as srs_mod
        from app.cards.media import vocab_media
        from app.cards.media.pipeline import MediaResult
        from app.config import settings
        from app.srs.lemmatizer import TokenAnalysis
        from tests._helpers.lemmatizer import StubLemmatizer

        stub = StubLemmatizer()
        stub.set_sentence(
            "Jeg lyver",
            [
                TokenAnalysis(surface="Jeg", lemma="jeg", upos="PRON"),
                TokenAnalysis(surface="lyver", lemma="lyve", upos="VERB"),
            ],
        )
        monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: stub)
        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")
        fetched: list[str] = []

        async def _query(_word, _english, **_kw):
            return "a clear depiction"

        async def _fetch(word, _english, **kw):
            fetched.append(word)
            # The real pipeline's contract: image_query == "" skips the image
            # (fetch_card_media). A stub that ignored it would overwrite a DRAWN
            # picture with a photo that production never fetches.
            image = None if kw.get("image_query") == "" else b"I"
            return MediaResult(audio_bytes=b"A", audio_source="forvo", image_bytes=image, image_ext="jpg")

        monkeypatch.setattr(vocab_media, "generate_image_query", _query)
        monkeypatch.setattr(vocab_media, "fetch_card_media", _fetch)

        lesson = self._lesson(["Jeg lyver"], language_code="no")
        # A real lesson carries the LLM's per-token glosses; "jeg" needs its gloss
        # for the pronoun picture's guard to confirm the sense (tunatale-3rxu).
        lesson.generation_metadata = {"token_glosses": {"jeg": "I", "lyve": "to lie"}}
        db = self._setup(lesson)
        db.set_anki_state_cache("daily_new_cap", "10")

        data = await self._save()

        assert data["created"] == 2
        # The point of this test: the fetch is keyed on the bare lemma "lyve",
        # never the surface "lyver". Since tunatale-3rxu "jeg" is a PICTURE card,
        # not a cloze, so it is fetched too — for its audio only, because its
        # image is drawn rather than searched for.
        assert sorted(fetched) == ["jeg", "lyve"]
        with db._get_conn() as conn:
            (jeg_id,) = conn.execute("SELECT id FROM collocations WHERE lemma = 'jeg'").fetchone()
        assert db.get_image_filename(jeg_id).startswith("pronoun_i_")
        coll = db.get_collocation_by_lemma("lyve")
        assert coll is not None
        assert coll.syntactic_unit.text == "å lyve"

    async def test_norwegian_non_verb_lemma_stays_bare(self, monkeypatch):
        """A Norwegian NOUN creation candidate keeps its bare lemma front."""
        import app.api.srs as srs_mod
        from app.srs.lemmatizer import TokenAnalysis
        from tests._helpers.lemmatizer import StubLemmatizer

        stub = StubLemmatizer()
        stub.set_sentence(
            "Kaffe",
            [TokenAnalysis(surface="Kaffe", lemma="kaffe", upos="NOUN")],
        )
        monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: stub)

        db = self._setup(self._lesson(["Kaffe"], language_code="no"))
        db.set_anki_state_cache("daily_new_cap", "10")

        data = await self._save()

        assert data["created"] == 1
        coll = db.get_collocation_by_lemma("kaffe")
        assert coll is not None
        assert coll.syntactic_unit.text == "kaffe"


class TestLemmaPlausibilityBulkPath:
    """End-to-end wiring of the lemma-plausibility guard on the BULK creation
    path (the Grade save, source='llm') — the path that produced the
    reported `trø` bug.

    Stanza lemmatizes `trøtt` (adjective, "tired") to `trø` (an unrelated verb,
    "to tread"). The gloss is right for the surface; the HEADWORD would teach
    the wrong word. On rejection the headword falls back to the surface as it
    appeared — never a skipped card.
    """

    def _setup(self, phrase_text):
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        lesson = Lesson(
            title="Day 1",
            language_code="no",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(text=phrase_text, voice_id="female-1", language_code="no", role="female-1"),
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

    async def _save(self):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/srs/content/lesson-1/grade", json={})
        assert resp.status_code == 200
        return resp.json()

    async def test_creation_falls_back_to_the_surface(self, monkeypatch):
        import app.api.srs as srs_mod
        from app.srs.lemmatizer import TokenAnalysis
        from tests._helpers.lemmatizer import StubLemmatizer

        stub = StubLemmatizer()
        stub.set_sentence(
            "Trøtt",
            [TokenAnalysis(surface="Trøtt", lemma="trø", upos="ADJ", case="", number="", person="", gender="")],
        )
        monkeypatch.setattr(srs_mod, "get_lemmatizer", lambda code: stub)

        db = self._setup("Trøtt")

        data = await self._save()

        assert data["created"] == 1
        coll = db.get_collocation_by_lemma("trøtt")
        assert coll is not None
        assert coll.syntactic_unit.text == "trøtt"
        assert coll.syntactic_unit.lemma == "trøtt"
        assert coll.syntactic_unit.source == "llm"
        assert db.get_collocation_by_lemma("trø") is None
