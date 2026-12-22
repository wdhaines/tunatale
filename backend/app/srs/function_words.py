"""Function-word detection (POS-first, per-language config) + morphology-cloze hints.

Function-word policy is data-driven, one swappable JSON file per language in the
plugin package's ``data/function_words.json`` (``pos`` / ``include`` / ``exclude``
— see the file's ``_comment``). A language with no file simply has no function
words (clozes are capability-driven). Surfaces for ``include`` are seeded by
build_function_word_list.py and hand-curated; the classla UPOS ``pos`` set is the
primary signal when an analyzer is present.
"""

from __future__ import annotations

import html
import json
import re
from functools import cache

from app.cards.pronoun_picture import is_pronoun_word
from app.cards.spatial_picture import is_spatial_word
from app.languages import cloze_parts_line, get_a1_morphology, get_function_words_path
from app.srs.lemmatizer import TokenAnalysis


@cache
def _load_function_word_config(
    language_code: str,
) -> tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str]]:
    """Load ``(pos, include, exclude, clozes_only_verbs)`` for *language_code*.

    Returns four empty sets when no file exists — a language without a curated
    config produces no function-word clozes (capability-driven). ``include`` /
    ``exclude`` / ``clozes_only_verbs`` are casefolded for case-insensitive
    matching; ``pos`` is the raw UPOS tag set (already uppercase).
    """
    path = get_function_words_path(language_code)
    if path is None or not path.exists():
        return frozenset(), frozenset(), frozenset(), frozenset()
    data = json.loads(path.read_text(encoding="utf-8"))
    pos = frozenset(data.get("pos", []))
    include = frozenset(w.casefold() for w in data.get("include", []))
    exclude = frozenset(w.casefold() for w in data.get("exclude", []))
    clozes_only = frozenset(w.casefold() for w in data.get("clozes_only_verbs", []))
    return pos, include, exclude, clozes_only


@cache
def _load_fixed_glosses(language_code: str) -> dict[str, str]:
    """Load the curated ``glosses`` map (casefolded surface → English) for *language_code*.

    Empty when the language has no file or the file has no ``glosses`` key.
    """
    path = get_function_words_path(language_code)
    if path is None or not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {w.casefold(): g for w, g in data.get("glosses", {}).items()}


@cache
def _load_short_forms(language_code: str, key: str) -> tuple[tuple[str, str], ...]:
    """The ``{short: long}`` map under *key* in the language's function_words.json, casefolded."""
    path = get_function_words_path(language_code)
    if path is None or not path.exists():
        return ()
    data = json.loads(path.read_text(encoding="utf-8"))
    return tuple((w.casefold(), long.casefold()) for w, long in data.get(key, {}).items())


def name_marker_short_forms(language_code: str) -> dict[str, str]:
    """Name markers that are also a short form: ``{marker: the long word it shortens}``.

    Cebuano ``ni`` is the personal-name marker ('ni Maria') and short for ``kini``
    'this' ('Pila man ni?') (tunatale-qjjc). Before a capitalised word it is the
    marker; anywhere else, the long word (:class:`app.srs.lemma_table.TableLemmatizer`).
    Empty for a language with no such word.
    """
    return dict(_load_short_forms(language_code, "name_marker_short_forms"))


def capitalised_short_forms(language_code: str) -> dict[str, str]:
    """Words that are a short form only in title case: ``{word: the long word it shortens}``.

    Cebuano ``Nay`` / ``Tay`` (a title or address) are nanay / tatay; lowercase or in a
    headline's capitals they are na + y / ta + y (tunatale-2mzl;
    :class:`app.srs.lemma_table.TableLemmatizer`). Empty for a language with no such word.
    """
    return dict(_load_short_forms(language_code, "capitalised_short_forms"))


class SenseLemmas(dict[str, dict[str, tuple[str, ...]]]):
    """``{word: {lemma: the words that name its sense}}`` for a language's many-in-one spellings.

    The lemma ``""`` holds the senses that have no card.
    """

    def _named(self, word: str, sense: str) -> str | None:
        """The lemma *sense* names, ``""`` included: the one whose word comes first in it. ``None`` when none does."""
        text = sense.casefold()
        found = [
            (m.start(), lemma)
            for lemma, names in self[word.casefold()].items()
            for name in names
            if (m := re.search(rf"\b{re.escape(name)}\b", text))
        ]
        return min(found)[1] if found else None

    def names_sense(self, word: str, sense: str) -> bool:
        """Whether the table knows *sense* as one of *word*'s, with a card or without."""
        return self._named(word, sense) is not None

    def card_lemma(self, word: str, sense: str) -> str | None:
        """The lemma whose card a use of *word* meaning *sense* belongs to; ``None`` when no card holds it."""
        return self._named(word, sense) or None

    def lemmas(self, word: str) -> set[str]:
        """Every lemma *word* can be a use of."""
        return set(self.get(word.casefold(), {})) - {""}


