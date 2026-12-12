"""Oracle for tunatale-u8nz.5: the Cebuano lemma table (stage 1, ROOTS).

LOCKED TESTS — orchestrator-authored 2026-09-26. An executor implements against
them and never edits them; a literal that looks wrong is a finding to report.

The user's design (2026-09-26): learn ROOTS first, then layer affixed forms on
top as inflection clozes (stage 2, not this file). So every affixed verb form
lemmatizes to its root, and a word that is its own dictionary headword keeps
itself. Measurements behind every literal:
``.beads-tasks/briefs/findings-u8nz5-cebuano-lemma-2026-09-26.md``.

Four families, each measured against ``scripts/local/kaikki/Cebuano.jsonl``
(sha256 60b7806d…, the copy the w4m7.5 spike fetched):

* LESSON forms: affixed forms that occur in the two live Cebuano lessons and
  whose root has a card in the deck. Wiktionary attests none of them in a
  conjugation table, so the builder must GENERATE them from the root.
* ATTESTED forms: a sample of the 716 surface→root pairs in Wiktionary's own
  ``ceb-infl-*`` tables, chosen to cover each rule the generator would get
  wrong (mang- assimilation, syncope, h-insertion, circumfixes).
* SELF headwords: nouns/adjectives that LOOK affixed and must stay themselves,
  mostly from ``ceb/data/base625.tsv``.
* The ``-ng`` / ``-g`` linker.

Added the same day, after measuring the live decks: words from the plugin's own
625 list that Wiktionary lacks, which must also stay themselves.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import settings
from app.languages import get_lemma_table_path
from app.srs.lemma_table import TableLemmatizer
from app.srs.lemmatizer import get_lemmatizer

# ── lesson forms: generated from the root (no Wiktionary table lists them) ────

LESSON_FORMS = {
    "naglakaw": "lakaw",
    "mangaon": "kaon",  # also attested; mang- + k-initial root drops the k
    "miinom": "inom",
    "moadto": "adto",
    "mitan-aw": "tan-aw",
    "motan-aw": "tan-aw",
    "mag-ampo": "ampo",  # mag- takes a hyphen before a vowel-initial root
    "nag-ampo": "ampo",
    "nagdula": "dula",
    "mianhi": "anhi",
    "pag-anhi": "anhi",
    "mobalik": "balik",
    "mouli": "uli",
    "mouban": "uban",
    "mag-uban": "uban",
    "magkita": "kita",
    "nakahibalo": "hibalo",
    "ilubong": "lubong",
    # Roots Wiktionary lists ONLY as adjectives: generation must cover ADJ
    # roots, not just VERB ones (tulog is adj-only, hilom adj/noun).
    "matulog": "tulog",
    "mihilom": "hilom",
}

# ── attested forms: Wiktionary's own conjugation tables ───────────────────────

ATTESTED_FORMS = {
    "mokaon": "kaon",
    "mikaon": "kaon",
    "nikaon": "kaon",
    "gihulat": "hulat",
    "hulaton": "hulat",
    "maghulat": "hulat",
    "naghulat": "hulat",
    "susiha": "susi",
    "misusi": "susi",
    "gibali": "bali",
    "balia": "bali",
    "manag-om": "dag-om",  # mang- + d → n
    "panag-om": "dag-om",
    "mamatayan": "batayan",  # mang- + b → m
    "mangitlog": "itlog",  # mang- + vowel keeps ng
    "tabak-on": "tabako",  # syncope before -on
    "matibuk-an": "tibuok",
    "gikan-an": "kaon",
    "kan-an": "kaon",
    "insultohon": "insulto",  # h-insertion after a vowel-final root
    "nakapasaylo": "pasaylo",
    "pasayloa": "pasaylo",
    "makaala": "ala",
    "idagan": "dagan",
    "modagan": "dagan",
    "nagdagan": "dagan",
    "madaot": "daot",
    "nalipay": "lipay",
}

VERB_CASES = list(LESSON_FORMS.items()) + list(ATTESTED_FORMS.items())

# ── self headwords: affix-shaped, and their own lemma ─────────────────────────

SELF_HEADWORDS = [
    "maayo",  # adj "good", not ma- + ayo
    "pagkaon",  # noun "food" — ALSO the attested pag- imperative of kaon (below)
    "magtutudlo",  # "teacher" (noun + verb headword), not tudlo
    "magdudula",  # "player", not dula
    "magsusulat",  # "writer", not sulat
    "makina",
    "kabayo",
    "masuso",
    "nawong",
    "mata",
    "napulo",
    "manok",
    "ilong",  # "nose": a final -ng is not a linker when the word is a headword
    "ako",
    "sila",
]

# Words in the plugin's own 625 list (ceb/data/base625.tsv) that Wiktionary does
# NOT have. Every one is a card in both learners' decks, and the generator would
# otherwise take each for an affixed form of a DIFFERENT card: orasan "clock" →
# oras "hour", kainit "heat" → init "hot", pangita "search" → kita "see".
# Measured 2026-09-26 against both live Cebuano DBs.
BASE_LIST_SELF = ["orasan", "kainit", "pangita"]

# ── the linker: -ng after a vowel, -g after n ─────────────────────────────────

LINKER = {
    "akong": "ako",
    "imong": "imo",
    "inyong": "inyo",
    "maayong": "maayo",
    "silang": "sila",
    "daghang": "daghan",  # n + g, not + ng
    # `karo` (a procession carriage) is ALSO a headword, so karo+ng competes;
    # the n+g source wins, as in Tagalog (naming → namin, never nami).
    "karong": "karon",
}

_CEB_DATA = Path(__file__).resolve().parents[1] / "app/plugins/languages/ceb/data"


@pytest.fixture(scope="module")
def real():
    # No skipif: a missing committed table is a failure, not a skip.
    path = get_lemma_table_path("ceb")
    assert path is not None and path.exists(), f"ceb lemma table missing: {path}"
    lemmatizer = TableLemmatizer("ceb", path)
    yield lemmatizer
    lemmatizer.close()


@pytest.mark.parametrize("surface,root", VERB_CASES)
def test_affixed_forms_lemmatize_to_their_root(real, surface, root):
    assert real.lemmatize(surface, "ceb") == root


@pytest.mark.parametrize("word", SELF_HEADWORDS)
def test_an_affix_shaped_headword_is_its_own_lemma(real, word):
    assert real.lemmatize(word, "ceb") == word


@pytest.mark.parametrize("word", BASE_LIST_SELF)
def test_a_625_list_word_wiktionary_lacks_is_its_own_lemma(real, word):
    assert real.lemmatize(word, "ceb") == word


@pytest.mark.parametrize("surface,base", LINKER.items())
def test_the_linker_strips_to_the_headword(real, surface, base):
    assert real.lemmatize(surface, "ceb") == base


def test_a_final_g_after_a_vowel_is_not_a_linker(real):
    # The linker after a vowel is -ng, so `tulog` is never `tulo` + g.
    assert real.lemmatize("tulog", "ceb") == "tulog"


# ── homographs: kept apart by part of speech, never collapsed ─────────────────


def _default(readings):
    defaults = [r for r in readings if r.is_default]
    assert len(defaults) == 1, readings
    return defaults[0]


def test_kita_keeps_a_pronoun_and_a_verb_reading(real):
    # The user's call (2026-09-26): kita is two cards, "we" and "see/meet",
    # told apart by part of speech. Bare `kita` defaults to the pronoun.
    readings = real.readings("kita")
    assert {r.upos for r in readings} >= {"PRON", "VERB"}
    assert all(r.lemma == "kita" for r in readings if r.upos in {"PRON", "VERB"})
    assert _default(readings).upos == "PRON"


def test_an_affixed_kita_is_the_verb_reading(real):
    reading = _default(real.readings("magkita"))
    assert (reading.upos, reading.lemma) == ("VERB", "kita")


def test_pagkaon_defaults_to_food_but_keeps_its_verb_reading(real):
    readings = real.readings("pagkaon")
    assert (_default(readings).upos, _default(readings).lemma) == ("NOUN", "pagkaon")
    assert any(r.upos == "VERB" and r.lemma == "kaon" and not r.is_default for r in readings)


def test_affixed_forms_are_generated_for_verb_and_adjective_roots_only(real):
    # balay "house" is a noun and nothing else. Generating mo-/mag- forms from
    # noun roots would flood the table with non-words that can collide with
    # real ones; a noun root gets no generated forms.
    assert real.readings("mobalay") == []
    assert real.readings("nagbalay") == []


# ── headwords that are only a form of another word (tunatale-ve4p.10) ─────────
# Added 2026-10-09, measured against the same extract. Wiktionary gives 605
# Cebuano verb forms an entry of their own whose every sense is "<form> of X"
# (557 imperatives). The table used to file each under itself, so the root
# reading was reachable only when a context tag happened to pick the first row.

FORM_OF_HEADWORDS = {
    "andama": "andam",
    "andami": "andam",
    "abangi": "abang",
    "hatagi": "hatag",
    "tan-awa": "tan-aw",
    "ligoa": "ligo",
}

# Verbs that are words of their own and only LOOK like a root plus an affix:
# naa is not na + -a, ania not ani + -a, pangita "search" not pang- + kita "see".
# A lesson's context tag (VERB) cannot tell the two VERB readings apart, so the
# table's default must stand under the tag as well.
OWN_VERBS = ["naa", "ania", "pangita", "tipi", "aproba", "paminaw"]


@pytest.mark.parametrize("surface,root", FORM_OF_HEADWORDS.items())
def test_a_headword_that_is_only_a_form_lemmatizes_to_its_root(real, surface, root):
    assert real.lemmatize(surface, "ceb") == root
    # No reading of its own survives: one would be a second VERB reading.
    assert surface not in {r.lemma for r in real.readings(surface)}


# Forms Cebuano builds on such a stem. All three occur in the news corpus
# (mabas-a 169 times, mahatagi 56, nagtinabangay 81) and each used to
# lemmatize to the stem, a word no card is keyed on.
STEM_FORMS = {
    "mabas-a": "basa",  # bas-a, the syncopated imperative of basa
    "mahatagi": "hatag",
    "nagtinabangay": "tabang",  # tinabangay, the reciprocal of tabang
    "magtinabangay": "tabang",
}


@pytest.mark.parametrize("surface,root", STEM_FORMS.items())
def test_a_form_built_on_a_form_of_stem_lemmatizes_to_the_root(real, surface, root):
    assert real.lemmatize(surface, "ceb") == root


@pytest.mark.parametrize("word", OWN_VERBS)
def test_a_verb_of_its_own_keeps_itself_with_and_without_a_verb_tag(real, word):
    assert real.lemmatize(word, "ceb") == word
    tagged = real.analyze_sentence_with_tags(word, "ceb", {0: "VERB"})
    assert [(a.lemma, a.upos) for a in tagged] == [(word, "VERB")]


def test_orasa_is_the_noun_hour_with_its_particle(real):
    # "Unsa orasa?" (what time is it): oras + the -a particle, not a verb form.
    # The generator's root + -a reading stays for the context resolver.
    readings = {(r.upos, r.lemma, r.is_default) for r in real.readings("orasa")}
    assert readings == {("NOUN", "oras", True), ("VERB", "oras", False)}


class TestFactory:
    @pytest.fixture(autouse=True)
    def _fresh_factory(self):
        get_lemmatizer.cache_clear()
        yield
        get_lemmatizer.cache_clear()

    # The id is not "stanza": conftest skips any test whose keywords contain the
    # word unless --run-stanza is given, and this test needs no model at all.
    @pytest.mark.parametrize("setting", [pytest.param("table", id="prod"), pytest.param("stanza", id="laptop")])
    def test_cebuano_is_served_by_its_table(self, monkeypatch, setting):
        # Cebuano has no sentence model, so its table IS its engine everywhere.
        monkeypatch.setattr(settings, "lemmatizer_type", setting)
        lem = get_lemmatizer("ceb")
        try:
            assert isinstance(lem, TableLemmatizer)
        finally:
            lem.close()


def test_the_wiktionary_derived_data_carries_attribution():
    text = (_CEB_DATA / "ATTRIBUTION.md").read_text(encoding="utf-8")
    assert "Wiktionary" in text
    assert "CC BY-SA 4.0" in text


# ── Wolff roots (rule 6b, tunatale-tofg.3, 2026-10-23) ──────────────────────────
#
# The owner, 2026-10-22: "I have non-roots in my deck new that should have been
# rooted", and "start with the base form of verbs but can add inflections at will".
# Each word below was a lesson word or a card in the live decks that day; the
# roots are the ones the owner chose when repairing the cards by hand.

WOLFF_ROOTED = {
    "mobilar": "bilar",  # a hand row: not in the news corpus rule 6b reads
    "moapil": "apil",  # apil is not in Wiktionary: spelled as the corpus spells the bare word
    "ibilin": "bilin",  # bilin: a hand row (Wiktionary lacks it); the e tells it from belen
    "nag-istorya": "istorya",
    "gikapoy": "kapoy",  # was its own ADJ headword
    "kasabot": "sabot",
    "mainit": "init",
    "malipayon": "lipay",  # ma-un
    "kakita": "kita",
    "nagtapok": "tapok",
    "dakpan": "dakop",  # §5.12 syncope
    "niay": "nia",  # a hand row: nia + y
    "mahimo": "himo",  # a hand row: an ADV, which rule 6b leaves alone
}

#: Words that keep themselves: a word of its own, or a live card that is its own word.
WOLFF_LEFT_ALONE = ["natawo", "babae", "kapehan", "bulawan", "habagatan", "kabalo", "pagkaon", "pangulo"]


@pytest.mark.parametrize("surface,root", WOLFF_ROOTED.items())
def test_a_word_wiktionary_leaves_unrooted_takes_its_wolff_root(real, surface, root):
    assert real.lemmatize(surface, "ceb") == root


@pytest.mark.parametrize("word", WOLFF_LEFT_ALONE)
def test_a_word_of_its_own_keeps_itself_against_wolffs_root(real, word):
    assert real.lemmatize(word, "ceb") == word


# ── contractions (rule 8, tunatale-u8nz.36, 2026-10-23) ─────────────────────────
#
# The owner, 2026-10-22: "the lemmatizer needs to handle contractions better;
# there's a section in chapter 3 of Beginning Cebuano on how that works."
# Wolff, Beginning Cebuano I, 3 F: every WRITTEN example (ug, nga and y; the sa/si
# ones are speech), in today's spelling, read as its host. Measured before rule 8:
# 8 of 26 of 3 F's forms reached their host.

CONTRACTED = {
    "mog": "mo",  # mu ug
    "balayng": "balay",  # baláy ni
    "daghag": "daghan",  # dághan ug: the n drops
    "bisag": "bisan",  # bisán ug
    "gyug": "gyud",  # gyud ug: a postpositive's final consonant drops
    "say": "usab",  # sab y, to sab's main spelling
    "lay": "lang",  # lang y: ng is one consonant
    "siyag": "siya",  # a basic sentence's siya + ug
    "kog": "ko",  # 11 times in the live lessons: ko + og
    # rule 4's and the hand rows', unchanged
    "daghang": "daghan",
    "kining": "kini",
    "walay": "wala",
    "unsay": "unsa",
}

#: 3 F's homographs: the word keeps its reading, and gains the contraction for the context resolver.
CONTRACTED_HOMOGRAPHS = {"may": "man", "sang": "usab", "tuong": "tuod"}

#: Words that look contracted and are not: the host an ungated rule read each as (measured).
NOT_CONTRACTED = {
    "bukas": "bukan",  # 'tomorrow': sa -> s is speech, not written
    "mas": "man",  # 'more'
    "subay": "suba",  # 'along': a word Wolff lists
    "matag": "mata",  # 'each'
    "angay": "anga",  # 'should'
    "inig": "inin",  # 'when': the news uses it 3x as often as inin
    "pag": "pa",  # the prefix, written apart
    "manag": "mana",  # the reciprocal prefix
}


@pytest.mark.parametrize("surface,host", CONTRACTED.items())
def test_a_written_contraction_reads_as_its_host(real, surface, host):
    assert real.lemmatize(surface, "ceb") == host


@pytest.mark.parametrize("surface,host", CONTRACTED_HOMOGRAPHS.items())
def test_a_homograph_keeps_its_reading_and_gains_the_contraction(real, surface, host):
    readings = real.readings(surface)
    assert real.lemmatize(surface, "ceb") != host
    assert host in {r.lemma for r in readings}


@pytest.mark.parametrize("word,false_host", NOT_CONTRACTED.items())
def test_a_word_that_only_looks_contracted_is_not_read_as_one(real, word, false_host):
    assert false_host not in {r.lemma for r in real.readings(word)}


# ── the owner's review of rule 8 (2026-10-23) ──────────────────────────────────
#
# Each row was settled against the news corpus's own sentences (and Wolff's
# dictionary), not by eye: a word capitalized in every use is a name or place.

#: Contractions rule 8 roots to the wrong host: the plain host it prefers is not
#: the word the news means ("aduna usay exemption" is usab + y, not usa + y).
CONTRACTED_RIGHT_HOST = {
    "basig": "basin",  # "kay basig mobalik", 'maybe': basin + ug, not basi
    "juy": "gyud",  # "wa juy uwan": jud + y, not jun + y
    "sigig": "sige",  # "sigig ihaw og pawikan": sigi (sige) + ug, not sigin
    "bayay": "baya",  # "duna bayay mahimo": baya + y, not bayan
    "usay": "usab",  # "aduna pa usay uban": usab + y, not usa
    "dayog": "dayon",  # "dayog duslak": dayon + og, not dayo 'visitor'
    "dayoy": "dayon",  # "naa na dayoy insidente"
}

#: Words that only look contracted: names and places (capitalized in every use),
#: English, Tagalog, acronyms, and words of their own. Each keeps itself.
NOT_CONTRACTED_REVIEWED = [
    # names and places
    "ninoy", "buboy", "sanoy", "biboy", "dodoy", "andog", "binoy", "sergey", "pandag", "litoy",
    "duray", "saloy", "lilay", "davey", "tayag", "dulay", "ibag", "panggay", "dulag", "basay",
    "anoy", "anog", "tanay", "duyag", "atoy", "mayag", "datoy", "kalamansig",
    "roy",  # Roy in 752 of 777 uses, not ron + y (tunatale-tofg.8 made ron a short form of karon)
    # English, Tagalog, acronyms
    "delay", "alley", "deg", "diy", "sag", "alay", "daloy", "sipag",
    # words of their own
    "pasakay",  # 'to board': pa- + sakay
    "atubangay",  # 'face-to-face' (atubangay nga klase)
    "bayag",  # 'testicles'
    "pung",  # Wolff púng = púlung 'say': '"…," pung ni Uy'
]  # fmt: skip

#: Words of their own that rule 8 gave a second reading: no contraction reading at all.
NO_SECOND_READING = {
    "humay": "human",  # 'rice'
    "ubay": "uban",  # 'along', ubay-ubay 'several'
    "tagay": "taga",  # 'a round of drinks'
    "katulog": "katulo",  # 'can sleep': ka- + tulog
}


@pytest.mark.parametrize("surface,host", CONTRACTED_RIGHT_HOST.items())
def test_a_reviewed_contraction_reads_as_the_host_the_news_means(real, surface, host):
    assert real.lemmatize(surface, "ceb") == host


@pytest.mark.parametrize("word", NOT_CONTRACTED_REVIEWED)
def test_a_reviewed_lookalike_keeps_itself(real, word):
    assert real.lemmatize(word, "ceb") == word


@pytest.mark.parametrize("word,false_host", NO_SECOND_READING.items())
def test_a_reviewed_word_gains_no_contraction_reading(real, word, false_host):
    assert false_host not in {r.lemma for r in real.readings(word)}


#: 3 F's postpositive gud ('explaining', short of ugud: Wolff) and the pronoun nato
#: ('our, by us'), which the table lacked, so gung (gud + ang, 3 b 27) and natos stayed unrooted.
#: gud is NOT a spelling of gyud.
@pytest.mark.parametrize("surface,lemma", [("gud", "gud"), ("gung", "gud"), ("nato", "nato"), ("natog", "nato")])
def test_the_hosts_gud_and_nato(real, surface, lemma):
    assert real.lemmatize(surface, "ceb") == lemma


def test_a_name_that_spells_a_contraction_of_nato_keeps_its_reading_and_gains_nato(real):
    """Wiktionary has Natoy, a name; nato + y joins it as a reading for the context resolver."""
    assert real.lemmatize("natoy", "ceb") == "natoy"
    assert "nato" in {r.lemma for r in real.readings("natoy")}


# ── what rule 6b and rule 8 read (tunatale-ysn9) ──────────────────────────────
#
# Measured in .beads-tasks/briefs/design-ysn9-lemma-corpus-input-2026-11.md § 4.
# Both rules read whole-word corpus counts; reading lemma-keyed counts made the
# table its own input, and one rebuild un-rooted 4,135 words.

CORPUS_INPUT_LEMMAS = {
    # stale in the hand-patched table this replaced
    **dict.fromkeys(("nakadawat", "makadawat"), "dawat"),
    "ginahimo": "himo",
    "ginabuhat": "buhat",
    "ginagamit": "gamit",
    **dict.fromkeys(("abaya", "abayan", "giabayan", "nag-abay"), "bay"),
    # hand rows: words of their own the linker or affix rules misread
    **dict.fromkeys(("gidugang", "midugang", "madugangan", "dugang"), "dugang"),
    "kulang": "kulang",
    "sayang": "sayang",
    **dict.fromkeys(("gitiwasan", "tiwason", "makatiwas"), "tiwas"),
    # Wiktionary's own verb headwords, under the corpus cut
    "imnan": "inom",
    "labhan": "labi",
    "saktan": "sakit",
    "sumhan": "sumo",
    "sug-an": "sugo",
    "inomon": "inom",
    "kabuhat": "buhat",
    "maawayan": "away",
    "ig-on": "igo",
    # rule 8's counts: no contraction outnumbers its host
    "karoy": "karon",
    "gayoy": "gayod",
    # a linker RULE (rather than hand rows) would break these
    "silang": "sila",
    "imong": "imo",
    "karong": "karon",
    "kung": "kun",
}
#: No row at all: the bare word that would spell their root reads as another word.
CORPUS_INPUT_UNROOTED = ("nasab", "masabi", "saban", "nanga", "mamamayan")
#: Derived adjectives with 0 to 4 uses, accepted as their own words.
CORPUS_INPUT_OWN = (
    *("hadlokan", "gision", "bulingon", "lamia", "lihokan"),
    *("gradohan", "kubalan", "sugoan", "kayoan"),
)


# ── rule 6b's substring path (tunatale-y7kf) ─────────────────────────────────
#
# Measured in .beads-tasks/briefs/design-y7kf-root-from-affixed-word-2026-12.md: a word whose
# bare root the news never writes takes the root's spelling from its own letters.

ROOTED_BY_SUBSTRING = {
    "nagkanayon": "kanayon",
    "nasampit": "sampit",
    "nabalaka": "balaka",
    "natingala": "tingala",
    "gikondena": "kondena",
    "gisagubang": "sagubang",
}
#: No row from the substring path. Each word says which gate keeps it out; the last five
#: were found by the PR 495 review's mutation drill, where dropping that filter added the
#: row and no test failed.
NOT_ROOTED_BY_SUBSTRING = (
    *("sugdan", "gisugdan"),  # syncope: the root is not written whole in the word
    "gihapoy",  # a contraction: gihapon + y
    "gikanayon",  # a name by its capitals; with that gate off it roots to nayon (a gika- parse)
    *("korea", "media", "benita", "silangan", "esperon"),  # a suffix only, or a name
    *("kawasaki", "mongaya"),  # names
    *("euros", "medyas"),  # the e/i filter: not uros, not dyas
    *("names", "kabila", "malinis"),  # the corpus has a bare spelling of the root: not mes, bila, linis
)


@pytest.mark.parametrize("surface,root", ROOTED_BY_SUBSTRING.items())
def test_a_word_whose_root_the_news_never_writes_bare_takes_it_from_its_own_letters(real, surface, root):
    assert real.lemmatize(surface, "ceb") == root


@pytest.mark.parametrize("word", NOT_ROOTED_BY_SUBSTRING)
def test_the_substring_path_roots_no_syncopated_word_contraction_or_name(real, word):
    """None of these had a row before the substring path, and none gains one."""
    assert real.readings(word) == []


def test_a_word_with_its_own_row_keeps_it_against_the_substring_path(real):
    """mapintas is Wiktionary's own adjective; the bare pintas is not in the news (gate 1)."""
    assert [(r.upos, r.lemma) for r in real.readings("mapintas")] == [("ADJ", "mapintas")]


