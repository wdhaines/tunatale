"""Tests for S3.8: Forvo audio fetcher."""

from __future__ import annotations

import base64

import httpx

from app.cards.media.forvo import ForvoOutcome, _extract_mp3_url, fetch_forvo_pronunciation


def _make_forvo_html(b64_path: str, *, use_single_quotes: bool = False) -> str:
    quote = "'" if use_single_quotes else '"'
    return f"""
<html>
<div id={quote}language-container-sl{quote}>
  <article>
    <span onclick="Play(1,'{b64_path}',null,false,null,null,null)">Play</span>
  </article>
</div>
</html>
"""


def _b64(path: str) -> str:
    return base64.b64encode(path.encode()).decode()


# ── _extract_mp3_url ───────────────────────────────────────────────────────────


class TestExtractMp3Url:
    def test_returns_url_with_double_quote_container(self):
        b64 = _b64("audios/mp3/abc123.mp3")
        html = _make_forvo_html(b64, use_single_quotes=False)
        url = _extract_mp3_url(html)
        assert url == "https://audio00.forvo.com/mp3/audios/mp3/abc123.mp3"

    def test_returns_url_with_single_quote_container(self):
        b64 = _b64("audios/mp3/xyz.mp3")
        html = _make_forvo_html(b64, use_single_quotes=True)
        url = _extract_mp3_url(html)
        assert url == "https://audio00.forvo.com/mp3/audios/mp3/xyz.mp3"

    def test_returns_none_when_no_slovenian_section(self):
        html = "<html><div>no slovenian here</div></html>"
        assert _extract_mp3_url(html) is None

    def test_returns_none_when_no_article_in_chunk(self):
        html = '<div id="language-container-sl"><span>no article tag</span></div>'
        assert _extract_mp3_url(html) is None

    def test_returns_none_when_no_play_call(self):
        html = '<div id="language-container-sl"><article><p>no play call</p></article></div>'
        assert _extract_mp3_url(html) is None

    def test_returns_none_when_base64_decodes_to_invalid_utf8(self):
        # b"\xff\xfe" encodes to "//4=" in base64 (valid base64 chars, invalid UTF-8)
        invalid_utf8_b64 = "//4="
        html = f'<div id="language-container-sl"><article><span onclick="Play(1,\'{invalid_utf8_b64}\')"></span></article></div>'
        assert _extract_mp3_url(html) is None

    def test_make_client_returns_httpx_client(self):
        from app.cards.media.forvo import _make_client

        client = _make_client()
        assert isinstance(client, httpx.Client)
        client.close()

    def test_matches_requested_language_container(self):
        # Backlog #28: a Norwegian card must scrape the "no" section, not "sl".
        b64 = _b64("audios/mp3/norsk.mp3")
        html = f'<div id="language-container-no"><article><span onclick="Play(1,\'{b64}\')"></span></article></div>'
        assert _extract_mp3_url(html, language_code="no") == "https://audio00.forvo.com/mp3/audios/mp3/norsk.mp3"

    def test_returns_none_when_only_other_language_container_present(self):
        # A "no"-only page must NOT hand back a URL when Slovene is requested —
        # this is the bug where a dual-language word ("hotel") got the wrong voice.
        b64 = _b64("audios/mp3/norsk.mp3")
        html = f'<div id="language-container-no"><article><span onclick="Play(1,\'{b64}\')"></span></article></div>'
        assert _extract_mp3_url(html, language_code="sl") is None


# ── fetch_forvo_pronunciation ──────────────────────────────────────────────────

# The scraper used to answer every one of these cases with a bare ``None``, so a
# Cloudflare block, a Forvo markup change and "nobody recorded this word" were
# indistinguishable at the call site — which is how Forvo could stop working
# without anything surfacing it. Each test below pins one outcome to one cause.

_CLOUDFLARE_BODY = (
    '<!DOCTYPE html><html lang="en-US"><head><title>Just a moment...</title>'
    '</head><body><div class="cf-browser-verification"></div></body></html>'
)


class _SequenceTransport(httpx.BaseTransport):
    """Returns a fixed sequence of responses."""

    def __init__(self, responses: list[httpx.Response]) -> None:
        self._responses = list(responses)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self._responses.pop(0)


