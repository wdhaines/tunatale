"""How the client spends Groq's daily REQUEST budget (tunatale-hx93).

The header rows are Groq's own for ``openai/gpt-oss-120b``, read from the box's
log of the 2026-12-19 sync and again from the live API on 2026-12-20: 100 a day,
one refilling every 14m24s, and ``reset`` is the time until the budget is FULL.
"""

import logging
import time

import pytest
import respx
from httpx import ASGITransport, AsyncClient, Response

from app.llm.client import GROQ_API_URL, LLMClient, LLMQuotaExceededError, _parse_reset_duration
from app.llm.usage_ledger import UsageLedger
from app.main import app
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401


def _response(remaining: int, reset: str, limit: int | None = 100) -> Response:
    headers = {"x-ratelimit-remaining-requests": str(remaining), "x-ratelimit-reset-requests": reset}
    if limit is not None:
        headers["x-ratelimit-limit-requests"] = str(limit)
    return Response(200, headers=headers, json={"choices": [{"message": {"content": "ok"}}]})


def _client(**kw) -> LLMClient:
    return LLMClient(groq_api_key="test-key", **kw)


async def _wait_set_by(client: LLMClient, response: Response) -> float:
    """Seconds the next call would wait after *response*."""
    with respx.mock:
        respx.post(GROQ_API_URL).mock(return_value=response)
        await client.complete("q")
    return client._next_call_at - time.monotonic()


class TestPlentyLeft:
    @pytest.mark.parametrize(
        ("remaining", "reset"),
        [(99, "14m24s"), (98, "28m48s"), (97, "43m12s"), (96, "57m36s"), (95, "1h12m0s"), (20, "19h12m0s")],
    )
    async def test_the_next_call_does_not_wait(self, remaining, reset, caplog):
        with caplog.at_level(logging.WARNING, logger="app.llm.client"):
            wait = await _wait_set_by(_client(), _response(remaining, reset))
        assert wait <= 0
        assert "budget low" not in caplog.text


class TestNearlyEmpty:
    async def test_a_low_budget_is_said_and_not_slept_on(self, caplog):
        with caplog.at_level(logging.WARNING, logger="app.llm.client"):
            wait = await _wait_set_by(_client(), _response(19, "19h26m24s"))
        assert wait <= 0
        assert "19 of 100 left, full again in 19h27m" in caplog.text

    async def test_an_empty_budget_refuses_the_next_call_without_sending_it(self):
        client = _client()
        with respx.mock:
            route = respx.post(GROQ_API_URL).mock(return_value=_response(0, "24h0m0s"))
            await client.complete("the last one")
            with pytest.raises(LLMQuotaExceededError) as exc:
                await client.complete("one too many")
        assert route.call_count == 1
        msg = str(exc.value)
        assert "requests per day (0 of 100 left); next request in 15m" in msg
        # The words the pipeline's backoff retries on (see test_llm_quota_refusal).
        assert "rate-limited" not in msg
        assert "Ollama" not in msg

    async def test_calls_resume_once_a_request_has_refilled(self):
        client = _client()
        with respx.mock:
            route = respx.post(GROQ_API_URL).mock(return_value=_response(0, "24h0m0s"))
            await client.complete("the last one")
            client._requests_refill_at = time.monotonic() - 1
            assert await client.complete("q") == "ok"
        assert route.call_count == 2

    async def test_an_empty_short_window_is_waited_out(self):
        """A per-minute style window (30, refilling one every 2 s) is worth the wait."""
        client = _client()
        assert 1.5 < await _wait_set_by(client, _response(0, "60s", limit=30)) <= 2.0
        assert client._requests_refill_at == 0.0


class TestTheLimitIsGroqs:
    async def test_the_header_replaces_the_assumed_limit_and_says_so_once(self, caplog):
        client = _client(requests_per_day_limit=1_000)
        with caplog.at_level(logging.WARNING, logger="app.llm.client"):
            await _wait_set_by(client, _response(99, "14m24s"))
            await _wait_set_by(client, _response(98, "28m48s"))
        assert client.requests_per_day_limit == 100
        assert caplog.text.count("Groq allows 100 requests a day") == 1

    async def test_the_default_is_the_measured_limit(self):
        assert _client().requests_per_day_limit == 100

    async def test_the_status_endpoint_reports_it(self, tmp_path):
        client = _client(requests_per_day_limit=1_000, usage_ledger=UsageLedger(tmp_path / "usage.log"))
        await _wait_set_by(client, _response(99, "14m24s"))
        app.state.llm = client
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            body = (await http.get("/api/llm/rate-limit")).json()
        assert body["requests_per_day_limit"] == 100


def test_reset_durations_over_an_hour_are_read():
    assert _parse_reset_duration("1h12m0s") == 4320.0
    assert _parse_reset_duration("garbage") == 0.0


async def test_the_day_budget_message_gives_minutes_not_seconds(tmp_path):
    """90 minutes of a 24 h budget read as '…h1800m': the remainder was seconds."""
    ledger = UsageLedger(tmp_path / "usage.log")
    ledger.record(200_000, now=1_700_000_000.0)
    ledger.record(12_500, now=1_700_000_000.0)
    client = _client(usage_ledger=ledger)
    with pytest.raises(LLMQuotaExceededError, match="full budget restored in 25h30m"):
        await client.complete("q", now=1_700_000_000.0)
