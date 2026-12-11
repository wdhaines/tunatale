"""The Cebuano chunk planner: breakdown chunk → IPA, read off the spelling.

Cebuano has no pronunciation lexicon, so the planner in
``app.plugins.languages.ceb.phoneme_plan`` is a thin language-specific
configuration of the shared spelling logic in ``app.audio.spelled_ipa``. The
tables are the only thing Cebuano brings to it, and the two entries that are not
plain Latin letters are the ones worth reading twice:

* ``-`` → ``ʔ``. In Cebuano the hyphen is not punctuation on a word but a
  letter: it marks the glottal stop of a final vowel (kanus-a, pag-anhi,
  mag-ampo). Tagalog's planner strips ``\\W+`` off both ends of a word and would
  reduce ``-a`` to ``a``; this one strips only the sentence-punctuation set, and
  the two tables differ precisely so the hyphen survives.
* ``'`` → silent. A contraction mark, not a sound: napulo'g is three syllables
  and the apostrophe contributes nothing between them.

The syllabifier is the shared one (``syllabify_word`` falls back to the core
default for a language with no ``syllabifier_fn`` of its own) because that is
the function the breakdown's spans come from — see the last test, which pins
that rather than trusting it.
"""

from __future__ import annotations

import pytest

from app.audio.spelled_ipa import SpelledPhonemePlanner
from app.languages import get_phoneme_planner
from app.plugins.languages.ceb.phoneme_plan import create_phoneme_planner


@pytest.fixture
def planner() -> SpelledPhonemePlanner:
    return create_phoneme_planner()


@pytest.mark.parametrize(
    ("word", "span", "expected"),
    [
        ("inyong", (0, 2), "ʔin.joŋ"),
        ("inyong", (0, 1), "ˈʔin"),
        ("inyong", (1, 2), "ˈjoŋ"),
        ("akong", (0, 1), "ˈʔa"),
        ("akong", (1, 2), "ˈkoŋ"),
        ("pamilya", (0, 3), "pa.ˈmil.ja"),  # Wolff pamílya
        ("pamilya", (1, 2), "ˈmil"),
        ("pamilya", (1, 3), "mil.ja"),
        ("pahasubo", (2, 4), "su.bo"),
        ("sa", (0, 1), "ˈsa"),
        # The hyphen rows are what the Cebuano ``"-"`` entry buys: without it
        # ``kanus-a`` would come out ``kanusa``, and the final syllable would
        # open on a glottal stop the spelling never mentions.
        ("kanus-a", (0, 3), "ka.ˈnus.ʔa"),  # Wolff kanús-a
        ("kanus-a", (2, 3), "ˈʔa"),
        # The source word carries the question mark the lesson wrote; the
        # stripping takes it off, and the pieces come back the same as for the
        # bare word.
        ("lubong?", (1, 2), "ˈboŋ"),
    ],
)
def test_a_fragment_is_read_off_the_spelling(planner, word, span, expected):
    assert planner.plan_chunk(word, span) == expected


@pytest.mark.parametrize("span", [(0, 3), (1, 3), (0, 0), (2, 1)])
def test_a_span_that_does_not_fit_the_word_gets_no_ipa(planner, span):
    assert planner.plan_chunk("inyong", span) is None


def test_a_caption_naming_other_letters_gets_no_ipa(planner):
    """A lesson stored before the boundaries moved: the span says "in", the
    caption says "yong", and the audio would play a syllable it does not name."""
    assert planner.plan_chunk("inyong", (0, 1), chunk_text="yong") is None
    assert planner.plan_chunk("inyong", (1, 2), chunk_text="inyong") is None


def test_a_caption_naming_the_right_letters_is_accepted(planner):
    assert planner.plan_chunk("inyong", (0, 1), chunk_text="in") == "ˈʔin"
    assert planner.plan_chunk("inyong", (0, 2), chunk_text="inyong") == "ʔin.joŋ"
    assert planner.plan_chunk("inyong", (1, 2), chunk_text="Yong") == "ˈjoŋ"


