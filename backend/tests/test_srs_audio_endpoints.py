"""The Review card's 'Sounds wrong?' flow (tunatale-n4hj).

Owner decisions, 2026-12-04: the learner labels the take (wrong letters, what
happened, what they heard), a new take is drawn (the app's voice through the
take checks, or another Forvo speaker for a recording), and the learner hears
old against new and keeps one. Keeping the new take swaps the card's word audio
and flags the note's audio field, so the ordinary sync carries it to Anki; an
unkept take never reaches the card.

The draw is the network boundary (Gemini + the take checks, Forvo): it is
injected through the ``get_take_source`` dependency.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.srs_audio import get_take_source
from app.cards.media.forvo import ForvoOutcome, ForvoResult
from app.main import app
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase

OLD = b"old take bytes"


class FakeTakes:
    """Hands out takes in order; records what was asked."""

    def __init__(self, voice=(b"voice take 1", b"voice take 2"), speakers=None, forvo_outcome=None):
        self.voice = list(voice)
        self.speakers = speakers if speakers is not None else {1: b"speaker two"}
        self.forvo_outcome = forvo_outcome
        self.calls: list[tuple] = []

    async def app_voice(self, word: str, language_code: str) -> bytes | None:
        self.calls.append(("voice", word, language_code))
        return self.voice.pop(0) if self.voice else None

    async def forvo_speaker(self, word: str, language_code: str, index: int) -> ForvoResult:
        self.calls.append(("forvo", word, language_code, index))
        if self.forvo_outcome is not None:
            return ForvoResult(self.forvo_outcome, detail="HTTP 403 with an anti-bot challenge page")
        audio = self.speakers.get(index)
        if audio is None:
            return ForvoResult(ForvoOutcome.NO_PRONUNCIATION, detail=f"no speaker {index + 1}")
        return ForvoResult(ForvoOutcome.FOUND, audio=audio)


@pytest.fixture
def media_dir(tmp_path, monkeypatch) -> Path:
    import app.cards.media.vocab_media as vm

    monkeypatch.setattr(vm, "_MEDIA_DIR", tmp_path)
    return tmp_path


@pytest.fixture
def db():
    with SRSDatabase(":memory:") as d:
        yield d


@pytest.fixture
def takes():
    return FakeTakes()


@pytest.fixture
def api(db, takes, media_dir):
    from app.languages import get_language

    app.state.srs_db = db
    app.state.content_store = MagicMock()
    app.state.language = get_language("no")
    app.dependency_overrides[get_take_source] = lambda: takes
    try:
        yield db
    finally:
        app.dependency_overrides.pop(get_take_source, None)
        for attr in ("srs_db", "content_store", "language"):
            if hasattr(app.state, attr):
                delattr(app.state, attr)


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _card(
    db: SRSDatabase, media_dir: Path, *, text="hus", kind="audio_tts", filename="tts_hus_aaaa.mp3", card_type=None
):
    unit = SyntacticUnit(text=text, translation="house", word_count=1, difficulty=1, source="corpus")
    if card_type:
        unit = SyntacticUnit(
            text=text, translation="house", word_count=1, difficulty=1, source="corpus", card_type=card_type
        )
    db.add_collocation(unit, language_code="no")
    with db._get_conn() as conn:
        cid = conn.execute("SELECT id FROM collocations WHERE text = ?", (text,)).fetchone()[0]
        conn.execute("UPDATE collocations SET dirty_fields = '' WHERE id = ?", (cid,))
        conn.commit()
    if kind:
        (media_dir / filename).write_bytes(OLD)
        db.add_media(cid, kind, filename, f"media/{filename}", filename, hashlib.sha256(OLD).hexdigest(), len(OLD))
    return cid


def _dirty(db: SRSDatabase, cid: int) -> str:
    with db._get_conn() as conn:
        return conn.execute("SELECT dirty_fields FROM collocations WHERE id = ?", (cid,)).fetchone()[0] or ""


async def _report(c, cid, **body):
    payload = {"letters": [], "what": [], "heard": ""} | body
    return await c.post(f"/api/srs/items/{cid}/audio-reports", json=payload)


class TestReport:
    async def test_the_labels_are_saved_against_the_take_the_card_plays(self, api, media_dir):
        cid = _card(api, media_dir)
        async with _client() as c:
            resp = await _report(c, cid, letters=[1], what=["stress", "sound"], heard="hús")
        assert resp.status_code == 201
        report = api.get_audio_report(resp.json()["id"])
        assert (report.word, report.reported_filename) == ("hus", "tts_hus_aaaa.mp3")
        assert (report.letters, report.what, report.heard) == ([1], ["stress", "sound"], "hús")

    async def test_a_report_changes_nothing_on_the_card(self, api, media_dir):
        cid = _card(api, media_dir)
        async with _client() as c:
            await _report(c, cid, what=["twice"])
        assert api.get_audio_filename(cid) == "tts_hus_aaaa.mp3"
        assert _dirty(api, cid) == ""

    async def test_a_letter_outside_the_word_is_refused(self, api, media_dir):
        cid = _card(api, media_dir)
        async with _client() as c:
            assert (await _report(c, cid, letters=[3])).status_code == 422
            assert (await _report(c, cid, letters=[-1])).status_code == 422

    async def test_an_unknown_label_is_refused(self, api, media_dir):
        cid = _card(api, media_dir)
        async with _client() as c:
            assert (await _report(c, cid, what=["loud"])).status_code == 422

    async def test_a_missing_card_is_404(self, api):
        async with _client() as c:
            assert (await _report(c, 999)).status_code == 404

    async def test_a_cloze_card_is_409(self, api, media_dir):
        cid = _card(api, media_dir, kind=None, card_type="cloze")
        async with _client() as c:
            assert (await _report(c, cid)).status_code == 409

    async def test_still_wrong_again_reports_the_rejected_candidate(self, api, media_dir):
        """'Still wrong, again' labels the NEW take, which the learner just heard wrong."""
        cid = _card(api, media_dir)
        async with _client() as c:
            first = (await _report(c, cid, what=["stress"])).json()["id"]
            cand = (await c.post(f"/api/srs/audio-reports/{first}/draw", json={"source": "tts"})).json()
            assert (
                await c.post(f"/api/srs/audio-reports/{first}/verdict", json={"verdict": "again"})
            ).status_code == 200
            second = (await _report(c, cid, what=["sound"], previous_report_id=first)).json()["id"]
        assert api.get_audio_report(first).verdict == "again"
        assert api.get_audio_report(second).reported_filename == cand["candidate_url"].rsplit("/", 1)[1]
        assert api.get_audio_filename(cid) == "tts_hus_aaaa.mp3"

    async def test_a_previous_report_of_another_card_is_refused(self, api, media_dir):
        cid, other = _card(api, media_dir), _card(api, media_dir, text="bil", filename="tts_bil_bbbb.mp3")
        async with _client() as c:
            first = (await _report(c, other)).json()["id"]
            assert (await _report(c, cid, previous_report_id=first)).status_code == 409


class TestDraw:
    async def test_the_app_voice_draws_a_candidate_that_is_not_on_the_card(self, api, media_dir, takes):
        cid = _card(api, media_dir)
        async with _client() as c:
            rid = (await _report(c, cid)).json()["id"]
            resp = await c.post(f"/api/srs/audio-reports/{rid}/draw", json={"source": "tts"})
        assert resp.status_code == 200
        body = resp.json()
        name = body["candidate_url"].removeprefix("/api/srs/media/")
        assert body["candidate_source"] == "tts"
        assert name.startswith("tts_hus_") and (media_dir / name).read_bytes() == b"voice take 1"
        assert takes.calls == [("voice", "hus", "no")]
        assert api.get_audio_filename(cid) == "tts_hus_aaaa.mp3"  # not on the card until kept
        assert _dirty(api, cid) == ""

    async def test_another_speaker_is_the_next_one_not_yet_heard(self, api, media_dir, takes):
        cid = _card(api, media_dir, kind="audio_forvo", filename="no_hus.mp3")
        takes.speakers = {1: b"speaker two", 2: b"speaker three"}
        async with _client() as c:
            for want in (1, 2):
                rid = (await _report(c, cid)).json()["id"]
                body = (await c.post(f"/api/srs/audio-reports/{rid}/draw", json={"source": "forvo"})).json()
                assert body["candidate_source"] == "forvo"
                assert takes.calls[-1] == ("forvo", "hus", "no", want)
                assert api.get_audio_report(rid).candidate_forvo_index == want
        name = body["candidate_url"].removeprefix("/api/srs/media/")
        assert name.startswith("no_hus_") and (media_dir / name).read_bytes() == b"speaker three"

    async def test_no_other_speaker_is_409_and_keeps_the_report(self, api, media_dir, takes):
        cid = _card(api, media_dir, kind="audio_forvo", filename="no_hus.mp3")
        takes.speakers = {}
        async with _client() as c:
            rid = (await _report(c, cid, what=["wrong_word"])).json()["id"]
            resp = await c.post(f"/api/srs/audio-reports/{rid}/draw", json={"source": "forvo"})
            assert resp.status_code == 409
            assert resp.json()["detail"] == "no_other_speaker"
            # The learner then asks for the app's voice on the same report.
            resp = await c.post(f"/api/srs/audio-reports/{rid}/draw", json={"source": "tts"})
        assert resp.status_code == 200
        assert api.get_audio_report(rid).what == ["wrong_word"]

    async def test_a_forvo_failure_is_502_not_no_other_speaker(self, api, media_dir, takes):
        cid = _card(api, media_dir, kind="audio_forvo", filename="no_hus.mp3")
        takes.forvo_outcome = ForvoOutcome.BLOCKED
        async with _client() as c:
            rid = (await _report(c, cid)).json()["id"]
            resp = await c.post(f"/api/srs/audio-reports/{rid}/draw", json={"source": "forvo"})
        assert resp.status_code == 502
        assert "anti-bot" in resp.json()["detail"]

    async def test_a_voice_that_returns_nothing_is_502(self, api, media_dir, takes):
        cid = _card(api, media_dir)
        takes.voice = []
        async with _client() as c:
            rid = (await _report(c, cid)).json()["id"]
            resp = await c.post(f"/api/srs/audio-reports/{rid}/draw", json={"source": "tts"})
        assert resp.status_code == 502

    async def test_a_missing_report_is_404(self, api):
        async with _client() as c:
            assert (await c.post("/api/srs/audio-reports/77/draw", json={"source": "tts"})).status_code == 404

    async def test_a_decided_report_draws_no_more(self, api, media_dir):
        cid = _card(api, media_dir)
        async with _client() as c:
            rid = (await _report(c, cid)).json()["id"]
            await c.post(f"/api/srs/audio-reports/{rid}/draw", json={"source": "tts"})
            await c.post(f"/api/srs/audio-reports/{rid}/verdict", json={"verdict": "keep_old"})
            assert (await c.post(f"/api/srs/audio-reports/{rid}/draw", json={"source": "tts"})).status_code == 409


class TestVerdict:
    async def test_keep_new_puts_the_candidate_on_the_card_and_flags_the_push(self, api, media_dir):
        cid = _card(api, media_dir, kind="audio_forvo", filename="no_hus.mp3")
        async with _client() as c:
            rid = (await _report(c, cid)).json()["id"]
            cand = (await c.post(f"/api/srs/audio-reports/{rid}/draw", json={"source": "tts"})).json()
            resp = await c.post(f"/api/srs/audio-reports/{rid}/verdict", json={"verdict": "keep_new"})
        assert resp.status_code == 200
        assert resp.json() == {"audio_url": cand["candidate_url"], "audio_source": "tts"}
        name = cand["candidate_url"].removeprefix("/api/srs/media/")
        # The Forvo row is gone, not merely outranked: get_audio_filename prefers Forvo.
        assert (api.get_audio_filename(cid), api.get_audio_source(cid)) == (name, "tts")
        assert "audio" in _dirty(api, cid).split(",")
        assert (media_dir / "no_hus.mp3").read_bytes() == OLD  # set aside, never deleted
        assert api.get_audio_report(rid).verdict == "keep_new"

    async def test_keep_old_changes_nothing_on_the_card(self, api, media_dir):
        cid = _card(api, media_dir)
        async with _client() as c:
            rid = (await _report(c, cid)).json()["id"]
            await c.post(f"/api/srs/audio-reports/{rid}/draw", json={"source": "tts"})
            resp = await c.post(f"/api/srs/audio-reports/{rid}/verdict", json={"verdict": "keep_old"})
        assert resp.json() == {"audio_url": "/api/srs/media/tts_hus_aaaa.mp3", "audio_source": "tts"}
        assert _dirty(api, cid) == ""
        assert api.get_audio_report(rid).verdict == "keep_old"

    async def test_keep_new_without_a_candidate_is_409(self, api, media_dir):
        cid = _card(api, media_dir)
        async with _client() as c:
            rid = (await _report(c, cid)).json()["id"]
            assert (
                await c.post(f"/api/srs/audio-reports/{rid}/verdict", json={"verdict": "keep_new"})
            ).status_code == 409

    async def test_a_second_verdict_is_409(self, api, media_dir):
        cid = _card(api, media_dir)
        async with _client() as c:
            rid = (await _report(c, cid)).json()["id"]
            await c.post(f"/api/srs/audio-reports/{rid}/draw", json={"source": "tts"})
            await c.post(f"/api/srs/audio-reports/{rid}/verdict", json={"verdict": "keep_new"})
            resp = await c.post(f"/api/srs/audio-reports/{rid}/verdict", json={"verdict": "keep_old"})
        assert resp.status_code == 409
        assert api.get_audio_report(rid).verdict == "keep_new"

    async def test_a_missing_report_is_404(self, api):
        async with _client() as c:
            assert (await c.post("/api/srs/audio-reports/77/verdict", json={"verdict": "keep_old"})).status_code == 404


class TestReviewQueueNamesTheSource:
    async def test_the_queue_item_says_whether_the_clip_is_a_recording(self, api, media_dir):
        cid = _card(api, media_dir, kind="audio_forvo", filename="no_hus.mp3")
        from app.api.srs import _queue_item_to_dict
        from app.models.srs_item import Direction

        _id, item, lang = api.get_collocation_by_id(cid)
        assert _queue_item_to_dict(cid, item, lang, Direction.PRODUCTION, api)["audio_source"] == "forvo"


class TestCardTakeSource:
    """The real source: what it asks the card pipeline and Forvo for."""

    async def test_the_app_voice_is_the_pipelines_tts_half_only(self):
        from app.api.srs_audio import CardTakeSource
        from app.cards.media.pipeline import MediaResult

        asked: list = []

        async def fetch(word, english, **kw):
            asked.append((word, english, kw))
            return MediaResult(audio_bytes=b"normalized take", audio_source="tts")

        assert await CardTakeSource(fetch=fetch).app_voice("hus", "no") == b"normalized take"
        word, _english, kw = asked[0]
        assert word == "hus"
        assert (kw["forvo_enabled"], kw["audio"], kw["want_image"], kw["language_code"]) == (False, "full", False, "no")

    async def test_a_found_speaker_is_normalized(self):
        from app.api.srs_audio import CardTakeSource

        def forvo(word, *, language_code, index):
            assert (word, language_code, index) == ("hus", "no", 2)
            return ForvoResult(ForvoOutcome.FOUND, audio=b"raw")

        result = await CardTakeSource(forvo=forvo, normalize=lambda b: b + b" loud").forvo_speaker("hus", "no", 2)
        assert (result.outcome, result.audio) == (ForvoOutcome.FOUND, b"raw loud")

    async def test_no_speaker_is_passed_through_unnormalized(self):
        from app.api.srs_audio import CardTakeSource

        def forvo(word, *, language_code, index):
            return ForvoResult(ForvoOutcome.NO_PRONUNCIATION, detail="no speaker 3")

        def normalize(b):
            raise AssertionError("nothing to normalize")

        result = await CardTakeSource(forvo=forvo, normalize=normalize).forvo_speaker("hus", "no", 2)
        assert result.outcome is ForvoOutcome.NO_PRONUNCIATION

    def test_the_dependency_builds_the_real_source(self):
        from app.api.srs_audio import CardTakeSource

        assert isinstance(get_take_source(), CardTakeSource)
