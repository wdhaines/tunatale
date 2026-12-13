"""Which personal pronouns get a drawn picture, and which picture (tunatale-3rxu).

A pronoun is the word class a photo search cannot serve at all: asked for "she"
it returns a portrait of one person, which pictures *a* person and not the thing
the word says — that the referent is somebody the speaker is talking to. So
these words are drawn, like the numbers and the spatial words: a conversation
with the referent filled, rendered by ``app.cards.pronoun_scenes``.

The user decided (2026-09-28) that they are **picture cards**, not clozes. That
is why ``is_pronoun_word`` exists as well as ``pronoun_picture``: the closed-class
router (``app.srs.function_words.is_function_word``) asks it first, so a listed
word cards as vocab on every add path and at the mint, instead of going down the
cloze route its UPOS would otherwise send it. That route matters more here than
for the spatial words: a pronoun is ``PRON``, and the case-marker cloze is
exactly the wrong drill for it.

**Which word means which concept is data**, in each language's ``pronouns.json``;
this module holds no word of any language. The English keywords below are the
other half: they are the concept's own names, used to check a card's GLOSS.
The possessive keywords are where that guard earns its keep twice over, since
``siya`` and ``niya`` are two words whose pictures differ only by the bags.

**The gloss guard, which carries more weight in this family than the spatial
one.** A listed pronoun is vetoed by TOKEN, so the router cannot see a sense —
Norwegian ``de`` is listed as "they" and is also the definite article, Slovene
``on`` is "he" and is also a relative-clause particle. Once listed, *every* sense
of the word is off the cloze route, so the picture is drawn only when the card's
English gloss names the referent. ``de`` glossed "the" gets no filled figures at
all; it takes the route it was already on. An empty gloss refuses too — a
picture that cannot be confirmed is not drawn.

**``picture_only`` is a second key of the same file, and it is NOT a second
listing.** It holds the Norwegian gendered possessives — ``min`` "my", ``mi`` "my"
of a feminine thing, ``mitt`` of a neuter one, ``mine`` of a plural (tunatale-l1ba):
four words on one picture family, told apart only by a mark inside the bag. They
are kept out of ``words`` on purpose, because ``words`` is what
:func:`is_pronoun_word` reads and its whole job is to VETO the cloze route, and
the user's deck holds each of these as a vocab card *and* a sentence cloze:
listing them there would have re-pointed lesson matching at a picture and dropped
the cloze. So the drawing consults the new key and the router does not read it,
which is why the tests here state that separation as an absence rather than a
mapping. A value is a LIST of specs tried in order — ``<concept>`` or
``<concept>:<m|f|n|pl>`` — and the first whose gloss keywords match wins, so one
word with two meanings (``deres`` "your (plural)" and "their") draws either
picture, and a homograph whose gloss says nothing of the kind (``vår`` "spring")
draws nothing.
"""

from __future__ import annotations

import hashlib
import json
import re
from functools import cache

from app.cards.number_picture import NumberPicture
from app.cards.pronoun_scenes import OWNED_KINDS, PRONOUN_CONCEPTS, render_pronoun_svg
from app.languages import get_pronouns_path

#: The English words that name each concept. A gloss matches when one of its
#: whole words is in the set — "young" does not confirm "you", and "its" does not
#: confirm "it". ``third_one`` takes all four of "he/she/him/her" because it is
#: the gender-neutral referent (Tagalog and Cebuano ``siya``) and the gloss is
#: the only place the card can say which is meant.
_CONCEPT_GLOSSES: dict[str, frozenset[str]] = {
    "i": frozenset({"i", "me"}),
    "you_one": frozenset({"you"}),
    "you_two": frozenset({"you"}),
    "you_many": frozenset({"you"}),
    "he": frozenset({"he", "him"}),
    "she": frozenset({"she", "her"}),
    "third_one": frozenset({"he", "she", "him", "her"}),
    "it": frozenset({"it"}),
    "we_two": frozenset({"we", "us"}),
    "we_many": frozenset({"we", "us"}),
    "we_incl": frozenset({"we", "us"}),
    "we_excl": frozenset({"we", "us"}),
    "they_two": frozenset({"they", "them"}),
    "they_many": frozenset({"they", "them"}),
    # The possessives, which is what this guard is for. A possessive is its
    # nominative scene plus a bag, so the two halves of this table decide
    # whether Tagalog `siya` ("he/she") and `niya` ("his/her") are two words on
    # two pictures or one word drawn twice — and only the card's gloss can say
    # which. Hence `he` does NOT confirm `third_one_poss` and `me` does NOT
    # confirm `i_poss`: a nominative gloss is about a different word.
    "i_poss": frozenset({"my", "mine"}),
    "you_one_poss": frozenset({"your", "yours"}),
    "you_two_poss": frozenset({"your", "yours"}),
    "you_many_poss": frozenset({"your", "yours"}),
    "he_poss": frozenset({"his"}),
    "she_poss": frozenset({"her", "hers"}),
    "third_one_poss": frozenset({"his", "her", "hers"}),
    "it_poss": frozenset({"its"}),
    "we_two_poss": frozenset({"our", "ours"}),
    "we_many_poss": frozenset({"our", "ours"}),
    "we_incl_poss": frozenset({"our", "ours"}),
    "we_excl_poss": frozenset({"our", "ours"}),
    "they_two_poss": frozenset({"their", "theirs"}),
    "they_many_poss": frozenset({"their", "theirs"}),
    # The dative's English is the object form, so the nominative words do not confirm it
    "i_dat": frozenset({"me"}),
    "you_one_dat": frozenset({"you"}),
    "you_two_dat": frozenset({"you"}),
    "you_many_dat": frozenset({"you"}),
    "he_dat": frozenset({"him"}),
    "she_dat": frozenset({"her"}),
    "third_one_dat": frozenset({"him", "her"}),
    "we_two_dat": frozenset({"us"}),
    "we_many_dat": frozenset({"us"}),
    "we_incl_dat": frozenset({"us"}),
    "we_excl_dat": frozenset({"us"}),
    "they_two_dat": frozenset({"them"}),
    "they_many_dat": frozenset({"them"}),
}

