"""Image-update endpoints: replace a card's TT-side image via a LanGeek or
Pixabay pick, pasted URL, file upload, or remove."""

from __future__ import annotations

import hashlib
import logging
from functools import partial
from typing import Annotated
from urllib.parse import urlparse

import anyio
import httpx
from fastapi import APIRouter, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel

from app.api import app_state
from app.api.models import (
    ImageCandidatesResponse,
    ImageItemResponse,
    LangeekCandidatesResponse,
    PictureBandLines,
    PictureBandPreview,
    PictureBandResponse,
)
from app.cards.banded_picture import banded_svg, is_banded
from app.cards.media import pixabay as _pixabay_mod
from app.cards.media.langeek import langeek_term, search_langeek
from app.cards.media.pixabay import PixabaySearch
from app.cards.media.query_llm import IMAGE_QUERY_MODEL_VERSION
from app.cards.media.vocab_media import (
    _drop_image_rows,
    put_band,
    read_picture,
    replace_item_image,
    take_off_band,
)
from app.cards.picture_band import adapt_examples, band_lines, card_examples, check_line
from app.config import settings
from app.languages import card_surface_variants, get_language

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/srs", tags=["srs-images"])

_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
_DOWNLOAD_TIMEOUT = 15.0

_IMAGE_MAGIC = {
    b"\xff\xd8\xff": "jpg",
    b"\x89PNG\r\n\x1a\n": "png",
    b"RIFF": "webp",  # RIFF....WEBP
    b"GIF87a": "gif",
    b"GIF89a": "gif",
}


def _sniff_ext(data: bytes) -> str | None:
    """Return file extension from magic bytes, or None if not a recognised image."""
    for sig, ext in _IMAGE_MAGIC.items():
        if data[: len(sig)] == sig:
            if ext == "webp" and data[8:12] != b"WEBP":
                continue
            return ext
    return None


def _validate_image_bytes(data: bytes) -> str:
    """Validate image bytes via magic-byte sniff, return ext. Raises ValueError."""
    ext = _sniff_ext(data)
    if ext is None:
        raise ValueError("not a recognised image")
    return ext


