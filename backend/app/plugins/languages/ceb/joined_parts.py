"""How a Cebuano marker joined to its host is written: the parts line of ``kog``, ``unsay``, ``daghang``.

Moved here from core ``app/srs/transcript.py`` (tunatale-xz8x, owner 2026-12-15: core stays
language-free); the rule is tunatale-u8nz.37's, from Wolff 3 F 2. The reading itself (which
marker a word carries) comes from the lemma table's marker column; this module only writes it.
"""

from __future__ import annotations

# Marker -> the tail it is written as. ``y`` is written bare (it is its own particle, Wolff's
# headword y); the others name the marker they shorten.
_TAILS = {"y": "y", "og": "g", "ug": "g", "sa": "s", "si": "s"}
# nga, ang and ni share one tail, chosen by the host: g after an n-final host, ng otherwise.
_LINKER_TAILS = ("nga", "ang", "ni")


def joined_parts(lemma: str, markers: tuple[str, ...]) -> str | None:
    """A joined word's parts: ``ko + -g (og)``, ``unsa + -y``; None for no marker, or more than one.

    The host decides, not the surface: ``igsoong`` is igsuon + g (tunatale-iiwm.16, F4). A word
    with more than one marker gets its line from the course instead.
    """
    if len(markers) != 1:
        return None
    marker = markers[0]
    if marker == "y":
        return f"{lemma} + -y"
    if marker in _TAILS:
        tail = _TAILS[marker]
    elif marker in _LINKER_TAILS:
        tail = "g" if lemma.endswith("n") else "ng"
    else:
        return None
    return f"{lemma} + -{tail} ({marker})"
