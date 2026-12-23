"""Cebuano affixation by the rules of Wolff's Dictionary, Introduction §5-6 (tunatale-tofg.3).

Two directions over one set of rules:

* :func:`generate` — root + affix to the forms §5 allows, each tagged with the
  rules it applied;
* :func:`decode` — a surface to every (root, affix) the rules explain, among the
  roots a caller passes (Wolff's headwords, in practice).

§5 calls most of its alternations tendencies ("the tendency is to drop the
vowel", "almost always", "tend to be metathesized"), so generation returns
CANDIDATES, not one answer: a caller that needs one form ranks them by what is
attested. Decoding is the same rules run as a search, kept honest by the root
list. Design: ``.beads-tasks/briefs/design-ceb-affix-decoder.md``.

Spelling is Wolff's (§3.2): three vowels; an acute marks a long vowel; a grave
marks a glottal stop after its vowel (``walà``); a hyphen after a consonant is a
glottal stop (``tan-aw``); two vowels side by side have one between them, and a
vowel-initial word starts with one. Internally a word is a list of sounds with
the glottal stop written out (``ʔ``) and ``ng`` as one sound (``ŋ``).
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from functools import cache, lru_cache
from itertools import chain, repeat
from pathlib import Path
from typing import Any, NamedTuple

_VOWELS = frozenset("aiueo")
_ACUTE, _GRAVE, _CIRCUMFLEX, _MACRON, _WEDGE = "́", "̀", "̂", "̄", "̌"
_VELARS = frozenset("kgŋ")
_LIQUIDS = frozenset("lr")


class Candidate(NamedTuple):
    surface: str  # in Wolff's spelling
    rules: tuple[str, ...]  # the §5 sections applied, in order


class Analysis(NamedTuple):
    root: str  # as the caller's root list spells it
    affix: str  # as AFFIXES spells it, shift marks left off
    rules: tuple[str, ...]


class _Sound(NamedTuple):
    s: str  # a vowel letter, a consonant letter, "ŋ" or "ʔ"
    long: bool = False
    # Which letters of the root this sound spells (indices into strip_marks(root)), or the
    # tag of what put it there: "p" prefix, "i" infix, "s" suffix, "+" a rule's own. One
    # entry per letter it is written with. generate() never looks at it; letter_map() does.
    origin: tuple[int | str, ...] = ()


# ── the affixes: §6.1's chart, §6.2's derivational prefixes, and the suffixes §5 uses ──────────

_PREFIXES = (
    # §6.1 active: punctual, durative, potential
    "mu", "mi", "ni", "ning", "ming", "mag", "maga", "nag", "naga", "ga", "maka", "ka", "naka",
    # passives: direct/instrumental past, durative, potential
    "gi", "gina", "ma", "na", "i", "iga", "ika", "gika",
    # §6.2 bases and the active forms they take (paN- -> naN-/maN-, ...)
    "pa", "paN", "maN", "naN", "hiN", "hi", "ha", "pakig", "makig", "nakig", "paki",
    "paniN", "maniN", "naniN", "pani", "mani", "nani", "panggi", "manggi", "nanggi",
    "magka", "nagka", "makapa", "nakapa", "pag", "paga",
    # nouns: tig- 'one who usually does [so-and-so]' (its own entry)
    "tig",
)  # fmt: skip
#: Prefixes on a prefixed base, outer first: paN-, maN-, naN- on a ka- base, Wolff's panga-
#: (printed inside the ka- sub-entry: matay 'panga-(←) ... Nangamátay', lígù 'mangalígù').
_PREFIX_STACKS = ("paN+ka", "maN+ka", "naN+ka")
_SUFFIXES = ("un", "a", "an", "i", "ay", "ánay", "unun", "anan", "ánun")
#: §7.0's productive -in- (nominal and past-participle forms); after the word's first consonant
_INFIXES = ("in",)
_CIRCUMFIXES = (
    ("paga", "un"), ("paga", "a"), ("gi", "an"), ("gina", "an"), ("paga", "an"), ("paga", "i"),
    ("ma", "an"), ("ka", "an"), ("na", "an"), ("ma", "i"), ("ka", "i"), ("hi", "an"), ("hi", "i"),
    ("gika", "an"), ("gika", "i"),
    ("gi", "un"),  # not the chart's: Wolff's own label for 'the extent of' (gidak-un, gitas-un)
)  # fmt: skip
#: §6.1's inflecting prefixes and suffixes. Each prefix is a whole cell of the chart, so it
#: takes an inflecting suffix only as a circumfix listed above (mi- + -a is no form).
_INFLECTING = frozenset(
    ("mu", "mi", "ni", "ning", "ming", "mag", "maga", "nag", "naga", "ga", "maka", "naka",
     "gi", "gina", "na", "i", "iga", "ika", "gika", "maN", "naN", "makig", "nakig", "magka", "nagka")
)  # fmt: skip
_INFLECTIONS = frozenset(("un", "a", "an", "i"))

#: Every single affix this module knows, spelled as Wolff labels it (``nag-``, ``-an``,
#: ``-in-``, and the chart's circumfixes ``ka-an``). A stacked affix joins pieces with
#: '+' (``ka-+-in-+-an``): at most one prefix, one infix and one suffix.
AFFIXES: tuple[str, ...] = (
    *(f"{p}-" for p in _PREFIXES),
    *(f"-{i}-" for i in _INFIXES),
    *(f"-{s}" for s in _SUFFIXES),
    *(f"{p}-{s}" for p, s in _CIRCUMFIXES),
)


def _label(pre: str, inf: str, suf: str) -> str:
    """The name of (prefix, infix, suffix): the chart's own for a listed circumfix."""
    if not inf and pre and suf and (pre, suf) in _CIRCUMFIXES:
        return f"{pre}-{suf}"
    pres = "+".join(f"{p}-" for p in pre.split("+")) if pre else ""
    return "+".join(x for x in (pres, inf and f"-{inf}-", suf and f"-{suf}") if x)


