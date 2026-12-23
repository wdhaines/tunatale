"""Spatial-word pictures: a box, a ball, and the relation between them.

**A photo search does its worst work on this word class.** Asked for "under" it
returns a photograph of a ball and a box that share no relation at all — and the
relation *is* the content of the word. A picture is a poor fit for a preposition
the way five dots are a poor fit for "alas singko": true of nothing that was
asked. So these concepts get a picture that is **drawn**, and that is the whole
case rather than a preference. In a render the relation is in the coordinates,
so "the ball is on the box" is a number a test reads off the SVG and compares
with a table — where in a photograph it is a judgement about pixels that nobody
can check, and so is not a test at all. Same argument, one word class down, as
``app.cards.number_scenes``: the pictures look like diagrams, and the cost of
that was accepted for the number work too.

**One visual convention for every concept**, so a learner meets the same
two objects every time and only the relation changes: a **box** (the reference
object), a **ball** (the thing that is somewhere relative to it), an **arrow**
for the four direction words, and a **highlight band** for the two that name a
part of the box rather than a place. Nothing is labelled: a printed "under"
would let the card be answered by reading it, which is the one thing a picture
on a vocabulary card must not do.

**The y axis grows downward**, and that is where this file could have gone
quietly wrong. Up/down, on/under and above/under are three pairs of concepts
that differ only in the sign of a difference, so a mirrored render passes every
test that checks a symmetric member and fails the language. The four direction
concepts are therefore drawn as exact reflections of each other about the
picture's centre, and the pairs are asserted from the markup in both directions.

**The palette is shared with the counting pictures** — background, ball and box
fill imported rather than redeclared, so all of them read as one deck — plus two
colours new here. The box outline is deliberately *not* ``number_image``'s
``_ROD_STROKE``: that is 2.26:1 against the background, which is the exact
"present but invisible" failure the number work already paid for, where the
coin labels were drawn in a colour every structural test approved. Contrast is
therefore a property here and not a style note: the tests recompute the WCAG
ratio of every colour pair present in each picture off the fills and strokes
that picture actually carries, and hold it to the figures measured before this
was written.

Nothing here is per-language. The concept ids are the *picture's* key, and a
language's own words are mapped onto them by the caller — which is where the
language lives, and what keeps this module clear of one.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from app.cards.number_image import _BG, _DOT_FILL, _ROD_FILL
from app.cards.sentence_band import FRAME_BAND, frame_band

#: The concepts this module knows how to draw, and the only ones: an id outside
#: this list is refused rather than approximated, because a picture that is
#: almost the right relation teaches the wrong one.
SPATIAL_CONCEPTS: tuple[str, ...] = (
    "up",
    "down",
    "left",
    "right",
    "in",
    "out",
    "on",
    "under",
    "above",
    "between",
    "beside",
    "in_front",
    "behind",
    "top",
    "bottom",
    # Norwegian separates GOING somewhere (inn, ut, opp, ned) from BEING there
    # (inni, ute, oppe, nede), and has boundary (innenfor, utenfor) and slope
    # (nedenfor, ovenfor) words; with fifteen concepts six groups of its words
    # shared one picture ("inn and innenfor are identical", the user, 2026-09-29).
    # These eight give each its own, chosen by eye from drafts (tunatale-fsyd).
    "into",
    "within",
    "outside_of",
    "outdoors",
    "up_there",
    "down_there",
    "further_down",
    "further_up",
    # Two more parts of the box, beside top and bottom: Cebuano kilid ("side")
    # shared tupad's `beside` and tunga ("middle") shared taliwala's `between`
    # (the user's eye, 2026-09-29).
    "side",
    "middle",
    # A place in a LINE, not a place by a box: Norwegian først and sist had
    # photographs (the user, 2026-10-06: "first and last are good candidates").
    "first",
    "last",
    # Movement relative to a PLACE: Cebuano gikan ("from") and padulong
    # ("toward") had been clozes by their ADP tag until the user ruled that a
    # picturable root is a picture card (2026-10-14). A flag stands for the place;
    # the house draft lost because a ball beside a house is already `outdoors`.
    "from",
    "toward",
    # Distance from the people talking, which Cebuano marks four ways (Wolff):
    # near you and me (kini / dinhi), near me but not you (kiri / diri), near
    # you (kana / diha), far from us both (kadto / didto). A THING word draws the
    # ball, a PLACE word the flag. The user chose floor zones over bare
    # positions from mockups and kept all four distances (2026-10-14).
    "this_both",
    "this_mine",
    "that_yours",
    "that_far",
    "here_both",
    "here_mine",
    "there_yours",
    "there_far",
    # GOING there: the place's picture with an arrow to it. Norwegian hit and dit shared
    # her and der's drawings until the owner asked for a motion arrow (2026-12-22).
    "to_here_both",
    "to_there_far",
    # BEING there, Cebuano's existential (Wolff: nía "is here, where you and I
    # are", túa "is there, far away"): someone present, drawn as a lit person at
    # that distance, which is neither the thing (ball) nor the place (flag) the
    # eight above draw (the user, 2026-10-18).
    "is_here_both",
    "is_there_far",
    # naa (Wolff anáa {1} "be there, near you"), drawn at your distance (the
    # user, 2026-10-22, over keeping its photo).
    "is_there_yours",
    # Past/future/existential with time and genitive possessive forms (tunatale-tofg.5).
    "is_here_mine",
    "was_here_mine",
    "was_here_both",
    "was_there_yours",
    "was_there_far",
    "will_be_here_mine",
    "will_be_here_both",
    "will_be_there_yours",
    "will_be_there_far",
    "of_this_mine",
    "of_this_both",
    "of_that_yours",
    "of_that_far",
    # ASKING where: Cebuano splits "where" by time (Wolff 2 A 2: hain is, diin was, asa
    # is going), and asa and diin shared one photograph. A signpost with a question mark
    # is the place nobody knows; the person and the clock are the rows' above. The owner
    # chose the person over the ball from drafts (2026-12-22, tunatale-fau0.8).
    "where_is",
    "where_was",
    "where_to",
)

#: The box outline, and every structural line with it. Chosen over the counting
#: picture's ``_ROD_STROKE`` because that one is 2.26:1 on the background: an
#: outline you cannot see is not an outline, and the test suite cannot tell.
_BOX_STROKE = "#6b7f9c"
#: Arrows and highlight bands. Drawn on the background *and* over the box fill
#: in several concepts, so both of those pairs are measured and asserted.
_ACCENT = "#b8572f"

# ── One frame for every concept ─────────────────────────────────────────────
# A near-square picture: the card scales an image to its width, so anything much
# wider than tall shrinks the very relation the card is about. Twenty units of
# margin all round, and the ground line 20 above the bottom edge, so nothing is
# ever drawn to the boundary.

_W = 260
_H = 220
_MARGIN = 20
_G = 200  # the ground line's y, in every concept

#: The ball. One radius of clearance from anything it must not touch, which is
#: what makes `on` (no gap) distinguishable from `above` (a full radius of air).
_BALL_R = 22

#: How far the arrow's tip sits from the ball's centre: one radius plus a hair,
#: so the tip lands against the ball's edge instead of under it.
_ARROW_TIP = 24
#: The shaft's length. The tests hold it at 3 * _BALL_R = 66 — a shaft shorter
#: than three ball widths reads as a tick, not as a direction.
_SHAFT = 72
_ARROW_HEAD_LEN = 18
_ARROW_HEAD_HALF = 12

#: The solid block: on the ground, its bottom at :data:`_G`, so every concept
#: that has one starts from the same object and differs only in the ball.
_BLOCK_W = 90
_BLOCK_H = 70
_BLOCK_Y = _G - _BLOCK_H  # 130

#: `under`'s table: a slab raised off the ground with room for the ball to stand
#: underneath it, which is the only way "under" differs from "beside".
_SLAB_H = 20
_SLAB_Y = 90
_SLAB_W = 140
_LEG_INSET = 10

#: The band on `top` and `bottom`, kept to a third of the block's height so it
#: reads as a band on the block rather than as a second block.
_BAND_H = 30
_BLOCK_TALL_H = 100  # `top` and `bottom`'s block, so _BAND_H <= h / 3 holds
_BLOCK_TALL_Y = _G - _BLOCK_TALL_H

#: Centres for the four direction concepts. Each pair is an exact reflection
#: about the picture's middle, so no pair can drift out of symmetry — the
#: failure that would mirror "up" into "down" while leaving "left" correct.
_CX = 130.0
_MID = 100.0
_HIGH = 70.0  # `up`'s ball, high in the frame
_LOW = 130.0  # `down`'s ball: _MID mirrored
_SIDE = 60.0  # how far left/right of centre those two balls sit


def _n(value: float) -> str:
    """Format a coordinate, trimmed so the markup carries no ``48.000000``."""
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _ground() -> str:
    """The floor every concept stands on, horizontal by construction."""
    return (
        f'<line class="ground" x1="{_MARGIN}" y1="{_G}" x2="{_W - _MARGIN}" y2="{_G}" '
        f'stroke="{_BOX_STROKE}" stroke-width="5" stroke-linecap="round"/>'
    )


def _ball(cx: float, cy: float) -> str:
    return f'<circle class="ball" cx="{_n(cx)}" cy="{_n(cy)}" r="{_BALL_R}" fill="{_DOT_FILL}"/>'


def _block(
    x: float,
    y: float,
    width: float,
    height: float,
    *,
    table: bool = False,
    band: float | None = None,
    open_top: bool = False,
    side_band: bool = False,
) -> str:
    """The reference object: one body, plus whatever else the concept hangs on it.

    Document order is the spec, not a detail. The body comes first so the legs
    and the band that follow are painted OVER it, and the caller chooses whether
    the ball or the whole block is emitted last — which for ``in_front`` and
    ``behind`` is the only thing in the markup that says which is in front.

    ``table`` adds the two legs that make a raised slab a table; ``band`` is the
    band's top edge, for the two concepts that name a part of the box rather
    than a place by it.

    ``open_top`` draws a container instead of a block: the body keeps its fill
    but loses its outline, and a ``rim`` polyline outlines the two sides and the
    floor — no top edge. That missing edge is the whole of what ``in`` says and
    ``in_front`` does not (a ball inside a CLOSED box reads as a ball in front of
    it; found by eye on 2026-09-28, with every predicate green).
    """
    stroke = "none" if open_top else _BOX_STROKE
    parts = [
        f'<rect class="box-body" x="{_n(x)}" y="{_n(y)}" width="{_n(width)}" height="{_n(height)}" '
        f'rx="{0 if open_top else 6}" fill="{_ROD_FILL}" stroke="{stroke}" stroke-width="3"/>'
    ]
    if open_top:
        rim = f"{_n(x)},{_n(y)} {_n(x)},{_n(y + height)} {_n(x + width)},{_n(y + height)} {_n(x + width)},{_n(y)}"
        parts.append(
            f'<polyline class="rim" points="{rim}" fill="none" stroke="{_BOX_STROKE}" '
            f'stroke-width="3" stroke-linejoin="round" stroke-linecap="round"/>'
        )
    if table:
        for leg in (x + _LEG_INSET, x + width - _LEG_INSET):
            parts.append(
                f'<line class="leg" x1="{_n(leg)}" y1="{_n(y + height)}" x2="{_n(leg)}" y2="{_G}" '
                f'stroke="{_BOX_STROKE}" stroke-width="6" stroke-linecap="round"/>'
            )
    if band is not None:
        parts.append(
            f'<rect class="highlight" x="{_n(x)}" y="{_n(band)}" width="{_n(width)}" height="{_BAND_H}" fill="{_ACCENT}"/>'
        )
    if side_band:
        parts.append(
            f'<rect class="highlight" x="{_n(x + width - _BAND_H)}" y="{_n(y)}" width="{_BAND_H}" '
            f'height="{_n(height)}" fill="{_ACCENT}"/>'
        )
    return f'<g class="box">{"".join(parts)}</g>'


def _arrow(x1: float, y1: float, x2: float, y2: float) -> str:
    """A shaft from tail ``(x1, y1)`` to a head whose TIP is at ``(x2, y2)``.

    The tip is the head's position, so the arrow's direction is exactly
    ``(x2 - x1, y2 - y1)`` — the number the tests read, and the one that would be
    wrong if the tip were the head's centre.
    """
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy)
    ux, uy = dx / length, dy / length
    base_x, base_y = x2 - _ARROW_HEAD_LEN * ux, y2 - _ARROW_HEAD_LEN * uy
    left_x, left_y = base_x - uy * _ARROW_HEAD_HALF, base_y + ux * _ARROW_HEAD_HALF
    right_x, right_y = base_x + uy * _ARROW_HEAD_HALF, base_y - ux * _ARROW_HEAD_HALF
    return (
        '<g class="arrow">'
        f'<line class="shaft" x1="{_n(x1)}" y1="{_n(y1)}" x2="{_n(x2)}" y2="{_n(y2)}" '
        f'stroke="{_ACCENT}" stroke-width="6" stroke-linecap="round"/>'
        f'<polygon class="head" points="{_n(left_x)},{_n(left_y)} {_n(x2)},{_n(y2)} {_n(right_x)},{_n(right_y)}" '
        f'fill="{_ACCENT}"/>'
        "</g>"
    )


# ── The four directions ─────────────────────────────────────────────────────
# No box in any of them: a word that names a movement has nothing to be relative
# to, so an arrow and a ball is all the picture can honestly carry.


def _up() -> list[str]:
    """The ball up in the frame, with a shaft rising to it from below."""
    tip = _HIGH + _ARROW_TIP
    return [_ball(_CX, _HIGH), _arrow(_CX, tip + _SHAFT, _CX, tip)]


def _down() -> list[str]:
    """:func:`_up` reflected, the ball floating clear of the ground it is heading for."""
    tip = _LOW - _ARROW_TIP
    return [_ball(_CX, _LOW), _arrow(_CX, tip - _SHAFT, _CX, tip)]


def _left() -> list[str]:
    tip = _CX - _SIDE + _ARROW_TIP
    return [_ball(_CX - _SIDE, _MID), _arrow(tip + _SHAFT, _MID, tip, _MID)]


def _right() -> list[str]:
    tip = _CX + _SIDE - _ARROW_TIP
    return [_ball(_CX + _SIDE, _MID), _arrow(tip - _SHAFT, _MID, tip, _MID)]


# ── The ball against a box ──────────────────────────────────────────────────


def _in() -> list[str]:
    """The ball wholly inside an OPEN container, low down, with air on all sides.

    Two cues, and it needs both: containment keeps it out of ``in_front`` by
    the predicates, and the open top keeps it out by eye — a ball drawn inside
    a closed box looks like a ball in front of one.
    """
    return [
        _block(_CX - _BLOCK_W / 2, _BLOCK_Y, _BLOCK_W, _BLOCK_H, open_top=True),
        _ball(_CX, _G - _BALL_R - 4.0),
    ]


def _out() -> list[str]:
    """The ball out on the ground, and the arrow that gets it there from inside."""
    block_x, block_y = 30.0, _BLOCK_Y
    return [
        _block(block_x, block_y, _BLOCK_W, _BLOCK_H),
        # The tail starts INSIDE the body and points at the ball, so the picture
        # shows the relation leaving the box rather than merely standing near it.
        _arrow(block_x + _BLOCK_W / 2, _G - _BALL_R, 150.0, _G - _BALL_R),
        _ball(190.0, _G - _BALL_R),
    ]


def _on() -> list[str]:
    """The ball's underside on the box's top edge: touching, with no gap at all.

    The one ball that also breaks the ground line's frame — it is drawn above the
    box, and the box is drawn on the ground, so "on" is legible as contact.
    """
    block_x = _CX - _BLOCK_W / 2
    return [_block(block_x, _BLOCK_Y, _BLOCK_W, _BLOCK_H), _ball(_CX, _BLOCK_Y - _BALL_R)]


def _under() -> list[str]:
    """A table, and the ball standing on the ground beneath its slab.

    The legs are what make the position mean "under": without them a raised slab
    is a box in mid-air, and with them the ball is visibly *inside* the table's
    footprint. They are inset far enough that the ball clears both, and that
    clearance is asserted — a leg crossing the ball would read as the ball being
    caught rather than under.
    """
    return [
        _block(_CX - _SLAB_W / 2, _SLAB_Y, _SLAB_W, _SLAB_H, table=True),
        _ball(_CX, _G - _BALL_R),
    ]


def _above() -> list[str]:
    """The ball floating, a full radius clear of the box's top.

    The gap is the whole point: one radius of air is what a person reads as
    "above" rather than "on", so it is drawn with a margin on top of that radius
    and asserted as at least one.
    """
    height = 50.0
    block_y = _G - height
    return [
        _block(_CX - _BLOCK_W / 2, block_y, _BLOCK_W, height),
        _ball(_CX, block_y - 2 * _BALL_R - 8.0),
    ]


def _between() -> list[str]:
    """Two blocks of one height, and the ball in the gap with air on both sides."""
    width = 70.0
    return [
        _block(20.0, _BLOCK_Y, width, _BLOCK_H),
        _block(_W - _MARGIN - width, _BLOCK_Y, width, _BLOCK_H),
        _ball(_CX, _G - _BALL_R),
    ]


def _beside() -> list[str]:
    """The ball on the ground, a ball's width clear of the block's side."""
    return [
        _block(30.0, _BLOCK_Y, _BLOCK_W, _BLOCK_H),
        _ball(160.0, _G - _BALL_R),
    ]


def _in_front() -> list[str]:
    """The ball painted OVER the block, and crossing its edge.

    Depth has to be drawn somehow, and with opaque fills the only honest cue is
    which shape occludes which: the ball here covers part of the block's face,
    so it is the nearer of the two. It also crosses the block's left edge, so the
    pair reads as two objects sharing space rather than one inside the other —
    which is what tells it apart from ``in``.
    """
    block_x = _CX - _BLOCK_W / 2
    return [_block(block_x, _BLOCK_Y, _BLOCK_W, _BLOCK_H), _ball(block_x + 15.0, _BLOCK_Y + 42.0)]


def _behind() -> list[str]:
    """:func:`_in_front` with the paint order reversed, and the ball higher.

    Painted FIRST, so the block covers it; and high enough that a crescent of
    ball still shows above the block's top edge, or the ball would be invisible
    and the picture would carry no evidence of the claim at all.
    """
    block_x = _CX - _BLOCK_W / 2
    return [_ball(_CX, _BLOCK_Y - 5.0), _block(block_x, _BLOCK_Y, _BLOCK_W, _BLOCK_H)]


def _top() -> list[str]:
    """The band hard against the block's top edge, full width, a third its height.

    No ball: with nothing to place, the band's position against the block IS the
    answer, and a third of the height keeps it a band rather than a second block.
    """
    return [_block(_CX - _BLOCK_W / 2, _BLOCK_TALL_Y, _BLOCK_W, _BLOCK_TALL_H, band=_BLOCK_TALL_Y)]


def _bottom() -> list[str]:
    """:func:`_top` reflected: the band hard against the block's bottom edge."""
    return [_block(_CX - _BLOCK_W / 2, _BLOCK_TALL_Y, _BLOCK_W, _BLOCK_TALL_H, band=_G - _BAND_H)]


