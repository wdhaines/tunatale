"""Language configuration registry.

A ``LanguageConfig`` wraps a ``Language`` domain model plus phase-specific
wiring (preprocessor factory, deck name, notetype profile). The registry is
populated by language plugin packages under ``app.plugins.languages`` — each
plugin imports its concrete wiring and calls :func:`register` at import time.

English (``en``) is registered directly in :func:`discover` (no plugin package).
"""

from __future__ import annotations

import enum
import importlib
import pkgutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol, runtime_checkable

import app.plugins.languages as _plugins_pkg
from app.audio.preprocessing.base import TextPreprocessor
from app.models.language import Language

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from app.audio.alignment import CharAligner
    from app.cards.field_map import NotetypeProfile
    from app.cards.vocab_notetype import VocabNotetype
    from app.config import Settings
    from app.models.breakdown import BreakdownChunk
    from app.srs.a1_morphology import A1Morphology


@dataclass(frozen=True)
class AlignmentConfig:
    """Everything core needs to cut syllables out of a whole-word render.

    The model id is a language literal, and the model itself is an optional
    dependency, so both stay behind the plugin: core receives an id plus a
    factory it calls at most once per process, never an import.

    ``vowels`` is the language's vowel inventory, used to find where a syllable's
    vowel begins (the only trustworthy ceiling a peaky CTC alignment offers).
    ``syllabify_fn`` must be the SAME function whose output ``BreakdownChunk.span``
    indexes — it returns ``None`` for a word whose pieces do not rejoin its
    surface form, which means "do not slice this".
    """

    model_id: str
    # ISO 639-3 of the language the model was trained on: the learner's own, or
    # a measured nearest relative (``tests/test_speech_model_languages.py``).
    model_language: str
    vowels: frozenset[str]
    aligner_factory: Callable[[str], CharAligner]
    syllabify_fn: Callable[[str], list[str] | None]


@dataclass(frozen=True)
class TakeCheckConfig:
    """How to tell whether a TTS take said the consonant it was asked for (tunatale-ve4p.29).

    A Gemini voice sometimes says a ``t`` as ``p`` ("Kaon na ta!" came out
    "...pa"). A character CTC model scores the take as the text it was asked to
    say against the same text with each ``t`` swapped for a rival, and a take
    that loses is drawn again (``app.audio.take_check``).

    The model is a language literal and an optional dependency, so it stays
    behind the plugin as ALIGNMENT does: an id plus a factory core calls at most
    once per process. ``swaps`` maps a character to the rivals tested in its
    place. ``normalize`` spells a text in the model's characters (word breaks as
    the model writes them), or returns ``None`` for a text it cannot spell.
    """

    model_id: str
    # ISO 639-3 the model hears (for a multilingual model, the adapter it loads):
    # the learner's own language, or a measured nearest relative, never an
    # unrelated one (owner 2026-12-04; ``tests/test_speech_model_languages.py``).
    model_language: str
    model_factory: Callable[[str], object]
    swaps: Mapping[str, str]
    normalize: Callable[[str], str | None]
    # Which texts must show a glottal closure (``take_check.glottal_closure_ms``),
    # or ``None`` for a language that screens none. Needs no model.
    closure_screen: Callable[[str], bool] | None = None
    # A second model, one that knows the language's family, for a take of one
    # word said on its own: which syllable it stresses and whether it sounds
    # like a near-miss spelling (``TakeChecker.listen``). An id plus a factory,
    # loaded on the first such take; ``None`` asks neither question.
    listener_id: str | None = None
    listener_factory: Callable[[str], object] | None = None
    # The language the listener hears, as ``model_language``.
    listener_language: str | None = None
    # The voices (TTS voice names) whose stress the listener was measured on. On any
    # other the stress is not asked, only the sound: a check measured on one voice
    # told right from wrong no better than chance on two others (review of #510, F3).
    stress_voices: frozenset[str] = frozenset()
    # How ``normalize`` writes a break between words. Set, it also asks whether
    # a take said one word twice (``TakeChecker.doubled``, tunatale-gma0), on the
    # same model pass as the consonant check; ``None`` asks no such question.
    word_break: str | None = None
    # Words whose s a voice may say as sh, a sound the language does not have
    # (Cebuano: siya heard "shiya"/"sha", tunatale-h0q3.100). The consonant
    # model places each one in a take and its s's hiss is measured
    # (``TakeChecker.hushed``); it needs ``word_break``. Empty asks nothing.
    hush_words: frozenset[str] = frozenset()
    # Asked on the consonant model's pass, of gemini-3.8 takes only (tunatale-tegj.5,
    # design § 2.3): how many letters the take's greedy transcript has beyond the
    # text's (> 0 is an added word; a whole line is spared one letter, tegj.34), and
    # the text's log-likelihood minus its best rival with a contraction said in full
    # (< 0 is said in full; ``None`` when the text holds no known contraction). Each
    # is (log_probs, vocab, blank, text).
    added_letters_fn: Callable[[Any, Mapping[str, int], int, str], int] | None = None
    contraction_fn: Callable[[Any, Mapping[str, int], int, str], float | None] | None = None
    # Asked of a whole 3.8 line only (tunatale-tegj.25): whether a line that opens
    # with a doubled vowel word (Cebuano: the interjection Aa) said both vowels
    # (``True``), or ran them into one (``False``); ``None`` when the line opens
    # with no such word. Same arguments as the two above.
    doubled_vowel_fn: Callable[[Any, Mapping[str, int], int, str], bool | None] | None = None
    # Asked of every 3.8 take (tunatale-tegj.17): whether it said a listed word as a
    # DIFFERENT word, which changes the meaning (Cebuano: kiri "this, near me" said
    # kini "this, near us both"). ``(margin, the word, the word heard)``, the margin
    # below zero when the other word was said; ``None`` when the text holds no listed
    # word. Same arguments as the three above.
    other_word_fn: Callable[[Any, Mapping[str, int], int, str], tuple[float, str, str] | None] | None = None


class LexiconOutcome(enum.StrEnum):
    """Why a pronunciation-lexicon lookup ended the way it did.

    A bare ``None`` is what made an encoding bug look like a coverage gap:
    "this word is not in the lexicon" and "I could not pick a reading" are
    different situations demanding different responses, so they get distinct
    outcomes instead of one falsy value.
    """

    RESOLVED = "RESOLVED"
    AMBIGUOUS_NO_POS = "AMBIGUOUS_NO_POS"
    AMBIGUOUS_POS_DIDNT_HELP = "AMBIGUOUS_POS_DIDNT_HELP"
    ABSENT = "ABSENT"


@dataclass(frozen=True)
class BuiltData:
    """A data file a plugin needs at runtime that is BUILT, not committed.

    ``extract`` is the committed source (a gzipped TSV); ``db`` is the gitignored
    build beside it; ``build(extract, db)`` produces it. Core builds every
    registered one through ``python -m app.build_data`` (the Dockerfile and
    ``switch.sh`` both run it) and can verify them with ``--check``.

    It exists because the NST lexicon had no such registration: its builder
    lived in ``scripts/``, nothing that ships ran it, and the lexicon's absence
    degraded compound splitting silently (tunatale-ip8q).
    """

    extract: Path
    db: Path
    build: Callable[[Path, Path], None]

    @property
    def path(self) -> Path:
        return self.db


@dataclass(frozen=True)
class BuiltPayload:
    """A built file that depends on more than one extract, so its plugin keys it (tunatale-ote1).

    ``build(path)`` writes the file with its own stamp inside, and ``is_current(path)`` says
    whether the file there is the one this code and data would build. Built and checked by
    ``app.build_data`` with the :class:`BuiltData` ones.
    """

    path: Path
    is_current: Callable[[Path], bool]
    build: Callable[[Path], None]


@dataclass(frozen=True)
class LexiconResolution:
    """The typed result of a pronunciation-lexicon lookup.

    Payload fields are populated per outcome: ``RESOLVED`` carries
    ``transcription`` / ``syllables`` / ``pos``; the ``AMBIGUOUS_*`` outcomes
    carry ``n_entries`` / ``n_readings`` so a caller can tell a two-way homograph
    from a five-entry proper-noun pile-up without re-querying. Everything else
    stays at its default.
    """

    outcome: LexiconOutcome
    word: str
    transcription: str = ""
    syllables: tuple[str, ...] = ()
    pos: str = ""
    n_entries: int = 0
    n_readings: int = 0


@runtime_checkable
class PronunciationLexicon(Protocol):
    """A pronunciation source that resolves a surface form to ONE reading.

    ``upos`` (a Universal POS tag, or ``None`` when unknown) may narrow a
    homograph; a resolver must never guess between readings it cannot separate.
    """

    def resolve(self, word: str, upos: str | None = None) -> LexiconResolution: ...


@runtime_checkable
class PhonemePlanner(Protocol):
    """Maps a sub-word chunk to IPA via the pronunciation lexicon.

    ``None`` (returned from :meth:`plan_chunk`) means "synthesize the chunk's
    text plainly" and is the only failure signal — the caller passes
    ``phonemes=None`` to TTS.
    """

    def plan_chunk(
        self,
        source_word: str,
        span: tuple[int, int],
        upos: str | None = None,
        chunk_text: str | None = None,
    ) -> str | None: ...


