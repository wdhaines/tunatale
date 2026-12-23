"""Spatial-word pictures: the ball, the box, and the relation between them.

A photo search does its worst work here. Asked for "under" it returns a
photograph of a ball and a box sharing no relation at all — and the relation IS
the content of the word, so a photo cannot be asked to carry one. These concepts
therefore get a picture that is *drawn*, and that is the whole case: in a render
the relation is in the coordinates, so "the ball is on the box" is a number read
off the SVG and compared with a table, rather than a judgement about a
photograph that has no oracle at all.

**Every number in the predicates below comes off the parsed markup** — never out
of a module constant, because a test that compares a renderer to itself asserts
only that the two agree. Each predicate is a plain function of a :class:`Picture`,
which is what lets the discrimination test ask whether one concept's render
satisfies its *neighbour's* predicate; that discrimination is the reason the
oracle exists, and it is the test that fails when a predicate has been written
loosely enough to accept two different words.

One predicate needed a reading the brief's prose does not spell out, and it is
flagged at its definition (``_is_in_front``): read strictly literally, ``in``'s
own render satisfies ``in_front``'s clause, so the two cards would be
indistinguishable by the oracle meant to tell them apart.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from typing import NamedTuple

import pytest

from app.cards.spatial_scenes import _CLOCK_ARC_R, SPATIAL_CONCEPTS, render_spatial_svg

_SVG = "{http://www.w3.org/2000/svg}"

#: "Touches" and "clear gap", in viewBox units — the brief's own tolerances.
_TOUCH = 1.0
_CLEAR = 2.0

#: The brief's element-count columns: (blocks, a ball?, an arrow?). ``top`` and
#: ``bottom`` are the two with no ball, and ``under`` is the one whose block is a
#: table rather than a solid box.
_SHAPES: dict[str, tuple[int, bool, bool]] = {
    "up": (0, True, True),
    "down": (0, True, True),
    "left": (0, True, True),
    "right": (0, True, True),
    "in": (1, True, False),
    "out": (1, True, True),
    "on": (1, True, False),
    "under": (1, True, False),
    "above": (1, True, False),
    "between": (2, True, False),
    "beside": (1, True, False),
    "in_front": (1, True, False),
    "behind": (1, True, False),
    "top": (1, False, False),
    "bottom": (1, False, False),
    # Norwegian separates GOING from BEING there, plus boundary and slope words;
    # these eight give each such word its own picture (tunatale-fsyd, the user's
    # eye, 2026-09-29). Blocks here count box bodies: a house is one, a ledge is
    # one, a staircase is three.
    "into": (1, True, True),
    "within": (0, True, False),
    "outside_of": (0, True, False),
    "outdoors": (1, True, False),
    "up_there": (1, True, False),
    "down_there": (1, True, False),
    "further_down": (3, True, False),
    "further_up": (3, True, False),
    # Two more parts of the box, beside top and bottom (Cebuano kilid "side"
    # and tunga "middle", which shared beside and between; the user's eye,
    # 2026-09-29).
    "side": (1, False, False),
    "middle": (1, False, False),
    # A place in a LINE rather than by a box (the user, 2026-10-06, on Norwegian
    # sist): three blocks and the ball queued on the ground, and an arrow over
    # them for which way the line faces. The arrow is the line's, not the ball's.
    "first": (3, True, True),
    "last": (3, True, True),
    # Movement relative to a PLACE, which a flag stands for (Cebuano gikan "from"
    # and padulong "toward"; the user chose the flag over a house, 2026-10-14).
    # No block: the house was rejected because ball-beside-a-house is `outdoors`.
    "from": (0, True, True),
    "toward": (0, True, True),
    # Cebuano's four distances (Wolff: kini "near speaker and person spoken to",
    # kiri "near speaker but not near hearer", kana "near hearer", kadto "far
    # from speaker and hearer"; dinhi/diri/diha/didto for places). The user chose
    # floor zones for "my area" and "your area" and kept all four (2026-10-14).
    # A THING is the ball; a PLACE is the flag, so no ball.
    "this_both": (0, True, False),
    "this_mine": (0, True, False),
    "that_yours": (0, True, False),
    "that_far": (0, True, False),
    "here_both": (0, False, False),
    "here_mine": (0, False, False),
    "there_yours": (0, False, False),
    "there_far": (0, False, False),
    # GOING there: the place's own picture with an arrow to it (Norwegian hit and dit
    # beside her and der; the owner, 2026-12-22, on tunatale-fau0.4's page).
    "to_here_both": (0, False, True),
    "to_there_far": (0, False, True),
    # BEING there, the existential (Wolff: nía = anía "is here, where you and
    # I are"; túa = atúa "is there, far away"; the user, 2026-10-18: "Nia also
    # seems like a good svg candidate"). Someone present: a lit person at the
    # distance, which is neither the thing (ball) nor the place (flag).
    "is_here_both": (0, False, False),
    "is_there_far": (0, False, False),
    # naa (Wolff anáa {1} "be there, near you"; the user, 2026-10-22: "Draw
    # near-you"): the lit person in your zone, not mine.
    "is_there_yours": (0, False, False),
    # Past/future/existential with time and genitive possessive forms (tunatale-tofg.5).
    # The time rows draw a clock rather than the old sideways arrow, so no shaft.
    "is_here_mine": (0, False, False),
    "was_here_mine": (0, False, False),
    "was_here_both": (0, False, False),
    "was_there_yours": (0, False, False),
    "was_there_far": (0, False, False),
    "will_be_here_mine": (0, False, False),
    "will_be_here_both": (0, False, False),
    "will_be_there_yours": (0, False, False),
    "will_be_there_far": (0, False, False),
    "of_this_mine": (0, False, False),
    "of_this_both": (0, False, False),
    "of_that_yours": (0, False, False),
    "of_that_far": (0, False, False),
    # ASKING where: a signpost whose board is a question mark is the place nobody knows
    # (Cebuano hain / diin / asa, split by time; the owner chose the person over the
    # ball from drafts, 2026-12-22, tunatale-fau0.8). Only going there has an arrow.
    "where_is": (0, False, False),
    "where_was": (0, False, False),
    "where_to": (0, False, True),
}

#: The brief's measured WCAG ratios. Each is RE-COMPUTED from the fills and
#: strokes in the SVG and held to >= 3.0, and additionally held to within 0.05 of
#: the number measured before this renderer was written — a palette that drifted
#: toward the background would still clear a bare floor for a while.
_MEASURED: dict[tuple[str, str], float] = {
    ("ball", "bg"): 6.23,
    ("ball", "box-fill"): 5.66,
    ("box-stroke", "bg"): 3.85,
    ("accent", "bg"): 4.46,
    ("accent", "box-fill"): 4.06,
}

DEIXIS_THINGS = ("this_both", "this_mine", "that_yours", "that_far")
DEIXIS_PLACES = ("here_both", "here_mine", "there_yours", "there_far")
DEIXIS_PRESENT = ("is_here_both", "is_there_far", "is_there_yours", "is_here_mine")
DEIXIS_PAST = ("was_here_mine", "was_here_both", "was_there_yours", "was_there_far")
DEIXIS_FUTURE = ("will_be_here_mine", "will_be_here_both", "will_be_there_yours", "will_be_there_far")
ASKING = ("where_is", "where_was", "where_to")
DEIXIS_GEN = ("of_this_mine", "of_this_both", "of_that_yours", "of_that_far")


def _SAME_DISTANCE(xs: tuple[str, ...], ys: tuple[str, ...]) -> list[tuple[str, str]]:
    """Every pair from *xs* and *ys* at the same distance (the word after the last underscore)."""
    return [(a, b) for a in xs for b in ys if a.rsplit("_", 1)[1] == b.rsplit("_", 1)[1]]


#: The pairs whose render must fail the other's predicate. The reason the
#: oracle table exists at all: two neighbours that both satisfy one predicate
#: are two words on one picture.
_DISCRIMINATED: tuple[tuple[str, str], ...] = (
    ("on", "above"),
    ("above", "on"),
    ("in", "in_front"),
    ("in_front", "in"),
    ("in_front", "behind"),
    ("behind", "in_front"),
    ("under", "on"),
    ("up", "down"),
    ("left", "right"),
    ("top", "bottom"),
    ("beside", "out"),
    # The eight added 2026-09-29, each against the picture it used to share and
    # against its own new neighbour: the report was two words on one picture.
    ("into", "in"),
    ("in", "into"),
    ("within", "in"),
    ("in", "within"),
    ("within", "outside_of"),
    ("outside_of", "within"),
    ("outdoors", "out"),
    ("out", "outdoors"),
    ("outdoors", "beside"),
    ("outside_of", "outdoors"),
    ("up_there", "up"),
    ("up", "up_there"),
    ("up_there", "on"),
    ("on", "up_there"),
    ("up_there", "down_there"),
    ("down_there", "up_there"),
    ("down_there", "down"),
    ("down", "down_there"),
    ("down_there", "beside"),
    ("further_down", "under"),
    ("under", "further_down"),
    ("further_up", "above"),
    ("above", "further_up"),
    ("further_down", "further_up"),
    ("further_up", "further_down"),
    ("side", "top"),
    ("side", "bottom"),
    ("top", "side"),
    ("middle", "top"),
    ("middle", "bottom"),
    ("top", "middle"),
    ("bottom", "middle"),
    ("side", "middle"),
    ("middle", "side"),
    # first / last differ only in which end of the line the ball stands at, and
    # share their three blocks with the staircase pair.
    ("first", "last"),
    ("last", "first"),
    ("first", "further_up"),
    ("further_up", "first"),
    ("last", "further_down"),
    ("further_down", "last"),
    ("first", "beside"),
    ("last", "beside"),
    ("first", "out"),
    # from / toward share their flag, trail, arrow and ball and differ in which
    # end of the arrow the flag is at; `right` is the same arrow with no place.
    ("from", "toward"),
    ("toward", "from"),
    ("from", "right"),
    ("right", "from"),
    ("toward", "right"),
    ("right", "toward"),
    ("from", "out"),
    ("out", "from"),
    # The four distances against each other, for a thing and for a place, and
    # a thing against the place at the same distance.
    *((a, b) for a in DEIXIS_THINGS for b in DEIXIS_THINGS if a != b),
    *((a, b) for a in DEIXIS_PLACES for b in DEIXIS_PLACES if a != b),
    *zip(DEIXIS_THINGS, DEIXIS_PLACES, strict=True),
    *zip(DEIXIS_PLACES, DEIXIS_THINGS, strict=True),
    ("there_far", "toward"),
    ("toward", "there_far"),
    # Going to a place against the place itself, the flag-and-ball movement, and each other.
    ("to_there_far", "there_far"),
    ("there_far", "to_there_far"),
    ("to_here_both", "here_both"),
    ("here_both", "to_here_both"),
    ("to_here_both", "to_there_far"),
    ("to_there_far", "to_here_both"),
    ("to_there_far", "toward"),
    ("toward", "to_there_far"),
    # Someone present against the thing and the place at the same distance, and
    # the two presences against each other.
    ("is_here_both", "here_both"),
    ("here_both", "is_here_both"),
    ("is_here_both", "this_both"),
    ("this_both", "is_here_both"),
    ("is_there_far", "there_far"),
    ("there_far", "is_there_far"),
    ("is_there_far", "that_far"),
    ("that_far", "is_there_far"),
    ("is_here_both", "is_there_far"),
    ("is_there_far", "is_here_both"),
    ("is_there_yours", "there_yours"),
    ("there_yours", "is_there_yours"),
    ("is_there_yours", "that_yours"),
    ("that_yours", "is_there_yours"),
    ("is_there_yours", "is_here_both"),
    ("is_here_both", "is_there_yours"),
    ("is_there_yours", "is_there_far"),
    ("is_there_far", "is_there_yours"),
    # Past/future/genitive discrimination (tunatale-tofg.5)
    *((a, b) for a in DEIXIS_PAST for b in DEIXIS_FUTURE),
    *((a, b) for a in DEIXIS_FUTURE for b in DEIXIS_PAST),
    *_SAME_DISTANCE(DEIXIS_PAST, DEIXIS_PRESENT),
    *((b, a) for a, b in _SAME_DISTANCE(DEIXIS_PAST, DEIXIS_PRESENT)),
    *_SAME_DISTANCE(DEIXIS_FUTURE, DEIXIS_PRESENT),
    *((b, a) for a, b in _SAME_DISTANCE(DEIXIS_FUTURE, DEIXIS_PRESENT)),
    *_SAME_DISTANCE(DEIXIS_GEN, DEIXIS_THINGS),
    *((b, a) for a, b in _SAME_DISTANCE(DEIXIS_GEN, DEIXIS_THINGS)),
    *((a, b) for a in DEIXIS_PAST for b in DEIXIS_PAST if a != b),
    *((a, b) for a in DEIXIS_FUTURE for b in DEIXIS_FUTURE if a != b),
    *((a, b) for a in DEIXIS_GEN for b in DEIXIS_GEN if a != b),
    ("of_this_mine", "this_mine"),
    ("this_mine", "of_this_mine"),
    ("of_this_both", "this_both"),
    ("this_both", "of_this_both"),
    ("of_that_yours", "that_yours"),
    ("that_yours", "of_that_yours"),
    ("of_that_far", "that_far"),
    ("that_far", "of_that_far"),
    ("is_here_mine", "here_mine"),
    ("here_mine", "is_here_mine"),
    ("is_here_mine", "this_mine"),
    ("this_mine", "is_here_mine"),
    ("is_here_mine", "is_here_both"),
    ("is_here_both", "is_here_mine"),
    # The three questions against each other, and each against the statement it is drawn like.
    *((a, b) for a in ASKING for b in ASKING if a != b),
    *(("where_is", b) for b in DEIXIS_PRESENT),
    *((b, "where_is") for b in DEIXIS_PRESENT),
    *(("where_was", b) for b in DEIXIS_PAST),
    *((b, "where_was") for b in DEIXIS_PAST),
    *(("where_to", b) for b in ("to_here_both", "to_there_far", "toward")),
    *((b, "where_to") for b in ("to_here_both", "to_there_far", "toward")),
)


# ── Parsing ─────────────────────────────────────────────────────────────────
# The markup contract is the spec, so the tests read it the way a renderer
# would: parse the document, find elements by class, take the numbers off the
# geometry. A regex over the source would pass on malformed XML.


class Box(NamedTuple):
    x: float
    y: float
    w: float
    h: float


class Ball(NamedTuple):
    cx: float
    cy: float
    r: float


class Arrow(NamedTuple):
    x1: float
    y1: float
    x2: float
    y2: float


class Highlight(NamedTuple):
    x: float
    y: float
    w: float
    h: float


class Present(NamedTuple):
    """A lit person: head centre x, half-width, where the feet stand, and the fill."""

    cx: float
    half: float
    feet: float
    fill: str


class Clock(NamedTuple):
    """The time clock: where its face sits, which way its arc turns, where its head ends."""

    cx: float
    cy: float
    sweep: int
    tip_x: float


class Picture(NamedTuple):
    """One render, read into the numbers the predicates talk about.

    ``painted`` is the document order of the block and the ball, because "in
    front of" and "behind" are decided by *which one is painted over which*, and
    no other part of the markup says so.
    """

    width: float
    height: float
    ground: float
    blocks: list[Box]
    legs: list[Arrow]
    ball: Ball | None
    arrow: Arrow | None
    bands: list[Highlight]
    painted: list[str]
    root: ET.Element
    rims: list[list[tuple[float, float]]]  # an open container's outline: sides and floor, no top
    boundaries: list[Box]  # a dashed fence line standing on the ground: an area, not a container
    roofs: int  # a house's roof over its body
    rails: list[Arrow]  # a ladder's two uprights
    rungs: list[Arrow]
    poles: list[Arrow]  # the reference marker's pole, standing on a step or the ground
    pennants: int
    trails: list[Arrow]  # a dotted path: the way travelled, or the way still to go
    zones: dict[str, tuple[float, float]]  # "mine"/"yours" -> (centre x, half-width) on the floor
    presents: list[Present]  # a lit person standing somewhere: someone who IS there
    absents: list[Present]  # an outline person
    tethers: list[Arrow]  # tether lines
    pots: list[Box]  # a pot, the whole a lit lid is part of
    lids: list[Box]
    clocks: list[Clock]  # the time clock: one per was/will-be picture
    boards: list[Box]  # a signpost's board, with its question mark: a place nobody knows


def _root(svg: bytes) -> ET.Element:
    return ET.fromstring(svg.decode("utf-8"))


def _classes(el: ET.Element) -> list[str]:
    return (el.get("class") or "").split()


def _by_class(svg: bytes, name: str) -> list[ET.Element]:
    return [el for el in _root(svg).iter() if name in _classes(el)]


def _viewbox(root: ET.Element) -> tuple[float, float, float, float]:
    """The four numbers off ``viewBox``, or a loud failure — a missing one is a
    picture nobody can scale, and it is the first thing to be dropped by hand."""
    parts = (root.get("viewBox") or "").split()
    assert len(parts) == 4, f"viewBox is {root.get('viewBox')!r}"
    x, y, width, height = (float(v) for v in parts)
    return x, y, width, height


def _rect_of(el: ET.Element) -> Box:
    return Box(*(float(el.get(k, "0")) for k in ("x", "y", "width", "height")))


def _arrow_of(el: ET.Element) -> Arrow:
    return Arrow(*(float(el.get(k, "0")) for k in ("x1", "y1", "x2", "y2")))


def _ball_of(el: ET.Element) -> Ball:
    return Ball(*(float(el.get(k, "0")) for k in ("cx", "cy", "r")))


def _lines(svg: bytes, cls: str) -> list[Arrow]:
    return [_arrow_of(el) for el in _by_class(svg, cls) if el.tag == f"{_SVG}line"]


def _painted(root: ET.Element) -> list[str]:
    """The order the block and the ball are drawn in, which is the depth cue."""
    order: list[str] = []
    for el in root.iter():
        for name in _classes(el):
            if name in ("box", "ball"):
                order.append(name)
    return order


def _present_of(el: ET.Element) -> Present:
    """A ``present`` group: its head circle and the body path's foot, moved by the group's translate."""
    dy = float(re.fullmatch(r"translate\(0 ([-\d.]+)\)", el.get("transform", "translate(0 0)")).group(1))
    head = el.find(f"{_SVG}circle")
    body = el.find(f"{_SVG}path")
    feet = float(re.match(r"M[-\d.]+ ([-\d.]+)", body.get("d")).group(1)) + dy
    return Present(float(head.get("cx")), float(head.get("r")), feet, head.get("fill"))


#: An SVG arc: ``M x0 y0 A rx ry 0 large sweep x1 y1``. The x-axis rotation is
#: always the literal 0 in these pictures, so it is matched rather than captured.
_ARC_PATH = re.compile(r"M([-\d.]+) ([-\d.]+) A([-\d.]+) ([-\d.]+) 0 (\d) (\d) ([-\d.]+) ([-\d.]+)")


def _clocks(root: ET.Element) -> list[Clock]:
    """The clock groups, read into the three numbers that tell past from future."""
    found = []
    for group in (el for el in root.iter() if "clock" in _classes(el)):
        face = next(el for el in group.iter() if el.tag == f"{_SVG}circle")
        arc = next(el for el in group.iter() if el.tag == f"{_SVG}path")
        head = next(el for el in group.iter() if el.tag == f"{_SVG}polygon")
        arc_path = _ARC_PATH.fullmatch(arc.get("d") or "")
        assert arc_path, f"the clock's arc is not an arc: {arc.get('d')!r}"
        tip_x = float(head.get("points").split()[0].split(",")[0])
        found.append(Clock(float(face.get("cx")), float(face.get("cy")), int(arc_path.group(6)), tip_x))
    return found


_POT_PATH = re.compile(r"M([-\d.]+) ([-\d.]+) h([\d.]+) v([\d.]+) a([\d.]+) .* Z")
_LID_PATH = re.compile(r"M([-\d.]+) ([-\d.]+) a([\d.]+) ([\d.]+) 0 0 1 ([\d.]+) 0 Z")


def _pot_of(el: ET.Element) -> Box:
    """A pot's outline: a flat rim, straight sides, then the rounded corners down to the ground."""
    x, y, w, side, corner = (float(v) for v in _POT_PATH.fullmatch(el.get("d")).groups())
    return Box(x, y, w, side + corner)