@cache
def sense_lemmas(language_code: str) -> SenseLemmas:
    """Spellings that are several words, told apart by the sense a lesson line gives a use (tunatale-iiwm.19).

    Cebuano ``na`` is 'already' or short for ``kana`` 'that'; ``ka`` is 'you', or a
    linker or "___'s place", which have no card. Read only for a use whose line says
    its sense (``story_line_senses``). Empty for a language with no such word.
    """
    path = get_function_words_path(language_code)
    if path is None or not path.exists():
        return SenseLemmas()
    data = json.loads(path.read_text(encoding="utf-8")).get("sense_lemmas", {})
    return SenseLemmas({w: {lemma: tuple(names) for lemma, names in by.items()} for w, by in data.items()})


def fixed_gloss(token: str, language_code: str) -> str | None:
    """Return the curated gloss for *token*, or ``None`` when it has none.

    For function words whose meaning is a grammatical ROLE, which the
    dialogue-gloss LLM pass guesses wrong: it glossed Cebuano ``og`` (the
    indefinite-object marker) as "and", mistaking it for ``ug``. A curated
    gloss overrides the LLM's in ``build_lesson_from_story``. Case-insensitive.
    """
    return _load_fixed_glosses(language_code).get(token.casefold())


def is_function_word(token: str, language_code: str, *, upos: str | None = None) -> bool:
    """Return True if *token* is a function word in *language_code*.

    POS-first: when an analyzer supplies *upos*, a token whose classla UPOS is in
    the language's closed-class ``pos`` set counts — so the whole biti AUX paradigm
    (sem/si/je/smo/ste/so) is caught without enumerating surfaces. The curated
    ``include`` set adds words POS misses or mistags (the open-class adverbs
    kje/kako/tam; ``ni``, which classla tags VERB) and is the *sole* signal when no
    analyzer is present (LowercaseLemmatizer emits ``upos=""``), exactly reproducing
    the legacy surface-list behavior. ``exclude`` force-removes. Case-insensitive.

    A drawn spatial word (``app.cards.spatial_picture``) or a drawn personal
    pronoun (``app.cards.pronoun_picture``) is never a function word, whatever
    its UPOS: the user decided they are picture cards, not clozes (tunatale-hvj0,
    tunatale-3rxu). Checked first so every router — a Grade Save, the base-card
    add, the mint's fork, the cloze pre-stage — reaches the same answer. The
    pronoun veto is the one a ``PRON`` tag cannot survive: a personal pronoun is
    closed-class by every analyzer, so without it each of these words would be
    drilled as a case marker instead of as a referent.

    Unlike the spatial veto, the pronoun veto is GATED ON THE TAG: it applies
    when *upos* is ``PRON`` or absent, never when an analyzer tagged the token
    as something else. Norwegian ``den``/``de`` are also the articles ("den
    store bilen"), the most frequent function words in the deck; tagged DET they
    keep the cloze route. Untagged, the veto changes nothing that did not already
    hold, because none of the listed words is in an include list.
    """
    if is_spatial_word(token, language_code):
        return False
    if is_pronoun_word(token, language_code) and upos in (None, "", "PRON"):
        return False
    pos, include, exclude, _ = _load_function_word_config(language_code)
    t = token.casefold()
    if t in exclude:
        return False
    if t in include:
        return True
    return upos is not None and upos in pos


def is_function_word_for(
    lemma: str,
    surfaces: set[str],
    language_code: str,
    surface_to_upos: dict[str, str] | None = None,
) -> bool:
    """True if *lemma* is a function word, or any of its inflected *surfaces* is.

    Mirrors the POS-first detection used on both card-creation paths: the
    dictionary lemma may not itself be a function word (classla maps "sem" →
    "biti"), but an inflected surface carries a closed-class UPOS that does.
    ``surface_to_upos`` maps a casefolded surface to its analyzer UPOS (absent
    under LowercaseLemmatizer, so the curated include-list is the sole signal).
    """
    if is_function_word(lemma, language_code):
        return True
    upos_map = surface_to_upos or {}
    # A marker that is also a long word's short form (Cebuano ni, kini's) is that
    # word's surface here, not evidence that the long word is a function word.
    short_of = name_marker_short_forms(language_code)
    senses = sense_lemmas(language_code)
    return any(
        is_function_word(s, language_code, upos=upos_map.get(s.casefold()))
        for s in surfaces
        if short_of.get(s.casefold()) != lemma.casefold()
        # Nor is na a sign that kana is one: here it is kana's own short form.
        and lemma.casefold() not in senses.lemmas(s) - {s.casefold()}
    )