def test_the_apostrophe_is_a_silent_contraction_mark(planner):
    # napulo'g: three syllables, and the mark is not a sound between them.
    assert planner.plan_chunk("napulo'g", (0, 3)) == "na.pu.loɡ"


def test_a_punctuation_marked_source_word_still_splits_the_same_way(planner):
    assert planner.plan_chunk('"inyong,"', (1, 2)) == "ˈjoŋ"


def test_the_registry_serves_a_cebuano_planner():
    planner = get_phoneme_planner("ceb")
    assert isinstance(planner, SpelledPhonemePlanner)
    assert planner.plan_chunk("inyong", (1, 2)) == "ˈjoŋ"


def test_the_planner_cuts_words_the_way_the_breakdown_does(planner):
    """The spans are only meaningful if the syllabifier is the breakdown's.

    A planner splitting a word differently from ``build_word_breakdown_spans``
    would point every span at the wrong letters, and every row above would still
    pass — so this is the test that makes the others mean anything.
    """
    from app.generation.section_builder import build_word_breakdown_spans
    from app.generation.syllabify import syllabify_word

    for word in ("inyong", "pamilya", "kanus-a", "pahasubo"):
        assert syllabify_word(word, "ceb") == planner._syllabify(word), word
        chunks = [c for c in build_word_breakdown_spans(word, "ceb") if c.span is not None]
        assert chunks, f"{word} carries no provenance at all — the fixture stopped testing the planner"
        for chunk in chunks:
            assert planner.plan_chunk(word, chunk.span, chunk_text=chunk.text) is not None, (word, chunk)


def test_a_reading_shows_where_its_syllables_part(planner):
    """Every Cebuano reading of two syllables or more has a dot at each break (tunatale-ve4p.24).

    Run together, the stop between two like vowels was lost on the voice these
    readings go to: miinom as /miʔinom/ ran its i's into one in 9 takes of 9,
    and as /mi.ʔi.nom/ kept the stop in 6 of 8 (2026-10-13; plain text 7 of 7).
    The owner's call was to write the break everywhere, so a drilled form, a
    piece of two syllables and a word of a line all carry it. A lone syllable
    has no break to show, and a reading written by hand is left as written.
    """
    assert planner.plan_word("miinom") == "mi.ʔi.nom"
    assert planner.plan_word("miadto") == "mi.ʔad.to"
    assert planner.plan_chunk("moadto", (1, 3), chunk_text="adto") == "ʔad.to"
    assert planner.plan_line_word("Oo,") == "ʔo.ʔo"
    assert planner.plan_chunk("moadto", (0, 1)) == "ˈmo"
    assert planner.plan_word("mga") == "maˈŋa"
    assert planner.plan_line_word("Jimenez") == "himɛnɛs"
    # An Enunciated line asks for its words run together (synth_plan).
    assert planner.plan_line_word("Oo,", run_together=True) == "ʔoʔo"
    assert planner.plan_line_word("kaayo", run_together=True) == "kaʔajo"


def test_mga_is_said_manga_not_as_spelled(planner):
    """The plural marker is spelled "mga" and said "manga": the spelling does
    not write the vowel or the velar nasal, so no letter rule can produce it.
    Found auditing the planner on 2026-09-25 (it gave "ˈmɡa"), and it is one of
    the most frequent words in any lesson, so the drill would teach it wrong."""
    assert planner.plan_chunk("mga", (0, 1)) == "maˈŋa"
    assert planner.plan_chunk("Mga", (0, 1), chunk_text="Mga") == "maˈŋa"


def test_a_word_without_an_override_is_still_spelled(planner):
    """Control: the override table is an exception list, not a lookup that
    replaces the letter rules."""
    assert planner.plan_chunk("sa", (0, 1)) == "ˈsa"


