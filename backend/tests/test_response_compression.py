"""The API compresses its JSON and leaves recordings alone (tunatale-h0q3.130).

The laptop instance has no Caddy in front, and `vite preview` puts its proxy before
its own compression, so a lesson's answers went out whole: up to 772 KB on a phone
link. Audio must stay as it is: the player and the service worker need its length
and its byte ranges.
"""

from __future__ import annotations

import pytest
from fastapi import Response
from fastapi.responses import FileResponse
from httpx import ASGITransport, AsyncClient

from app.main import app

GZIP = {"Accept-Encoding": "gzip"}
RECORDING = b"OggS" + bytes(range(256)) * 64


@pytest.fixture
async def client(tmp_path):
    """The real app and its middleware, with three routes whose answers are known."""
    file = tmp_path / "take.opus"
    file.write_bytes(RECORDING)
    before = list(app.router.routes)
    app.add_api_route("/test-compression/long", lambda: {"text": "maayong buntag " * 200})
    app.add_api_route("/test-compression/short", lambda: Response(b'{"ok":true}', media_type="application/json"))
    app.add_api_route("/test-compression/take", lambda: FileResponse(file, media_type="audio/ogg"))
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c
    finally:
        app.router.routes[:] = before


async def test_long_json_is_compressed(client):
    response = await client.get("/test-compression/long", headers=GZIP)
    assert response.headers["content-encoding"] == "gzip"
    assert "Accept-Encoding" in response.headers["vary"]
    assert int(response.headers["content-length"]) < 300
    assert response.json() == {"text": "maayong buntag " * 200}


async def test_json_is_plain_for_a_client_that_did_not_ask(client):
    """What Caddy gets on the box: it drops the header and compresses the answer itself."""
    response = await client.get("/test-compression/long", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in response.headers
    assert response.json() == {"text": "maayong buntag " * 200}


async def test_a_short_answer_is_not_worth_compressing(client):
    response = await client.get("/test-compression/short", headers=GZIP)
    assert "content-encoding" not in response.headers


async def test_a_recording_is_untouched(client):
    response = await client.get("/test-compression/take", headers=GZIP)
    assert response.status_code == 200
    assert "content-encoding" not in response.headers
    assert response.headers["content-length"] == str(len(RECORDING))
    assert response.content == RECORDING


async def test_a_range_of_a_recording_is_untouched(client):
    response = await client.get("/test-compression/take", headers=GZIP | {"Range": "bytes=100-2099"})
    assert response.status_code == 206
    assert "content-encoding" not in response.headers
    assert response.headers["content-range"] == f"bytes 100-2099/{len(RECORDING)}"
    assert response.content == RECORDING[100:2100]