# ── Going and being there, boundaries and slopes (tunatale-fsyd) ──────────────
# The eight concepts that give Norwegian's going/being, boundary and slope words
# a picture each. The same box, ball, arrow and palette, plus four props that
# carry the relation the box alone cannot: a dashed boundary (an area, not a
# container), a roof (a house: "outdoors"), a ladder (a climb, so a ledge's top
# and foot read as up there and down there rather than `on` and `beside`), and
# steps with a marker (further up or down than a reference point).

_LEDGE_X = 140.0
_LEDGE_W = 90.0
_LEDGE_H = 120.0
_RAILS = (95.0, 125.0)
_RUNG_GAP = 22

_STEP_X0 = 35.0
_STEP_W = 63.0
_STEP_RISE = 42.0


def _boundary(x: float, width: float, top: float) -> str:
    """A fenced area seen from the side: a dashed outline standing on the ground."""
    return (
        f'<rect class="boundary" x="{_n(x)}" y="{_n(top)}" width="{_n(width)}" height="{_n(_G - top)}" rx="10" '
        f'fill="none" stroke="{_BOX_STROKE}" stroke-width="4" stroke-dasharray="12 9"/>'
    )


def _house(x: float, width: float, wall_h: float, roof_h: float) -> str:
    """A body with a roof and a door: the one prop that says "a building"."""
    y = _G - wall_h
    roof = f"{_n(x - 8)},{_n(y)} {_n(x + width / 2)},{_n(y - roof_h)} {_n(x + width + 8)},{_n(y)}"
    return (
        '<g class="house">'
        f'<rect class="box-body" x="{_n(x)}" y="{_n(y)}" width="{_n(width)}" height="{_n(wall_h)}" '
        f'fill="{_ROD_FILL}" stroke="{_BOX_STROKE}" stroke-width="3"/>'
        f'<polygon class="roof" points="{roof}" fill="{_ROD_FILL}" stroke="{_BOX_STROKE}" stroke-width="3" '
        'stroke-linejoin="round"/>'
        f'<rect class="door" x="{_n(x + width / 2 - 11)}" y="{_n(_G - 36)}" width="22" height="36" fill="none" '
        f'stroke="{_BOX_STROKE}" stroke-width="3"/>'
        "</g>"
    )