# ---------------------------------------------------------------------------
# plan_word: the WHOLE word, for a multi-word drill step
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        # "ilubong ugma", the phrase the user heard as "ilubong uglak" — the row
        # this method exists for. A vowel-initial first syllable opens on a
        # glottal stop; more than one syllable carries Wolff's stress when he
        # settles it (úgmà, which also ends in his glottal stop) and none when
        # he does not list the word (ilubong).
        ("ilubong", "ʔi.lu.boŋ"),
        ("ugma", "ˈʔuɡ.maʔ"),
        # One syllable: the lone-syllable stress mark, and the glottal onset.
        ("ang", "ˈʔaŋ"),
        # The lesson's punctuation is stripped, and a consonant-initial word has
        # no glottal onset to write.
        ("lubong?", "lu.ˈboŋ"),
        # The override still applies: it is keyed on a span covering the whole
        # word, which is exactly what this is.
        ("mga", "maˈŋa"),
    ],
)
def test_a_whole_word_is_read_off_its_spelling(planner, word, expected):
    assert planner.plan_word(word) == expected


@pytest.mark.parametrize("word", ["", "?"], ids=["empty", "all_punctuation"])
def test_a_word_with_nothing_to_read_gets_no_ipa(planner, word):
    """Nothing to spell: an empty or all-punctuation word is plain text, and a
    caller that treated it as an empty reading would speak a silence."""
    assert planner.plan_word(word) is None


# ---------------------------------------------------------------------------
# A word inside a LINE (tunatale-tyfk): the Enunciated sections give the voice
# the reading of the whole line, and two things about a word change there.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        # The lone syllable's stress mark is dropped. It marks sa, si, ka, ang
        # and nothing else, which in a sentence is exactly backwards: those are
        # the words nobody stresses.
        ("sa", "sa"),
        ("si", "si"),
        ("ka", "ka"),
        ("ang", "ʔaŋ"),
        # Longer words read as they always did.
        ("Buntag", "bun.taɡ"),
        ("Naglakaw", "naɡ.la.kaw"),
        ("Maayong", "ma.ʔa.joŋ"),
        ("Kumusta", "ku.mus.ta"),
        ("kanus-a", "ka.nus.ʔa"),
        # The override keeps its own mark: that one is inside the word.
        ("mga", "maˈŋa"),
    ],
)
def test_a_word_in_a_line_is_read_without_the_lone_syllable_mark(planner, word, expected):
    assert planner.plan_line_word(word) == expected


@pytest.mark.parametrize(
    ("name", "expected", "spelled"),
    [
        ("Jimenez", "himɛnɛs", "dʒi.mɛ.nɛz"),
        ("Paul", "pol", "pa.ʔul"),
        ("Liza", "lisa", "li.za"),
    ],
)
def test_a_name_the_spelling_misreads_has_its_line_reading(planner, name, expected, spelled):
    """The three the user heard corrected, in every round of the listening test.

    Borrowed names keep their own spelling, and the letter rules read it as
    Cebuano. The correction applies to a word in a LINE only: the key-phrase
    drill is unchanged by this work, so a whole-word chunk still reads as
    spelled until someone has listened to that too.
    """
    assert planner.plan_line_word(name) == expected
    assert planner.plan_line_word(f"{name}.") == expected
    assert planner.plan_word(name) == spelled


@pytest.mark.parametrize("word", ["", "?", "3", "..."])
def test_a_line_word_with_nothing_to_read_gets_no_ipa(planner, word):
    """A bare stress mark is not a reading; the caller refuses the whole line."""
    assert planner.plan_line_word(word) is None


