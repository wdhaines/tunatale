"""A card's picture with a sentence band under it, as one SVG file (tunatale-fau0.7).

The band goes INTO the picture file, so TunaTale's Review card and Anki draw the
same front with no notetype field for it. The photo is embedded whole, as its own
bytes; the file it came from stays in the media dir, and the media row names it
(``media.base_filename``), so the band can be redrawn or taken off.
"""

from __future__ import annotations

import base64
import hashlib
import mimetypes
import re

from app.cards.sentence_band import _H, _W, FRAME_BAND, frame_band


def banded_svg(picture: bytes, filename: str, frame: str) -> bytes:
    """*picture* (the bytes of *filename*) over *frame*'s band. Raises ``ValueError`` for a frame that cannot be drawn."""
    band = frame_band(frame)
    mime = mimetypes.guess_type(filename)[0] or "image/jpeg"
    height = _H + FRAME_BAND
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_W} {height}" width="{_W}" height="{height}">'
        # White under it all: the ink is black, and a dark theme shows through a clear ground.
        f'<rect x="0" y="0" width="{_W}" height="{height}" fill="#ffffff"/>'
        f'<image x="0" y="0" width="{_W}" height="{_H}" preserveAspectRatio="xMidYMid meet" '
        f'href="data:{mime};base64,{base64.b64encode(picture).decode()}"/>'
        f"{band}</svg>"
    ).encode()


_BANDED = re.compile(r"band_.+_[0-9a-f]{8}\.svg")


def is_banded(filename: str) -> bool:
    """Whether *filename* is one ``banded_filename`` gives."""
    return _BANDED.fullmatch(filename) is not None


def banded_filename(base_filename: str, svg: bytes) -> str:
    """A new name for each banded picture: media sync compares names, so one is never overwritten in place."""
    return f"band_{base_filename.rsplit('.', 1)[0]}_{hashlib.sha256(svg).hexdigest()[:8]}.svg"
