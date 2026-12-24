"""Cebuano affix patterns: the aspect pairs a root can be drilled in (tunatale-ve4p.2).

A pattern is a pair of affixes taught as one contrast on a single root:
``molakaw`` / ``milakaw``, ``mag-ampo`` / ``nag-ampo``, ``matulog`` /
``natulog``. Attaching a prefix is regular in Cebuano; what is NOT predictable
is which pairs a root takes. ``tulog`` is stative and never takes mo-;
``anhi`` never takes mag-.

Neither table already in this plugin can answer that. The lemma table lists
every root with every affix, because Wiktionary's conjugation templates are
generated; the frequency table is keyed by root. So this module ships its own
small table, ``data/cebuano_affix_counts.tsv.gz``: how often native news uses
each root with each pattern affix (``scripts/build_cebuano_affix_counts.py``).
A pair is offered only when BOTH forms clear :data:`VOUCH_FLOOR`.

The floor was chosen by measurement (2026-10-07, 9.48 M tokens): at 20, 21 of
the 22 root+affix forms the stored lessons use are vouched for, and the one
that is not, ``mihilom``, occurs 3 times in the corpus. At 50 five real lesson
forms are lost (``maglakaw`` 49, ``mianhi`` 40, ``mitan-aw`` 43).
"""

from __future__ import annotations

import gzip
import logging
import random
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache
from itertools import pairwise
from pathlib import Path

from app.plugins.languages.ceb.focus_sentences import (
    DOERS,
    focus_roots,
    focus_row,
    focus_sentence,
)
from app.plugins.languages.ceb.focus_time_words import focus_time_chain
from app.srs.a1_morphology import AffixPattern, ChainStep, PatternCard, PatternChain, PatternSentences

COUNTS_PATH = Path(__file__).parent / "data" / "cebuano_affix_counts.tsv.gz"
GLOSSES_PATH = Path(__file__).parent / "data" / "affix_glosses.tsv"
# Roots only an affix drill card brings in: never read by ``pattern_roots``.
CARD_ROOTS_PATH = Path(__file__).parent / "data" / "affix_card_roots.tsv"
# Roots only a time-word drill says: never read by ``pattern_roots`` either.
TIME_WORD_ROOTS_PATH = Path(__file__).parent / "data" / "time_word_roots.tsv"
VOUCH_FLOOR = 20
_VOWELS = "aeiou"
_log = logging.getLogger(__name__)

# The two forms of a pair are not a future and a past (tunatale-ve4p.25). Wolff's
# course calls them UNREAL and REAL (Beginning Cebuano, lesson 4B): what has not
# begun, and what has begun or is done. The labels go over the page's columns;
# the notes are said by the narrator the first time a learner meets the pair.
_CELLS = ("not begun", "begun")