@dataclass
class PlannerExample:
    """One worked planner day, with its ``collocations`` in *language_code*.

    The planner system prompt shows exactly one of these. It is deliberately in a
    language **different from the curriculum's target**: the example teaches the
    *shape* of correct output, and an example in the target language gets copied
    into the model's reply (the planner-language-contamination class). The
    non-target property used to be implicit in a hardcoded Norwegian literal,
    which no test asserted and which was simply wrong when the target was
    Norwegian.

    Every field except ``collocations`` is English, matching the JSON contract the
    prompt states just above the example.
    """

    language_code: str
    day: int
    title: str
    focus: str
    collocations: tuple[str, ...]
    learning_objective: str
    story_guidance: str


@dataclass(frozen=True)
class ShortFormPair:
    """A short word and its long partner (tunatale-0rlg).

    ``shares_card``: the two are interchangeable and one card holds both. Otherwise
    the short form has its own grammar and its own card, and the keys say which
    sense of each word the pair is (``mo`` keyed ``genitive`` shortens ``nimo``).
    """

    short: str
    long: str
    shares_card: bool
    short_key: str = ""
    long_key: str = ""


class CourseStep(NamedTuple):
    """One lesson of a course: the CEFR level it is taught at, and its name on screen."""

    level: str
    label: str