# ── ten is spelled diyes (the owner, 2026-12-04) ──────────────────────────────


@pytest.mark.parametrize("surface", ["diyes", "dyis"])
def test_ten_reads_as_diyes_in_either_spelling(real, surface):
    """dyis was Wolff's headword and the lessons' spelling; the news writes diyes 37 to
    under 5, and both voices read dyis as 'dis'. dyis is now a variant of diyes."""
    assert real.lemmatize(surface, "ceb") == "diyes"


# ── atong and among are pronoun + linker (tunatale-iiwm.14) ───────────────────

PRONOUN_LINKER = {
    "atong": "ato",
    "among": "amo",
    # controls
    "akong": "ako",
    "imong": "imo",
    "iyang": "iya",
    "inyong": "inyo",
    "ilang": "ila",
    "kang": "kang",
    "kong": "kon",
}


@pytest.mark.parametrize("surface,lemma", PRONOUN_LINKER.items())
def test_a_pronoun_with_the_linker_reads_as_the_pronoun(real, surface, lemma):
    assert real.lemmatize(surface, "ceb") == lemma


@pytest.mark.parametrize("surface,lemma", CORPUS_INPUT_LEMMAS.items())
def test_the_corpus_input_roots_the_word(real, surface, lemma):
    assert real.lemmatize(surface, "ceb") == lemma