def _split_affix(affix: str) -> tuple[str, str, str, str]:
    """``'nag-(→)'`` -> (prefix, infix, suffix, shift); ``'ka-+-in-+-an'`` stacks."""
    shift = "→" if "(→)" in affix else "←" if "(←)" in affix else ""
    bare = affix.replace("(→)", "").replace("(←)", "")
    pre = inf = suf = ""
    for piece in bare.split("+"):
        if piece not in AFFIXES:
            raise ValueError(f"not an affix this module knows: {affix!r}")
        if piece.startswith("-") and piece.endswith("-"):
            inf = piece.strip("-")
        elif piece.startswith("-"):
            suf = piece[1:]
        elif piece.endswith("-"):
            pre = f"{pre}+{piece[:-1]}" if pre else piece[:-1]
        else:
            pre, _, suf = piece.partition("-")
    if "+" in pre and pre not in _PREFIX_STACKS:
        raise ValueError(f"not a prefix stack this module knows: {affix!r}")
    return pre, inf, suf, shift


def _grammatical(pre: str, suf: str) -> bool:
    """Whether a prefix and a suffix can stack. ma- and ka- also make adjectives and
    nouns with -un (ma-un, ka-un), but never take the subjunctive -a."""
    if not (pre and suf) or (pre, suf) in _CIRCUMFIXES or suf not in _INFLECTIONS:
        return True
    return _outer(pre) not in _INFLECTING and not (pre in ("ma", "ka") and suf == "a")


def _outer(pre: str) -> str:
    """The outermost prefix of a prefix or a stack (``maN+ka`` -> ``maN``)."""
    return pre.partition("+")[0]


def _infix_inside(pre: str) -> bool:
    """Whether -in- goes into the root, under *pre*: an inflecting prefix is added to the
    derived -in- base (nag- + binisayà, 'nagbinisayà'); any other prefix takes the infix
    itself (k-in-a-matay-an)."""
    return pre in _INFLECTING


_SUFFIX_BY_LETTERS = {"".join(c for c in unicodedata.normalize("NFD", s) if c.isascii()): s for s in _SUFFIXES}


def affix_of_label(label: str) -> str | None:
    """A sub-entry label as Wolff prints it (``ma-un``, ``-in-an``, ``hiN-(←)``) in this
    module's spelling (``ma-+-un``), or None for one it does not decode (``maN-r-``)."""
    bare = re.sub(r"\((?:→|←)\)", "", label)
    pre, _, rest = bare.partition("-")
    inf, _, suf = rest.partition("-") if "-" in rest else ("", "", rest)
    suf = _SUFFIX_BY_LETTERS.get(suf, suf)
    if (pre or inf or suf) and pre in ("", *_PREFIXES) and inf in ("", *_INFIXES) and suf in ("", *_SUFFIXES):
        return _label(pre, inf, suf)
    return None


# ── spelling <-> sounds ───────────────────────────────────────────────────────────────────────


def strip_marks(word: str) -> str:
    """*word* lower-cased with every accent removed; hyphens kept."""
    return "".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c)).lower()


def wolff_letters(word: str) -> str:
    """*word* in Wolff's letters: marks stripped, and today's o and e read as the u and i
    of his three vowels (§3.2), so a lesson's ``molangoy`` meets his ``languy``."""
    return strip_marks(word).replace("o", "u").replace("e", "i")


def _sounds(word: str) -> list[_Sound]:
    out: list[_Sound] = []
    chars = unicodedata.normalize("NFD", word.lower())
    i = 0
    while i < len(chars):
        c = chars[i]
        if c in _VOWELS:
            if not out or out[-1].s in _VOWELS:
                out.append(_Sound("ʔ"))  # word-initial, or between two vowels
            marks = ""
            while i + 1 < len(chars) and unicodedata.combining(chars[i + 1]):
                i += 1
                marks += chars[i]
            out.append(_Sound(c, long=_ACUTE in marks or _MACRON in marks or _CIRCUMFLEX in marks))
            if _GRAVE in marks or _CIRCUMFLEX in marks:
                out.append(_Sound("ʔ"))
        elif c == "-":
            if out and out[-1].s not in _VOWELS and out[-1].s != "ʔ":
                out.append(_Sound("ʔ"))
        elif c == "n" and chars[i + 1 : i + 2] == "g":
            out.append(_Sound("ŋ"))
            i += 1
        elif not unicodedata.combining(c):
            out.append(_Sound(c))
        i += 1
    return out


