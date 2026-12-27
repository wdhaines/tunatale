"""The timing log: every API request's duration, and every tap with the wait that followed (tunatale-xnv9.7).

Two properties are defended. A slow screen can be read from the log alone, split into server and
the rest. And the log holds no learner text: a request is its route template, a tap is screen
route ids, and anything else a browser sends is refused.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient

from app import timing_log
from app.config import settings
from app.main import app
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase
from app.storage.store import ContentStore
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401

TAP = {
    "id": "k3x9a1b2",
    "at": 1798150000123,
    "action": "open",
    "screen": "/c/[curriculumId]",
    "to": "/c/[curriculumId]/l/[lessonId]",
    "ms": 3120,
    "requests": 4,
    "end": "done",
}


@pytest.fixture
def deck(language_no):
    db = SRSDatabase(":memory:")
    app.state.srs_db, app.state.content_store, app.state.language = db, ContentStore(":memory:"), language_no
    yield db
    db.close()


async def _call(method: str, path: str, **kw):
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as c:
        return await c.request(method, path, **kw)


def _lines() -> list[str]:
    path = settings.timing_log
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


class TestARequest:
    async def test_a_read_is_one_line_with_its_template_status_and_duration(self, deck):
        await _call("GET", "/api/srs/items", headers={"X-TT-Tap": "k3x9a1b2"})
        assert len(_lines()) == 1
        assert re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d\d:\d\d REQ k3x9a1b2 GET /api/srs/items 200 \d+ms lang=\S+ user=-",
            _lines()[0],
        ), _lines()[0]

    async def test_no_card_text_reaches_the_log(self, deck):
        """The word is in the path, the query and the body; the line has none of them."""
        unit = SyntacticUnit(text="hemmelig", translation="secret", word_count=1, difficulty=1, source="user")
        deck.add_collocation(unit, language_code="no")
        cid = deck.get_collocation_id_by_guid(deck.get_collocation("hemmelig").guid)
        await _call("GET", "/api/srs/items?search=hemmelig")
        await _call("PATCH", f"/api/srs/items/{cid}", json={"text": "hemmelig", "translation": "secret"})
        await _call("GET", "/api/no-such-route/hemmelig")
        text = "\n".join(_lines())
        assert len(_lines()) == 3
        assert "PATCH /api/srs/items/{item_id} 200" in text
        assert " GET - 404 " in text  # no template matched, so no path is written
        assert "hemmelig" not in text and "secret" not in text

    @pytest.mark.parametrize("tap", ["", "two words", "A" * 40, "x\u00e6", "{}"])
    async def test_a_tap_id_that_is_not_one_is_not_written(self, deck, tap):
        await _call("GET", "/api/srs/items", headers={"X-TT-Tap": tap.encode("latin-1")})
        assert " REQ - GET " in _lines()[0]

    @pytest.mark.parametrize("sent", ["hemmelig secret words", "x" * 3000, "NO", "a", "no\tuser=1"])
    async def test_a_language_that_is_not_a_code_is_not_written(self, monkeypatch, sent):
        """With login on, a request with no session keeps the header as it was sent (review of PR 688, F3)."""
        monkeypatch.setattr(settings, "auth_enabled", True)
        resp = await _call("GET", "/api/srs/items", headers={"X-TT-Language": sent})
        assert resp.status_code == 401
        assert _lines()[0].endswith("ms lang=- user=-")

    async def test_a_request_that_crashes_is_timed_as_a_500(self, deck, monkeypatch):
        app.state.srs_db = object()
        resp = await _call("GET", "/api/srs/items")
        assert resp.status_code == 500
        assert " /api/srs/items 500 " in _lines()[0]

    async def test_the_health_poll_and_the_taps_own_send_are_not_timed(self, deck):
        await _call("GET", "/api/health")
        await _call("POST", "/api/tap-log", json={"taps": []})
        assert _lines() == []

    async def test_a_log_that_cannot_be_written_does_not_fail_the_request(self, deck, tmp_path, monkeypatch, caplog):
        blocker = tmp_path / "file"
        blocker.write_text("")
        monkeypatch.setattr(settings, "timing_log", blocker / "timings.log")
        with caplog.at_level(logging.WARNING):
            resp = await _call("GET", "/api/srs/items")
            sent = await _call("POST", "/api/tap-log", json={"taps": [TAP]})
        assert (resp.status_code, sent.status_code) == (200, 200)
        assert "TIMING_LOG_WRITE_FAILED" in caplog.text


class TestATap:
    async def test_it_is_one_line(self, deck):
        resp = await _call("POST", "/api/tap-log", json={"taps": [TAP]}, headers={"X-TT-Language": "no"})
        assert resp.json() == {"accepted": 1}
        stamp, rest = _lines()[0].split(" ", 1)
        assert datetime.fromisoformat(stamp) == datetime.fromtimestamp(1798150000.123, UTC)
        assert rest == (
            "TAP k3x9a1b2 open /c/[curriculumId] /c/[curriculumId]/l/[lessonId] 3120ms requests=4 end=done "
            "lang=no user=-"
        )

    async def test_a_grade_stays_on_its_screen(self, deck):
        await _call("POST", "/api/tap-log", json={"taps": [{**TAP, "action": "grade", "screen": "/review", "to": ""}]})
        assert " TAP k3x9a1b2 grade /review - 3120ms " in _lines()[0]

    async def test_it_says_the_longest_freeze_and_whether_a_finger_tapped(self, deck):
        """tunatale-xnv9.22: the speed test assumes a phone 4x slower than the laptop; these say what the phone is."""
        sent = [
            {**TAP, "freeze": 206, "coarse": True},
            {**TAP, "freeze": 0, "coarse": False},
            {**TAP, "coarse": True},
            TAP,
        ]
        resp = await _call("POST", "/api/tap-log", json={"taps": sent}, headers={"X-TT-Language": "no"})
        assert resp.status_code == 200
        ends = [line.split(" end=done ")[1] for line in _lines()]
        assert ends == [
            "freeze=206 pointer=coarse lang=no user=-",
            "freeze=0 pointer=fine lang=no user=-",
            "freeze=- pointer=coarse lang=no user=-",  # a browser that cannot say how long
            "lang=no user=-",  # an app opened before these were sent
        ]

    @pytest.mark.parametrize(
        "bad",
        [
            {"freeze": -1},
            {"freeze": "hemmelig"},
            {"coarse": "hemmelig"},
            {"screen": "/c/funeral visit"},
            {"to": "/cards?q=hemmelig"},
            {"id": "a b"},
            {"id": ""},
            {"action": "spied"},
            {"end": "hemmelig"},
            {"ms": -1},
            {"at": 10**18},
            {"screen": "/" + "a" * 200},
        ],
    )
    async def test_anything_that_is_not_a_screen_and_a_number_is_refused(self, deck, bad):
        assert (await _call("POST", "/api/tap-log", json={"taps": [{**TAP, **bad}]})).status_code == 422
        assert _lines() == []

    async def test_a_send_is_capped(self, deck):
        assert (await _call("POST", "/api/tap-log", json={"taps": [TAP] * 51})).status_code == 422

    async def test_sending_taps_is_not_a_learner_action(self, deck):
        """The action log answers "which features get used"; this send is not one."""
        await _call("POST", "/api/tap-log", json={"taps": [TAP]})
        assert not settings.action_log.exists()


def test_the_file_is_capped(tmp_path, monkeypatch):
    path = tmp_path / "timings.log"
    monkeypatch.setattr(timing_log, "MAX_BYTES", 100)
    for n in range(6):
        timing_log.append(path, [f"{n} " + "x" * 40])
    old = path.with_name("timings.log.1")
    assert path.stat().st_size <= 100 + 43 and old.stat().st_size <= 100 + 43
    assert path.read_text().splitlines()[-1].startswith("5 ")
    assert sorted(p.name for p in tmp_path.glob("timings*")) == ["timings.log", "timings.log.1"]


def _at(ms: int) -> str:
    return datetime.fromtimestamp(1798150000 + ms / 1000, UTC).isoformat(timespec="milliseconds")


class TestTheReader:
    def _log(self, tmp_path, *lines):
        path = tmp_path / "timings.log"
        path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        return path

    def test_it_splits_a_wait_into_the_server_and_the_rest(self, tmp_path):
        """Two requests overlap by 200 ms, so the server took 1100, not 1300. Another tap's request is not counted."""
        path = self._log(
            tmp_path,
            f"{_at(1000)} REQ aa GET /api/story/{{lesson_id}} 200 900ms lang=ceb user=1",
            f"{_at(1200)} REQ aa GET /api/audio/lesson/{{lesson_id}} 200 400ms lang=ceb user=1",
            f"{_at(1200)} REQ bb GET /api/srs/items 200 5000ms lang=ceb user=1",
            f"{_at(0)} TAP aa open / /c/[curriculumId]/l/[lessonId] 3000ms requests=2 end=done lang=ceb user=1",
        )
        (tap,) = timing_log.read_taps(path)
        assert (tap.ms, tap.server_ms, tap.slowest) == (3000, 1100, "GET /api/story/{lesson_id} 900ms")

    def test_it_prints_the_slowest_first_and_counts_what_it_could_not_read(self, tmp_path, capsys):
        path = self._log(
            tmp_path,
            f"{_at(0)} TAP aa grade /review - 200ms requests=3 end=done lang=ceb user=1",
            "garbage",
            f"{_at(0)} TAP bb open / /review 4000ms requests=0 end=left lang=ceb user=1",
            "not-a-time REQ aa GET /api/x 200 1ms lang=ceb user=1",
        )
        assert timing_log.main([str(path)]) == 0
        out = capsys.readouterr().out.splitlines()
        assert len(out) == 3
        assert "4000 ms" in out[0] and "/ -> /review" in out[0] and "left" in out[0]
        assert "200 ms" in out[1] and "grade /review" in out[1]
        assert out[2] == "lines not understood: 2"

    def test_it_prints_the_freeze_of_a_tap_that_has_one(self, tmp_path, capsys):
        """A line from before the freeze was sent, or from a browser that cannot say, reads as it did."""
        path = self._log(
            tmp_path,
            f"{_at(0)} TAP aa open / /review 900ms requests=1 end=done freeze=206 pointer=coarse lang=ceb user=1",
            f"{_at(0)} TAP bb open / /review 800ms requests=1 end=done lang=ceb user=1",
        )
        assert [(t.freeze, t.pointer) for t in timing_log.read_taps(path)] == [(206, "coarse"), (None, "-")]
        assert timing_log.main([str(path)]) == 0
        out = capsys.readouterr().out.splitlines()
        assert out[0].endswith("  freeze=206 pointer=coarse")
        assert "freeze" not in out[1] and len(out) == 2

    def test_it_reads_the_rotated_file_too(self, tmp_path):
        path = self._log(tmp_path, f"{_at(0)} TAP aa open / /review 900ms requests=1 end=done lang=- user=-")
        path.with_name("timings.log.1").write_text(f"{_at(500)} REQ aa GET /api/srs/items 200 300ms lang=- user=-\n")
        assert timing_log.read_taps(path)[0].server_ms == 300

    def test_with_no_argument_it_reads_the_configured_file(self, capsys):
        assert timing_log.main() == 0
        assert capsys.readouterr().out == ""
