"""The IPA-plan marks converter (tunatale-tegj.5, port of the research ``marks.py``).

Every row of the table below was measured on the research file
(``gemini38-round4-2026-12/marks.py``, ``EXAMPLES``) on 2026-12-13, and is
compared NFC-normalised because the marks are combining accents. The two
glottal policies are both pinned: the design uses ``glottal=False`` (no final
glottal mark, the stress acute stays), while ``glottal=True`` is round 4's
original.

The converter never guesses. A word whose vowel-letter count differs from its
IPA syllable count, a text whose token count differs from its readings, and a
token that holds no word at all are each a ``ConvertError``.
"""

from __future__ import annotations

import unicodedata

import pytest

from app.plugins.languages.ceb.marks import ConvertError, mark_text, mark_word

# (word, IPA, glottal=False, glottal=True) — the research file's own table.
ROWS = [
    ("nilakaw", "ni.la.ˈkaw", "nilakáw", "nilakáw"),
    ("dinha", "ˈdin.haʔ", "dínha", "dínhà"),
    ("banawa", "ba.ˈna.waʔ", "banáwa", "banáwà"),
    ("duong", "du.ʔuŋ", "du-ong", "du-ong"),
    ("paduong", "pa.ˈdu.ʔuŋ", "padú-ong", "padú-ong"),
    ("buok", "bu.ˈʔuk", "bu-ók", "bu-ók"),
    ("kapitol", "ka.pi.ˈtul", "kapitól", "kapitól"),
    ("ngita", "ŋi.taʔ", "ngita", "ngità"),
    ("pangita", "pa.ˈŋi.taʔ", "pangíta", "pangítà"),
    ("ta", "ta", "ta", "ta"),
]


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


@pytest.mark.parametrize(("word", "ipa", "no_glottal", "with_glottal"), ROWS)
def test_the_research_table_row_by_row(word: str, ipa: str, no_glottal: str, with_glottal: str) -> None:
    assert _nfc(mark_word(word, ipa)) == _nfc(no_glottal)
    assert _nfc(mark_word(word, ipa, glottal=True)) == _nfc(with_glottal)


def test_a_whole_text_is_marked_by_position_and_its_punctuation_kept() -> None:
    phonemes = {"a": "ˈa.sa", "b": "ka", "c": "pa.ˈdu.ʔuŋ"}

    assert _nfc(mark_text("Asa ka paduong?", phonemes)) == _nfc("Ása ka padú-ong?")


def test_the_glottal_policy_reaches_a_whole_text_too() -> None:
    assert _nfc(mark_text("dinha", {"x": "ˈdin.haʔ"}, glottal=True)) == _nfc("dínhà")


def test_a_word_whose_vowels_and_syllables_disagree_is_refused() -> None:
    with pytest.raises(ConvertError):
        mark_word("tubig", "ˈtu.big.ka")


def test_a_text_with_a_different_number_of_readings_is_refused() -> None:
    with pytest.raises(ConvertError):
        mark_text("a b", {"x": "a"})


def test_a_token_with_no_word_in_it_is_refused() -> None:
    """Pure punctuation has nothing to mark and nothing to stand for a reading."""
    with pytest.raises(ConvertError):
        mark_text("…", {"x": "a"})


# --- the spelling a 3.8 request is sent in (tunatale-tegj.18) ---------------------------------------
#
# Owner's ear, follow-up 1 (2026-12-14), 10 lines each drawn as written and with the doubled vowel
# hyphenated, order shuffled: hyphen preferred 4 (A-a mangutana, A-a diay, O-o., Na-ay), both fine 2
# (O-o Mahimo ka-ayo, Ma-ayong), as written 1 (ba-ay was said "balay"), neither 3. "Tu-as Banawa." beat
# the latest "Tuas Banawa." take, which the added-letters check had failed 8 of 8 times ("Tua sa").

from app.plugins.languages.ceb.marks import spell_for_tts  # noqa: E402

SPELLED = [
    ("Aa, mangutana ta.", "A-a, mangutana ta."),
    ("Oo.", "O-o."),
    ("Oo. Mahimo kaayo.", "O-o. Mahimo ka-ayo."),
    ("Naay tawo ay, pangutan-a.", "Na-ay tawo ay, pangutan-a."),
    ("Maayong buntag Noy.", "Ma-ayong buntag Noy."),
    ("naa", "na-a"),
    ("Tuas Banawa.", "Tu-as Banawa."),
    ("tuas", "tu-as"),
    # baay is balay with its l lost, a long vowel (Wolff: baay, no glottal); hyphenated it was said "balay".
    ("Perla, asa man tong baay ni Misis Abellana?", "Perla, asa man tong baay ni Misis Abellana?"),
    ("Mangadto ta ron?", "Mangadto ta ron?"),
    # Already split by the marks (a piece's reading), or accented: one hyphen, never two.
    ("ka-áyo", "ka-áyo"),
    ("ba-ay", "ba-ay"),
    ("Tu-as", "Tu-as"),
    ("aá", "a-á"),
    ("aaa", "a-a-a"),
]


@pytest.mark.parametrize(("text", "sent"), SPELLED)
def test_a_doubled_vowel_is_sent_split_and_tuas_as_tu_as(text: str, sent: str) -> None:
    assert spell_for_tts(text) == unicodedata.normalize("NFC", sent)


@pytest.mark.parametrize(("text", "sent"), SPELLED)
def test_the_spelling_is_its_own_fixed_point(text: str, sent: str) -> None:
    assert spell_for_tts(spell_for_tts(text)) == spell_for_tts(text)


def test_the_spelling_is_the_cebuano_plugins_and_no_other_languages() -> None:
    from app.languages import get_tts_spelling_for_tts_locale

    assert get_tts_spelling_for_tts_locale("ceb-PH") is spell_for_tts
    assert get_tts_spelling_for_tts_locale("nb-NO") is None
    assert get_tts_spelling_for_tts_locale("xx-XX") is None