def _lid_of(el: ET.Element) -> Box:
    """A lid: half an ellipse on its flat edge."""
    x, y, _rx, ry, w = (float(v) for v in _LID_PATH.fullmatch(el.get("d")).groups())
    return Box(x, y - ry, w, ry)


def _thing(p: Picture) -> Ball:
    """What the speaker points at: the ball, or the ball's place on the ground where a pot stands."""
    if p.ball is not None:
        return p.ball
    (pot,) = p.pots
    return Ball(pot.x + pot.w / 2, pot.y + pot.h - 16, 16)


def _parse(svg: bytes) -> Picture:
    root = _root(svg)
    _, _, width, height = _viewbox(root)
    circles = [el for el in _by_class(svg, "ball") if el.tag == f"{_SVG}circle"]
    shafts = _lines(svg, "shaft")
    return Picture(
        width=width,
        height=height,
        ground=_lines(svg, "ground")[0].y1,
        blocks=[_rect_of(el) for el in _by_class(svg, "box-body")],
        legs=_lines(svg, "leg"),
        ball=_ball_of(circles[0]) if len(circles) == 1 else None,
        arrow=shafts[0] if len(shafts) == 1 else None,
        bands=[_rect_of(el) for el in _by_class(svg, "highlight")],
        painted=_painted(root),
        root=root,
        rims=[
            [tuple(float(v) for v in pt.split(",")) for pt in el.get("points").split()] for el in _by_class(svg, "rim")
        ],
        boundaries=[_rect_of(el) for el in _by_class(svg, "boundary") if el.get("stroke-dasharray")],
        roofs=len(_by_class(svg, "roof")),
        rails=_lines(svg, "rail"),
        rungs=_lines(svg, "rung"),
        poles=_lines(svg, "pole"),
        pennants=len(_by_class(svg, "pennant")),
        trails=[_arrow_of(el) for el in _by_class(svg, "trail") if el.get("stroke-dasharray")],
        zones={
            owner: (float(el.get("cx")), float(el.get("rx")))
            for el in _by_class(svg, "zone")
            for owner in ("mine", "yours")
            if owner in _classes(el)
        },
        presents=[_present_of(el) for el in _by_class(svg, "present")],
        absents=[_present_of(el) for el in _by_class(svg, "absent")],
        tethers=_lines(svg, "tether"),
        pots=[_pot_of(el) for el in _by_class(svg, "pot-body")],
        lids=[_lid_of(el) for el in _by_class(svg, "lid")],
        clocks=_clocks(root),
        boards=[_rect_of(el) for el in _by_class(svg, "board")] if _by_class(svg, "question") else [],
    )


