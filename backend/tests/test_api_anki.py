"""Tests for Anki API endpoints (peer-sync + media generator)."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.cards.media.pipeline import MediaResult
from app.languages import get_ui_cards_path
from app.main import app
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase
from app.srs.ui_cards import load_ui_cards
from tests._helpers.ui_cards import ui_cards_already_released


@pytest.fixture(autouse=True)
def _clean_app_state():
    db = SRSDatabase(":memory:")
    app.state.srs_db = db
    yield
    db.close()
    if hasattr(app.state, "srs_db"):
        delattr(app.state, "srs_db")


@pytest.fixture(autouse=True)
def _slovene_ui_cards_released(_clean_app_state):
    """A Slovene sync adds its first UI-label cards (tunatale-ka0f), with their media. These tests
    count what one sync does for the rows they seed, so every db the endpoint can open for the
    default language starts with that list handled."""
    from app.config import settings

    urls = [settings.database_url, *settings.database_urls.values()]
    for db in [app.state.srs_db, *(SRSDatabase(url.removeprefix("sqlite:///")) for url in urls)]:
        ui_cards_already_released(db, "sl")


# ── POST /api/anki/peer-sync (AnkiWeb peer sync; works with Anki open) ─────────


@pytest.fixture(autouse=True)
def _clear_auth_cache():
    """``_AUTH_CACHE`` and the driver process are process-globals; reset them
    around every test so login state doesn't leak between cases."""
    import app.plugins.anki_sync.sync_orchestrator as so

    so._AUTH_CACHE = None
    yield
    so._AUTH_CACHE = None