def _pieces(sounds: list[_Sound]) -> list[tuple[str, tuple[int | str, ...]]]:
    """What each written piece of the spelling is, with the origin of the sound it spells."""
    out: list[tuple[str, tuple[int | str, ...]]] = []
    for k, snd in enumerate(sounds):
        prev = sounds[k - 1].s if k else ""
        nxt = sounds[k + 1].s if k + 1 < len(sounds) else ""
        if snd.s == "ʔ":
            if k == 0 or nxt in _VOWELS and prev in _VOWELS:
                continue  # unwritten word-initially and between vowels
            if prev in _VOWELS:
                text, origin = out[-1]
                text = unicodedata.normalize("NFD", text)
                text = text[:-1] if text.endswith(_ACUTE) else text  # one mark per vowel: the glottal's
                out[-1] = (text + _GRAVE, origin)
            else:
                out.append(("-", snd.origin))
        elif snd.s == "ŋ":
            out.append(("ng", snd.origin))
        else:
            out.append((snd.s + (_ACUTE if snd.long else ""), snd.origin))
    return out


def _spell(sounds: list[_Sound]) -> str:
    return unicodedata.normalize("NFC", "".join(text for text, _ in _pieces(sounds)))


def _tagged(sounds: Iterable[_Sound], tag: str) -> tuple[_Sound, ...]:
    """*sounds* (an affix's) marked as *tag*'s: one tag per letter they are written with."""
    return tuple(snd._replace(origin=(tag,) * (2 if snd.s == "ŋ" else 1)) for snd in sounds)


# ── §5.1: the stem a suffix attaches to ───────────────────────────────────────────────────────


def _is_c(snd: _Sound) -> bool:
    return snd.s not in _VOWELS


def _stems(root: list[_Sound]) -> set[tuple[tuple[_Sound, ...], tuple[str, ...]]]:
    """Every stem §5.12-5.15 lets *root* take before a suffix, with the rules applied."""
    base = tuple(root)
    stems: set[tuple[tuple[_Sound, ...], tuple[str, ...]]] = set()
    if not _is_c(base[-1]):
        # 5.13: a vowel-final root adds h or a glottal stop
        stems |= {(base + (_Sound("h", origin=("+",)),), ("5.13",)), (base + (_Sound("ʔ", origin=("+",)),), ("5.13",))}
    else:
        stems.add((base, ()))
        if base[-1].s in _LIQUIDS:
            stems.add((base[:-1] + (_Sound("h", origin=base[-1].origin),), ("5.15",)))  # imbitar -> imbitah-
    for stem, rules in list(stems):
        # 5.14: ʔVh becomes hVʔ (túu + h -> tuhuʔ)
        if len(stem) >= 3 and stem[-3].s == "ʔ" and not _is_c(stem[-2]) and stem[-1].s == "h":
            moved = (_Sound("h", origin=("+",)), stem[-2], _Sound("ʔ", origin=stem[-3].origin))
            stems.add((stem[:-3] + moved, (*rules, "5.14")))
            # 5.12 then drops the vowel before the moved h (gabíi + -an -> gabhian, Wolff's
            # 'nagabhian' and gabhiúna)
            if len(stem) >= 5 and not _is_c(stem[-4]) and _is_c(stem[-5]):
                stems.add((stem[:-4] + moved, (*rules, "5.14", "5.12")))
        # 5.12: the vowel of the final syllable drops (dakup -> dakp-)
        if len(stem) >= 3 and _is_c(stem[-3]) and not _is_c(stem[-2]) and _is_c(stem[-1]):
            dropped = stem[:-2] + stem[-1:]
            stems.add((dropped, (*rules, "5.12")))
            c1, c2 = dropped[-2], dropped[-1]
            # 5.14: ʔC/hC become Cʔ/Ch; a liquid or s swaps with the consonant it abuts,
            # either side (putus -> puts- -> pust-), and so does n before m (inum -> imn-)
            if c1.s in "ʔhlrsn" or c2.s in "lrs":
                stems.add((dropped[:-2] + (c2, c1), (*rules, "5.12", "5.14")))
    changed: set[tuple[tuple[_Sound, ...], tuple[str, ...]]] = set()
    for stem, rules in stems:
        # 5.15: l or r abutting a consonant becomes d, and g next to a velar
        for k in range(max(0, len(stem) - 3), len(stem)):
            if stem[k].s not in _LIQUIDS | {"d"}:
                continue
            near = {stem[j].s for j in (k - 1, k + 1) if 0 <= j < len(stem) and _is_c(stem[j])}
            if near & _VELARS:
                changed.add((stem[:k] + (_Sound("g", origin=stem[k].origin),) + stem[k + 1 :], (*rules, "5.15")))
            elif near and stem[k].s in _LIQUIDS:
                changed.add((stem[:k] + (_Sound("d", origin=stem[k].origin),) + stem[k + 1 :], (*rules, "5.15")))
    return stems | changed