# ── Geometry helpers ────────────────────────────────────────────────────────

Rect = tuple[float, float, float, float]


def _body(block: Box) -> Rect:
    return (block.x, block.y, block.x + block.w, block.y + block.h)


def _disc(ball: Ball) -> Rect:
    return (ball.cx - ball.r, ball.cy - ball.r, ball.cx + ball.r, ball.cy + ball.r)


def _disjoint(a: Rect, b: Rect) -> bool:
    return a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1]


def _intersects(a: Rect, b: Rect) -> bool:
    return not _disjoint(a, b)


def _contains(outer: Rect, inner: Rect) -> bool:
    return outer[0] <= inner[0] and inner[2] <= outer[2] and outer[1] <= inner[1] and inner[3] <= outer[3]


def _dx(arrow: Arrow) -> float:
    return arrow.x2 - arrow.x1


def _dy(arrow: Arrow) -> float:
    return arrow.y2 - arrow.y1


def _length(arrow: Arrow) -> float:
    return math.hypot(_dx(arrow), _dy(arrow))


def _touches(a: float, b: float) -> bool:
    return abs(a - b) <= _TOUCH


def _one_block(p: Picture) -> Box | None:
    """The single block, or ``None`` — so a two-block render fails a one-block
    predicate instead of quietly using the left one."""
    return p.blocks[0] if len(p.blocks) == 1 else None


def _leg_hits_ball(leg: Arrow, ball: Ball) -> bool:
    """A leg crossing the ball would make the ball look caught by the table."""
    return ball.cx - ball.r <= leg.x1 <= ball.cx + ball.r and leg.y1 <= ball.cy + ball.r and leg.y2 >= ball.cy - ball.r


def _side_gap(block: Box, ball: Ball) -> float:
    """Clear horizontal space between the two, 0 when they touch or overlap."""
    if ball.cx - ball.r >= block.x + block.w:
        return (ball.cx - ball.r) - (block.x + block.w)
    if ball.cx + ball.r <= block.x:
        return block.x - (ball.cx + ball.r)
    return 0.0


# ── The predicates: one per row of the brief's table ───────────────────────
# Plain functions of a Picture, so the discrimination test can point one
# concept's predicate at another concept's render.


def _is_up(p: Picture) -> bool:
    """A vertical arrow rising to the ball, long enough to read as a direction."""
    if p.blocks or p.poles or p.ball is None or p.arrow is None:
        return False
    ball, arrow = p.ball, p.arrow
    return (
        abs(_dx(arrow)) <= _TOUCH
        and _dy(arrow) < 0
        and _length(arrow) >= 3 * ball.r
        and math.hypot(ball.cx - arrow.x2, ball.cy - arrow.y2) <= 2 * ball.r
        and ball.cy < arrow.y2
    )


def _is_down(p: Picture) -> bool:
    """The mirror of :func:`_is_up`; the ball is off the ground, heading for it."""
    if p.blocks or p.poles or p.ball is None or p.arrow is None:
        return False
    ball, arrow = p.ball, p.arrow
    return (
        abs(_dx(arrow)) <= _TOUCH
        and _dy(arrow) > 0
        and _length(arrow) >= 3 * ball.r
        and math.hypot(ball.cx - arrow.x2, ball.cy - arrow.y2) <= 2 * ball.r
        and ball.cy > arrow.y2
        and ball.cy + ball.r <= p.ground
    )


def _is_left(p: Picture) -> bool:
    if p.blocks or p.poles or p.ball is None or p.arrow is None:
        return False
    ball, arrow = p.ball, p.arrow
    return (
        abs(_dy(arrow)) <= _TOUCH
        and _dx(arrow) < 0
        and _length(arrow) >= 3 * ball.r
        and math.hypot(ball.cx - arrow.x2, ball.cy - arrow.y2) <= 2 * ball.r
        and ball.cx < arrow.x2
    )


def _is_right(p: Picture) -> bool:
    if p.blocks or p.poles or p.ball is None or p.arrow is None:
        return False
    ball, arrow = p.ball, p.arrow
    return (
        abs(_dy(arrow)) <= _TOUCH
        and _dx(arrow) > 0
        and _length(arrow) >= 3 * ball.r
        and math.hypot(ball.cx - arrow.x2, ball.cy - arrow.y2) <= 2 * ball.r
        and ball.cx > arrow.x2
    )


def _is_open(p: Picture) -> bool:
    """The one block is a container: an unstroked body and a rim with no top edge.

    The rim runs top-left -> bottom-left -> bottom-right -> top-right, so its
    only horizontal segment is the floor. Added by the orchestrator after the
    renders were looked at (2026-09-28): a ball inside a CLOSED box satisfied
    every predicate and still read, by eye, as a ball in front of the box.
    """
    block = _one_block(p)
    if (
        block is None
        or len(p.rims) != 1
        or next(el for el in p.root.iter() if "box-body" in _classes(el)).get("stroke") != "none"
    ):
        return False
    x0, y0, x1, y1 = _body(block)
    return p.rims[0] == [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]


def _is_in(p: Picture) -> bool:
    """The ball inside an open container, air on all four sides, painted over it."""
    block, ball = _one_block(p), p.ball
    if block is None or ball is None or p.painted != ["box", "ball"] or not _is_open(p):
        return False
    return (
        block.x + _CLEAR <= ball.cx - ball.r
        and ball.cx + ball.r + _CLEAR <= block.x + block.w
        and block.y + _CLEAR <= ball.cy - ball.r
        and ball.cy + ball.r + _CLEAR <= block.y + block.h
    )


def _is_out(p: Picture) -> bool:
    """The ball outside on the ground, with an arrow leaving the body for it."""
    block, ball, arrow = _one_block(p), p.ball, p.arrow
    if block is None or ball is None or arrow is None:
        return False
    return (
        _disjoint(_body(block), _disc(ball))
        and _touches(ball.cy + ball.r, p.ground)
        and block.x < arrow.x1 < block.x + block.w
        and block.y < arrow.y1 < block.y + block.h
        and _dx(arrow) * (ball.cx - arrow.x1) + _dy(arrow) * (ball.cy - arrow.y1) > 0
    )


def _is_on(p: Picture) -> bool:
    """The ball resting on the body's top edge, with no gap at all."""
    block, ball = _one_block(p), p.ball
    if block is None or ball is None or p.painted != ["box", "ball"] or p.rails:
        return False
    return _touches(ball.cy + ball.r, block.y) and block.x <= ball.cx <= block.x + block.w


def _is_under(p: Picture) -> bool:
    """A table: the ball is on the ground *beneath* the slab, between the legs."""
    block, ball = _one_block(p), p.ball
    if block is None or ball is None or len(p.legs) != 2:
        return False
    return (
        ball.cy - ball.r >= block.y + block.h + _CLEAR
        and _touches(ball.cy + ball.r, p.ground)
        and block.x <= ball.cx <= block.x + block.w
        and not any(_leg_hits_ball(leg, ball) for leg in p.legs)
    )


def _is_above(p: Picture) -> bool:
    """Floating with a full radius of air — the gap is what is not ``on``."""
    block, ball = _one_block(p), p.ball
    if block is None or ball is None:
        return False
    return ball.cy + ball.r <= block.y - ball.r and block.x <= ball.cx <= block.x + block.w


def _is_between(p: Picture) -> bool:
    """Two blocks of one height, and the ball in the gap with air on both sides."""
    ball = p.ball
    if ball is None or len(p.blocks) != 2:
        return False
    left, right = sorted(p.blocks, key=lambda b: b.x)
    return (
        _touches(left.y + left.h, p.ground)
        and _touches(right.y + right.h, p.ground)
        and left.h == right.h
        and _touches(ball.cy + ball.r, p.ground)
        and left.x + left.w + _CLEAR <= ball.cx - ball.r
        and ball.cx + ball.r + _CLEAR <= right.x
    )