@pytest.mark.parametrize("word", (*CORPUS_INPUT_UNROOTED, *CORPUS_INPUT_OWN))
def test_the_corpus_input_leaves_the_word_itself(real, word):
    assert real.lemmatize(word, "ceb") == word


@pytest.mark.parametrize("word", CORPUS_INPUT_UNROOTED)
def test_a_word_no_bare_spelling_roots_has_no_row(real, word):
    assert real.readings(word) == []


@pytest.mark.parametrize(
    ("surface", "upos"),
    [
        *[
            (w, "VERB")
            for w in [
                "tiwas",
                "dugang",
                "atang",
                "sulong",
                "sanong",
                "lilong",
                "lunang",
                "sayang",
                "panagana",
                "kawas",
                "putong",
            ]
        ],
        *[(w, "ADJ") for w in ("kulang", "pikon")],
        *[(w, "NOUN") for w in ("mina", "kalibre", "ginang")],
    ],
)
def test_the_hand_rows_read_as_themselves(real, surface, upos):
    reading = _default(real.readings(surface))
    assert (reading.upos, reading.lemma) == (upos, surface)


# ── the marker in a joined word (tunatale-u8nz.37) ─────────────────────────────
#
# Design: .beads-tasks/briefs/design-u8nz37-contraction-markers-2026-12.md § 5
# (O1-O6). The host reading is unchanged; the reading names the marker it
# dropped: -ng is nga, -g is og, -y is y (D2: the table cannot tell nga from ang
# or ni, so balayng's ni and basig's ug are written nga and og).