def _suffixed(root: list[_Sound], suffix: str) -> set[tuple[tuple[_Sound, ...], tuple[str, ...]]]:
    tail = _tagged(_sounds(suffix)[1:], "s")  # a suffix's own leading glottal is the stem's business
    out = set()
    for stem, rules in _stems(root):
        word = stem + tail
        out.add((word, rules))
        # 5.15: d between vowels becomes r or l (búkid + ka-an -> kabukíran / kabukílan)
        k = len(stem) - 1
        if word[k].s == "d" and not _is_c(word[k - 1]) and not _is_c(word[k + 1]):
            for liquid in "rl":
                out.add((word[:k] + (_Sound(liquid, origin=word[k].origin),) + word[k + 1 :], (*rules, "5.15")))
    return out


# ── prefixes ──────────────────────────────────────────────────────────────────────────────────


def _prefixed(prefix: str, word: tuple[_Sound, ...]) -> set[tuple[_Sound, ...]]:
    """*prefix* on *word*. ``N`` is the nasal that takes the place of p b (m), t d s (n) and
    k (ng), and is ng before anything else."""
    if "+" in prefix:
        outer, _, inner = prefix.partition("+")
        return {w for base in _prefixed(inner, word) for w in _prefixed(outer, base)}
    head = _tagged(_sounds(prefix.removesuffix("N")), "p")
    if not prefix.endswith("N"):
        return {head + word}
    first = word[0].s
    m, n, ng = _tagged([_Sound("m"), _Sound("n"), _Sound("ŋ")], "p")
    if first in "pb":
        return {head + (m,) + word[1:]}
    if first in "tds":
        return {head + (n,) + word[1:]}
    if first == "k":
        return {head + (ng,) + word[1:]}
    if first == "ʔ":  # a vowel-initial root: the glottal may stay or go
        return {head + (ng,) + word, head + (ng,) + word[1:]}
    return {head + (ng,) + word}


# ── the two directions ────────────────────────────────────────────────────────────────────────


def _infixed(infix: str, word: tuple[_Sound, ...]) -> set[tuple[_Sound, ...]]:
    """*infix* after the word's first consonant, a vowel-initial word's glottal included
    (k-in-a-matay-an, ʔ-in-ubra-han); before l, -in- may also come first as ni-
    (Wolff's entry 'ni-, -in-': linaktan, nilaktan)."""
    sounds = _tagged(_sounds(infix)[1:], "i")
    out = {word[:1] + sounds + word[1:]}
    if infix == "in" and word[0].s == "l":
        out.add(sounds[::-1] + word)
    return out


def _derived(
    sounds: list[_Sound], pre: str, inf: str, suf: str
) -> Iterable[tuple[tuple[_Sound, ...], tuple[str, ...]]]:
    """Every word (as sounds) and the rules applied that §5 makes of *sounds* plus the affixes.
    The one copy of the derivation: :func:`generate` spells it, :func:`letter_map` reads its origins."""
    words = _suffixed(sounds, suf) if suf else {(tuple(sounds), ())}
    for word, rules in words:
        if inf and _infix_inside(pre):
            for based in _infixed(inf, word):
                for full in _prefixed(pre, based):
                    yield full, rules
            continue
        for prefixed in _prefixed(pre, word) if pre else {word}:
            for full in _infixed(inf, prefixed) if inf else {prefixed}:
                yield full, rules


def _generated(root: str, affix: str) -> tuple[Candidate, ...]:
    """§5's forms for (root, affix).

    Not memoized: its one hot caller, :func:`_surfaces`, is, and a second memo here held
    176,996 entries with 0 hits after the reader had seen every stored lesson, ~90 MiB
    (tunatale-ote1).
    """
    pre, inf, suf, shift = _split_affix(affix)
    out: dict[str, tuple[str, ...]] = {}
    for full, rules in _derived(_sounds(root), pre, inf, suf):
        surface, applied = _spell(list(full)), rules
        if shift:
            from app.plugins.languages.ceb.wolff_dictionary import shifted

            surface, applied = shifted(surface, shift), (*rules, "5.11")
        out.setdefault(surface, applied)
    return tuple(Candidate(s, r) for s, r in sorted(out.items()))


def generate(root: str, affix: str) -> list[Candidate]:
    """The forms §5 allows for *root* (Wolff's spelling) plus *affix* (``nag-``, ``-an``,
    ``ka-an``, ``-in-+-an``, with ``(→)``/``(←)`` for a shift of stress, §5.11)."""
    return list(_generated(root, affix))