# In teaching order, which the owner approved on 2026-10-14 (tunatale-ve4p.26):
# the volitional, then the durative, then the states as review, then the
# potential. Later stages (the passives) join the end as their rows are checked.
PATTERNS: tuple[AffixPattern, ...] = (
    AffixPattern(
        "mo-mi",
        ("verb:mo", "verb:mi"),
        labels=_CELLS,
        notes=(
            "The first is for something that has not begun yet, or something you usually do.",
            "The second is for something that has begun, or is already done.",
        ),
    ),
    AffixPattern(
        "mag-nag",
        ("verb:mag", "verb:nag"),
        labels=_CELLS,
        notes=(
            "The first is for something that has not begun yet, and will go on for a while.",
            "The second is for something going on, now or before.",
        ),
        # The owner's from Tagalog too, like ma-/na-: "we can consider mag/nag
        # learned at this point" (2026-11-09, tunatale-lat6).
        review_only=True,
    ),
    AffixPattern(
        "ma-na",
        ("verb:ma", "verb:na"),
        labels=_CELLS,
        notes=(
            "The first is for a state that has not come about yet.",
            "The second is for a state that has come about.",
        ),
        # Already the owner's from Tagalog: reviewed, not taught (tunatale-ve4p.26).
        # The second learner has no Tagalog, so their deck is taught it (tunatale-bi67).
        review_only=True,
    ),
    # The potential (Wolff, maka-: "can", and "had the chance or managed to").
    # An A1 affix too since 2026-10-23 (the owner, tunatale-bi67): a lesson's
    # makakita gets a grammar hint and the Inflect button (``a1_morphology``).
    AffixPattern(
        "maka-naka",
        ("verb:maka", "verb:naka"),
        labels=_CELLS,
        notes=(
            "The first is for something you can do, or will get the chance to do.",
            "The second is for something you managed to do, or got the chance to do.",
        ),
    ),
    AffixPattern(
        "on-gi",
        ("verb:on", "verb:gi"),
        labels=_CELLS,
        notes=(
            "When it is the thing you mean, the verb takes -on or gi-, and the thing takes ang.",
            "Gi- is for what has begun. -on is for what has not begun yet.",
        ),
        sentences=True,
        spelled=("-on", "gi-"),
        # The focus card's order (tunatale-ve4p.9): the first two, one object
        # focus and one actor focus, already test the choice.
        card_features=("verb:gi", "verb:mi", "verb:on", "verb:mo"),
        # The whole drill ran 10:47, "too long for the end of a lesson" (the
        # owner, 2026-10-15), so it is split by tense: what has begun (mi-,
        # gi-), then what has not (mo-, -on). Each half still turns on the
        # focus, with only "the" to tell its two sentences apart.
        halves=((1, 3), (0, 2)),
        half_notes=(
            ("When it is the thing you mean, the verb takes gi-, and the thing takes ang.",),
            ("For what has not begun yet, the verb takes -on, and the thing still takes ang.",),
        ),
    ),
)
# What each cell of a focus row asks for, in ``focus_sentence``'s cell order.
_FOCUS_CELLS = ("verb:mo", "verb:mi", "verb:on", "verb:gi")

# Whole lines for the jobs of the unreal form that an English tense gets
# wrong, each ``(line, its English)`` with ``{form}`` the unreal form and
# ``{root}`` the root's English. Wolff's dictionary, under mu- and mag-:
# "Wala ku muadtu didtu, I did not go there"; "Mumata mi sa alas singku kada
# buntag, We wake up every morning at five"; "Waq mi maglisud, We did not have
# a hard time" (the course, lesson 4); and after a verb of wanting the form is
# the unreal one too (stage 4 of the curriculum, tunatale-ve4p.31). Under
# maka-: "Wà ku makasakay dáyun, I couldn't find transportation right away";
# "Dì ku makaalsa niánà, I cannot lift that". None for ma- / na-: the roots
# there are states, and "I didn't happy" is what the English frame would make
# of lipay.
_LINES: dict[str, tuple[tuple[str, str], ...]] = {
    **{
        key: (
            ("Wala ko {form}.", "I didn't {root}."),
            ("{Form} ko kada adlaw.", "I {root} every day."),
            ("Gusto ko {form}.", "I want to {root}."),
        )
        for key in ("mo-mi", "mag-nag")
    },
    "maka-naka": (("Wala ko {form}.", "I couldn't {root}."), ("Dili ko {form}.", "I can't {root}.")),
}
# How a pattern's unreal form has to be worded for the root's own English to
# stand in its lines, ``{verb}`` the root's English. An aspect pair's is "will"
# or, for a durative, "will be" and its -ing.
_UNREAL_ENGLISH: dict[str, tuple[str, ...]] = {"maka-naka": ("can {verb}",)}
# How a pattern's first form has to be worded in a gloss table: the chain's
# "I can't {base}" / "I couldn't {base}" frames strip this prefix to say {base}.
_UNREAL_PREFIX: dict[str, str] = {"maka-naka": "can "}
_ASPECT_ENGLISH = ("will {verb}", "will be {verb}ing")
PATTERN_AFFIXES: tuple[str, ...] = tuple(
    f.removeprefix("verb:") for p in PATTERNS if not p.sentences for f in p.features
)


def spell(root: str, affix: str) -> str:
    """*affix* attached to *root*. A consonant-final prefix takes a hyphen before
    a vowel-initial root (``mag-ampo``); a vowel-final one does not (``moadto``)."""
    hyphen = "-" if affix[-1] not in _VOWELS and root[0] in _VOWELS else ""
    return f"{affix}{hyphen}{root}"