def _resolve_item(db, item_id: int):
    """Resolve item or raise 404/409."""
    result = db.get_collocation_by_id(item_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Item not found")
    coll_id, item, lang = result
    if item.syntactic_unit.card_type == "cloze":
        raise HTTPException(status_code=409, detail="Cloze cards have no image field")
    return coll_id, item, lang


def _item_response(db, coll_id: int, item, *, shared_with: int | None = None, suspended: int | None = None) -> dict:
    img = db.get_image_filename(coll_id)
    return {
        "id": coll_id,
        "text": item.syntactic_unit.text,
        "translation": item.syntactic_unit.translation,
        "card_type": item.syntactic_unit.card_type,
        "image_url": f"/api/srs/media/{img}" if img else None,
        "shared_with": _card_ref(db, shared_with),
        "production_suspended": _card_ref(db, suspended),
    }


def _card_ref(db, coll_id: int | None) -> dict | None:
    if coll_id is None:
        return None
    _id, other, _lang = db.get_collocation_by_id(coll_id)
    return {"id": coll_id, "text": other.syntactic_unit.text}


def _store_picture(db, coll_id: int, item, image_bytes: bytes, ext: str, *, same_meaning: bool, source=None) -> dict:
    """Store a picked picture, unless another card shows it and the learner has not said they mean the same.

    The editor asks the design's question (tunatale-fau0.5, design
    same-answer-words § Keeping new pairs from forming). Without
    ``same_meaning`` a picture another card holds is refused with 409
    ``picture_shown`` naming that card, and nothing is written: a different use
    needs a different picture. With it, the picture is stored and the pair is
    recorded through ``record_same_meaning``, which suspends one production card.
    The automatic paths still refuse outright (``image_no_other_card_holds``).
    """
    owner = db.image_digest_owner(hashlib.sha256(image_bytes).hexdigest(), exclude_collocation_id=coll_id)
    if owner is not None and not same_meaning:
        raise HTTPException(status_code=409, detail={"code": "picture_shown", "shared_with": _card_ref(db, owner)})
    band = db.get_picture_band(coll_id)
    filename = replace_item_image(db, coll_id, item.syntactic_unit.translation, image_bytes, ext, source=source)
    if band is not None and band[1] is not None:
        put_band(db, coll_id, filename, band[1])  # the line is the word's, so it moves to the new picture
    suspended = db.record_same_meaning(coll_id, owner) if owner is not None else None
    return _item_response(db, coll_id, item, shared_with=owner, suspended=suspended)


@router.get("/items/{item_id}/image/candidates", response_model=ImageCandidatesResponse)
async def get_image_candidates(
    item_id: int,
    request: Request,
    q: Annotated[str | None, Query()] = None,
):
    db = request.state.srs_db
    coll_id, item, _lang = _resolve_item(db, item_id)

    if not settings.pixabay_api_key:
        raise HTTPException(status_code=409, detail="Pixabay API key not configured")

    query = q
    if query is None:
        cached = db.get_image_query(
            item.syntactic_unit.text,
            item.syntactic_unit.translation,
            IMAGE_QUERY_MODEL_VERSION,
        )
        query = cached if cached is not None else item.syntactic_unit.translation

    search_result: PixabaySearch = await anyio.to_thread.run_sync(
        partial(_pixabay_mod.search_pixabay, query, api_key=settings.pixabay_api_key),
    )

    candidates = []
    for hit in search_result.hits[:24]:
        candidates.append(
            {
                "preview_url": hit.get("previewURL", ""),
                "webformat_url": hit.get("webformatURL", ""),
                "tags": hit.get("tags", ""),
                "width": hit.get("imageWidth", 0),
                "height": hit.get("imageHeight", 0),
                "likes": hit.get("likes", 0),
            }
        )

    return {
        "query": query,
        "status": search_result.status,
        "candidates": candidates,
    }


@router.get("/items/{item_id}/image/langeek", response_model=LangeekCandidatesResponse)
async def get_langeek_candidates(
    item_id: int,
    request: Request,
    q: Annotated[str | None, Query()] = None,
):
    """Every illustrated sense LanGeek has for the card's gloss, or for *q* (tunatale-iiwm.3).

    The learner picks the sense, so all are offered with their definitions and
    no model is asked; the pick is stored through PUT /image like any URL.
    """
    db = request.state.srs_db
    _coll_id, item, _lang = _resolve_item(db, item_id)
    term = " ".join(q.split()).casefold() if q else langeek_term(item.syntactic_unit.translation)
    if not term:
        return {"term": "", "status": "no_results", "senses": []}
    found = await anyio.to_thread.run_sync(partial(search_langeek, term))
    return {"term": term, "status": found.status, "senses": [s._asdict() for s in found.senses]}


#: The host LanGeek serves its illustrations from: a pick from there is stored
#: as LanGeek's (lgk_*), so it can be found again if their terms change.
_LANGEEK_IMAGE_HOST = "cdn.langeek.co"


class _UrlBody(BaseModel):
    url: str


async def _download_image(url: str) -> bytes:
    """GET ``url`` with redirects off and a hard size cap. httpx transport errors propagate."""
    data = bytearray()
    async with (
        httpx.AsyncClient(follow_redirects=False, timeout=_DOWNLOAD_TIMEOUT) as client,
        client.stream("GET", url) as resp,
    ):
        if resp.is_redirect or (300 <= resp.status_code < 400):
            raise HTTPException(status_code=422, detail="URL redirected; provide a direct image link")
        if resp.status_code >= 400:
            raise HTTPException(
                status_code=422,
                detail=f"Could not fetch image (HTTP {resp.status_code})",
            )
        async for chunk in resp.aiter_bytes():
            data += chunk
            if len(data) > _MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=422, detail="Image exceeds 10 MB limit")
    return bytes(data)


@router.put("/items/{item_id}/image", response_model=ImageItemResponse)
async def put_image_from_url(
    item_id: int,
    body: _UrlBody,
    request: Request,
    same_meaning: Annotated[bool, Query()] = False,
):
    db = request.state.srs_db
    coll_id, item, _lang = _resolve_item(db, item_id)

    parsed = urlparse(body.url)
    if parsed.scheme not in ("http", "https"):
        raise HTTPException(status_code=422, detail="URL scheme must be http or https")

    # Trust boundary: user-controlled URL fetched server-side. Redirects are
    # disabled (no redirect pivot) and the body is streamed with a hard cap so
    # an oversized URL can't buffer an unbounded amount into memory. Loopback /
    # private / LAN targets are intentionally NOT blocked: TunaTale is a
    # single-user localhost tool and pasting an image URL from your own local /
    # LAN server is a supported workflow (see tests/card-image.spec.ts). The
    # SSRF-to-localhost vector is accepted at this trust boundary.
    try:
        image_bytes = await _download_image(body.url)
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=504,
            detail=f"{parsed.hostname} timed out after {_DOWNLOAD_TIMEOUT:.0f}s; try again",
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Could not reach {parsed.hostname} ({type(exc).__name__})",
        ) from exc

    ext = _sniff_ext(image_bytes)
    if ext is None:
        raise HTTPException(status_code=422, detail="Content is not an image")

    source = "langeek" if parsed.hostname == _LANGEEK_IMAGE_HOST else None
    return _store_picture(db, coll_id, item, image_bytes, ext, same_meaning=same_meaning, source=source)


