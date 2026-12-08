"""Tests for the manual image-update API endpoints (Step 8).

Covers: 404, 409 (cloze / no pixabay key), each search_pixabay status,
422s (bad scheme, non-image content, oversize, bad magic bytes), happy paths
for all four verbs, dirty-flag set after mutations, old media deleted on replace,
ext-from-sniff (not filename/URL).
"""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from app.api.models import ImageCandidate, ImageCandidatesResponse
from app.cards.media.query_llm import IMAGE_QUERY_MODEL_VERSION
from app.main import app
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase

# -- helpers ------------------------------------------------------------------

_JPG = b"\xff\xd8\xff" + b"\x00" * 100  # minimal JPEG
_JPG2 = b"\xff\xd8\xff" + b"\x01" * 100  # different JPEG (different hash)
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100  # minimal PNG
_GIF = b"GIF89a" + b"\x00" * 100
_WEBP = b"RIFF" + b"\x00" * 4 + b"WEBP" + b"\x00" * 100
_TEXT = b"this is not an image"
_OVERSIZE = b"\xff\xd8\xff" + b"\x00" * (10 * 1024 * 1024 + 1)


def _unit(text: str = "voda", translation: str = "water") -> SyntacticUnit:
    return SyntacticUnit(text=text, translation=translation, word_count=1, difficulty=1, source="corpus")


def _cloze_unit(text: str = "dan", translation: str = "day") -> SyntacticUnit:
    return SyntacticUnit(
        text=text,
        translation=translation,
        word_count=1,
        difficulty=1,
        source="corpus",
        card_type="cloze",
    )


def _id_for_text(db: SRSDatabase, text: str) -> int:
    with db._get_conn() as conn:
        return conn.execute("SELECT id FROM collocations WHERE text = ?", (text,)).fetchone()[0]


def _dirty_fields(db: SRSDatabase, coll_id: int) -> str:
    with db._get_conn() as conn:
        row = conn.execute("SELECT dirty_fields FROM collocations WHERE id = ?", (coll_id,)).fetchone()
    return row["dirty_fields"] if row else ""


def _make_fake_search(hits=None, status="ok"):
    """Return a mock search_pixabay function."""
    from app.cards.media.pixabay import PixabaySearch

    if hits is None:
        hits = [
            {
                "previewURL": "https://cdn.pixabay.com/preview/prev.jpg",
                "webformatURL": "https://cdn.pixabay.com/photo/prev_full.jpg",
                "tags": "water, clear",
                "imageWidth": 800,
                "imageHeight": 600,
                "likes": 42,
            }
        ]

    def _search(query, *, api_key, http_client=None, per_page=50):
        return PixabaySearch(hits=hits, status=status)

    return _search


# -- fixtures -----------------------------------------------------------------


@pytest.fixture
def db():
    with SRSDatabase(":memory:") as d:
        yield d


@pytest.fixture
def api(db, monkeypatch):
    """Set up app state + yield an async client."""
    from app.languages import get_language
    from app.main import app as _app

    _app.state.srs_db = db
    _app.state.content_store = MagicMock()
    _app.state.language = get_language("sl")
    try:
        yield db
    finally:
        for attr in ("srs_db", "content_store", "language"):
            if hasattr(_app.state, attr):
                delattr(_app.state, attr)


# -- 404 / 409 ----------------------------------------------------------------


class TestResolveGuards:
    async def test_404_missing_item(self, api):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get("/api/srs/items/99999/image/candidates")
        assert resp.status_code == 404

    async def test_409_cloze_candidates(self, api):
        api.add_collocation(_cloze_unit(), language_code="sl")
        cid = _id_for_text(api, "dan")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/candidates")
        assert resp.status_code == 409

    async def test_409_cloze_put_url(self, api):
        api.add_collocation(_cloze_unit(), language_code="sl")
        cid = _id_for_text(api, "dan")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://x.com/a.jpg"})
        assert resp.status_code == 409

    async def test_409_cloze_upload(self, api):
        api.add_collocation(_cloze_unit(), language_code="sl")
        cid = _id_for_text(api, "dan")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(
                f"/api/srs/items/{cid}/image/upload",
                files={"file": ("test.jpg", io.BytesIO(_JPG), "image/jpeg")},
            )
        assert resp.status_code == 409

    async def test_409_cloze_delete(self, api):
        api.add_collocation(_cloze_unit(), language_code="sl")
        cid = _id_for_text(api, "dan")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.delete(f"/api/srs/items/{cid}/image")
        assert resp.status_code == 409


