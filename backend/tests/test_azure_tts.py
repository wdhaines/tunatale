"""AzureTTSService — the official Speech endpoint behind the TTSService port.

Network is intercepted with respx at the httpx transport layer, so nothing here
patches ``app.*``: the boundary being faked is a real socket, not one of our own
functions. That is why this file needs no ``mock_allowlist.txt`` entry.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
import respx

from app.audio.azure_tts import AzureTTSService

SYNTH_URL = "https://eastus.tts.speech.microsoft.com/cognitiveservices/v1"
VOICES_URL = "https://eastus.tts.speech.microsoft.com/cognitiveservices/voices/list"


def _svc(**kw):
    kw.setdefault("key", "test-key")
    kw.setdefault("region", "eastus")
    # Timing is injected, not patched: the retry ladder and the inter-request
    # pacing are real code paths here, they just run at zero delay. Patching
    # asyncio.sleep would have meant a mock_allowlist.txt entry.
    kw.setdefault("min_delay", 0)
    kw.setdefault("retry_base_delay", 0)
    return AzureTTSService(**kw)


@respx.mock
async def test_synthesize_writes_audio_bytes(tmp_path):
    """A 200 with audio bytes lands on disk at output_path."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(200, content=b"ID3-audio"))
    out = tmp_path / "nested" / "o.mp3"

    await _svc().synthesize("Dober dan", "sl-SI-PetraNeural", out)

    assert out.read_bytes() == b"ID3-audio"
    assert route.called


@respx.mock
async def test_synthesize_sends_key_and_output_format(tmp_path):
    """The subscription key and the mp3 output format travel as headers."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(200, content=b"a"))

    await _svc(key="secret-abc").synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    headers = route.calls[0].request.headers
    assert headers["Ocp-Apim-Subscription-Key"] == "secret-abc"
    # 24 kHz / 48 kbit mono mp3 is what Edge Read Aloud returns, so switching
    # providers does not change the container or bitrate of rendered audio.
    assert headers["X-Microsoft-OutputFormat"] == "audio-24khz-48kbitrate-mono-mp3"
    assert "ssml" in headers["Content-Type"]


@respx.mock
async def test_ssml_carries_voice_rate_and_derived_locale(tmp_path):
    """Voice, rate, and an xml:lang derived from the voice id all reach the body."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(200, content=b"a"))

    await _svc().synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3", rate="-20%")

    body = route.calls[0].request.content.decode()
    assert 'name="nb-NO-FinnNeural"' in body
    assert 'rate="-20%"' in body
    # Locale is sliced off the voice id rather than looked up, so no language
    # literal enters app/ (scripts/check_language_literals.py).
    assert 'xml:lang="nb-NO"' in body


@respx.mock
async def test_ssml_escapes_text(tmp_path):
    """Ampersands and angle brackets are escaped, not injected into the markup."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(200, content=b"a"))

    await _svc().synthesize('a & b <c> "d"', "sl-SI-RokNeural", tmp_path / "o.mp3")

    body = route.calls[0].request.content.decode()
    assert "&amp;" in body and "&lt;c&gt;" in body
    # The raw form must not survive anywhere in the body.
    assert "a & b" not in body


@pytest.mark.parametrize(
    "kwargs,missing",
    [({"key": ""}, "AZURE_SPEECH_KEY"), ({"region": ""}, "AZURE_SPEECH_REGION")],
)
async def test_missing_credentials_raise_loudly(tmp_path, kwargs, missing):
    """Absent credentials fail at the call site and NAME the missing setting.

    The bead's oracle: no silent fallback to unrendered audio, and no silent
    routing to the edge provider. The message has to say which setting is
    missing, or the failure is a mystery at 2am.
    """
    with pytest.raises(RuntimeError, match=missing):
        await _svc(**kwargs).synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert not (tmp_path / "o.mp3").exists()


@respx.mock
async def test_cache_hit_skips_the_network(tmp_path):
    """A second identical render is served from cache without a request."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(200, content=b"cached-bytes"))
    svc = _svc(cache_dir=tmp_path / "cache")

    await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "one.mp3")
    await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "two.mp3")

    assert route.call_count == 1
    assert (tmp_path / "two.mp3").read_bytes() == b"cached-bytes"


@respx.mock
async def test_cache_key_separates_voice_and_rate(tmp_path):
    """Same text at a different voice or rate is a different cache entry."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(200, content=b"a"))
    svc = _svc(cache_dir=tmp_path / "cache")

    await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "1.mp3")
    await svc.synthesize("hei", "nb-NO-PernilleNeural", tmp_path / "2.mp3")
    await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "3.mp3", rate="-20%")

    assert route.call_count == 3


@respx.mock
async def test_transient_error_is_retried_then_succeeds(tmp_path):
    """A 503 is retried; the eventual 200 is what gets written."""
    route = respx.post(SYNTH_URL).mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(200, content=b"second-try"),
        ]
    )

    await _svc().synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 2
    assert (tmp_path / "o.mp3").read_bytes() == b"second-try"


@respx.mock
async def test_connect_error_is_retried(tmp_path):
    """A transport-level failure is transient too, not a hard stop."""
    route = respx.post(SYNTH_URL).mock(side_effect=[httpx.ConnectError("boom"), httpx.Response(200, content=b"ok")])

    await _svc().synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 2


@respx.mock
async def test_retry_exhaustion_raises_and_names_the_status(tmp_path, caplog):
    """Persistent failure raises rather than leaving a silently empty file."""
    respx.post(SYNTH_URL).mock(return_value=httpx.Response(503))

    with pytest.raises(RuntimeError, match="after 6 attempts"):
        await _svc().synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert not (tmp_path / "o.mp3").exists()
    assert "503" in caplog.text


@respx.mock
async def test_auth_failure_is_not_retried(tmp_path):
    """A 401 is a config error, not a transient one — fail fast and say so.

    Retrying a bad key three times just delays the diagnosis and burns quota.
    """
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(401))

    with pytest.raises(RuntimeError, match="401"):
        await _svc().synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 1


@respx.mock
async def test_list_voices_filters_by_language(tmp_path):
    """list_voices mirrors the edge adapter's filtering contract."""
    respx.get(VOICES_URL).mock(
        return_value=httpx.Response(
            200,
            json=[
                {"ShortName": "nb-NO-FinnNeural", "Locale": "nb-NO"},
                {"ShortName": "sl-SI-PetraNeural", "Locale": "sl-SI"},
            ],
        )
    )

    everything = await _svc().list_voices()
    filtered = await _svc().list_voices("sl-SI")

    assert len(everything) == 2
    assert [v["ShortName"] for v in filtered] == ["sl-SI-PetraNeural"]


@respx.mock
async def test_list_voices_requires_credentials():
    """The credential check guards voice listing too, not just synthesis."""
    with pytest.raises(RuntimeError, match="AZURE_SPEECH_KEY"):
        await _svc(key="").list_voices()


# ------------------------------------------------------------------
# Throttle: configurable concurrency from settings
# ------------------------------------------------------------------


@respx.mock
async def test_adapter_uses_settings_throttle_defaults(tmp_path):
    """Adapter reads max_concurrent_requests and min_request_delay_s from settings."""
    from app.config import settings

    svc = AzureTTSService()
    assert svc._max_concurrent == settings.tts_max_concurrent_requests
    assert svc._min_delay == settings.tts_min_request_delay_s


