"""Lemmatizer protocol and default implementation."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, fields
from functools import cache
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from app.srs.database import SRSDatabase

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TokenAnalysis:
    """Result of analyzing a single token in sentence context."""

    surface: str = ""
    lemma: str = ""
    upos: str = ""
    case: str = ""
    number: str = ""
    person: str = ""
    gender: str = ""
    definite: str = ""
    tense: str = ""
    verbform: str = ""
    #: The marker a joined word dropped (Cebuano ``kog`` reads as ``ko``, marker ``og``;
    #: tunatale-u8nz.37). Only a lemma table that names it sets it; a model never does.
    marker: str = ""


@runtime_checkable
class Lemmatizer(Protocol):
    """Reduces a word to its canonical base form."""

    def lemmatize(self, word: str, language_code: str) -> str: ...

    def analyze(self, word: str, language_code: str) -> tuple[str, str, str]:
        """Return ``(lemma, case, number)`` for an inflected word.

        Returns empty strings for case/number when the language or token
        is not inflected (the default implementation returns
        ``(word.lower(), "", "")``).
        """

    def analyze_sentence(self, sentence: str, language_code: str) -> list[TokenAnalysis]:
        """Analyze every token in *sentence*, returning a list of TokenAnalysis.

        The default implementation splits on whitespace and runs ``analyze()``
        per token. Language-specific subclasses should override with a
        full NLP pipeline for sentence-context-aware analysis.
        """


class LowercaseLemmatizer:
    """Simple lemmatizer that lowercases the word.

    Language-agnostic default. Replace with a language-specific lemmatizer
    (e.g. classla for Slovene) for proper conjugation/declension collapsing.
    """

    _cache_version: str = ""

    def lemmatize(self, word: str, language_code: str) -> str:
        return word.lower()

    def analyze(self, word: str, language_code: str) -> tuple[str, str, str]:
        return word.lower(), "", ""

    def analyze_sentence(self, sentence: str, language_code: str) -> list[TokenAnalysis]:
        tokens = sentence.split()
        return [
            TokenAnalysis(surface=t, lemma=t.lower(), upos="", case="", number="", person="", gender="") for t in tokens
        ]


# ── Stanza-family morphological analyzers (classla / stanza, opt-in) ──────────

# TT language codes → Stanza model codes. Stanza's codes mostly match TT's, except
# Norwegian: TT stores "no" (the macrolanguage) but Stanza ships separate Bokmål
# ("nb") and Nynorsk ("nn") models. The user's content is Bokmål, so "no" → "nb".
# Codes not listed pass through unchanged (Stanza uses ISO codes for most langs).
_STANZA_LANG_CODES: dict[str, str] = {
    "no": "nb",
    "nb": "nb",
    "nn": "nn",
}


class _StanzaFamilyLemmatizer:  # pragma: no cover — requires PyTorch pipeline; opt-in only
    """Shared sentence-aware lemmatizer logic for the Stanza family.

    CLASSLA is a fork of Stanford Stanza, so both expose the identical document
    API — ``doc.sentences[i].words[j]`` with ``.lemma`` / ``.upos`` / ``.feats`` in
    the Universal Dependencies scheme — and ``_parse_morphology`` / ``_parse_person``
    apply unchanged to both. Subclasses supply only the package name (for
    cache-version keying) and the ``_ensure_pipeline`` builder.

    Not imported in CI — instantiate only when the user explicitly opts in via
    config (``lemmatizer_type="classla"|"stanza"``) with the model downloaded.
    """

    _package_name: str = ""

    def __init__(self, language_code: str) -> None:
        self._language_code = language_code
        self._nlp: object | None = None
        # Resolve the persistent-cache version eagerly (the package version is
        # available without loading the ~15s model). Callers read this via
        # model_version_for() *before* the first analyze; computing it lazily in
        # _ensure_pipeline would leave it "" until the model loaded, defeating the
        # startup warmup and the first post-restart request's cache lookup.
        from importlib.metadata import PackageNotFoundError
        from importlib.metadata import version as _pkg_ver

        try:
            self._cache_version: str = _pkg_ver(self._package_name)
        except PackageNotFoundError:
            self._cache_version = f"{self._package_name}-unknown"
        # Lesson text is stable across requests; cache analyses by sentence so the
        # transcript endpoint doesn't re-run the NLP pipeline on every state-change
        # refetch (~3.6s → DB-only once warmed). Keyed by exact text, so edited
        # sentences re-analyze. Bounded by the user's distinct lesson sentences.
        self._sentence_cache: dict[str, list[TokenAnalysis]] = {}

    def _ensure_pipeline(self) -> object:
        raise NotImplementedError  # subclass builds the language-specific pipeline

    def lemmatize(self, word: str, language_code: str) -> str:
        if language_code != self._language_code:
            return word.lower()
        nlp = self._ensure_pipeline()
        doc = nlp(word)
        try:
            return doc.sentences[0].words[0].lemma or word.lower()
        except IndexError, AttributeError:
            return word.lower()

    def analyze(self, word: str, language_code: str) -> tuple[str, str, str]:
        if language_code != self._language_code:
            return word.lower(), "", ""
        nlp = self._ensure_pipeline()
        doc = nlp(word)
        try:
            token = doc.sentences[0].words[0]
            lemma = token.lemma or word.lower()
            feats = token.feats or ""
            case, number, _gender, _definite, _tense, _verbform = _parse_morphology(feats)
            return lemma, case, number
        except IndexError, AttributeError:
            return word.lower(), "", ""

    def analyze_sentence(self, sentence: str, language_code: str) -> list[TokenAnalysis]:
        if language_code != self._language_code:
            return [
                TokenAnalysis(surface=t, lemma=t.lower(), upos="", case="", number="", person="", gender="")
                for t in sentence.split()
            ]
        cached = self._sentence_cache.get(sentence)
        if cached is not None:
            return cached
        nlp = self._ensure_pipeline()
        doc = nlp(sentence)
        results: list[TokenAnalysis] = []
        for sent in doc.sentences:
            for token in sent.words:
                feats = token.feats or ""
                case, number, gender, definite, tense, verbform = _parse_morphology(feats)
                person = _parse_person(feats)
                results.append(
                    TokenAnalysis(
                        surface=token.text,
                        lemma=token.lemma or token.text.lower(),
                        upos=token.upos or "",
                        case=case,
                        number=number,
                        person=person,
                        gender=gender,
                        definite=definite,
                        tense=tense,
                        verbform=verbform,
                    )
                )
        self._sentence_cache[sentence] = results
        return results


class ClasslaLemmatizer(_StanzaFamilyLemmatizer):  # pragma: no cover — requires classla/PyTorch; opt-in only
    """Slovene lemmatizer backed by CLASSLA-Stanza.

    Requires ``classla`` (PyTorch-based pipeline for South Slavic languages).
    Not imported in CI — instantiate only when the user explicitly opts in
    via config (lemmatizer_type="classla") and has the model downloaded.

    Usage::

        lem = ClasslaLemmatizer()
        lem.analyze("mize", "sl")  # → ("miza", "Gen", "Sing")
        lem.lemmatize("mize", "sl")  # → "miza"
    """

    _package_name = "classla"

    def __init__(self, language_code: str = "sl") -> None:
        super().__init__(language_code)

    def _ensure_pipeline(self) -> object:
        if self._nlp is None:
            import classla

            # Models must already be present under CLASSLA_RESOURCES_DIR (default
            # ~/classla_resources); run `classla.download(self._language_code)`
            # once if missing. Pipeline does not reliably auto-fetch across versions.
            self._nlp = classla.Pipeline(
                self._language_code,
                processors="tokenize,pos,lemma",
            )
        return self._nlp


class StanzaLemmatizer(_StanzaFamilyLemmatizer):  # pragma: no cover — requires stanza/PyTorch; opt-in only
    """Sentence-aware lemmatizer backed by Stanford Stanza.

    Stanza is the upstream project CLASSLA forks; it ships UD models for many
    languages CLASSLA lacks, notably Norwegian Bokmål (``nb``) / Nynorsk (``nn``).
    Used for Norwegian the way ClasslaLemmatizer is used for Slovene — so
    ``tenker``→``tenke``, ``vil``→``ville``, ``kan``→``kunne`` collapse onto one
    lemma card instead of spawning a separate card per inflected surface.

    TT language codes are mapped to Stanza's (``no`` → ``nb``). Not imported in
    CI — instantiate only when the user opts in (lemmatizer_type="stanza") and has
    run ``stanza.download("nb")``.

    Usage::

        lem = StanzaLemmatizer("no")
        lem.lemmatize("tenker", "no")  # → "tenke"
    """

    _package_name = "stanza"

    def __init__(self, language_code: str = "no") -> None:
        super().__init__(language_code)
        self._stanza_code = _STANZA_LANG_CODES.get(language_code, language_code)

    def _ensure_pipeline(self) -> object:
        if self._nlp is None:
            import stanza

            # Models must already be present in Stanza's default cache (macOS:
            # ~/Library/Caches/stanza/<ver>); run `stanza.download(self._stanza_code)`
            # once if missing. download_method=None disables Stanza's per-construct
            # network update check (mirrors classla's pre-downloaded contract);
            # verbose=False silences per-load logging.
            self._nlp = stanza.Pipeline(
                lang=self._stanza_code,
                processors="tokenize,pos,lemma",
                download_method=None,
                verbose=False,
            )
        return self._nlp


def _parse_morphology(feats: str) -> tuple[str, str, str, str, str, str]:
    """Extract ``(Case, Number, Gender, Definite, Tense, VerbForm)`` from a UD FEATS string.

    Example: ``Case=Gen|Gender=Fem|Number=Sing`` → ``("Gen", "Sing", "Fem", "", "", "")``.
    Example: ``Definite=Def|Number=Sing`` → ``("", "Sing", "", "Def", "", "")``.
    Returns all-empty strings when no recognized feature is present.
    """
    case = ""
    number = ""
    gender = ""
    definite = ""
    tense = ""
    verbform = ""
    for part in feats.split("|"):
        part = part.strip()
        if part.startswith("Case="):
            case = part.removeprefix("Case=")
        elif part.startswith("Number="):
            number = part.removeprefix("Number=")
        elif part.startswith("Gender="):
            gender = part.removeprefix("Gender=")
        elif part.startswith("Definite="):
            definite = part.removeprefix("Definite=")
        elif part.startswith("Tense="):
            tense = part.removeprefix("Tense=")
        elif part.startswith("VerbForm="):
            verbform = part.removeprefix("VerbForm=")
    return case, number, gender, definite, tense, verbform


def _parse_person(feats: str) -> str:
    """Extract ``Person`` from a UD FEATS string.

    Returns ``""`` when absent.
    """
    for part in feats.split("|"):
        part = part.strip()
        if part.startswith("Person="):
            return part.removeprefix("Person=")
    return ""


# ── Factory ────────────────────────────────────────────────────────────────


@cache
def get_lemmatizer(language_code: str) -> Lemmatizer:
    """Return a cached lemmatizer for *language_code*.

    The engine is a **property of the language** (``app.languages.get_lemmatizer_type``):
    ``classla`` for Slovene, ``stanza`` for Norwegian, ``table`` for Tagalog —
    a language whose OWN engine is the torch-free table is served from it under
    any non-``lowercase`` setting, because it has no model to prefer —
    ``lowercase`` otherwise.
    ``settings.lemmatizer_type == "table"`` builds the language's torch-free lemma
    table instead (production; see ``app.srs.lemma_table``).
    ``settings.lemmatizer_type == "lowercase"`` (the default, and the test/CI pin)
    is a global off-switch — every language gets ``LowercaseLemmatizer`` so analysis
    stays deterministic without the heavy PyTorch deps. **Any other value** opts in
    and the per-language engine is built, falling back to ``LowercaseLemmatizer``
    with a logged warning when the engine's package is not importable.

    Cached per ``language_code`` (``functools.cache``) so multi-language mode
    (``settings.database_urls``, one process serving both languages) gives each
    language its own engine: a Norwegian request is never analyzed by the Slovene
    model. The lemmatizer's own methods short-circuit to lowercase for any code
    other than the one it was built for, so the *code passed to the methods must
    match the code passed here* — callers resolve from the content's
    ``language_code`` (lesson / body), not a global default.
    """
    from app.config import settings
    from app.languages import get_lemmatizer_type

    # Global off-switch: keep every language on the deterministic lowercase engine
    # (the CI/test default, and the single flag a deployment flips to disable the
    # heavy NLP pipelines everywhere).
    if settings.lemmatizer_type == "lowercase":
        return LowercaseLemmatizer()

    # Torch-free production engine: the language's shipped lemma table, which
    # reproduces its real model (app.srs.lemma_table). Languages without a table
    # stay lowercase — never the heavy model, which this setting exists to avoid.
    if settings.lemmatizer_type == "table":
        from app.languages import get_lemma_table_path
        from app.srs.lemma_table import TableLemmatizer

        table_path = get_lemma_table_path(language_code)
        return TableLemmatizer(language_code, table_path) if table_path else LowercaseLemmatizer()

    # A language whose OWN engine is "table" has no sentence model to prefer, so
    # it is served from its table under any non-lowercase setting (production's
    # "table" and a laptop's opt-in value alike). Without a table path →
    # LowercaseLemmatizer, mirroring the "table"-setting branch above.
    if get_lemmatizer_type(language_code) == "table":
        from app.languages import get_lemma_table_path
        from app.srs.lemma_table import TableLemmatizer

        table_path = get_lemma_table_path(language_code)
        return TableLemmatizer(language_code, table_path) if table_path else LowercaseLemmatizer()

    engine = get_lemmatizer_type(language_code)
    if engine == "classla":
        try:
            import classla  # noqa: F401 — check importability at factory time

            return ClasslaLemmatizer(language_code)
        except ImportError:
            _logger.warning(
                "classla not installed; falling back to LowercaseLemmatizer for %s. "
                "It's in the default `slovene` dependency-group — a plain "
                "`uv sync` installs and keeps it (only `--no-group slovene` / "
                "`--only-group` prunes it). Then run `classla.download('sl')` once. "
                "See docs/walkthrough.md §8.2.",
                language_code,
            )
    elif engine == "stanza":
        try:
            import stanza  # noqa: F401 — check importability at factory time

            return StanzaLemmatizer(language_code)
        except ImportError:
            _logger.warning(
                "stanza not installed; falling back to LowercaseLemmatizer for %s. "
                "It's in the default `norwegian` dependency-group — a plain "
                "`uv sync` installs and keeps it (only `--no-group norwegian` / "
                "`--only-group` prunes it). Then download the model once — "
                '`uv run python -c "import stanza; '
                "stanza.download('nb')\"`. See docs/walkthrough.md §8.2.",
                language_code,
            )
    return LowercaseLemmatizer()


# ── Persistent analysis cache ─────────────────────────────────────────────

# Bumped whenever TokenAnalysis grows/shrinks a field: the analysis rows are
# stored as JSON and _deserialize_analyses defaults missing keys to "" — so a
# row cached under an older shape would silently replay empty values for the new
# fields unless the cache key changes. The rev rides on the model version, which
# is already part of the (sentence, language_code, model_version) cache key.
_ANALYSIS_SCHEMA_REV = "f3"
#: Earlier revisions whose rows a real model still answers exactly: f3 added only
#: ``marker``, which no model sets, so a model's f2 row is its f3 row
#: (tunatale-u8nz.37). A table's own rows are keyed on its own version, never these.
_MARKER_FREE_SCHEMA_REVS = ("f2",)


#: Sentence punctuation a one-word card may carry (Pimsleur's "Kumusta?",
#: "Salamat!"). Hyphens and apostrophes are part of words and stay.
_HEADWORD_PUNCTUATION = '?!.,;:\u2026"\u00bf\u00a1'


def headword_lemma(word: str, language_code: str) -> str:
    """The lemma a single-word card imported from Anki is keyed on.

    A language whose own engine is its lemma table (``get_lemmatizer_type ==
    "table"``, i.e. Tagalog) is keyed on the root the table gives, with sentence
    punctuation stripped first: Pimsleur's ``kumain`` must key on ``kain``, or
    every card TT later mints for the same verb misses the imported one
    (tunatale-w4m7.8). Every other language keeps ``word.lower()``, exactly as
    the importers always did — no re-lemmatization of existing rows.
    """
    from app.languages import get_lemmatizer_type

    if get_lemmatizer_type(language_code) != "table":
        return word.lower()
    bare = word.strip(_HEADWORD_PUNCTUATION) or word
    return get_lemmatizer(language_code).lemmatize(bare, language_code)


def model_version_for(lemmatizer: Lemmatizer) -> str:
    """Return a version string for keying the sentence-analysis cache.

    Expensive lemmatizers (``ClasslaLemmatizer``) set ``_cache_version`` to the
    package version so a model upgrade invalidates stale rows. The analysis
    schema revision is appended so a TokenAnalysis shape change also
    invalidates rows. Cheap lemmatizers return ``""`` and skip the DB
    round-trip (and the suffix, so ``""`` stays ``""``).
    """
    base = getattr(lemmatizer, "_cache_version", "")
    return f"{base}+{_ANALYSIS_SCHEMA_REV}" if base else ""


def _serialize_analyses(analyses: list[TokenAnalysis]) -> str:
    return json.dumps([asdict(a) for a in analyses], ensure_ascii=False)


def _deserialize_analyses(data: str) -> list[TokenAnalysis]:
    return [TokenAnalysis(**{f.name: d.get(f.name, "") for f in fields(TokenAnalysis)}) for d in json.loads(data)]


def analyze_sentence_cached(
    db: SRSDatabase | None,
    lemmatizer: Lemmatizer,
    sentence: str,
    language_code: str,
    model_version: str = "",
) -> list[TokenAnalysis]:
    """Persistent sentence-analysis cache with on-demand compute.

    When *db* and a non-empty *model_version* are provided, looks up
    ``(sentence, language_code, model_version)`` in the DB. On miss, runs
    ``lemmatizer.analyze_sentence`` and persists the result. Skips the DB entirely for
    cheap lemmatizers (empty *model_version*).
    """
    if db is None or not model_version:
        return lemmatizer.analyze_sentence(sentence, language_code)
    cached = db.get_sentence_analysis(sentence, language_code, model_version)
    if cached is not None:
        return _deserialize_analyses(cached)
    # A table engine (app.srs.lemma_table) reproduces a real model; rows that
    # model cached are exact, so they win over computing. Read-only: they stay
    # under the model's own key.
    for compatible in getattr(lemmatizer, "compatible_cache_versions", ()):
        cached = db.get_sentence_analysis(sentence, language_code, compatible)
        if cached is not None:
            return _deserialize_analyses(cached)
    analyses = lemmatizer.analyze_sentence(sentence, language_code)
    db.set_sentence_analysis(sentence, language_code, model_version, _serialize_analyses(analyses))
    return analyses


# ── Sentence-context surface lemmatization ────────────────────────────────


def lemmatize_surfaces_in_context(
    surfaces: list[str],
    sentence: str,
    lemmatizer: Lemmatizer,
    language_code: str,
    db: SRSDatabase | None = None,
    model_version: str = "",
) -> list[str]:
    """Lemmatize each surface using its *sentence* context, with a single-word fallback.

    Slovene lemmas are POS-dependent: classla reads the bare token ``dobro`` as the
    adverb (lemma ``dobro``) and bare ``hotel`` as the verb ``hoteti`` — but ``dobro``
    in *"Vse je dobro"* as the adjective (lemma ``dober``) and ``hotel`` in *"To je
    hotel"* as the noun. Lemmatizing tokens in isolation therefore mis-keys them and
    they never match the dictionary-form cards in the DB. We instead analyze the whole
    *sentence* once and map each *surface* to its in-context lemma, falling back to
    single-word ``lemmatize`` when a surface isn't found in the analysis (tokenization
    or punctuation mismatch).

    For ``LowercaseLemmatizer`` ``analyze_sentence`` is a per-token lowercasing, so the
    result is identical to the old single-word path — this change is a no-op for the
    default lemmatizer and only sharpens the real (classla) engine.

    Lemmas are lowercased to match the card keyspace (``import_seed`` stores
    ``lemma = front.lower()``). classla capitalizes proper-noun lemmas
    (``Ženeve`` → ``Ženeva``), which would otherwise miss the lowercase
    ``ženeva`` card on a case-sensitive ``lemma =`` lookup.

    When *db* and *model_version* are provided the sentence analysis is routed through
    the persistent ``lemma_analysis_cache`` table so the result survives restarts.
    """
    # Each surface takes the analysis token at ITS position (``align_analyses``), so
    # one spelling read two ways in a line ('Nay, wala nay bugas.') keeps both
    # readings (tunatale-xe2y).
    return [
        lemma
        for lemma, _marker in analyze_surfaces_in_context(
            surfaces, sentence, lemmatizer, language_code, db=db, model_version=model_version
        )
    ]


def analyze_surfaces_in_context(
    surfaces: list[str],
    sentence: str,
    lemmatizer: Lemmatizer,
    language_code: str,
    db: SRSDatabase | None = None,
    model_version: str = "",
) -> list[tuple[str, str]]:
    """Each surface's ``(lemma, marker)`` in *sentence*, as :func:`lemmatize_surfaces_in_context` reads the lemma.

    The marker is what a joined word dropped (Cebuano ``kog``: ``("ko", "og")``,
    tunatale-u8nz.37); ``""`` for every other word, and for a surface the
    sentence's analysis lacks (its single-word fallback names none).
    """
    analysis = analyze_sentence_cached(db, lemmatizer, sentence, language_code, model_version)
    return [
        (ta.lemma.lower(), ta.marker) if ta is not None else (lemmatizer.lemmatize(surface, language_code).lower(), "")
        for surface, ta in zip(surfaces, align_analyses(surfaces, analysis), strict=True)
    ]


def align_analyses(surfaces: list[str], analysis: list[TokenAnalysis]) -> list[TokenAnalysis | None]:
    """Each surface's own token in *analysis*, by position (tunatale-xe2y).

    A table reads a spelling by its context, so one line can read it two ways
    (Cebuano ``Nay`` mother and ``nay`` the particle, or ``ni`` this and ``ni`` the
    marker). Keying the analysis by the lowercased surface gave every occurrence
    the LAST reading; this walks both lists in order instead, pairing each surface
    with the next analysis token of the same (lowercased) spelling. The analysis
    may carry tokens the surfaces lack (punctuation), which are skipped.

    A surface the walk cannot place (the tokenizations disagree) takes its
    spelling's last reading, as the old lookup did; ``None`` when no token has
    that spelling at all.
    """
    by_spelling = {ta.surface.lower(): ta for ta in analysis}
    aligned: list[TokenAnalysis | None] = []
    start = 0
    for surface in surfaces:
        key = surface.lower()
        index = next((k for k in range(start, len(analysis)) if analysis[k].surface.lower() == key), None)
        if index is None:
            aligned.append(by_spelling.get(key))
        else:
            aligned.append(analysis[index])
            start = index + 1
    return aligned