@dataclass
class LanguageConfig:
    """Per-language wiring.

    Fields are added in the phase that first needs them:

    * Phase 0: ``language``, ``preprocessor_factory``
    * Phase 1: ``deck_id`` (was ``deck_name`` until 2026-11-05)
    * Phase 3: ``vocab_notetype`` — the TT-managed notetype new cards are minted
      into (recognition + production). ``None`` for languages TT doesn't mint
      into (``en``).

    ``lemmatizer_type`` names the morphological engine the language's transcripts
    are analyzed with (``classla`` for Slovene, ``stanza`` for Norwegian,
    ``lowercase`` otherwise). It is a **property of the language**, not of the
    process: multi-language mode (``settings.database_urls``) runs both languages
    in one process, so a global ``settings.lemmatizer_type`` singleton would give
    every request the same engine (a Norwegian transcript analyzed by the Slovene
    model). ``settings.lemmatizer_type == "lowercase"`` is a global off-switch;
    see ``app.srs.lemmatizer.get_lemmatizer``.

    ``en`` (English) is the gloss/translation language — it has a ``Language``
    entry but **no** preprocessor and **no** TT-managed Anki deck of its own
    (both fields are ``None``). ``get_preprocessor("en")`` / ``get_deck_id("en")``
    raise ``ValueError``.
    """

    language: Language
    preprocessor_factory: type[TextPreprocessor] | None = None
    #: The Anki deck TT reads, with all its subdecks, by deck ID. Anki keeps a
    #: deck's id through a rename and AnkiWeb carries it to every synced copy,
    #: so the user can rename or renumber decks freely (they did on 2026-11-05).
    #: The current name is looked up once the collection is open
    #: (``sqlite_reader.resolve_deck_name``); a missing id stops the sync.
    deck_id: int | None = None
    #: The deck TT-MINTED notes go into, by id, when it differs from ``deck_id``.
    #: ``None`` (the default) mints into the read deck. It must already exist
    #: in Anki, and the sync fails loudly if it does not (tunatale-w4m7.8).
    mint_deck_id: int | None = None
    #: Field-role profiles for notetypes whose names are too generic to be
    #: global, keyed by notetype name. Consulted before the global ones in
    #: ``app.cards.field_map``; see ``get_profile`` (tunatale-w4m7.8).
    notetype_profiles: Mapping[str, NotetypeProfile] = field(default_factory=dict)
    vocab_notetype: VocabNotetype | None = None
    #: Scores how strongly a text looks like THIS language rather than English,
    #: for picking the L2 field out of an Anki note that carries no markup.
    #: Built with ``app.cards.l2_scoring.make_l2_scorer``. See get_l2_scorer.
    l2_scorer: Callable[[str], float] | None = None
    lemmatizer_type: str = "lowercase"
    # Onset-maximization syllabifier function for this language.
    # ``None`` for languages with no syllabifier wiring (``en``); callers
    # fall back to the generic core default.
    syllabifier_fn: Callable[[str], list[str]] | None = None
    # Morphology-drill profile injected into the story prompt (``"slavic"`` = the
    # case/dual tagging block); ``None`` omits the block.
    morphology_profile: str | None = None
    # Where a word is cut when an Enunciated line is said one word at a time:
    # the word back, with ``", "`` at each cut (Norwegian ``fly, plassen``,
    # Tagalog ``Nakaka, lungkot``). The comma is notation, read at render time
    # by ``app.audio.enunciation.plan_line`` and turned into a short pause; it
    # is never spoken. ``None`` when the language says every word whole.
    slow_word_fn: Callable[[str], str] | None = None
    # Story-text normalizer applied ONCE to the target-language fields of a
    # generated story, before any downstream processing (tunatale-w4m7.11:
    # Tagalog's affix-hyphen cleanup — ``mag‑kape`` → ``magkape``). ``None``
    # when the language has no such normalizer — every language but Tagalog.
    story_text_normalizer: Callable[[str], str] | None = None
    # Predicate: does this L2 surface carry a definite-article suffix? Used to stop
    # a generated card's gloss contradicting its headword (`morder` glossed "the
    # murderer"). ``None`` for languages that do not mark definiteness by suffix —
    # the gloss aligner is then a no-op, never a guess.
    definite_form_fn: Callable[[str], bool] | None = None
    # Predicate: is the lemmatizer's lemma a plausible headword for the surface it
    # was produced from? Used to stop a truncated lemma fragment (`trøtt` → `trø`)
    # from becoming a card front that teaches a non-word. ``None`` means "cannot
    # tell" — callers keep the lemma as-is, never a guess.
    lemma_plausible_fn: Callable[[str, str], bool] | None = None
    # Repair of a lemma the lemma table got wrong: ``(surface, upos, lemma, readings)``
    # -> the lemma to use, *readings* being the table's lookup for another surface.
    # Norwegian repairs an imperative clipped to a non-word (tunatale-8h3z).
    lemma_repair_fn: Callable[[str, str, str, Callable[[str], list]], str] | None = None
    # Names the repair in the table lemmatizer's cache version: bump it when the rule changes.
    lemma_repair_rev: str = ""
    # Fixed two-word expressions whose SECOND word must not be carded standalone
    # ("i går" = yesterday, not the verb `gå`). Empty for languages with no list.
    multiword_traps_fn: Callable[[], frozenset[tuple[str, str]]] | None = None
    # Character that separates alternate accepted spellings of ONE word on a card
    # front (Norwegian's ``mot, imot`` — both spellings of "against/towards").
    # ``None`` (the default) means the language has no such convention, so a card
    # front is always a single surface form. See ``card_surface_variants``.
    variant_separator: str | None = None
    # The key two spellings share when the language's spelling converter, not the
    # writer, decides between them (Cebuano's e/i and o/u: ``igsoon`` and ``igsuon``
    # are one word, the owner 2026-12-04). Such a spelling is never named on a card's
    # Also line; a real letter apart (``hospital``/``ospital``) still is. ``None``
    # (the default): no converter, so every listed spelling is a variant worth naming.
    spelling_key_fn: Callable[[str], str] | None = None
    # Function returning the language's listed spellings of one word, each mapped
    # to its main spelling (Cebuano ``di`` -> ``dili``, ``puwede`` -> ``pwede``).
    # When registered, a separator-delimited front is a variant list ONLY if all
    # its parts are spellings of one word: 'Oo, salamat' is a phrase, not two
    # spellings. ``None`` (the default) keeps the bare rule, every part a single
    # token, which Norwegian relies on (its deck's pairs are not listed anywhere).
    variant_pairs_fn: Callable[[], Mapping[str, str]] | None = None
    # Function returning the language's listed spellings, each mapped to its main
    # spelling, for MATCHING a lesson word to a card (tunatale-fau0.2): a lesson's
    # ``frem`` finds the ``fram`` card, Cebuano's ``hospital`` finds ``ospital``.
    # Kept apart from ``variant_pairs_fn`` because that one also decides which
    # comma fronts are one word, and Norwegian's ``hvis, viss`` must stay one word
    # though ``viss`` ("certain") is another card. ``None``: no listed spellings.
    spelling_pairs_fn: Callable[[], Mapping[str, str]] | None = None
    # Function returning the language's same-meaning words, each mapped to its
    # listed partners (tunatale-fau0.2): two dictionary entries with one meaning,
    # so one picture-only production front would have two right answers. The mint
    # suspends a new word's production card when a partner already has a live one.
    # ``None`` (the default): the language lists none.
    same_meaning_fn: Callable[[], Mapping[str, tuple[str, ...]]] | None = None
    # Function giving a minted vocab card's dictionary fields from its word and
    # English, keyed by Anki note field name (``vocab_notetype.DICTIONARY_FIELDS``:
    # Cebuano fills them from Wolff's dictionary, tunatale-h0q3.2). An empty
    # mapping means the dictionary does not settle the word, and the card is
    # minted without them. ``None`` (the default): the language has no dictionary.
    dictionary_fields_fn: Callable[[str, str, str], Mapping[str, str]] | None = None
    # A word's short/long pairs (tunatale-0rlg): which comma headwords are one word
    # (``shares_card``), and which second senses a Short form line tells apart.
    short_form_pairs_fn: Callable[[], tuple[ShortFormPair, ...]] | None = None
    # A contraction and the words it can be said in full as (``way`` -> ``walay``,
    # ``bay`` -> ``ba ang``): the take check's rivals, and the key-phrase repeat
    # check's short/long pairs (tunatale-14b9). ``None``: the language lists none.
    contraction_rivals_fn: Callable[[], Mapping[str, tuple[str, ...]]] | None = None
    # Function giving a word's short dictionary gloss, "" when the dictionary does
    # not settle it: a new card's English when the model cannot gloss it
    # (tunatale-iiwm.5). ``None`` (the default): the language has no dictionary.
    dictionary_gloss_fn: Callable[[str], str] | None = None
    # Function giving a word glossed by its parts ("mo- will + ádto there · go"), from
    # the word and the English it came with, or None when the dictionary does not read
    # it as one verb (tunatale-h0q3.26). ``None`` (the default): the language has none.
    parts_fn: Callable[[str, str], str | None] | None = None
    # The same line for an inflection cloze, from the word, its lemma and its English: the
    # lemma picks the root (tunatale-h0q3.35). ``None`` (the default): the language has none.
    cloze_parts_fn: Callable[[str, str, str], str | None] | None = None
    # Function giving a joined word's parts from its host lemma and the markers joined to it
    # ("unsa + -y", "ko + -g (og)"), or None: how a marker's written tail reads is the
    # language's own (tunatale-u8nz.37, moved out of core by tunatale-xz8x). ``None``
    # (the default): the language joins no markers, and a marker reads as no line.
    joined_parts_fn: Callable[[str, tuple[str, ...]], str | None] | None = None
    # Function giving the stressed syllable (0-based) of a card's word from the word and
    # its English, or None: for a word whose reading marks no stress because the
    # dictionary lists it under two, the card's sense picks one (tunatale-p5ua).
    # ``None`` (the default): the language has no dictionary to ask.
    card_word_stress_fn: Callable[[str, str], int | None] | None = None
    # Whether a card's word ends in a glottal stop in the sense its English names, from
    # the word and its English: bátà 'child', báta 'to endure' (review of #510, F2).
    # ``None`` (the default): the language has no dictionary to ask.
    card_word_final_stop_fn: Callable[[str, str], bool] | None = None
    # A word's place in the verb chart, from the word and its English: (chart row, the
    # affixes to mark, where it stands in words), or None (tunatale-h0q3.47). And a
    # card's back with a chart link on each row of its verb forms, written as TT serves
    # the card, never into the note. ``None`` (the default): the language has no chart.
    chart_link_fn: Callable[[str, str], tuple[str, tuple[str, ...], str] | None] | None = None
    chart_card_html_fn: Callable[[str], str] | None = None
    # A word's prefix when it comes off cleanly, leaving the root as the rest of
    # the word (Cebuano mag + lisod), or None. A key phrase's long word is then
    # built root first (``app.generation.buildup_rules``). ``None`` for a
    # language with no affix decoder: its long words are built in pairs.
    prefix_fn: Callable[[str], str | None] | None = None
    # Loads what this language's lookups need before anyone asks (Cebuano's Wolff
    # dictionary: seconds on the box). Startup calls it in a worker thread, then reads
    # every stored lesson once. ``None``: nothing worth loading ahead.
    preload_fn: Callable[[], None] | None = None
    # Infinitive-marker word prepended to a VERB headword when minting a TT vocab
    # card ("å" + lemma → "å lyve", matching the convention already used across
    # the user's Anki collection). None (the default) means the language has no
    # such marker and a verb's headword is just its bare lemma.
    infinitive_marker: str | None = None
    # Function mapping a VERB lemma to the form a TT vocab card FRONT shows,
    # consulted before ``infinitive_marker``. For a language whose lemma table
    # keys verbs by ROOT (the actor-focus infinitive is derived at mint time),
    # this is where the card front's surface form comes from. ``None`` (the
    # default) means a verb's headword is the lemma + ``infinitive_marker``
    # treatment (or the bare lemma when there is no marker).
    verb_headword_fn: Callable[[str], str] | None = None
    # Gender → indefinite-article map for NOUN headwords when minting a TT vocab
    # card ("Masc" → "en morder", like the imported deck fronts). None (the
    # default) means the language has no articles and a noun's headword is its
    # bare lemma. Display-only: the article never enters ``text``, which feeds
    # the card GUID.
    gender_articles: dict[str, str] | None = None
    # Gender for a NOUN lemma when the lemmatizer supplied none: UD "Masc" /
    # "Fem" / "Neut", or "" for unknown. Production's lookup-table lemmatizer
    # tags no gender at all (tunatale-vvb6), so without this every noun minted
    # there got a blank article. None (the default) means the language has no
    # such lookup and a blank gender stays blank.
    noun_gender_fn: Callable[[str], str] | None = None
    # Per-language authenticity rules injected into the story system prompt.
    # Loaded from the plugin's ``data/style.md`` at import time; empty string
    # when the language has no style file (``en``).
    style_notes: str = ""
    # The plugin's own words for each CEFR level in the story prompt (tunatale-u8nz.35), level ->
    # text; None keeps the default table (``generation.prompts._CEFR_DESCRIPTIONS``), which
    # describes the levels by tense. A language whose verbs mark something else (Cebuano: reality
    # status and trigger) says so here, or the model argues with the instruction.
    cefr_descriptions: Mapping[str, str] | None = None
    # The lessons of the course this language's plans follow, in course order: the plan day's
    # ``group`` -> its CEFR level and name (tunatale-ny9k). Empty = no course, so a plan keeps
    # the level it was started at (``generation.course_level``).
    course_steps: Mapping[str, CourseStep] = field(default_factory=dict)
    # Path to the per-language function-word JSON config, or ``None`` when the
    # language has no curated function-word policy.
    function_words_path: Path | None = None
    # Path to the per-language cardinal-number JSON vocabulary, or ``None`` when
    # the language registers none (which simply means it has no number words —
    # capability-driven, exactly like ``function_words_path``). Numbers are the
    # one word class with a perfect picture, so they bypass the closed-class
    # cloze route their UPOS would otherwise send them down. See
    # ``app.cards.number_image``.
    numbers_path: Path | None = None
    # Path to the per-language spatial-word JSON (``under`` -> a concept id), or
    # ``None`` when the language registers none. A listed word is drawn, and is
    # never a function word whatever its UPOS says. See
    # ``app.cards.spatial_picture``.
    spatial_path: Path | None = None
    # Path to the per-language personal-pronoun JSON (``hun`` -> a concept id),
    # or ``None`` when the language registers none. A listed word is drawn as a
    # conversation, and is never a function word whatever its UPOS says — a
    # pronoun is ``PRON``, so without the veto every one of them would be a
    # case-marker cloze. See ``app.cards.pronoun_picture``.
    pronouns_path: Path | None = None
    # Path to the per-language verb chart JSON for the Reference tab, or ``None``
    # when the language registers none. See ``app.api.reference``.
    verb_chart_path: Path | None = None
    # Path to the per-language calendar JSON (a month or a weekday word -> a
    # concept id, plus that language's ``week_start``), or ``None`` when the
    # language registers none. A listed word is drawn as a calendar page, and is
    # never a function word whatever its UPOS says. ``week_start`` is DATA
    # because which day opens a week is a local custom, not a fact about
    # calendars. See ``app.cards.calendar_picture``.
    calendar_path: Path | None = None
    # Path to the per-language UI catalog JSON (target-language labels for the
    # daily study screens, each word citing its source), or ``None`` when the
    # language registers none: every label stays English. See ``app.api.ui_catalog``
    # and design-xqqz2-ui-catalogs-2026-12.md (tunatale-xqqz.2).
    ui_catalog_path: Path | None = None
    # Path to the JSON of the narrator's drill instructions in this language, each
    # with its English and its sources, or ``None``: a lesson of this language
    # cannot ask for them (``instructions_l2`` is refused). See
    # ``app.generation.drill_instructions`` (tunatale-h0q3.16).
    drill_instructions_path: Path | None = None
    # Path to the TSV of words the UI labels need as cards, in release order, or
    # ``None``: the sync's release phase adds nothing. See ``app.srs.ui_cards``
    # (tunatale-xqqz.4).
    ui_cards_path: Path | None = None
    # Whether this language's deck keys its plain words by part of speech
    # (``nå|adverb``, ``svar|noun``) rather than leaving them unkeyed. When it
    # does, a UI label's gate with no sense also takes a card whose
    # ``disambig_key`` is one of the deck profiles' part-of-speech labels
    # (``app.cards.field_map.upos_for_disambig``). Off for a language whose keys
    # name senses: Cebuano's ``kita|pronoun`` is the sense 'we', never the plain
    # *kita*. See ``app.srs.ui_switch`` (tunatale-xqqz.9).
    disambig_pos_keyed: bool = False
    # Breakdown variant that also reports which syllables of which word each
    # chunk is, so the renderer can cut it out of one whole-word render instead
    # of synthesizing the fragment alone. ``None`` (every language but Norwegian)
    # means the chunks carry no provenance and every one falls back to TTS.
    breakdown_spans_fn: Callable[[str], list[BreakdownChunk]] | None = None
    # Forced-alignment wiring for that slicing. ``None`` when the language has no
    # aligner, which is also a complete off-switch for the feature.
    alignment: AlignmentConfig | None = None
    # How a Gemini take is checked for a consonant said as another one, or
    # ``None`` for a language whose takes are not checked (``app.audio.take_check``).
    take_check: TakeCheckConfig | None = None
    # (word, its IPA) -> the word spelled with its stress marked for a voice that
    # reads no IPA (gemini-3.8, tunatale-tegj.5); raises ValueError when the
    # reading does not fit the spelling. ``None``: words are sent as written.
    spelling_marks_fn: Callable[[str, str], str] | None = None
    # The language's last word on the text a gemini-3.8 request sends, applied
    # after the marks (tunatale-tegj.18: Cebuano splits a doubled vowel, A-a).
    # Must return a text with nothing to change as it is, so its take's cache
    # file stays. ``None``: the text is sent as the marks left it.
    tts_spelling_fn: Callable[[str], str] | None = None
    # A worked planner example day written IN THIS language, shown to the planner
    # when some OTHER language is the target. See ``get_planner_example``.
    # ``None`` for languages that supply no example (``en``).
    planner_example: PlannerExample | None = None
    # wordfreq lookup code for pedagogical ranking; None disables frequency
    # ranking (creation candidates fall back to in-lesson occurrence count).
    wordfreq_lang: str | None = None
    # A shipped corpus-frequency table (``app.srs.frequency_table``) for a
    # language wordfreq does not cover. Consulted only when ``wordfreq_lang``
    # is None; ``None`` here too means occurrence-count ranking.
    frequency_table_path: Path | None = None
    # The same corpus counted by WRITTEN form, not by lemma (``word<TAB>count<TAB>docs``),
    # for a language wordfreq does not cover: what tells a word of this language in an
    # English line from an English word (``generation.english_lines``, tunatale-h0q3.109).
    # ``None``: such a line is checked only against ``english_line_refused``.
    surface_frequency_path: Path | None = None
    # The words of this language an English line may not say unmarked even though
    # English has them too, each with what to write instead (Cebuano 'may': write
    # "can"). An English line about such a word marks it ``{may}``.
    english_line_refused: Mapping[str, str] = field(default_factory=dict)
    # Per-language A1 morphology vocabulary: how a UD analysis maps to a TT
    # feature string, which feature strings validate as A1, and how they render
    # as hint text (Slovene's person/number vocabulary vs Norwegian's
    # definite/tense vocabulary). ``None`` when the language registers no bundle
    # — the A1-morphology call sites then fall back to the default
    # (Slovene-shaped) vocabulary in ``app.srs.function_words``.
    a1_morphology: A1Morphology | None = None
    # Zero-arg factory returning the language's pronunciation lexicon (see
    # ``PronunciationLexicon``). A factory, NOT an instance: opening the backing
    # store belongs at first use, never on the import path. ``None`` for
    # languages with no lexicon — callers fall back to TTS's native
    # pronunciation, never a guess. See ``get_lexicon``.
    lexicon_factory: Callable[[], PronunciationLexicon] | None = None
    # Zero-arg factory returning the language's phrase planner (see
    # ``PhonemePlanner``). A factory, NOT an instance: opening the backing
    # store belongs at first use, never on the import path. ``None`` for
    # languages with no planner — callers pass ``phonemes=None`` to TTS.
    # See ``get_phoneme_planner``.
    phoneme_planner_factory: Callable[[], PhonemePlanner] | None = None
    # True when this language's TTS locale IGNORES ``<phoneme>`` IPA, so an
    # IPA-bearing utterance must be spoken without the ``<lang>`` wrapper and
    # read by the voice's own front end. Measured for fil-PH (tunatale-w4m7.16):
    # "salamat" byte-identical under its own IPA and under the IPA of "kumusta";
    # a Multilingual voice wrapped in fil-PH ignored the IPA too, and unwrapped
    # said "kumusta". False keeps the wrapper, which is right where the locale's
    # front end honours IPA (nb-NO). See ``get_ipa_read_in_voice_locale``.
    ipa_read_in_voice_locale: bool = False
    # True when a drill step with no word behind it (a key phrase, a drilled
    # form: one word or several) should reach its voice as a per-word IPA map
    # rather than as plain text. Measured by the user's ear on 2026-09-25: plain
    # Gemini said "ilubong ugma" as "ilubong uglak", and in a blind A/B of that
    # phrase "ugma" was wrong 2 of 3 times plain and 2 of 2 right once the
    # reading was supplied. One word is no safer: "miadpo" for miadto, and plain
    # wrong 3 of 9 against 1 of 9 with the reading (2026-10-13).
    #
    # Per-language, because the CHANNEL is the adapter's: Azure honours
    # ``<phoneme>`` per token, so a per-word map there would re-speak every word
    # of a drill nobody has listened to. This is about a key phrase; a dialogue
    # line has its own two flags below. See ``get_ipa_for_drill_phrases``.
    ipa_for_drill_phrases: bool = False
    # True when an ENUNCIATED dialogue line should reach its voice with the
    # reading of every word in it. For a voice that is told how a line sounds
    # (an instruction), not one that is marked up word by word: decided by the
    # user's ear on 2026-10-06 (tunatale-tyfk), where a whole Cebuano line in
    # one request carrying the line's IPA "sounds pretty good". The Azure
    # languages stay plain text there on the same evidence: Norwegian IPA and
    # plain text "seem identical" once the words are separated, and every
    # Tagalog IPA route was heard and turned down. Needs a planner that can
    # read a word in a line (``plan_line_word``). See
    # ``get_ipa_for_enunciated_lines``.
    ipa_for_enunciated_lines: bool = False
    # True when a dialogue line said at NATURAL speed should reach its voice
    # with the same reading. For a voice that reads plain text loosely: the
    # Cebuano one says "ugna" for "ugma" now and then, and with the line's
    # reading it did not (the owner's ear, 2026-10-12, on eight lines by four
    # takes; tunatale-u8nz.26). A voice that marks up tokens has no such fault
    # and stays plain. Same planner requirement as the flag above. See
    # ``get_ipa_for_natural_lines``.
    ipa_for_natural_lines: bool = False
    # True when a CARD's word audio should reach its voice with the word's
    # reading, the one a drill step carries. The card voice is otherwise told
    # only the letters, and Cebuano has none of its own: "away" (quarrel) was
    # read as the English word and "semana" grew a syllable; with the reading
    # the takes were "definitely better" (the owner's A/B, 2026-10-19). An
    # Azure card voice would get every word wrapped in <phoneme>, changing
    # audio nobody has listened to, so it stays plain. Needs a planner that can
    # read a whole word (``plan_word``). See ``get_ipa_for_card_words``.
    ipa_for_card_words: bool = False
    # A multi-word card matches a lesson phrase only on its exact surface form,
    # not on its lemmas (tunatale-w4m7.17). For a language whose lemma table
    # keys every verb form on the root, lemma matching lights up — and grades —
    # a phrase card for a DIFFERENT form of the verb (Tagalog "Magdadala ako",
    # I will bring, matched the card "magdala ako", let me bring). Single words
    # still resolve by lemma. See ``get_phrase_match_exact_form``.
    phrase_match_exact_form: bool = False
    # Gzipped lemma table that reproduces this language's lemmatizer model without
    # PyTorch (``surface, upos, lemma, is_default`` rows; see
    # ``app.srs.lemma_table``). Served when ``settings.lemmatizer_type == "table"``
    # — production. ``None`` for languages without one: they stay lowercase there.
    lemma_table_path: Path | None = None
    # Data files this plugin needs built rather than committed (see ``BuiltData``
    # and ``BuiltPayload``). Lemma tables stay on ``lemma_table_path``, which predates
    # this and carries its own staleness check.
    built_data: tuple[BuiltData | BuiltPayload, ...] = ()


