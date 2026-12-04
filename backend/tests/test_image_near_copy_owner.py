"""Which other card already shows this picture, counting LanGeek's re-served drawings (tunatale-iiwm.15).

``image_owner`` is the one check every automatic picture path asks: exact bytes
(``image_digest_owner``), and, for a LanGeek drawing, the same drawing under
other bytes (``fingerprint.near_copy`` against the LanGeek pictures other cards
hold). Real DB, real ffmpeg; the pictures are ffmpeg test patterns made here.
"""

from __future__ import annotations

import functools
import subprocess

import pytest

from app.cards.media import vocab_media
from app.common.guid import compute_guid
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase
from app.srs.migrations import CURRENT_VERSION

pytestmark = pytest.mark.ffmpeg


def _render(source: str, quality: int = 2) -> bytes:
    return subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            source,
            "-frames:v",
            "1",
            "-q:v",
            str(quality),
            "-f",
            "mjpeg",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout


class _Pictures:
    """The test pictures, rendered on first use: rendered at import, they broke collection in
    CI's ffmpeg-less jobs, which deselect this module by its marker only after collecting it."""

    @functools.cached_property
    def drawing(self) -> bytes:
        return _render("testsrc2=size=320x240", quality=2)

    @functools.cached_property
    def same_drawing_other_bytes(self) -> bytes:
        return _render("testsrc2=size=320x240", quality=6)

    @functools.cached_property
    def other_drawing(self) -> bytes:
        return _render("mandelbrot=size=320x240")


_PICTURES = _Pictures()


@pytest.fixture
def media_dir(tmp_path, monkeypatch):
    d = tmp_path / "media"
    monkeypatch.setattr(vocab_media, "_MEDIA_DIR", d)
    return d


def _card(db: SRSDatabase, text: str, *, image: str | None = None, data: bytes | None = None) -> int:
    db.add_collocation(SyntacticUnit(text=text, translation=text, word_count=1, difficulty=1, source="corpus"), "no")
    coll_id = db.get_collocation_id_by_guid(compute_guid(text, "no", ""))
    if image is not None:
        vocab_media.store_tt_media(db, coll_id, "image", image, _PICTURES.drawing if data is None else data)
    return coll_id


def _fingerprints(db: SRSDatabase) -> dict[str, str | None]:
    with db._get_conn() as conn:
        return {r["filename"]: r["fingerprint"] for r in conn.execute("SELECT filename, fingerprint FROM media")}


def test_the_schema_carries_a_fingerprint_per_media_row(srs_db):
    assert CURRENT_VERSION == 54
    with srs_db._get_conn() as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(media)")}
    assert "fingerprint" in cols


async def test_exact_bytes_are_owned_whatever_the_source(srs_db, media_dir):
    holder = _card(srs_db, "presse", image="img_press_aaaa1111.jpg")
    card = _card(srs_db, "press")
    assert await vocab_media.image_owner(srs_db, card, _PICTURES.drawing, langeek=False) == holder


async def test_a_langeek_drawing_under_other_bytes_is_owned(srs_db, media_dir):
    holder = _card(srs_db, "karon", image="lgk_now_72abed19.jpg")
    card = _card(srs_db, "kasamtangan")
    assert await vocab_media.image_owner(srs_db, card, _PICTURES.same_drawing_other_bytes, langeek=True) == holder


async def test_a_different_drawing_is_free(srs_db, media_dir):
    _card(srs_db, "karon", image="lgk_now_72abed19.jpg")
    card = _card(srs_db, "egenskap")
    assert await vocab_media.image_owner(srs_db, card, _PICTURES.other_drawing, langeek=True) is None


async def test_only_langeek_pictures_are_compared_by_drawing(srs_db, media_dir):
    """The thresholds were measured on LanGeek's drawings; a Pixabay photo is held to exact bytes."""
    _card(srs_db, "bilde", image="img_picture_bbbb2222.jpg")
    card = _card(srs_db, "foto")
    assert await vocab_media.image_owner(srs_db, card, _PICTURES.same_drawing_other_bytes, langeek=True) is None
    _card(srs_db, "karon", image="lgk_now_72abed19.jpg")
    assert await vocab_media.image_owner(srs_db, card, _PICTURES.same_drawing_other_bytes, langeek=False) is None


async def test_a_cards_own_picture_is_not_a_collision(srs_db, media_dir):
    card = _card(srs_db, "karon", image="lgk_now_72abed19.jpg")
    assert await vocab_media.image_owner(srs_db, card, _PICTURES.same_drawing_other_bytes, langeek=True) is None