def _ledge_with_ladder() -> list[str]:
    """A tall ledge on the ground, a ladder against its left face reaching past its top."""
    top = _G - _LEDGE_H
    rails = [
        f'<line class="rail" x1="{_n(x)}" y1="{_G}" x2="{_n(x)}" y2="{_n(top - 10)}" stroke="{_BOX_STROKE}" '
        'stroke-width="4" stroke-linecap="round"/>'
        for x in _RAILS
    ]
    rungs = [
        f'<line class="rung" x1="{_n(_RAILS[0])}" y1="{_n(y)}" x2="{_n(_RAILS[1])}" y2="{_n(y)}" '
        f'stroke="{_BOX_STROKE}" stroke-width="4" stroke-linecap="round"/>'
        for y in range(_G - 18, int(top) - 10, -_RUNG_GAP)
    ]
    return [_block(_LEDGE_X, top, _LEDGE_W, _LEDGE_H), f'<g class="ladder">{"".join(rails + rungs)}</g>']


def _steps() -> tuple[str, list[tuple[float, float]]]:
    """Three steps rising to the right; returns the markup and each tread's (centre x, top y)."""
    bodies, treads = [], []
    for i in range(3):
        x = _STEP_X0 + i * _STEP_W
        height = (i + 1) * _STEP_RISE
        bodies.append(
            f'<rect class="box-body" x="{_n(x)}" y="{_n(_G - height)}" width="{_n(_STEP_W)}" height="{_n(height)}" '
            f'fill="{_ROD_FILL}" stroke="{_BOX_STROKE}" stroke-width="3"/>'
        )
        treads.append((x + _STEP_W / 2, _G - height))
    return f'<g class="steps">{"".join(bodies)}</g>', treads