def _root_sounds(root: str) -> list[_Sound]:
    """*root*'s sounds, each marked with the letters of strip_marks(root) it is written with
    (ng is one sound and two letters; an unwritten glottal stop has none)."""
    sounds = _sounds(root)
    spans: dict[int, tuple[int, ...]] = {}
    start = 0
    for text, (k,) in _pieces([snd._replace(origin=(i,)) for i, snd in enumerate(sounds)]):
        spans[k] = tuple(range(start, start := start + len(strip_marks(text))))
    return [snd._replace(origin=spans.get(i, ())) for i, snd in enumerate(sounds)]


def letter_map(surface: str, root: str, affix: str) -> tuple[int | str, ...] | None:
    """Which letters of *surface* spell *root*, one entry per letter of ``strip_marks(surface)``
    (hyphens included), or None when §5 does not make *surface* of *root* plus *affix*:

    * an int is the index, in ``strip_marks(root)``, of the root letter this letter spells.
      A letter a rule changed (l -> d, d -> r, a final r -> h) is the letter it replaced; a
      letter a rule moved (§5.14) keeps its index; a dropped root letter appears nowhere.
      Wolff's ng is two letters, each with its own index;
    * ``"p"`` / ``"i"`` / ``"s"`` is a prefix / infix / suffix letter (paN-'s nasal is ``"p"``:
      the root consonant it stands in for appears nowhere);
    * ``"+"`` is a letter that spells neither: §5.13's h, and a glottal-stop hyphen the root
      spells with no letter of its own.

    Accents, and so stress shifts, do not matter: the map is of letters. Several derivations
    can make one surface with different maps; the smallest by ``repr`` is taken, so the answer
    does not depend on set order."""
    pre, inf, suf, _ = _split_affix(affix)
    wanted = strip_marks(surface)
    spelled = [_letter_tags(list(full)) for full, _ in _derived(_root_sounds(root), pre, inf, suf)]
    maps = [tuple(tag for _, tag in tagged) for tagged in spelled if "".join(ch for ch, _ in tagged) == wanted]
    return min(maps, key=repr, default=None)


def _letter_tags(sounds: list[_Sound]) -> list[tuple[str, int | str]]:
    """Each letter of the stripped spelling of *sounds* with the origin it spells."""
    return [
        pair
        for text, origin in _pieces(sounds)
        for pair in zip(strip_marks(text), chain(origin, repeat("+")), strict=False)
    ]


@cache
def _stripped_roots(roots: frozenset[str]) -> dict[str, tuple[str, ...]]:
    """A root's letters -> the roots spelling it, sorted: decode's 'this is a headword'."""
    index: dict[str, list[str]] = {}
    for root in roots:
        index.setdefault(strip_marks(root), []).append(root)
    return {k: tuple(sorted(v)) for k, v in index.items()}


#: Letters no rule of §5 makes, drops or changes. A form holds exactly its root's, whatever order
#: 5.12 and 5.14 leave them in, except the one consonant a nasal prefix takes the place of.
_KEPT = frozenset("bkmnpstwyc")


def _kept(letters: str) -> str:
    return "".join(sorted(c for c in letters if c in _KEPT))


@cache
def _by_letters(roots: frozenset[str]) -> dict[tuple[str, str], tuple[tuple[str, int], ...]]:
    """(A root's first letter, all its kept letters) -> (root, the length of its letters)."""
    index: dict[tuple[str, str], list[tuple[str, int]]] = {}
    for root in roots:
        letters = strip_marks(root)
        index.setdefault((letters.lstrip("-")[:1], _kept(letters)), []).append((root, len(letters)))
    return {k: tuple(v) for k, v in index.items()}


def _root_keys(core: str, prefix: str) -> set[tuple[str, str]]:
    """The :func:`_by_letters` keys a root can have, given the core a prefix left.

    The consonant a nasal takes is the stem's first, and that need not be the root's first:
    das + -i drops its vowel and swaps (dsi, sdi), so hiN- takes the s (hindi).
    """
    core = core.lstrip("-")
    if not prefix.endswith("N"):
        return {(core[:1], _kept(core))}
    if core.startswith("ng"):
        rest = core[2:].lstrip("-")
        firsts, taken = {"k", rest[:1], *_VOWELS}, ("", "k")
    elif core.startswith("m"):
        rest, firsts, taken = core[1:], {"p", "b"}, ("p", "b")
    elif core.startswith("n"):
        rest, firsts, taken = core[1:], {"t", "d", "s"}, ("t", "d", "s")
    else:
        return set()
    return {(first, _kept(gone + rest)) for first in firsts for gone in taken}


def _shells() -> list[tuple[str, str, str]]:
    """Every (prefix, infix, suffix) decoding tries: each alone, and stacked."""
    pres, infs, sufs = ("", *_PREFIXES), ("", *_INFIXES), ("", *_SUFFIXES)
    shells = [(p, i, s) for p in pres for i in infs for s in sufs if (p or i or s) and _grammatical(p, s)]
    return shells + [(p, "", s) for p in _PREFIX_STACKS for s in ("", *_SUFFIXES) if _grammatical(p, s)]