_WORD = re.compile(r"[^\W\d_]+")


@cache
def load_pronoun_words(language_code: str) -> dict[str, str]:
    """*language_code*'s pronoun words, casefolded, each mapped to its concept.

    Empty when the language registers no file: it has no drawn pronouns.
    """
    path = get_pronouns_path(language_code)
    if path is None or not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(word).casefold(): str(concept) for word, concept in data.get("words", {}).items()}


def _spec(spec: str) -> tuple[str, str | None]:
    """``"<concept>"`` or ``"<concept>:<m|f|n|pl>"``, as a pair.

    The gender of the owned thing is written into the spec rather than inferred
    from the concept, because it is a fact about the WORD (``mi`` is "my" of a
    feminine thing) and not about the picture.

    Refused rather than approximated: a spec naming a concept the renderer cannot
    draw, or a gender it does not have, would otherwise be caught downstream as a
    ``KeyError`` or silently drawn as a bag with no mark in it — and a bag with no
    mark in it where the card asked for a neuter thing is confidently wrong, which
    is the same thing this module refuses everywhere else.
    """
    concept, sep, owned = str(spec).partition(":")
    possessive = concept.endswith("_poss")
    if concept not in PRONOUN_CONCEPTS or (sep and (owned not in OWNED_KINDS or not possessive)) or (not sep and owned):
        raise ValueError(
            f"{spec!r} is not a drawable spec; expected '<concept>' or "
            f"'<concept>:<{'|'.join(OWNED_KINDS)}>' with a concept from PRONOUN_CONCEPTS"
        )
    return concept, (owned or None)


@cache
def load_picture_only(language_code: str) -> dict[str, tuple[tuple[str, str | None], ...]]:
    """*language_code*'s picture-ONLY words: each to its ordered list of specs.

    A separate table from :func:`load_pronoun_words` and deliberately invisible to
    it — these words get a picture without being taken off the cloze route, which
    is the whole reason they are not in ``words``. Empty when the language
    registers no such key, which is every language but Norwegian.
    """
    path = get_pronouns_path(language_code)
    if path is None or not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        str(word).casefold(): tuple(_spec(spec) for spec in specs)
        for word, specs in data.get("picture_only", {}).items()
    }


@cache
def _load_data(language_code: str) -> dict:
    path = get_pronouns_path(language_code)
    if path is None or not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


@cache
def load_frames(language_code: str) -> dict[str, str]:
    """Each word's sentence, by word: the slot its own sense stands in (tunatale-37c1).

    ``word_frames`` names a sentence in ``frames`` for each word that has one, so
    a slot's sentence is written once and is the same on every card of that slot
    — which is what keeps it from being a clue to the word. Empty for a language
    that registers none, which is every language but Cebuano.
    """
    data = _load_data(language_code)
    sentences = data.get("frames", {})
    return {str(word).casefold(): sentences[name] for word, name in data.get("word_frames", {}).items()}