_CONFIGS: dict[str, LanguageConfig] = {}


def register(code: str, config: LanguageConfig) -> None:
    """Register a language plugin.  Raises ``ValueError`` on duplicate *code*."""
    if code in _CONFIGS:
        raise ValueError(f"Language {code!r} is already registered")
    _CONFIGS[code] = config


_discovered = False


def discover() -> None:
    """Import every subpackage of ``app.plugins.languages`` so they self-register.

    English (``en``) is registered first as a core language — no plugin package
    needed.  Idempotent — guarded by the module-level ``_discovered`` flag.
    Raises ``RuntimeError`` when no language plugin (other than ``en``) is present.

    This is called lazily by every public accessor that reads ``_CONFIGS``, and
    eagerly by ``app.main.lifespan`` so a zero-plugin install hard-fails at
    startup.
    """
    global _discovered  # noqa: PLW0603
    if _discovered:
        return
    _discovered = True

    # English is always available — registered in core, not via a plugin package.
    register("en", LanguageConfig(language=Language.english()))

    for _importer, modname, _ispkg in pkgutil.iter_modules(_plugins_pkg.__path__, prefix=_plugins_pkg.__name__ + "."):
        importlib.import_module(modname)

    non_en = {c for c in _CONFIGS if c != "en"}
    if not non_en:
        raise RuntimeError(
            "No language plugin registered.  Place at least one language plugin "
            "package under app/plugins/languages/ (e.g. sl/ or no/) so that at "
            "least one language besides 'en' is available."
        )


def _facet(code: str, attr: str, default: object = None) -> object:
    """One field of *code*'s :class:`LanguageConfig`, or *default* if unregistered.

    The discover / get / return-attr-or-default shape that every static facet
    getter below shares. *default* is what an UNKNOWN code yields; a known code
    yields the field's own value, which for most facets is itself the language's
    documented fallback (``lemmatizer_type`` defaults to ``"lowercase"`` on the
    dataclass too), so the two agree.

    Only for that plain shape. A getter that CALLS what it fetches
    (:func:`get_lexicon`, :func:`get_phoneme_planner`, :func:`get_multiword_traps`),
    or branches further (:func:`get_syllabifier` falls back to a default function)
    keeps its own body — folding those in would hide the extra step, not remove it.
    """
    discover()
    config = _CONFIGS.get(code)
    if config is None:
        return default
    return getattr(config, attr)


def get_language(code: str) -> Language:
    """Return the ``Language`` domain object for *code*.

    Raises ``KeyError`` when *code* is not a known language.
    """
    discover()
    if code not in _CONFIGS:
        raise KeyError(f"Unknown language code: {code!r}. Valid: {sorted(_CONFIGS)}")
    return _CONFIGS[code].language


