"""Tests for the media pipeline orchestration, image deduplication, retry, and chooser wiring."""

from __future__ import annotations

import pytest

from app.cards.media.forvo import ForvoOutcome, ForvoResult
from app.cards.media.pipeline import MediaResult, fetch_card_media
from app.cards.media.pixabay import PixabaySearch

# ── Fakes ──────────────────────────────────────────────────────────────────────

_IMG_URL = "https://cdn.pixabay.com/photo/tree.jpg"
_IMG_URL_2 = "https://cdn.pixabay.com/photo/dog.jpg"

_HIT_1 = {"webformatURL": _IMG_URL, "tags": "tree, forest", "imageWidth": 800, "imageHeight": 600, "likes": 42}
_HIT_2 = {"webformatURL": _IMG_URL_2, "tags": "dog, pet", "imageWidth": 1024, "imageHeight": 768, "likes": 100}


def _forvo_result(audio: bytes | None) -> ForvoResult:
    """Bytes → FOUND, None → NO_PRONUNCIATION (the ordinary 'Forvo had nothing')."""
    if audio is None:
        return ForvoResult(ForvoOutcome.NO_PRONUNCIATION)
    return ForvoResult(ForvoOutcome.FOUND, audio=audio)


def _make_fakes(
    *,
    forvo_returns: bytes | None = None,
    tts_returns: bytes | None = None,
    search_returns: PixabaySearch | None = None,
    download_returns: tuple[bytes, str, str] | None = None,
    normalize_returns: bytes | None = None,
):
    """Return (forvo_fn, tts_fn, search_fn, download_fn, normalize_fn) configured fakes."""

    def fake_forvo(word, *, language_code="sl", http_client=None):
        return _forvo_result(forvo_returns)

    async def fake_tts(text, *, voice=None, phonemes=None, stress_spelling=None):
        return tts_returns

    def fake_search(query, *, api_key, http_client=None, per_page=50):
        return search_returns or PixabaySearch(hits=[], status="no_results")

    def fake_download(hit, *, http_client=None):
        return download_returns

    def fake_normalize(src_bytes, *, target_lufs=-23.0):
        return normalize_returns if normalize_returns is not None else src_bytes + b"_norm"

    return fake_forvo, fake_tts, fake_search, fake_download, fake_normalize


# ── TestMediaResult ────────────────────────────────────────────────────────────


class TestMediaResult:
    async def test_defaults_to_none(self):
        r = MediaResult()
        assert r.audio_bytes is None
        assert r.audio_source is None
        assert r.image_bytes is None
        assert r.image_ext is None
        assert r.image_url is None
        assert r.audio_status is None
        assert r.image_status is None
        assert r.image_query_used is None
        assert r.image_chooser is None


# ── TestAudioStatus ────────────────────────────────────────────────────────────


class TestAudioStatus:
    """Why the card got the audio it got, carried to the call site.

    Before this, a TTS-audio card looked identical whether Forvo had no
    recording or Forvo was unreachable, so a total Forvo outage was invisible.
    """

    async def _run(self, forvo_result):
        _, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(tts_returns=b"tts_mp3")
        return await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=lambda *a, **k: forvo_result,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )

    async def test_found_records_found_and_uses_forvo(self):
        r = await self._run(ForvoResult(ForvoOutcome.FOUND, audio=b"forvo_mp3"))
        assert r.audio_status == "found"
        assert r.audio_source == "forvo"

    async def test_no_pronunciation_records_its_own_status(self):
        r = await self._run(ForvoResult(ForvoOutcome.NO_PRONUNCIATION))
        assert r.audio_status == "no_pronunciation"
        assert r.audio_source == "tts"

    async def test_blocked_is_distinguishable_from_no_pronunciation(self):
        """The claim this whole change exists for."""
        r = await self._run(ForvoResult(ForvoOutcome.BLOCKED, detail="HTTP 403 challenge"))
        assert r.audio_status == "blocked"
        assert r.audio_source == "tts"
        assert r.audio_status != "no_pronunciation"

    async def test_every_failure_outcome_still_falls_back_to_tts(self):
        """Visibility must not cost availability — the card still gets audio."""
        for outcome in (
            ForvoOutcome.BLOCKED,
            ForvoOutcome.MARKUP_CHANGED,
            ForvoOutcome.REQUEST_FAILED,
            ForvoOutcome.AUDIO_FETCH_FAILED,
        ):
            r = await self._run(ForvoResult(outcome))
            assert r.audio_source == "tts", outcome
            assert r.audio_bytes is not None, outcome
            assert r.audio_status == outcome.value