@respx.mock
async def test_adapter_respects_configured_concurrency_limit(tmp_path):
    """OBSERVED in-flight requests never exceed the configured limit.

    Deliberately asserts on concurrency measured inside the real request path
    rather than on ``_semaphore._value``. A semaphore that is constructed with
    the right number but never *held* satisfies the value check while leaving
    the burst bug — the whole defect this guards — completely intact. Drilled
    2026-08-19: dropping the ``async with self._semaphore`` in
    ``_do_synthesize`` leaves every value-based assertion green.
    """
    max_concurrent = 2
    in_flight = 0
    observed_max = 0

    async def _tracking(request):
        nonlocal in_flight, observed_max
        in_flight += 1
        observed_max = max(observed_max, in_flight)
        # Yield with the slot still held, so genuine overlap is observable.
        await asyncio.sleep(0.01)
        in_flight -= 1
        return httpx.Response(200, content=b"audio")

    respx.post(SYNTH_URL).mock(side_effect=_tracking)

    svc = _svc(max_concurrent_requests=max_concurrent)
    await asyncio.gather(
        *[svc.synthesize(f"phrase {i}", "nb-NO-FinnNeural", tmp_path / f"{i}.mp3") for i in range(max_concurrent * 6)]
    )

    assert observed_max > 0, "no request reached the transport — the test proves nothing"
    assert observed_max <= max_concurrent, f"adapter allowed {observed_max} in flight, limit is {max_concurrent}"


@respx.mock
async def test_429_retries_with_longer_backoff(tmp_path):
    """A429 is retried (not fatal like 401/403) and reaches eventual success."""
    route = respx.post(SYNTH_URL).mock(
        side_effect=[
            httpx.Response(429),
            httpx.Response(429),
            httpx.Response(200, content=b"ok"),
        ]
    )

    await _svc().synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 3
    assert (tmp_path / "o.mp3").read_bytes() == b"ok"


@respx.mock
async def test_401_is_not_retried(tmp_path):
    """A 401 is fatal — fail immediately, no retry."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(401))

    with pytest.raises(RuntimeError, match="401"):
        await _svc().synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 1


@respx.mock
async def test_403_is_not_retried(tmp_path):
    """A 403 is fatal — fail immediately, no retry."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(403))

    with pytest.raises(RuntimeError, match="403"):
        await _svc().synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 1


@respx.mock
async def test_pacing_delay_paid_on_429_and_on_success(tmp_path):
    """THE test for the burst-amplification fix.

    A 429 must pay its pacing delay before the semaphore slot frees, exactly
    like a success does — otherwise a throttled request exits instantly and
    the next request piles straight into the same window
    (findings-tts-pacing-2026-08-21.md). If ``_do_synthesize`` only sleeps on
    the success path (the bug), the failed attempt contributes nothing to the
    sleep sequence and this goes red.
    """
    route = respx.post(SYNTH_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"date": "x"}, content=b"Downstream Service Throttled"),
            httpx.Response(200, content=b"ok"),
        ]
    )
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    svc = _svc(min_delay=0.3, retry_base_delay=0, sleep=fake_sleep)
    await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 2
    pacing_sleeps = [s for s in sleeps if s == 0.3]
    assert len(pacing_sleeps) == 2, f"expected the pacing delay on BOTH attempts (429 and success), got sleeps={sleeps}"


@respx.mock
@pytest.mark.parametrize("status", [401, 403])
async def test_fatal_status_records_zero_sleeps(tmp_path, status):
    """401/403 raise immediately, naming the status, and pay NO pacing delay.

    Retrying (or pacing for a retry) cannot fix bad credentials — the fix for
    item 1 must not accidentally make every attempt sleep unconditionally.
    """
    respx.post(SYNTH_URL).mock(return_value=httpx.Response(status))
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    svc = _svc(min_delay=0.3, retry_base_delay=0.3, sleep=fake_sleep)
    with pytest.raises(RuntimeError, match=str(status)):
        await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert sleeps == [], f"a fatal status must record ZERO sleeps, got {sleeps}"


@respx.mock
async def test_429_headers_and_body_logged_once_per_instance(tmp_path, caplog):
    """The first 429 dumps headers+body; a second 429 on the same instance does not.

    The body is the only signal Azure's istio-envoy throttle gives
    (findings-tts-pacing-2026-08-21.md) — it must reach the log, but a burst
    of dozens of 429s must not repeat the dump dozens of times.
    """
    body = b"Downstream Service Throttled. Please try again in some time"
    route = respx.post(SYNTH_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"server": "istio-envoy"}, content=body),
            httpx.Response(200, content=b"ok"),
            httpx.Response(429, headers={"server": "istio-envoy"}, content=body),
            httpx.Response(200, content=b"ok"),
        ]
    )
    with caplog.at_level("WARNING"):
        svc = _svc()
        await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o1.mp3")
        await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o2.mp3")

    assert route.call_count == 4
    assert caplog.text.count("Downstream Service Throttled") == 1
    assert "istio-envoy" in caplog.text


@respx.mock
async def test_retry_after_seconds_exceeding_ladder_wins(tmp_path):
    """Retry-After: 5, when it exceeds the ladder value, wins — max(header, ladder)."""
    route = respx.post(SYNTH_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "5"}, content=b"throttled"),
            httpx.Response(200, content=b"ok"),
        ]
    )
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    # ladder at attempt 0 = retry_base_delay * 4 * 2**0 = 0.5*4 = 2.0 < 5
    svc = _svc(min_delay=0, retry_base_delay=0.5, sleep=fake_sleep)
    await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 2
    assert sleeps[1] == pytest.approx(5.0)


@respx.mock
async def test_retry_after_seconds_below_ladder_is_ignored(tmp_path):
    """Retry-After: 0.1, below the ladder, does not shorten the wait."""
    route = respx.post(SYNTH_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "0.1"}, content=b"throttled"),
            httpx.Response(200, content=b"ok"),
        ]
    )
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    # ladder at attempt 0 = 0.5*4*2**0 = 2.0 > 0.1
    svc = _svc(min_delay=0, retry_base_delay=0.5, sleep=fake_sleep)
    await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 2
    # The ladder rung is 2.0s and jitter only ever ADDS, so the wait sits in
    # [2.0, 3.0) — anything at or below 2.0 would mean the header shortened it.
    assert 2.0 <= sleeps[1] < 3.0, f"the 0.1s header shortened the 2.0s ladder rung: {sleeps}"


@respx.mock
async def test_retry_after_http_date_waits_the_right_delta(tmp_path):
    """Retry-After as an HTTP-date (the other RFC 9110 wire form) is honoured."""
    import datetime
    from email.utils import format_datetime

    target = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=10)
    route = respx.post(SYNTH_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": format_datetime(target, usegmt=True)}, content=b"throttled"),
            httpx.Response(200, content=b"ok"),
        ]
    )
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    # ladder at attempt 0 = 0.1*4 = 0.4, well under the ~10s date delta.
    svc = _svc(min_delay=0, retry_base_delay=0.1, sleep=fake_sleep)
    await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 2
    # abs must exceed 1.0, and that is not slack — it is what the wire format
    # costs. An HTTP-date has ONE-SECOND resolution, so `format_datetime` throws
    # away `target`'s fractional second; the parsed delta is therefore up to a
    # full second short, plus however long the request round trip took. At
    # abs=1.0 the tolerance was exactly the truncation with zero margin left,
    # and CI duly failed at 8.995752 (= 10 - 0.9998 truncation - 0.0044 elapsed)
    # on 2026-08-23 whenever the clock happened to sit near a second boundary.
    assert sleeps[1] == pytest.approx(10.0, abs=2.0)


