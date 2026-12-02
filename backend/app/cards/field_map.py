"""Notetype field-role profiles.

A :class:`NotetypeProfile` maps semantic roles (the L2 word, the English gloss,
the disambiguation key) to a specific Anki notetype's field *names*, so the
importer/sync reader can read the right field by name instead of guessing by
position or HTML heuristics.

Only notetypes that have a profile here bypass ``sqlite_reader``'s heuristics.
The Slovene decks deliberately have **no** profile: that deck mixes several
notetypes (Slovene Vocabulary, Basic phonics, Pronunciation, Q&A) and the
existing positional/heuristic extraction is battle-tested against it — adding a
profile would risk a behavior change for no benefit. New languages whose deck
uses a single, well-named notetype (e.g. Norwegian's 17-field
"6000 Most Frequent Norwegian Words", where the L2 lives in "Norwegian word",
not field 0) declare a profile and skip the heuristics entirely.

A profile lives in one of two places. ``_PROFILES`` below holds the ones whose
notetype name is specific enough to be global. A notetype with a GENERIC name
belongs to the language that owns the deck (``LanguageConfig.notetype_profiles``):
Pimsleur's ``Basic (and reversed card) (genanki)`` is what every genanki export
is called, and a global profile under that name would capture another
language's deck (tunatale-w4m7.8). ``get_profile`` consults the language first.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from app.models.srs_item import Direction
from app.models.syntactic_unit import BackFieldTier


@dataclass(frozen=True)
class BackFieldSpec:
    """Declares one rich back-of-card field a notetype carries.

    ``field_name`` is the Anki field to read; ``label`` is shown to the learner;
    ``tier`` controls where it renders (summary / details / deep — see
    ``app.models.syntactic_unit.BackFieldTier``).
    """

    field_name: str
    label: str
    tier: BackFieldTier = "details"


@dataclass(frozen=True)
class NotetypeProfile:
    """Maps extraction roles to a notetype's field names.

    ``disambig`` is optional — a notetype with no disambiguation field leaves it
    ``None`` (extraction yields an empty disambig key). ``back_fields`` lists the
    secondary fields (IPA, inflections, dictionary entry…) surfaced on the card
    back; empty for notetypes that carry none.

    ``examples`` / ``inflections`` name the same fields ``back_fields`` renders,
    but declare a second *role* for them: raw material for a cloze production
    card when a word cannot be imaged. A notetype that leaves them ``None`` has
    no cloze source of its own and falls through to the (unbuilt) LLM tier.

    ``disambig_upos`` maps this deck's own part-of-speech vocabulary onto UPOS
    tags, so the closed-class test can go through the language registry
    (``is_function_word``) instead of matching deck labels anywhere in the sync
    path. The imported Norwegian deck writes English POS names into ``Word
    class``; another deck will write something else, which is exactly why this
    is per-notetype data rather than logic.

    ``recognition_ord`` is the template ord of the L2 → English card; every
    other ord is production. Anki's stock notetypes and TT's own put
    recognition first (0), but a deck is free not to: Pimsleur's Card 1 is
    English → Tagalog, so its recognition card is ord 1. Read it from the
    template text, never infer it from the field order.
    """

    l2: str  # field name holding the L2 (target-language) word
    translation: str  # field name holding the English gloss
    disambig: str | None = None  # field name holding the disambig key, if any
    article: str | None = None  # field name holding the gender article (en/ei/et), if any
    back_fields: tuple[BackFieldSpec, ...] = field(default_factory=tuple)
    examples: str | None = None  # field name holding glossed example sentences
    inflections: str | None = None  # field name holding the inflection table
    disambig_upos: Mapping[str, str] = field(default_factory=dict)  # this deck's POS label → UPOS
    recognition_ord: int = 0  # template ord of the L2 → English card

    def direction_for_ord(self, ord_: int) -> Direction:
        """The direction this notetype's template *ord_* reviews."""
        return Direction.RECOGNITION if ord_ == self.recognition_ord else Direction.PRODUCTION


_PROFILES: dict[str, NotetypeProfile] = {
    "6000 Most Frequent Norwegian Words": NotetypeProfile(
        l2="Norwegian word",
        translation="English translation",
        # Word class disambiguates homographs that share a surface form — e.g.
        # "løfte" (noun "promise" vs verb "lift"), "vår" ("our" vs "spring"),
        # "om" (3 senses). Without it they collapse to one GUID and one survives.
        # A true same-class duplicate (e.g. "foran" listed twice as preposition)
        # still shares a GUID and correctly merges.
        disambig="Word class",
        # Gender/indefinite article (en/ei/et) — shown as a display-time prefix on
        # noun headwords ("en orden"). Blank for non-nouns in the source deck.
        article="Article",
        # Rich back-of-card fields. Order here = render order. Tiers: "summary"
        # is always visible on the answer; "details" sits in a collapsed
        # disclosure; "deep" (the verbose dictionary entry) gets its own nested
        # disclosure so it stays out of the way until explicitly opened. The
        # audio/frequency-index fields are intentionally omitted — audio is
        # handled by the media pipeline, not the text back.
        back_fields=(
            # The line under the word (tunatale-fau0.1): a second spelling or a same-meaning
            # word. The name must match vocab_notetype.ALSO_FIELD, which pins it.
            BackFieldSpec("Also", "Also", "headword"),
            BackFieldSpec("IPA", "IPA", "summary"),
            BackFieldSpec("General meaning", "Meaning", "summary"),
            BackFieldSpec("Context/nuance", "Nuance", "details"),
            BackFieldSpec("Inflections", "Inflections", "details"),
            BackFieldSpec("Gradbøying", "Comparison", "details"),
            BackFieldSpec("Example sentences", "Examples", "details"),
            BackFieldSpec("Note", "Note", "details"),
            BackFieldSpec("Dictionary entry", "Dictionary entry", "deep"),
        ),
        # Cloze material for words that image badly. `Example sentences` is
        # 98.7% populated and glossed; `Inflections` supplies the surface to
        # blank when the headword appears inflected in its own example (31.8% of
        # the words awaiting promotion). See app.cards.cloze_source.
        examples="Example sentences",
        inflections="Inflections",
        # The deck's own `Word class` vocabulary, mapped onto UPOS so the
        # closed-class routing runs through the language registry. Counts in the
        # deck: noun 1445, verb 615, adjective 537, adverb 183, preposition 72,
        # determinative 62, interjection 35, conjunction 22, pronoun 19.
        disambig_upos={
            "noun": "NOUN",
            "verb": "VERB",
            "adjective": "ADJ",
            "adverb": "ADV",
            "preposition": "ADP",
            "determinative": "DET",
            "interjection": "INTJ",
            "conjunction": "CCONJ",
            "pronoun": "PRON",
        },
    ),
}