def _is_beside(p: Picture) -> bool:
    """Clear of the block, and near enough to be beside rather than merely near."""
    block, ball = _one_block(p), p.ball
    if block is None or ball is None:
        return False
    return (
        _touches(ball.cy + ball.r, p.ground)
        and _disjoint(_body(block), _disc(ball))
        and 0 < _side_gap(block, ball) <= ball.r
    )


def _is_in_front(p: Picture) -> bool:
    """The ball painted OVER the body, and crossing its edge.

    ⚠️ The crossing clause is the one predicate here the brief does not spell
    out, and it is load-bearing: the brief's own discrimination list demands
    that ``in``'s render FAIL this predicate, and ``in`` draws its ball inside
    the body — overlapping it, centred in it, painted over it, which satisfies
    every literal clause of the brief's ``in_front`` row. As a strict subset test
    ``in_front`` would accept the ``in`` render and the oracle would not separate
    the two cards at all. So "in front of" is read as the occlusion reading: the
    ball is nearer the viewer, hence NOT contained by the block it stands in
    front of. That is the same "part of it showing, part of it hidden" cue
    ``behind`` states explicitly for the other side of the same depth pair.
    """
    block, ball = _one_block(p), p.ball
    if block is None or ball is None or p.painted != ["box", "ball"]:
        return False
    return (
        _intersects(_body(block), _disc(ball))
        and block.x < ball.cx < block.x + block.w
        and not _contains(_body(block), _disc(ball))
    )


def _is_behind(p: Picture) -> bool:
    """The body painted OVER the ball, which therefore has to poke out above."""
    block, ball = _one_block(p), p.ball
    if block is None or ball is None or p.painted != ["ball", "box"]:
        return False
    return (
        block.x < ball.cx < block.x + block.w
        and ball.cy + ball.r > block.y
        and block.y - (ball.cy - ball.r) >= ball.r / 2
    )


def _is_top(p: Picture) -> bool:
    """No ball: where the band sits against the body is the whole answer."""
    block = _one_block(p)
    if block is None or p.ball is not None or len(p.bands) != 1:
        return False
    band = p.bands[0]
    return _touches(band.y, block.y) and _touches(band.w, block.w) and band.h <= block.h / 3


def _is_bottom(p: Picture) -> bool:
    block = _one_block(p)
    if block is None or p.ball is not None or len(p.bands) != 1:
        return False
    band = p.bands[0]
    return _touches(band.y + band.h, block.y + block.h) and _touches(band.w, block.w) and band.h <= block.h / 3


def _on_ground(p: Picture) -> bool:
    return p.ball is not None and _touches(p.ball.cy + p.ball.r, p.ground)


def _is_into(p: Picture) -> bool:
    """GOING in: the ball above an open container, an arrow from it down into the body."""
    block, ball, arrow = _one_block(p), p.ball, p.arrow
    if block is None or ball is None or arrow is None or not _is_open(p):
        return False
    return (
        ball.cy + ball.r < block.y
        and block.x <= ball.cx <= block.x + block.w
        and abs(_dx(arrow)) <= _TOUCH
        and _dy(arrow) > 0
        and arrow.y1 >= ball.cy + ball.r - _TOUCH
        and block.x < arrow.x2 < block.x + block.w
        and block.y < arrow.y2 < block.y + block.h
    )


def _is_within(p: Picture) -> bool:
    """Inside an AREA: a dashed boundary on the ground, the ball on the ground inside it."""
    ball = p.ball
    if p.blocks or ball is None or p.arrow is not None or len(p.boundaries) != 1:
        return False
    area = p.boundaries[0]
    return (
        _on_ground(p)
        and _touches(area.y + area.h, p.ground)
        and area.x + _CLEAR <= ball.cx - ball.r
        and ball.cx + ball.r + _CLEAR <= area.x + area.w
        and area.y + _CLEAR <= ball.cy - ball.r
    )


def _is_outside_of(p: Picture) -> bool:
    """The same boundary, the ball on the ground clear of it."""
    ball = p.ball
    if p.blocks or ball is None or p.arrow is not None or len(p.boundaries) != 1:
        return False
    area = p.boundaries[0]
    return _on_ground(p) and _touches(area.y + area.h, p.ground) and _side_gap(area, ball) > _CLEAR


def _is_outdoors(p: Picture) -> bool:
    """A house (a body under a roof), the ball out on the ground, nothing moving."""
    block, ball = _one_block(p), p.ball
    if block is None or ball is None or p.arrow is not None or p.roofs != 1:
        return False
    return _on_ground(p) and _disjoint(_body(block), _disc(ball)) and _side_gap(block, ball) > ball.r


def _ledge_and_ladder(p: Picture) -> Box | None:
    """A tall ledge on the ground with a ladder against the face nearer the ball's side."""
    block = _one_block(p)
    if block is None or len(p.rails) != 2 or len(p.rungs) < 3 or p.arrow is not None:
        return None
    tall = block.h >= 4 * p.ball.r if p.ball else False
    reaches = all(min(r.y1, r.y2) <= block.y and _touches(max(r.y1, r.y2), p.ground) for r in p.rails)
    return block if tall and reaches and _touches(block.y + block.h, p.ground) else None


def _is_up_there(p: Picture) -> bool:
    """BEING up: resting on top of the ledge the ladder climbs. No arrow: a place."""
    ball = p.ball
    block = _ledge_and_ladder(p) if ball else None
    return block is not None and _touches(ball.cy + ball.r, block.y) and block.x <= ball.cx <= block.x + block.w


def _is_down_there(p: Picture) -> bool:
    """BEING down: on the ground at the ladder's foot, the ladder between it and the ledge."""
    ball = p.ball
    block = _ledge_and_ladder(p) if ball else None
    if block is None:
        return False
    rails = sorted(r.x1 for r in p.rails)
    return _on_ground(p) and ball.cx + ball.r <= rails[0] + _TOUCH and rails[1] <= block.x + _TOUCH


def _steps_and_marker(p: Picture) -> tuple[list[Box], float] | None:
    """Three steps rising left to right, and the marker's pole standing on one tread.

    Returns the steps and the marker's tread height (its pole's foot), or None.
    """
    if len(p.blocks) != 3 or len(p.poles) != 1 or p.pennants != 1 or p.arrow is not None or p.ball is None:
        return None
    steps = sorted(p.blocks, key=lambda b: b.x)
    rising = all(a.y > b.y for a, b in zip(steps, steps[1:], strict=False))
    grounded = all(_touches(b.y + b.h, p.ground) for b in steps)
    foot = max(p.poles[0].y1, p.poles[0].y2)
    on_a_tread = any(_touches(foot, b.y) for b in steps)
    return (steps, foot) if rising and grounded and on_a_tread else None


def _tread_of(p: Picture, steps: list[Box]) -> Box | None:
    ball = p.ball
    return next((b for b in steps if _touches(ball.cy + ball.r, b.y) and b.x <= ball.cx <= b.x + b.w), None)


def _is_further_down(p: Picture) -> bool:
    """On a step LOWER than the marker's (larger y, the axis grows downward)."""
    found = _steps_and_marker(p)
    if found is None:
        return False
    steps, marker = found
    tread = _tread_of(p, steps)
    return tread is not None and tread.y > marker + _TOUCH


def _is_further_up(p: Picture) -> bool:
    """On a step HIGHER than the marker's."""
    found = _steps_and_marker(p)
    if found is None:
        return False
    steps, marker = found
    tread = _tread_of(p, steps)
    return tread is not None and tread.y < marker - _TOUCH


def _is_side(p: Picture) -> bool:
    """No ball: a band hard against the block's right edge, full height, a third its width."""
    block = _one_block(p)
    if block is None or p.ball is not None or len(p.bands) != 1:
        return False
    band = p.bands[0]
    return (
        _touches(band.x + band.w, block.x + block.w)
        and _touches(band.y, block.y)
        and _touches(band.h, block.h)
        and band.w <= block.w / 3
    )


def _is_middle(p: Picture) -> bool:
    """No ball: a full-width band centred on the block's height, touching neither edge."""
    block = _one_block(p)
    if block is None or p.ball is not None or len(p.bands) != 1:
        return False
    band = p.bands[0]
    return (
        _touches(band.w, block.w)
        and _touches(band.y + band.h / 2, block.y + block.h / 2)
        and band.y > block.y + _CLEAR
        and band.y + band.h < block.y + block.h - _CLEAR
        and band.h <= block.h / 3
    )


def _line_position(p: Picture) -> float | None:
    """Where the ball stands in a queue, along the way the queue faces.

    Three blocks and the ball in one row on the ground, none overlapping and no
    gap wide enough to stand in, under a horizontal arrow that touches none of
    them. Returns the ball's centre measured ALONG the arrow, relative to the
    blocks: positive when it is ahead of every block, negative when it is behind
    every block, and ``None`` when the picture is not such a queue or the ball is
    somewhere in the middle of it.
    """
    ball, arrow = p.ball, p.arrow
    if len(p.blocks) != 3 or ball is None or arrow is None:
        return None
    members = sorted([*(_body(b) for b in p.blocks), _disc(ball)], key=lambda r: r[0])
    gaps = [b[0] - a[2] for a, b in zip(members, members[1:], strict=False)]
    in_a_row = (
        all(_touches(m[3], p.ground) for m in members)
        and all(-_TOUCH <= gap < ball.r for gap in gaps)
        and all(_touches(b.h, 2 * ball.r) for b in p.blocks)
    )
    over_the_line = (
        abs(_dy(arrow)) <= _TOUCH
        and _length(arrow) >= 3 * ball.r
        and arrow.y1 + _CLEAR < min(m[1] for m in members)
        and members[0][0] <= min(arrow.x1, arrow.x2)
        and max(arrow.x1, arrow.x2) <= members[-1][2]
    )
    if not (in_a_row and over_the_line):
        return None
    facing = 1.0 if _dx(arrow) > 0 else -1.0
    ahead = min(facing * (ball.cx - (b.x + b.w / 2)) for b in p.blocks)
    behind = max(facing * (ball.cx - (b.x + b.w / 2)) for b in p.blocks)
    if ahead > 0:
        return ahead
    return behind if behind < 0 else None


def _is_first(p: Picture) -> bool:
    """At the head of the line: ahead of every block, the way the arrow points."""
    position = _line_position(p)
    return position is not None and position > 0