def get_planner_example(code: str) -> PlannerExample | None:
    """Return a worked planner example in a language **other than** *code*.

    Picks the lowest-sorting registered language that both differs from *code*
    and supplies an example, so the choice is deterministic and — structurally —
    can never be *code* itself. That is the whole point: the caller cannot
    accidentally show a target-language example, because the target is excluded
    before selection rather than checked afterwards.

    Returns ``None`` when no other language supplies one (a single-language
    install). Callers omit the example block entirely in that case; a
    same-language example would be worse than none.

    Raises ``KeyError`` when *code* is not a known language.
    """
    discover()
    if code not in _CONFIGS:
        raise KeyError(f"Unknown language code: {code!r}. Valid: {sorted(_CONFIGS)}")
    return _select_planner_example(code, _CONFIGS)


def _select_planner_example(code: str, configs: dict[str, LanguageConfig]) -> PlannerExample | None:
    """Pure selector behind :func:`get_planner_example`.

    Split out so the single-language case (no other language supplies an example)
    is testable by passing a one-entry mapping, rather than by monkeypatching the
    module-level registry — a test that mutates ``_CONFIGS`` would leak into every
    later test in the session.
    """
    for other in sorted(configs):
        if other == code:
            continue
        example = configs[other].planner_example
        if example is not None:
            return example
    return None


def known_language_codes() -> frozenset[str]:
    """The set of language codes the registry knows (the keys of ``_CONFIGS``).

    The single source for "is this a valid language?" request-validation checks —
    adding a language to ``_CONFIGS`` widens it automatically, so no caller
    hardcodes ``{"sl", "en", "no"}``.
    """
    discover()
    return frozenset(_CONFIGS)


def get_preprocessor(code: str) -> TextPreprocessor:
    """Return a ``TextPreprocessor`` instance for *code*.

    Raises ``KeyError`` for unknown codes and ``ValueError`` for codes that
    have no preprocessor configured (e.g. ``en``).
    """
    discover()
    if code not in _CONFIGS:
        raise KeyError(f"Unknown language code: {code!r}. Valid: {sorted(_CONFIGS)}")
    factory = _CONFIGS[code].preprocessor_factory
    if factory is None:
        raise ValueError(f"Language {code!r} has no preprocessor configured")
    return factory()


def get_deck_id(code: str) -> int:
    """Return the TT-managed Anki deck id for *code*.

    Raises ``KeyError`` for unknown codes and ``ValueError`` for codes that have
    no TT-managed deck (e.g. ``en``).
    """
    discover()
    if code not in _CONFIGS:
        raise KeyError(f"Unknown language code: {code!r}. Valid: {sorted(_CONFIGS)}")
    deck_id = _CONFIGS[code].deck_id
    if deck_id is None:
        raise ValueError(f"Language {code!r} has no TT-managed deck configured")
    return deck_id


def get_tts_voice(code: str, role: str = "female-1") -> str:
    """Return the EdgeTTS voice for *code*'s *role* (default the primary female voice).

    The single place card-media / cloze audio resolves which voice to synthesize
    in, so a non-Slovene card never gets Slovene TTS. Raises ``KeyError`` for an
    unknown code and ``ValueError`` when the language defines no voice for *role*.
    """
    voice = get_language(code).tts_voice_map.get(role)
    if not voice:
        raise ValueError(f"Language {code!r} has no {role!r} TTS voice configured")
    return voice


def get_tts_locale(code: str) -> str | None:
    """Return the SSML locale *code*'s text is written in, or ``None`` if unset.

    Read by the audio pipeline and handed to the TTS adapter as
    ``speak_locale``. It exists because a voice map may name a voice from
    another locale: sl-SI ships two native voices for four dialogue roles, so
    ``male-2`` and ``female-2`` are Azure Multilingual Neural voices, and those
    auto-detect the language of their text — measured getting it WRONG on a
    real Slovene line (see ``AzureTTSService._lang_locale``). The adapter emits
    nothing when the voice already speaks this locale, so the common case is
    unchanged.

    Raises ``KeyError`` for an unknown code, like every other accessor here.
    """
    return get_language(code).tts_locale


def language_name_for_tts_locale(locale: str) -> str | None:
    """The language *name* (in words) of the language served at *locale*.

    The Gemini adapter's ``input.prompt`` names the language in a sentence
    ("Say only this one Cebuano syllable or word"), and the only thing it has to
    go on is the locale sliced out of the voice id. So this is the reverse of
    :func:`get_tts_locale`: locale in, name out.

    ``None`` for a locale no language declares and for one that MORE THAN ONE
    declares — a prompt that names neither beats one that misnames the language.
    A shared locale is not hypothetical (fil-PH is Tagalog's today), so the
    ambiguity is resolved by refusing rather than by picking a winner.
    """
    discover()
    return _select_name_for_tts_locale(locale, _CONFIGS)


def _select_name_for_tts_locale(locale: str, configs: dict[str, LanguageConfig]) -> str | None:
    """Pure selector behind :func:`language_name_for_tts_locale`.

    Split out for the same reason :func:`_select_planner_example` is: the
    ambiguous case cannot be produced by registering a second language in a
    test, and a test that mutated the module-level registry would leak into
    every later test in the session.
    """
    names = [c.language.name for c in configs.values() if c.language.tts_locale == locale]
    return names[0] if len(names) == 1 else None


def get_ipa_read_in_voice_locale(code: str) -> bool:
    """Does *code*'s TTS locale ignore IPA, so IPA must go out unwrapped?

    ``False`` for an unknown code: keeping the wrapper is the pre-existing
    behaviour for every language, and the flag is an opt-in per plugin.
    """
    return _facet(code, "ipa_read_in_voice_locale", False)


def get_ipa_for_drill_phrases(code: str) -> bool:
    """Do *code*'s drill steps (key phrases, drilled forms) reach the voice as a per-word IPA map?

    ``False`` for an unknown code: plain synthesis is what every language does
    today, and the flag is an opt-in per plugin. Read it through this rather
    than off ``LanguageConfig`` so a call site cannot accidentally pin one
    language's channel to another's.
    """
    return _facet(code, "ipa_for_drill_phrases", False)


def get_ipa_for_enunciated_lines(code: str) -> bool:
    """Do *code*'s Enunciated lines reach the voice with a reading of every word?

    ``False`` for an unknown code, like its sibling above: plain text is what
    every language sends unless its plugin opts in.
    """
    return _facet(code, "ipa_for_enunciated_lines", False)


def get_ipa_for_natural_lines(code: str) -> bool:
    """Do *code*'s natural-speed dialogue lines reach the voice with a reading of every word?

    ``False`` for an unknown code, like its siblings above.
    """
    return _facet(code, "ipa_for_natural_lines", False)


def get_ipa_for_card_words(code: str) -> bool:
    """Does *code*'s card word audio reach the voice with the word's reading?

    ``False`` for an unknown code, like its siblings above.
    """
    return _facet(code, "ipa_for_card_words", False)


def get_phrase_match_exact_form(code: str) -> bool:
    """Do *code*'s multi-word cards match lesson phrases on exact surface form?

    ``False`` for an unknown code: lemma matching is what every language did
    before the flag existed, and it is an opt-in per plugin.
    """
    return _facet(code, "phrase_match_exact_form", False)


def get_tts_voice_gain_db(code: str, voice_id: str) -> float:
    """Return the constant dB gain applied to *voice_id* at assembly.

    The per-voice loudness normalisation table pins each TTS voice to a target
    level so two characters in one dialogue sit at the same loudness. Gains are
    applied downstream of the TTS clip cache — never inside synthesis — because
    the cache is content-addressed on ``(voice, rate, text, phonemes, locale)``.

    Returns ``0.0`` for an unknown code, an unknown voice, or a language with
    no table — this is the regression default for English/narrator voices,
    which are unmeasured and must change nothing.
    """
    try:
        language = get_language(code)
    except KeyError:
        return 0.0
    return language.tts_voice_gain_db.get(voice_id, 0.0)


def get_lemmatizer_type(code: str) -> str:
    """Return the morphological-engine name for *code* (``classla`` / ``stanza`` /
    ``lowercase``).

    Unknown codes and languages with no dedicated engine default to ``lowercase``.
    This picks *which* engine a language wants; whether it is actually built (vs.
    forced to lowercase) is the global ``settings.lemmatizer_type`` gate in
    ``app.srs.lemmatizer.get_lemmatizer``.
    """
    return _facet(code, "lemmatizer_type", "lowercase")


def get_syllabifier(code: str) -> Callable[[str], list[str]]:
    """Return the onset-maximization syllabifier function for *code*.

    Unknown codes and languages with no syllabifier wiring fall back to the
    generic core default (English-like vowels, no onset rules).
    """
    discover()
    config = _CONFIGS.get(code)
    fn = config.syllabifier_fn if config else None
    if fn is not None:
        return fn
    from app.generation.syllabify import default_syllabifier

    return default_syllabifier


def get_vocab_notetype(code: str) -> VocabNotetype | None:
    """Return the TT-managed vocab notetype TT mints *code*'s cards into.

    ``None`` for an unknown code or a language TT doesn't mint into (``en``) —
    callers fall back to the deck-discovered notetype.
    """
    return _facet(code, "vocab_notetype", None)


def dictionary_note_fields(code: str, word: str, english: str, disambig: str = "") -> dict[str, str]:
    """The dictionary fields a minted *code* card for *word* / *english* / *disambig* carries.

    Keyed by Anki note field name. Empty for a language with no dictionary and
    for a word its dictionary does not settle — a card is then minted without
    them, never with a guess.
    """
    fn = _facet(code, "dictionary_fields_fn", None)
    return dict(fn(word, english, disambig)) if fn is not None else {}