@cache
def _lead(pre: str) -> str:
    """The letters *pre* starts a word with, its nasal left off: ``maN`` -> ``ma``; a stack
    is spelt whole, its outer nasal in place of the inner prefix's k (``maN+ka`` -> ``manga``)."""
    if "+" not in pre:
        return pre.removesuffix("N")
    (word,) = _prefixed(pre, ())
    return strip_marks(_spell(list(word)))


def _uninfixed(word: str, inf: str) -> str | None:
    """*word* with -in- taken out from after its first letter, or None when it is not there."""
    if word.startswith(inf):
        return word[len(inf) :] or None  # a vowel-initial root: in + ubra
    if word[1 : 1 + len(inf)] == inf:
        return word[:1] + word[1 + len(inf) :]
    if word.startswith("nil"):
        return word[2:]  # ni- before l
    return None


def _core(target: str, pre: str, inf: str, suf: str) -> str | None:
    """*target* with the shell's letters taken off, or None when they are not there."""
    if not target.endswith(suf):
        return None
    word = target[: len(target) - len(suf)] if suf else target
    lead = _lead(pre)
    if not lead:
        return (_uninfixed(word, inf) if inf else word) or None
    if inf and not _infix_inside(pre):
        lead = lead[:1] + inf + lead[1:]  # the infix sits after the prefix's first letter
    if not word.startswith(lead) or len(word) <= len(lead):
        return None
    core = word[len(lead) :]
    return _uninfixed(core, inf) if inf and _infix_inside(pre) else core


@lru_cache(maxsize=16384)
def _surfaces(root: str, affix: str) -> dict[str, tuple[str, ...]]:
    """The letters of §5's forms for (root, affix) -> the rules of the first one so spelt.

    Cached: ``generate`` plus ``strip_marks`` was most of the decoder's time, and the
    first form in :func:`generate`'s order is the one decode records, so the collapse
    must keep that order.

    Bounded (tunatale-ote1): unbounded it grew ~90 MiB over the reader's whole corpus. At
    16,384 entries warming every stored lesson grew the process +30-47 MiB for +13% time,
    against +86-109 MiB unbounded; 32,768 grew +60 MiB. Eviction never changes a dict a
    caller already holds.
    """
    out: dict[str, tuple[str, ...]] = {}
    for cand in _generated(root, affix):
        out.setdefault(strip_marks(cand.surface), cand.rules)
    return out


def spellings(root: str, affix: str) -> frozenset[str]:
    """The letters (:func:`wolff_letters`) of every form §5 builds from *root* and *affix*.

    Every analysis :func:`decode` gives with an affix is one of these for its root:
    asking first spares a caller that wants one root's forms the whole decoder
    (tunatale-h0q3.41).
    """
    return frozenset(_surfaces(root, affix))


def decode(surface: str, roots: frozenset[str]) -> list[Analysis]:
    """Every (root, affix) among *roots* that the rules turn into *surface*.

    A surface that is itself one of *roots* is that root and nothing else: Wolff
    lists strictly by root (§4), so a headword that looks affixed (``gikan``,
    ``ibabaw``) is not a form of a shorter one.

    Memoized: each Cebuano card added decodes every form its verb tables print
    against the whole root list, and the same roots come back card after card. The
    caller gets its own list, so changing it cannot reach the cache.
    """
    return list(_decoded(surface, roots))


@lru_cache(maxsize=65536)
def _decoded(surface: str, roots: frozenset[str]) -> tuple[Analysis, ...]:
    target = strip_marks(surface)
    own = _stripped_roots(roots).get(target)
    if own:
        return tuple(Analysis(r, "", ()) for r in own)
    index = _by_letters(roots)
    found: dict[tuple[str, str], tuple[str, ...]] = {}
    for pre, inf, suf in _shells():
        core = _core(target, pre, inf, strip_marks(suf))
        if core is None:
            continue
        affix = _label(pre, inf, suf)
        for key in _root_keys(core, pre):
            for root, length in index.get(key, ()):
                if abs(length - len(core)) > 2:
                    continue
                rules = _surfaces(root, affix).get(target)
                if rules is not None:
                    found.setdefault((root, affix), rules)
    return tuple(Analysis(root, affix, rules) for (root, affix), rules in sorted(found.items()))


# ── what a root's entry licenses, and ranking against the lexicon ─────────────────────────────