def is_clozes_only_verb(lemma: str, language_code: str) -> bool:
    """True if *lemma* is registered as a clozes-only verb for *language_code*.

    Clozes-only verbs (e.g. ``biti`` in Slovene) are suppletive/auxiliary verbs
    that produce *only* per-person conjugation clozes — no base card of any kind,
    and their conjugations are ungated (no base to gate on). The registry is in
    the language's JSON config under the ``clozes_only_verbs`` key. Casefolded.
    """
    _, _, _, clozes_only = _load_function_word_config(language_code)
    return lemma.casefold() in clozes_only


_CLOZE_RE = re.compile(r"\{\{c1::")
# Matches a full cloze deletion, capturing the answer text and discarding an
# optional ``::hint`` suffix: ``{{c1::sem::biti, 1sg}}`` → ``sem``.
_UNCLOZE_RE = re.compile(r"\{\{c\d+::(.*?)(?:::[^}]*)?\}\}")


def uncloze_text(text: str) -> str:
    """Strip cloze markup, leaving the answer text in place.

    Inverse of :func:`make_cloze_text` / :func:`make_morphology_cloze_text` for
    matching purposes. ``Grem v Ljubljan{{c1::o}}.`` → ``Grem v Ljubljano.``;
    ``{{c1::sem::biti, 1sg}}`` → ``sem``. A string with no cloze passes through.
    """
    if not text:
        return ""
    return _UNCLOZE_RE.sub(r"\1", text)


def cloze_answers(text: str) -> list[str]:
    """The answer of each cloze deletion in *text*, in order: what the card asks the learner to say.

    ``Kay {{c1::nagdalî}} man ko.`` → ``["nagdalî"]``; a whole-line blank gives the line.
    """
    return _UNCLOZE_RE.findall(text or "")


_NON_WORD_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_sentence_key(text: str) -> str:
    """Punctuation/case-insensitive key for matching a sentence to its translation.

    Un-clozes, lowercases, drops punctuation, and collapses whitespace so a
    cloze's stored (often punctuation-stripped) ``source_sentence`` matches the
    lesson's original L2 sentence key. ``Zdravo kje {{c1::ste}}`` and
    ``Zdravo, kje ste?`` both normalize to ``zdravo kje ste``. Accented word
    characters (ž, č, š, …) are preserved.
    """
    s = uncloze_text(text).casefold()
    s = _NON_WORD_RE.sub(" ", s)
    return _WHITESPACE_RE.sub(" ", s).strip()


def make_cloze_text(surface: str, source_sentence: str) -> str:
    """Wrap every occurrence of ``surface`` in ``source_sentence`` with {{c1::surface}}.

    Word boundaries respected (regex ``\\b``). Case-insensitive,
    case-preserving (e.g. ``\\bkJe\\b`` matches ``Kje`` → ``{{c1::Kje}}``).
    Idempotent: already-clozed text (``{{c1::...}}``) passes through unchanged.

    Returns empty string when ``source_sentence`` is empty (caller must skip).
    """
    if not source_sentence:
        return ""
    if not surface:
        return source_sentence
    if _CLOZE_RE.search(source_sentence):
        return source_sentence
    pattern = re.compile(rf"\b{re.escape(surface)}\b", re.IGNORECASE)

    def _replacer(m: re.Match) -> str:
        return f"{{{{c1::{m.group(0)}}}}}"

    return pattern.sub(_replacer, source_sentence)


# ── Morphology-cloze hint helpers ────────────────────────────────────────


def _ending_blank_split(matched: str, lemma: str) -> tuple[str, str] | None:
    """Split *matched* into (visible_stem, blanked_tail) for a Fluent-Forever cloze.

    Computes the longest common prefix (LCP) of ``matched.casefold()`` and
    ``lemma.casefold()``. If the LCP is at least 2 characters and shorter
    than the full matched word, returns ``(matched[:n], matched[n:])`` so the
    stem stays visible. Returns ``None`` for suppletive forms (LCP < 2) or
    when *matched* is a prefix of *lemma* (no blankable tail).
    """
    cf_matched = matched.casefold()
    cf_lemma = lemma.casefold()
    n = 0
    for a, b in zip(cf_matched, cf_lemma, strict=False):
        if a == b:
            n += 1
        else:
            break
    if 2 <= n < len(matched):
        return (matched[:n], matched[n:])
    return None