def _is_last(p: Picture) -> bool:
    """At the tail of the line: every block is ahead of it."""
    position = _line_position(p)
    return position is not None and position < 0


def _flag_on_the_ground(p: Picture) -> Arrow | None:
    """A flag standing on the ground as the only reference, the ball on the ground
    beside it, and one horizontal arrow long enough to read as a movement."""
    ball, arrow = p.ball, p.arrow
    if p.blocks or p.boundaries or ball is None or arrow is None or len(p.poles) != 1 or p.pennants != 1:
        return None
    pole = p.poles[0]
    standing = abs(pole.x1 - pole.x2) <= _TOUCH and _touches(max(pole.y1, pole.y2), p.ground)
    moving = abs(_dy(arrow)) <= _TOUCH and _length(arrow) >= 3 * ball.r
    return pole if standing and moving and _on_ground(p) else None


def _trail_spans(p: Picture, left: float, right: float) -> bool:
    """One dotted trail on the ground, lying inside the gap from ``left`` to ``right``."""
    if len(p.trails) != 1:
        return False
    trail = p.trails[0]
    lo, hi = sorted((trail.x1, trail.x2))
    return abs(_dy(trail)) <= _TOUCH and left - _TOUCH <= lo < hi <= right + _TOUCH and _length(trail) >= p.ball.r


def _is_from(p: Picture) -> bool:
    """Moving AWAY from the place: the arrow leaves the flag, the ball at its tip,
    and the trail runs back from the arrow's tail to the flag (the way travelled)."""
    pole = _flag_on_the_ground(p)
    if pole is None:
        return False
    ball, arrow = p.ball, p.arrow
    away = _dx(arrow) * (ball.cx - pole.x1) > 0
    tail_at_flag = abs(arrow.x1 - pole.x1) < abs(arrow.x2 - pole.x1)
    ball_at_tip = math.hypot(ball.cx - arrow.x2, ball.cy - arrow.y2) <= 2 * ball.r and abs(ball.cx - pole.x1) > abs(
        arrow.x2 - pole.x1
    )
    return away and tail_at_flag and ball_at_tip and _trail_spans(p, *sorted((pole.x1, arrow.x1)))


def _is_toward(p: Picture) -> bool:
    """Heading FOR the place: the ball at the arrow's tail, the tip pointing at the
    flag and stopping short of it, the trail filling the way still to go."""
    pole = _flag_on_the_ground(p)
    if pole is None:
        return False
    ball, arrow = p.ball, p.arrow
    at = _dx(arrow) * (pole.x1 - ball.cx) > 0
    ball_at_tail = math.hypot(ball.cx - arrow.x1, ball.cy - arrow.y1) <= 2 * ball.r
    short_of_flag = abs(pole.x1 - arrow.x2) > _CLEAR and abs(arrow.x2 - ball.cx) < abs(pole.x1 - ball.cx)
    return at and ball_at_tail and short_of_flag and _trail_spans(p, *sorted((arrow.x2, pole.x1)))


def _where(p: Picture) -> tuple[str, str] | None:
    """Where the one object stands against the two floor zones: ("in"|"out", "in"|"out")
    for my zone and your zone, or None when it straddles an edge or is missing.

    The object is the ball (a thing), the flag's pole (a place) or a lit
    person (someone who is there), exactly one of them. Two zones are required,
    overlapping, mine to the left under the speaker.
    """
    if set(p.zones) != {"mine", "yours"} or p.blocks or p.arrow is not None or p.tethers:
        return None
    if (p.ball is not None) + len(p.poles) + len(p.presents) != 1:
        return None
    if p.ball is not None:
        if not _on_ground(p):
            return None
        return _classify_zone(p, p.ball.cx, p.ball.r, p.ground)
    elif p.presents:
        person = p.presents[0]
        if not _touches(person.feet, p.ground):
            return None
        return _classify_zone(p, person.cx, person.half, person.feet)
    else:
        pole = p.poles[0]
        if not _touches(max(pole.y1, pole.y2), p.ground):
            return None
        # pole is a line; zone classification treats it as a point at its x position
        # For a pole, r=0 (it's a point) and feet is the ground y coordinate
        return _classify_zone(p, pole.x1, 0, p.ground)


def _deixis(kind: str, mine: str, yours: str) -> Callable[[Picture], bool]:
    """*kind* is the object: "thing" (the ball), "place" (the flag) or "present" (a lit person)."""

    def predicate(p: Picture) -> bool:
        # A lit lid is the genitive's mark: a picture with one is not the bare nominative.
        if p.lids:
            return False
        drawn = "thing" if p.ball is not None else "present" if p.presents else "place"
        return drawn == kind and _where(p) == (mine, yours)

    return predicate


def _going(mine: str, yours: str) -> Callable[[Picture], bool]:
    """GOING to the place: its own picture, and one level arrow that moves
    toward the flag, stops short of it, and crosses neither person."""

    def predicate(p: Picture) -> bool:
        arrow = p.arrow
        if arrow is None or not _deixis("place", mine, yours)(p._replace(arrow=None)):
            return False
        pole = p.poles[0].x1
        level = abs(_dy(arrow)) <= _TOUCH and arrow.y1 < p.ground
        nearer = _dx(arrow) * (pole - arrow.x1) > 0 and abs(pole - arrow.x2) < abs(pole - arrow.x1)
        short = abs(pole - arrow.x2) > _CLEAR
        # Both people stand at their zone's centre; the arrow crosses neither.
        lo, hi = sorted((arrow.x1, arrow.x2))
        crosses = any(lo - _CLEAR < centre < hi + _CLEAR for centre, _r in p.zones.values())
        return level and nearer and short and not crosses

    return predicate


_PREDICATES: dict[str, Callable[[Picture], bool]] = {
    "up": _is_up,
    "down": _is_down,
    "left": _is_left,
    "right": _is_right,
    "in": _is_in,
    "out": _is_out,
    "on": _is_on,
    "under": _is_under,
    "above": _is_above,
    "between": _is_between,
    "beside": _is_beside,
    "in_front": _is_in_front,
    "behind": _is_behind,
    "top": _is_top,
    "bottom": _is_bottom,
    "into": _is_into,
    "within": _is_within,
    "outside_of": _is_outside_of,
    "outdoors": _is_outdoors,
    "up_there": _is_up_there,
    "down_there": _is_down_there,
    "further_down": _is_further_down,
    "further_up": _is_further_up,
    "side": _is_side,
    "middle": _is_middle,
    "first": _is_first,
    "last": _is_last,
    "from": _is_from,
    "toward": _is_toward,
    "this_both": _deixis("thing", "in", "in"),
    "this_mine": _deixis("thing", "in", "out"),
    "that_yours": _deixis("thing", "out", "in"),
    "that_far": _deixis("thing", "out", "out"),
    "here_both": _deixis("place", "in", "in"),
    "here_mine": _deixis("place", "in", "out"),
    "there_yours": _deixis("place", "out", "in"),
    "there_far": _deixis("place", "out", "out"),
    "to_here_both": _going("in", "in"),
    "to_there_far": _going("out", "out"),
    "is_here_both": _deixis("present", "in", "in"),
    "is_there_far": _deixis("present", "out", "out"),
    "is_there_yours": _deixis("present", "out", "in"),
}


def _classify_zone(p: Picture, cx: float, r: float, feet: float) -> tuple[str, str] | None:
    if set(p.zones) != {"mine", "yours"} or p.blocks:
        return None
    if r > 0 and not _touches(feet, p.ground):
        return None
    # For r=0 (point), lo=hi=cx; treat as checking if point is in/out
    lo, hi = cx - r, cx + r
    (mine_c, mine_r), (yours_c, yours_r) = p.zones["mine"], p.zones["yours"]
    if not (mine_c < yours_c and mine_c + mine_r > yours_c - yours_r):
        return None
    sides = []
    for c, rz in ((mine_c, mine_r), (yours_c, yours_r)):
        if c - rz + _CLEAR <= lo and hi <= c + rz - _CLEAR:
            sides.append("in")
        elif hi + _CLEAR < c - rz or lo - _CLEAR > c + rz:
            sides.append("out")
        else:
            return None
    return sides[0], sides[1]


def _time(when: str, mine: str, yours: str) -> Callable[[Picture], bool]:
    """Was / will be: the outline figure at the distance, and a clock that turns.

    The clock replaced the old sideways arrow, which pointed by available room
    rather than by time (the user, 2026-11-04: adto pointed left and didto right).
    Past and future are now one number apart: the direction the arc is swept in,
    and the side of the face its arrowhead ends on.
    """

    def predicate(p: Picture) -> bool:
        if p.blocks or p.poles or p.ball is not None or p.presents or len(p.absents) != 1:
            return False
        absent = p.absents[0]
        if _classify_zone(p, absent.cx, absent.half, absent.feet) != (mine, yours):
            return False
        if p.arrow is not None or len(p.tethers) != 1 or len(p.clocks) != 1:
            return False
        tether = p.tethers[0]
        if abs(_dx(tether)) > _TOUCH or _dy(tether) <= 0 or abs(tether.x1 - absent.cx) > _TOUCH:
            return False
        clock = p.clocks[0]
        # The tether hangs from BELOW the clock, not from a sideways arrow above it.
        if not clock.cy < tether.y1 < tether.y2:
            return False
        if when == "future":
            return clock.sweep == 1 and clock.tip_x > clock.cx
        return clock.sweep == 0 and clock.tip_x < clock.cx

    return predicate


def _of(mine: str, yours: str) -> Callable[[Picture], bool]:
    """Part OF the thing: a pot where the nominative has its ball, and its lid lifted off it."""

    def predicate(p: Picture) -> bool:
        if len(p.pots) != 1 or len(p.lids) != 1 or p.ball is not None:
            return False
        pot, lid = p.pots[0], p.lids[0]
        centre = pot.x + pot.w / 2
        as_thing = p._replace(ball=_thing(p), lids=[])
        if not _deixis("thing", mine, yours)(as_thing) or not _touches(pot.y + pot.h, p.ground):
            return False
        gap = pot.y - (lid.y + lid.h)
        return 0 < gap < lid.h and lid.w >= pot.w and _touches(lid.x + lid.w / 2, centre)

    return predicate