#: decode_classes' Handbook pairs (§7) -> the §6.1 cells each stands for, in Wolff's spelling:
#: every voice with its durative and potential cells.
_CELLS: dict[str, frozenset[str]] = {
    "mo-/mi-": frozenset(("mu-", "mi-", "ni-", "ning-", "ming-")),
    "mag-/nag-": frozenset(("mag-", "maga-", "nag-", "naga-", "ga-", "pag-")),
    "maka-/naka-": frozenset(("maka-", "ka-", "naka-")),
    "magka-/nagka-": frozenset(("magka-", "nagka-")),
    "makig-/nakig-": frozenset(("makig-", "nakig-", "pakig-")),
    "maN-/naN-": frozenset(("maN-", "naN-", "paN-")),
    "-on/gi-": frozenset(("-un", "gi-", "-a", "paga-un", "gina-", "paga-a", "ma-", "na-")),
    "-an/gi-an": frozenset(
        ("-an", "gi-an", "-i", "paga-an", "gina-an", "paga-i", "ma-an", "na-an", "ka-an", "ma-i", "ka-i")
    ),
    "i-/gi-": frozenset(("i-", "iga-", "gi-", "gina-", "-an", "ika-", "gika-")),
    "ma-/na-": frozenset(("ma-", "na-")),
    "ma-an/na-an": frozenset(("ma-an", "na-an", "ka-an", "ma-i", "ka-i")),
    "hi-an": frozenset(("hi-an", "hi-i")),
    "ika-/gika-": frozenset(("ika-", "gika-")),
}


#: Every affix a class formula can license: §6.1's chart, all voices.
CHART_AFFIXES: frozenset[str] = frozenset().union(*_CELLS.values())


def class_affixes(code: str) -> frozenset[str]:
    """The affixes a §7 class formula (``A; a12``) licenses, as this module spells them."""
    from app.plugins.languages.ceb.wolff_dictionary import decode_classes

    return frozenset().union(*(_CELLS[pair] for pair, _ in decode_classes(code)))


_STOP = frozenset((
    "the", "and", "for", "with", "from", "into", "that", "this", "his", "her", "its", "their", "one",
    "not", "but", "are", "was", "were", "has", "had", "have", "get", "got", "about", "than", "then",
    "there", "what", "when", "who", "will", "would", "can",
))  # fmt: skip


def _english_words(text: str) -> frozenset[str]:
    """Content words of *text*, cut to five letters so 'stitches' meets 'stitch'."""
    return frozenset(w[:5] for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 2 and w not in _STOP)


class Lexicon(NamedTuple):
    roots: frozenset[str]
    written: Mapping[str, tuple[str, ...]]  # a written-out form's letters -> the roots printing it
    takes: Mapping[str, frozenset[str]]  # root -> the affixes its entry licenses
    gloss: Mapping[str, frozenset[str]]  # root -> its glosses' content words
    size: Mapping[str, tuple[int, int]]  # root -> (sub-entries, characters of gloss and example)
    root_pos: Mapping[str, frozenset[str]]  # root -> the parts of speech of its root block ('v', 'a', 'n')
    hosts: frozenset[str] = frozenset()  # pronoun/demonstrative hosts of the linker -ng


# The demonstratives that take the linker as the pronouns do (spatial.json lists them
# beside words that do not: dinhi, didto).
_DEMONSTRATIVE_HOSTS = frozenset(
    {"kana", "kini", "kadto", "niadto", "niana", "niani", "niari", "niiri", "niini", "kani", "kari"}
)


# atong, imong and among are Wolff headwords in their own right (atung, ímung, amung),
# and read as those: left as they were, not reviewed (tunatale-tofg.18, G6).
_HEADWORD_WITH_LINKER = frozenset({"ato", "imo", "amo"})


@cache
def default_hosts() -> frozenset[str]:
    """The closed-class words that take the linker -ng: pronouns.json's words and the demonstratives.

    Three letters or more. kang is the personal marker and kong/kung is 'if', so
    the two-letter pronouns (ko, ka, mi, mo, ta) are left to read as they do.
    """
    data = Path(__file__).resolve().parent / "data"
    pronouns = json.loads((data / "pronouns.json").read_text(encoding="utf-8"))["words"]
    spatial = json.loads((data / "spatial.json").read_text(encoding="utf-8"))["words"]
    hosts = frozenset(w for w in pronouns if len(w) >= 3) | (_DEMONSTRATIVE_HOSTS & set(spatial))
    return hosts - _HEADWORD_WITH_LINKER


