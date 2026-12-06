"""The lesson plan the Grade page reads, as the retired listen preview served it (tunatale-5i1p.16).

``GET .../listen-preview`` retired with Mark as Listened, but the read behind it,
``srs.py::_build_listen_plan``, still computes what Grade's New cards tab offers
and what a Save creates. The preview's tests pinned that read through the route's
JSON, which was exactly ``{"candidates": plan.candidates, "affix_cards":
plan.affix_cards}``. ``plan_view`` returns the same two lists from the same calls,
so those tests keep their oracles unchanged.
"""

from __future__ import annotations

from fastapi.encoders import jsonable_encoder

from app.api.srs import _analyze_lesson_words, _build_listen_plan
from app.main import app

# The retired ``ListenPreviewCandidate`` model's defaults: the route's JSON carried
# every one of these on every row, filled in where the plan's dict left it out.
_ROW_DEFAULTS = {
    "lemma": None,
    "deferred_reason": None,
    "well_known": False,
    "production_unpractised": False,
    "will_create": True,
    "due_at": None,
    "understand_band": None,
    "produce_band": None,
    "understand_stability": None,
    "produce_stability": None,
}


def plan_view(content_id: str = "lesson-1") -> dict:
    """``{"candidates": [...], "affix_cards": [...]}`` for *content_id*, read from ``app.state``.

    The same two calls the preview route made, in the same order and with no
    unbury pass (the Grade routes add one; the preview never did), encoded the
    way the route encoded its response (dates as ISO strings, tuples as lists,
    the response model's defaults filled in).
    """
    store, db = app.state.content_store, app.state.srs_db
    lesson = store.get_readable_content(content_id)
    assert lesson is not None, f"no readable content {content_id!r}"
    words = _analyze_lesson_words(lesson, db)
    plan = _build_listen_plan(db, store, lesson, content_id, words)
    rows = [{**_ROW_DEFAULTS, **row} for row in plan.candidates]
    return jsonable_encoder({"candidates": rows, "affix_cards": plan.affix_cards})