class TestForvoDisabled:
    """`forvo_enabled=False` skips the fetch instead of making a doomed request.

    Forvo blocks datacenter IPs (measured 2026-09-11: found from home, HTTP 403
    + anti-bot challenge from the GCP box), and the user's decision is to accept
    TTS-only in production rather than buy the API. Left enabled there, every
    card-add would spend a round-trip to be refused and log a warning — and the
    warning sink is where real problems are supposed to be visible.
    """

    async def _run(self, *, enabled):
        _, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(tts_returns=b"tts_mp3")

        def _must_not_be_called(*_a, **_k):
            raise AssertionError("Forvo was called with forvo_enabled=False")

        return await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            forvo_enabled=enabled,
            _forvo_fn=_must_not_be_called
            if not enabled
            else (lambda *a, **k: ForvoResult(ForvoOutcome.FOUND, audio=b"forvo_mp3")),
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )

    async def test_disabled_never_calls_forvo_and_uses_tts(self):
        r = await self._run(enabled=False)
        assert r.audio_status == "disabled"
        assert r.audio_source == "tts"
        assert r.audio_bytes == b"tts_mp3_norm"  # _norm: the fake normalizer still runs

    async def test_enabled_still_calls_forvo(self):
        """The control. Without it, a flag stuck at False would pass the test above."""
        r = await self._run(enabled=True)
        assert r.audio_status == "found"
        assert r.audio_source == "forvo"


# ── TestAudioMode ──────────────────────────────────────────────────────────────


class TestAudioMode:
    """`audio=` lets a caller ask only for the audio it will use.

    Every caller used to get Forvo-then-TTS whether or not it wanted audio. The
    image pre-stage wants a picture alone, so each pre-staged image also made a
    Forvo request and a TTS render and threw both away; and a card minted by a
    sync is not seen for weeks, so rendering a METERED voice for it at mint
    spends money on audio nobody hears (the user's call, 2026-10-06).
    """

    @staticmethod
    def _exploding(name):
        def _fn(*_a, **_k):
            raise AssertionError(f"{name} was called")

        return _fn

    async def _run(self, audio, *, forvo_returns=None, tts_fn=None, forvo_fn=None):
        fake_forvo, fake_tts, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=forvo_returns,
            tts_returns=b"tts_mp3",
            search_returns=PixabaySearch(hits=[_HIT_1], status="ok"),
            download_returns=(b"IMG", "jpg", _IMG_URL),
        )
        return await fetch_card_media(
            "natt",
            "night tree",
            pixabay_key="key",
            language_code="no",
            audio=audio,
            _forvo_fn=forvo_fn or fake_forvo,
            _tts_fn=tts_fn or fake_tts,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )

    async def test_none_makes_no_forvo_request_and_no_tts_render(self):
        r = await self._run("none", forvo_fn=self._exploding("Forvo"), tts_fn=self._exploding("TTS"))
        assert (r.audio_bytes, r.audio_source, r.audio_status) == (None, None, "skipped")
        assert r.image_bytes == b"IMG", "the picture is still fetched"

    async def test_forvo_only_keeps_a_recording_it_finds(self):
        r = await self._run("forvo", forvo_returns=b"forvo_mp3", tts_fn=self._exploding("TTS"))
        assert (r.audio_bytes, r.audio_source, r.audio_status) == (b"forvo_mp3_norm", "forvo", "found")

    async def test_forvo_only_never_falls_back_to_tts(self):
        r = await self._run("forvo", forvo_returns=None, tts_fn=self._exploding("TTS"))
        assert (r.audio_bytes, r.audio_source, r.audio_status) == (None, None, "no_pronunciation")

    async def test_full_is_the_default_and_still_falls_back_to_tts(self):
        """The control: with these fakes the default does render TTS."""
        fake_forvo, fake_tts, search_fn, dl_fn, norm_fn = _make_fakes(tts_returns=b"tts_mp3")
        r = await fetch_card_media(
            "natt",
            "night",
            pixabay_key="key",
            language_code="no",
            _forvo_fn=fake_forvo,
            _tts_fn=fake_tts,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert (r.audio_bytes, r.audio_source) == (b"tts_mp3_norm", "tts")


# ── TestLanguageThreading ──────────────────────────────────────────────────────


class TestLanguageThreading:
    """Backlog #28: language_code selects the Forvo section + TTS voice."""

    # Marked individually, not at module or class scope: these two are the only
    # tests here that reach a real ffmpeg (via the media pipeline's normalize
    # step), and the marker costs hostile-timezone coverage for whatever it
    # covers. See tests/conftest.py::pytest_configure.
    @pytest.mark.ffmpeg
    async def test_resolves_tts_voice_from_language_code(self):
        captured_voice: list[str | None] = []

        def fake_forvo(word, *, language_code="sl", http_client=None):
            return _forvo_result(None)  # force TTS fallback

        async def recording_tts(text, *, voice=None, phonemes=None, stress_spelling=None):
            captured_voice.append(voice)
            return b"tts_mp3"

        await fetch_card_media(
            "hotell",
            "hotel",
            pixabay_key="key",
            language_code="no",
            _forvo_fn=fake_forvo,
            _tts_fn=recording_tts,
            _search_fn=lambda q, **k: PixabaySearch(hits=[], status="no_results"),
            _download_fn=lambda h, **k: None,
        )
        assert captured_voice == ["nb-NO-PernilleNeural"]

    async def test_threads_language_code_to_forvo(self):
        captured_lang: list[str] = []

        def recording_forvo(word, *, language_code="sl", http_client=None):
            captured_lang.append(language_code)
            return _forvo_result(b"forvo_mp3")

        async def fake_tts(text, *, voice=None, phonemes=None, stress_spelling=None):
            return None

        await fetch_card_media(
            "hotell",
            "hotel",
            pixabay_key="key",
            language_code="no",
            _forvo_fn=recording_forvo,
            _tts_fn=fake_tts,
            _search_fn=lambda q, **k: PixabaySearch(hits=[], status="no_results"),
            _download_fn=lambda h, **k: None,
            _normalize_fn=lambda b, **k: b,
        )
        assert captured_lang == ["no"]

    # Marked individually, not at module or class scope: these two are the only
    # tests here that reach a real ffmpeg (via the media pipeline's normalize
    # step), and the marker costs hostile-timezone coverage for whatever it
    # covers. See tests/conftest.py::pytest_configure.
    @pytest.mark.ffmpeg
    async def test_explicit_tts_voice_overrides_language_default(self):
        captured_voice: list[str | None] = []

        async def recording_tts(text, *, voice=None, phonemes=None, stress_spelling=None):
            captured_voice.append(voice)
            return b"tts_mp3"

        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            language_code="no",
            tts_voice="custom-voice",
            _forvo_fn=lambda *a, **k: _forvo_result(None),
            _tts_fn=recording_tts,
            _search_fn=lambda q, **k: PixabaySearch(hits=[], status="no_results"),
            _download_fn=lambda h, **k: None,
        )
        assert captured_voice == ["custom-voice"]