def _marker(x: float, base_y: float) -> str:
    """The reference point on the middle step: a pole and a pennant in the accent."""
    top = base_y - 44
    return (
        '<g class="marker">'
        f'<line class="pole" x1="{_n(x)}" y1="{_n(base_y)}" x2="{_n(x)}" y2="{_n(top)}" stroke="{_BOX_STROKE}" '
        'stroke-width="4" stroke-linecap="round"/>'
        f'<polygon class="pennant" points="{_n(x)},{_n(top)} {_n(x + 26)},{_n(top + 9)} {_n(x)},{_n(top + 18)}" '
        f'fill="{_ACCENT}"/>'
        "</g>"
    )


def _into() -> list[str]:
    """GOING in: the ball above an open container, an arrow carrying it down into it.

    ``in`` (the ball resting inside) is the BEING-there half of the same pair.
    """
    ball_y = 40.0
    return [
        _block(_CX - _BLOCK_W / 2, _BLOCK_Y, _BLOCK_W, _BLOCK_H, open_top=True),
        _ball(_CX, ball_y),
        _arrow(_CX, ball_y + _BALL_R + 6, _CX, _BLOCK_Y + 40.0),
    ]


def _within() -> list[str]:
    """Inside an AREA (a boundary line), not inside a container: no walls, no floor."""
    return [_boundary(55.0, 150.0, 70.0), _ball(_CX, _G - _BALL_R)]


def _outside_of() -> list[str]:
    """:func:`_within`'s boundary, with the ball standing clear of it."""
    return [_boundary(25.0, 130.0, 70.0), _ball(200.0, _G - _BALL_R)]


def _outdoors() -> list[str]:
    """Out of doors: a house, and the ball out on the ground well clear of it."""
    return [_house(30.0, 100.0, 80.0, 50.0), _ball(195.0, _G - _BALL_R)]


def _up_there() -> list[str]:
    """BEING up: resting on the ledge the ladder climbs. No arrow — a place, not a movement.

    The ladder is load-bearing: without it the picture is ``on`` a tall box
    (the first draft, judged by eye 2026-09-29).
    """
    return [*_ledge_with_ladder(), _ball(_LEDGE_X + _LEDGE_W / 2, _G - _LEDGE_H - _BALL_R)]


def _down_there() -> list[str]:
    """BEING down: on the ground at the ladder's foot. Without the ladder, ``beside``."""
    return [*_ledge_with_ladder(), _ball(55.0, _G - _BALL_R)]


def _further_down() -> list[str]:
    """On a step BELOW the marker's step: lower down than a reference point."""
    stair, treads = _steps()
    (x0, y0), (x1, y1), _ = treads
    return [stair, _marker(x1 - 8, y1), _ball(x0, y0 - _BALL_R)]


def _further_up() -> list[str]:
    """On a step ABOVE the marker's step."""
    stair, treads = _steps()
    _, (x1, y1), (x2, y2) = treads
    return [stair, _marker(x1 - 8, y1), _ball(x2, y2 - _BALL_R)]


def _side() -> list[str]:
    """:func:`_top`'s band stood upright against the block's right edge: "the side of it"."""
    return [_block(_CX - _BLOCK_W / 2, _BLOCK_TALL_Y, _BLOCK_W, _BLOCK_TALL_H, side_band=True)]


def _middle() -> list[str]:
    """The band centred on the block's height, clear of both edges: "the middle of it"."""
    band_top = _BLOCK_TALL_Y + (_BLOCK_TALL_H - _BAND_H) / 2
    return [_block(_CX - _BLOCK_W / 2, _BLOCK_TALL_Y, _BLOCK_W, _BLOCK_TALL_H, band=band_top)]


# ── Near me, near you, far from us both ──────────────────────────────────────
# The pronoun pictures' speaker (with the speech bubble) and listener, both pale
# because neither is the referent, each standing in a dashed floor zone: "my
# area" and "your area". The zones overlap between them, and that overlap is
# "near you and me". The object is the ball for a thing, a short flag for a
# place, so a learner can tell "this" from "here" at the same distance.

_SPEAKER_X = 75.0
_LISTENER_X = 145.0
_ZONE_RX = 56.0
_ZONE_RY = 13.0
_DEIXIS_BALL_R = 16.0
#: Where the object stands for each distance. Inside a zone means wholly inside
#: it; outside means wholly clear of it, so no object sits on a zone's edge.
#: "asked" is no distance: it is where the person stands beside the "?" signpost.
_DEIXIS_X = {"both": 110.0, "mine": 40.0, "yours": 178.0, "far": 234.0, "asked": 100.0}
#: The pronoun pictures stand people on a ground two units higher than this one.
_PEOPLE_DY = 2.0

