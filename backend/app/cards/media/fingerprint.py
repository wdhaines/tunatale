"""A picture's fingerprint, and when two fingerprints are one drawing (tunatale-iiwm.15).

LanGeek serves the same drawing under different bytes for near-identical senses
(karon's 'now' drawing came back for kasamtangan's 'currently' on a lighter
ground), so the exact sha256 guard in ``image_digest_owner`` let a second card
show it. A fingerprint is two parts, as hex:

* a 1024-bit difference hash: the picture shrunk to 33x32 grey, one bit per
  pair of horizontal neighbours (is the left one brighter). It reads the
  drawing's edges and ignores a change of ground or of compression;
* an 8x8 RGB thumbnail, because the hash is colour-blind: LanGeek's 'blue' and
  'red' are one splash in two colours, 7 bits apart.

The thresholds were measured on the 1,734 live LanGeek files (2026-12-04): every
byte-distinct pair within 6 bits is the same drawing, and the first pair that
differs in meaning (the clock at 10:00 and at 3:00) is 8 bits apart. A 64-bit
hash cannot do this: one family-tree drawing with its arrow on another person
(brother, father, wife) scores 0. Pictures are decoded by ffmpeg, already a
hard dependency of the audio pipeline.
"""

from __future__ import annotations

import logging
import subprocess

logger = logging.getLogger(__name__)

#: Two pictures whose edge hashes differ in at most this many bits may be one drawing.
NEAR_COPY_BITS = 6
#: ...and only when their thumbnails differ by less than this, per channel on average.
NEAR_COPY_COLOUR = 10.0

_HASH_W, _HASH_H = 32, 32
_THUMB = 8
_HASH_HEX = _HASH_W * _HASH_H // 4
_THUMB_BYTES = _THUMB * _THUMB * 3


def _decode(data: bytes, vf: str, size: int) -> bytes | None:
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", "pipe:0", "-frames:v", "1", "-vf", vf, "-f", "rawvideo", "pipe:1"],
        input=data,
        capture_output=True,
        check=False,
    )
    return proc.stdout if proc.returncode == 0 and len(proc.stdout) == size else None


def image_fingerprint(data: bytes) -> str | None:
    """The picture's fingerprint (see the module docstring), or ``None`` when ffmpeg cannot read it."""
    if not data:
        return None
    grey = _decode(data, f"scale={_HASH_W + 1}:{_HASH_H}:flags=area,format=gray", (_HASH_W + 1) * _HASH_H)
    thumb = _decode(data, f"scale={_THUMB}:{_THUMB}:flags=area,format=rgb24", _THUMB_BYTES)
    if grey is None or thumb is None:
        logger.info("no fingerprint: ffmpeg could not read %d bytes as a picture", len(data))
        return None
    bits = 0
    for row in range(_HASH_H):
        line = grey[row * (_HASH_W + 1) : (row + 1) * (_HASH_W + 1)]
        for col in range(_HASH_W):
            bits = bits << 1 | (line[col] > line[col + 1])
    return f"{bits:0{_HASH_HEX}x}{thumb.hex()}"


def near_copy(a: str | None, b: str | None) -> bool:
    """Are the two fingerprints one drawing? A missing fingerprint is never a copy."""
    if not a or not b:
        return False
    edges = bin(int(a[:_HASH_HEX], 16) ^ int(b[:_HASH_HEX], 16)).count("1")
    if edges > NEAR_COPY_BITS:
        return False
    ta, tb = bytes.fromhex(a[_HASH_HEX:]), bytes.fromhex(b[_HASH_HEX:])
    return sum(abs(x - y) for x, y in zip(ta, tb, strict=True)) / _THUMB_BYTES < NEAR_COPY_COLOUR