@router.put("/items/{item_id}/image/upload", response_model=ImageItemResponse)
async def put_image_upload(
    item_id: int,
    request: Request,
    file: UploadFile,
    same_meaning: Annotated[bool, Query()] = False,
):
    db = request.state.srs_db
    coll_id, item, _lang = _resolve_item(db, item_id)

    contents = await file.read()
    if len(contents) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=422, detail="Image exceeds 10 MB limit")

    try:
        ext = _validate_image_bytes(contents)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Content is not an image") from exc
    return _store_picture(db, coll_id, item, contents, ext, same_meaning=same_meaning)


@router.delete("/items/{item_id}/image", response_model=ImageItemResponse)
async def delete_image(
    item_id: int,
    request: Request,
):
    db = request.state.srs_db
    coll_id, item, _lang = _resolve_item(db, item_id)

    _drop_image_rows(db, coll_id, "image")
    db.add_dirty_field_by_id(coll_id, "image")

    return _item_response(db, coll_id, item)


# -- the sentence band under a picture (tunatale-fau0.7) ------------------------


class _BandBody(BaseModel):
    line: str


def _words(item, lang: str) -> list[str]:
    """Every spelling of the card's word: a line may print none, and blanks one."""
    text = item.syntactic_unit.text
    return list(dict.fromkeys([text, *card_surface_variants(lang, text)]))


def _band_base(db, coll_id: int) -> str:
    """The file of the card's own picture, under any band. 409 when there is none to draw on."""
    band = db.get_picture_band(coll_id)
    if band is None:
        raise HTTPException(status_code=409, detail="The card has no picture")
    if is_banded(band[0]):
        # A TT database restored from before the band: Anki handed the banded file back, and
        # the photo under it is not known. A second line would be drawn below the first.
        raise HTTPException(
            status_code=409,
            detail="The picture already has a line that TunaTale did not keep a record of. Choose a new picture first.",
        )
    return band[0]


def _missing_picture(filename: str) -> HTTPException:
    return HTTPException(status_code=409, detail=f"The picture file {filename} is missing")


@router.get("/items/{item_id}/image/band", response_model=PictureBandResponse)
async def get_picture_band(item_id: int, request: Request):
    """The line under the card's picture, and the lines its dictionary examples give as they stand."""
    db = request.state.srs_db
    coll_id, item, lang = _resolve_item(db, item_id)
    examples = card_examples(item.syntactic_unit.extras)
    band = db.get_picture_band(coll_id)
    return {
        "line": band[1] if band is not None else None,
        "suggestions": [b._asdict() for b in band_lines(_words(item, lang), examples)],
        "adaptable": bool(examples),
    }


@router.post("/items/{item_id}/image/band/adapt", response_model=PictureBandLines)
async def adapt_picture_band(item_id: int, request: Request):
    """The card's examples shortened, or reworded to say the base form. One model call, on the learner's tap."""
    coll_id, item, lang = _resolve_item(request.state.srs_db, item_id)
    llm = app_state.llm(request)
    if llm is None:
        raise HTTPException(status_code=503, detail="No language model is configured")
    unit = item.syntactic_unit
    lines = await adapt_examples(
        _words(item, lang), unit.translation, get_language(lang).name, card_examples(unit.extras), llm
    )
    return {"suggestions": [b._asdict() for b in lines]}


@router.post("/items/{item_id}/image/band/preview", response_model=PictureBandPreview)
async def preview_picture_band(item_id: int, body: _BandBody, request: Request):
    """The file a save would write, or what is wrong with the line. Writes nothing."""
    db = request.state.srs_db
    coll_id, item, lang = _resolve_item(db, item_id)
    base = _band_base(db, coll_id)
    line = body.line.strip()
    problem = check_line(line, _words(item, lang))
    if problem is not None:
        return {"svg": None, "problem": problem}
    try:
        return {"svg": banded_svg(read_picture(base), base, line).decode(), "problem": None}
    except FileNotFoundError as exc:
        raise _missing_picture(base) from exc


@router.put("/items/{item_id}/image/band", response_model=ImageItemResponse)
async def put_picture_band(item_id: int, body: _BandBody, request: Request):
    db = request.state.srs_db
    coll_id, item, lang = _resolve_item(db, item_id)
    base = _band_base(db, coll_id)
    line = body.line.strip()
    problem = check_line(line, _words(item, lang))
    if problem is not None:
        raise HTTPException(status_code=422, detail=problem)
    try:
        put_band(db, coll_id, base, line)
    except FileNotFoundError as exc:
        raise _missing_picture(base) from exc
    return _item_response(db, coll_id, item)


@router.delete("/items/{item_id}/image/band", response_model=ImageItemResponse)
async def delete_picture_band(item_id: int, request: Request):
    db = request.state.srs_db
    coll_id, item, _lang = _resolve_item(db, item_id)
    band = db.get_picture_band(coll_id)
    if band is not None and band[1] is not None:
        try:
            take_off_band(db, coll_id, band[0])
        except FileNotFoundError as exc:
            raise _missing_picture(band[0]) from exc
    return _item_response(db, coll_id, item)