#: The clock that says whether the absent person was or will be there: a face at
#: this height, and a turning accent arc around it — clockwise for "will be",
#: anticlockwise for "was". It replaces the sideways arrow, which pointed by
#: available room rather than by time. Small enough to sit above the speech
#: bubble at the near spots, where the bubble occupies x 57-123, y 36-74.
_CLOCK_Y = 19.0
_CLOCK_FACE_R = 6.5
_CLOCK_ARC_R = 13.0


def _people() -> str:
    """Speaker and listener, as the pronoun pictures draw them, on this ground."""
    # Imported here: pronoun_scenes takes its outline and accent colours from
    # this module, so a module-level import would be circular.
    from app.cards.pronoun_scenes import _bubble, _person

    cast = _person(_SPEAKER_X, False) + _person(_LISTENER_X, False) + _bubble(_SPEAKER_X)
    return f'<g class="figures" transform="translate(0 {_n(_PEOPLE_DY)})">{cast}</g>'


def _present(x: float) -> str:
    """Someone who IS at *x*: a lit person, the way the pronoun pictures fill a referent."""
    from app.cards.pronoun_scenes import _person

    return f'<g class="present" transform="translate(0 {_n(_PEOPLE_DY)})">{_person(x, True)}</g>'


def _zones() -> str:
    return "".join(
        f'<ellipse class="zone {owner}" cx="{_n(cx)}" cy="{_G}" rx="{_n(_ZONE_RX)}" ry="{_n(_ZONE_RY)}" '
        f'fill="none" stroke="{_BOX_STROKE}" stroke-width="3" stroke-dasharray="7 6"/>'
        for owner, cx in (("mine", _SPEAKER_X), ("yours", _LISTENER_X))
    )


# ── The three signs that tell the deixis rows apart (tunatale-14v2) ──────────
# A thing word gets a speaker who POINTS at it; an existential gets a lit person
# who WAVES; a past/future existential gets the same outline figure waving, with
# a clock above it turning one way for "was" and the other for "will be". The
# owner's complaint (2026-11-04) was that the three rows were told apart by the
# object alone ("people vs. balls?"), and that the old sideways arrow pointed by
# available room: adto (will be, far) pointed left and didto (was, far) pointed
# right, which reads as past vs future and is backwards.


def _limb(x0: float, y0: float, x1: float, y1: float, fill: str, stroke: str, w: float = 9, hand: float = 5.5) -> str:
    """An arm drawn the way the figures draw a body: a filled, outlined capsule, with a round hand."""
    angle = math.degrees(math.atan2(y1 - y0, x1 - x0))
    length = math.hypot(x1 - x0, y1 - y0)
    return (
        f'<rect x="{_n(x0)}" y="{_n(y0 - w / 2)}" width="{_n(length)}" height="{_n(w)}" rx="{_n(w / 2)}" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="2" transform="rotate({_n(angle)} {_n(x0)} {_n(y0)})"/>'
        f'<circle cx="{_n(x1)}" cy="{_n(y1)}" r="{_n(hand)}" fill="{fill}" stroke="{stroke}" stroke-width="2"/>'
    )


def _arrowhead(tip: tuple[float, float], frm: tuple[float, float], size: float = 9) -> str:
    """A filled triangle whose POINT is *tip*, opening back toward *frm*."""
    a = math.atan2(tip[1] - frm[1], tip[0] - frm[0])
    p1 = (tip[0] - size * math.cos(a - 0.5), tip[1] - size * math.sin(a - 0.5))
    p2 = (tip[0] - size * math.cos(a + 0.5), tip[1] - size * math.sin(a + 0.5))
    return (
        f'<polygon points="{_n(tip[0])},{_n(tip[1])} {_n(p1[0])},{_n(p1[1])} {_n(p2[0])},{_n(p2[1])}" '
        f'fill="{_ACCENT}"/>'
    )


def _pointing(x: float) -> tuple[str, str]:
    """The speaker's arm aimed at the ball, and — far enough away — the dotted line on to it.

    The aim is at the ball's CENTRE, not its edge: an arm aimed at an edge reads
    as pointing past the thing. Near enough that dots would have no room (only
    ~7 units between the speaker's body and kini's ball), the hand simply rests
    on the ball's edge, so pointing-by-touching is the whole of the sign.
    """
    from app.cards.pronoun_scenes import _BODY_TOP

    side = -1.0 if x < _SPEAKER_X else 1.0
    near = abs(x - _SPEAKER_X) < 60
    shoulder = (_SPEAKER_X + side * 8, _BODY_TOP + _PEOPLE_DY + (4 if near else 16))
    ball_c = (x, _G - _DEIXIS_BALL_R)
    a = math.atan2(ball_c[1] - shoulder[1], ball_c[0] - shoulder[0])
    if near:
        reach = math.hypot(ball_c[0] - shoulder[0], ball_c[1] - shoulder[1]) - _DEIXIS_BALL_R - 4
        hand = (shoulder[0] + reach * math.cos(a), shoulder[1] + reach * math.sin(a))
        return _limb(*shoulder, *hand, _ROD_FILL, _BOX_STROKE), ""
    hand = (shoulder[0] + 30 * math.cos(a), shoulder[1] + 30 * math.sin(a))
    arm = _limb(*shoulder, *hand, _ROD_FILL, _BOX_STROKE)
    tip = (ball_c[0] - (_DEIXIS_BALL_R + 3) * math.cos(a), ball_c[1] - (_DEIXIS_BALL_R + 3) * math.sin(a))
    start = (hand[0] + 9 * math.cos(a), hand[1] + 9 * math.sin(a))
    line = (
        f'<line x1="{_n(start[0])}" y1="{_n(start[1])}" x2="{_n(tip[0])}" y2="{_n(tip[1])}" '
        f'stroke="{_ACCENT}" stroke-width="3" stroke-dasharray="1 7" stroke-linecap="round"/>'
    )
    return arm, line + _arrowhead(tip, start)


#: Which way each distance's waving arm goes, so it clears the cast and the
#: speech bubble: both and yours wave to the right, mine and far to the left.
_WAVE_SIDE = {"both": 1.0, "mine": -1.0, "yours": 1.0, "far": -1.0, "asked": -1.0}


def _wave_pose(d: str) -> tuple[tuple[float, float], tuple[float, float], float]:
    """The shoulder, the hand and the side of the wave for distance *d*.

    One pose for both wave styles, so the lit arm and the outline arm can only
    differ in how they are painted.
    """
    from app.cards.pronoun_scenes import _BODY_TOP, _HEAD_CY, _HEAD_R

    x = _DEIXIS_X[d]
    side = _WAVE_SIDE[d]
    spread = 24.0 if d in ("yours", "far") else 13.0
    shoulder = (x + side * 7, _BODY_TOP + _PEOPLE_DY + 14)
    hand = (x + side * spread, _HEAD_CY + _PEOPLE_DY - _HEAD_R - (8 if spread > 13 else 14))
    return shoulder, hand, side