async def test_a_held_drawings_fingerprint_is_computed_once_and_kept(srs_db, media_dir):
    _card(srs_db, "karon", image="lgk_now_72abed19.jpg")
    card = _card(srs_db, "egenskap")
    assert _fingerprints(srs_db) == {"lgk_now_72abed19.jpg": None}
    await vocab_media.image_owner(srs_db, card, _PICTURES.other_drawing, langeek=True)
    kept = _fingerprints(srs_db)["lgk_now_72abed19.jpg"]
    assert kept and len(kept) == 640
    (media_dir / "lgk_now_72abed19.jpg").unlink()  # a second read would now fail
    assert await vocab_media.image_owner(srs_db, card, _PICTURES.same_drawing_other_bytes, langeek=True) is not None


async def test_a_held_file_that_is_gone_stays_unfilled_and_is_retried(srs_db, media_dir):
    """A missing file is no verdict: a wrong media dir must not turn the check off for good (review, 12-04)."""
    _card(srs_db, "karon", image="lgk_now_72abed19.jpg")
    held = (media_dir / "lgk_now_72abed19.jpg").read_bytes()
    (media_dir / "lgk_now_72abed19.jpg").unlink()
    card = _card(srs_db, "kasamtangan")
    assert await vocab_media.image_owner(srs_db, card, _PICTURES.same_drawing_other_bytes, langeek=True) is None
    assert _fingerprints(srs_db)["lgk_now_72abed19.jpg"] is None
    (media_dir / "lgk_now_72abed19.jpg").write_bytes(held)
    assert await vocab_media.image_owner(srs_db, card, _PICTURES.same_drawing_other_bytes, langeek=True) is not None


def test_only_a_file_no_decoder_reads_is_recorded_as_unreadable(srs_db, media_dir):
    _card(srs_db, "karon", image="lgk_now_72abed19.jpg", data=b"not a picture")
    assert vocab_media.fill_langeek_fingerprints(srs_db) == vocab_media.FillReport(filled=0, missing=0, unreadable=1)
    assert _fingerprints(srs_db)["lgk_now_72abed19.jpg"] == ""
    assert vocab_media.fill_langeek_fingerprints(srs_db) == vocab_media.FillReport(0, 0, 0), "a verdict is not retried"


async def test_a_candidate_no_decoder_reads_is_held_to_exact_bytes(srs_db, media_dir):
    _card(srs_db, "karon", image="lgk_now_72abed19.jpg")
    card = _card(srs_db, "kasamtangan")
    assert await vocab_media.image_owner(srs_db, card, b"not a picture", langeek=True) is None


async def test_the_add_time_guard_refuses_a_near_copy_and_asks_again(srs_db, media_dir):
    from app.cards.media.pipeline import MediaResult

    holder = _card(srs_db, "karon", image="lgk_now_72abed19.jpg")
    card = _card(srs_db, "kasamtangan")
    first = MediaResult(
        image_bytes=_PICTURES.same_drawing_other_bytes, image_url="https://lgk/currently.jpg", image_source="langeek"
    )
    second = MediaResult(
        image_bytes=_PICTURES.other_drawing, image_url="https://lgk/present.jpg", image_source="langeek"
    )
    used: set[str] = set()

    async def refetch():
        return second

    image, owner = await vocab_media.image_no_other_card_holds(
        srs_db, card, first, used_image_urls=used, refetch=refetch
    )
    assert image is second and owner is None
    assert used == {"https://lgk/currently.jpg"}

    image, owner = await vocab_media.image_no_other_card_holds(
        srs_db, card, first, used_image_urls=set(), refetch=lambda: _const(first)
    )
    assert image is None and owner == holder


async def _const(value):
    return value