#: The profile a notetype with none resolves directions through: recognition
#: is ord 0, as on Anki's stock notetypes and TT's own vocab notetypes.
_DEFAULT_PROFILE = NotetypeProfile(l2="", translation="")


def _all_profiles() -> list[NotetypeProfile]:
    """Every profile: the global ones, then each language's own."""
    from app.languages import all_notetype_profiles

    return [*_PROFILES.values(), *all_notetype_profiles()]


def profiles_carrying(field_name: str) -> dict[str, NotetypeProfile]:
    """Every profile that reads *field_name*, by notetype name: the global ones, then each language's own."""
    from app.languages import notetype_profiles_by_name

    return {
        name: profile
        for name, profile in [*_PROFILES.items(), *notetype_profiles_by_name()]
        if any(spec.field_name == field_name for spec in profile.back_fields)
    }


def get_profile(notetype_name: str, language_code: str | None) -> NotetypeProfile | None:
    """Return the field-role profile for *notetype_name* as read for *language_code*.

    The language's own profiles win (see the module docstring); a global
    profile is found under any language. ``language_code=None`` sees only the
    global ones — for a caller that genuinely has no language, never as a
    shortcut: a Tagalog note read without its language falls back to the
    heuristics and, having no L2 scorer, raises.

    ``None`` means "no profile" — the caller falls back to the positional/HTML
    heuristics in ``sqlite_reader``.
    """
    if language_code is not None:
        from app.languages import get_notetype_profiles

        scoped = get_notetype_profiles(language_code).get(notetype_name)
        if scoped is not None:
            return scoped
    return _PROFILES.get(notetype_name)


def direction_for_ord(notetype_name: str, ord_: int, language_code: str | None) -> Direction:
    """The direction card *ord_* of a *notetype_name* note reviews, read for *language_code*.

    The ONE place TT turns an Anki template ord into a direction. It used to be
    ``ord == 0 → RECOGNITION`` inline at three sites, which swaps every card of
    a notetype whose Card 1 is production (Pimsleur, tunatale-w4m7.8).
    """
    return (get_profile(notetype_name, language_code) or _DEFAULT_PROFILE).direction_for_ord(ord_)


def inflection_labels() -> frozenset[str]:
    """Extras labels under which a profile's inflection table is stored.

    A profile names its inflection table twice: once as a ``back_fields`` spec
    (which decides the *label* the table is stored under in ``collocations.extras``)
    and once as the ``inflections`` role. Intersecting the two yields the labels a
    reader must look under, without a per-deck literal anywhere in core — a second
    deck that calls its table something else is picked up by declaring a profile.

    Deliberately excludes every other table-shaped field. Norwegian's
    ``Gradbøying`` (label ``Comparison``) is also an HTML table, but its
    ``<tbody>`` carries the grammar labels *komparativ* / *superlativ* as cells
    rather than in ``<thead>``, so reading it would feed those words into the
    inflected-form index as if they were surfaces.
    """
    return frozenset(
        spec.label
        for profile in _all_profiles()
        if profile.inflections
        for spec in profile.back_fields
        if spec.field_name == profile.inflections
    )


def upos_for_disambig(label: str) -> str | None:
    """Map a deck's own part-of-speech label onto UPOS, across every profile.

    ``sync_reader`` resolves this per note through that note's own profile,
    because it is holding the note. Callers that are NOT allowed to open the
    collection still hold the same label — TT copies it onto the collocation as
    ``disambig_key`` — but have no notetype to look a profile up by, so this
    searches the profiles instead.

    ⚠️ It exists because ``is_function_word(text, lang)`` **without** ``upos``
    returns False for obvious function words (``enn``, ``mens``, ``fordi``,
    ``hvis``): False there means "no POS supplied", not "open class". A caller
    that reads it as the latter silently classifies every closed-class word as
    open — which is the whole population ``cloze_prestage`` exists to serve.

    Labels are deck vocabulary, not language facets, and the profiles agree on
    them where they overlap; first match wins. ``None`` means the label is
    unknown (or empty), and the caller must not read that as a word class.
    """
    key = (label or "").strip().casefold()
    if not key:
        return None
    for profile in _all_profiles():
        upos = profile.disambig_upos.get(key)
        if upos is not None:
            return upos
    return None