def _format_morphology_feature(feature: str) -> str:
    """Turn a feature key into a concise hint label.

    Examples:
      ``verb:1sg``      -> ``1sg``
      ``noun:loc:sg``   -> ``loc sg``
      ``noun:nom:f:pl`` -> ``nom f pl``
      ``adj:nom:m:sg``  -> ``nom m sg``

    The POS prefix is dropped — the hint is shown alongside the lemma, which
    already implies the part of speech. Returns ``""`` for empty/malformed.
    """
    if not feature or ":" not in feature:
        return ""
    return " ".join(p for p in feature.split(":")[1:] if p)


def _default_format_morphology_hint(lemma: str, feature: str) -> str:
    """Return a human-readable grammar hint like ``"biti, 1st person singular"``.

    This is the default (Slovene-shaped) rendering, also registered as the
    Slovene plugin's ``format_hint``. Languages that register their own
    ``A1Morphology`` bundle render their own vocabulary.

    Examples:
      ``("biti", "verb:1sg")``        -> ``"biti, 1st person singular"``
      ``("ljubljana", "noun:loc:sg")`` -> ``"ljubljana, locative singular"``
      ``("lep", "adj:nom:f:sg")``      -> ``"lep, nominative feminine singular"``
    """
    if not feature:
        return lemma or ""

    person_map = {"1": "1st", "2": "2nd", "3": "3rd"}
    number_map = {"sg": "singular", "pl": "plural", "du": "dual"}
    case_map = {"nom": "nominative", "acc": "accusative", "loc": "locative"}
    gender_map = {"m": "masculine", "f": "feminine", "n": "neuter"}

    parts = feature.split(":")
    pos = parts[0]

    if pos == "verb" and len(parts) >= 2:
        fc = parts[1]
        person_code = fc[0] if fc else ""
        number_code = fc[1:] if len(fc) > 1 else ""
        person_str = person_map.get(person_code, person_code)
        number_str = number_map.get(number_code, number_code)
        return f"{lemma}, {person_str} person {number_str}".strip()

    if pos == "noun" and len(parts) >= 3:
        c = parts[1]
        n = parts[2]
        case_str = case_map.get(c, c)
        number_str = number_map.get(n, n)
        return f"{lemma}, {case_str} {number_str}"

    if pos == "adj" and len(parts) >= 4:
        c = parts[1]
        g = parts[2]
        n = parts[3]
        case_str = case_map.get(c, c)
        gender_str = gender_map.get(g, g)
        number_str = number_map.get(n, n)
        return f"{lemma}, {case_str} {gender_str} {number_str}"

    label = _format_morphology_feature(feature)
    if label:
        return f"{lemma}, {label}"
    return lemma or ""


def make_morphology_cloze_text(
    surface: str,
    lemma: str,
    source_sentence: str,
) -> str:
    """Wrap ``surface`` with a plain cloze: ``{{c1::sem}}``.

    The grammatical hint is NOT embedded in the cloze markup — caller
    should store it separately (e.g. via ``_format_morphology_hint``)
    for display on the answer side.

    Idempotent: already-clozed text passes through unchanged.
    Returns empty string when ``source_sentence`` is empty.
    """
    if not source_sentence:
        return ""
    if not surface:
        return source_sentence
    if _CLOZE_RE.search(source_sentence):
        return source_sentence
    pattern = re.compile(rf"\b{re.escape(surface)}\b", re.IGNORECASE)

    def _replacer(m: re.Match) -> str:
        matched = m.group(0)
        split = _ending_blank_split(matched, lemma)
        if split is None:
            return f"{{{{c1::{matched}}}}}"
        visible, tail = split
        return f"{visible}{{{{c1::{tail}}}}}"

    return pattern.sub(_replacer, source_sentence)


# ── UD feats → TT feature mapping ──────────────────────────────────────────


_CASE_MAP: dict[str, str] = {
    "Nom": "nom",
    "Acc": "acc",
    "Gen": "gen",
    "Dat": "dat",
    "Loc": "loc",
    "Ins": "ins",
}

_NUMBER_MAP: dict[str, str] = {
    "Sing": "sg",
    "Plur": "pl",
    "Dual": "du",
}

_GENDER_MAP: dict[str, str] = {
    "Masc": "m",
    "Fem": "f",
    "Neut": "n",
}