def short_form_pairs(code: str) -> tuple[ShortFormPair, ...]:
    """*code*'s short/long word pairs; ``()`` for a language that lists none."""
    fn = _facet(code, "short_form_pairs_fn", None)
    return fn() if fn is not None else ()


def contraction_rivals(code: str) -> Mapping[str, tuple[str, ...]]:
    """*code*'s contractions and their full forms; ``{}`` for a language that lists none."""
    fn = _facet(code, "contraction_rivals_fn", None)
    return fn() if fn is not None else {}


def dictionary_gloss(code: str, word: str) -> str:
    """*word*'s short gloss from *code*'s dictionary, or "" (no dictionary, or not settled)."""
    fn = _facet(code, "dictionary_gloss_fn", None)
    return fn(word) if fn is not None else ""


def card_word_stress(code: str, word: str, english: str) -> int | None:
    """The syllable a *code* card's *word* stresses in the sense *english* names, or None."""
    fn = _facet(code, "card_word_stress_fn", None)
    return fn(word, english) if fn is not None else None


def card_word_final_stop(code: str, word: str, english: str) -> bool:
    """Whether a *code* card's *word* ends in a glottal stop in the sense *english* names."""
    fn = _facet(code, "card_word_final_stop_fn", None)
    return fn(word, english) if fn is not None else False


def parts_line(code: str, word: str, english: str = "") -> str | None:
    """*word* glossed by its parts in *code*'s dictionary, or None (no dictionary, or not one verb)."""
    fn = _facet(code, "parts_fn", None)
    return fn(word, english) if fn is not None else None


def cloze_parts_line(code: str, word: str, lemma: str, english: str = "") -> str | None:
    """An inflection cloze's *word* glossed by its parts, the root picked by *lemma*, or None."""
    fn = _facet(code, "cloze_parts_fn", None)
    return fn(word, lemma, english) if fn is not None else None


def joined_parts_line(code: str, lemma: str, markers: tuple[str, ...]) -> str | None:
    """A joined word's parts, as its tooltip shows them, from *code*'s own tails; None when it has none."""
    fn = _facet(code, "joined_parts_fn", None)
    return fn(lemma, markers) if fn is not None else None


class ChartLink(NamedTuple):
    """Where a word opens the verb chart: the row, the affixes to mark in it, and where the
    form stands in the chart's own words ('Agent · Perfective · Realis')."""

    row: str
    affixes: tuple[str, ...]
    label: str


def chart_link(code: str, word: str, english: str = "") -> ChartLink | None:
    """*word*'s place in *code*'s verb chart, or None (no chart, or no one place for it)."""
    fn = _facet(code, "chart_link_fn", None)
    found = fn(word, english) if fn is not None else None
    return ChartLink(*found) if found is not None else None


def chart_card_html(code: str, text: str) -> str:
    """A card field's HTML with links into *code*'s verb chart, or *text* unchanged."""
    fn = _facet(code, "chart_card_html_fn", None)
    return fn(text) if fn is not None else text


def get_l2_css_class(code: str) -> str:
    """Return the CSS class that wraps the L2 word on *code*'s cards.

    This is the marker the Anki field parsers key on to find the target-language
    text (``app/plugins/anki_sync/sqlite_reader.py``). Empty string when the
    language has no TT vocab notetype (``en``, an unknown code) — the parsers
    then fall through to their positional/HTML heuristics, which is the correct
    behaviour when there is no markup to look for.
    """
    notetype = get_vocab_notetype(code)
    return notetype.l2_css_class if notetype is not None else ""


def get_l2_scorer(code: str) -> Callable[[str], float] | None:
    """Return *code*'s L2-field scorer, or ``None`` if the language has none.

    Used when an Anki note carries no L2 markup class and the reader must pick
    the target-language field by inspection. The scorer is language-specific
    because the evidence is: the letters that mark Slovene are not the letters
    that mark Norwegian.

    ``None`` is a LOUD condition at the call site, not a silent fallback —
    ``sqlite_reader.extract_l2_from_fields`` raises rather than guess. Guessing
    with the wrong language's scorer is what wrote an entire example sentence
    into Anki as a headword (tunatale-yaan): with no Norwegian scorer, ``snøm``
    scored 0.0 and the sentence won on one ``æ`` in ``være``.
    """
    # Through _facet like its siblings: this getter alone skipped discover(), so
    # a first call before any other getter saw no plugins and returned None.
    return _facet(code, "l2_scorer", None)


def get_prefix_fn(code: str) -> Callable[[str], str | None] | None:
    """Return *code*'s clean-prefix function, or ``None`` (see ``LanguageConfig.prefix_fn``)."""
    return _facet(code, "prefix_fn", None)


def get_preload(code: str) -> Callable[[], None] | None:
    """Return *code*'s startup preload, or ``None`` (see ``LanguageConfig.preload_fn``)."""
    return _facet(code, "preload_fn", None)


def get_breakdown_spans(code: str) -> Callable[[str], list[BreakdownChunk]] | None:
    """Return *code*'s provenance-carrying breakdown function, or ``None``.

    ``None`` means the language has no language-specific breakdown, so callers
    fall back to the generic per-syllable buildup in
    ``section_builder._generic_breakdown_spans``. Unknown codes → ``None``.
    """
    return _facet(code, "breakdown_spans_fn", None)


def get_alignment(code: str) -> AlignmentConfig | None:
    """Return *code*'s forced-alignment wiring, or ``None`` when it has none.

    ``None`` is the language-level off-switch for syllable slicing; the
    process-level gate is ``app.audio.slicer.alignment_installed``.
    """
    return _facet(code, "alignment", None)


def get_take_check_for_tts_locale(locale: str) -> TakeCheckConfig | None:
    """The take check of the one language served at *locale*, or ``None``.

    The Gemini adapter knows only the locale sliced out of the voice id, as it
    does for the language's name (:func:`language_name_for_tts_locale`). A
    locale two languages declare gets no check rather than the wrong one.
    """
    discover()
    found = [c for c in _CONFIGS.values() if c.language.tts_locale == locale]
    return found[0].take_check if len(found) == 1 else None


def get_spelling_marks_for_tts_locale(locale: str) -> Callable[[str, str], str] | None:
    """The marks converter of the one language served at *locale*, or ``None`` (as the take check)."""
    discover()
    found = [c for c in _CONFIGS.values() if c.language.tts_locale == locale]
    return found[0].spelling_marks_fn if len(found) == 1 else None


def get_tts_spelling_for_tts_locale(locale: str) -> Callable[[str], str] | None:
    """The 3.8 request spelling of the one language served at *locale*, or ``None`` (as the marks)."""
    discover()
    found = [c for c in _CONFIGS.values() if c.language.tts_locale == locale]
    return found[0].tts_spelling_fn if len(found) == 1 else None


def get_slow_word(code: str) -> Callable[[str], str] | None:
    """Return the function that cuts *code*'s long words for enunciation, or ``None``.

    The word comes back with ``", "`` at each cut (see ``LanguageConfig.slow_word_fn``).
    ``None`` for a language that says every word whole, and for an unknown code.
    """
    return _facet(code, "slow_word_fn", None)


def get_story_text_normalizer(code: str) -> Callable[[str], str] | None:
    """Return the story-text normalizer for *code*, or ``None``.

    ``None`` means the language has no story-text normalizer, and
    ``build_lesson_from_story`` applies nothing. Unknown codes → ``None``.
    """
    return _facet(code, "story_text_normalizer", None)


def get_definite_form_checker(code: str) -> Callable[[str], bool] | None:
    """Return the language's definite-form predicate, or ``None`` if it has none.

    ``None`` is the honest answer for a language that does not suffix its definite
    article (Slovene) or is not an L2 (``en``); callers must treat it as "cannot
    tell" and leave the gloss untouched rather than guessing.
    """
    return _facet(code, "definite_form_fn", None)


def get_lemma_repair(code: str) -> tuple[Callable[[str, str, str, Callable[[str], list]], str], str] | None:
    """The language's lemma repair and its revision, or ``None`` when it has none."""
    fn = _facet(code, "lemma_repair_fn", None)
    return None if fn is None else (fn, _facet(code, "lemma_repair_rev", ""))


def get_lemma_plausible(code: str) -> Callable[[str, str], bool] | None:
    """Return the language's lemma-plausibility predicate, or ``None`` if it has none.

    ``None`` is the honest answer for a language with no registered predicate
    (Slovene, ``en``); callers must treat it as "cannot tell" and keep the
    lemmatizer's lemma as the headword rather than guessing at a fallback.
    """
    return _facet(code, "lemma_plausible_fn", None)


def get_multiword_traps(code: str) -> frozenset[tuple[str, str]]:
    """Return the language's fixed two-word traps, or an empty set.

    Empty is the correct default: suppressing a word needs positive evidence
    that the language has such an expression, never a guess.
    """
    discover()
    config = _CONFIGS.get(code)
    if config is None or config.multiword_traps_fn is None:
        return frozenset()
    return config.multiword_traps_fn()


def get_variant_separator(code: str) -> str | None:
    """The character separating alternate spellings on *code*'s card fronts, or
    ``None`` when the language has no multi-spelling convention.

    Unknown codes → ``None``. Norwegian uses ``","`` (``mot, imot``) and so does
    Cebuano (``dili, di``, with its listed pairs as a guard); every other wired
    language returns ``None``, so ``card_surface_variants`` is a no-op there.
    """
    return _facet(code, "variant_separator", None)