# ---------------------------------------------------------------------------
# Stress from Wolff, and sais (the owner's A/B, 2026-10-19)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        # The two the owner heard stressed wrong: Wolff lubóng, simbahán.
        ("lubong", "lu.ˈboŋ"),
        ("simbahan", "sim.ba.ˈhan"),
        ("semana", "sɛ.ˈma.na"),  # semána
        ("away", "ˈʔa.waj"),  # áway
        ("Lubong?", "lu.ˈboŋ"),  # the lesson's case and punctuation
    ],
)
def test_a_word_in_wolff_carries_his_stress(planner, word, expected):
    assert planner.plan_word(word) == expected


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("balay", "ba.laj"),  # baláy and bálay: two words, no way to choose
        ("tubig", "tu.biɡ"),  # tubíg and túbig
        ("miinom", "mi.ʔi.nom"),  # not a headword
    ],
)
def test_a_word_wolff_cannot_settle_stays_unmarked(planner, word, expected):
    assert planner.plan_word(word) == expected


def test_sais_is_wolffs_sayis(planner):
    """Six is spelled sais and said as Wolff's sayís: no glottal stop between
    a and i, which is what the letter rules give (/sa.ʔis/)."""
    assert planner.plan_word("sais") == "sa.ˈjis"


def test_a_line_word_is_left_as_the_owner_heard_it(planner):
    """Stress was heard on lone words; a line's request stays the one chosen by ear."""
    assert planner.plan_line_word("simbahan") == "sim.ba.han"
    assert planner.plan_line_word("simbahan", run_together=True) == "simbahan"


def test_a_spelling_that_says_nothing_is_passed_over(planner):
    """dyos has one syllable and no mark; aníyo has letters anyo does not. Each
    is skipped rather than allowed to veto the spelling that does settle it."""
    assert planner.plan_word("diyos") == "di.ˈjos"  # diyós
    assert planner.plan_word("anyo") == "ˈʔan.jo"  # ányo


def test_a_suffixed_word_wolff_does_not_list_reads_with_the_rules_stress(planner):
    """balaya is baláy + -a, not a headword: Wolff's §5.11 next-to-last syllable
    (tunatale-h0q3.10 B1, the planner reads marks through ``word_marks``)."""
    assert planner.plan_word("balaya") == "ba.ˈla.ja"


# ---------------------------------------------------------------------------
# The final glottal stop from Wolff's marks (tunatale-h0q3.10 B2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("dili", "di.liʔ"),  # dílì and dilî: the stress parts ways, the stop does not
        ("pangita", "pa.ŋi.taʔ"),  # pangítà and pangitâ
        ("nako", "ˈna.koʔ"),  # nákò
        ("ugma", "ˈʔuɡ.maʔ"),  # úgmà
        ("unya", "ʔun.ˈjaʔ"),  # unyâ
        ("Dili?", "di.liʔ"),  # the lesson's case and punctuation
    ],
)
def test_a_word_wolff_ends_in_a_stop_reads_with_one(planner, word, expected):
    assert planner.plan_word(word) == expected


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("asawa", "ʔa.ˈsa.wa"),  # asáwa
        ("kini", "ki.ˈni"),  # kiní
        ("dali", "da.li"),  # dáli and dalî: not every listing has the stop
        ("kaon", "ka.ʔon"),  # kâon: the stop is inside the word, not at its end
    ],
)
def test_a_word_that_ends_open_reads_as_before(planner, word, expected):
    assert planner.plan_word(word) == expected


def test_a_build_up_piece_with_the_last_syllable_carries_the_stop(planner):
    assert planner.plan_chunk("dili", (1, 2)) == "ˈliʔ"
    assert planner.plan_chunk("pangita", (1, 3)) == "ŋi.taʔ"
    assert planner.plan_chunk("pangita", (0, 2)) == "pa.ŋi"


def test_a_line_word_keeps_its_open_end(planner):
    assert planner.plan_line_word("dili") == "di.li"
    assert planner.plan_line_word("nako", run_together=True) == "nako"