def _default_marker(real, surface):
    return _default(real.readings(surface)).marker


#: O1: 3 F's written forms, on the default reading.
MARKED_DEFAULT = {
    **dict.fromkeys(("kog", "mog", "daghag", "bisag", "gyug", "siyag"), "og"),
    **dict.fromkeys(("balayng", "daghang", "kining"), "nga"),
    **dict.fromkeys(("say", "lay", "walay", "unsay"), "y"),
    # O3: the reviewed hosts (hand rows)
    **dict.fromkeys(("basig", "sigig", "dayog"), "og"),
    **dict.fromkeys(("juy", "bayay", "usay", "dayoy"), "y"),
    # O4: the other hand rows
    **dict.fromkeys(("ning", "nang", "atong", "among"), "nga"),
    **dict.fromkeys(("nay", "kinsay"), "y"),
    # O6: joined forms Wiktionary lists, marked by their shape
    **dict.fromkeys(("akong", "imong", "kadtong"), "nga"),
    **dict.fromkeys(("naay", "niay"), "y"),
}


@pytest.mark.parametrize("surface,marker", MARKED_DEFAULT.items())
def test_a_joined_words_default_reading_names_its_marker(real, surface, marker):
    assert _default_marker(real, surface) == marker


#: O2: homographs. (surface, upos, lemma) -> marker; the default first.
HOMOGRAPH_MARKERS = [
    ("may", "PROPN", "may", ""),
    ("may", "PART", "man", "y"),
    ("sang", "ADP", "sa", ""),
    ("sang", "ADV", "usab", "nga"),
    ("tuong", "NOUN", "tuo", "nga"),
    ("tuong", "ADV", "tuod", "nga"),
]