_PREDICATES.update(
    {
        "is_here_mine": _deixis("present", "in", "out"),
        "was_here_mine": _time("past", "in", "out"),
        "was_here_both": _time("past", "in", "in"),
        "was_there_yours": _time("past", "out", "in"),
        "was_there_far": _time("past", "out", "out"),
        "will_be_here_mine": _time("future", "in", "out"),
        "will_be_here_both": _time("future", "in", "in"),
        "will_be_there_yours": _time("future", "out", "in"),
        "will_be_there_far": _time("future", "out", "out"),
        "of_this_mine": _of("in", "out"),
        "of_this_both": _of("in", "in"),
        "of_that_yours": _of("out", "in"),
        "of_that_far": _of("out", "out"),
    }
)


def _asking(when: str) -> Callable[[Picture], bool]:
    """Where IS / WAS / is it GOING: one person, one "?" signpost, and nothing that says which place.

    No zones and no people talking: those would name a distance, and the distance is
    what is being asked. Now is a lit person beside the sign; the past is the outline
    person with the clock turned back; going is a lit person with an arrow to the sign.
    """

    def predicate(p: Picture) -> bool:
        if p.zones or p.blocks or p.ball is not None or p.pennants:
            return False
        if len(p.boards) != 1 or len(p.poles) != 1 or len(p.presents) + len(p.absents) != 1:
            return False
        board, pole = p.boards[0], p.poles[0]
        if not _touches(max(pole.y1, pole.y2), p.ground) or not _touches(board.x + board.w / 2, pole.x1):
            return False
        person = (p.presents or p.absents)[0]
        gap = board.x - (person.cx + person.half)
        if not _touches(person.feet, p.ground) or gap <= _CLEAR:
            return False
        if when == "going":
            arrow = p.arrow
            return (
                bool(p.presents)
                and not p.clocks
                and arrow is not None
                and abs(_dy(arrow)) <= _TOUCH
                and person.cx + person.half + _CLEAR < arrow.x1 < arrow.x2 < pole.x1 - _CLEAR
            )
        if p.arrow is not None or gap >= 2 * board.w:  # beside the sign, not on the way to it
            return False
        if when == "now":
            return bool(p.presents) and not p.clocks and not p.tethers
        if not p.absents or len(p.clocks) != 1 or len(p.tethers) != 1:
            return False
        clock, tether = p.clocks[0], p.tethers[0]
        over = _touches(clock.cx, person.cx) and _touches(tether.x1, person.cx)
        return over and clock.cy < tether.y1 < tether.y2 and clock.sweep == 0 and clock.tip_x < clock.cx

    return predicate


_PREDICATES.update({"where_is": _asking("now"), "where_was": _asking("past"), "where_to": _asking("going")})


# ── The table, read row by row ─────────────────────────────────────────────


def test_the_concept_list_is_the_one_the_cards_route_on() -> None:
    """Every id, and the renderer refuses everything outside this list."""
    assert SPATIAL_CONCEPTS == (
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
        "into",
        "within",
        "outside_of",
        "outdoors",
        "up_there",
        "down_there",
        "further_down",
        "further_up",
        "side",
        "middle",
        "first",
        "last",
        "from",
        "toward",
        "this_both",
        "this_mine",
        "that_yours",
        "that_far",
        "here_both",
        "here_mine",
        "there_yours",
        "there_far",
        "to_here_both",
        "to_there_far",
        "is_here_both",
        "is_there_far",
        "is_there_yours",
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
        "where_is",
        "where_was",
        "where_to",
    )
    assert set(_SHAPES) == set(SPATIAL_CONCEPTS)
    assert set(_PREDICATES) == set(SPATIAL_CONCEPTS)


@pytest.mark.parametrize("concept", SPATIAL_CONCEPTS)
def test_the_concept_draws_exactly_the_relation_its_name_claims(concept: str) -> None:
    """The whole table, off the markup. Every number read from the SVG itself."""
    picture = _parse(render_spatial_svg(concept))
    assert _PREDICATES[concept](picture), f"{concept} does not show {concept}"


@pytest.mark.parametrize("concept", ["up", "down", "left", "right"])
def test_a_direction_is_a_ball_and_an_arrow_and_no_box(concept: str) -> None:
    """With nothing to be relative to, a direction word can only be a movement."""
    picture = _parse(render_spatial_svg(concept))
    assert picture.blocks == []
    assert picture.ball is not None
    assert _length(picture.arrow) >= 3 * picture.ball.r


@pytest.mark.parametrize("concept", ["up", "down", "left", "right"])
def test_the_arrow_shaft_is_axis_aligned_and_reaches_the_ball(concept: str) -> None:
    """A diagonal shaft would make "up" and "left" the same picture."""
    picture = _parse(render_spatial_svg(concept))
    arrow, ball = picture.arrow, picture.ball
    vertical = abs(_dx(arrow)) <= _TOUCH
    assert vertical is (abs(_dy(arrow)) > _TOUCH)
    assert math.hypot(ball.cx - arrow.x2, ball.cy - arrow.y2) <= 2 * ball.r


@pytest.mark.parametrize(
    "concept",
    [
        "in",
        "out",
        "on",
        "under",
        "above",
        "beside",
        "in_front",
        "behind",
        "top",
        "bottom",
        "into",
        "outdoors",
        "up_there",
        "down_there",
        "further_down",
        "further_up",
        "side",
        "middle",
        "first",
        "last",
    ],
)
def test_every_block_rests_on_the_ground_except_the_table(concept: str) -> None:
    """A block floating in mid-air would leave the relation unreadable."""
    picture = _parse(render_spatial_svg(concept))
    for block in picture.blocks:
        if concept == "under":
            assert block.y + block.h < picture.ground, "the table's slab is raised, not sitting on the ground"
        else:
            assert _touches(block.y + block.h, picture.ground)


@pytest.mark.parametrize("concept", ["out", "under", "between", "beside", "first", "last", "from", "toward"])
def test_a_ball_on_the_ground_touches_it(concept: str) -> None:
    """Rests on the ground rather than hovering near it — and that is what
    separates these four from the concepts whose ball is up in the air."""
    picture = _parse(render_spatial_svg(concept))
    assert _touches(picture.ball.cy + picture.ball.r, picture.ground)


@pytest.mark.parametrize("concept", ["in", "in_front", "behind"])
def test_the_three_overlapping_concepts_say_which_is_in_front(concept: str) -> None:
    """Containment and paint order are all that separate these three."""
    picture = _parse(render_spatial_svg(concept))
    block = picture.blocks[0]
    assert _intersects(_body(block), _disc(picture.ball))
    assert picture.painted == (["ball", "box"] if concept == "behind" else ["box", "ball"])
    assert _contains(_body(block), _disc(picture.ball)) is (concept == "in")


@pytest.mark.parametrize("concept", ["top", "bottom"])
def test_the_band_is_thin_and_as_wide_as_the_block(concept: str) -> None:
    """A band taller than a third of the block would read as a second block."""
    picture = _parse(render_spatial_svg(concept))
    band, block = picture.bands[0], picture.blocks[0]
    assert band.w == block.w
    assert band.h <= block.h / 3


# ── Everything every picture must satisfy ──────────────────────────────────