async def _post_peer_sync(**kwargs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        return await c.post("/api/anki/peer-sync", **kwargs)


class TestPeerSync:
    """POST /api/anki/peer-sync — the ONLY HTTP sync path.

    These drive the REAL ``peer_sync`` against a real on-disk collection, with
    only ``_run_driver`` (the driver subprocess — the designated boundary in
    ``mock_allowlist.txt``) faked. Previously ``peer_sync`` itself was mocked at
    all three call sites, so the endpoint and the reconcile were each tested
    against a fake of the other: the b0a4b8a shape, in the module b0a4b8a was
    about.
    """

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_returns_report(self, fake_driver):
        """A real sync completes and its report is serialised to the UI's shape."""
        response = await _post_peer_sync()

        assert response.status_code == 200
        body = response.json()
        assert set(body) == {
            "auth_success",
            "pull_required",
            "push_required",
            "tt_push_pull_exit",
            "dry_run",
            "held_sentence_lines",
        }
        assert body["held_sentence_lines"] == []  # control for the test below
        assert body["auth_success"] is True
        assert body["dry_run"] is False
        assert body["tt_push_pull_exit"] == 0
        # The real bracket ran through the driver boundary. Nothing is pending, so
        # the push leg is correctly skipped — login + the pull sync only.
        assert [c["op"] for c in fake_driver] == ["login", "sync"]

    @pytest.mark.usefixtures("sociable_tt_collection", "fake_driver")
    async def test_a_line_held_for_a_missing_sentence_notetype_is_in_the_response(self):
        """tunatale-h0q3.68: the synthetic collection has no "TT Sentence" notetype, so a mined
        line is held; the response names it, so the Sync button can say so (not only the log)."""
        from app.config import settings
        from app.plugins.anki_sync.sync_orchestrator import _tt_settings
        from app.srs.database import SRSDatabase
        from app.srs.sentence_card import SentenceCard

        card = SentenceCard("dag-1-ab12cd34", 2, "male-1", "Dober dan!", "Dober dan!", "Good day!", ())
        # The db the reconcile opens for the request's language (no header: the default one).
        db_url = _tt_settings(settings.target_language).database_url
        SRSDatabase(db_url.removeprefix("sqlite:///")).add_collocation(card.unit(), language_code="sl")

        response = await _post_peer_sync()

        assert response.status_code == 200, response.text
        assert response.json()["held_sentence_lines"] == ["sent:dag-1-ab12cd34:2"]

    async def test_language_header_selects_that_languages_db(self, monkeypatch, tmp_path, fake_driver):
        """``X-TT-Language`` must reach peer_sync and select that language's db+deck.

        Without it the Sync button always reconciled the .env default language's
        deck/db regardless of the UI selection (the Phase-5 multi-language
        regression). The old test asserted ``language_code="no"`` was *passed* to
        a mocked peer_sync — which could not have caught a peer_sync that took the
        argument and reconciled the default db anyway, i.e. the bug itself.

        Here the evidence is which database actually got reconciled: an unlinked
        collocation in the Norwegian db comes back linked, and the Slovene one
        does not.
        """
        from app.config import settings
        from app.languages import get_deck_id
        from tests.anki_oracle.synthetic_collection import SyntheticCollection

        no_deck = get_deck_id("no")  # registered by id; the name is free
        sl_db_path = tmp_path / "tt_sl.db"
        no_db_path = tmp_path / "tt_no.db"
        monkeypatch.setattr(
            settings,
            "database_urls",
            {"sl": f"sqlite:///{sl_db_path}", "no": f"sqlite:///{no_db_path}"},
        )

        coll = SyntheticCollection(settings.tt_collection_path)
        coll.set_deck("Norsk (renamed)", no_deck)
        coll.add_notetype(1704067201, "Cloze", ("Text", "Back Extra"), template_count=1)
        coll.save()
        monkeypatch.setattr(settings, "anki_model_name", "Cloze")

        def _seed(path):
            db = SRSDatabase(str(path))
            db.add_collocation(
                SyntacticUnit(
                    text="Kava je dobra",
                    translation="Coffee is good",
                    word_count=3,
                    difficulty=2,
                    source="test",
                    source_sentence="Kava je dobra, ampak čaj je boljši.",
                    card_type="cloze",
                ),
                language_code="no",
            )
            return db

        no_db = _seed(no_db_path)
        sl_db = _seed(sl_db_path)
        ui_cards_already_released(no_db, "no")

        response = await _post_peer_sync(headers={"X-TT-Language": "no"})
        assert response.status_code == 200

        # The Norwegian db is the one that was reconciled…
        assert SRSDatabase(str(no_db_path)).get_collocation("Kava je dobra").anki_note_id is not None
        # …and the Slovene db was left alone.
        assert SRSDatabase(str(sl_db_path)).get_collocation("Kava je dobra").anki_note_id is None
        no_db.close()
        sl_db.close()

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_forwards_dry_run(self, fake_driver):
        """``?dry_run=true`` reaches peer_sync and suppresses the push leg.

        ``dry_run: true`` in the body alone would not prove much — the real
        evidence is the driver op log losing its second ``sync`` (the push).
        """
        response = await _post_peer_sync(params={"dry_run": "true"})

        assert response.status_code == 200
        assert response.json()["dry_run"] is True
        ops = [c["op"] for c in fake_driver]
        assert "sync" in ops
        assert ops.count("sync") == 1, f"dry run must not push; got {ops}"

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_missing_credentials_surfaces_409(self, monkeypatch):
        """An expected failure (no AnkiWeb creds) → 409 carrying the reason.

        Triggered for real through ``_resolve_sync_password``: no env password and
        no keychain entry. The keychain lookup is a genuine OS boundary and is
        allowlisted as such.
        """
        from app.config import settings

        monkeypatch.setattr(settings, "sync_password", "")
        with patch("app.plugins.anki_sync.sync_orchestrator._keychain_password", return_value=None):
            response = await _post_peer_sync()

        assert response.status_code == 409
        assert "No AnkiWeb password" in response.json()["detail"]

    async def test_unexpected_failure_surfaces_500_with_reason(self, fake_driver, monkeypatch):
        """An unexpected failure → 500 with the real reason, NOT a bare
        "Internal Server Error" the user cannot act on.

        Triggered for real: ``tt_collection_path`` is a DIRECTORY, so the sync
        stack raises an OS/sqlite error that is not a ``PeerSyncError`` and falls
        to the catch-all. A corrupt *file* is not a valid trigger — that path is
        already wrapped into a ``PeerSyncError`` and returns 409 (verified while
        writing this).
        """
        from app.config import settings

        settings.tt_collection_path.mkdir(parents=True, exist_ok=True)

        response = await _post_peer_sync()

        assert response.status_code == 500
        assert "Sync failed" in response.json()["detail"]

    async def test_unexpected_failure_is_logged_with_its_traceback(self, fake_driver, caplog):
        """The 500's reason reached only the UI toast, so two failed Tagalog syncs
        (2026-09-23) left no byte in api.log, sync.log or warnings.log. The
        traceback belongs in the server log too."""
        from app.config import settings

        settings.tt_collection_path.mkdir(parents=True, exist_ok=True)

        with caplog.at_level("ERROR", logger="app.api.anki"):
            response = await _post_peer_sync()

        assert response.status_code == 500
        failed = [r for r in caplog.records if r.name == "app.api.anki" and "PEER_SYNC_FAILED" in r.message]
        assert len(failed) == 1
        assert failed[0].exc_info is not None


# ── GET/POST /api/anki/preset-change (the unrescheduled-preset banner) ───────


def _store_alert(db, **overrides) -> None:
    """Write a preset-change alert the way ``watch_preset`` does — real dataclass, real DB.

    Built from the real payload shape rather than a hand-rolled JSON string, so a
    field rename in ``PresetChangeAlert`` fails here instead of silently testing a
    dict the product never writes.
    """
    from app.srs.anki_mirror.preset_watch import PRESET_CHANGE_KEY, PresetChangeAlert

    fields = {
        "deck_name": "Norwegian (TunaTale)",
        "detected_at_ms": 1_790_000_000_000,
        "desired_retention_old": 0.9,
        "desired_retention_new": 0.95,
        "weights_changed": True,
        "due_ratio_median_old": 1.5,
        "due_ratio_median_new": 6.0,
        "dismissed_at_ms": None,
    }
    db.set_anki_state_cache(PRESET_CHANGE_KEY, PresetChangeAlert(**(fields | overrides)).to_json())


def _read_alert(db):
    from app.srs.anki_mirror.preset_watch import PRESET_CHANGE_KEY, PresetChangeAlert

    row = db.get_anki_state_cache(PRESET_CHANGE_KEY)
    return None if row is None else PresetChangeAlert.from_json(row[0])


async def _get_preset_change(**kwargs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        return await c.get("/api/anki/preset-change", **kwargs)


async def _dismiss_preset_change(**kwargs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        return await c.post("/api/anki/preset-change/dismiss", **kwargs)


class TestPresetChange:
    """The two endpoints behind the banner (tunatale-c649).

    They read the SAME ``request.state.srs_db`` the sync wrote: no record, and a
    dismissed record, are the two ways of having nothing to say.
    """

    async def test_no_record_reads_as_null(self):
        response = await _get_preset_change()
        assert response.status_code == 200
        assert response.json() == {"change": None}

    async def test_the_recorded_change_is_served_whole(self):
        _store_alert(app.state.srs_db)
        response = await _get_preset_change()
        assert response.status_code == 200
        # Every payload key except dismissed_at_ms — which is the GET's own filter.
        assert response.json() == {
            "change": {
                "deck_name": "Norwegian (TunaTale)",
                "detected_at_ms": 1_790_000_000_000,
                "desired_retention_old": 0.9,
                "desired_retention_new": 0.95,
                "weights_changed": True,
                "due_ratio_median_old": 1.5,
                "due_ratio_median_new": 6.0,
            }
        }

    async def test_dismiss_hides_it_and_the_get_then_says_null(self):
        _store_alert(app.state.srs_db)

        dismissed = await _dismiss_preset_change()
        assert dismissed.status_code == 200
        assert dismissed.json() == {"change": None}
        assert (await _get_preset_change()).json() == {"change": None}
        # Durable in the record, not a client-side lie: it must survive a reload
        # and a restart, and a test that only checked the GET could not tell.
        assert _read_alert(app.state.srs_db).dismissed_at_ms is not None

    async def test_dismissing_nothing_is_a_no_op_not_an_error(self):
        response = await _dismiss_preset_change()
        assert response.status_code == 200
        assert response.json() == {"change": None}

    @pytest.fixture
    def two_languages(self):
        from app.languages import get_language
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        dbs = {"sl": SRSDatabase(":memory:"), "no": SRSDatabase(":memory:")}
        app.state.srs_dbs = dbs
        app.state.content_stores = {code: ContentStore(":memory:") for code in dbs}
        app.state.languages = {code: get_language(code) for code in dbs}
        try:
            yield dbs
        finally:
            for db in dbs.values():
                db.close()
            for attr in ("srs_dbs", "content_stores", "languages"):
                if hasattr(app.state, attr):
                    delattr(app.state, attr)

    async def test_the_header_selects_whose_alert_is_shown(self, two_languages):
        """A Norwegian change must not banner a Slovene deck, and a Slovene
        dismissal must not silence the Norwegian one. The alert lives in the
        language DB the sync wrote, so this is the isolation that matters."""
        _store_alert(two_languages["no"])

        served = await _get_preset_change(headers={"X-TT-Language": "no"})
        assert served.json()["change"]["deck_name"] == "Norwegian (TunaTale)"
        assert (await _get_preset_change(headers={"X-TT-Language": "sl"})).json() == {"change": None}

        assert (await _dismiss_preset_change(headers={"X-TT-Language": "no"})).json() == {"change": None}
        assert _read_alert(two_languages["no"]) is not None
        assert _read_alert(two_languages["sl"]) is None


# ── _build_media_fn (shared media generator) ──────────────────────────────────


class TestBuildMediaFn:
    """Unit tests for _build_media_fn — the create-time media generator."""

    async def test_media_fn_called_during_create_new(self, monkeypatch):
        from app.api.anki import _build_media_fn
        from app.config import settings

        db = app.state.srs_db
        db.add_collocation(SyntacticUnit(text="voda", translation="water", word_count=1, difficulty=1, source="corpus"))
        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")

        media_calls: list[str] = []

        async def fake_fetch(word, english, *, pixabay_key, used_image_urls, **kw):
            media_calls.append(word)
            return None

        with patch("app.api.anki.fetch_card_media", fake_fetch):
            media_fn = _build_media_fn(None, db, "no")
            await media_fn("voda", "water", used_image_urls=set())

        assert media_calls == ["voda"]

    @pytest.mark.parametrize(("skip_image", "want_image"), [(True, False), (False, True)])
    async def test_a_caller_holding_its_picture_asks_for_no_image(self, monkeypatch, skip_image, want_image):
        """`skip_image` (a drawn word) reaches the fetch as `want_image=False`, so LanGeek is not asked."""
        from app.api.anki import _build_media_fn
        from app.config import settings

        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")
        seen: list[bool] = []

        async def fake_fetch(word, english, *, want_image=True, **kw):
            seen.append(want_image)
            return None

        with patch("app.api.anki.fetch_card_media", fake_fetch):
            await _build_media_fn(None, app.state.srs_db, "no")(
                "dit", "there", used_image_urls=set(), skip_image=skip_image
            )

        assert seen == [want_image]

    async def test_llm_image_query_threads_into_media_fetch(self, monkeypatch):
        from app.api.anki import _build_media_fn
        from app.config import settings

        db = app.state.srs_db
        db.add_collocation(
            SyntacticUnit(
                text="sodišče",
                translation="court",
                word_count=1,
                difficulty=1,
                source="corpus",
                source_sentence="Šel je na sodišče.",
                grammar="noun, neuter",
            )
        )
        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")

        class _FakeLLM:
            def __init__(self) -> None:
                self.prompts: list[str] = []

            async def complete(self, prompt, system_prompt=None, temperature=0.7, max_tokens=256, call_site=""):
                self.prompts.append(prompt)
                return "courtroom interior"

        fake_llm = _FakeLLM()

        captured: list[str | None] = []

        async def fake_fetch(word, english, *, pixabay_key, used_image_urls, image_query=None, **kw):
            captured.append(image_query)
            return None

        with patch("app.api.anki.fetch_card_media", fake_fetch):
            media_fn = _build_media_fn(fake_llm, db, "no")
            await media_fn(
                "sodišče",
                "court",
                used_image_urls=set(),
                source_sentence="Šel je na sodišče.",
                grammar="noun, neuter",
            )

        assert captured == ["courtroom interior"]
        assert "Šel je na sodišče." in fake_llm.prompts[0]
        assert "noun, neuter" in fake_llm.prompts[0]

        from app.cards.media.query_llm import IMAGE_QUERY_MODEL_VERSION

        assert db.get_image_query("sodišče", "court", IMAGE_QUERY_MODEL_VERSION) == "courtroom interior"

    async def test_skip_image_spends_no_image_query_and_asks_for_no_picture(self, monkeypatch):
        """A drawn number already has its picture (tunatale-w4m7.10).

        The caller wants audio alone, so neither the LLM image query nor a
        Pixabay search may run — `""` is `fetch_card_media`'s skip sentinel.
        """
        from app.api.anki import _build_media_fn
        from app.config import settings

        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")

        class _ExplodingLLM:
            async def complete(self, *args, **kwargs):
                raise AssertionError("no image query may be generated for a drawn picture")

        captured: list[str | None] = []

        async def fake_fetch(word, english, *, pixabay_key, used_image_urls, image_query=None, **kw):
            captured.append(image_query)
            return None

        with patch("app.api.anki.fetch_card_media", fake_fetch):
            media_fn = _build_media_fn(_ExplodingLLM(), app.state.srs_db, "no")
            await media_fn("fem", "five", used_image_urls=set(), skip_image=True)

        assert captured == [""]


class TestSyncMediaUsesTheSyncedLanguage:
    """Card media is fetched for the language being SYNCED, not the .env default.

    The media generator used to read the global ``settings.target_language``. Its
    comment said peer sync set that per request, but ``_tt_settings`` only ever
    set it on a ``model_copy`` — so on a multi-language instance every card a
    sync minted was looked up in the DEFAULT language's Forvo section and voiced
    by the default language's card voice. Measured 2026-10-06 on a Cebuano deck
    with ``TARGET_LANGUAGE=no``: 702 seeded cards, the 12 that got "Forvo" audio
    all had a Norwegian recording (8 of them no Cebuano one at all), and 689 of
    the 690 TTS clips were Azure calls although Cebuano's card voice is not an
    Azure voice. The second learner heard it (`gabii`).
    """

    async def test_the_media_fn_fetches_in_the_language_it_was_built_for(self, monkeypatch):
        from app.api.anki import _build_media_fn
        from app.config import settings

        monkeypatch.setattr(settings, "target_language", "sl")
        asked: list[str | None] = []

        async def fake_fetch(word, english, *, language_code=None, **kw):
            asked.append(language_code)
            return None

        with patch("app.api.anki.fetch_card_media", fake_fetch):
            media_fn = _build_media_fn(None, app.state.srs_db, "no")
            await media_fn("natt", "night", used_image_urls=set())

        assert asked == ["no"]

    async def test_the_media_fn_passes_the_audio_mode_through(self):
        from app.api.anki import _build_media_fn

        asked: list[str | None] = []

        async def fake_fetch(word, english, *, audio=None, **kw):
            asked.append(audio)
            return None

        with patch("app.api.anki.fetch_card_media", fake_fetch):
            media_fn = _build_media_fn(None, app.state.srs_db, "no")
            await media_fn("natt", "night", used_image_urls=set())
            await media_fn("natt", "night", used_image_urls=set(), audio="forvo")

        assert asked == ["full", "forvo"]

    async def test_a_sync_of_a_non_default_language_fetches_media_in_that_language(
        self, monkeypatch, tmp_path, fake_driver
    ):
        """Through the real endpoint: the default is Slovene, the sync is Norwegian.

        The evidence is the ``language_code`` the network boundary is asked for —
        the value that picks the Forvo section and the TTS voice.
        """
        from app.config import settings
        from app.languages import get_deck_id
        from tests.anki_oracle.synthetic_collection import SyntheticCollection

        monkeypatch.setattr(settings, "target_language", "sl")
        monkeypatch.setattr(
            settings,
            "database_urls",
            {"sl": f"sqlite:///{tmp_path / 'tt_sl.db'}", "no": f"sqlite:///{tmp_path / 'tt_no.db'}"},
        )
        coll = SyntheticCollection(settings.tt_collection_path)
        coll.set_deck("Norsk (renamed)", get_deck_id("no"))
        coll.add_notetype(1704067201, "Cloze", ("Text", "Back Extra"), template_count=1)
        coll.save()
        monkeypatch.setattr(settings, "anki_model_name", "Cloze")
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path / "media")
        TestPreStagesNextSyncsImages._seed_awaiting_production(app.state.srs_db, language_code="no")
        ui_cards_already_released(SRSDatabase(str(tmp_path / "tt_no.db")), "no")
        ui_cards_already_released(app.state.srs_db, "no")

        asked: list[str | None] = []

        async def fake_fetch(word, english, *, language_code=None, **kw):
            asked.append(language_code)
            return None

        with patch("app.api.anki.fetch_card_media", fake_fetch):
            response = await _post_peer_sync(headers={"X-TT-Language": "no"})

        assert response.status_code == 200
        assert asked == ["no"]


class TestPreStagesNextSyncsImages:
    """The sync schedules a background image pre-stage (tunatale-6xa).

    Sociable: the REAL ``prestage_production_images`` runs, driven by the real
    endpoint, with only ``fetch_card_media`` (the designated Pixabay/Forvo
    boundary in ``mock_allowlist.txt``) faked. No LLM call happens because
    ``app.state.llm`` is unset and ``generate_image_query`` short-circuits to the
    English gloss when ``llm is None``.

    What it proves: after a sync, a word awaiting production has an image in TT —
    so the NEXT sync's promotion takes its local-copy branch instead of paying a
    live LLM+Pixabay round trip. That is the whole point of the change; the 10
    cards/sync mint pacing is deliberately unchanged.
    """

    @staticmethod
    def _seed_awaiting_production(
        db, word="beslutning", english="decision", note_id=1000, card_id=10000, language_code="sl"
    ):
        from datetime import datetime

        from app.models.srs_item import Direction, DirectionState, SRSState
        from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc

        unit = SyntacticUnit(
            text=word,
            translation=english,
            word_count=1,
            difficulty=1,
            source="anki",
            frequency=0,
            disambig_key="noun",
        )
        return db.upsert_by_guid(
            unit,
            language_code,
            {
                Direction.RECOGNITION: DirectionState(
                    direction=Direction.RECOGNITION,
                    due_at=due_at_rollover_utc(anki_today()),
                    state=SRSState.REVIEW,
                    reps=9,
                    anki_card_id=card_id,
                    last_review=datetime.fromisoformat("2026-08-01T12:00:00+00:00"),
                )
            },
            anki_note_id=note_id,
        )

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_a_real_sync_prestages_an_image_for_the_next_one(self, fake_driver, tmp_path, monkeypatch):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path / "media")
        db = app.state.srs_db
        coll_id = self._seed_awaiting_production(db)

        class _M:
            image_bytes, image_ext, audio_bytes, audio_source = b"IMGBYTES", "jpg", None, None

        audio_modes: list[str | None] = []

        async def _fake_fetch(*a, audio=None, **k):
            audio_modes.append(audio)
            return _M()

        with patch("app.api.anki.fetch_card_media", _fake_fetch):
            response = await _post_peer_sync()

        assert response.status_code == 200
        filename = db.get_image_filename(coll_id)
        assert filename is not None, "the background pre-stage did not store an image"
        assert (tmp_path / "media" / filename).read_bytes() == b"IMGBYTES"
        # It wants a picture alone. Asking for audio too made a Forvo request and
        # a TTS render per image and discarded both.
        assert audio_modes == ["none"]

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_the_prestage_is_visible_as_background_work(self, fake_driver, tmp_path, monkeypatch):
        """tunatale-rwkz.6: the sync returning is not the work finishing, so the
        prestage must be counted by the app's background-work tracker."""
        from app.api.app_state import background_work

        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path / "media")
        self._seed_awaiting_production(app.state.srs_db)
        before = background_work(app).snapshot()["completed"].get("prestage_images", 0)

        class _M:
            image_bytes, image_ext, audio_bytes, audio_source = b"IMGBYTES", "jpg", None, None

        async def _fake_fetch(*a, **k):
            return _M()

        with patch("app.api.anki.fetch_card_media", _fake_fetch):
            response = await _post_peer_sync()

        assert response.status_code == 200
        snap = background_work(app).snapshot()
        assert snap["completed"].get("prestage_images", 0) == before + 1
        assert "prestage_images" not in snap["inflight"]

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_a_dry_run_prestages_nothing(self, fake_driver, tmp_path, monkeypatch):
        """A dry run must not spend live media fetches — it changes nothing by definition."""
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path / "media")
        db = app.state.srs_db
        coll_id = self._seed_awaiting_production(db)

        async def _explode(*a, **k):  # pragma: no cover - must never be called
            raise AssertionError("dry run must not fetch media")

        with patch("app.api.anki.fetch_card_media", _explode):
            response = await _post_peer_sync(params={"dry_run": "true"})

        assert response.status_code == 200
        assert db.get_image_filename(coll_id) is None

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_the_limit_setting_can_disable_prestaging(self, fake_driver, tmp_path, monkeypatch):
        """0 is the off switch — a user on a metered connection can stop the fetches."""
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path / "media")
        monkeypatch.setattr("app.config.settings.prestage_images_limit", 0)
        db = app.state.srs_db
        coll_id = self._seed_awaiting_production(db)

        async def _explode(*a, **k):  # pragma: no cover - must never be called
            raise AssertionError("prestaging is disabled")

        with patch("app.api.anki.fetch_card_media", _explode):
            response = await _post_peer_sync()

        assert response.status_code == 200
        assert db.get_image_filename(coll_id) is None