# --- Wolff's own spelling, read as he writes it (tunatale-h0q3.99) -------------
#
# Wolff's spelling is phonemic: q is the glottal stop, an acute marks the stress,
# a grave a final glottal stop, a circumflex both. Read that way it needs no
# lexicon. The fixtures are his DICTIONARY forms (public domain, Gutenberg 40074)
# or invented: course-derived spellings stay out of this public repo.


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("siyá", "si.ˈja"),  # he/she: the acute stresses its syllable
        ("Sibú", "si.ˈbu"),  # Cebu: his letters, so no c read as k
        ("maqáyung", "ma.ˈʔa.juŋ"),  # q is a glottal stop, ng one sound
        ("dílì", "ˈdi.liʔ"),  # a grave ends the word on a stop, no stress
        ("bayâ", "ba.ˈjaʔ"),  # a circumflex is both
        ("kukakúla", "ku.ka.ˈku.la"),
        ("báybay", "ˈbaj.baj"),
        ("ákung", "ˈʔa.kuŋ"),  # a syllable opening on a vowel opens on a stop
        ("naq", "naʔ"),  # a final q, unmarked and unstressed
        ("búntag,", "ˈbun.taɡ"),  # sentence punctuation is not part of the word
        ("Búntag", "ˈbun.taɡ"),  # nor is a capital
        ("mga", "maˈŋa"),  # the word the letters cannot produce reads as it always has
    ],
)
def test_wolff_reading_reads_his_orthography(said: str, expected: str) -> None:
    from app.plugins.languages.ceb.phoneme_plan import wolff_reading

    assert wolff_reading(said) == expected


@pytest.mark.parametrize("said", ["", "...", "12"])
def test_wolff_reading_refuses_a_word_with_nothing_to_read(said: str) -> None:
    from app.plugins.languages.ceb.phoneme_plan import wolff_reading

    assert wolff_reading(said) is None


# --- The vowel letters come from the lesson's spelling (owner, 2026-12-10) ------
#
# Wolff's i and u also cover the modern e and o. The voice reads the vowel
# letters of the word as the lesson spells it, and Wolff's consonants and marks
# (stress, q): so kapitol says o, Cebu says Sebú, Fernandez says Pernándes.


@pytest.mark.parametrize(
    ("said", "written", "expected"),
    [
        ("kapitúl", "kapitol", "ka.pi.ˈtol"),
        ("muhátud", "mohatod", "mo.ˈha.tod"),
        ("túq", "to", "ˈtoʔ"),  # the stop and the stress survive
        ("muqádtu", "moadto", "mo.ˈʔad.to"),
        ("Sibú", "Cebu", "sɛ.ˈbu"),  # a name: Wolff's s, the lesson's e
        ("Pirnándis", "Fernandez", "pɛr.ˈnan.dɛs"),  # Wolff's p, the lesson's e
        ("kumústa", "kumusta", "ku.ˈmus.ta"),  # a u the lesson keeps stays u
        ("dílì", "dili", "ˈdi.liʔ"),  # a grave's stop survives
        ("ákung", "akong,", "ˈʔa.koŋ"),  # the written word's punctuation is not read
        ("uu", "Oo", "ʔo.ʔo"),
    ],
)
def test_wolff_reading_takes_its_vowel_letters_from_the_written_word(said: str, written: str, expected: str) -> None:
    from app.plugins.languages.ceb.phoneme_plan import wolff_reading

    assert wolff_reading(said, written) == expected


@pytest.mark.parametrize(
    ("said", "written"),
    [
        ("Sibú", "Cabu"),  # a vowel the said form cannot stand for: a is never i
        ("ádtu", "dto"),  # the counts differ
        ("sibú", "Cebuu"),
    ],
)
def test_wolff_reading_keeps_its_own_vowels_when_the_written_word_does_not_line_up(said: str, written: str) -> None:
    from app.plugins.languages.ceb.phoneme_plan import wolff_reading

    assert wolff_reading(said, written) == wolff_reading(said)