def _wave_arc(hand: tuple[float, float], side: float, r: float, width: float, stroke: str) -> str:
    """One motion arc beside the hand, opening away from the figure."""
    a0, a1 = math.radians(-40), math.radians(40)
    if side < 0:
        a0, a1 = math.pi - a1, math.pi - a0
    p0 = (hand[0] + r * math.cos(a0), hand[1] + r * math.sin(a0))
    p1 = (hand[0] + r * math.cos(a1), hand[1] + r * math.sin(a1))
    return (
        f'<path d="M{_n(p0[0])} {_n(p0[1])} A{_n(r)} {_n(r)} 0 0 1 {_n(p1[0])} {_n(p1[1])}" fill="none" '
        f'stroke="{stroke}" stroke-width="{_n(width)}" stroke-linecap="round"/>'
    )


def _waving(d: str) -> tuple[str, str]:
    """The lit person's raised arm, and the two accent arcs beside the hand."""
    from app.cards.pronoun_scenes import _REF_STROKE

    shoulder, hand, side = _wave_pose(d)
    arm = _limb(*shoulder, *hand, _DOT_FILL, _REF_STROKE, w=9, hand=6.5)
    arcs = "".join(_wave_arc(hand, side, r, 3 - 0.5 * k, _ACCENT) for k, r in enumerate((10.0, 17.0)))
    return arm, arcs


def _outline_wave(d: str) -> tuple[str, str]:
    """The same wave drawn as the absent figure is: background fill, dashed outline."""
    shoulder, hand, side = _wave_pose(d)
    angle = math.degrees(math.atan2(hand[1] - shoulder[1], hand[0] - shoulder[0]))
    length = math.hypot(hand[0] - shoulder[0], hand[1] - shoulder[1])
    dash = 'stroke-width="2.5" stroke-dasharray="5 4"'
    arm = (
        f'<rect x="{_n(shoulder[0])}" y="{_n(shoulder[1] - 4.5)}" width="{_n(length)}" height="9" rx="4.5" '
        f'fill="{_BG}" stroke="{_BOX_STROKE}" {dash} '
        f'transform="rotate({_n(angle)} {_n(shoulder[0])} {_n(shoulder[1])})"/>'
        f'<circle cx="{_n(hand[0])}" cy="{_n(hand[1])}" r="6.5" fill="{_BG}" stroke="{_BOX_STROKE}" {dash}/>'
    )
    arcs = "".join(_wave_arc(hand, side, r, 3 - 0.5 * k, _BOX_STROKE) for k, r in enumerate((10.0, 17.0)))
    return arm, arcs


def _clock(cx: float, future: bool) -> str:
    """The time clock above the outline figure: face, hands, and a turning accent arc.

    Clockwise for "will be" (start 150 deg, end 390 deg, head at the lower
    right) and anticlockwise for "was" (start 30 deg, end -210 deg, head at the
    lower left). The sweep flag and the head's side are the whole of what tells
    the two words apart, and both are read off the markup by the tests.
    """
    face = (
        f'<circle cx="{_n(cx)}" cy="{_n(_CLOCK_Y)}" r="{_n(_CLOCK_FACE_R)}" fill="{_BG}" '
        f'stroke="{_BOX_STROKE}" stroke-width="2"/>'
        f'<line x1="{_n(cx)}" y1="{_n(_CLOCK_Y)}" x2="{_n(cx)}" y2="{_n(_CLOCK_Y - 4)}" '
        f'stroke="{_BOX_STROKE}" stroke-width="2" stroke-linecap="round"/>'
        f'<line x1="{_n(cx)}" y1="{_n(_CLOCK_Y)}" x2="{_n(cx + 3)}" y2="{_n(_CLOCK_Y)}" '
        f'stroke="{_BOX_STROKE}" stroke-width="2" stroke-linecap="round"/>'
    )
    if future:  # clockwise over the top, head at the lower right
        a0, a1, sweep = 150.0, 390.0, 1
        th = math.radians(a1)
        tangent = (-math.sin(th), math.cos(th))
    else:  # anticlockwise over the top, head at the lower left
        a0, a1, sweep = 30.0, -210.0, 0
        th = math.radians(a1)
        tangent = (math.sin(th), -math.cos(th))
    p0 = (cx + _CLOCK_ARC_R * math.cos(math.radians(a0)), _CLOCK_Y + _CLOCK_ARC_R * math.sin(math.radians(a0)))
    p1 = (cx + _CLOCK_ARC_R * math.cos(math.radians(a1)), _CLOCK_Y + _CLOCK_ARC_R * math.sin(math.radians(a1)))
    arc = (
        f'<path d="M{_n(p0[0])} {_n(p0[1])} A{_n(_CLOCK_ARC_R)} {_n(_CLOCK_ARC_R)} 0 1 {sweep} '
        f'{_n(p1[0])} {_n(p1[1])}" fill="none" stroke="{_ACCENT}" stroke-width="4.5" stroke-linecap="round"/>'
    )
    tip = (p1[0] + 5 * tangent[0], p1[1] + 5 * tangent[1])
    return face + arc + _arrowhead(tip, (tip[0] - tangent[0], tip[1] - tangent[1]), size=12)


def _deixis(where: str, thing: bool, present: bool = False) -> list[str]:
    """One distance's picture: the zones and the cast, plus the sign its row carries.

    A thing word points (and the genitive inherits that arm), an existential
    waves, and a place word gets neither — the flag alone is the sign there.
    """
    x = _DEIXIS_X[where]
    if present:
        arm, arcs = _waving(where)
        return [
            _zones(),
            _people(),
            f'<g class="wave-arm">{arm}</g>',
            _present(x),
            f'<g class="wave-arcs">{arcs}</g>',
        ]
    if thing:
        arm, pointer = _pointing(x)
        ball = f'<circle class="ball" cx="{_n(x)}" cy="{_n(_G - _DEIXIS_BALL_R)}" r="{_n(_DEIXIS_BALL_R)}" fill="{_DOT_FILL}"/>'
        parts = [_zones(), f'<g class="pointing-arm">{arm}</g>', _people(), ball]
        if pointer:
            parts.append(f'<g class="pointer">{pointer}</g>')
        return parts
    return [_zones(), _people(), _flag(x, height=62.0, pennant_w=22.0, pennant_h=18.0)]


def _going(where: str, tail_x: float, tip_x: float) -> list[str]:
    """GOING to a place: its own picture, and an arrow at body height that comes at it from clear
    of both people. For "here" it stops beside the listener, since the flag stands between the two."""
    y = _G - 30
    return [*_deixis(where, thing=False), _arrow(tail_x, y, tip_x, y)]


#: Where the clock's dotted tether starts: just below the turning arc.
_TETHER_TOP_Y = _CLOCK_Y + _CLOCK_ARC_R + 4