def get_spelling_key(code: str) -> Callable[[str], str] | None:
    """*code*'s :attr:`LanguageConfig.spelling_key_fn`: equal keys are one word. ``None``
    for a language with no spelling converter and for unknown codes."""
    return _facet(code, "spelling_key_fn", None)  # type: ignore[return-value]


def get_mint_deck_id(code: str) -> int | None:
    """The id of the deck TT-minted notes for *code* go into.

    ``None`` means "mint into the deck the sync is reading", which is also the
    answer for an unknown code.
    """
    return _facet(code, "mint_deck_id", None)


def get_notetype_profiles(code: str) -> Mapping[str, NotetypeProfile]:
    """*code*'s own notetype profiles (``{}`` when it declares none, or is unknown)."""
    return _facet(code, "notetype_profiles", {})


def all_notetype_profiles() -> list[NotetypeProfile]:
    """Every registered language's own notetype profiles, in registration order."""
    return [p for _, p in notetype_profiles_by_name()]


def notetype_profiles_by_name() -> list[tuple[str, NotetypeProfile]]:
    """Every registered language's own notetype profiles with their notetype names, in registration order."""
    discover()
    return [item for c in _CONFIGS.values() for item in c.notetype_profiles.items()]


def all_vocab_notetypes() -> list[VocabNotetype]:
    """Every registered language's TT-managed vocab notetype, in registration order."""
    discover()
    return [c.vocab_notetype for c in _CONFIGS.values() if c.vocab_notetype is not None]


def get_infinitive_marker(code: str) -> str | None:
    """The infinitive-marker word prepended to a VERB headword for *code*, or
    ``None`` when the language has no such marker.

    Unknown codes → ``None``. Norwegian uses ``"å"``; every other wired
    language returns ``None``.
    """
    return _facet(code, "infinitive_marker", None)


def get_gender_article(code: str, gender: str, *, lemma: str = "") -> str:
    """The indefinite article for a NOUN headword of *gender* in *code*, or
    ``""`` when the language has no such map.

    A blank *gender* falls back to the language's ``noun_gender_fn`` on *lemma*
    (tunatale-vvb6): production's table lemmatizer tags no gender. A tagger's
    in-context gender, when present, always wins over the lemma lookup.

    Empty is the correct default: an unknown language, an unregistered gender,
    or a gender nobody can tell all mean "no article", and never a guess. The
    caller gates on ``upos == "NOUN"`` — verbs keep their ``infinitive_marker``
    path.
    """
    discover()
    config = _CONFIGS.get(code)
    if config is None or config.gender_articles is None:
        return ""
    if not gender and lemma and config.noun_gender_fn is not None:
        gender = config.noun_gender_fn(lemma)
    if not gender:
        return ""
    return config.gender_articles.get(gender, "")


def format_vocab_headword(lemma: str, upos: str | None, code: str) -> str:
    """Format *lemma* as it should appear on a TT-minted vocab card front.

    A VERB lemma is passed through the language's registered
    ``verb_headword_fn`` when it has one (a root-keyed lemma table derives the
    front's surface form from the root at mint time) — before the
    ``infinitive_marker`` logic. Otherwise the marker (see
    ``get_infinitive_marker``) is prepended when *upos* is ``"VERB"`` and the
    language has one registered; otherwise returns *lemma* unchanged.
    """
    discover()
    config = _CONFIGS.get(code)
    if upos == "VERB" and config is not None and config.verb_headword_fn is not None:
        return config.verb_headword_fn(lemma)
    marker = get_infinitive_marker(code) if upos == "VERB" else None
    return f"{marker} {lemma}" if marker else lemma


def get_cefr_descriptions(code: str) -> Mapping[str, str] | None:
    """The language's own CEFR level descriptions, or None for the default table (or an unknown code)."""
    return _facet(code, "cefr_descriptions", None)


def get_course_steps(code: str) -> Mapping[str, CourseStep]:
    """The language's course lessons by plan-day group, in course order; empty when it has no course."""
    return _facet(code, "course_steps", {})


def get_style_notes(code: str) -> str:
    """Return the per-language authenticity rules for the story system prompt.

    Empty string when the language has no style file or is unknown.
    """
    return _facet(code, "style_notes", "")


def get_function_words_path(code: str) -> Path | None:
    """Return the path to the per-language function-word JSON config, or ``None``
    when the language has no curated function-word policy.
    """
    return _facet(code, "function_words_path", None)


def get_numbers_path(code: str) -> Path | None:
    """Return the path to the per-language cardinal-number JSON vocabulary.

    ``None`` when the language registers none — which means the language has no
    number words as far as TT is concerned, and every one of its words keeps the
    routing it has today. Capability-driven, like ``get_function_words_path``.
    """
    return _facet(code, "numbers_path", None)


def get_spatial_path(code: str) -> Path | None:
    """Return the path to the per-language spatial-word JSON vocabulary.

    ``None`` when the language registers none: it has no drawn spatial words,
    and every one of its words keeps the routing it has today.
    """
    return _facet(code, "spatial_path", None)


def get_pronouns_path(code: str) -> Path | None:
    """Return the path to the per-language personal-pronoun JSON vocabulary.

    ``None`` when the language registers none: it has no drawn pronouns, and
    every one of its words keeps the routing it has today.
    """
    return _facet(code, "pronouns_path", None)


def get_verb_chart_path(code: str) -> Path | None:
    """Return the path to the per-language verb chart JSON for the Reference tab.

    ``None`` when the language registers none: it has no chart, and the
    reference routes answer an empty page list and a 404.
    """
    return _facet(code, "verb_chart_path", None)


def get_calendar_path(code: str) -> Path | None:
    """Return the path to the per-language calendar JSON vocabulary.

    ``None`` when the language registers none: it has no drawn months or
    weekdays, and every one of its words keeps the routing it has today.
    """
    return _facet(code, "calendar_path", None)


def get_ui_catalog_path(code: str) -> Path | None:
    """Return the path to the per-language UI catalog JSON.

    ``None`` when the language registers none: the route answers an empty
    catalog and every label stays English.
    """
    return _facet(code, "ui_catalog_path", None)


def get_drill_instructions_path(code: str) -> Path | None:
    """Return the path to the per-language drill-instruction JSON, or ``None`` when the language registers none."""
    return _facet(code, "drill_instructions_path", None)


def get_ui_cards_path(code: str) -> Path | None:
    """Return the path to the per-language UI-cards TSV, or ``None`` when the language registers none."""
    return _facet(code, "ui_cards_path", None)


def get_disambig_pos_keyed(code: str) -> bool:
    """Whether *code*'s deck keys plain words by part of speech (``False`` for an unknown code)."""
    return _facet(code, "disambig_pos_keyed", False)


def get_wordfreq_lang(code: str) -> str | None:
    """Return the wordfreq lookup code for *code*, or ``None`` when the language
    has no wordfreq code (frequency ranking is disabled).
    """
    return _facet(code, "wordfreq_lang", None)


def card_surface_variants(code: str, text: str) -> list[str]:
    """Alternate accepted surface forms encoded in a card front *text*.

    A card front listing separator-delimited single-word spellings (Norwegian
    ``mot, imot``) is ONE lexical item with multiple surfaces — not a multi-word
    collocation. Returns each stripped variant when *text* is such a list, else
    ``[text]`` unchanged. The "every part is a single token" guard keeps genuine
    phrases that merely contain the separator (``hei, hvordan går det``) whole,
    and languages without a ``variant_separator`` always return ``[text]``.
    """
    sep = get_variant_separator(code)
    if not sep or sep not in text:
        return [text]
    parts = [p.strip() for p in text.split(sep)]
    parts = [p for p in parts if p]
    if len(parts) > 1 and all(len(p.split()) == 1 for p in parts) and _one_listed_word(code, parts):
        return parts
    return [text]


_SPELLING_PAIRS_CACHE: dict[Path, tuple[tuple[int, int], dict[str, str]]] = {}