@pytest.mark.parametrize("surface,upos,lemma,marker", HOMOGRAPH_MARKERS)
def test_a_homographs_readings_each_carry_their_own_marker(real, surface, upos, lemma, marker):
    reading = next(r for r in real.readings(surface) if (r.upos, r.lemma) == (upos, lemma))
    assert reading.marker == marker


def test_the_homographs_defaults_are_the_unmarked_readings(real):
    assert (_default(real.readings("may")).upos, _default(real.readings("sang")).lemma) == ("PROPN", "sa")


#: O5: controls. Every reading of these carries no marker.
UNMARKED = sorted(
    {*NOT_CONTRACTED, *NOT_CONTRACTED_REVIEWED, *NO_SECOND_READING}
    | {"balay", "kini", "ko", "og", "nga", "maay", "tulog"}
    # F1 (PR #556 review): kung is Wolff's kun 'if', not kun + the linker; kong is its control
    | {"kung", "kong"}
    # iiwm.16: names (Ting = Ínting, Antoy, Maring, Ling), an interjection, English and Tagalog words
    | {"ting", "antoy", "maring", "ling", "daoy", "taking", "singing", "yung", "iyong", "itong", "ibang"}
    # 07zk: words the -s join must not take (existing words; English, Tagalog, Spanish shapes)
    | {"alas", "bas", "paras", "ubas", "basis", "says", "guys", "maayos", "delas", "las", "ways"}
)