@cache
def load_senses(language_code: str) -> dict[tuple[str, str], tuple[str, str, str]]:
    """Each word's second senses: ``(word, disambig_key)`` to ``(concept, sentence, gloss)``.

    A Cebuano short form can be a subject and an owner (``ko`` "I" and "my"), and
    one picture cannot be both, so the second sense is a note of its own whose
    ``disambig_key`` names it. Any other key — empty, or a word class a deck put
    in the field — is the word's own sense from ``words``.
    """
    data = _load_data(language_code)
    sentences = data.get("frames", {})
    return {
        (str(word).casefold(), str(key)): (str(sense["concept"]), sentences[sense["frame"]], str(sense["gloss"]))
        for word, senses in data.get("senses", {}).items()
        for key, sense in senses.items()
    }


def is_second_sense(text: str, language_code: str, disambig: str) -> bool:
    """True if the card ``(text, disambig)`` is a word's second sense (:func:`load_senses`).

    Any other key, empty or a word class a deck put in the field, is the word's
    own sense.
    """
    return (text.strip().casefold(), disambig.strip()) in load_senses(language_code)


def load_short_forms(language_code: str) -> tuple[tuple[str, str, str, str], ...]:
    """The table's short pronouns: ``(short, short_key, long, long_key)`` (tunatale-0rlg).

    A clitic is a card of its own, keyed by sense where a word has two: ``mo``
    shortens ``kamo``, and ``mo`` keyed ``genitive`` shortens ``nimo``.
    """
    return tuple(
        (str(row["short"]), str(row.get("short_key", "")), str(row["long"]), str(row.get("long_key", "")))
        for row in _load_data(language_code).get("short_forms", [])
    )


def shared_card_senses(language_code: str) -> frozenset[tuple[str, str]]:
    """The short senses ``(short, short_key)`` that are their long word's card (``shares_card``, tunatale-hum0).

    Cebuano ``ko`` and ``mo`` keyed ``genitive`` were merged into ``nako`` and
    ``nimo`` (tunatale-h0q3.71 slice 4): the sense has no card of its own.
    """
    return frozenset(
        (str(row["short"]), str(row.get("short_key", "")))
        for row in _load_data(language_code).get("short_forms", [])
        if row.get("shares_card")
    )


def merged_card(text: str, language_code: str, disambig: str) -> tuple[str, str] | None:
    """The long word ``(long, long_key)`` whose card holds the short sense ``(text, disambig)``, or ``None``.

    Only a :func:`shared_card_senses` sense has one: ``mo`` keyed ``genitive`` is ``nimo``'s card.
    """
    card = (text.strip().casefold(), disambig.strip())
    for row in _load_data(language_code).get("short_forms", []):
        if row.get("shares_card") and (str(row["short"]), str(row.get("short_key", ""))) == card:
            return str(row["long"]), str(row.get("long_key", ""))
    return None


def sense_evidence(text: str, language_code: str, disambig: str = "") -> str:
    """What a lesson gloss is compared with to tell the sense ``(text, disambig)`` from another (tunatale-hum0).

    The table's ``evidence`` for a word's own sense where it has one (Cebuano ko
    is 'I, me', since a nominative beneficiary is glossed 'me'), else the card
    gloss (:func:`pronoun_gloss`). Never written to a card.
    """
    key = text.strip().casefold()
    if not disambig.strip():
        evidence = _load_data(language_code).get("evidence", {}).get(key)
        if evidence:
            return str(evidence)
    return pronoun_gloss(key, language_code, disambig) or ""


def form_cue(text: str, language_code: str, disambig: str = "") -> str | None:
    """``"short"`` or ``"long"`` if the card ``(text, disambig)`` asks for that form, else ``None`` (tunatale-avcl).

    Only a pair whose two forms are not interchangeable asks: Wolff 3 B 4, a
    pronoun used as predicate must be long. The genitive pairs (nákò / ko) are
    interchangeable, so either form is right and their cards keep the plain blank
    (design-short-forms-and-linkers R6; slice 4 makes each one card).
    """
    card = (text.strip().casefold(), disambig.strip())
    for short, short_key, long, long_key in load_short_forms(language_code):
        if short_key == "genitive":
            continue
        if card == (short, short_key):
            return "short"
        if card == (long, long_key):
            return "long"
    return None


def has_short_form(text: str, language_code: str, disambig: str) -> bool:
    """True if the sense ``(text, disambig)`` is one side of a short pronoun pair."""
    card = (text.strip().casefold(), disambig.strip())
    return any(
        card in ((short, short_key), (long, long_key))
        for short, short_key, long, long_key in load_short_forms(language_code)
    )


