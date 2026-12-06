"""GET /api/ui-catalog: the active language's UI labels (tunatale-xqqz.2).

The plugin's ``ui_catalog.json`` carries each label's text and the citation of
every word in it. Only the text is served: the frontend has no reader for the
citations, which exist for the gate (tests/test_ui_catalog.py).
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from fastapi import APIRouter, Request

from app.api.models import UiCatalogResponse, UiSwitchedResponse
from app.languages import get_disambig_pos_keyed, get_ui_catalog_path
from app.srs.ui_switch import switched_keys

router = APIRouter()

# A language with no catalog: nothing to switch, so English plural rules apply.
_EMPTY = UiCatalogResponse(locale="en", messages={})


@cache
def _raw(path: Path) -> dict:
    """The catalog file at *path*, citations included, parsed once per process (it is static data)."""
    return json.loads(path.read_text(encoding="utf-8"))


@cache
def _load(path: Path) -> UiCatalogResponse:
    """The catalog's text only."""
    raw = _raw(path)
    messages = {key: entry["text"] for key, entry in raw["messages"].items()}
    return UiCatalogResponse.model_validate({"locale": raw["locale"], "messages": messages})


@router.get("/api/ui-catalog", response_model=UiCatalogResponse)
async def get_ui_catalog(request: Request):
    """The active language's labels, or an empty catalog when it registers none."""
    path = get_ui_catalog_path(request.state.language_code)
    return _EMPTY if path is None else _load(path)


@router.get("/api/ui-catalog/switched", response_model=UiSwitchedResponse)
async def get_ui_switched(request: Request):
    """The keys whose words the learner knows (tunatale-xqqz.4); none for a language with no catalog.

    A read that writes: it records words that reached the switch line and forgets
    those reset since (``ui_word_latch``), like ``unbury_if_needed`` on the queue reads.
    The frontend calls it on init, after a sync, a grade, a reset or a delete, and
    when the page is shown again.
    """
    path = get_ui_catalog_path(request.state.language_code)
    if path is None:
        return UiSwitchedResponse(keys=[])
    code = request.state.language_code
    keys = switched_keys(request.state.srs_db, _raw(path), pos_keyed=get_disambig_pos_keyed(code))
    return UiSwitchedResponse(keys=sorted(keys))