class TestPreStagesCardAudio:
    """The sync also schedules the word-audio pre-stage (tunatale-r8hk).

    Sociable, the same shape as ``TestPreStagesNextSyncsImages``: the REAL
    ``prestage_card_audio`` runs, driven by the real endpoint, with only
    ``fetch_card_media`` (the designated network boundary) faked.

    What it proves: after a sync, a card TunaTale minted without audio — a
    metered voice is no longer rendered at mint — has its audio in TT, fetched
    in the language that was synced, and flagged for the next sync to push.
    """

    @staticmethod
    def _seed_seen_without_audio(db, word="natt"):
        from datetime import datetime

        from app.models.srs_item import Direction, DirectionState, SRSState
        from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc

        unit = SyntacticUnit(text=word, translation="night", word_count=1, difficulty=1, source="base-list")
        db.upsert_by_guid(
            unit,
            "no",
            {
                Direction.RECOGNITION: DirectionState(
                    direction=Direction.RECOGNITION,
                    due_at=due_at_rollover_utc(anki_today()),
                    state=SRSState.REVIEW,
                    reps=3,
                    anki_card_id=20000,
                    last_review=datetime.fromisoformat("2026-10-01T12:00:00+00:00"),
                )
            },
            anki_note_id=2000,
        )
        return db.get_collocation_id_by_guid(db.get_collocation(word).guid)

    @staticmethod
    def _fake_fetch(calls):
        from app.cards.media.pipeline import MediaResult

        async def _fetch(word, english, *, language_code=None, audio=None, **kw):
            # The image pre-stage shares this boundary (the seeded word also
            # awaits a production card) and asks for no audio; only the audio
            # pass's own requests are recorded.
            if audio == "none":
                return MediaResult()
            calls.append((word, language_code, audio))
            return MediaResult(audio_bytes=b"NATT", audio_source="tts")

        return _fetch

    async def test_a_real_sync_stages_audio_in_the_synced_language(self, fake_driver, tmp_path, monkeypatch):
        from app.api.app_state import background_work
        from app.config import settings
        from app.languages import get_deck_id
        from tests.anki_oracle.synthetic_collection import SyntheticCollection

        monkeypatch.setattr(settings, "target_language", "sl")
        monkeypatch.setattr(
            settings,
            "database_urls",
            {"sl": f"sqlite:///{tmp_path / 'tt_sl.db'}", "no": f"sqlite:///{tmp_path / 'tt_no.db'}"},
        )
        coll = SyntheticCollection(settings.tt_collection_path)
        coll.set_deck("Norsk (renamed)", get_deck_id("no"))
        coll.add_notetype(1704067201, "Cloze", ("Text", "Back Extra"), template_count=1)
        coll.save()
        monkeypatch.setattr(settings, "anki_model_name", "Cloze")
        monkeypatch.setattr(settings, "prestage_audio_limit", 5)
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path / "media")
        db = app.state.srs_db
        ui_cards_already_released(SRSDatabase(str(tmp_path / "tt_no.db")), "no")
        ui_cards_already_released(db, "no")
        coll_id = self._seed_seen_without_audio(db)
        before = background_work(app).snapshot()["completed"].get("prestage_audio", 0)
        calls: list[tuple] = []

        with patch("app.api.anki.fetch_card_media", self._fake_fetch(calls)):
            response = await _post_peer_sync(headers={"X-TT-Language": "no"})

        assert response.status_code == 200
        assert calls == [("natt", "no", "full")]
        filename = db.get_audio_filename(coll_id)
        assert filename is not None, "the background pre-stage did not store audio"
        assert (tmp_path / "media" / filename).read_bytes() == b"NATT"
        assert db.get_dirty_fields(db.get_collocation("natt").guid) == "audio"
        assert background_work(app).snapshot()["completed"].get("prestage_audio", 0) == before + 1

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_a_dry_run_stages_nothing(self, fake_driver, monkeypatch):
        monkeypatch.setattr("app.config.settings.prestage_audio_limit", 5)
        db = app.state.srs_db
        coll_id = self._seed_seen_without_audio(db)
        calls: list[tuple] = []

        with patch("app.api.anki.fetch_card_media", self._fake_fetch(calls)):
            response = await _post_peer_sync(params={"dry_run": "true"})

        assert response.status_code == 200
        assert calls == []
        assert db.get_audio_filename(coll_id) is None

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_the_limit_setting_can_disable_it(self, fake_driver):
        """0 is the off switch, and what the suite's conftest pins."""
        db = app.state.srs_db
        coll_id = self._seed_seen_without_audio(db)
        calls: list[tuple] = []

        with patch("app.api.anki.fetch_card_media", self._fake_fetch(calls)):
            response = await _post_peer_sync()

        assert response.status_code == 200
        assert calls == []
        assert db.get_audio_filename(coll_id) is None