@respx.mock
async def test_retry_after_http_date_without_timezone_is_treated_as_utc(tmp_path):
    """An HTTP-date with no zone offset is naive; RFC 9110 dates are always GMT.

    ``email.utils.parsedate_to_datetime`` returns a naive ``datetime`` for a
    date string with no zone component — this pins that ``_parse_retry_after``
    fills in UTC rather than comparing naive-to-aware and raising.
    """
    import datetime

    target = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=10)
    # No "GMT"/zone suffix — the wire form email.utils treats as tz-naive.
    naive_date = target.strftime("%a, %d %b %Y %H:%M:%S")
    route = respx.post(SYNTH_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": naive_date}, content=b"throttled"),
            httpx.Response(200, content=b"ok"),
        ]
    )
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    svc = _svc(min_delay=0, retry_base_delay=0.1, sleep=fake_sleep)
    await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 2
    # abs must exceed 1.0, and that is not slack — it is what the wire format
    # costs. An HTTP-date has ONE-SECOND resolution, so `format_datetime` throws
    # away `target`'s fractional second; the parsed delta is therefore up to a
    # full second short, plus however long the request round trip took. At
    # abs=1.0 the tolerance was exactly the truncation with zero margin left,
    # and CI duly failed at 8.995752 (= 10 - 0.9998 truncation - 0.0044 elapsed)
    # on 2026-08-23 whenever the clock happened to sit near a second boundary.
    assert sleeps[1] == pytest.approx(10.0, abs=2.0)


@respx.mock
async def test_retry_after_malformed_is_ignored_not_raised(tmp_path):
    """A nonsense Retry-After value falls back to the ladder and never raises."""
    route = respx.post(SYNTH_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "soon"}, content=b"throttled"),
            httpx.Response(200, content=b"ok"),
        ]
    )
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    svc = _svc(min_delay=0, retry_base_delay=0.5, sleep=fake_sleep)
    await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 2
    assert 2.0 <= sleeps[1] < 3.0, f"a malformed header did not fall back to the 2.0s ladder rung: {sleeps}"


# ------------------------------------------------------------------
# Per-provider pacing override
# ------------------------------------------------------------------


async def test_azure_falls_back_to_shared_delay_when_no_override(monkeypatch):
    """With no per-provider override set, Azure's pacing is byte-identical to the shared setting."""
    from app.config import settings

    monkeypatch.setattr(settings, "tts_azure_min_request_delay_s", None)
    svc = AzureTTSService(key="k", region="r")

    assert svc._min_delay == settings.tts_min_request_delay_s


async def test_azure_per_provider_override_wins_over_shared(monkeypatch):
    """A configured Azure-specific delay overrides the shared setting."""
    from app.config import settings

    monkeypatch.setattr(settings, "tts_azure_min_request_delay_s", 0.05)
    monkeypatch.setattr(settings, "tts_min_request_delay_s", 0.99)
    svc = AzureTTSService(key="k", region="r")

    assert svc._min_delay == 0.05


# ------------------------------------------------------------------
# Retry ladder base delay: configurable, like every other pacing knob
# ------------------------------------------------------------------


async def test_azure_retry_base_delay_comes_from_settings(monkeypatch):
    """The ladder's base delay resolves from settings, like min_delay beside it.

    It was the one pacing knob a caller could not reach without constructing the
    adapter by hand — and production never does, it goes through
    ``get_tts_service()``. So a render's worst case was a hardcoded 15.5s of
    backoff per exhausted clip with no way to tune it, in production or in a test.
    """
    from app.config import settings

    monkeypatch.setattr(settings, "tts_retry_base_delay_s", 0.03)

    assert AzureTTSService(key="k", region="r")._retry_base_delay == 0.03


async def test_azure_explicit_retry_base_delay_wins_over_settings(monkeypatch):
    """An explicit argument still beats the setting — same precedence as min_delay."""
    from app.config import settings

    monkeypatch.setattr(settings, "tts_retry_base_delay_s", 0.03)

    assert AzureTTSService(key="k", region="r", retry_base_delay=0.25)._retry_base_delay == 0.25


def test_retry_base_delay_default_preserves_the_shipped_ladder():
    """0.5 is load-bearing, not arbitrary — it is the rung spacing MAX_RETRIES was
    sized against (azure_tts.py's MAX_RETRIES note). Making the value configurable
    must not quietly re-tune the ladder it feeds."""
    from app.config import settings

    assert settings.tts_retry_base_delay_s == 0.5


@respx.mock
async def test_no_trailing_sleep_after_final_attempt(tmp_path):
    """The retry ladder does not sleep after the final (failed) attempt.

    A trailing sleep adds dead time to every terminal failure — and with a
    six-rung ladder that is a 32-second rung nobody is waiting for.

    ⚠️ Asserted on the injected sleep SEQUENCE, not on wall-clock as this test
    used to be: at retry_base_delay=1 the real ladder is 1+2+4+8+16 = 31s, so
    the old elapsed-time form would have turned into a half-minute test that
    still could not say WHERE the extra sleep was. This is the shape the
    equivalent test in the retired adapter's suite already used.
    """
    respx.post(SYNTH_URL).mock(return_value=httpx.Response(503))
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    svc = _svc(min_delay=0, retry_base_delay=1, sleep=fake_sleep)
    with pytest.raises(RuntimeError, match="after 6 attempts"):
        await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    # 503 is a plain transient, so no 429 jitter: the ladder is exactly
    # 2**attempt. Five backoffs for six attempts — never one after the last.
    backoffs = [s for s in sleeps if s > 0]
    assert backoffs == [1, 2, 4, 8, 16], f"expected five backoffs and no trailing sleep, got {sleeps}"


# ------------------------------------------------------------------
# Discriminating test: renderer completes a multi-section lesson
# despite a concurrency-limited fake TTSService
# ------------------------------------------------------------------