def test_wolff_reading_differs_from_the_modern_reading_where_the_letters_do() -> None:
    """The control: the same word read off its MODERN letters goes out the old way.

    Without this, a reader that ignored q and the marks would pass the table above
    only if the expectations were wrong; here the modern planner says Cebu with a k
    and siya unstressed, the two errors the owner heard (2026-12-09).
    """
    from app.plugins.languages.ceb.phoneme_plan import wolff_reading

    modern = create_phoneme_planner()
    assert modern.plan_line_word("Cebu") == "kɛ.bu"
    assert wolff_reading("Sibú") == "si.ˈbu"


# --- The planner reads a word from its `said` form when the lesson gives one ---


def test_plan_said_word_reads_wolffs_spelling(planner: SpelledPhonemePlanner) -> None:
    assert planner.plan_said_word("sibú") == "si.ˈbu"
    assert planner.plan_word("Cebu") == "kɛ.bu"  # control: the modern letters, unchanged


def test_plan_said_word_takes_the_vowels_of_the_written_word(planner: SpelledPhonemePlanner) -> None:
    assert planner.plan_said_word("sibú", "Cebu") == "sɛ.ˈbu"
    assert planner.plan_said_line_word("kapitúl", written="kapitol") == "ka.pi.tol"


def test_plan_said_word_refuses_a_said_form_with_nothing_to_read(planner: SpelledPhonemePlanner) -> None:
    assert planner.plan_said_word("...") is None


def test_a_planner_with_no_said_reader_reads_no_said_form() -> None:
    from app.plugins.languages.ceb.phoneme_plan import _LETTER_IPA

    bare = SpelledPhonemePlanner(_LETTER_IPA, {}, lambda w: [w])
    assert bare.plan_said_word("sibú") is None
    assert bare.plan_said_line_word("sibú") is None
    assert bare.plan_said_chunk("Cebu", (0, 1), "sibú") is None


@pytest.mark.parametrize(
    ("source", "span", "said", "chunk", "expected"),
    [
        ("Cebu", (0, 2), "sibú", None, "sɛ.ˈbu"),  # the whole word keeps its stress, the lesson its e
        ("Cebu", (1, 2), "sibú", None, "ˈbu"),  # a lone syllable is marked, as every drilled piece
        # A piece of several keeps the word's stress when the stressed syllable is
        # in it (tunatale-p5ua: unmarked, the voice said nagdalî's piece DA-li).
        ("maayong", (0, 2), "maqáyung", None, "ma.ˈʔa"),
        ("maayong", (1, 3), "maqáyung", "ayong", "ˈʔa.joŋ"),
        ("nagdali", (1, 3), "nagdalî", "dali", "da.ˈliʔ"),  # final stress and the final stop
        ("nagdali", (0, 2), "nagdalî", "nagda", "naɡ.da"),  # the stress is outside: no mark
        ("dili", (1, 2), "díliq", None, "ˈliʔ"),  # the final stop goes with the last syllable
    ],
)
def test_plan_said_chunk_takes_its_syllables_of_the_reading(
    planner: SpelledPhonemePlanner, source: str, span: tuple[int, int], said: str, chunk: str | None, expected: str
) -> None:
    assert planner.plan_said_chunk(source, span, said, chunk) == expected


@pytest.mark.parametrize(
    ("source", "span", "said", "chunk"),
    [
        ("Cebu", (0, 1), "sib", None),  # 2 written syllables, 1 said: no piece lines up
        ("Cebu", (0, 3), "sibú", None),  # the span does not fit the word
        ("Cebu", (0, 1), "sibú", "bu"),  # a stored chunk naming other letters
    ],
)
def test_plan_said_chunk_refuses_what_does_not_line_up(
    planner: SpelledPhonemePlanner, source: str, span: tuple[int, int], said: str, chunk: str | None
) -> None:
    assert planner.plan_said_chunk(source, span, said, chunk) is None


def test_plan_said_line_word_runs_together_on_request(planner: SpelledPhonemePlanner) -> None:
    assert "." not in (planner.plan_said_line_word("maqáyung", run_together=True) or ".")
    assert planner.plan_said_line_word("...") is None