def second_sense_starts_suspended(text: str, language_code: str, disambig: str) -> bool:
    """True if a new card ``(text, disambig)`` starts with its recognition suspended.

    A second sense's recognition front is the first sense's bare word, so it would
    be a duplicate (the owner's R2, tunatale-ocv3), unless a Short form line tells
    the two fronts apart (tunatale-0rlg): owner ``mo`` reads "short for nímo", the
    subject "short for kamó". ``ako`` keyed ``possessive`` has no short form, so it
    stays suspended.
    """
    return is_second_sense(text, language_code, disambig) and not has_short_form(text, language_code, disambig)


def has_second_sense(text: str, language_code: str) -> bool:
    """True if *text* has a second sense (:func:`load_senses`), so no one gloss is its meaning in context."""
    key = text.strip().casefold()
    return any(word == key for word, _ in load_senses(language_code))


@cache
def _load_glosses(language_code: str) -> dict[str, str]:
    path = get_pronouns_path(language_code)
    if path is None or not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(word).casefold(): gloss for word, gloss in data.get("glosses", {}).items()}


def pronoun_gloss(text: str, language_code: str, disambig: str = "") -> str | None:
    """The card gloss the pronoun table gives *text*, or ``None`` when it gives none.

    Written per language in ``pronouns.json`` (``glosses``), because the lesson's
    in-context gloss is the wrong thing for a card: Cebuano kami, mi and ta all
    reached the deck as "we" (tunatale-jm3d). A homograph such as Cebuano
    ``kita`` ("we" and "see") has no entry, so its other sense keeps its gloss.
    A second sense (:func:`load_senses`) carries its own.
    """
    key = text.strip().casefold()
    sense = load_senses(language_code).get((key, disambig.strip()))
    if sense is not None:
        return sense[2]
    return _load_glosses(language_code).get(key)


def is_pronoun_word(text: str, language_code: str) -> bool:
    """True if *text* is one of *language_code*'s drawn pronoun words.

    Reads ``words`` and NOT ``picture_only``: this is the veto the router asks,
    and a word that has a picture must not thereby stop being a cloze.
    """
    return text.strip().casefold() in load_pronoun_words(language_code)


def gloss_matches(concept: str, gloss: str) -> bool:
    """True if the English *gloss* names *concept* in one of its whole words."""
    return bool(_CONCEPT_GLOSSES[concept] & {w.casefold() for w in _WORD.findall(gloss)})


def second_sense_for(text: str, language_code: str, gloss: str) -> str | None:
    """The ``disambig_key`` of *text*'s listed second sense that *gloss* names, or ``None``.

    The reader's "different meaning" action makes a key from the gloss it is
    given ("our"), and a second sense is only drawn and glossed as one when its
    key is the table's ("genitive", tunatale-y68q). A nominative gloss confirms
    no possessive (:func:`gloss_matches`), so "me" on ``ako`` names none.
    """
    word = text.strip().casefold()
    for (candidate, key), (concept, _, _) in load_senses(language_code).items():
        if candidate == word and gloss_matches(concept, gloss):
            return key
    return None


def pronoun_picture(text: str, language_code: str, gloss: str, disambig: str = "") -> NumberPicture | None:
    """The drawn picture for pronoun word *text*, or ``None``.

    ``None`` means "take the route you were already on": not a pronoun word, or
    one whose *gloss* does not confirm the personal sense.

    A ``words`` entry is one concept and one gloss test. A ``picture_only`` entry
    is a LIST, tried in order, so a word with two meanings draws whichever
    picture the card's gloss asks for and no picture at all when the gloss asks
    for neither — and the gender mark the concept is drawn with comes from the
    spec, so the file name carries it and two words never collide on one card.

    *disambig* is the card's ``disambig_key``, which selects a word's second sense
    when :func:`load_senses` lists one; the word's own sense is drawn with its
    sentence from :func:`load_frames`, if it has one.
    """
    key = text.strip().casefold()
    sense = load_senses(language_code).get((key, disambig.strip()))
    if sense is not None:
        concept, frame, _ = sense
    else:
        concept, frame = load_pronoun_words(language_code).get(key), load_frames(language_code).get(key)
    if concept is not None:
        if not gloss_matches(concept, gloss):
            return None
        cue = form_cue(key, language_code, disambig.strip() if sense is not None else "")
        svg = render_pronoun_svg(concept, frame=frame, cue=cue)
        return NumberPicture(f"pronoun_{concept}_{hashlib.sha256(svg).hexdigest()[:8]}.svg", svg)
    for candidate, owned in load_picture_only(language_code).get(key, ()):
        if not gloss_matches(candidate, gloss):
            continue
        svg = render_pronoun_svg(candidate, owned)
        suffix = f"_{owned}" if owned else ""
        return NumberPicture(f"pronoun_{candidate}{suffix}_{hashlib.sha256(svg).hexdigest()[:8]}.svg", svg)
    return None