@pytest.mark.parametrize("word", UNMARKED)
def test_a_word_of_its_own_carries_no_marker(real, word):
    assert [r for r in real.readings(word) if r.marker] == []


def test_maay_is_wolffs_rapid_maayo_with_no_marker(real):
    """3 F 4: máay is màáyo said fast, not maa + y (F1)."""
    reading = _default(real.readings("maay"))
    assert (reading.lemma, reading.marker) == ("maayo", "")


def test_a_sentences_joined_word_carries_its_marker(real):
    """O7: koy reads as ko, and names the y it dropped."""
    from app.srs.lemmatizer import model_version_for

    got = [(a.surface, a.lemma, a.marker) for a in real.analyze_sentence("Naa koy isda.", "ceb")]
    assert got[:3] == [("Naa", "naa", ""), ("koy", "ko", "y"), ("isda", "isda", "")]
    assert model_version_for(real).endswith("+f3")


@pytest.mark.parametrize("sentence,surface", [("Nang, palihug.", "Nang"), ("Salamat, Nay.", "Nay")])
def test_a_title_case_short_form_reads_the_long_word_with_no_marker(real, sentence, surface):
    """O4: Nang is manang and Nay is nanay in title case, not kana + nga or na + y."""
    analysis = next(a for a in real.analyze_sentence(sentence, "ceb") if a.surface == surface)
    assert analysis.marker == ""
    assert analysis.lemma in {"manang", "nanay"}