# ── A1 morphology feature detection (moved from app/api/srs.py, Phase 4b) ──

# The default (unregistered-language) vocabulary, mirroring the A1 scope of the
# original hardcoded implementation: all verbs, nouns in nom/acc/loc, adjectives
# in nom. The Slovene plugin re-registers the exact same strings via
# ``app.plugins.languages.sl.a1_morphology``, so Slovene output is unchanged.
_DEFAULT_A1_PREFIXES: tuple[str, ...] = (
    "verb:",
    "noun:nom:",
    "noun:acc:",
    "noun:loc:",
    "adj:nom:",
)


def _default_ud_feats_to_tt_feature(analysis: TokenAnalysis) -> str | None:
    """Map Universal Dependencies POS + morphological features to a TT feature string.

    This is the default (Slovene-shaped) mapping, also registered as the Slovene
    plugin's ``to_feature``. Languages that register their own ``A1Morphology``
    bundle map through their own logic.

    Returns ``None`` when the combination is not A1-mappable (e.g., genitive nouns,
    non-nominative adjectives).

    TT feature format (matches ``_DEFAULT_A1_PREFIXES``):
      * ``verb:1sg``  — verb with Person=1, Number=Sing
      * ``noun:loc:sg`` — noun with Case=Loc, Number=Sing
      * ``adj:nom:m:sg`` — adjective with Case=Nom, Gender=Masc, Number=Sing
    """
    n = _NUMBER_MAP.get(analysis.number, "")
    if analysis.upos in ("VERB", "AUX"):
        p = analysis.person
        if p and n:
            return f"verb:{p}{n}"
        return None

    if analysis.upos == "NOUN":
        c = _CASE_MAP.get(analysis.case, "")
        if c in ("nom", "acc", "loc") and n:
            return f"noun:{c}:{n}"
        return None

    if analysis.upos == "ADJ":
        c = _CASE_MAP.get(analysis.case, "")
        g = _GENDER_MAP.get(analysis.gender, "")
        if c == "nom" and g and n:
            return f"adj:{c}:{g}:{n}"
        return None

    return None


# ── Per-language dispatch ──────────────────────────────────────────────────


def ud_feats_to_tt_feature(analysis: TokenAnalysis, language_code: str) -> str | None:
    """Map a UD analysis to a TT feature string for *language_code*.

    Routes through the language's registered ``A1Morphology.to_feature``. A
    language that registers no bundle (Tagalog, and any new language until it
    ships one) gets ``None``: no morphology, rather than Slovene-shaped case
    features that mean nothing in that language (tunatale-w4m7.2).
    """
    bundle = get_a1_morphology(language_code)
    if bundle is not None:
        return bundle.to_feature(analysis)
    return None


def is_a1_morphology_feature(feature: str, language_code: str) -> bool:
    """Return whether *feature* is an A1 morphology feature for *language_code*.

    Consults the language's ``a1_prefixes`` whitelist; ``False`` when the
    language registers no bundle (no A1 morphology at all). A feature from one
    language's vocabulary never validates under another's (the whitelists are
    per-language, not a merged union).
    """
    bundle = get_a1_morphology(language_code)
    if bundle is not None:
        return any(feature.startswith(p) for p in bundle.a1_prefixes)
    return False


def format_morphology_hint(lemma: str, feature: str, language_code: str) -> str:
    """Return a human-readable grammar hint for *language_code*.

    Routes through the language's ``A1Morphology.format_hint``; falls back to the
    default rendering when the language registers no bundle. Unlike the two
    dispatchers above this fallback is kept: a bundle-less language never
    produces a feature to render, and migrations.py renders historic rows whose
    language_code may be blank.
    """
    bundle = get_a1_morphology(language_code)
    if bundle is not None:
        return bundle.format_hint(lemma, feature)
    return _default_format_morphology_hint(lemma, feature)


def inflection_cloze_grammar(surface: str, lemma: str, feature: str, language_code: str, english: str = "") -> str:
    """An inflection cloze's grey hint: *surface* glossed by its parts, the root picked by
    *lemma*, where the language's dictionary reads it; else the morphology hint.

    The owner's choice (tunatale-h0q3.35, 2026-10-28): the parts line REPLACES the hint,
    on TT's Review back and the Anki note's Back Extra alike, which both draw this field
    as HTML (hence the escape).
    """
    line = cloze_parts_line(language_code, surface, lemma, english)
    if line:
        return html.escape(line, quote=False)
    return format_morphology_hint(lemma, feature, language_code)