async def test_renderer_completes_through_a_throttled_tts_port(tmp_path):
    """The renderer drives a multi-section lesson to completion through the port.

    ⚠️ This is a SMOKE test, not the concurrency guard. The throttle lives in
    the adapter, and this test replaces the adapter with a fake — so nothing
    here can prove the real semaphore is held. An earlier version asserted
    ``observed_max <= SAFE_LIMIT`` while the fake itself constructed the
    semaphore that produced that number, which made the assertion a test of
    ``asyncio.Semaphore`` rather than of any code in this repo. Verified
    2026-08-19: disabling the real throttle entirely left it green.

    The real guard is ``test_adapter_respects_configured_concurrency_limit``,
    which measures in-flight count inside the adapter's own request path.
    """
    from app.audio.pause_calculator import NaturalPauseCalculator
    from app.audio.renderer import LessonRenderer
    from app.config import settings
    from app.models.lesson import Lesson, Phrase, Section, SectionType

    observed_max = 0
    in_flight = 0

    class FakeTTS:
        def __init__(self):
            self._semaphore = asyncio.Semaphore(settings.tts_max_concurrent_requests)

        async def synthesize(
            self,
            text,
            voice_id,
            output_path,
            rate="+0%",
            phonemes=None,
            speak_locale=None,
            enunciation=None,
            line=False,
            stressed=None,
            stress_spelling=None,
        ):
            nonlocal in_flight, observed_max
            async with self._semaphore:
                in_flight += 1
                observed_max = max(observed_max, in_flight)
                try:
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    import struct

                    rate_hz = 24000
                    n_frames = rate_hz // 10
                    data = b"\x00\x00" * n_frames
                    header = struct.pack(
                        "<4sI4s4sIHHIIHH4sI",
                        b"RIFF",
                        36 + len(data),
                        b"WAVE",
                        b"fmt ",
                        16,
                        1,
                        1,
                        rate_hz,
                        rate_hz * 2,
                        2,
                        16,
                        b"data",
                        len(data),
                    )
                    output_path.write_bytes(header + data)
                    await asyncio.sleep(0)
                finally:
                    in_flight -= 1

        async def list_voices(self, language_code=None):
            return []

    lesson = Lesson(
        title="Day 1",
        language_code="sl",
        narrator_voice="en-US-GuyNeural",
        sections=[
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[
                    Phrase(text="dober dan", voice_id="sl-SI-PetraNeural", language_code="sl"),
                    Phrase(text="hvala", voice_id="sl-SI-PetraNeural", language_code="sl"),
                ],
            ),
            Section(
                section_type=SectionType.TRANSLATED,
                phrases=[
                    Phrase(text="nasvidenje", voice_id="sl-SI-PetraNeural", language_code="sl"),
                    Phrase(text="prosim", voice_id="sl-SI-PetraNeural", language_code="sl"),
                ],
            ),
        ],
    )

    renderer = LessonRenderer(
        tts=FakeTTS(),
        preprocessors={"sl": type("P", (), {"preprocess": lambda self, text, st: text})()},
        pause_calculator=NaturalPauseCalculator(),
    )
    out = tmp_path / "lesson.wav"
    cues = await renderer.render(lesson, out)

    assert out.exists()
    assert len(cues) > 0
    assert observed_max > 0, "the fake port was never called — the smoke test proves nothing"


# ------------------------------------------------------------------
# Stage 2b: per-token IPA through the <phoneme> seam
# (brief-phoneme-seam-stage2b-2026-08.md)
# ------------------------------------------------------------------

_VOICE = "nb-NO-FinnNeural"

# Oracles measured at ed613f7: with phonemes=None OR {} the cache key must
# still produce these exact digests — an unconditional key change would
# orphan hundreds of MB of audio under backend/media and backend/output.
_ORACLE_DIGESTS = [
    ("hagen", "+0%", "803c3e2e01f51e65"),
    ("hagen", "-40%", "c6281c5b2791d2b9"),
    ("Jeg vil gjerne ha en kaffe", "+0%", "4790e4bf997cb0b2"),
]

_MARKUP_TEXT = '<phoneme alphabet="ipa" ph="hɑː.gən">hagen</phoneme>'
_MARKUP_SSML = (
    '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="nb-NO">'
    '<voice name="nb-NO-FinnNeural"><prosody rate="+0%">'
    '&lt;phoneme alphabet="ipa" ph="hɑː.gən"&gt;hagen&lt;/phoneme&gt;'
    "</prosody></voice></speak>"
)
_PLAIN_SSML = (
    '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="nb-NO">'
    '<voice name="nb-NO-FinnNeural"><prosody rate="+0%">hagen</prosody></voice></speak>'
)


@pytest.mark.parametrize("phonemes", [None, {}], ids=["none", "empty"])
@pytest.mark.parametrize("text,rate,digest", _ORACLE_DIGESTS)
def test_cache_digests_unchanged_without_phonemes(tmp_path, phonemes, text, rate, digest):
    """None and {} must be indistinguishable from pre-stage behaviour."""
    assert _svc(cache_dir=tmp_path)._cache_path(text, _VOICE, rate, phonemes).name == f"{digest}.mp3"


def test_an_empty_mapping_is_the_same_key_as_no_mapping(tmp_path):
    """tunatale-3q0u: the guarantee that keeps ~460 MB of audio addressable.

    _cache_path extends the key ONLY when the mapping is non-empty. That is what
    makes "nothing above the syllable moved" mean BYTE-IDENTICAL rather than
    merely "probably fine": a phrase the planner declines resolves to the exact
    pre-IPA three-part key, so its already-rendered clip is still found.

    backend/media and backend/output hold 367 MB and 92 MB of real generated
    audio keyed on the three-part form. An unconditional extension orphans all
    of it — silently, because the symptom is a cache miss and a re-render, not
    an error. Tested at all three spellings a caller can produce, since the
    renderer passes None and the SSML builder is reached with {}.
    """
    svc = _svc(cache_dir=tmp_path)

    omitted = svc._cache_path("hagen", _VOICE, "+0%")
    explicit_none = svc._cache_path("hagen", _VOICE, "+0%", None)
    empty_dict = svc._cache_path("hagen", _VOICE, "+0%", {})

    assert omitted.name == explicit_none.name == empty_dict.name


def test_non_empty_mapping_changes_the_cache_key(tmp_path):
    svc = _svc(cache_dir=tmp_path)

    plain = svc._cache_path("hagen", _VOICE, "+0%")
    mapped = svc._cache_path("hagen", _VOICE, "+0%", {"hagen": "hɑː.gən"})

    assert mapped.name != plain.name


def test_different_mappings_produce_different_keys(tmp_path):
    svc = _svc(cache_dir=tmp_path)

    a = svc._cache_path("hagen", _VOICE, "+0%", {"hagen": "hɑː.gən"})
    b = svc._cache_path("hagen", _VOICE, "+0%", {"hagen": "haː.ɡən"})

    assert a.name != b.name


def test_mapping_order_does_not_change_the_key(tmp_path):
    svc = _svc(cache_dir=tmp_path)

    a = svc._cache_path("Jeg vil gjerne ha en kaffe", _VOICE, "+0%", {"kaffe": "kɑf.fə", "vil": "ʋɪl"})
    b = svc._cache_path("Jeg vil gjerne ha en kaffe", _VOICE, "+0%", {"vil": "ʋɪl", "kaffe": "kɑf.fə"})

    assert a.name == b.name


def test_ssml_markup_in_text_stays_escaped():
    """THE injection guard: caller-supplied <phoneme> in text must never survive."""
    assert AzureTTSService._build_ssml(_MARKUP_TEXT, _VOICE, "+0%") == _MARKUP_SSML


@pytest.mark.parametrize("phonemes", [None, {}], ids=["none", "empty"])
def test_ssml_markup_stays_escaped_without_a_real_mapping(phonemes):
    assert AzureTTSService._build_ssml(_MARKUP_TEXT, _VOICE, "+0%", phonemes) == _MARKUP_SSML


