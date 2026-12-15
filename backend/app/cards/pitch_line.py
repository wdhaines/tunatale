"""A sentence's pitch line as SVG, from a level per syllable (tunatale-h0q3.46).

Wolff draws a stepped line over every Basic Sentence: each syllable sits at a level
from 1 (low) to 4 (high), and the line breaks where he writes a pause. A lesson
file may give a line those levels as ``pitch``::

    {"words": [["Maqáyung", [2, 2, 2]], ["búntag", [4, 3]]], "pauses": [0]}

(``pauses``: the index of each word a pause follows). This module draws them; it
knows nothing of any language, and the levels are course data, never repo data.

The drawing goes on the card's back as ``<img src>`` SVG media, so it is a
standalone document with its own namespace. It carries its own colours: a light
line and light words on a transparent ground, for the dark card the owner reads
(Anki on Android in night mode, owner 2026-12-14), as the course's Kindle pictures do.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from xml.sax.saxutils import escape

LINE = "#9FD8DD"  # light teal, the dark theme's accent family
TEXT = "#C4C7CB"  # the dark theme's muted ink
SYLLABLE = 26  # px a syllable's step takes at least
CHAR = 9.5  # px per letter of a word's label, so a long word gets the room its letters need
GAP = 12  # px between words
PAUSE = 26  # px between words a pause separates
STEP = 9  # px between levels
TOP = 6
LABEL = 15  # font size of the words
PAD = 4


def canonical(raw: object, path: str = "pitch") -> str:
    """*raw* checked and written as the one JSON string a card stores; ValueError names what is wrong."""
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must be an object")
    words = raw.get("words")
    if not isinstance(words, list) or not words:
        raise ValueError(f"{path} words must be a non-empty list")
    for i, entry in enumerate(words):
        ok = (
            isinstance(entry, list)
            and len(entry) == 2
            and isinstance(entry[0], str)
            and entry[0].strip()
            and isinstance(entry[1], list)
            and entry[1]
            and all(type(level) is int and 1 <= level <= 4 for level in entry[1])
        )
        if not ok:
            raise ValueError(f"{path} words[{i}] must be [word, [levels 1-4]]")
    pauses = raw.get("pauses", [])
    if not isinstance(pauses, list) or not all(type(p) is int and 0 <= p < len(words) - 1 for p in pauses):
        raise ValueError(f"{path} pauses must be word indices before the last word")
    return json.dumps(
        {"words": [[w, list(levels)] for w, levels in words], "pauses": sorted(set(pauses))}, ensure_ascii=False
    )


def render_svg(pitch: str) -> str:
    """The pitch line *pitch* (a :func:`canonical` string) as a standalone SVG document."""
    data = json.loads(pitch)
    pauses = set(data["pauses"])
    y_of = {level: TOP + (4 - level) * STEP for level in range(1, 5)}
    base = TOP + 3 * STEP
    d: list[str] = []
    labels: list[str] = []
    x = PAD
    joined = False
    for i, (word, levels) in enumerate(data["words"]):
        width = max(len(levels) * SYLLABLE, len(word) * CHAR)
        step = width / len(levels)
        for k, level in enumerate(levels):
            y = y_of[level]
            start = x + k * step
            d.append(f"V {y}" if joined else f"M {start:.1f} {y}")
            d.append(f"H {start + step:.1f}")
            joined = True
        labels.append(
            f'<text x="{x + width / 2:.1f}" y="{base + LABEL + 8}" text-anchor="middle">{escape(word)}</text>'
        )
        x += width
        # The next word's first step runs back across the gap, unless a pause breaks the line.
        joined = i not in pauses
        x += GAP if joined else PAUSE
    width = x - GAP + PAD
    height = base + LABEL + 14
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height}" '
        f'viewBox="0 0 {width:.0f} {height}">'
        f'<path d="{" ".join(d)}" fill="none" stroke="{LINE}" stroke-width="2.5" stroke-linejoin="round"/>'
        f'<g fill="{TEXT}" font-family="Roboto, system-ui, sans-serif" font-size="{LABEL}">{"".join(labels)}</g>'
        "</svg>"
    )


def media_name(pitch: str) -> str:
    """The drawing's media file name: the same levels always name the same file."""
    return f"pitch_{hashlib.sha256(render_svg(pitch).encode()).hexdigest()[:12]}.svg"


def write_pitch_media(pitch: str, media_dir: Path) -> str:
    """Write the drawing into *media_dir* unless it is there; return its name."""
    name = media_name(pitch)
    path = media_dir / name
    if not path.exists():
        path.write_text(render_svg(pitch), encoding="utf-8")
    return name