def lexicon(
    entries: Iterable[Mapping[str, Any]],
    hosts: Iterable[str] = (),
) -> Lexicon:
    """The decoder's view of Wolff's lexicon (``wolff_lexicon.json``'s entries)."""
    from app.plugins.languages.ceb.wolff_dictionary import is_affix_label

    entries = list(entries)
    roots = frozenset(h for e in entries for h in e["heads"])
    head_letters = {strip_marks(h) for h in roots}
    written: dict[str, list[str]] = {}
    takes: dict[str, set[str]] = {}
    gloss: dict[str, set[str]] = {}
    size: dict[str, tuple[int, int]] = {}
    root_pos: dict[str, set[str]] = {}
    same: list[tuple[str, str]] = []  # (head, target) of an entry that is only '= X' or 'see X'
    for e in entries:
        ok: set[str] = set()
        words: set[str] = set()
        chars = 0
        for f in e["forms"]:
            for piece in re.split(r",\s*|/", f["label"]):
                if is_affix_label(piece):
                    ok.update(a for a in [affix_of_label(piece)] if a)
                elif " " not in piece and not piece.startswith("(") and strip_marks(piece) not in head_letters:
                    written.setdefault(strip_marks(piece), []).append(e["heads"][0])
            for sense in f["senses"]:
                ok |= class_affixes(sense["cls"]) if sense["cls"] else set()
                words |= _english_words(sense["gloss"])
                chars += len(sense["gloss"]) + len(" ".join(sense["ex"] or ()))
        root = e["forms"][0]
        if root["xref"] and root["xref"][0] in ("=", "see"):
            same.extend((h, root["xref"][1]) for h in e["heads"])
        for h in e["heads"]:
            root_pos.setdefault(h, set()).update(sense["pos"] for sense in root["senses"] if sense["pos"])
            takes.setdefault(h, set()).update(ok)
            gloss.setdefault(h, set()).update(words)
            subs, total = size.get(h, (0, 0))
            size[h] = (subs + len(e["forms"]), total + chars)
    # A root that is only another's spelling ('lakaw = lakat') takes and means what that one does.
    for head, target in same:
        takes[head] |= takes.get(target, set())
        gloss[head] |= gloss.get(target, set())
        root_pos[head] |= root_pos.get(target, set())
    host_set = frozenset(wolff_letters(h) for h in hosts)
    return Lexicon(
        roots,
        {k: tuple(sorted(set(v))) for k, v in written.items()},
        {k: frozenset(v) for k, v in takes.items()},
        {k: frozenset(v) for k, v in gloss.items()},
        size,
        {k: frozenset(v) for k, v in root_pos.items()},
        host_set,
    )


def licensed(a: Analysis, lex: Lexicon) -> bool:
    """Whether *a*'s root's entry takes its affix: whole (``gi-an``), or piece by piece."""
    takes = lex.takes[a.root]
    return a.affix in takes or all(piece in takes for piece in a.affix.split("+"))


def _nasal_is_prefix(found: list[Analysis]) -> list[Analysis]:
    """The analyses left once a nasal prefix is read as one.

    Wolff's N (§6.2) is only on the page because the root does not spell it. A word that
    reads as ``maN-`` + a root that starts with a vowel is not also ``ma-`` + that root with
    the nasal grown onto it: mangádtu is maN- + ádto (§5.2), not ma- + ngádto. (A root that
    starts with a consonant keeps both: namangku is na- + mangku, or naN- + bangku.) If the
    maN- root's entry does not license maN- (ádto's ``A2; b3c`` does not) the word has no
    reading rather than a wrong one.
    """
    grown = {
        (a.affix.replace("N", ""), nasal + a.root.lstrip("-"))
        for a in found
        if "N" in a.affix and a.root.lstrip("-")[:1] in "aeiou"
        for nasal in ("m", "n", "ng")
    }
    return [a for a in found if (a.affix, a.root.lstrip("-")) not in grown]


def analyse(surface: str, lex: Lexicon, english: str = "") -> list[Analysis]:
    """*surface*'s analyses, best first.

    A headword is itself; a form Wolff writes out (§5.1) is its entry's root, by
    lookup. A closed-class host
    plus the linker -ng reads as the host. *surface* may be in today's spelling
    (:func:`wolff_letters`). Otherwise :func:`decode`, ranked by the meaning (*english*, the
    sentence or gloss the word came with, against each root's glosses), then by
    whether the root's entry takes the affix (its class formula and sub-entry
    labels), then by the size of the entry.
    """
    surface = wolff_letters(surface)
    written = lex.written.get(surface)
    if written:
        return [Analysis(root, "", ("5.1",)) for root in written]
    if surface.endswith("ng") and surface[-3:-2] in _VOWELS and surface[:-2] in lex.hosts:
        # A pronoun or demonstrative + the linker (ilang = ila + -ng): the host's own
        # reading, ahead of a headword (silang is not sílang) and of any decoding. Only
        # its affix-less readings: niani is no headword, and decodes as ni- + áni.
        return [a for a in analyse(surface[:-2], lex, english) if not a.affix]
    words = _english_words(english)

    def rank(a: Analysis) -> tuple[int, bool, bool, int, int]:
        subs, chars = lex.size[a.root]
        return (
            -len(lex.gloss[a.root] & words),
            not licensed(a, lex),
            a.root.startswith("-") or a.root.endswith("-"),
            -subs,
            -chars,
        )

    # The linker is never a root: mong is no mu- + ng, ning no ni- + ng. A two-letter
    # host + -ng gets no reading here; course text takes Wolff's build-up rows
    # (design-short-forms-and-linkers R7, tunatale-12dl).
    found = [a for a in _nasal_is_prefix(decode(surface, lex.roots)) if a.root != "ng"]
    return sorted(found, key=rank)