class TestFetchForvoPronunciation:
    def _client(self, responses: list[httpx.Response]) -> httpx.Client:
        return httpx.Client(transport=_SequenceTransport(responses))

    def test_found_returns_audio_and_found_outcome(self):
        b64 = _b64("audios/mp3/test.mp3")
        mp3_bytes = b"\xff\xfb\x90\x00fake_mp3"
        client = self._client(
            [
                httpx.Response(200, text=_make_forvo_html(b64)),
                httpx.Response(200, content=mp3_bytes),
            ]
        )
        result = fetch_forvo_pronunciation("voda", language_code="sl", http_client=client)
        assert result.outcome is ForvoOutcome.FOUND
        assert result.audio == mp3_bytes
        assert result.is_failure is False

    def test_no_container_for_our_language_is_no_pronunciation_not_failure(self):
        """Other languages have a section, ours doesn't — Forvo answered, the answer is 'none'."""
        html_body = '<html><div id="language-container-no"><article>x</article></div></html>'
        client = self._client([httpx.Response(200, text=html_body)])
        result = fetch_forvo_pronunciation("voda", language_code="sl", http_client=client)
        assert result.outcome is ForvoOutcome.NO_PRONUNCIATION
        assert result.is_failure is False
        assert result.audio is None

    def test_container_without_play_call_is_no_pronunciation(self):
        html_body = '<html><div id="language-container-sl"><article><p>no play</p></article></div></html>'
        client = self._client([httpx.Response(200, text=html_body)])
        result = fetch_forvo_pronunciation("voda", language_code="sl", http_client=client)
        assert result.outcome is ForvoOutcome.NO_PRONUNCIATION
        assert result.is_failure is False

    def test_no_language_containers_at_all_is_markup_changed(self):
        """A 200 with no language-container anywhere means the scraper can no longer parse Forvo.

        Distinct from NO_PRONUNCIATION on purpose: 'nobody recorded this word' is
        normal and must stay quiet, while 'we can no longer read the page' is a
        standing defect that needs to be loud.
        """
        client = self._client([httpx.Response(200, text="<html><body>totally new markup</body></html>")])
        result = fetch_forvo_pronunciation("voda", language_code="sl", http_client=client)
        assert result.outcome is ForvoOutcome.MARKUP_CHANGED
        assert result.is_failure is True

    def test_cloudflare_challenge_is_blocked(self):
        """The 2026-08-15 signature: HTTP 403 plus a 'Just a moment...' interstitial."""
        client = self._client([httpx.Response(403, text=_CLOUDFLARE_BODY)])
        result = fetch_forvo_pronunciation("voda", language_code="sl", http_client=client)
        assert result.outcome is ForvoOutcome.BLOCKED
        assert result.is_failure is True
        assert "403" in result.detail

    def test_plain_http_error_is_request_failed_not_blocked(self):
        """A 404 is not a block — conflating them would make the block signal useless."""
        client = self._client([httpx.Response(404)])
        result = fetch_forvo_pronunciation("voda", language_code="sl", http_client=client)
        assert result.outcome is ForvoOutcome.REQUEST_FAILED
        assert result.is_failure is True

    def test_404_with_word_route_marker_is_no_pronunciation(self):
        """Forvo's own 'no such word' 404 page is an answer, not a failed request."""
        body = '<div id="displayer" class="displayer-word"><div class="mainpage fullpage page_error404">'
        client = self._client([httpx.Response(404, text=body)])
        result = fetch_forvo_pronunciation("vann", language_code="no", http_client=client)
        assert result.outcome is ForvoOutcome.NO_PRONUNCIATION
        assert result.detail == "Forvo has no page for this word (HTTP 404)"
        assert result.is_failure is False
        assert result.audio is None

    def test_404_without_word_route_marker_is_request_failed(self):
        """A 404 lacking the marker may be a changed URL scheme — stay loud."""
        body = '<div id="displayer"><div class="mainpage fullpage page_error404">'
        client = self._client([httpx.Response(404, text=body)])
        result = fetch_forvo_pronunciation("vann", language_code="no", http_client=client)
        assert result.outcome is ForvoOutcome.REQUEST_FAILED
        assert result.is_failure is True

    def test_500_with_word_route_marker_is_request_failed(self):
        """Only a 404 is the 'no such word' answer; the marker alone proves nothing."""
        body = '<div id="displayer" class="displayer-word"><div class="mainpage fullpage page_error404">'
        client = self._client([httpx.Response(500, text=body)])
        result = fetch_forvo_pronunciation("vann", language_code="no", http_client=client)
        assert result.outcome is ForvoOutcome.REQUEST_FAILED
        assert result.is_failure is True

    def test_challenge_with_word_route_marker_is_blocked(self):
        """The anti-bot check runs first, even if the body carries the 404 marker."""
        body = _CLOUDFLARE_BODY + '<div id="displayer" class="displayer-word">'
        client = self._client([httpx.Response(403, text=body)])
        result = fetch_forvo_pronunciation("vann", language_code="no", http_client=client)
        assert result.outcome is ForvoOutcome.BLOCKED
        assert result.is_failure is True

    def test_403_without_challenge_body_is_request_failed(self):
        """Only the challenge body earns BLOCKED; a bare 403 could be anything."""
        client = self._client([httpx.Response(403, text="<html>go away</html>")])
        result = fetch_forvo_pronunciation("voda", language_code="sl", http_client=client)
        assert result.outcome is ForvoOutcome.REQUEST_FAILED

    def test_mp3_download_failure_is_its_own_outcome(self):
        """Metadata parsed fine, the audio host failed — a different thing to chase."""
        b64 = _b64("audios/mp3/test.mp3")
        client = self._client(
            [
                httpx.Response(200, text=_make_forvo_html(b64)),
                httpx.Response(500),
            ]
        )
        result = fetch_forvo_pronunciation("voda", language_code="sl", http_client=client)
        assert result.outcome is ForvoOutcome.AUDIO_FETCH_FAILED
        assert result.is_failure is True

    def test_transport_error_is_request_failed_and_never_raises(self):
        class ExplodingTransport(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("no route to host")

        client = httpx.Client(transport=ExplodingTransport())
        result = fetch_forvo_pronunciation("voda", language_code="sl", http_client=client)
        assert result.outcome is ForvoOutcome.REQUEST_FAILED
        assert "ConnectError" in result.detail

    def test_a_redirect_to_the_words_canonical_page_is_followed(self):
        """Forvo files a word under its lowercase spelling and answers a
        capitalized one with a 301 to it.

        Measured 2026-10-06: ``/word/Lunes/`` -> 301 -> ``/word/lunes/``, which
        carries a Cebuano recording. Unfollowed, the 301 was classified
        ``request_failed``, so no capitalized card — a month, a weekday, a
        proper noun — could ever be given a human recording.
        """
        mp3_bytes = b"\xff\xfb\x90\x00mandag"
        page = f"<div id='language-container-no'><article>Play(1,'{_b64('1/2/mandag.mp3')}'</article></div>"
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            if request.url.path == "/word/Mandag/":
                return httpx.Response(301, headers={"location": "https://forvo.com/word/mandag/"})
            if request.url.path == "/word/mandag/":
                return httpx.Response(200, text=page)
            return httpx.Response(200, content=mp3_bytes)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        result = fetch_forvo_pronunciation("Mandag", language_code="no", http_client=client)

        assert seen[:2] == ["/word/Mandag/", "/word/mandag/"]
        assert result.outcome is ForvoOutcome.FOUND
        assert result.audio == mp3_bytes

    def test_url_encodes_non_ascii_word(self):
        """Words like 'živ' must be URL-encoded in the Forvo path."""
        recorded_urls: list[str] = []

        class RecordingTransport(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                recorded_urls.append(str(request.url))
                return httpx.Response(200, text="<html>no slovenian</html>")

        client = httpx.Client(transport=RecordingTransport())
        fetch_forvo_pronunciation("živ", language_code="sl", http_client=client)
        assert "%C5%BEiv" in recorded_urls[0] or "živ" in recorded_urls[0]

    def test_creates_own_client_when_none_given(self, monkeypatch):
        """Creates and closes its own client when http_client=None."""
        calls: list[str] = []

        class FakeClient:
            def get(self, url, *, timeout, follow_redirects=False):
                calls.append(url)
                raise RuntimeError("network disabled in test")

            def close(self):
                calls.append("close")

        monkeypatch.setattr("app.cards.media.forvo._make_client", lambda: FakeClient())
        result = fetch_forvo_pronunciation("voda", language_code="sl")
        assert result.outcome is ForvoOutcome.REQUEST_FAILED
        assert "RuntimeError" in result.detail, "failed for the staged reason, not a signature mismatch"
        assert calls == ["https://forvo.com/word/voda/", "close"]

    def test_defaults_language_to_configured_target(self, monkeypatch):
        monkeypatch.setattr("app.config.settings.target_language", "sl")
        b64 = _b64("audios/mp3/test.mp3")
        client = self._client(
            [
                httpx.Response(200, text=_make_forvo_html(b64)),
                httpx.Response(200, content=b"mp3"),
            ]
        )
        assert fetch_forvo_pronunciation("voda", http_client=client).outcome is ForvoOutcome.FOUND

    def test_logs_a_warning_naming_the_cause_on_failure(self, caplog):
        """The whole point: a failure must leave a readable trace, not vanish."""
        client = self._client([httpx.Response(403, text=_CLOUDFLARE_BODY)])
        with caplog.at_level("WARNING"):
            fetch_forvo_pronunciation("voda", language_code="sl", http_client=client)
        assert "voda" in caplog.text
        assert "blocked" in caplog.text.lower()

    def test_does_not_warn_when_nobody_recorded_the_word(self, caplog):
        """NO_PRONUNCIATION is a normal answer. Warning here would drown the real signal."""
        html_body = '<html><div id="language-container-no"><article>x</article></div></html>'
        client = self._client([httpx.Response(200, text=html_body)])
        with caplog.at_level("WARNING"):
            fetch_forvo_pronunciation("voda", language_code="sl", http_client=client)
        assert caplog.text == ""


# ── A second speaker (tunatale-n4hj) ──────────────────────────────────────────
#
# The shape of a real word page, measured on forvo.com/word/maayo/ 2026-12-04:
# the word's speakers are the Play() calls inside
# <ul id="pronunciations-list-<lang>">; example PHRASES that contain the word
# follow in a separate <ul class="... phrase-pronunciations-list"> inside the
# same language container, and are never a speaker of the word.


def _two_speaker_page(lang: str = "ceb") -> str:
    def entry(n: int, path: str) -> str:
        return f"<li><span onclick=\"Play({n},'{_b64(path)}','{_b64(path[:-3] + 'ogg')}',false,'x','y','h')\">x</span></li>"

    return f"""<html><div id="language-container-{lang}" class="language-container">
<article class="pronunciations" id="language-{lang}">
<header class="header-pronunciation">maayo</header>
<ul class="pronunciations-list pronunciations-list-{lang}" id="pronunciations-list-{lang}">
{entry(11, "1/a/first.mp3")}
{entry(12, "2/b/second.mp3")}
</ul></article>
<article class="pronunciations" id="word-extra-info-198">
<ul class="sentence  phrase-pronunciations-list" id="phrase-pronunciations-list-{lang}-">
{entry(13, "3/c/phrase.mp3")}
</ul></article></div>
<div id="language-container-en"><ul id="pronunciations-list-en">{entry(14, "4/d/english.mp3")}</ul></div></html>"""


class TestSecondSpeaker:
    def _fetch(self, index: int, page: str | None = None):
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            if "/word/" in str(request.url):
                return httpx.Response(200, text=page or _two_speaker_page())
            return httpx.Response(200, content=b"mp3:" + str(request.url).encode())

        client = httpx.Client(transport=httpx.MockTransport(handler))
        return fetch_forvo_pronunciation("maayo", language_code="ceb", http_client=client, index=index), seen

    def test_index_zero_is_the_first_speaker_as_before(self):
        result, seen = self._fetch(0)
        assert result.outcome is ForvoOutcome.FOUND
        assert seen[-1].endswith("/1/a/first.mp3")

    def test_index_one_is_the_second_speaker_of_the_word(self):
        result, seen = self._fetch(1)
        assert result.outcome is ForvoOutcome.FOUND
        assert seen[-1].endswith("/2/b/second.mp3")

    def test_a_phrase_recording_is_never_a_speaker(self):
        """Index 2 would be the example phrase if the whole section were read."""
        result, seen = self._fetch(2)
        assert result.outcome is ForvoOutcome.NO_PRONUNCIATION
        assert "speaker 3" in result.detail
        assert len(seen) == 1  # no mp3 fetched

    def test_another_languages_list_is_never_read(self):
        page = _two_speaker_page().replace('id="pronunciations-list-ceb"', 'id="renamed"')
        result, seen = self._fetch(1, page)
        assert result.outcome is ForvoOutcome.NO_PRONUNCIATION
        assert len(seen) == 1

    def test_an_undecodable_entry_is_skipped_not_fatal(self):
        bad = base64.b64encode(b"\xff\xfe").decode()
        page = _two_speaker_page().replace(_b64("1/a/first.mp3"), bad, 1)
        result, seen = self._fetch(1, page)
        assert result.outcome is ForvoOutcome.NO_PRONUNCIATION  # one speaker left, so no second
        assert "has 1" in result.detail

    def test_a_missing_page_is_answered_as_before(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, text='<div class="displayer-word"></div>')

        client = httpx.Client(transport=httpx.MockTransport(handler))
        result = fetch_forvo_pronunciation("maayo", language_code="ceb", http_client=client, index=1)
        assert result.outcome is ForvoOutcome.NO_PRONUNCIATION
