"""httpx's INFO request log must not reach the app's logs (tunatale-vagg).

httpx logs every request URL at INFO ("HTTP Request: GET <url> ..."). Pixabay
takes its API key in the query string, so with ``basicConfig(level=INFO)`` the
live server wrote the key to run/api.log on every image search.
"""

import logging

import httpx
import pytest
import respx

import app.main  # noqa: F401  (importing configures logging, as on the live server)

_KEY = "sekrit-pixabay-key-123"


@respx.mock
async def test_httpx_request_log_does_not_carry_query_secrets(caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.INFO)
    url = f"https://pixabay.com/api/?key={_KEY}&q=voda"
    respx.get(url).mock(return_value=httpx.Response(200, json={"hits": []}))
    async with httpx.AsyncClient() as client:
        await client.get(url)
    assert _KEY not in caplog.text


@respx.mock
async def test_control_httpx_does_log_the_url_when_its_logger_is_at_info(caplog: pytest.LogCaptureFixture):
    """Control: the probe above can see the key, so its clean negative means something."""
    caplog.set_level(logging.INFO, logger="httpx")
    url = f"https://pixabay.com/api/?key={_KEY}&q=voda"
    respx.get(url).mock(return_value=httpx.Response(200, json={"hits": []}))
    async with httpx.AsyncClient() as client:
        await client.get(url)
    assert _KEY in caplog.text
