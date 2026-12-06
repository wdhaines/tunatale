"""A Cebuano word spelled with Wolff's marks reads as its plain spelling does,
with the stress and glottal stop the marks name (tunatale-5555).

Found 2026-12-04: the syllabifier and the planner's letter table knew only the
plain vowels, so a marked vowel was a consonant to the one and silence to the
other. lamésa was cut lamé|sa and read /ˈlam.sa/, kapé was one syllable read
/ˈkap/, and the card voice was told "LAMÉ-sa". Every row here is the marked word
beside its plain control, so a fix that only moves the stress cannot pass.

Wolff's convention (``phoneme_plan._STRESS_MARKS``): the acute is stress, the
circumflex is stress with a glottal stop after its vowel, the grave alone is a
glottal stop and no stress.
"""

from __future__ import annotations

import unicodedata

import pytest

from app.cards.media.pipeline import _card_word_readings, fetch_card_media
from app.languages import get_phoneme_planner
from app.plugins.languages.ceb.syllabify import syllabify_cebuano_word


@pytest.mark.parametrize(
    ("marked", "plain"),
    [
        ("lamésa", "lamesa"),
        ("kapé", "kape"),
        ("baláy", "balay"),
        ("bátà", "bata"),
        ("dalî", "dali"),
        ("ádlaw", "adlaw"),
        ("simbahán", "simbahan"),
    ],
)
def test_a_marked_word_splits_where_its_plain_spelling_does(marked, plain):
    pieces = syllabify_cebuano_word(marked)
    assert "".join(pieces) == marked
    assert [_strip(p) for p in pieces] == syllabify_cebuano_word(plain)


def test_a_decomposed_mark_splits_like_a_composed_one():
    decomposed = unicodedata.normalize("NFD", "lamésa")
    assert syllabify_cebuano_word(decomposed) == ["la", "mé", "sa"]


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        # The mark is the stress, so the reading is the plain word's with it.
        ("lamésa", "la.ˈmɛ.sa"),
        ("kapé", "ka.ˈpɛ"),  # the plain kape stays unmarked: Wolff lists two
        ("baláy", "ba.ˈlaj"),
        ("simbahán", "sim.ba.ˈhan"),
        # A vowel that opens the word opens on a glottal stop, marked or not.
        ("ádlaw", "ˈʔad.law"),
        # A grave or a circumflex on the last vowel ends the word in a stop.
        ("bátà", "ˈba.taʔ"),
        ("dalî", "da.ˈliʔ"),
    ],
)
def test_a_marked_word_reads_with_the_stress_and_stop_its_marks_name(word, expected):
    assert get_phoneme_planner("ceb").plan_word(word) == expected


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("lamesa", "la.ˈmɛ.sa"),
        ("kape", "ka.pɛ"),
        ("adlaw", "ˈʔad.law"),
    ],
)
def test_the_plain_controls_read_as_before(word, expected):
    assert get_phoneme_planner("ceb").plan_word(word) == expected


def test_a_marked_card_word_keeps_its_vowel_in_the_card_reading():
    assert _card_word_readings("lamésa", "ceb", "table") == {"lamésa": "la.ˈmɛ.sa"}
    assert _card_word_readings("kapé", "ceb", "coffee") == {"kapé": "ka.ˈpɛ"}


@pytest.mark.parametrize(
    ("word", "spelling"),
    [("lamésa", "la-MÉ-sa"), ("kapé", "ka-PÉ")],
)
async def test_a_marked_card_word_names_its_own_stressed_syllable(word, spelling):
    sent: list[str | None] = []

    async def recording_tts(text, *, voice=None, phonemes=None, stress_spelling=None):
        sent.append(stress_spelling)
        return b"tts_mp3"

    await fetch_card_media(
        word,
        "no such sense",
        pixabay_key="key",
        language_code="ceb",
        forvo_enabled=False,
        normalize=False,
        image_query="",
        _tts_fn=recording_tts,
    )
    assert sent == [spelling]


def _strip(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