def test_ssml_plain_text_is_byte_identical():
    assert AzureTTSService._build_ssml("hagen", _VOICE, "+0%") == _PLAIN_SSML


def test_single_token_is_wrapped():
    body = AzureTTSService._build_ssml("hagen", _VOICE, "+0%", {"hagen": "hɑː.gən"})

    assert '<phoneme alphabet="ipa" ph="hɑː.gən">hagen</phoneme>' in body


def test_mapped_tokens_wrapped_and_unmapped_left_plain():
    body = AzureTTSService._build_ssml("Jeg vil gjerne ha en kaffe", _VOICE, "+0%", {"jeg": "jæɪ", "kaffe": "kɑf.fə"})

    assert '<phoneme alphabet="ipa" ph="jæɪ">Jeg</phoneme>' in body
    assert '<phoneme alphabet="ipa" ph="kɑf.fə">kaffe</phoneme>' in body
    assert body.count('<phoneme alphabet="ipa" ph="') == 2
    assert " vil gjerne ha en " in body


def test_punctuation_and_spacing_preserved_exactly():
    body = AzureTTSService._build_ssml("hagen, huset.", _VOICE, "+0%", {"hagen": "hɑː.gən", "huset": "huː.sə"})

    assert (
        '<phoneme alphabet="ipa" ph="hɑː.gən">hagen</phoneme>, <phoneme alphabet="ipa" ph="huː.sə">huset</phoneme>.'
    ) in body


def test_lookup_is_case_insensitive_and_surface_form_is_kept():
    body = AzureTTSService._build_ssml("Hagen", _VOICE, "+0%", {"hagen": "hɑː.gən"})

    assert '<phoneme alphabet="ipa" ph="hɑː.gən">Hagen</phoneme>' in body


def test_ipa_special_characters_are_escaped_inside_the_ph_attribute():
    body = AzureTTSService._build_ssml("hagen", _VOICE, "+0%", {"hagen": 'a&b<c>d"e'})

    assert 'ph="a&amp;b&lt;c&gt;d&quot;e"' in body


@respx.mock
async def test_synthesize_sends_the_phoneme_markup_to_the_wire(tmp_path):
    """The mapping travels from the keyword argument into the posted SSML."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(200, content=b"a"))

    await _svc().synthesize("Jeg vil gjerne ha en kaffe", _VOICE, tmp_path / "o.mp3", phonemes={"kaffe": "kɑf.fə"})

    body = route.calls[0].request.content.decode()
    assert '<phoneme alphabet="ipa" ph="kɑf.fə">kaffe</phoneme>' in body


# ---------------------------------------------------------------------------
# The <lang> seam: a voice from another locale speaking the target language
# (tunatale-rag.4)
# ---------------------------------------------------------------------------
#
# MEASURED 2026-09-12, and it overturns an earlier reverted conclusion. The
# wrapper was once measured to be a no-op and removed — correctly on that
# evidence, which used sentences a Multilingual voice's own language detection
# already handled. On an utterance it mis-detects, the wrapper is decisive.
#
# "Kavno pivo je na meniju, je hladno ali toplo?" in sl-SI, errors out of 9
# words, transcribed by Azure STT:
#
#   voice                              no <lang>   with <lang>
#   sl-SI-RokNeural (native)               0           0    (identical PCM)
#   en-AU-WilliamMultilingualNeural        8           0
#   en-US-EmmaMultilingualNeural           7           0
#   en-US-AvaMultilingualNeural            6           0
#   fr-FR-VivienneMultilingualNeural       5           0
#   de-DE-FlorianMultilingualNeural        1           0
#   de-DE-SeraphinaMultilingualNeural      2           0
#
# William's unwrapped render transcribes in en-US as "Cavano pivo je na manager
# je ladno Ali toplo" — it read "meniju" as the English word "manager". The
# failure is per-utterance language mis-detection, which a native voice cannot
# have. On the native voice the wrapper is a genuine no-op (byte-identical
# PCM), which is the control that makes the rest of this readable.

_ML_VOICE = "en-AU-WilliamMultilingualNeural"
_WRAPPED_SSML = (
    '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="en-AU">'
    '<voice name="en-AU-WilliamMultilingualNeural"><lang xml:lang="nb-NO">'
    '<prosody rate="+0%">hagen</prosody>'
    "</lang></voice></speak>"
)


def test_a_foreign_voice_is_wrapped_in_lang():
    assert AzureTTSService._build_ssml("hagen", _ML_VOICE, "+0%", speak_locale="nb-NO") == _WRAPPED_SSML


def test_the_wrapper_sits_inside_voice_and_outside_prosody():
    """Order matters: <prosody> must stay inside the <lang> it applies to.

    Azure's SSML schema allows <lang> under <voice> and <prosody> under <lang>;
    inverting them is not equivalent markup, and the measured rescue above was
    obtained with this nesting.
    """
    ssml = AzureTTSService._build_ssml("hagen", _ML_VOICE, "+0%", speak_locale="nb-NO")

    assert ssml.index("<voice") < ssml.index("<lang") < ssml.index("<prosody")


def test_a_native_voice_is_not_wrapped():
    """speak_locale the voice already speaks must change nothing at all.

    Every existing render is a native voice, so this is the case that keeps
    hundreds of MB of audio byte-reproducible — and on the wire the native
    voice was measured to produce identical PCM either way, so emitting the
    wrapper would be markup with no meaning.
    """
    assert AzureTTSService._build_ssml("hagen", _VOICE, "+0%", speak_locale="nb-NO") == _PLAIN_SSML


# MEASURED 2026-09-30 (user report: "very bad pronunciation (non-English) of
# come in, come in" in a Cebuano lesson's English). A Multilingual voice
# detects the language per utterance EVEN IN ITS OWN LOCALE, so "the voice
# already speaks it" is true of a native voice and false of a Multilingual one.
# "Come in, come in." in en-US, transcribed by Azure STT in en-US:
#
#   voice                              no <lang>                 <lang en-US>
#   en-US-EmmaMultilingualNeural       "Kumain, Kumain."  0.10   "Come in, come in." 0.87
#   en-US-NancyMultilingualNeural      "Comin comeen."    0.05   "Come in, come in." 0.92
#   en-US-AdamMultilingualNeural       "Coming."          0.10   "Come in, come in." 0.91
#   en-US-DustinMultilingualNeural     "Kumeyin Kumayin." 0.06   "Come in, come in." 0.93
#   en-US-DavisMultilingualNeural      "Cumin, Cumin."    0.06   "Come in, come in." 0.82
#   en-US-GuyNeural (native control)   "Come in, come in." 0.80  "Come in, come in." 0.79
#
# Every Multilingual English reader in the cast, narrator included, failed
# unwrapped; the native control did not. Emma read it as Tagalog "kumain".

_ML_EN_VOICE = "en-US-EmmaMultilingualNeural"


def test_a_multilingual_voice_is_wrapped_even_in_its_own_locale():
    ssml = AzureTTSService._build_ssml("Come in, come in.", _ML_EN_VOICE, "+0%", speak_locale="en-US")

    assert '<lang xml:lang="en-US"><prosody rate="+0%">Come in, come in.</prosody></lang>' in ssml


def test_a_multilingual_voice_in_its_own_locale_gets_its_own_cache_key():
    """The unwrapped clip is the mis-detected one, so it must not be served."""
    az = AzureTTSService(cache_dir=Path("/nonexistent"), key="k", region="r")
    text = "Come in, come in."
    assert az._cache_path(text, _ML_EN_VOICE, "+0%", None, "en-US") != az._cache_path(text, _ML_EN_VOICE, "+0%")


@pytest.mark.parametrize("speak_locale", [None, ""], ids=["none", "empty"])
def test_no_speak_locale_leaves_the_ssml_untouched(speak_locale):
    assert AzureTTSService._build_ssml("hagen", _VOICE, "+0%", speak_locale=speak_locale) == _PLAIN_SSML


def test_a_foreign_voice_without_a_speak_locale_is_left_alone():
    """No locale supplied means no claim about the language — emit nothing.

    This is the pre-change behaviour and the reason a caller that knows nothing
    about languages (the vocab-card path with an explicit voice) cannot be
    broken by this seam.
    """
    ssml = AzureTTSService._build_ssml("hagen", _ML_VOICE, "+0%")

    assert "<lang" not in ssml
    assert 'xml:lang="en-AU"' in ssml


def test_the_speak_locale_is_attribute_escaped():
    """THE injection guard, same as the ph attribute: markup cannot enter here.

    The quote style is quoteattr's business — it switches to single quotes when
    the value contains a double quote — so the assertion is about the angle
    brackets, which is the part that would become markup.
    """
    ssml = AzureTTSService._build_ssml("hagen", _ML_VOICE, "+0%", speak_locale='x"><script>')

    assert "<script>" not in ssml
    assert "&lt;script&gt;" in ssml


def test_the_wrapper_composes_with_phoneme_markup():
    """Norwegian stress overrides and a foreign voice must both survive.

    nb male-2 is a Multilingual voice AND Norwegian forces stress through
    <phoneme>, so these two seams meet on the same clip. Measured on the wire:
    William's three renders (plain / IPA-A / IPA-B) hash to three distinct PCMs
    and the voice is deterministic, so <phoneme> is honoured, not ignored.
    """
    ssml = AzureTTSService._build_ssml("hagen", _ML_VOICE, "+0%", {"hagen": "hɑː.gən"}, speak_locale="nb-NO")

    assert '<lang xml:lang="nb-NO">' in ssml
    assert '<phoneme alphabet="ipa" ph="hɑː.gən">hagen</phoneme>' in ssml


@pytest.mark.parametrize("speak_locale", [None, "nb-NO"], ids=["none", "native"])
@pytest.mark.parametrize("text,rate,digest", _ORACLE_DIGESTS)
def test_cache_digests_unchanged_when_no_wrapper_is_emitted(tmp_path, speak_locale, text, rate, digest):
    """The 331 MB guard, extended to the new argument.

    Same rule as the phoneme mapping: the key grows ONLY when the SSML actually
    changes. A native voice with its own locale passed in is the common case
    once this is wired — every narrator line and every role-1 line — so if that
    extended the key, the first render after this change would re-synthesize
    the entire corpus.
    """
    svc = _svc(cache_dir=tmp_path)

    assert svc._cache_path(text, _VOICE, rate, None, speak_locale).name == f"{digest}.mp3"


def test_a_wrapped_render_gets_its_own_cache_key(tmp_path):
    svc = _svc(cache_dir=tmp_path)

    plain = svc._cache_path("hagen", _ML_VOICE, "+0%")
    wrapped = svc._cache_path("hagen", _ML_VOICE, "+0%", None, "nb-NO")

    assert wrapped.name != plain.name


def test_different_speak_locales_produce_different_keys(tmp_path):
    """The same voice serves several languages, and the audio differs by locale.

    A Multilingual voice can be male-2 in more than one language at once, so
    two languages can ask it for the same surface string — "kava" is a word in
    more than one Slavic language. Without the locale in the key, whichever
    rendered first would serve both.
    """
    svc = _svc(cache_dir=tmp_path)

    a = svc._cache_path("kava", _ML_VOICE, "+0%", None, "sl-SI")
    b = svc._cache_path("kava", _ML_VOICE, "+0%", None, "hr-HR")

    assert a.name != b.name


@respx.mock
async def test_synthesize_sends_the_lang_wrapper_to_the_wire(tmp_path):
    """The locale travels from the keyword argument into the posted SSML."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(200, content=b"a"))

    await _svc().synthesize("Kavno pivo", _ML_VOICE, tmp_path / "o.mp3", speak_locale="sl-SI")

    assert '<lang xml:lang="sl-SI">' in route.calls[0].request.content.decode()