# ── TestFetchCardMedia ─────────────────────────────────────────────────────────


class TestFetchCardMedia:
    async def test_uses_forvo_when_available(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(forvo_returns=b"forvo_mp3")

        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.audio_source == "forvo"
        assert b"forvo_mp3" in result.audio_bytes

    async def test_falls_back_to_tts_when_forvo_returns_none(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(forvo_returns=None, tts_returns=b"tts_mp3")

        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.audio_source == "tts"
        assert b"tts_mp3" in result.audio_bytes

    async def test_audio_is_none_when_both_forvo_and_tts_fail(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(forvo_returns=None, tts_returns=None)

        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.audio_bytes is None
        assert result.audio_source is None

    async def test_normalizes_audio_by_default(self):
        norm_calls: list[bytes] = []

        def norm_fn(src, *, target_lufs=-23.0):
            norm_calls.append(src)
            return b"normalized"

        forvo_fn, tts_fn, search_fn, dl_fn, _ = _make_fakes(forvo_returns=b"raw_audio")

        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert norm_calls == [b"raw_audio"]
        assert result.audio_bytes == b"normalized"

    async def test_skips_normalization_when_disabled(self):
        norm_calls: list[bytes] = []

        def norm_fn(src, *, target_lufs=-23.0):
            norm_calls.append(src)
            return b"normalized"

        forvo_fn, tts_fn, search_fn, dl_fn, _ = _make_fakes(forvo_returns=b"raw_audio")

        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            normalize=False,
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert norm_calls == []
        assert result.audio_bytes == b"raw_audio"

    async def test_skips_normalization_when_no_audio(self):
        norm_calls: list[bytes] = []

        def norm_fn(src, *, target_lufs=-23.0):
            norm_calls.append(src)
            return b"normalized"

        forvo_fn, tts_fn, search_fn, dl_fn, _ = _make_fakes(forvo_returns=None, tts_returns=None)

        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert norm_calls == []

    async def test_includes_pixabay_image(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[_HIT_1], status="ok"),
            download_returns=(b"img_data", "jpg", _IMG_URL),
        )

        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.image_bytes == b"img_data"
        assert result.image_ext == "jpg"

    async def test_image_is_none_when_search_returns_no_results(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[], status="no_results"),
        )

        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.image_bytes is None
        assert result.image_ext is None

    # ── Image deduplication ────────────────────────────────────────────────────

    async def test_image_url_stored_in_result(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[_HIT_1], status="ok"),
            download_returns=(b"img_data", "jpg", _IMG_URL),
        )
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.image_url == _IMG_URL

    async def test_image_url_is_none_when_no_image(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[], status="no_results"),
        )
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.image_url is None

    async def test_used_image_urls_receives_fetched_url(self):
        """Caller's used_image_urls set is mutated in place."""
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[_HIT_1], status="ok"),
            download_returns=(b"img", "jpg", _IMG_URL),
        )
        used: set[str] = set()
        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            used_image_urls=used,
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert _IMG_URL in used

    async def test_used_image_urls_not_mutated_when_no_image(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[], status="no_results"),
        )
        used: set[str] = set()
        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            used_image_urls=used,
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert used == set()

    async def test_used_image_urls_filtered_before_search(self):
        """Hits whose webformatURL is in used_image_urls are excluded."""
        captured_queries: list[str] = []

        def tracking_search(query, *, api_key, http_client=None, per_page=50):
            captured_queries.append(query)
            return PixabaySearch(hits=[_HIT_1], status="ok")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(forvo_returns=b"audio")
        used: set[str] = {_IMG_URL}  # already used
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            used_image_urls=used,
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=tracking_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.image_bytes is None  # hit was filtered out
        assert captured_queries

    async def test_passes_used_urls_to_search_fn(self):
        received: list[str] = []

        def tracking_search(query, *, api_key, http_client=None, per_page=50):
            received.append(query)
            return PixabaySearch(hits=[], status="no_results")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(forvo_returns=b"audio")
        pre_existing = {"https://cdn.pixabay.com/old.jpg"}
        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            used_image_urls=pre_existing,
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=tracking_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert received  # search was called

    async def test_no_used_urls_when_not_passed(self):
        """When used_image_urls is None, filtering uses an empty set."""
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(forvo_returns=b"audio")
        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        # No crash

    # ── LLM image-query override ───────────────────────────────────────────────

    async def test_image_query_override_forwarded_to_search(self):
        received: list[str | None] = []

        def tracking_search(query, *, api_key, http_client=None, per_page=50):
            received.append(query)
            # Return a hit whose tags overlap with the query so no retry fires
            return PixabaySearch(
                hits=[
                    {"webformatURL": _IMG_URL, "tags": "jail, cell", "imageWidth": 800, "imageHeight": 600, "likes": 42}
                ],
                status="ok",
            )

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            download_returns=(b"img", "jpg", _IMG_URL),
        )
        await fetch_card_media(
            "sodišče",
            "court",
            pixabay_key="key",
            image_query="empty jail cell",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=tracking_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert received == ["empty jail cell"]

    async def test_empty_image_query_skips_search_entirely(self):
        called: list[str] = []

        def tracking_search(query, *, api_key, http_client=None, per_page=50):
            called.append(query)
            return PixabaySearch(hits=[_HIT_1], status="ok")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(forvo_returns=b"audio")
        result = await fetch_card_media(
            "zato",
            "therefore",
            pixabay_key="key",
            image_query="",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=tracking_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert called == []
        assert result.image_bytes is None
        assert result.image_url is None

    async def test_none_image_query_uses_legacy_path(self):
        received: list[str | None] = []

        def tracking_search(query, *, api_key, http_client=None, per_page=50):
            received.append(query)
            return PixabaySearch(hits=[], status="no_results")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(forvo_returns=b"audio")
        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=tracking_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert received[0] is not None  # build_query produced something

    # ── Status fields ──────────────────────────────────────────────────────────

    async def test_status_skipped_on_empty_image_query(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(forvo_returns=b"audio")
        result = await fetch_card_media(
            "zato",
            "therefore",
            pixabay_key="key",
            image_query="",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.image_status == "skipped"

    async def test_status_ok_on_successful_image(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[_HIT_1], status="ok"),
            download_returns=(b"img", "jpg", _IMG_URL),
        )
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.image_status == "ok"
        assert result.image_bytes == b"img"

    async def test_status_rate_limited_propagates(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[], status="rate_limited"),
        )
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.image_status == "rate_limited"

    async def test_status_api_error_propagates(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[], status="api_error"),
        )
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.image_status == "api_error"

    async def test_download_failure_sets_api_error(self):
        forvo_fn, tts_fn, search_fn, _, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[_HIT_1], status="ok"),
        )

        def failing_download(hit, *, http_client=None):
            return None

        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=failing_download,
            _normalize_fn=norm_fn,
        )
        assert result.image_status == "api_error"
        assert result.image_bytes is None

    async def test_image_query_used_recorded(self):
        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[_HIT_1], status="ok"),
            download_returns=(b"img", "jpg", _IMG_URL),
        )
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            image_query="forest trees",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.image_query_used == "forest trees"

    # ── Retry logic ────────────────────────────────────────────────────────────

    async def test_retry_fires_on_no_results(self):
        """Search returns no_results → retry with build_query/english fallback."""
        call_count = 0

        def count_search(query, *, api_key, http_client=None, per_page=50):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return PixabaySearch(hits=[], status="no_results")
            return PixabaySearch(hits=[_HIT_1], status="ok")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            download_returns=(b"img", "jpg", _IMG_URL),
        )
        # Use explicit image_query that differs from build_query(english) so retry fires
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            image_query="fresh water stream",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=count_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert call_count == 2
        assert result.image_status == "ok"
        assert result.image_bytes == b"img"

    async def test_retry_fires_on_zero_overlap_ok(self):
        """Search ok but no overlap with primary query → retry."""
        call_count = 0

        def count_search(query, *, api_key, http_client=None, per_page=50):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                # ok but no overlap with "clear water" query tags
                return PixabaySearch(
                    hits=[
                        {
                            "webformatURL": _IMG_URL,
                            "tags": "sunset, beach",
                            "imageWidth": 800,
                            "imageHeight": 600,
                            "likes": 10,
                        }
                    ],
                    status="ok",
                )
            return PixabaySearch(hits=[_HIT_1], status="ok")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            download_returns=(b"img", "jpg", _IMG_URL),
        )
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            image_query="clear water",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=count_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert call_count == 2
        assert result.image_status == "ok"

    async def test_retry_fires_on_ok_all_duplicates(self):
        """Status ok but all hits already used → retry fires (available is empty)."""
        call_count = 0

        def count_search(query, *, api_key, http_client=None, per_page=50):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                # ok but the only hit is already on the card
                return PixabaySearch(
                    hits=[
                        {
                            "webformatURL": "http://img/used.jpg",
                            "tags": "clear, water",
                            "imageWidth": 800,
                            "imageHeight": 600,
                            "likes": 10,
                        }
                    ],
                    status="ok",
                )
            return PixabaySearch(hits=[_HIT_1], status="ok")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            download_returns=(b"img", "jpg", _IMG_URL),
        )
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            image_query="clear water",
            used_image_urls={"http://img/used.jpg"},
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=count_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert call_count == 2, "retry should fire when all hits are duplicates"
        assert result.image_status == "ok"

    async def test_no_retry_when_retry_query_equals_primary(self):
        """If build_query(english) == image_query, no retry even on no_results."""
        call_count = 0

        def count_search(query, *, api_key, http_client=None, per_page=50):
            nonlocal call_count
            call_count += 1
            return PixabaySearch(hits=[], status="no_results")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(forvo_returns=b"audio")
        # image_query="water" which IS build_query("water"), so retry_query == primary
        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            image_query="water",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=count_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert call_count == 1  # no retry

    async def test_never_two_retries(self):
        """At most one retry even if the retry also returns no_results."""
        call_count = 0

        def count_search(query, *, api_key, http_client=None, per_page=50):
            nonlocal call_count
            call_count += 1
            return PixabaySearch(hits=[], status="no_results")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(forvo_returns=b"audio")
        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            image_query="fresh water stream",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=count_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert call_count == 2  # primary + 1 retry max

    async def test_no_retry_on_rate_limited(self):
        call_count = 0

        def count_search(query, *, api_key, http_client=None, per_page=50):
            nonlocal call_count
            call_count += 1
            return PixabaySearch(hits=[], status="rate_limited")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(forvo_returns=b"audio")
        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=count_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert call_count == 1

    async def test_no_retry_on_api_error(self):
        call_count = 0

        def count_search(query, *, api_key, http_client=None, per_page=50):
            nonlocal call_count
            call_count += 1
            return PixabaySearch(hits=[], status="api_error")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(forvo_returns=b"audio")
        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=count_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert call_count == 1

    async def test_retry_error_keeps_retry_status(self):
        """A retry that itself errors keeps the retry's status."""
        call_count = 0

        def count_search(query, *, api_key, http_client=None, per_page=50):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return PixabaySearch(hits=[], status="no_results")
            return PixabaySearch(hits=[], status="rate_limited")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(forvo_returns=b"audio")
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            image_query="fresh water stream",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=count_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert result.image_status == "rate_limited"

    async def test_retry_uses_two_word_fallback(self):
        """When build_query(english) == primary, retry uses first 2 words of stripped gloss."""
        call_count = 0
        captured_queries: list[str] = []

        def count_search(query, *, api_key, http_client=None, per_page=50):
            nonlocal call_count
            call_count += 1
            captured_queries.append(query)
            return PixabaySearch(hits=[], status="no_results")

        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(forvo_returns=b"audio")
        # english has 3+ words; no image_query so primary = build_query(english) = english
        # build_query("water everywhere always") == "water everywhere always" (not in the query map)
        # retry: first 2 words of stripped = "water everywhere"
        await fetch_card_media(
            "voda",
            "water everywhere always",
            pixabay_key="key",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=count_search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        assert call_count == 2
        assert captured_queries[0] == "water everywhere always"
        assert captured_queries[1] == "water everywhere"

    # ── LLM chooser wiring ─────────────────────────────────────────────────────

    async def test_llm_choice_wins_over_tag_overlap(self):
        async def choosing_fn(word, english, query, hits, *, llm):
            return hits[0]  # always pick first

        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[_HIT_1], status="ok"),
            download_returns=(b"img", "jpg", _IMG_URL),
        )
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            llm="fake_llm",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _choose_fn=choosing_fn,
            _normalize_fn=norm_fn,
        )
        assert result.image_chooser == "llm"

    async def test_choose_fn_none_falls_back_to_tag_overlap(self):
        async def noop_choose(word, english, query, hits, *, llm):
            return None

        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[_HIT_1], status="ok"),
            download_returns=(b"img", "jpg", _IMG_URL),
        )
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            llm="fake_llm",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _choose_fn=noop_choose,
            _normalize_fn=norm_fn,
        )
        assert result.image_chooser == "tag_overlap"

    async def test_llm_none_never_calls_choose_fn(self):
        choose_called = False

        async def spy_choose(word, english, query, hits, *, llm):
            nonlocal choose_called
            choose_called = True
            return None

        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[_HIT_1], status="ok"),
            download_returns=(b"img", "jpg", _IMG_URL),
        )
        result = await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            llm=None,
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _choose_fn=spy_choose,
            _normalize_fn=norm_fn,
        )
        assert not choose_called
        assert result.image_chooser == "tag_overlap"

    async def test_chooser_empty_available_skips_choose(self):
        choose_called = False

        async def spy_choose(word, english, query, hits, *, llm):
            nonlocal choose_called
            choose_called = True
            return None

        forvo_fn, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"audio",
            search_returns=PixabaySearch(hits=[], status="no_results"),
        )
        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            llm="fake_llm",
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _choose_fn=spy_choose,
            _normalize_fn=norm_fn,
        )
        assert not choose_called

    # ── Event loop liveness ─────────────────────────────────────────────────────

    async def test_blocking_fetchers_do_not_block_event_loop(self):
        """Forvo/search/download/normalize are synchronous — offloaded to worker threads."""
        import asyncio
        import time

        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        def slow_forvo(word, *, language_code="sl", http_client=None):
            time.sleep(0.2)
            return _forvo_result(b"audio")

        _, tts_fn, search_fn, dl_fn, norm_fn = _make_fakes()
        task = asyncio.create_task(ticker())
        await asyncio.sleep(0)
        await fetch_card_media(
            "voda",
            "water",
            pixabay_key="key",
            _forvo_fn=slow_forvo,
            _tts_fn=tts_fn,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        ticks_during = ticks
        task.cancel()
        assert ticks_during >= 3, f"event loop was blocked during the fetch (ticks={ticks_during})"


# ── TestCardWordReading ────────────────────────────────────────────────────────


class TestCardWordReading:
    """A Cebuano card word reaches its voice with the word's reading.

    The card voice is told nothing but the letters otherwise, and Cebuano has
    no letters of its own: 'away' (quarrel) came out as the English word, and
    'semana' picked up a syllable (the owner's ear, 2026-10-19). The lesson
    drill has sent this reading since 2026-09-25, and in the owner's A/B the
    card takes with it were "definitely better".
    """

    async def _phonemes(self, word: str, language_code: str) -> list:
        sent: list = []

        async def recording_tts(text, *, voice=None, phonemes=None, stress_spelling=None):
            sent.append(phonemes)
            return b"tts_mp3"

        await fetch_card_media(
            word,
            "gloss",
            pixabay_key="key",
            language_code=language_code,
            forvo_enabled=False,
            normalize=False,
            image_query="",
            _tts_fn=recording_tts,
        )
        return sent

    async def test_a_cebuano_word_is_sent_with_its_reading(self):
        assert await self._phonemes("lubong", "ceb") == [{"lubong": "lu.ˈboŋ"}]

    async def test_a_cebuano_phrase_is_sent_with_a_reading_per_word(self):
        assert await self._phonemes("Maayong buntag", "ceb") == [{"maayong": "ma.ʔa.joŋ", "buntag": "ˈbun.taɡ"}]

    async def test_a_phrase_with_a_word_the_planner_cannot_read_is_sent_plain(self):
        """A half-read phrase aligns words to the wrong readings; plain is better."""
        assert await self._phonemes("alas 5", "ceb") == [None]

    async def test_a_language_that_did_not_ask_is_sent_plain(self):
        """Norwegian's card voice is Azure, where a map wraps every word in
        <phoneme> and would change audio nobody has listened to."""
        assert await self._phonemes("hotell", "no") == [None]


# ── a variant front voices its first form (the owner, 2026-10-23: two-form cards'
# audio is the full form only, as 'dili, di' and 'unya, nya' already are) ─────


class TestVariantFrontAudio:
    async def _spoken(self, front, language_code, *, forvo_finds):
        heard = {}

        def forvo(word, *, language_code="sl", http_client=None):
            heard["forvo"] = word
            return _forvo_result(b"forvo_mp3" if forvo_finds else None)

        async def tts(text, *, voice=None, phonemes=None, stress_spelling=None):
            heard["tts"] = text
            return b"tts_mp3"

        _, _, search_fn, dl_fn, norm_fn = _make_fakes(search_returns=PixabaySearch(hits=[], status="no_results"))
        await fetch_card_media(
            front,
            "x",
            pixabay_key="key",
            language_code=language_code,
            forvo_enabled=True,
            image_query="",
            _forvo_fn=forvo,
            _tts_fn=tts,
            _search_fn=search_fn,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
        )
        return heard

    @pytest.mark.parametrize(
        ("front", "lang", "first"), [("mot, imot", "no", "mot"), ("manong, nong", "ceb", "manong")]
    )
    async def test_forvo_and_tts_get_the_first_form(self, front, lang, first):
        assert await self._spoken(front, lang, forvo_finds=False) == {"forvo": first, "tts": first}

    async def test_a_phrase_with_a_comma_is_voiced_whole(self):
        """The control: a phrase is not a variant list, so nothing is cut."""
        front = "hei, hvordan går det"
        assert await self._spoken(front, "no", forvo_finds=True) == {"forvo": front}


# ── LanGeek first (tunatale-xsbh) ──────────────────────────────────────────────
# The real langeek client runs against a MockTransport serving the recorded
# responses; only its endpoint and throttle are handed in, so nothing here waits
# or reaches the network.

_LG_PHOTO = "https://cdn.langeek.co/photo/51927/original/?type=jpeg"


def _langeek_client(entries: list | dict | None, *, photo_status: int = 200, photo_bytes: bool = False):
    """LanGeek over a mock transport. *entries* is one response for every term, or one per term.

    ``photo_bytes``: every photo answers with its own URL as its bytes, so two
    senses' downloads differ (the walk tells them apart by bytes).
    """
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.example":
            body = entries.get(request.url.params["term"], []) if isinstance(entries, dict) else entries
            return httpx.Response(200, json=body or [])
        content = str(request.url).encode() if photo_bytes else b"LGK-IMG"
        return httpx.Response(photo_status, content=content, headers={"content-type": "image/jpeg"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def _langeek_search():
    from functools import partial

    from app.cards.media.langeek import _Throttle, search_langeek

    return partial(
        search_langeek, api_url="https://api.example/word/", throttle=_Throttle(1.0, lambda: 0.0, lambda _s: None)
    )


def _fixture(name: str) -> list:
    import json
    from pathlib import Path

    return json.loads((Path(__file__).parent / "fixtures" / "langeek" / f"{name}.json").read_text(encoding="utf-8"))


class _CountingSearch:
    def __init__(self, result: PixabaySearch) -> None:
        self.result, self.queries = result, []

    def __call__(self, query, *, api_key, http_client=None, per_page=50):
        self.queries.append(query)
        return self.result


def _entry(term: str, senses: list[tuple[int, str]]) -> list:
    """A LanGeek response whose exact entry *term* has these illustrated noun senses (id, definition)."""
    return [
        {
            "entry": term,
            "translations": {
                "noun": [
                    {"id": sid, "translation": d, "wordPhoto": {"photo": f"https://cdn.langeek.co/{sid}"}}
                    for sid, d in senses
                ]
            },
        }
    ]


class _SenseLLM:
    """The two LanGeek model calls, answered by call site: the headwords, then the ranking."""

    def __init__(self, *, terms: str, rank: str) -> None:
        self.replies = {"media_terms": terms, "media_sense": rank}
        self.prompts: dict[str, list[str]] = {"media_terms": [], "media_sense": []}

    async def complete(self, prompt, **kwargs):
        self.prompts[kwargs["call_site"]].append(prompt)
        return self.replies[kwargs["call_site"]]


class TestLangeekFirst:
    async def _fetch(
        self, english, *, entries, image_query=None, used=None, photo_status=200, photo_bytes=False, llm=None, **kw
    ):
        forvo_fn, tts_fn, _, dl_fn, norm_fn = _make_fakes(
            forvo_returns=b"a", download_returns=(b"PX-IMG", "jpg", _IMG_URL)
        )
        search = _CountingSearch(PixabaySearch(hits=[_HIT_1], status="ok"))
        result = await fetch_card_media(
            "kalipay",
            english,
            pixabay_key="key",
            language_code="no",
            http_client=_langeek_client(entries, photo_status=photo_status, photo_bytes=photo_bytes),
            used_image_urls=used,
            image_query=image_query,
            llm=llm,
            _forvo_fn=forvo_fn,
            _tts_fn=tts_fn,
            _search_fn=search,
            _download_fn=dl_fn,
            _normalize_fn=norm_fn,
            **{"_langeek_search_fn": _langeek_search(), **kw},
        )
        return result, search

    async def test_a_langeek_illustration_wins_and_pixabay_is_never_asked(self):
        used: set[str] = set()
        result, search = await self._fetch("happiness", entries=_fixture("happiness"), used=used)

        assert (result.image_bytes, result.image_ext, result.image_url) == (b"LGK-IMG", "jpg", _LG_PHOTO)
        assert (result.image_status, result.image_source, result.image_chooser) == ("ok", "langeek", "langeek")
        assert search.queries == []
        assert used == {_LG_PHOTO}

    async def test_a_langeek_miss_leaves_the_pixabay_path_as_it_was(self):
        result, search = await self._fetch("tree", entries=[])

        assert (result.image_bytes, result.image_source, result.image_chooser) == (b"PX-IMG", "pixabay", "tag_overlap")
        assert search.queries == ["tree"]

    async def test_an_abstract_word_the_query_skips_still_gets_langeeks_drawing(self):
        result, _ = await self._fetch("happiness", entries=_fixture("happiness"), image_query="")
        assert (result.image_status, result.image_source) == ("ok", "langeek")

    async def test_an_abstract_word_langeek_lacks_is_still_skipped(self):
        result, search = await self._fetch("happiness", entries=[], image_query="")
        assert (result.image_status, result.image_bytes, search.queries) == ("skipped", None, [])

    async def test_a_caller_that_wants_no_image_never_asks_langeek(self):
        """A drawn word's caller already holds its picture: no LanGeek search, no image back.

        The "" query alone does not say this, since LanGeek runs before that skip
        on purpose (abstract words). Without the flag, Cebuano ngadto's drawing
        was overwritten at add time by LanGeek's "there" (2026-11-13).
        """
        searched: list[str] = []
        real = _langeek_search()

        def search(term, **kw):
            searched.append(term)
            return real(term, **kw)

        result, pixabay = await self._fetch(
            "happiness", entries=_fixture("happiness"), image_query="", want_image=False, _langeek_search_fn=search
        )

        assert (result.image_status, result.image_bytes, searched, pixabay.queries) == ("skipped", None, [], [])
        assert result.audio_bytes is not None, "the audio half still runs"

    async def test_an_illustration_already_used_this_run_is_not_reused(self):
        result, _ = await self._fetch("happiness", entries=_fixture("happiness"), used={_LG_PHOTO})
        assert result.image_source == "pixabay"

    async def test_a_failed_download_falls_back_to_pixabay(self):
        result, _ = await self._fetch("happiness", entries=_fixture("happiness"), photo_status=404)
        assert result.image_source == "pixabay"

    async def test_a_homograph_asks_the_model_with_the_cards_sentence(self):
        llm = _SenseLLM(terms="", rank="3")
        result, _ = await self._fetch("band", entries=_fixture("band"), llm=llm, source_sentence="Nindot ang banda.")

        assert (result.image_source, result.image_chooser) == ("langeek", "langeek_llm")
        rank_prompt = llm.prompts["media_sense"][-1]
        assert "Sentence: Nindot ang banda." in rank_prompt
        assert "Language: Norwegian" in rank_prompt
        assert "3. band (noun) a group of musicians and singers playing popular music" in rank_prompt

    async def test_the_models_headwords_are_looked_up_after_the_glosss_own_words(self):
        """egenskap 'property': the drawing that fits is under 'characteristic' (tunatale-iiwm.15)."""
        looked_up: list[str] = []
        real = _langeek_search()

        def search(term, **kw):
            looked_up.append(term)
            return real(term, **kw)

        entries = {
            "property": _entry("property", [(1, "a building")]),
            "characteristic": _entry("characteristic", [(2, "a feature")]),
        }
        llm = _SenseLLM(terms="quality\ncharacteristic\nproperty", rank="2")
        result, _ = await self._fetch("property", entries=entries, llm=llm, photo_bytes=True, _langeek_search_fn=search)

        assert looked_up == ["property", "quality", "characteristic"]
        assert result.image_url == "https://cdn.langeek.co/2"
        assert "1. property (noun) a building\n2. characteristic (noun) a feature" in llm.prompts["media_sense"][-1]

    async def test_the_walk_passes_a_drawing_another_card_shows(self):
        entries = {"take": _entry("take", [(1, "reach and hold"), (2, "select"), (3, "carry")])}
        used: set[str] = set()
        taken = {b"https://cdn.langeek.co/1"}

        async def image_taken(data: bytes) -> bool:
            return data in taken

        result, search = await self._fetch(
            "take",
            entries=entries,
            llm=_SenseLLM(terms="", rank="1 2 3"),
            photo_bytes=True,
            used=used,
            image_taken=image_taken,
        )

        assert (result.image_source, result.image_url) == ("langeek", "https://cdn.langeek.co/2")
        assert search.queries == []
        assert used == {"https://cdn.langeek.co/1", "https://cdn.langeek.co/2"}, (
            "the taken drawing is barred for the run"
        )

    async def test_every_ranked_drawing_taken_goes_to_pixabay(self):
        """press: every sense that means 'pressure' is a drawing trykke or tvinge shows (owner, 2026-12-04)."""
        entries = {"pressure": _entry("pressure", [(1, "weight"), (2, "influence")])}

        async def image_taken(data: bytes) -> bool:
            return True

        result, search = await self._fetch(
            "pressure", entries=entries, llm=_SenseLLM(terms="", rank="1 2"), photo_bytes=True, image_taken=image_taken
        )
        assert result.image_source == "pixabay"
        assert search.queries == ["pressure"]

    async def test_a_failed_download_walks_on_to_the_next_sense(self):
        entries = {"take": _entry("take", [(1, "reach and hold"), (2, "select")])}
        calls: list[str] = []

        def download(sense, **_kw):
            calls.append(sense.photo_url)
            return None if sense.sense_id == 1 else (b"LGK2", "jpg", sense.photo_url)

        result, _ = await self._fetch(
            "take", entries=entries, llm=_SenseLLM(terms="", rank="1 2"), _langeek_download_fn=download
        )
        assert calls == ["https://cdn.langeek.co/1", "https://cdn.langeek.co/2"]
        assert result.image_bytes == b"LGK2"

    async def test_the_walk_stops_after_a_bounded_number_of_downloads(self):
        from app.cards.media.pipeline import MAX_LANGEEK_WALK

        senses = [(i, f"sense {i}") for i in range(1, MAX_LANGEEK_WALK + 3)]
        entries = {"take": _entry("take", senses)}
        downloads: list[int] = []

        def download(sense, **_kw):
            downloads.append(sense.sense_id)
            return (b"X%d" % sense.sense_id, "jpg", sense.photo_url)

        async def image_taken(data: bytes) -> bool:
            return True

        result, _ = await self._fetch(
            "take",
            entries=entries,
            llm=_SenseLLM(terms="", rank=" ".join(str(i) for i, _ in senses)),
            _langeek_download_fn=download,
            image_taken=image_taken,
        )
        assert len(downloads) == MAX_LANGEEK_WALK
        assert result.image_source == "pixabay"

    async def test_no_sense_the_model_accepts_goes_to_pixabay(self):
        result, _ = await self._fetch("band", entries=_fixture("band"), llm=_SenseLLM(terms="", rank="0"))
        assert result.image_source == "pixabay"

    async def test_a_homograph_with_no_model_goes_to_pixabay(self):
        result, _ = await self._fetch("band", entries=_fixture("band"))
        assert result.image_source == "pixabay"

    async def test_a_gloss_with_no_lookup_word_skips_langeek(self):
        result, _ = await self._fetch("(near you)", entries=_fixture("happiness"))
        assert result.image_source == "pixabay"


def test_a_langeek_picture_is_named_lgk_and_a_pixabay_one_is_unchanged():
    from app.cards.media.vocab_media import image_filename

    assert image_filename("happiness", b"x", "jpg", source="langeek").startswith("lgk_happiness_")
    assert image_filename("tree", b"x", "jpg") == image_filename("tree", b"x", "jpg", source="pixabay")
    assert image_filename("tree", b"x", "jpg").startswith("img_tree_")