class TestPreStagesTheNextLabelCards:
    """The sync also fetches the media of the UI-label cards the next study day brings (tunatale-xnv9.14).

    The real pass, driven by the real endpoint, with only the network boundary stood in for.
    ``test_ui_prestage.py`` takes its hold on into the mint.
    """

    @staticmethod
    def _fake_fetch(words: list[str]):
        async def fetch(word, english, **kw):
            words.append(word)
            return MediaResult(
                audio_bytes=f"snd-{word}".encode(),
                audio_source="tts",
                image_bytes=f"pic-{word}".encode(),
                image_ext="png",
                image_status="ok",
            )

        return fetch

    @staticmethod
    def _three_cards_left(db) -> list[str]:
        """The Slovene list with its last three rows still to come (the module fixture handled the rest)."""
        cards = load_ui_cards(get_ui_cards_path("sl"))[-3:]
        with db._get_conn() as conn:
            conn.executemany("DELETE FROM ui_card_release WHERE card_key = ?", [(c.key,) for c in cards])
        return [c.text for c in cards]

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_a_real_sync_holds_their_media(self, fake_driver):
        from app.api.app_state import background_work

        db = app.state.srs_db
        coming = self._three_cards_left(db)
        before = background_work(app).snapshot()["completed"].get("prestage_ui_cards", 0)
        words: list[str] = []
        with patch("app.api.anki.fetch_card_media", self._fake_fetch(words)):
            response = await _post_peer_sync()

        assert response.status_code == 200
        assert words == coming
        assert len(json.loads(db.get_anki_state_cache("held_ui_media")[0])) == 3
        assert background_work(app).snapshot()["completed"].get("prestage_ui_cards", 0) == before + 1

    @pytest.mark.usefixtures("sociable_tt_collection")
    @pytest.mark.parametrize(("params", "limit"), [({"dry_run": "true"}, 20), ({}, 0)], ids=["dry-run", "switched-off"])
    async def test_a_dry_run_or_the_off_switch_fetches_nothing(self, fake_driver, monkeypatch, params, limit):
        monkeypatch.setattr("app.config.settings.prestage_images_limit", limit)
        self._three_cards_left(app.state.srs_db)
        words: list[str] = []
        with patch("app.api.anki.fetch_card_media", self._fake_fetch(words)):
            response = await _post_peer_sync(params=params)

        assert response.status_code == 200
        assert words == []