async def test_an_add_time_mint_walks_past_a_drawing_another_card_shows(srs_db, media_dir):
    """The real walk, the real check, the real DB: kasamtangan's first sense is karon's drawing."""
    from functools import partial

    import httpx

    from app.cards.media.langeek import _Throttle, search_langeek
    from app.cards.media.pipeline import fetch_card_media

    holder = _card(srs_db, "karon", image="lgk_now_72abed19.jpg")
    card = _card(srs_db, "kasamtangan")
    photos = {
        "https://cdn.langeek.co/1": _PICTURES.same_drawing_other_bytes,
        "https://cdn.langeek.co/2": _PICTURES.other_drawing,
    }
    entry = [
        {
            "entry": "currently",
            "translations": {
                "adverb": [
                    {"id": i, "translation": d, "wordPhoto": {"photo": f"https://cdn.langeek.co/{i}"}}
                    for i, d in ((1, "at the present time"), (2, "happening now"))
                ]
            },
        }
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.example":
            return httpx.Response(200, json=entry if request.url.params["term"] == "currently" else [])
        return httpx.Response(200, content=photos[str(request.url)], headers={"content-type": "image/jpeg"})

    class LLM:
        calls: list[str] = []

        async def complete(self, prompt, **kwargs):
            self.calls.append(kwargs["call_site"])
            return "" if kwargs["call_site"] == "media_terms" else "1 2"

    llm = LLM()

    async def no_tts(*_a, **_k):
        return None

    fetch = partial(
        fetch_card_media,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        forvo_enabled=False,
        _tts_fn=no_tts,
        _langeek_search_fn=partial(
            search_langeek, api_url="https://api.example/word/", throttle=_Throttle(1.0, lambda: 0.0, lambda _s: None)
        ),
    )

    async def query(*_a, **_k):
        return "present time"

    stored = await vocab_media.generate_vocab_media(
        srs_db, card, "kasamtangan", "currently", llm=llm, pixabay_key="k", language_code="ceb",
        _query_fn=query, _fetch_fn=fetch,
    )  # fmt: skip

    assert stored["image"].startswith("lgk_")
    assert (media_dir / stored["image"]).read_bytes() == _PICTURES.other_drawing
    assert holder != card and "image_duplicate_of" not in stored
    # The walk passed the taken drawing itself: no refusal, no second round of model calls.
    assert llm.calls == ["media_terms", "media_sense"]


# ── Pre-warm and single-flight (owner, 2026-12-04: no live path pays the first fill) ──


@pytest.fixture
def ffmpeg_calls(tmp_path, monkeypatch):
    """Count ffmpeg runs with a PATH shim that logs and execs the real binary: no app code is faked."""
    import shutil

    real = shutil.which("ffmpeg")
    log = tmp_path / "ffmpeg.log"
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "ffmpeg").write_text(f'#!/bin/sh\necho run >> "{log}"\nexec "{real}" "$@"\n')
    (shim / "ffmpeg").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim}:{__import__('os').environ['PATH']}")
    return lambda: len(log.read_text().splitlines()) if log.exists() else 0


def test_the_pre_warm_fills_every_held_drawing_once(srs_db, media_dir):
    _card(srs_db, "karon", image="lgk_now_72abed19.jpg")
    _card(srs_db, "vekst", image="lgk_growth_835c13ce.jpg", data=_PICTURES.other_drawing)
    _card(srs_db, "bilde", image="img_picture_bbbb2222.jpg")
    assert vocab_media.fill_langeek_fingerprints(srs_db) == vocab_media.FillReport(filled=2, missing=0, unreadable=0)
    fps = _fingerprints(srs_db)
    assert len(fps["lgk_now_72abed19.jpg"]) == 640 and len(fps["lgk_growth_835c13ce.jpg"]) == 640
    assert fps["img_picture_bbbb2222.jpg"] is None, "a Pixabay photo is never fingerprinted"
    assert vocab_media.fill_langeek_fingerprints(srs_db) == vocab_media.FillReport(0, 0, 0)


def test_the_pre_warm_reads_the_media_dir_it_is_given(srs_db, media_dir, tmp_path):
    _card(srs_db, "karon", image="lgk_now_72abed19.jpg")
    other = tmp_path / "live-media"
    other.mkdir()
    (other / "lgk_now_72abed19.jpg").write_bytes(_PICTURES.other_drawing)
    vocab_media.fill_langeek_fingerprints(srs_db, media_dir=other)
    from app.cards.media.fingerprint import image_fingerprint

    assert _fingerprints(srs_db)["lgk_now_72abed19.jpg"] == image_fingerprint(_PICTURES.other_drawing)


async def test_concurrent_checks_fill_the_held_drawings_once(srs_db, media_dir, ffmpeg_calls):
    """The pre-stage runs 5 fetches at once; each used to fingerprint every NULL row itself."""
    import asyncio

    _card(srs_db, "karon", image="lgk_now_72abed19.jpg")
    _card(srs_db, "vekst", image="lgk_growth_835c13ce.jpg", data=_PICTURES.other_drawing)
    cards = [_card(srs_db, w) for w in ("a", "b", "c")]
    candidate = _PICTURES.same_drawing_other_bytes  # rendered before counting starts
    before = ffmpeg_calls()
    await asyncio.gather(*(vocab_media.image_owner(srs_db, c, candidate, langeek=True) for c in cards))
    # 2 held drawings x 2 runs, once; then each of the 3 candidates x 2 runs.
    assert ffmpeg_calls() - before == 2 * 2 + 3 * 2