@cache
def load_affix_counts(path: Path) -> dict[tuple[str, str], int]:
    """``(root, affix) -> occurrences`` from *path*, read once per process."""
    counts: dict[tuple[str, str], int] = {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if line and not line.startswith("#"):
                root, affix, count = line.split("\t")
                counts[(root, affix)] = int(count)
    return counts


def pattern_forms(
    root: str, pattern: AffixPattern, *, counts: dict[tuple[str, str], int] | None = None
) -> tuple[str, ...] | None:
    """*root* spelled across *pattern*, or ``None`` unless native news uses every form."""
    if pattern.sentences:
        return None
    table = load_affix_counts(COUNTS_PATH) if counts is None else counts
    root = root.casefold()
    affixes = [feature.removeprefix("verb:") for feature in pattern.features]
    if any(table.get((root, affix), 0) < VOUCH_FLOOR for affix in affixes):
        return None
    return tuple(spell(root, affix) for affix in affixes)


@cache
def load_affix_glosses(path: Path) -> dict[tuple[str, str], tuple[str, tuple[str, ...]]]:
    """``(root, pattern key) -> (the root's English, the English of each form)`` from *path*.

    A row whose pattern is unknown, or that does not have exactly one English
    per form, raises: a half-written row must not become a half-worded drill.
    """
    cells = {pattern.key: len(pattern.features) for pattern in PATTERNS}
    glosses: dict[tuple[str, str], tuple[str, tuple[str, ...]]] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line or line.startswith("#"):
            continue
        root, key, root_english, *forms = line.split("\t")
        if len(forms) != cells.get(key):
            raise ValueError(
                f"{path.name}:{number}: {root} {key} needs {cells.get(key)} English forms, has {len(forms)}"
            )
        if (prefix := _UNREAL_PREFIX.get(key)) is not None and not forms[0].startswith(prefix):
            raise ValueError(
                f"{path.name}:{number}: {root} {key} unreal English must start with {prefix!r}, has {forms[0]!r}"
            )
        glosses[(root, key)] = (root_english, tuple(forms))
    return glosses


def pattern_glosses(root: str, pattern: AffixPattern) -> tuple[str, tuple[str, ...]] | None:
    """The hand-written English for *root* in *pattern*, or ``None`` when there is none."""
    if pattern.sentences:
        return None
    return load_affix_glosses(GLOSSES_PATH).get((root.casefold(), pattern.key))


def pattern_lines(root: str, pattern: AffixPattern) -> tuple[tuple[str, str], ...]:
    """The whole lines that show *root*'s unreal form after wala and as a habit, or none.

    None unless the unreal form is worded as "will" plus the root's own English,
    for a durative "will be" and its -ing form, and for the potential "can"
    (``_UNREAL_ENGLISH``): only then does the root's
    English stand in an English sentence as a verb meaning what the form means.
    ``mouban`` is "will go along" and ``uban`` is "accompany", so "I didn't
    accompany" would be a line about something else. An -ing that is not the
    verb plus "ing" (coming, sitting) loses the lines rather than gaining a
    wrong one.

    A sentence pattern has none: its cells are already whole lines.
    """
    if pattern.sentences:
        return ()
    forms, glosses = pattern_forms(root, pattern), pattern_glosses(root, pattern)
    if forms is None or glosses is None:
        return ()
    wordings = _UNREAL_ENGLISH.get(pattern.key, _ASPECT_ENGLISH)
    if glosses[1][0] not in [wording.format(verb=glosses[0]) for wording in wordings]:
        return ()
    form = forms[0]
    return tuple(
        (line.format(form=form, Form=form.capitalize()), english.format(root=glosses[0]))
        for line, english in _LINES.get(pattern.key, ())
    )


def pattern_sentences(root: str, pattern: AffixPattern) -> PatternSentences | None:
    """The checked sentences *root* can be drilled in, or ``None``.

    ``None`` unless *pattern* is taught as sentences and somebody has written
    the root's row. The doer alternates down the table so both are drilled;
    the object is the row's first. The first two cells are the actor forms
    the learner already has (``contrast``), said whole; the last two are the
    pattern's own.
    """
    if not pattern.sentences:
        return None
    row = focus_row(root)
    if row is None:
        return None
    roots = focus_roots()
    doer = DOERS[roots.index(row.root) % 2]
    obj = row.objects[0]
    cells = tuple(focus_sentence(row, i, doer, obj) for i in range(4))
    return PatternSentences(
        english=row.english,
        forms=row.forms,
        cells=tuple((cell.text, cell.english) for cell in cells),
        stressed=tuple(cell.stressed for cell in cells),
        contrast=2,
        regular=row.forms[2] == row.root + "on",
    )


def pattern_cards(root: str, pattern: AffixPattern) -> tuple[PatternCard, ...]:
    """*root*'s focus cards, one per cell in *pattern*'s card order, or none.

    The k-th card takes the row's k-th object round its list and the k-th doer
    round ``DOERS``, so a root's four cards do not all say one sentence.
    """
    row = focus_row(root) if pattern.sentences else None
    if row is None:
        return ()
    cards = []
    for k, feature in enumerate(pattern.card_features):
        cell = focus_sentence(
            row, _FOCUS_CELLS.index(feature), DOERS[k % len(DOERS)], row.objects[k % len(row.objects)]
        )
        cards.append(PatternCard(feature, cell.text, cell.english, cell.stressed, cell.bold))
    return tuple(cards)


def pattern_roots(pattern: AffixPattern) -> tuple[str, ...]:
    """The roots worded for *pattern*, in the gloss table's own order."""
    if pattern.sentences:
        return focus_roots()
    return tuple(root for root, key in load_affix_glosses(GLOSSES_PATH) if key == pattern.key)


# The affix drill card's chain (tunatale-5i1p.6; brief-ve4p-affix-drill-card-2026-11.md).
# Each frame is ``(sentence, its English, the cue)``: ``{unreal}`` / ``{real}`` are the
# root's two forms, ``{root}`` its English and ``{real_english}`` the real form's. The first
# frame is the model. A cue of ``None`` swaps the ROOT, keeping the frame before: from that
# step on the card says root C, which the learner's audio drill never voiced.
#
# Checked against Wolff's dictionary and Bunye & Yap, NOT by a native speaker:
#   {Mo} ko ugma.         "Muadtu ku didtu ugmà, I will go there tomorrow"
#   {Mi} ko gahapon.      "Miadtu ku didtu gahápun, I went there yesterday"
#   {Mo} ko kada adlaw.   already in _LINES ("Mumata mi sa alas singku káda buntag")
#   {Mo} ko unya.         "Mukáun ku unyà, I will eat later"
#   {Mi} ko ganiha.       "Milakaw siya ganíhang buntag, She left this morning"
#   Wala ko {mo} ganiha.  B&Y lesson 7: "Wala sila muadto sa sine gabii"; Wolff "Wala ku muadtu didtu"
# Left out on purpose: "Dili ko {mo} ugma." is good Cebuano, but it would grade dili against
# wala, which is not this pattern.
_ROOT_CUE = None
# The back's gloss of each cue a frame swaps in (tunatale-h0q3.79; owner 12-06: "+ ganiha" gets
# "earlier today"). Wolff's dictionary: gahápun "yesterday"; unyà "at a later time"; ganíha
# "before, at a previous time" (worded as the frames word it); káda "each, every"; walà "preceding
# verbs: did not"; dílì "no, not (negates ... future verbs)". A root cue is glossed with the
# root's own English from the gloss table.
_CUE_GLOSSES: dict[str, str] = {
    "ugma": "tomorrow",
    "gahapon": "yesterday",
    "unya": "later",
    "ganiha": "earlier today",
    "kada adlaw": "every day",
    "wala": "did not",
    "dili": "not (future)",
}
_CHAINS: dict[str, tuple[tuple[str, str, str | None], ...]] = {
    "mo-mi": (
        ("{unreal} ko ugma.", "I'll {root} tomorrow.", ""),
        ("{real} ko gahapon.", "I {real_english} yesterday.", "gahapon"),
        ("{real} ko gahapon.", "I {real_english} yesterday.", _ROOT_CUE),
        ("{unreal} ko kada adlaw.", "I {root} every day.", "kada adlaw"),
        ("{unreal} ko unya.", "I'll {root} later.", "unya"),
        ("{real} ko ganiha.", "I {real_english} earlier today.", "ganiha"),
        ("Wala ko {unreal} ganiha.", "I didn't {root} earlier today.", "wala"),
    ),
    # The potential's own dili / wala frames are in _LINES; the time frames and
    # the "{base}" English come from Bunye & Yap, Cebuano for Beginners, lesson
    # 39 (the abilitative), substitution drill 2, which sets the two columns
    # side by side: "Dili ako makalaba pero makahugas ako unya. / Wala ako
    # makalaba pero nakahugas ako ganina"; "Dili siya makaluto pero makalimpyo
    # siya ugma. / Wala siya makaluto pero nakalimpyo siya gahapon". Checked
    # against that and Wolff's dictionary, NOT by a native speaker:
    #   {Maka} ko ugma.          I {can} tomorrow.
    #   {Naka} ko gahapon.       I {managed} yesterday.
    #   {Naka} ko ganiha.        I {managed} earlier today. B&Y writes ganina; Wolff has ganíha.
    #   {Maka} ko unya.          I {can} later.
    #   Dili ko {maka} unya.     I can't {base} later. Wolff: "Dì ta makaulì kay way trák,
    #                            We can not go home because there's no bus" (45 examples)
    #   Wala ko {maka} gahapon.  I couldn't {base} yesterday. Wolff: "Wà ku makasakay dáyun"
    #                            (29 examples). Control: wala + naka- across all three
    #                            books found one hit, spanning two clauses.
    "maka-naka": (
        ("{unreal} ko ugma.", "I {unreal_english} tomorrow.", ""),
        ("{real} ko gahapon.", "I {real_english} yesterday.", "gahapon"),
        ("{real} ko gahapon.", "I {real_english} yesterday.", _ROOT_CUE),
        ("{real} ko ganiha.", "I {real_english} earlier today.", "ganiha"),
        ("{unreal} ko unya.", "I {unreal_english} later.", "unya"),
        ("Dili ko {unreal} unya.", "I can't {base} later.", "dili"),
        ("Wala ko {unreal} gahapon.", "I couldn't {base} yesterday.", "gahapon"),
    ),
}
# Root A, in the order it is chosen: the gloss rows whose sentences stand without an object
# or a place. adto wants a place, tan-aw and sulti an object, and sulod and uban are not
# worded "will {root}" (the test ``pattern_lines`` applies).
_CHAIN_ROOTS: dict[str, tuple[str, ...]] = {
    "mo-mi": ("lakaw", "balik", "anhi", "kaon", "inom"),
    # The gloss rows that stand without an object or a place. kita and dala want an
    # object, adto a place; they would make the chain's bare sentences ungrammatical.
    "maka-naka": ("gawas", "sulod", "bayad", "inom"),
}


def chain_roots(pattern: AffixPattern) -> tuple[str, ...]:
    """The roots *pattern*'s chain may open on (root A), in the order they are chosen."""
    return _CHAIN_ROOTS.get(pattern.key, ())


def _card_only_roots(pattern: AffixPattern) -> tuple[str, ...]:
    return tuple(root for root, key in load_affix_glosses(CARD_ROOTS_PATH) if key == pattern.key)


def _worded(root: str, pattern: AffixPattern, path: Path) -> tuple[tuple[str, ...], tuple[str, tuple[str, ...]]] | None:
    """*root*'s forms and English in *pattern* from the table at *path*, or ``None`` unless both are there."""
    forms, glosses = pattern_forms(root, pattern), load_affix_glosses(path).get((root, pattern.key))
    return None if forms is None or glosses is None else (forms, glosses)


def _say(frame: str, english: str, worded: tuple[tuple[str, ...], tuple[str, tuple[str, ...]]]) -> tuple[str, str]:
    (unreal, real), (root_english, (unreal_english, real_english)) = worded
    text = frame.format(unreal=unreal, real=real)
    return text[0].upper() + text[1:], english.format(
        root=root_english,
        unreal_english=unreal_english,
        real_english=real_english,
        base=unreal_english.removeprefix("can "),
    )


def pattern_chain(
    pattern: AffixPattern, drilled: Sequence[str], understood: Callable[[str], bool]
) -> PatternChain | None:
    """The affix drill card's chain for *pattern*, or ``None``.

    Root A is the first chain root the studied lesson's drill voiced
    (*drilled*); none, and there is no card (``DRILL_CARD_NO_ROOT``). Root C is
    the first card-only root *understood* accepts (the caller decides: the
    learner knows it, and no listened drill voiced it); none, and the chain
    root after A stands in (``DRILL_CARD_NO_NEW_ROOT``).
    """
    frames = _CHAINS.get(pattern.key)
    if frames is None:
        return None
    voiced = {root.casefold() for root in drilled}
    chain = chain_roots(pattern)
    a = next((root for root in chain if root in voiced and _worded(root, pattern, GLOSSES_PATH)), None)
    if a is None:
        _log.info("DRILL_CARD_NO_ROOT pattern=%s drilled=%s", pattern.key, ",".join(drilled))
        return None
    c = next(
        (
            (root, worded)
            for root in _card_only_roots(pattern)
            if understood(root) and (worded := _worded(root, pattern, CARD_ROOTS_PATH))
        ),
        None,
    )
    if c is None:
        i = chain.index(a)
        root = (chain[i + 1 :] + chain[:i])[0]
        c = (root, _worded(root, pattern, GLOSSES_PATH))
        _log.info("DRILL_CARD_NO_NEW_ROOT pattern=%s root=%s", pattern.key, root)
    cue_root, worded = a, _worded(a, pattern, GLOSSES_PATH)
    model, model_english = _say(*frames[0][:2], worded)
    steps = []
    for frame, english, cue in frames[1:]:
        if cue is _ROOT_CUE:
            cue_root, worded = c
            cue, gloss = cue_root, worded[1][0]
        else:
            gloss = _CUE_GLOSSES[cue]
        steps.append(ChainStep(cue, *_say(frame, english, worded), cue_english=gloss))
    return PatternChain(model=model, english=model_english, steps=tuple(steps))


# --- the time-word drill (tunatale-frl5.3) --------------------------------------
#
# A pattern's drill from its second lesson on: the same checked frames as the card, over
# more roots and in an order drawn from the lesson's title.
_FOCUS_PATTERN = "on-gi"  # its sentences name an object, so it walks a way of its own (``focus_time_words``)
TIME_WORD_STEPS = 18
TIME_WORD_SHOWN = 2  # the first steps, said for the learner
# Four roots in six frames are 24 sentences, and a drill says 19 of them. mag-/nag- has one frame
# fewer, and with four roots every drill of it ended in three or four wala sentences in a row.
_TIME_WORD_ROOTS = {"mag-nag": 5}
_DEFAULT_TIME_WORD_ROOTS = 4
_MIN_ASKS = 10  # steps of the learner's own that need a form the sentence before did not say
_MIN_ASKS_PER_FORM = 4
_MIN_CHOSEN = 6  # of those, the ones where a time word or a negator changes the affix
_TRIES = 10_000  # random walks before giving up, loudly; the test holds the worst case far below

# Frames only a time-word drill reads (tunatale-frl5.7). They are not in ``_CHAINS``, because every
# pattern there gets an affix drill card. The English takes its words from ``time_word_roots.tsv``.
#
# A time word may ask for a form only when no source uses the OTHER form with it, or the learner is
# right and told they are wrong. So mag-/nag- has no "kada adlaw": Wolff, "Nagbayad mig kinyintus
# káda búlan, We paid five hundred a month". Checked against Wolff's dictionary and Bunye & Yap,
# NOT by a native speaker:
#   {Mag} ko ugma.        B&Y 20 F "Magpalit ako ug relo ugma." "will be / was ...ing" is Wolff's gloss.
#   {Nag} ko gahapon.     B&Y 20, summary table
#   {Mag} ko unya.        B&Y 20 F "Magprito sila ug manok unya."
#   {Nag} ko ganiha.      B&Y 20 "Naghugas ako ug plato ganina." (Wolff writes ganíha)
#   Wala ko {mag} ganiha. Wolff, mag-: "Walà siya magsulti, He didn't say."
#   {Ma} ko ugma.         B&Y 33 D "Maligo siya sa suba ugma uban ni Juan."
#   {Na} ko gahapon.      B&Y 33 "Nangapelde sila sa sugal sa bulangan gahapon."
#   {Ma} ko kada adlaw.   Wolff, buntag: "Malígù siya buntagbuntag, She takes a bath every morning."
#   {Ma} ko unya.         B&Y 33 D "Madunot unya ang saging."
#   {Na} ko ganiha.       the weakest: no hit with this word; Wolff "Nabilar ku gabíi"
#   Wala ko {ma} ganiha.  B&Y 33 B "Wala ako matulog ug dyutay ganina."
_TIME_FRAMES: dict[str, tuple[tuple[str, str], ...]] = {
    "mag-nag": (
        ("{unreal} ko ugma.", "I'll be {ing} tomorrow."),
        ("{real} ko gahapon.", "I was {ing} yesterday."),
        ("{unreal} ko unya.", "I'll be {ing} later."),
        ("{real} ko ganiha.", "I was {ing} earlier today."),
        ("Wala ko {unreal} ganiha.", "I didn't {base} earlier today."),
    ),
    "ma-na": (
        ("{unreal} ko ugma.", "I'll {base} tomorrow."),
        ("{real} ko gahapon.", "I {past} yesterday."),
        ("{unreal} ko kada adlaw.", "I {base} every day."),
        ("{unreal} ko unya.", "I'll {base} later."),
        ("{real} ko ganiha.", "I {past} earlier today."),
        ("Wala ko {unreal} ganiha.", "I didn't {base} earlier today."),
    ),
}
# What the page's table says each form means, in those sentences' own words.
_TIME_WORD_FORMS = {"mag-nag": ("will be {ing}", "was {ing}"), "ma-na": ("will {base}", "{past}")}
_FRAME = re.compile(r"(?:(?P<negator>Wala|Dili) ko )?\{(?P<cell>unreal|real)\}(?: ko)? (?P<time>.+)\.")


@dataclass(frozen=True)
class _TimeFrame:
    text: str
    english: str
    negator: str
    cell: str
    time: str

    def cue_from(self, before: _TimeFrame) -> str | None:
        """The one word that turns *before* into this frame, or ``None`` when it takes more than one.

        ``+ gahapon`` also takes ``Dili ... unya`` to ``Wala ... gahapon``, as in the card's
        chain: which negator a past takes is part of what the time word decides.
        """
        if self.negator == before.negator:
            return self.time if self.time != before.time else None
        if self.time == before.time:
            return self.negator.casefold() or None  # nothing says "take the negator away"
        return self.time if (before.negator, self.negator) == ("Dili", "Wala") else None


def _time_frames(pattern: AffixPattern) -> tuple[_TimeFrame, ...]:
    """*pattern*'s frames, its own or the card's, each once: a root swap in ``_CHAINS`` repeats the frame before it.

    Raises for a frame it cannot take apart, or whose time word has no gloss: a
    frame left out, or a cue read wrong, would be a wrong drill and no error.
    """
    frames = []
    own = _TIME_FRAMES.get(pattern.key) or ((text, english) for text, english, _ in _CHAINS[pattern.key])
    for text, english in dict.fromkeys(own):
        m = _FRAME.fullmatch(text)
        if m is None or m["time"] not in _CUE_GLOSSES:
            raise ValueError(f"{pattern.key}: no time-word drill can be built from the frame {text!r}")
        frames.append(_TimeFrame(text, english, m["negator"] or "", m["cell"], m["time"]))
    return tuple(frames)


def _walk(
    frames: tuple[_TimeFrame, ...], roots: tuple[str, ...], rng: random.Random
) -> list[tuple[str, str, _TimeFrame]] | None:
    """One random chain of ``(cue, root, frame)``, or ``None`` when it runs dry or asks too little.

    It opens as the card does: the first real frame, then another root.
    """
    model = frames[0]
    real = next(frame for frame in frames if frame.cell == "real")
    said = [("", roots[0], model), (real.time, roots[0], real)]
    swapped = rng.choice(roots[1:])
    said.append((swapped, swapped, real))
    used = {(root, frame) for _, root, frame in said}
    while len(said) <= TIME_WORD_STEPS:
        _, root, frame = said[-1]
        moves = [(cue, root, to) for to in frames if (cue := to.cue_from(frame))]
        moves += [(other, other, frame) for other in roots if other != root]
        moves = [move for move in moves if move[1:] not in used]
        if not moves:
            return None
        said.append(rng.choice(moves))
        used.add(said[-1][1:])
    own = list(pairwise(said))[TIME_WORD_SHOWN:]
    asked = Counter(b[2].cell for a, b in own if (a[1], a[2].cell) != (b[1], b[2].cell))
    chosen = sum(a[2].cell != b[2].cell for a, b in own)
    enough = asked.total() >= _MIN_ASKS and min(asked["unreal"], asked["real"]) >= _MIN_ASKS_PER_FORM
    return said if enough and chosen >= _MIN_CHOSEN else None


@cache
def load_time_word_roots(path: Path) -> dict[str, dict[str, dict[str, str]]]:
    """``pattern key -> root -> its base, ing and past`` from *path*. A row that is not whole raises."""
    table: dict[str, dict[str, dict[str, str]]] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line or line.startswith("#"):
            continue
        cells = line.split("\t")
        if len(cells) != 5 or not all(cells) or cells[0] not in _TIME_FRAMES:
            raise ValueError(
                f"{path.name}:{number}: needs a pattern with frames, a root, base, -ing and past: {line!r}"
            )
        key, root, *english = cells
        table.setdefault(key, {})[root] = dict(zip(("base", "ing", "past"), english, strict=True))
    return table


def time_word_root(root: str, pattern: AffixPattern) -> tuple[str, tuple[tuple[str, str], ...]] | None:
    """*root*'s English and each of its forms with its English, for a root only a time-word drill words."""
    words = load_time_word_roots(TIME_WORD_ROOTS_PATH).get(pattern.key, {}).get(root)
    if words is None:
        return None
    english = [form.format(**words) for form in _TIME_WORD_FORMS[pattern.key]]
    return words["base"], tuple(zip(pattern_forms(root, pattern), english, strict=True))


def time_word_chain(pattern: AffixPattern, used: Sequence[str], seed: str) -> PatternChain | None:
    """The time-word drill's chain for *pattern*, or ``None`` when nobody has checked frames for it.

    It opens on the first of *used* (the roots the story said) that the frames can say, takes
    the rest of them next, and fills up from the chain's own roots. Each step changes the time
    word, the root or the negator, and no sentence comes twice. The order is drawn from *seed*,
    so one lesson always gets the same drill.
    """
    seed = f"{seed}:{pattern.key}"
    if pattern.key == _FOCUS_PATTERN:
        return focus_time_chain(used, seed, steps=TIME_WORD_STEPS, shown=TIME_WORD_SHOWN)
    if pattern.key in _TIME_FRAMES:
        words = load_time_word_roots(TIME_WORD_ROOTS_PATH)[pattern.key]
        own = tuple(words)
    elif pattern.key in _CHAINS:
        words, own = None, chain_roots(pattern)
    else:
        return None
    count = _TIME_WORD_ROOTS.get(pattern.key, _DEFAULT_TIME_WORD_ROOTS)
    roots = tuple(dict.fromkeys([*(root for root in used if root in own), *own]))[:count]

    def say(root: str, frame: _TimeFrame) -> tuple[str, str]:
        if words is None:
            return _say(frame.text, frame.english, _worded(root, pattern, GLOSSES_PATH))
        unreal, real = pattern_forms(root, pattern)
        text = frame.text.format(unreal=unreal, real=real)
        return text[0].upper() + text[1:], frame.english.format(**words[root])

    def gloss(cue: str) -> str:
        if cue in _CUE_GLOSSES:
            return _CUE_GLOSSES[cue]
        return _worded(cue, pattern, GLOSSES_PATH)[1][0] if words is None else words[cue]["base"]

    frames = _time_frames(pattern)
    rng = random.Random(seed)
    said = next(walk for _ in range(_TRIES) if (walk := _walk(frames, roots, rng)))
    model, english = say(roots[0], frames[0])
    steps = tuple(ChainStep(cue, *say(root, frame), cue_english=gloss(cue)) for cue, root, frame in said[1:])
    return PatternChain(model=model, english=english, steps=steps, roots=roots)