#: iiwm.16: rule 4's wrong hosts, as the reader's parts line showed them (pang = pan + nga, pan 'bread').
#: surface -> (default lemma, marker). Wolff 3 F 2: -ng after a vowel can be nga, ang or ni, so a -ng
#: word keeps the table's nga; only the host is corrected (mang, gung stay man/gud + nga by design).
HOST_FIXES = {
    "pang": ("pa", "nga"),
    "kinsang": ("kinsa", "nga"),
    "bagong": ("bag-o", "nga"),
    "tang": ("ta", "nga"),
    "gog": ("gud", "og"),
    "ining": ("kini", "nga"),
    "iniy": ("kini", "y"),
    "presyong": ("presyo", "nga"),
}


@pytest.mark.parametrize("surface,expected", HOST_FIXES.items())
def test_a_joined_words_default_reading_has_its_true_host(real, surface, expected):
    reading = _default(real.readings(surface))
    assert (reading.lemma, reading.marker) == expected


def test_the_host_controls_keep_their_readings(real):
    """Rows the review read as right, beside the fixed ones: akong, daghang, bisag."""
    got = {
        s: (_default(real.readings(s)).lemma, _default(real.readings(s)).marker) for s in ("akong", "daghang", "bisag")
    }
    assert got == {"akong": ("ako", "nga"), "daghang": ("daghan", "nga"), "bisag": ("bisan", "og")}


#: 07zk: sa -> s joined to a function word (Wolff 3 F 2: Dídtos baláy, nátos baláy).
S_JOINS = {"siyas": ("siya", "sa"), "didtos": ("didto", "sa"), "natos": ("nato", "sa"), "silas": ("sila", "sa")}


@pytest.mark.parametrize("surface,expected", S_JOINS.items())
def test_an_s_join_reads_as_its_host_plus_sa(real, surface, expected):
    reading = _default(real.readings(surface))
    assert (reading.lemma, reading.marker) == expected
