"""A picture's fingerprint, and when two are one drawing (tunatale-iiwm.15).

LanGeek serves the same drawing under different bytes for near-identical senses,
so the exact sha256 guard let a second card show it. The thresholds were measured
on 1,734 live LanGeek files (bead comment, 2026-12-04); the literal table below
holds the fingerprints of the pairs that fixed them.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.cards.media.fingerprint import image_fingerprint, near_copy

pytestmark = pytest.mark.ffmpeg

_FP = json.loads((Path(__file__).parent / "fixtures" / "langeek" / "fingerprints.json").read_text())


@pytest.mark.parametrize(
    ("a", "b"),
    [
        # karon's 'now' drawing, re-served for 'currently' on a lighter ground
        ("currently_ec5fd981", "currently_72abed19"),
        # presse's 'press' drawing, re-served for press's 'pressure'
        ("pressure_33240b87", "pressure_03c9cbc0"),
    ],
)
def test_the_same_drawing_under_different_bytes_is_a_near_copy(a, b):
    assert near_copy(_FP[a], _FP[b])


@pytest.mark.parametrize(
    ("a", "b"),
    [
        # one family tree, the arrow on another person: brother is not father
        ("brother_f5413e0b", "father_853d28cb"),
        # one splash, two colours: a colour word needs its colour
        ("blue_71260e56", "red_3744ef37"),
        # one clock face at 10:00 and at 3:00
        ("clock_2063236d", "oclock_cb5932f7"),
        # unrelated drawings
        ("currently_72abed19", "pressure_03c9cbc0"),
    ],
)
def test_a_different_picture_is_not_a_near_copy(a, b):
    assert not near_copy(_FP[a], _FP[b])


def test_a_fingerprint_is_its_own_near_copy():
    assert near_copy(_FP["clock_2063236d"], _FP["clock_2063236d"])


def _render(source: str, *, quality: int = 2) -> bytes:
    """A JPEG of an ffmpeg test pattern, made here so no picture is committed."""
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


def test_one_picture_saved_twice_at_different_quality_is_a_near_copy():
    fine = _render("testsrc2=size=320x240", quality=2)
    coarse = _render("testsrc2=size=320x240", quality=6)
    assert fine != coarse
    assert near_copy(image_fingerprint(fine), image_fingerprint(coarse))


def test_one_drawing_in_another_colour_is_not_a_near_copy():
    """Same edges, other colours: LanGeek's blue and red splash. The colour word needs its colour."""
    drawing = _render("testsrc2=size=320x240")
    recoloured = _render("testsrc2=size=320x240,hue=h=180")
    fp, fp2 = image_fingerprint(drawing), image_fingerprint(recoloured)
    assert bin(int(fp[:256], 16) ^ int(fp2[:256], 16)).count("1") <= 6, "the edges alone call it one drawing"
    assert not near_copy(fp, fp2)


def test_two_different_pictures_are_not():
    one = _render("testsrc2=size=320x240")
    other = _render("mandelbrot=size=320x240")
    assert not near_copy(image_fingerprint(one), image_fingerprint(other))


def test_the_fingerprint_is_256_bits_of_edges_then_an_8x8_colour_thumbnail():
    fp = image_fingerprint(_render("testsrc2=size=320x240"))
    assert fp is not None
    assert len(fp) == 256 + 8 * 8 * 3 * 2
    int(fp, 16)


@pytest.mark.parametrize("data", [b"", b"not a picture"])
def test_bytes_no_decoder_reads_have_no_fingerprint(data):
    assert image_fingerprint(data) is None


def test_a_missing_fingerprint_is_never_a_near_copy():
    assert not near_copy(None, _FP["clock_2063236d"])
    assert not near_copy(_FP["clock_2063236d"], None)