@respx.mock
async def test_a_wrapped_render_is_cached_and_reused(tmp_path):
    """One round trip, then a cache hit — the new argument must not defeat caching."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(200, content=b"a"))
    svc = _svc(cache_dir=tmp_path / "cache")

    await svc.synthesize("Kavno pivo", _ML_VOICE, tmp_path / "one.mp3", speak_locale="sl-SI")
    await svc.synthesize("Kavno pivo", _ML_VOICE, tmp_path / "two.mp3", speak_locale="sl-SI")

    assert route.call_count == 1
    assert (tmp_path / "two.mp3").read_bytes() == b"a"


# ---------------------------------------------------------------------------
# A ladder patient enough to outlast a throttling episode (tunatale-uxm0)
# ---------------------------------------------------------------------------
#
# Measured 2026-08-28, real cold day-8 render at concurrency 3: 76 x 429 spread
# across EVERY second of a 29 s render (1-6 per second, no quiet window), and
# 64% of requests succeeded anyway. The throttle is a sustained condition, not
# a burst — so the ladder's job is to keep re-drawing from a 64% urn, not to
# wait for the sky to clear. Three attempts left a clip a 0.36^3 = 4.7% chance
# of exhausting; over 169 clips that is a near-certain render abort, and it is
# what killed the control run.


@respx.mock
async def test_a_clip_survives_five_consecutive_429s(tmp_path):
    """Five 429s then a 200 must yield audio, not a RuntimeError.

    At the measured 64% per-request success rate, a 3-attempt ladder exhausts
    on 4.7% of clips and a 6-attempt ladder on 0.22% — a 20x reduction in the
    thing that aborts a render. This is the discriminating case: it passes with
    MAX_RETRIES >= 6 and fails with 3.
    """
    route = respx.post(SYNTH_URL).mock(
        side_effect=[
            httpx.Response(429),
            httpx.Response(429),
            httpx.Response(429),
            httpx.Response(429),
            httpx.Response(429),
            httpx.Response(200, content=b"ok"),
        ]
    )

    await _svc().synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    assert route.call_count == 6
    assert (tmp_path / "o.mp3").read_bytes() == b"ok"


@respx.mock
async def test_the_429_ladder_spans_tens_of_seconds_not_six(tmp_path):
    """The backoffs must total ~a minute of patience at the production base delay.

    The old ladder was 2 s + 4 s = 6 s, sized when 429s were believed to be
    self-inflicted bursts. They are exogenous (`server: istio-envoy`,
    "Downstream Service Throttled") and the observed windows run tens of
    seconds, so 6 s cannot outlast one.
    """
    respx.post(SYNTH_URL).mock(return_value=httpx.Response(429))
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    # min_delay 0 so the pacing sleeps do not pollute the ladder measurement.
    svc = _svc(min_delay=0, retry_base_delay=0.5, sleep=fake_sleep)
    with pytest.raises(RuntimeError):
        await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    backoffs = [s for s in sleeps if s > 0]
    assert sum(backoffs) >= 60, f"the ladder offers only {sum(backoffs):.0f}s of patience; got {backoffs}"


@respx.mock
async def test_429_backoffs_are_jittered_so_waking_is_not_a_stampede(tmp_path):
    """Two clips backing off together must not wake in the same instant.

    `_synthesize_with_retry` sleeps OUTSIDE the semaphore, so any number of
    clips can sit in backoff at once — and with a purely deterministic ladder
    they all wake and rush the single slot together
    (findings-tts-pacing-2026-08-21.md, defect 2). Jitter may only LENGTHEN a
    wait: shortening it below the ladder would undo the patience above.
    """
    respx.post(SYNTH_URL).mock(return_value=httpx.Response(429))
    sleeps: list[float] = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    for _ in range(6):
        svc = _svc(min_delay=0, retry_base_delay=0.5, sleep=fake_sleep)
        with pytest.raises(RuntimeError):
            await svc.synthesize("hei", "nb-NO-FinnNeural", tmp_path / "o.mp3")

    # Five backoffs per clip, with the min_delay=0 pacing sleeps filtered out.
    backoffs = [s for s in sleeps if s > 0]
    assert len(backoffs) == 30, f"expected 6 clips x 5 backoffs, got {len(backoffs)}: {backoffs}"
    first_rung = backoffs[::5]
    assert len(set(first_rung)) > 1, f"every clip's first backoff was identical: {first_rung}"
    # The ladder is the FLOOR; jitter adds, never subtracts.
    assert all(s >= 2.0 for s in first_rung), f"jitter shortened a wait below the ladder: {first_rung}"


# ---------------------------------------------------------------------------
# STAGE 1: the billable-character function (brief-6zzu1, azure char ledger)
# ---------------------------------------------------------------------------
#
# FACT A (Azure "Billable characters", learn.microsoft.com): billing counts every
# character in each successfully processed request — text, punctuation, spaces,
# ALL markup — EXCEPT `<speak>` and `<voice>` tags. What remains is exactly the
# string `_build_ssml` composes as its local `inner`. The oracle below is a
# literal table of len(inner) measured 2026-09-13 against the real _build_ssml;
# a row that disagrees with the code is a FINDING, not a reason to edit the table.


@pytest.mark.parametrize(
    ("text", "voice_id", "rate", "phonemes", "speak_locale", "billable"),
    [
        pytest.param("Hei", "nb-NO-FinnNeural", "+0%", None, None, 33, id="plain-text-3c"),
        pytest.param("Hei", "nb-NO-FinnNeural", "-20%", None, None, 34, id="rate-inside-billable-region"),
        pytest.param("Kavno pivo je na meniju.", "nb-NO-FinnNeural", "+0%", None, None, 54, id="sentence-24c"),
        pytest.param("fish & chips", "nb-NO-FinnNeural", "+0%", None, None, 46, id="escaped-ampersand-12c"),
        pytest.param("Hei", "en-AU-WilliamMultilingualNeural", "+0%", None, "nb-NO", 63, id="lang-wrapper-emitted"),
        pytest.param("Hei", "nb-NO-FinnNeural", "+0%", None, "nb-NO", 33, id="native-voice-no-wrapper"),
        pytest.param("Hei du", "nb-NO-FinnNeural", "+0%", {"hei": "hɑi"}, None, 79, id="phoneme-markup"),
    ],
)
def test_billable_body_oracle(text, voice_id, rate, phonemes, speak_locale, billable):
    """len(_billable_body(...)) matches the measured oracle, not len(text).

    The billable unit is NOT len(text): markup counts, `<speak>`/`<voice>` do
    not, so the billable string is exactly the SSML inner body. Each row is one
    real property: the rate lives inside the billable region (rows 1 vs 2), the
    count is of the ESCAPED form (row 4: `&` becomes `&amp;`), the `<lang>`
    wrapper bills 30 characters only when emitted (rows 5 vs 6, decided by
    `_lang_locale`), and `<phoneme>` markup bills (row 7, `hɑi` = 3 code points).
    """
    body = AzureTTSService._billable_body(text, voice_id, rate, phonemes, speak_locale)

    assert len(body) == billable


def test_billable_body_is_byte_identical_to_the_voice_inner():
    """`_billable_body` is the extracted `inner` — the refactor moved no character.

    _build_ssml must keep producing byte-identical output: the clip cache and
    ~400 MB of rendered audio are keyed on the SSML. The existing pinned tests
    (test_ssml_plain_text_is_byte_identical etc.) pin the composed form; this
    pins THAT the new function is the piece `_build_ssml` wraps.
    """
    ssml = AzureTTSService._build_ssml("hagen", _VOICE, "+0%")
    body = AzureTTSService._billable_body("hagen", _VOICE, "+0%")

    assert ssml == (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="nb-NO">'
        f'<voice name="nb-NO-FinnNeural">{body}</voice></speak>'
    )


# ---------------------------------------------------------------------------
# Enunciated lines: the pauses are written into the SSML (tunatale-tyfk)
# ---------------------------------------------------------------------------
#
# The oracles are the requests the user LISTENED to on 2026-10-06 and chose
# (scripts/local/ipa_ab, comparison page), copied verbatim. They were sent by a
# scratch script that swapped a sentinel for the element after escaping, because
# the adapter had no way to say a pause; these tests are what make the product
# path send the same bytes. A row that disagrees with the code is a FINDING.

_TL_LINE = "Magandang gabi po. Nakikiramay po ako."
_TL_WORDS = (("Magandang",), ("gabi",), ("po.",), ("Nakiki", "ramay"), ("po",), ("ako.",))
_TL_HEARD = (
    '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="fil-PH">'
    '<voice name="fil-PH-AngeloNeural"><prosody rate="+0%">'
    'Magandang<break time="450ms"/> gabi<break time="450ms"/> po.<break time="450ms"/> '
    'Nakiki<break time="150ms"/>ramay<break time="450ms"/> po<break time="450ms"/> ako.'
    "</prosody></voice></speak>"
)
_NO_LINE = "mappen ble jo overført til en annen avdeling for mange år siden."
_NO_WORDS = (
    ("mappen",),
    ("ble",),
    ("jo",),
    ("over", "ført"),
    ("til",),
    ("en",),
    ("annen",),
    ("avdeling",),
    ("for",),
    ("mange",),
    ("år",),
    ("siden.",),
)
_NO_HEARD = (
    '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="nb-NO">'
    '<voice name="nb-NO-IselinNeural"><prosody rate="+0%">'
    'mappen<break time="450ms"/> ble<break time="450ms"/> jo<break time="450ms"/> '
    'over<break time="150ms"/>ført<break time="450ms"/> til<break time="450ms"/> en<break time="450ms"/> '
    'annen<break time="450ms"/> avdeling<break time="450ms"/> for<break time="450ms"/> '
    'mange<break time="450ms"/> år<break time="450ms"/> siden.'
    "</prosody></voice></speak>"
)
_EMMA_LINE = "Mark, may masamang balita ako."
_EMMA_WORDS = (("Mark,",), ("may",), ("masamang",), ("balita",), ("ako.",))
_EMMA_HEARD = (
    '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="en-US">'
    '<voice name="en-US-EmmaMultilingualNeural"><lang xml:lang="fil-PH"><prosody rate="+0%">'
    'Mark,<break time="450ms"/> may<break time="450ms"/> masamang<break time="450ms"/> '
    'balita<break time="450ms"/> ako.'
    "</prosody></lang></voice></speak>"
)


@pytest.mark.parametrize(
    ("text", "voice_id", "locale", "words", "heard"),
    [
        pytest.param(_TL_LINE, "fil-PH-AngeloNeural", "fil-PH", _TL_WORDS, _TL_HEARD, id="tagalog-long-word"),
        pytest.param(_NO_LINE, "nb-NO-IselinNeural", "nb-NO", _NO_WORDS, _NO_HEARD, id="norwegian-compound"),
        pytest.param(_EMMA_LINE, "en-US-EmmaMultilingualNeural", "fil-PH", _EMMA_WORDS, _EMMA_HEARD, id="wrapped"),
    ],
)
def test_an_enunciated_line_is_the_request_the_user_chose(text, voice_id, locale, words, heard):
    """One request per line: a pause after every word, a shorter one in a split word."""
    assert AzureTTSService._build_ssml(text, voice_id, "+0%", None, locale, words) == heard


def test_the_text_of_an_enunciated_line_is_still_escaped():
    """Markup enters through the argument's STRUCTURE, never through its text."""
    body = AzureTTSService._billable_body("a<b c&d", _VOICE, "+0%", enunciation=(("a<b",), ("c&d",)))

    assert body == '<prosody rate="+0%">a&lt;b<break time="450ms"/> c&amp;d</prosody>'


