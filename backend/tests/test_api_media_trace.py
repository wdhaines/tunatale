"""Tests for POST /api/media-trace: the phone's media-button log, sent in one tap.

The trace lives in the phone's localStorage (frontend mediaTrace.ts), read on
the Settings page after a drive. Getting it off the phone used to mean Copy and
paste into a chat; the owner asked for less (2026-12-20). This endpoint keeps a
sent trace on the server, where it can be read without the owner.

Unlike /api/client-log this one is always on: it writes only when the learner
taps Send, never as an ambient stream. It is still a write endpoint fed by a
browser, so the tests are mostly about its limits.
"""

import re

from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.main import app


async def _post(payload):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.post("/api/media-trace", json=payload)


def _use(tmp_path, monkeypatch):
    log = tmp_path / "logs" / "media-trace.log"
    monkeypatch.setattr(settings, "media_trace_log", log)
    return log


class TestSending:
    async def test_a_send_writes_a_header_then_every_line(self, tmp_path, monkeypatch):
        log = _use(tmp_path, monkeypatch)

        resp = await _post({"source": "voice", "lines": ["t1 action:nexttrack", "t2 landed:nexttrack moved=1"]})

        assert resp.status_code == 200
        assert resp.json() == {"accepted": 2}
        written = log.read_text().splitlines()
        assert len(written) == 3
        # The header says when it arrived, what sent the buttons and how many
        # lines follow, so two sends read apart.
        assert re.match(r"20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ SEND ", written[0])
        assert "SEND source=voice lines=2" in written[0]
        assert written[1] == "t1 action:nexttrack"
        assert written[2] == "t2 landed:nexttrack moved=1"

    async def test_sends_append(self, tmp_path, monkeypatch):
        log = _use(tmp_path, monkeypatch)

        await _post({"source": "car", "lines": ["a"]})
        await _post({"source": "car", "lines": ["b"]})

        assert sum("SEND" in line for line in log.read_text().splitlines()) == 2

    async def test_no_source_is_written_as_unknown(self, tmp_path, monkeypatch):
        log = _use(tmp_path, monkeypatch)

        await _post({"source": "", "lines": ["a"]})

        assert "SEND source=unknown lines=1" in log.read_text()

    async def test_an_empty_send_writes_nothing(self, tmp_path, monkeypatch):
        log = _use(tmp_path, monkeypatch)

        resp = await _post({"source": "car", "lines": []})

        assert resp.json() == {"accepted": 0}
        assert not log.exists()

    async def test_the_log_lives_beside_the_other_logs(self, monkeypatch):
        from app.config import Settings

        monkeypatch.setenv("TT_HOME", "/srv/tt")

        assert str(Settings(_env_file=None).media_trace_log) == "/srv/tt/logs/media-trace.log"


class TestTheLimitsThatMakeItSafe:
    async def test_a_newline_cannot_forge_a_header(self, tmp_path, monkeypatch):
        log = _use(tmp_path, monkeypatch)

        await _post({"source": "car", "lines": ["real\n2026-01-01T00:00:00 SEND source=car lines=9"]})

        written = log.read_text().splitlines()
        assert len(written) == 2
        assert written[1].startswith("real ")

    async def test_the_source_is_one_short_word(self, tmp_path, monkeypatch):
        log = _use(tmp_path, monkeypatch)

        await _post({"source": "car\nFORGED lines=99 " + "x" * 100, "lines": ["a"]})

        header = log.read_text().splitlines()[0]
        assert "\n" not in header
        assert header.endswith(" lines=1")
        assert len(header.split("source=")[1].split(" ")[0]) <= 32

    async def test_a_long_line_is_cut(self, tmp_path, monkeypatch):
        log = _use(tmp_path, monkeypatch)

        await _post({"source": "car", "lines": ["x" * 10_000]})

        assert len(log.read_text().splitlines()[1]) == 300

    async def test_a_whole_trace_fits_and_more_is_capped(self, tmp_path, monkeypatch):
        """The phone keeps its newest 500 lines, so a full trace is one send.
        Past that the excess is dropped, not the send."""
        log = _use(tmp_path, monkeypatch)

        resp = await _post({"source": "car", "lines": [f"line{i}" for i in range(600)]})

        assert resp.json() == {"accepted": 500}
        written = log.read_text().splitlines()
        assert len(written) == 501
        assert written[1] == "line0"