def _absent_person(x: float) -> str:
    """The figure _present draws, as an outline: background fill, dashed stroke."""
    from app.cards.pronoun_scenes import _REF_STROKE, _person

    person = _person(x, True)
    person = person.replace(_DOT_FILL, _BG).replace(_REF_STROKE, _BOX_STROKE)
    # _person's only stroke width is 2, so one replacement dashes every stroke.
    person = person.replace('stroke-width="2"', 'stroke-width="2.5" stroke-dasharray="5 4"')
    return f'<g class="absent" transform="translate(0 {_n(_PEOPLE_DY)})">{person}</g>'


def _tether(x: float) -> str:
    """The dotted line from below the clock down to 12 units above the outline's head top."""
    from app.cards.pronoun_scenes import _HEAD_CY, _HEAD_R

    head_top = _PEOPLE_DY + _HEAD_CY - _HEAD_R
    bottom = head_top - 12
    return (
        f'<line class="tether" x1="{_n(x)}" y1="{_n(_TETHER_TOP_Y)}" x2="{_n(x)}" y2="{_n(bottom)}" '
        f'stroke="{_BOX_STROKE}" stroke-width="2.5" stroke-dasharray="3 3"/>'
    )


def _time_arrow_past(d: str) -> list[str]:
    """Was here, has gone: the outline figure waves, and the clock turns anticlockwise."""
    x = _DEIXIS_X[d]
    arm, arcs = _outline_wave(d)
    # The tether is painted before the people, so the speech bubble covers it where they cross.
    return [
        _zones(),
        _tether(x),
        _people(),
        f'<g class="wave-arm">{arm}</g>',
        _absent_person(x),
        f'<g class="wave-arcs">{arcs}</g>',
        f'<g class="clock">{_clock(x, future=False)}</g>',
    ]


def _time_arrow_future(d: str) -> list[str]:
    """Will be here: the same outline figure and wave, with the clock turning clockwise."""
    x = _DEIXIS_X[d]
    arm, arcs = _outline_wave(d)
    return [
        _zones(),
        _tether(x),
        _people(),
        f'<g class="wave-arm">{arm}</g>',
        _absent_person(x),
        f'<g class="wave-arcs">{arcs}</g>',
        f'<g class="clock">{_clock(x, future=True)}</g>',
    ]


_BOARD = 46.0  # the signpost's square board
_BOARD_TOP = _G - 104.0  # its middle is at the person's head


def _signpost(x: float) -> str:
    """The place being asked about: a pole and a board with a question mark, drawn rather than typed."""
    top = _BOARD_TOP
    return (
        '<g class="sign">'
        f'<line class="pole" x1="{_n(x)}" y1="{_G}" x2="{_n(x)}" y2="{_n(top + _BOARD)}" stroke="{_BOX_STROKE}" '
        'stroke-width="5" stroke-linecap="round"/>'
        f'<rect class="board" x="{_n(x - _BOARD / 2)}" y="{_n(top)}" width="{_n(_BOARD)}" height="{_n(_BOARD)}" '
        f'rx="6" fill="{_ACCENT}"/>'
        f'<path class="question" d="M{_n(x - 9)} {_n(top + 16)} a9 9 0 1 1 13.5 7.8 q-4.5 2.6 -4.5 8" fill="none" '
        f'stroke="{_BG}" stroke-width="5.5" stroke-linecap="round"/>'
        f'<circle class="question-dot" cx="{_n(x)}" cy="{_n(top + 38.5)}" r="3.4" fill="{_BG}"/>'
        "</g>"
    )


def _where_is() -> list[str]:
    """Someone is there now, waving as the existentials do, and the place is a question."""
    arm, arcs = _waving("asked")
    person = _present(_DEIXIS_X["asked"])
    return [_signpost(165.0), f'<g class="wave-arm">{arm}</g>', person, f'<g class="wave-arcs">{arcs}</g>']


def _where_was() -> list[str]:
    """:func:`_where_is` in the past: the outline person, and the clock turned back."""
    x = _DEIXIS_X["asked"]
    arm, arcs = _outline_wave("asked")
    return [
        _signpost(165.0),
        _tether(x),
        f'<g class="wave-arm">{arm}</g>',
        _absent_person(x),
        f'<g class="wave-arcs">{arcs}</g>',
        f'<g class="clock">{_clock(x, future=False)}</g>',
    ]


def _where_to() -> list[str]:
    """Someone on the way to it: the arrow :func:`_going` draws, from the person to the signpost."""
    y = _G - 30
    return [_present(45.0), _arrow(78.0, y, 168.0, y), _signpost(210.0)]


# ── A place in a line ────────────────────────────────────────────────────────
# `first` and `last` name a position in an ORDER, which one box cannot show. So
# the box is repeated: three of them queue on the ground with the ball, and an
# arrow over the queue says which way it faces. The arrow belongs to the line —
# it touches nothing, where every other arrow here starts at or lands on the
# ball — and it is the only thing that makes one end the front.

_QUEUE_PITCH = 46.0
_QUEUE_BOX = 2 * _BALL_R  # as tall as the ball, so the four read as one row
_QUEUE_BOX_W = 40.0
_QUEUE_X0 = _CX - 1.5 * _QUEUE_PITCH  # the first slot's centre; four slots centred on the frame
_QUEUE_ARROW_Y = 105.0


def _queue(ball_slot: int) -> list[str]:
    """Four slots left to right, the ball in *ball_slot* and a block in each other."""
    centres = [_QUEUE_X0 + i * _QUEUE_PITCH for i in range(4)]
    blocks = [
        _block(cx - _QUEUE_BOX_W / 2, _G - _QUEUE_BOX, _QUEUE_BOX_W, _QUEUE_BOX)
        for i, cx in enumerate(centres)
        if i != ball_slot
    ]
    return [
        *blocks,
        _ball(centres[ball_slot], _G - _BALL_R),
        _arrow(centres[0], _QUEUE_ARROW_Y, centres[-1], _QUEUE_ARROW_Y),
    ]


# ── Movement relative to a place ─────────────────────────────────────────────
# A flag on the ground is the place, a dotted trail is the path, and the arrow
# always runs left to right so the pair differs only in which end the flag is
# at. No box: a flag can stand for any place, where a box would make "from" read
# as `out` and a house as `outdoors`.

_FLAG_H = 90.0
_PENNANT_W = 38.0
_PENNANT_H = 26.0


def _flag(x: float, height: float = _FLAG_H, pennant_w: float = _PENNANT_W, pennant_h: float = _PENNANT_H) -> str:
    """The place: a pole standing on the ground and a pennant in the accent."""
    top = _G - height
    return (
        '<g class="marker">'
        f'<line class="pole" x1="{_n(x)}" y1="{_G}" x2="{_n(x)}" y2="{_n(top)}" stroke="{_BOX_STROKE}" '
        'stroke-width="5" stroke-linecap="round"/>'
        f'<polygon class="pennant" points="{_n(x)},{_n(top)} {_n(x + pennant_w)},{_n(top + pennant_h / 2)} '
        f'{_n(x)},{_n(top + pennant_h)}" fill="{_ACCENT}"/>'
        "</g>"
    )