def test_an_enunciated_line_bills_its_breaks():
    """Markup is billable, and here it is most of the request: each word gap
    costs 22 characters where the old " ... " cost 5. The estimate has to be
    made from this string or it understates an Enunciated section by half."""
    plain = AzureTTSService._billable_body(_TL_LINE, "fil-PH-AngeloNeural", "+0%")
    enunciated = AzureTTSService._billable_body(_TL_LINE, "fil-PH-AngeloNeural", "+0%", enunciation=_TL_WORDS)

    assert len(plain) == 68
    # The space after each word stays, so a break is 21 characters ADDED: five
    # word gaps, and one more inside the split word.
    assert len(enunciated) == 68 + 5 * 21 + 21


def test_phoneme_markup_composes_with_the_breaks():
    """The all-IPA shape that was also heard (and judged identical to plain).
    Nothing asks for it today; the two arguments must still not fight."""
    body = AzureTTSService._billable_body(
        "Jeg må", _VOICE, "+0%", {"jeg": "ˈjæ͡ɪ", "må": "ˈmoː"}, enunciation=(("Jeg",), ("må",))
    )

    assert body == (
        '<prosody rate="+0%"><phoneme alphabet="ipa" ph="ˈjæ͡ɪ">Jeg</phoneme><break time="450ms"/> '
        '<phoneme alphabet="ipa" ph="ˈmoː">må</phoneme></prosody>'
    )