def read_spelling_pairs(path: Path) -> dict[str, str]:
    """A ``variant<TAB>main<TAB>...`` table as variant -> main, casefolded.

    Comment lines (``#``) and the ``variant`` header row are skipped. Parsed once
    per file until its mtime or size changes; every caller only reads the map, so
    one dict is shared (tunatale-38ke: due-counts re-read it 1480 times).
    """
    st = path.stat()
    stamp = (st.st_mtime_ns, st.st_size)
    cached = _SPELLING_PAIRS_CACHE.get(path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    pairs = _parse_spelling_pairs(path)
    _SPELLING_PAIRS_CACHE[path] = (stamp, pairs)
    return pairs


def _parse_spelling_pairs(path: Path) -> dict[str, str]:
    pairs = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#") or line.startswith("variant\t"):
            continue
        variant, main = line.split("\t")[:2]
        pairs[variant.strip().casefold()] = main.strip().casefold()
    return pairs


def spelling_main(code: str, word: str) -> str:
    """*word*'s main spelling when *code* lists it as a variant, else *word* casefolded.

    A lesson's word looks for its card under this spelling first, so a listed
    variant (``frem``, ``sein``) finds the main card (``fram``, ``sen``) even when
    the variant has a card of its own, suspended at the merge (tunatale-fau0.2).
    """
    key = word.casefold()
    pairs_fn = _facet(code, "spelling_pairs_fn", None)
    if pairs_fn is None:
        return key
    return pairs_fn().get(key, key)


def read_same_meaning(path: Path) -> dict[str, tuple[str, ...]]:
    """A ``kept<TAB>other<TAB>note`` table as word -> partners, both ways, casefolded."""
    partners: dict[str, list[str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#") or line.startswith("kept\t"):
            continue
        kept, other = (w.strip().casefold() for w in line.split("\t")[:2])
        partners.setdefault(kept, []).append(other)
        partners.setdefault(other, []).append(kept)
    return {word: tuple(found) for word, found in partners.items()}


def same_meaning_partners(code: str, word: str) -> tuple[str, ...]:
    """The words *code* lists as meaning the same as *word*; ``()`` when none."""
    fn = _facet(code, "same_meaning_fn", None)
    return tuple(fn().get(word.casefold(), ())) if fn is not None else ()


def _one_listed_word(code: str, parts: list[str]) -> bool:
    """True when *code* lists no spelling pairs, or every part spells the same word."""
    pairs_fn = _facet(code, "variant_pairs_fn", None)
    if pairs_fn is None:
        return True
    pairs = pairs_fn()
    known = set(pairs) | set(pairs.values())
    folded = [p.casefold() for p in parts]
    return all(p in known for p in folded) and len({pairs.get(p, p) for p in folded}) == 1


def get_morphology_profile(code: str) -> str | None:
    """The morphology-drill profile for *code* (e.g. ``"slavic"`` for the case/dual
    tagging block injected into the story prompt), or ``None`` when the language gets
    no morphology block. Unknown codes → ``None``.
    """
    return _facet(code, "morphology_profile", None)


def get_a1_morphology(code: str) -> A1Morphology | None:
    """Return the language's A1 morphology bundle, or ``None`` when it registers none.

    ``None`` means the A1-morphology call sites keep the default (Slovene-shaped)
    vocabulary — never a guess. Unknown codes → ``None``.
    """
    return _facet(code, "a1_morphology", None)


def get_lexicon(code: str) -> PronunciationLexicon | None:
    """Return *code*'s pronunciation lexicon, or ``None`` when it has none.

    ``None`` is the honest answer for a language with no lexicon (``en``,
    ``sl``, an unknown code): callers keep TTS's native pronunciation rather
    than inventing a fallback. A lexicon that exists but is not BUILT (its data
    artifact missing) is a different situation — the plugin's factory raises
    loudly at first use instead of pretending the word is absent.
    """
    discover()
    config = _CONFIGS.get(code)
    if config is None or config.lexicon_factory is None:
        return None
    return config.lexicon_factory()


def get_frequency_table_path(code: str) -> Path | None:
    """Return *code*'s shipped corpus-frequency table, or ``None`` when it has none."""
    return _facet(code, "frequency_table_path", None)


def zipf_for(code: str) -> Callable[[str], float] | None:
    """Return a word → zipf-frequency callable for *code*.

    wordfreq when the language has a ``wordfreq_lang``; otherwise the plugin's
    shipped ``frequency_table_path`` (same zipf scale); ``None`` when it has
    neither — callers fall back to occurrence-count ranking. Both imports live
    inside this function (no module-level side effects per repo convention), so
    a language that never ranks pays no import cost.
    """
    wordfreq_lang = get_wordfreq_lang(code)
    if wordfreq_lang is None:
        table_path = get_frequency_table_path(code)
        if table_path is None:
            return None
        from app.srs.frequency_table import load_frequency_table

        return load_frequency_table(table_path).zipf
    import wordfreq

    return lambda word: wordfreq.zipf_frequency(word, wordfreq_lang)


def surface_zipf_for(code: str) -> Callable[[str], float] | None:
    """Return a written form → zipf-frequency callable for *code*, or ``None``.

    :func:`zipf_for` answers for a lemma; this answers for a word as it is written.
    wordfreq counts written forms, so a language with a ``wordfreq_lang`` gets it;
    otherwise the plugin's ``surface_frequency_path``.
    """
    wordfreq_lang = get_wordfreq_lang(code)
    if wordfreq_lang is not None:
        import wordfreq

        return lambda word: wordfreq.zipf_frequency(word, wordfreq_lang)
    path = _facet(code, "surface_frequency_path", None)
    if path is None:
        return None
    from app.srs.frequency_table import load_frequency_table

    return load_frequency_table(path).zipf


def english_line_refused(code: str) -> Mapping[str, str]:
    """*code*'s words an English line may not say unmarked, each with what to write instead."""
    return _facet(code, "english_line_refused", {})


def cloze_answer_spelling(code: str, text: str) -> str:
    """The ONE spelling a cloze of card front *text* blanks and expects.

    A variant-pair front (``fra, ifra``) is one word wearing two spellings, and
    a cloze needs one answer: the more common, by ``zipf_for`` (the user's call,
    2026-09-25, tunatale-i0x6). Ties and a language with no frequency source
    keep the card's first spelling. Anything that is not a variant pair is its
    own answer, unchanged.
    """
    variants = card_surface_variants(code, text)
    if len(variants) == 1:
        return text
    zipf = zipf_for(code)
    if zipf is None:
        return variants[0]
    return max(variants, key=zipf)


def get_lemma_table_path(code: str) -> Path | None:
    """Return *code*'s shipped lemma-table extract, or ``None`` when it has none."""
    return _facet(code, "lemma_table_path", None)


def get_built_data(code: str) -> tuple[BuiltData | BuiltPayload, ...]:
    """Return *code*'s built data artifacts; ``()`` for a language with none."""
    return _facet(code, "built_data", ())


def all_built_data() -> list[BuiltData | BuiltPayload]:
    """Every registered language's built data artifacts, in registration order."""
    discover()
    return [art for c in _CONFIGS.values() for art in c.built_data]


def all_lemma_table_paths() -> list[Path]:
    """Every registered language's lemma-table extract, in registration order."""
    discover()
    return [c.lemma_table_path for c in _CONFIGS.values() if c.lemma_table_path is not None]


def get_phoneme_planner(code: str) -> PhonemePlanner | None:
    """Return *code*'s phrase planner, or ``None`` when it has none.

    ``None`` is the correct answer for languages without a planner (``en``,
    ``sl``, an unknown code): callers pass ``phonemes=None`` to TTS for plain
    synthesis.
    """
    discover()
    config = _CONFIGS.get(code)
    if config is None or config.phoneme_planner_factory is None:
        return None
    return config.phoneme_planner_factory()


@dataclass(frozen=True)
class LanguageContext:
    """Resolved per-language wiring for a single sync/render operation.

    Bundles the runtime, mode-dependent facets (``db_url`` / ``deck_name`` /
    ``target_language`` — which differ between single-language mode and
    ``settings.database_urls`` multi-language mode) with the static registry facets
    (``language``, ``preprocessor_factory``, ``lemmatizer_type``, ``vocab_notetype``).
    One object threads a language's identity end-to-end so a caller no longer
    re-derives each facet with a separate ad-hoc lookup (the pattern the old
    ``_tt_settings`` embodied — architectural weakness #4).

    ``db_url`` is the RAW registry/settings value; a caller needing a
    CWD-independent path (the sync adapter) absolutizes it itself — keeping this
    module free of filesystem-anchoring concerns.

    The deck is EITHER ``deck_id`` (a registry language; its current name is
    looked up once the collection is open) OR ``deck_name`` (the singular
    ``settings.anki_deck_name`` fallback). Exactly one is set.
    """

    code: str | None
    db_url: str
    deck_name: str | None
    target_language: str
    deck_id: int | None = None
    language: Language | None = None
    preprocessor_factory: type[TextPreprocessor] | None = None
    lemmatizer_type: str = "lowercase"
    vocab_notetype: VocabNotetype | None = None


def resolve_language_context(code: str | None, settings: Settings) -> LanguageContext:
    """Resolve the full per-language wiring for *code* against *settings*.

    Mirrors the sync path's rule exactly (the former ``_tt_settings`` body): when
    *code* names a configured multi-language (a truthy ``settings.database_urls``
    entry), use that db, the registry deck, and ``target_language = code``.
    Otherwise — ``None`` (the CLI path), an unconfigured code, or single-language
    mode — fall back to the singular ``settings`` defaults unchanged. Static
    registry facets are attached whenever *code* is a known language, else
    ``None`` / the ``lowercase`` default.
    """
    discover()
    config = _CONFIGS.get(code) if code else None
    configured_db = settings.database_urls.get(code) if code else None
    deck_id: int | None = None
    deck_name: str | None = None
    if configured_db:
        db_url, deck_id, target_language = configured_db, get_deck_id(code), code
    else:
        db_url = settings.database_url
        deck_name = settings.anki_deck_name
        target_language = settings.target_language
    return LanguageContext(
        code=code,
        db_url=db_url,
        deck_name=deck_name,
        deck_id=deck_id,
        target_language=target_language,
        language=config.language if config else None,
        preprocessor_factory=config.preprocessor_factory if config else None,
        lemmatizer_type=config.lemmatizer_type if config else "lowercase",
        vocab_notetype=config.vocab_notetype if config else None,
    )


def resolve_db_path(code: str | None, settings: Settings) -> Path:
    """Filesystem path of the TT database for *code*.

    The sanctioned way to answer "which db does this language use?". Callers
    that hand-roll it as ``settings.database_url.removeprefix("sqlite:///")``
    get the SINGULAR setting instead — one fixed language regardless of *code* —
    and the failure is silent: a query filtered by ``language_code`` simply
    matches nothing. That is how ``grave_ignored_lemma_cards --language no``
    reported "Nothing to grave" for a month while reading the Slovene db.
    ``scripts/check_singular_database_url.py`` fails the gate on that shape.
    """
    return Path(resolve_language_context(code, settings).db_url.removeprefix("sqlite:///"))