def _trail(x1: float, x2: float) -> str:
    """A dotted path along the ball's line of travel."""
    y = _G - _BALL_R
    return (
        f'<line class="trail" x1="{_n(x1)}" y1="{_n(y)}" x2="{_n(x2)}" y2="{_n(y)}" stroke="{_BOX_STROKE}" '
        'stroke-width="4" stroke-linecap="round" stroke-dasharray="2 10"/>'
    )


def _from() -> list[str]:
    """Moving away: the flag behind, the trail back to it, the ball at the arrow's tip."""
    y = _G - _BALL_R
    return [_flag(40.0), _trail(48.0, 92.0), _arrow(100.0, y, 172.0, y), _ball(200.0, y)]


def _toward() -> list[str]:
    """Heading for it: the ball at the arrow's tail, the trail on to the flag ahead."""
    y = _G - _BALL_R
    return [_ball(40.0, y), _arrow(66.0, y, 138.0, y), _trail(150.0, 196.0), _flag(212.0)]


def _first() -> list[str]:
    """The ball at the head of the line: ahead of every block, the way the arrow points."""
    return _queue(3)


def _last() -> list[str]:
    """:func:`_first` with the ball at the other end: every block is ahead of it."""
    return _queue(0)


_SCENES: dict[str, Callable[[], list[str]]] = {
    "up": _up,
    "down": _down,
    "left": _left,
    "right": _right,
    "in": _in,
    "out": _out,
    "on": _on,
    "under": _under,
    "above": _above,
    "between": _between,
    "beside": _beside,
    "in_front": _in_front,
    "behind": _behind,
    "top": _top,
    "bottom": _bottom,
    "into": _into,
    "within": _within,
    "outside_of": _outside_of,
    "outdoors": _outdoors,
    "up_there": _up_there,
    "down_there": _down_there,
    "further_down": _further_down,
    "further_up": _further_up,
    "side": _side,
    "middle": _middle,
    "first": _first,
    "last": _last,
    "from": _from,
    "toward": _toward,
    "this_both": lambda: _deixis("both", thing=True),
    "this_mine": lambda: _deixis("mine", thing=True),
    "that_yours": lambda: _deixis("yours", thing=True),
    "that_far": lambda: _deixis("far", thing=True),
    "here_both": lambda: _deixis("both", thing=False),
    "here_mine": lambda: _deixis("mine", thing=False),
    "there_yours": lambda: _deixis("yours", thing=False),
    "there_far": lambda: _deixis("far", thing=False),
    "to_here_both": lambda: _going("both", 232.0, 170.0),
    "to_there_far": lambda: _going("far", 168.0, 220.0),
    "is_here_both": lambda: _deixis("both", thing=False, present=True),
    "is_there_far": lambda: _deixis("far", thing=False, present=True),
    "is_there_yours": lambda: _deixis("yours", thing=False, present=True),
    "is_here_mine": lambda: _deixis("mine", thing=False, present=True),
    "was_here_mine": lambda: _time_arrow_past("mine"),
    "was_here_both": lambda: _time_arrow_past("both"),
    "was_there_yours": lambda: _time_arrow_past("yours"),
    "was_there_far": lambda: _time_arrow_past("far"),
    "will_be_here_mine": lambda: _time_arrow_future("mine"),
    "will_be_here_both": lambda: _time_arrow_future("both"),
    "will_be_there_yours": lambda: _time_arrow_future("yours"),
    "will_be_there_far": lambda: _time_arrow_future("far"),
    "of_this_mine": lambda: _genitive("mine"),
    "of_this_both": lambda: _genitive("both"),
    "of_that_yours": lambda: _genitive("yours"),
    "of_that_far": lambda: _genitive("far"),
    "where_is": _where_is,
    "where_was": _where_was,
    "where_to": _where_to,
}


def _pot(x: float) -> str:
    """A pot standing where the ball would, and its lid lifted off it, lit in the accent."""
    rim = _G - 26.0
    return (
        '<g class="pot">'
        f'<path class="pot-body" d="M{_n(x - 16)} {_n(rim)} h32 v14 a12 12 0 0 1 -12 12 h-8 a12 12 0 0 1 -12 -12 Z" '
        f'fill="{_DOT_FILL}"/>'
        f'<path class="handles" d="M{_n(x - 16)} {_n(rim + 7)} h-5 M{_n(x + 16)} {_n(rim + 7)} h5" '
        f'stroke="{_DOT_FILL}" stroke-width="5" stroke-linecap="round"/>'
        f'<path class="lid" d="M{_n(x - 18)} {_n(rim - 8)} a18 11 0 0 1 36 0 Z" fill="{_ACCENT}"/>'
        f'<circle class="knob" cx="{_n(x)}" cy="{_n(rim - 22)}" r="4" fill="{_ACCENT}"/>'
        "</g>"
    )


def _genitive(d: str) -> list[str]:
    """Part of this: the nominative picture with a pot for its ball, and the pot's lid lit.

    It was the ball with a bag standing on it, which the owner could not read as "of"
    (2026-12-22, tunatale-qqls). A lid belongs to its pot, and Wolff's own example for the
    form is "Where is the lid of that box?"; the card's sentence band asks for it.
    """
    pot = _pot(_DEIXIS_X[d])
    return [pot if part.startswith('<circle class="ball"') else part for part in _deixis(d, thing=True)]


def render_spatial_svg(concept: str, frame: str | None = None, cue: str | None = None) -> bytes:
    """Draw the relation *concept* names, as SVG bytes.

    One box, one ball, one floor and — for the four directions — one arrow, in a
    single frame; the relation is carried by where the ball is and by which
    shape is painted over which. That makes the claim checkable: the tests read
    every number below off the emitted markup, and a relation that is true by
    construction is a thing a unit test can assert instead of a picture a human
    has to squint at.

    Raises ``ValueError`` for a concept this module cannot draw, rather than
    emitting a near-miss: a picture showing the ball beside the box when the card
    asked for "under" is worse than no picture, because it is confidently wrong.
    """
    if concept not in SPATIAL_CONCEPTS:
        raise ValueError(
            f"{concept!r} is not a renderable spatial concept; expected one of {', '.join(SPATIAL_CONCEPTS)}"
        )
    parts = [_ground(), *_SCENES[concept]()]
    # A demonstrative pair's card carries the pronouns' sentence band, drawn by the
    # same code, with the blank that says which form it asks for (tunatale-avcl).
    # No frame: byte for byte the picture it was, so no other card is renamed.
    height = _H + FRAME_BAND if frame is not None else _H
    band = frame_band(frame, cue) if frame is not None else ""
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_W} {height}" width="{_W}" height="{height}">'
        f'<rect class="bg" x="0" y="0" width="{_W}" height="{height}" fill="{_BG}"/>'
        f"{''.join(parts)}{band}</svg>"
    )
    return svg.encode("utf-8")