@pytest.mark.parametrize("enunciation", [None, ()], ids=["none", "empty"])
@pytest.mark.parametrize("text,rate,digest", _ORACLE_DIGESTS)
def test_cache_digests_unchanged_without_an_enunciation(tmp_path, enunciation, text, rate, digest):
    """The new argument must not orphan a clip that never used it."""
    path = _svc(cache_dir=tmp_path)._cache_path(text, _VOICE, rate, None, None, enunciation)

    assert path.name == f"{digest}.mp3"
    assert AzureTTSService._build_ssml("hagen", _VOICE, "+0%", enunciation=enunciation) == _PLAIN_SSML


def test_an_enunciated_line_never_shares_a_clip_with_the_natural_one(tmp_path):
    """Same text, same voice, same rate — the natural-speed section's line. A
    shared key would play the natural clip in the Enunciated section, silently,
    for as long as the cache held."""
    svc = _svc(cache_dir=tmp_path)
    natural = svc._cache_path(_TL_LINE, "fil-PH-AngeloNeural", "+0%")
    enunciated = svc._cache_path(_TL_LINE, "fil-PH-AngeloNeural", "+0%", None, None, _TL_WORDS)
    whole_word = svc._cache_path(
        _TL_LINE, "fil-PH-AngeloNeural", "+0%", None, None, tuple(("".join(w),) for w in _TL_WORDS)
    )

    assert len({natural.name, enunciated.name, whole_word.name}) == 3


@respx.mock
async def test_synthesize_sends_the_breaks_to_the_wire_and_caches_the_clip(tmp_path):
    """From the keyword argument to the posted SSML, then a hit on the same line."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(200, content=b"a"))
    svc = _svc(cache_dir=tmp_path / "cache")

    for name in ("one.mp3", "two.mp3"):
        await svc.synthesize(
            _TL_LINE, "fil-PH-AngeloNeural", tmp_path / name, speak_locale="fil-PH", enunciation=_TL_WORDS
        )
    await svc.synthesize(_TL_LINE, "fil-PH-AngeloNeural", tmp_path / "natural.mp3", speak_locale="fil-PH")

    assert route.call_count == 2
    assert route.calls[0].request.content.decode() == _TL_HEARD
    assert "<break" not in route.calls[1].request.content.decode()
    assert (tmp_path / "two.mp3").read_bytes() == b"a"


@respx.mock
async def test_a_whole_line_is_marked_up_token_by_token_as_any_text_is(tmp_path):
    """``line`` is for a voice that is TOLD how a line sounds. This one marks up
    tokens, which is what *phonemes* already means here, so the flag changes
    neither the body nor the clip: the second call is a hit on the first's."""
    route = respx.post(SYNTH_URL).mock(return_value=httpx.Response(200, content=b"a"))
    svc = _svc(cache_dir=tmp_path / "cache")
    reading = {"jeg": "ˈjæ͡ɪ", "må": "ˈmoː"}

    await svc.synthesize("Jeg må", _VOICE, tmp_path / "one.mp3", phonemes=reading)
    await svc.synthesize("Jeg må", _VOICE, tmp_path / "two.mp3", phonemes=reading, line=True)

    assert route.call_count == 1
    assert (tmp_path / "two.mp3").read_bytes() == b"a"


@respx.mock
async def test_the_ledger_records_the_breaks_it_was_billed_for(tmp_path):
    """The monthly allowance is counted from the body that was SENT."""
    from app.audio.char_ledger import AzureCharacterLedger

    respx.post(SYNTH_URL).mock(return_value=httpx.Response(200, content=b"a"))
    ledger = AzureCharacterLedger(tmp_path / "usage.log")
    svc = _svc(ledger=ledger, chars_per_month_limit=500_000, now=lambda: 1_700_000_000.0)

    await svc.synthesize(_TL_LINE, "fil-PH-AngeloNeural", tmp_path / "o.mp3", enunciation=_TL_WORDS)

    assert ledger.budget(chars_limit=500_000, now=1_700_000_000.0).chars_used == 68 + 6 * 21