def _extent(el: ET.Element) -> Rect:
    """The element's own extent, in viewBox units, whatever shape it is.

    A ``rotate`` transform is applied rather than ignored: the arms are capsules
    drawn as a rect turned about its shoulder, so the rect's untransformed
    numbers are not where the ink is.
    """
    box = _local_extent(el)
    turn = re.fullmatch(r"rotate\(([-\d.]+) ([-\d.]+) ([-\d.]+)\)", el.get("transform") or "")
    if turn is None:
        return box
    angle, cx, cy = (float(v) for v in turn.groups())
    radians = math.radians(angle)
    cos, sin = math.cos(radians), math.sin(radians)
    corners = [(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]
    turned = [(cx + (x - cx) * cos - (y - cy) * sin, cy + (x - cx) * sin + (y - cy) * cos) for x, y in corners]
    xs, ys = [p[0] for p in turned], [p[1] for p in turned]
    return (min(xs), min(ys), max(xs), max(ys))


def _local_extent(el: ET.Element) -> Rect:
    """The element's extent in its own coordinate system, before any transform."""
    if el.tag == f"{_SVG}rect":
        x, y = float(el.get("x")), float(el.get("y"))
        return (x, y, x + float(el.get("width")), y + float(el.get("height")))
    if el.tag == f"{_SVG}circle":
        cx, cy, r = (float(el.get(k)) for k in ("cx", "cy", "r"))
        return (cx - r, cy - r, cx + r, cy + r)
    if el.tag == f"{_SVG}line":
        xs = (float(el.get("x1")), float(el.get("x2")))
        ys = (float(el.get("y1")), float(el.get("y2")))
        return (min(xs), min(ys), max(xs), max(ys))
    if el.tag == f"{_SVG}polygon":
        points = [tuple(float(v) for v in pair.split(",")) for pair in (el.get("points") or "").split()]
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        return (min(xs), min(ys), max(xs), max(ys))
    raise AssertionError(f"unexpected element {el.tag}")


@pytest.mark.parametrize("concept", SPATIAL_CONCEPTS)
def test_is_well_formed_xml_on_a_svg_root_with_a_viewbox(concept: str) -> None:
    root = _root(render_spatial_svg(concept))
    assert root.tag == f"{_SVG}svg"
    x, y, width, height = _viewbox(root)
    assert (x, y) == (0.0, 0.0)
    assert width > 0 and height > 0


@pytest.mark.parametrize("concept", SPATIAL_CONCEPTS)
def test_paints_its_own_opaque_background_first(concept: str) -> None:
    """An <img> cannot inherit currentColor, and night mode would erase the card."""
    root = _root(render_spatial_svg(concept))
    _, _, width, height = _viewbox(root)
    first = root[0]
    assert first.tag == f"{_SVG}rect"
    assert "bg" in _classes(first)
    assert _extent(first) == (0.0, 0.0, width, height)
    assert first.get("fill", "").startswith("#")


@pytest.mark.parametrize("concept", SPATIAL_CONCEPTS)
def test_nothing_is_made_translucent(concept: str) -> None:
    """Document order is the only depth cue in these pictures, so an opaque
    fill is the spec rather than a preference: a translucent body would let the
    ball show through and `in_front` would stop meaning anything."""
    for el in _root(render_spatial_svg(concept)).iter():
        assert "opacity" not in el.attrib
        assert "fill-opacity" not in el.attrib


@pytest.mark.parametrize("concept", SPATIAL_CONCEPTS)
def test_has_exactly_one_horizontal_ground_line(concept: str) -> None:
    svg = render_spatial_svg(concept)
    grounds = [el for el in _by_class(svg, "ground") if el.tag == f"{_SVG}line"]
    assert len(grounds) == 1
    assert grounds[0].get("y1") == grounds[0].get("y2")
    picture = _parse(svg)
    assert grounds[0].get("y1") == f"{picture.ground:.1f}".rstrip("0").rstrip(".")
    assert 0 < picture.ground < picture.height


@pytest.mark.parametrize("concept", SPATIAL_CONCEPTS)
def test_carries_no_word_that_would_answer_the_card(concept: str) -> None:
    """A printed "under" would make the card answerable by reading it."""
    assert b"<text" not in render_spatial_svg(concept)


@pytest.mark.parametrize("concept", SPATIAL_CONCEPTS)
def test_draws_exactly_the_elements_its_row_asks_for(concept: str) -> None:
    blocks, ball, arrow = _SHAPES[concept]
    picture = _parse(render_spatial_svg(concept))
    assert (len(picture.blocks), picture.ball is not None, picture.arrow is not None) == (blocks, ball, arrow)
    assert len(picture.legs) == (2 if concept == "under" else 0)
    assert len(picture.bands) == (1 if concept in ("top", "bottom", "side", "middle") else 0)


@pytest.mark.parametrize("concept", SPATIAL_CONCEPTS)
def test_every_shape_is_inside_the_viewbox(concept: str) -> None:
    """A card crops nothing, so a shape past the edge is a shape somebody cut."""
    svg = render_spatial_svg(concept)
    _, _, width, height = _viewbox(_root(svg))
    shapes = [
        el for el in _root(svg).iter() if el.tag in (f"{_SVG}rect", f"{_SVG}circle", f"{_SVG}line", f"{_SVG}polygon")
    ]
    assert shapes
    for el in shapes:
        x0, y0, x1, y1 = _extent(el)
        assert x0 >= 0 and x1 <= width, f"{el.get('class')} runs off the sides"
        assert y0 >= 0 and y1 <= height, f"{el.get('class')} runs off the top or bottom"


@pytest.mark.parametrize("concept", SPATIAL_CONCEPTS)
def test_the_picture_keeps_an_aspect_a_card_can_scale(concept: str) -> None:
    """The card scales an image to its width, so a wide strip shrinks the very
    relation the card is about."""
    _, _, width, height = _viewbox(_root(render_spatial_svg(concept)))
    assert 0.75 <= width / height <= 2.0, f"{concept} renders {width}x{height}"


# ── Contrast: the measured palette, recomputed from the markup ─────────────


def _channel(value: int) -> float:
    c = value / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _luminance(colour: str) -> float:
    """WCAG relative luminance of the ``#rrggbb`` the SVG actually carries."""
    assert colour.startswith("#") and len(colour) == 7, f"{colour!r} is not a hex colour"
    r, g, b = (int(colour[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def _contrast(one: str, other: str) -> float:
    high, low = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _roles(concept: str) -> dict[str, str]:
    """The palette roles actually present in this picture, off its own attributes."""
    svg = render_spatial_svg(concept)
    roles = {"bg": _root(svg)[0].get("fill")}
    bodies = _by_class(svg, "box-body")
    if bodies:
        roles["box-fill"] = bodies[0].get("fill")
        # An open container outlines itself with its rim, not its body.
        stroke = bodies[0].get("stroke")
        roles["box-stroke"] = _by_class(svg, "rim")[0].get("stroke") if stroke == "none" else stroke
    boundaries = _by_class(svg, "boundary")
    if boundaries and "box-stroke" not in roles:
        roles["box-stroke"] = boundaries[0].get("stroke")
    # A flag picture has no box: its pole and trail carry the structural colour.
    structural = {el.get("stroke") for el in _by_class(svg, "pole")} | {
        el.get("stroke") for el in _by_class(svg, "trail")
    }
    if structural and "box-stroke" not in roles:
        assert len(structural) == 1, f"{concept} draws its pole and trail in different colours: {structural}"
        roles["box-stroke"] = structural.pop()
    balls = _by_class(svg, "ball")
    if balls:
        roles["ball"] = balls[0].get("fill")
    # A lit person is filled in the ball's colour: the one thing the word is about.
    for el in _by_class(svg, "present"):
        roles["ball"] = _present_of(el).fill
    accents = {el.get("stroke") for el in _by_class(svg, "shaft")} | {el.get("fill") for el in _by_class(svg, "head")}
    accents |= {el.get("fill") for el in _by_class(svg, "highlight")}
    accents |= {el.get("fill") for el in _by_class(svg, "pennant")}
    accents |= {el.get("fill") for el in _by_class(svg, "board")}
    if accents:
        assert len(accents) == 1, f"{concept} draws more than one accent colour: {accents}"
        roles["accent"] = accents.pop()
    return roles


@pytest.mark.parametrize("concept", SPATIAL_CONCEPTS)
def test_every_colour_pair_in_this_picture_is_legible(concept: str) -> None:
    """Recomputed from the SVG's own fills, and held to the measured ratios.

    A property rather than a style note, because of the number work: the coin
    labels were drawn in a colour that was present, structured and invisible —
    2.26:1 against the background. No structural test could have caught that, so
    contrast is asserted here instead of reviewed.
    """
    roles = _roles(concept)
    for (one, two), measured in _MEASURED.items():
        if one not in roles or two not in roles:
            continue
        ratio = _contrast(roles[one], roles[two])
        assert ratio >= 3.0, f"{concept}: {one} on {two} is only {ratio:.2f}:1"
        assert ratio == pytest.approx(measured, abs=0.05), f"{concept}: {one} on {two} drifted off its measured ratio"


def test_every_measured_pair_is_still_reachable_in_some_picture() -> None:
    """Otherwise a colour could be dropped and the floor test would never know."""
    present = {
        (one, two) for concept in SPATIAL_CONCEPTS for (one, two) in _MEASURED if {one, two} <= set(_roles(concept))
    }
    assert present == set(_MEASURED)


# ── Discrimination: the reason the oracle table exists ─────────────────────


@pytest.mark.parametrize(("first", "second"), _DISCRIMINATED)
def test_neighbour_concepts_are_told_apart_by_their_own_predicate(first: str, second: str) -> None:
    """A predicate both neighbours satisfy would put two words on one picture."""
    picture = _parse(render_spatial_svg(first))
    assert _PREDICATES[first](picture)
    assert not _PREDICATES[second](picture), f"the {first} render also satisfies {second}"


# ── As a byte string, like every other media file ──────────────────────────


@pytest.mark.parametrize("concept", SPATIAL_CONCEPTS)
def test_is_deterministic(concept: str) -> None:
    """The filename is the content hash; a jittered render re-stages forever."""
    assert render_spatial_svg(concept) == render_spatial_svg(concept)


def test_every_concept_renders_different_bytes() -> None:
    """Identical bytes would point two cards at one picture."""
    assert len({render_spatial_svg(concept) for concept in SPATIAL_CONCEPTS}) == len(SPATIAL_CONCEPTS)


@pytest.mark.parametrize("concept", ["sideways", "", "UP", "in front", "up ", "on_top", "beside ", "čez", "on\t"])
def test_refuses_a_concept_it_cannot_draw(concept: str) -> None:
    """An empty picture is indistinguishable from a render that failed, so a
    concept this module cannot draw is refused rather than approximated."""
    with pytest.raises(ValueError, match="renderable"):
        render_spatial_svg(concept)


@pytest.mark.parametrize("concept", SPATIAL_CONCEPTS)
def test_only_in_draws_an_open_container(concept: str) -> None:
    """Every other box is closed, so an open top can only ever mean "in".

    ``into`` shares the container on purpose (2026-09-29): it is the GOING half
    of the same pair, and the arrow is what separates it from resting inside.
    """
    picture = _parse(render_spatial_svg(concept))
    if concept in ("in", "into"):
        assert _is_open(picture)
    else:
        assert picture.rims == []
        assert all(el.get("stroke") != "none" for el in _by_class(render_spatial_svg(concept), "box-body"))


@pytest.mark.parametrize("concept", DEIXIS_PRESENT)
def test_someone_present_is_lit_and_the_people_talking_are_not(concept: str) -> None:
    """The lit person is the referent; the speaker and listener stay pale, as in
    every other distance picture, so only one figure says "this one is here"."""
    picture = _parse(render_spatial_svg(concept))
    assert len(picture.presents) == 1
    assert picture.presents[0].fill == _by_class(render_spatial_svg("this_both"), "ball")[0].get("fill")
    figures = _by_class(render_spatial_svg(concept), "figures")
    assert len(figures) == 1
    assert picture.presents[0].fill not in {el.get("fill") for el in figures[0].iter() if el.tag == f"{_SVG}circle"}


# ── Pointing, waving and the clock (tunatale-14v2) ─────────────────────────
# Three signs tell the deixis rows apart, each read off the markup: the speaker
# POINTS at a thing (this/that, and the genitives, which inherit the arm), a lit
# person WAVES (so "is here" is not "this"), and a clock turns one way for "was"
# and the other for "will be" (the old sideways arrow pointed by available room,
# not by time: adto pointed left and didto right — the user, 2026-11-04).

#: The eight pictures whose speaker points: the four thing words and the four
#: genitives, which inherit the arm from their nominative (owner, 2026-11-05).
DEIXIS_POINTING = DEIXIS_THINGS + DEIXIS_GEN
DEIXIS_NEAR = ("this_both", "this_mine", "of_this_both", "of_this_mine")
DEIXIS_FAR = ("that_yours", "that_far", "of_that_yours", "of_that_far")
DEIXIS_TIME = DEIXIS_PAST + DEIXIS_FUTURE

#: How far past the ball's edge a far arm's arrowhead tip stands.
_TIP_GAP = 3.0

_ROTATE = re.compile(r"rotate\(([-\d.]+) ([-\d.]+) ([-\d.]+)\)")
_BODY_PATH = re.compile(r"M([-\d.]+) ([-\d.]+) V([-\d.]+) a([-\d.]+) ([-\d.]+) 0 0 1 ([-\d.]+) 0 V([-\d.]+) Z")


def _shoulder(svg: bytes) -> tuple[float, float, float]:
    """The pointing arm's rotate angle and the shoulder it turns about."""
    (group,) = _by_class(svg, "pointing-arm")
    (rect,) = [el for el in group.iter() if el.tag == f"{_SVG}rect"]
    turn = _ROTATE.fullmatch(rect.get("transform") or "")
    assert turn, f"the pointing arm is not rotated: {rect.get('transform')!r}"
    angle, x, y = (float(v) for v in turn.groups())
    return angle, x, y


def _group_dy(group: ET.Element) -> float:
    """A figure group's own vertical translate, which every number inside it inherits."""
    match = re.fullmatch(r"translate\(0 ([-\d.]+)\)", group.get("transform") or "")
    return float(match.group(1)) if match else 0.0


def _figure_boxes(group: ET.Element) -> list[Rect]:
    """Every head and body in *group*, moved by the group's own translate."""
    dy = _group_dy(group)
    boxes = []
    for el in group.iter():
        if el.tag == f"{_SVG}circle":
            cx, cy, r = (float(el.get(k)) for k in ("cx", "cy", "r"))
            boxes.append((cx - r, cy - r + dy, cx + r, cy + r + dy))
        elif el.tag == f"{_SVG}path" and (body := _BODY_PATH.fullmatch(el.get("d") or "")):
            left, foot, top, _, radius, width, _ = (float(v) for v in body.groups())
            boxes.append((left, top - radius + dy, left + width, foot + dy))
    return boxes


def _union(one: Rect, other: Rect) -> Rect:
    return (min(one[0], other[0]), min(one[1], other[1]), max(one[2], other[2]), max(one[3], other[3]))


def _arc_box(centre: tuple[float, float], path: ET.Element) -> Rect:
    """An arc's extent: its two ends plus every cardinal direction it sweeps through."""
    match = _ARC_PATH.fullmatch(path.get("d") or "")
    assert match, f"not an arc: {path.get('d')!r}"
    x0, y0, radius, _, _, sweep, x1, y1 = (float(v) for v in match.groups())
    cx, cy = centre
    start = math.atan2(y0 - cy, x0 - cx)
    end = math.atan2(y1 - cy, x1 - cx)
    if sweep:
        while end < start:
            end += 2 * math.pi
    else:
        while end > start:
            end -= 2 * math.pi
    low, high = sorted((start, end))
    angles = [start, end]
    for quarter in range(4):
        cardinal = quarter * math.pi / 2
        turn = math.ceil((low - cardinal) / (2 * math.pi))
        while cardinal + turn * 2 * math.pi <= high:
            angles.append(cardinal + turn * 2 * math.pi)
            turn += 1
    xs = [cx + radius * math.cos(a) for a in angles]
    ys = [cy + radius * math.sin(a) for a in angles]
    half = float(path.get("stroke-width", "0")) / 2
    return (min(xs) - half, min(ys) - half, max(xs) + half, max(ys) + half)


@pytest.mark.parametrize("concept", DEIXIS_POINTING)
def test_the_pointing_arm_is_aimed_at_the_balls_centre(concept: str) -> None:
    """At the CENTRE, not at the edge: an arm aimed at an edge reads as pointing past it."""
    svg = render_spatial_svg(concept)
    ball = _thing(_parse(svg))
    angle, shoulder_x, shoulder_y = _shoulder(svg)
    aim = math.degrees(math.atan2(ball.cy - shoulder_y, ball.cx - shoulder_x))
    assert abs(angle - aim) <= 3.0, f"{concept}: arm at {angle:.1f} deg, ball at {aim:.1f} deg"


@pytest.mark.parametrize("concept", DEIXIS_FAR)
def test_a_far_arm_reaches_the_ball_with_a_dotted_line(concept: str) -> None:
    """Far enough for dots: the line runs on from the hand to the ball's edge plus a gap."""
    svg = render_spatial_svg(concept)
    ball = _thing(_parse(svg))
    (group,) = _by_class(svg, "pointer")
    assert [el for el in group.iter() if el.tag == f"{_SVG}line"], f"{concept}: the dotted line is missing"
    (head,) = [el for el in group.iter() if el.tag == f"{_SVG}polygon"]
    tip_x, tip_y = (float(v) for v in head.get("points").split()[0].split(","))
    gap = math.hypot(tip_x - ball.cx, tip_y - ball.cy)
    assert gap == pytest.approx(ball.r + _TIP_GAP, abs=0.5), f"{concept}: the tip stands {gap:.1f} from the centre"


@pytest.mark.parametrize("concept", DEIXIS_NEAR)
def test_a_near_arm_points_by_touching_the_ball(concept: str) -> None:
    """Too little room for dots, so the hand rests on the ball's edge: pointing by touching."""
    svg = render_spatial_svg(concept)
    ball = _thing(_parse(svg))
    assert [el for group in _by_class(svg, "pointer") for el in group.iter() if el.tag == f"{_SVG}line"] == []
    (group,) = _by_class(svg, "pointing-arm")
    (hand,) = [el for el in group.iter() if el.tag == f"{_SVG}circle"]
    cx, cy, r = (float(hand.get(k)) for k in ("cx", "cy", "r"))
    gap = math.hypot(cx - ball.cx, cy - ball.cy) - (r + ball.r)
    assert gap <= 1.0, f"{concept}: the hand stands {gap:.1f} clear of the ball"


@pytest.mark.parametrize("concept", DEIXIS_PRESENT)
def test_the_wave_is_above_the_lit_head_and_clears_the_cast(concept: str) -> None:
    """A wave nobody can tell from a pointing arm would put two words on one picture.

    The margin is NOT asserted: the owner-approved geometry puts ``is_here_mine``'s
    left wave at x = 10, which is inside the frame but outside ``_MARGIN``
    (orchestrator ruling, 2026-11-05).
    """
    svg = render_spatial_svg(concept)
    (present,) = _by_class(svg, "present")
    head = next(el for el in present.iter() if el.tag == f"{_SVG}circle")
    head_top = float(head.get("cy")) - float(head.get("r")) + _group_dy(present)
    (arm,) = _by_class(svg, "wave-arm")
    (hand,) = [el for el in arm.iter() if el.tag == f"{_SVG}circle"]
    hx, hy, hr = (float(hand.get(k)) for k in ("cx", "cy", "r"))
    stroke = float(hand.get("stroke-width", "0")) / 2
    box = (hx - hr - stroke, hy - hr - stroke, hx + hr + stroke, hy + hr + stroke)
    assert hy < head_top, f"{concept}: the hand at y={hy} is not above the head top {head_top}"
    (arcs,) = _by_class(svg, "wave-arcs")
    for path in [el for el in arcs.iter() if el.tag == f"{_SVG}path"]:
        box = _union(box, _arc_box((hx, hy), path))
    _, _, width, _ = _viewbox(_root(svg))
    assert box[0] >= 0 and box[2] <= width and box[1] >= 0, f"{concept}: the wave runs to {box}"
    (figures,) = _by_class(svg, "figures")
    dy = _group_dy(figures)
    bubble = _rect_of(next(el for el in figures.iter() if el.tag == f"{_SVG}rect"))
    bubble_rect = (bubble.x, bubble.y + dy, bubble.x + bubble.w, bubble.y + bubble.h)
    assert _disjoint(box, bubble_rect), f"{concept}: the wave runs into the speech bubble"
    for other in _figure_boxes(figures):
        assert _disjoint(box, other), f"{concept}: the wave runs into the figure at {other}"


@pytest.mark.parametrize("concept", DEIXIS_TIME)
def test_the_clock_turns_forward_for_will_be_and_back_for_was(concept: str) -> None:
    """One number apart: the sweep flag, and the side of the face the head ends on."""
    (clock,) = _parse(render_spatial_svg(concept)).clocks
    if concept in DEIXIS_FUTURE:
        assert clock.sweep == 1, f"{concept}: will-be must turn clockwise"
        assert clock.tip_x > clock.cx, f"{concept}: the arrowhead must end right of {clock.cx}"
    else:
        assert clock.sweep == 0, f"{concept}: was must turn anticlockwise"
        assert clock.tip_x < clock.cx, f"{concept}: the arrowhead must end left of {clock.cx}"


@pytest.mark.parametrize("concept", DEIXIS_TIME)
def test_no_arrow_in_a_time_picture_spans_more_than_the_clock(concept: str) -> None:
    """The old sideways arrow is gone: it pointed by room, not by time."""
    svg = render_spatial_svg(concept)
    assert _parse(svg).arrow is None, "the sideways shaft is back"
    limit = 2 * (_CLOCK_ARC_R + 12)
    for el in _root(svg).iter():
        if el.tag == f"{_SVG}line" and "ground" not in _classes(el):
            assert abs(float(el.get("x1")) - float(el.get("x2"))) <= limit
        if el.tag == f"{_SVG}polygon":
            xs = [float(point.split(",")[0]) for point in el.get("points").split()]
            assert max(xs) - min(xs) <= limit


@pytest.mark.parametrize("concept", DEIXIS_GEN)
def test_the_lid_is_the_accent_and_the_pot_is_the_thing(concept: str) -> None:
    """The word is about the pot, lit as every referent is; the lid is what belongs to it."""
    svg = render_spatial_svg(concept)
    (pot,), (lid,) = _by_class(svg, "pot-body"), _by_class(svg, "lid")
    assert pot.get("fill") == _by_class(render_spatial_svg("this_both"), "ball")[0].get("fill")
    assert lid.get("fill") == _by_class(render_spatial_svg("toward"), "head")[0].get("fill")


@pytest.mark.parametrize("concept", ASKING)
def test_the_question_mark_is_on_the_board_in_the_background_colour(concept: str) -> None:
    """Its contrast is then the measured accent-on-background pair, which the palette test holds."""
    svg = render_spatial_svg(concept)
    (board,) = _parse(svg).boards
    (hook,), (dot,) = _by_class(svg, "question"), _by_class(svg, "question-dot")
    background = _root(svg)[0].get("fill")
    assert (hook.get("stroke"), dot.get("fill")) == (background, background)
    x0, y0, x1, y1 = _extent(dot)
    assert board.x < x0 and x1 < board.x + board.w and board.y < y0 and y1 < board.y + board.h