class TestPreStagesClozeSentences:
    """The sync also schedules a background cloze-sentence pre-stage (tunatale-keb0).

    Sociable, the same shape as ``TestPreStagesNextSyncsImages``: the REAL
    ``prestage_cloze_sentences`` runs, driven by the real endpoint, with only the
    LLM double injected through ``app.state.llm`` — never patched.

    What it proves: after a sync, a closed-class word whose own note carries no
    clozable example has a sentence waiting, so the NEXT sync's promotion mints a
    cloze for it instead of counting it ``unservable`` and giving it no card at
    all.
    """

    @staticmethod
    def _seed_closed_class(db, word="foran", english="in front of"):
        from datetime import datetime

        from app.models.srs_item import Direction, DirectionState, SRSState
        from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc

        unit = SyntacticUnit(
            text=word,
            translation=english,
            word_count=1,
            difficulty=1,
            source="anki",
            frequency=0,
            # The deck's own `Word class`. Load-bearing: without it
            # `is_function_word` cannot tell a preposition from a noun and the
            # pre-stage selects nothing.
            disambig_key="preposition",
        )
        return db.upsert_by_guid(
            unit,
            "sl",
            {
                Direction.RECOGNITION: DirectionState(
                    direction=Direction.RECOGNITION,
                    due_at=due_at_rollover_utc(anki_today()),
                    state=SRSState.REVIEW,
                    reps=9,
                    anki_card_id=10001,
                    last_review=datetime.fromisoformat("2026-08-01T12:00:00+00:00"),
                )
            },
            anki_note_id=1001,
        )

    class _LLM:
        """Generator then judge, told apart by the system prompt."""

        async def complete(self, prompt, system_prompt=None, temperature=0.7, max_tokens=256, call_site=""):
            if "blank" in (system_prompt or ""):
                return "foran"
            return "Bilen står foran huset, ikke bak det."

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_a_real_sync_prestages_a_cloze_sentence(self, fake_driver, tmp_path, monkeypatch):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path / "media")
        db = app.state.srs_db
        self._seed_closed_class(db)
        app.state.llm = self._LLM()

        async def _fake_fetch(*a, **k):  # the image pre-stage runs too; keep it offline
            raise RuntimeError("no network in tests")

        with patch("app.api.anki.fetch_card_media", _fake_fetch):
            response = await _post_peer_sync()

        assert response.status_code == 200
        cached = db.get_cached_cloze_sentence("foran", "sl")
        assert cached is not None, "the background cloze pre-stage did not store a sentence"
        assert cached.sentence == "Bilen står foran huset, ikke bak det."
        assert cached.status == "determined"

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_the_cloze_prestage_is_visible_as_background_work(self, fake_driver, tmp_path, monkeypatch):
        """tunatale-rwkz.6, the cloze half: counted under its own kind."""
        from app.api.app_state import background_work

        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path / "media")
        self._seed_closed_class(app.state.srs_db)
        app.state.llm = self._LLM()
        before = background_work(app).snapshot()["completed"].get("prestage_cloze", 0)

        async def _fake_fetch(*a, **k):
            raise RuntimeError("no network in tests")

        with patch("app.api.anki.fetch_card_media", _fake_fetch):
            response = await _post_peer_sync()

        assert response.status_code == 200
        snap = background_work(app).snapshot()
        assert snap["completed"].get("prestage_cloze", 0) == before + 1
        assert "prestage_cloze" not in snap["inflight"]

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_the_limit_setting_can_disable_it(self, fake_driver, tmp_path, monkeypatch):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path / "media")
        monkeypatch.setattr("app.config.settings.prestage_cloze_limit", 0)
        db = app.state.srs_db
        self._seed_closed_class(db)
        app.state.llm = self._LLM()

        async def _fake_fetch(*a, **k):
            raise RuntimeError("no network in tests")

        with patch("app.api.anki.fetch_card_media", _fake_fetch):
            response = await _post_peer_sync()

        assert response.status_code == 200
        assert db.get_cached_cloze_sentence("foran", "sl") is None

    @pytest.mark.usefixtures("sociable_tt_collection")
    async def test_no_llm_configured_prestages_nothing(self, fake_driver, tmp_path, monkeypatch):
        """Unlike the image query, there is no useful fallback without a model."""
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path / "media")
        db = app.state.srs_db
        self._seed_closed_class(db)
        app.state.llm = None

        async def _fake_fetch(*a, **k):
            raise RuntimeError("no network in tests")

        with patch("app.api.anki.fetch_card_media", _fake_fetch):
            response = await _post_peer_sync()

        assert response.status_code == 200
        assert db.get_cached_cloze_sentence("foran", "sl") is None