# -- candidates endpoint ------------------------------------------------------


class TestCandidates:
    async def test_409_no_pixabay_key(self, api, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "pixabay_api_key", "")
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/candidates")
        assert resp.status_code == 409

    async def test_ok_status(self, api, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")
        monkeypatch.setattr("app.cards.media.pixabay.search_pixabay", _make_fake_search(status="ok"))
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/candidates")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["query"] == "water"
        assert len(body["candidates"]) == 1
        assert body["candidates"][0]["preview_url"] == "https://cdn.pixabay.com/preview/prev.jpg"
        assert body["candidates"][0]["tags"] == "water, clear"

    async def test_no_results_status(self, api, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")
        monkeypatch.setattr("app.cards.media.pixabay.search_pixabay", _make_fake_search(hits=[], status="no_results"))
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/candidates")
        assert resp.status_code == 200
        assert resp.json()["status"] == "no_results"
        assert resp.json()["candidates"] == []

    async def test_rate_limited_status(self, api, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")
        monkeypatch.setattr("app.cards.media.pixabay.search_pixabay", _make_fake_search(hits=[], status="rate_limited"))
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/candidates")
        assert resp.json()["status"] == "rate_limited"

    async def test_api_error_status(self, api, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")
        monkeypatch.setattr("app.cards.media.pixabay.search_pixabay", _make_fake_search(hits=[], status="api_error"))
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/candidates")
        assert resp.json()["status"] == "api_error"

    async def test_custom_query_param(self, api, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")
        captured = []
        from app.cards.media.pixabay import PixabaySearch

        def _capture(query, *, api_key, http_client=None, per_page=50):
            captured.append(query)
            return PixabaySearch(hits=[], status="ok")

        monkeypatch.setattr("app.cards.media.pixabay.search_pixabay", _capture)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/candidates", params={"q": "ocean wave"})
        assert resp.status_code == 200
        assert captured == ["ocean wave"]
        assert resp.json()["query"] == "ocean wave"

    async def test_default_query_from_cache(self, api, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")
        captured = []
        from app.cards.media.pixabay import PixabaySearch

        def _capture(query, *, api_key, http_client=None, per_page=50):
            captured.append(query)
            return PixabaySearch(hits=[], status="ok")

        monkeypatch.setattr("app.cards.media.pixabay.search_pixabay", _capture)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        api.set_image_query("voda", "water", IMAGE_QUERY_MODEL_VERSION, "crystal clear water")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/candidates")
        assert captured == ["crystal clear water"]
        assert resp.json()["query"] == "crystal clear water"

    async def test_candidates_capped_at_24(self, api, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")
        big_hits = [
            {
                "previewURL": f"https://cdn.pixabay.com/{i}.jpg",
                "webformatURL": f"https://cdn.pixabay.com/{i}_full.jpg",
                "tags": f"tag{i}",
                "imageWidth": 800,
                "imageHeight": 600,
                "likes": i,
            }
            for i in range(30)
        ]
        monkeypatch.setattr("app.cards.media.pixabay.search_pixabay", _make_fake_search(hits=big_hits))
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/candidates")
        assert len(resp.json()["candidates"]) == 24

    async def test_response_keys_match_model_exactly(self, api, monkeypatch):
        """Oracle for the response_model flip (BP ledger drain), written against
        the UNFILTERED handler output."""
        from app.config import settings

        monkeypatch.setattr(settings, "pixabay_api_key", "test-key")
        monkeypatch.setattr("app.cards.media.pixabay.search_pixabay", _make_fake_search(status="ok"))
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/candidates")

        data = resp.json()
        assert set(data.keys()) == {"query", "status", "candidates"}
        assert set(ImageCandidatesResponse.model_fields) == {"query", "status", "candidates"}

        candidate_keys = {"preview_url", "webformat_url", "tags", "width", "height", "likes"}
        assert set(data["candidates"][0].keys()) == candidate_keys
        assert set(ImageCandidate.model_fields) == candidate_keys


# -- PUT image from URL -------------------------------------------------------


class TestPutImageUrl:
    @respx.mock
    async def test_happy_jpg(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        respx.get("http://img.test/photo.jpg").mock(
            return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/photo.jpg"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["image_url"] is not None
        assert body["image_url"].endswith(".jpg")
        assert api.get_image_filename(cid) is not None
        assert "image" in _dirty_fields(api, cid)

    @respx.mock
    async def test_ext_from_magic_not_url(self, api, monkeypatch, tmp_path):
        """URL says .gif but content is PNG → ext must be png."""
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        respx.get("http://img.test/fake.gif").mock(
            return_value=httpx.Response(200, content=_PNG, headers={"content-type": "image/gif"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/fake.gif"})
        assert resp.status_code == 200
        filename = api.get_image_filename(cid)
        assert filename.endswith(".png"), f"ext should come from magic bytes, got {filename}"

    @respx.mock
    async def test_old_media_deleted_on_replace(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        # Set an initial image
        respx.get("http://img.test/first.jpg").mock(
            return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/first.jpg"})
        first_filename = api.get_image_filename(cid)
        assert first_filename is not None
        first_path = tmp_path / first_filename
        assert first_path.exists()

        # Replace
        respx.get("http://img.test/second.jpg").mock(
            return_value=httpx.Response(200, content=_JPG2, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/second.jpg"})
        second_filename = api.get_image_filename(cid)
        assert second_filename is not None
        assert second_filename != first_filename
        # Old file KEPT (another DB may show it — tunatale-ja9q), new file present
        assert first_path.exists(), "a replace must never delete the old file"
        assert (tmp_path / second_filename).exists()
        # Only one media row should exist
        with api._get_conn() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM media WHERE collocation_id = ? AND kind = 'image'", (cid,)
            ).fetchone()[0]
        assert count == 1

    @respx.mock
    async def test_replace_shared_file_not_unlinked(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit("ja", "yes"), language_code="sl")
        api.add_collocation(_unit("da", "yes"), language_code="sl")
        cid_a = _id_for_text(api, "ja")
        cid_b = _id_for_text(api, "da")

        # Set image on A
        respx.get("http://img.test/shared.jpg").mock(
            return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await c.put(f"/api/srs/items/{cid_a}/image", json={"url": "http://img.test/shared.jpg"})
        shared_filename = api.get_image_filename(cid_a)
        shared_path = tmp_path / shared_filename
        assert shared_path.exists()

        # Manually add a media row on B referencing the same file
        import hashlib

        api.add_media(
            cid_b,
            "image",
            shared_filename,
            f"media/{shared_filename}",
            shared_filename,
            hashlib.sha256(_JPG).hexdigest(),
            len(_JPG),
        )

        # Replace image on A — shared file must NOT be unlinked
        respx.get("http://img.test/new.jpg").mock(
            return_value=httpx.Response(200, content=_JPG2, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid_a}/image", json={"url": "http://img.test/new.jpg"})
        assert resp.status_code == 200
        assert shared_path.exists(), "Shared file must survive replace on another collocation"
        assert api.get_image_filename(cid_a) != shared_filename

    async def test_422_bad_scheme(self, api):
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "ftp://img.test/a.jpg"})
        assert resp.status_code == 422

    @respx.mock
    async def test_422_non_image_content_type_and_magic(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        respx.get("http://img.test/file.txt").mock(
            return_value=httpx.Response(200, content=_TEXT, headers={"content-type": "text/plain"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/file.txt"})
        assert resp.status_code == 422

    @respx.mock
    async def test_422_oversize(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        respx.get("http://img.test/big.jpg").mock(
            return_value=httpx.Response(200, content=_OVERSIZE, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/big.jpg"})
        assert resp.status_code == 422

    @respx.mock
    async def test_dirty_flag_set(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        assert _dirty_fields(api, cid) == ""
        respx.get("http://img.test/d.jpg").mock(
            return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/d.jpg"})
        assert "image" in _dirty_fields(api, cid)

    @pytest.mark.parametrize(
        ("exc", "status", "phrase"),
        [
            (httpx.ConnectTimeout("connect timed out"), 504, "timed out"),
            (httpx.ReadTimeout("read timed out"), 504, "timed out"),
            (httpx.ConnectError("connection refused"), 502, "Could not reach"),
            (httpx.RemoteProtocolError("peer closed"), 502, "Could not reach"),
        ],
    )
    @respx.mock
    async def test_fetch_failure_maps_to_gateway_status(self, api, monkeypatch, tmp_path, exc, status, phrase):
        """A failed outbound fetch is the image host's fault, not ours: 502/504 with a
        message naming the host, never a bare 500 (tunatale-vagg, seen live 2026-12-07)."""
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        respx.get("http://img.test/slow.jpg").mock(side_effect=exc)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/slow.jpg"})
        assert resp.status_code == status
        detail = resp.json()["detail"]
        assert phrase in detail
        assert "img.test" in detail
        assert api.get_image_filename(cid) is None

    @respx.mock
    async def test_422_on_http_error_status(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        respx.get("http://img.test/missing.jpg").mock(
            return_value=httpx.Response(404, content=b"<html>Not Found</html>"),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/missing.jpg"})
        assert resp.status_code == 422
        assert "HTTP 404" in resp.json()["detail"]

    @respx.mock
    async def test_422_on_redirect(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        respx.get("http://img.test/redir.jpg").mock(
            return_value=httpx.Response(
                302,
                headers={"Location": "http://img.test/moved.jpg"},
            ),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/redir.jpg"})
        assert resp.status_code == 422
        assert "redirect" in resp.json()["detail"].lower()


# -- PUT image upload ---------------------------------------------------------


class TestPutImageUpload:
    async def test_happy_png(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(
                f"/api/srs/items/{cid}/image/upload",
                files={"file": ("photo.png", io.BytesIO(_PNG), "image/png")},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["image_url"] is not None
        assert body["image_url"].endswith(".png")
        assert api.get_image_filename(cid) is not None

    async def test_ext_from_magic_not_filename(self, api, monkeypatch, tmp_path):
        """File named .txt but contains JPEG → ext must be jpg."""
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(
                f"/api/srs/items/{cid}/image/upload",
                files={"file": ("photo.txt", io.BytesIO(_JPG), "application/octet-stream")},
            )
        assert resp.status_code == 200
        filename = api.get_image_filename(cid)
        assert filename.endswith(".jpg"), f"ext should come from magic bytes, got {filename}"

    async def test_422_oversize(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(
                f"/api/srs/items/{cid}/image/upload",
                files={"file": ("big.jpg", io.BytesIO(_OVERSIZE), "image/jpeg")},
            )
        assert resp.status_code == 422

    async def test_422_not_image(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(
                f"/api/srs/items/{cid}/image/upload",
                files={"file": ("readme.txt", io.BytesIO(_TEXT), "text/plain")},
            )
        assert resp.status_code == 422

    async def test_dirty_flag_set(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        assert _dirty_fields(api, cid) == ""
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await c.put(
                f"/api/srs/items/{cid}/image/upload",
                files={"file": ("a.jpg", io.BytesIO(_JPG), "image/jpeg")},
            )
        assert "image" in _dirty_fields(api, cid)

    async def test_gif_upload(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(
                f"/api/srs/items/{cid}/image/upload",
                files={"file": ("anim.gif", io.BytesIO(_GIF), "image/gif")},
            )
        assert resp.status_code == 200
        assert resp.json()["image_url"].endswith(".gif")


# -- DELETE image -------------------------------------------------------------


class TestDeleteImage:
    @respx.mock
    async def test_happy(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        # First, set an image
        respx.get("http://img.test/first.jpg").mock(
            return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/first.jpg"})
        assert api.get_image_filename(cid) is not None

        # Delete it
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.delete(f"/api/srs/items/{cid}/image")
        assert resp.status_code == 200
        assert resp.json()["image_url"] is None
        assert api.get_image_filename(cid) is None
        assert "image" in _dirty_fields(api, cid)

    async def test_delete_no_image_is_noop(self, api):
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.delete(f"/api/srs/items/{cid}/image")
        assert resp.status_code == 200
        assert resp.json()["image_url"] is None
        assert "image" in _dirty_fields(api, cid)

    async def test_delete_sets_dirty_flag(self, api):
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await c.delete(f"/api/srs/items/{cid}/image")
        assert "image" in _dirty_fields(api, cid)

    @respx.mock
    async def test_delete_drops_the_row_but_never_the_file(self, api, monkeypatch, tmp_path):
        """The media dir is shared by every language DB and every learner, and this
        route can see only one DB, so it cannot know a file is unused (tunatale-ja9q:
        a repair deleted a photo a Slovene card still showed). The row goes; the
        file stays."""
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        respx.get("http://img.test/sole.jpg").mock(
            return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/sole.jpg"})
        filename = api.get_image_filename(cid)
        filepath = tmp_path / filename
        assert filepath.exists()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await c.delete(f"/api/srs/items/{cid}/image")
        assert filepath.exists()
        assert api.get_image_filename(cid) is None

    @respx.mock
    async def test_shared_file_not_unlinked_when_other_collocation_still_references_it(
        self, api, monkeypatch, tmp_path
    ):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        # Add two collocations
        api.add_collocation(_unit("ja", "yes"), language_code="sl")
        api.add_collocation(_unit("da", "yes"), language_code="sl")
        cid_a = _id_for_text(api, "ja")
        cid_b = _id_for_text(api, "da")

        # Set image on collocation A
        respx.get("http://img.test/shared.jpg").mock(
            return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await c.put(f"/api/srs/items/{cid_a}/image", json={"url": "http://img.test/shared.jpg"})
        shared_filename = api.get_image_filename(cid_a)
        shared_path = tmp_path / shared_filename
        assert shared_path.exists()

        # Manually add a media row on B referencing the same filename
        import hashlib

        api.add_media(
            cid_b,
            "image",
            shared_filename,
            f"media/{shared_filename}",
            shared_filename,
            hashlib.sha256(_JPG).hexdigest(),
            len(_JPG),
        )

        # Delete image from A — file should NOT be unlinked (B still references it)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.delete(f"/api/srs/items/{cid_a}/image")
        assert resp.status_code == 200
        assert shared_path.exists(), "Shared file must not be deleted while another collocation references it"

    @respx.mock
    async def test_delete_missing_file_is_swallowed(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        # Manually insert a media row with a filename that doesn't exist on disk
        import hashlib

        api.add_media(cid, "image", "ghost.jpg", "media/ghost.jpg", "ghost.jpg", hashlib.sha256(b"x").hexdigest(), 1)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.delete(f"/api/srs/items/{cid}/image")
        assert resp.status_code == 200

    @respx.mock
    async def test_replace_skips_new_file_from_unlink(self, api, monkeypatch, tmp_path):
        """When replacing, the new filename must not be unlinked even if it
        happens to match an old row (defensive: normal hashes differ)."""
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        # Manually insert an image row whose filename equals the one replace_item_image will produce
        import hashlib

        fake_new_fname = f"img_water_{hashlib.sha256(_JPG).hexdigest()[:8]}.jpg"
        api.add_media(
            cid,
            "image",
            fake_new_fname,
            f"media/{fake_new_fname}",
            fake_new_fname,
            hashlib.sha256(_JPG).hexdigest(),
            len(_JPG),
        )
        fake_path = tmp_path / fake_new_fname
        fake_path.write_bytes(_JPG)
        assert fake_path.exists()

        # Replace with the exact same bytes → skip_filename matches → must NOT unlink
        respx.get("http://img.test/replace.jpg").mock(
            return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/replace.jpg"})
        assert resp.status_code == 200
        assert fake_path.exists(), "skip_filename must prevent unlinking the new file"

    @respx.mock
    async def test_unlink_os_error_is_swallowed(self, api, monkeypatch, tmp_path):
        """An OSError during unlink must not 500 the request."""
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        # Set an initial image
        respx.get("http://img.test/first.jpg").mock(
            return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/first.jpg"})
        old_filename = api.get_image_filename(cid)
        old_path = tmp_path / old_filename
        assert old_path.exists()

        # Make unlink raise OSError
        original_unlink = Path.unlink

        def _raising_unlink(self, *a, **kw):
            if self == old_path:
                raise OSError("permission denied")
            return original_unlink(self, *a, **kw)

        monkeypatch.setattr(Path, "unlink", _raising_unlink)

        # Replace with a different image
        respx.get("http://img.test/second.jpg").mock(
            return_value=httpx.Response(200, content=_JPG2, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/second.jpg"})
        assert resp.status_code == 200, "OSError during unlink must not propagate"


# -- coverage gap helpers ------------------------------------------------------


class TestSharedPictureWarning:
    """tunatale-iiwm.10: the editor saves a picture another card already shows,
    and says which card.

    Owner decision 2026-11-13: warn, don't refuse — one picture on two cards can
    be intentional. The automatic paths still refuse (``image_no_other_card_holds``).
    """

    async def _upload(self, c, cid, data, name="p.jpg"):
        return await c.put(
            f"/api/srs/items/{cid}/image/upload",
            files={"file": (name, io.BytesIO(data), "image/jpeg")},
        )

    async def test_upload_of_a_picture_another_card_shows_saves_and_names_that_card(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit("samfunn", "society"), language_code="no")
        api.add_collocation(_unit("forhold", "relationship"), language_code="no")
        owner, cid = _id_for_text(api, "samfunn"), _id_for_text(api, "forhold")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            first = await self._upload(c, owner, _JPG)
            resp = await self._upload(c, cid, _JPG)
        assert first.json()["shared_with"] is None
        assert resp.status_code == 200
        assert resp.json()["shared_with"] == {"id": owner, "text": "samfunn"}
        assert api.get_image_filename(cid) is not None  # stored anyway: a warning, not a refusal

    @respx.mock
    async def test_url_pick_of_a_picture_another_card_shows_saves_and_names_that_card(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit("samfunn", "society"), language_code="no")
        api.add_collocation(_unit("forhold", "relationship"), language_code="no")
        owner, cid = _id_for_text(api, "samfunn"), _id_for_text(api, "forhold")
        respx.get("http://img.test/same.jpg").mock(
            return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await self._upload(c, owner, _JPG)
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/same.jpg"})
        assert resp.status_code == 200
        assert resp.json()["shared_with"] == {"id": owner, "text": "samfunn"}
        assert api.get_image_filename(cid) is not None

    async def test_a_picture_no_other_card_shows_warns_nothing(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit("samfunn", "society"), language_code="no")
        api.add_collocation(_unit("forhold", "relationship"), language_code="no")
        owner, cid = _id_for_text(api, "samfunn"), _id_for_text(api, "forhold")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await self._upload(c, owner, _JPG)
            resp = await self._upload(c, cid, _JPG2)
        assert resp.json()["shared_with"] is None

    async def test_re_storing_a_cards_own_picture_warns_nothing(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit("samfunn", "society"), language_code="no")
        cid = _id_for_text(api, "samfunn")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            await self._upload(c, cid, _JPG)
            resp = await self._upload(c, cid, _JPG)
        assert resp.json()["shared_with"] is None

    async def test_delete_reports_no_shared_card(self, api):
        api.add_collocation(_unit("samfunn", "society"), language_code="no")
        cid = _id_for_text(api, "samfunn")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.delete(f"/api/srs/items/{cid}/image")
        assert resp.json()["shared_with"] is None


class TestImageItemKeySets:
    """Key-set oracles for the 6d response_model flips (the three image verbs).

    All three return ``srs_images.py::_item_response`` bare — a 5-key static
    literal with no conditional keys. PUT/upload pin the ``image_url``-present
    branch, DELETE (no image) the ``image_url``-None branch.
    """

    @respx.mock
    async def test_put_from_url_response_keys_match_model_exactly(self, api, monkeypatch, tmp_path):
        from app.api.models import ImageItemResponse
        from tests._helpers.srs_image_shape import IMAGE_ITEM_KEYS

        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        respx.get("http://img.test/keys.jpg").mock(
            return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"}),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": "http://img.test/keys.jpg"})
        assert resp.status_code == 200
        body = resp.json()
        assert set(body.keys()) == IMAGE_ITEM_KEYS
        assert set(ImageItemResponse.model_fields) == IMAGE_ITEM_KEYS

    async def test_put_upload_response_keys_match_model_exactly(self, api, monkeypatch, tmp_path):
        from app.api.models import ImageItemResponse
        from tests._helpers.srs_image_shape import IMAGE_ITEM_KEYS

        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(
                f"/api/srs/items/{cid}/image/upload",
                files={"file": ("keys.png", io.BytesIO(_PNG), "image/png")},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert set(body.keys()) == IMAGE_ITEM_KEYS
        assert set(ImageItemResponse.model_fields) == IMAGE_ITEM_KEYS

    async def test_delete_response_keys_match_model_exactly(self, api):
        from app.api.models import ImageItemResponse
        from tests._helpers.srs_image_shape import IMAGE_ITEM_KEYS

        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.delete(f"/api/srs/items/{cid}/image")
        assert resp.status_code == 200
        body = resp.json()
        assert set(body.keys()) == IMAGE_ITEM_KEYS
        assert body["image_url"] is None
        assert set(ImageItemResponse.model_fields) == IMAGE_ITEM_KEYS


class TestSniffExtCoverage:
    def test_riff_not_webp_returns_none(self):
        """Data starting with RIFF but missing the inner WEBP marker is not a match."""
        from app.api.srs_images import _sniff_ext

        riff_not_webp = b"RIFF" + b"\x00" * 4 + b"AVI " + b"\x00" * 100
        assert _sniff_ext(riff_not_webp) is None


# -- LanGeek candidates (tunatale-iiwm.3) ----------------------------------------
# The owner picks the sense, so every illustrated sense is offered with its
# definition and no model is asked. Requests go to a respx-mocked endpoint set
# through the setting the suite otherwise pins empty.

_LANGEEK_API = "https://api.langeek.test/word/"


def _langeek_fixture(name: str) -> list:
    import json

    return json.loads((Path(__file__).parent / "fixtures" / "langeek" / f"{name}.json").read_text(encoding="utf-8"))


class TestLangeekCandidates:
    @respx.mock
    async def test_every_illustrated_sense_is_offered_with_its_definition(self, api, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "langeek_api_url", _LANGEEK_API)
        monkeypatch.setattr(settings, "pixabay_api_key", "")  # LanGeek needs no Pixabay key
        api.add_collocation(_unit("banda", "band"), language_code="sl")
        cid = _id_for_text(api, "banda")
        route = respx.get(_LANGEEK_API).mock(return_value=httpx.Response(200, json=_langeek_fixture("band")))

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/langeek")

        assert resp.status_code == 200
        body = resp.json()
        assert (body["term"], body["status"]) == ("band", "ok")
        assert [s["sense_id"] for s in body["senses"]] == [14799, 14807, 14808]
        assert body["senses"][2]["definition"].startswith("a group of musicians")
        assert body["senses"][0]["photo_url"].startswith("https://cdn.langeek.co/photo/")
        assert route.calls.last.request.url.params["term"] == "band"

    @respx.mock
    async def test_a_typed_word_replaces_the_gloss(self, api, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "langeek_api_url", _LANGEEK_API)
        api.add_collocation(_unit("srecen", "happy; glad"), language_code="sl")
        cid = _id_for_text(api, "srecen")
        route = respx.get(_LANGEEK_API).mock(return_value=httpx.Response(200, json=_langeek_fixture("happiness")))

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/langeek", params={"q": "  Happiness "})

        assert resp.json()["term"] == "happiness"
        assert [s["sense_id"] for s in resp.json()["senses"]] == [86262]
        assert route.calls.last.request.url.params["term"] == "happiness"

    async def test_a_gloss_with_no_lookup_word_asks_nothing(self, api):
        api.add_collocation(_unit("tu", "(near you)"), language_code="sl")
        cid = _id_for_text(api, "tu")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/langeek")

        assert resp.json() == {"term": "", "status": "no_results", "senses": []}

    async def test_the_source_switched_off_says_so(self, api):
        # The suite's pin: the endpoint is empty, so the source answers "disabled".
        api.add_collocation(_unit(), language_code="sl")
        cid = _id_for_text(api, "voda")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/langeek")

        assert resp.json() == {"term": "water", "status": "disabled", "senses": []}

    async def test_a_cloze_card_has_no_picture_to_choose(self, api):
        api.add_collocation(_cloze_unit(), language_code="sl")
        cid = _id_for_text(api, "dan")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(f"/api/srs/items/{cid}/image/langeek")

        assert resp.status_code == 409

    @respx.mock
    async def test_picking_a_langeek_picture_stores_it_as_langeeks(self, api, monkeypatch, tmp_path):
        monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tmp_path)
        api.add_collocation(_unit("banda", "band"), language_code="sl")
        cid = _id_for_text(api, "banda")
        url = "https://cdn.langeek.co/photo/14808/original/?type=jpeg"
        respx.get(url).mock(return_value=httpx.Response(200, content=_JPG, headers={"content-type": "image/jpeg"}))

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.put(f"/api/srs/items/{cid}/image", json={"url": url})

        assert resp.status_code == 200
        assert api.get_image_filename(cid).startswith("lgk_band_")
        assert "image" in _dirty_fields(api, cid)
