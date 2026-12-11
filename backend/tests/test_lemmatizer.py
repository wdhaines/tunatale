"""Tests for the Lemmatizer protocol, implementations, and factory."""

from __future__ import annotations

import pytest

from app.srs.database import SRSDatabase
from app.srs.lemmatizer import (
    _ANALYSIS_SCHEMA_REV,
    ClasslaLemmatizer,
    LowercaseLemmatizer,
    StanzaLemmatizer,
    TokenAnalysis,
    _deserialize_analyses,
    _parse_morphology,
    _parse_person,
    _serialize_analyses,
    analyze_sentence_cached,
    get_lemmatizer,
    model_version_for,
)
from tests._helpers.lemmatizer import StubLemmatizer, assert_satisfies_lemmatizer_protocol


class TestLowercaseLemmatizer:
    def setup_method(self):
        self.lemmatizer = LowercaseLemmatizer()

    def test_lowercases_capitalized_word(self):
        assert self.lemmatizer.lemmatize("Zdravo", "sl") == "zdravo"

    def test_lowercases_all_caps(self):
        assert self.lemmatizer.lemmatize("COFFEE", "en") == "coffee"

    def test_already_lowercase_is_idempotent(self):
        assert self.lemmatizer.lemmatize("already", "en") == "already"

    def test_handles_accented_characters(self):
        assert self.lemmatizer.lemmatize("Čaj", "sl") == "čaj"

    def test_language_code_does_not_affect_result(self):
        assert self.lemmatizer.lemmatize("Word", "en") == self.lemmatizer.lemmatize("Word", "sl")

    def test_empty_string(self):
        assert self.lemmatizer.lemmatize("", "en") == ""

    def test_satisfies_lemmatizer_protocol(self):
        assert_satisfies_lemmatizer_protocol(self.lemmatizer)

    # ── analyze() tests ─────────────────────────────────────────────────

    def test_analyze_returns_lowercase_with_empty_morphology(self):
        lemma, case, number = self.lemmatizer.analyze("Miza", "sl")
        assert lemma == "miza"
        assert case == ""
        assert number == ""

    def test_analyze_empty_string(self):
        lemma, case, number = self.lemmatizer.analyze("", "en")
        assert lemma == ""
        assert case == ""
        assert number == ""

    def test_analyze_language_code_ignored(self):
        sl_result = self.lemmatizer.analyze("Mize", "sl")
        en_result = self.lemmatizer.analyze("Mize", "en")
        assert sl_result == en_result

    # ── analyze_sentence() tests ────────────────────────────────────────

    def test_analyze_sentence_splits_on_whitespace(self):
        results = self.lemmatizer.analyze_sentence("To je miza", "sl")
        assert len(results) == 3
        assert results[0] == TokenAnalysis(surface="To", lemma="to")
        assert results[1] == TokenAnalysis(surface="je", lemma="je")
        assert results[2] == TokenAnalysis(surface="miza", lemma="miza")

    def test_analyze_sentence_empty_string(self):
        results = self.lemmatizer.analyze_sentence("", "sl")
        assert results == []

    def test_analyze_sentence_single_word(self):
        results = self.lemmatizer.analyze_sentence("Miza", "sl")
        assert len(results) == 1
        assert results[0].surface == "Miza"
        assert results[0].lemma == "miza"


class TestTokenAnalysis:
    def test_frozen_dataclass(self):
        ta = TokenAnalysis(surface="hotelu", lemma="hotel", upos="NOUN", case="Loc", number="Sing")
        assert ta.surface == "hotelu"
        assert ta.lemma == "hotel"
        assert ta.upos == "NOUN"
        assert ta.case == "Loc"
        assert ta.number == "Sing"
        assert ta.person == ""
        assert ta.gender == ""
        assert ta.definite == ""
        assert ta.tense == ""
        assert ta.verbform == ""

    def test_defaults(self):
        ta = TokenAnalysis(surface="word", lemma="word")
        assert ta.upos == ""
        assert ta.case == ""
        assert ta.number == ""
        assert ta.person == ""
        assert ta.gender == ""
        assert ta.definite == ""
        assert ta.tense == ""
        assert ta.verbform == ""

    def test_surface_and_lemma_optional(self):
        """Constructions like ``TokenAnalysis(upos="VERB", person="1")`` are legal."""
        ta = TokenAnalysis(upos="VERB", person="1", number="Sing")
        assert ta.surface == ""
        assert ta.lemma == ""
        assert ta.upos == "VERB"

    def test_ud_feats_supported(self):
        """Definite/Tense/VerbForm round-trip — the Norwegian A1 feature inputs."""
        ta = TokenAnalysis(upos="NOUN", definite="Def", number="Sing")
        assert ta.definite == "Def"
        assert TokenAnalysis(upos="VERB", tense="Past", verbform="Fin").tense == "Past"
        assert TokenAnalysis(upos="VERB", verbform="Part").verbform == "Part"


class TestParseMorphology:
    def test_full_features(self):
        case, number, gender, definite, tense, verbform = _parse_morphology(
            "Case=Gen|Definite=Def|Gender=Fem|Number=Sing|Tense=Pres|VerbForm=Part"
        )
        assert case == "Gen"
        assert number == "Sing"
        assert gender == "Fem"
        assert definite == "Def"
        assert tense == "Pres"
        assert verbform == "Part"

    def test_no_case(self):
        case, number, gender, definite, tense, verbform = _parse_morphology("Gender=Masc|Number=Plur")
        assert case == ""
        assert number == "Plur"
        assert gender == "Masc"
        assert definite == ""
        assert tense == ""
        assert verbform == ""

    def test_no_number(self):
        case, number, gender, definite, tense, verbform = _parse_morphology("Case=Nom|Gender=Masc")
        assert case == "Nom"
        assert number == ""
        assert gender == "Masc"

    def test_empty_string(self):
        case, number, gender, definite, tense, verbform = _parse_morphology("")
        assert case == ""
        assert number == ""
        assert gender == ""
        assert definite == ""
        assert tense == ""
        assert verbform == ""

    def test_dual_number(self):
        case, number, gender, definite, tense, verbform = _parse_morphology("Case=Ins|Gender=Masc|Number=Dual")
        assert case == "Ins"
        assert number == "Dual"
        assert gender == "Masc"

    def test_no_gender(self):
        case, number, gender, definite, tense, verbform = _parse_morphology("Case=Nom|Number=Sing")
        assert case == "Nom"
        assert number == "Sing"
        assert gender == ""

    def test_definite_extracted(self):
        _, _, _, definite, _, _ = _parse_morphology("Definite=Ind|Number=Sing")
        assert definite == "Ind"

    def test_tense_extracted(self):
        _, _, _, _, tense, _ = _parse_morphology("Number=Sing|Tense=Past")
        assert tense == "Past"

    def test_verbform_extracted(self):
        _, _, _, _, _, verbform = _parse_morphology("VerbForm=Part|Tense=Past")
        assert verbform == "Part"


class TestParsePerson:
    def test_person_present(self):
        assert _parse_person("Person=1|Number=Sing") == "1"

    def test_person_absent(self):
        assert _parse_person("Case=Nom|Gender=Masc") == ""

    def test_empty_string(self):
        assert _parse_person("") == ""

    def test_with_case_and_number(self):
        assert _parse_person("Case=Nom|Number=Sing|Person=3") == "3"


class TestGetLemmatizer:
    def test_gate_off_is_lowercase_for_every_language(self, monkeypatch):
        """``lemmatizer_type="lowercase"`` is the global off-switch: every language
        gets ``LowercaseLemmatizer`` regardless of its registry engine."""
        from app.config import settings

        monkeypatch.setattr(settings, "lemmatizer_type", "lowercase")
        get_lemmatizer.cache_clear()
        for code in ("sl", "no", "en", "unknown"):
            assert isinstance(get_lemmatizer(code), LowercaseLemmatizer)
        get_lemmatizer.cache_clear()

    def test_classla_for_slovene_when_gate_open(self, monkeypatch):
        from app.config import settings

        # Any non-lowercase value opens the gate; the engine is chosen per language.
        monkeypatch.setattr(settings, "lemmatizer_type", "classla")
        import types

        fake_classla = types.ModuleType("classla")

        class FakePipeline:
            pass

        fake_classla.Pipeline = FakePipeline
        monkeypatch.setitem(__import__("sys").modules, "classla", fake_classla)
        get_lemmatizer.cache_clear()
        lemmatizer = get_lemmatizer("sl")
        assert isinstance(lemmatizer, ClasslaLemmatizer)
        assert lemmatizer._language_code == "sl"
        get_lemmatizer.cache_clear()

    def test_classla_import_error_falls_back(self, monkeypatch, caplog):
        from app.config import settings

        monkeypatch.setattr(settings, "lemmatizer_type", "classla")
        monkeypatch.delitem(__import__("sys").modules, "classla", raising=False)
        import builtins

        original_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "classla":
                raise ImportError("No module named classla")
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", fake_import)
        get_lemmatizer.cache_clear()
        lemmatizer = get_lemmatizer("sl")
        assert isinstance(lemmatizer, LowercaseLemmatizer)
        assert "classla not installed" in caplog.text
        get_lemmatizer.cache_clear()

    def test_stanza_for_norwegian_when_gate_open(self, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "lemmatizer_type", "stanza")
        import types

        fake_stanza = types.ModuleType("stanza")

        class FakePipeline:
            pass

        fake_stanza.Pipeline = FakePipeline
        monkeypatch.setitem(__import__("sys").modules, "stanza", fake_stanza)
        get_lemmatizer.cache_clear()
        lemmatizer = get_lemmatizer("no")
        assert isinstance(lemmatizer, StanzaLemmatizer)
        # Built for the requested language, not a process-wide default.
        assert lemmatizer._language_code == "no"
        # TT "no" maps to Stanza's Bokmål code.
        assert lemmatizer._stanza_code == "nb"
        get_lemmatizer.cache_clear()

    def test_stanza_import_error_falls_back(self, monkeypatch, caplog):
        from app.config import settings

        monkeypatch.setattr(settings, "lemmatizer_type", "stanza")
        monkeypatch.delitem(__import__("sys").modules, "stanza", raising=False)
        import builtins

        original_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "stanza":
                raise ImportError("No module named stanza")
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", fake_import)
        get_lemmatizer.cache_clear()
        lemmatizer = get_lemmatizer("no")
        assert isinstance(lemmatizer, LowercaseLemmatizer)
        assert "stanza not installed" in caplog.text
        get_lemmatizer.cache_clear()

    def test_per_language_engines_in_one_process(self, monkeypatch):
        """Guardrail (item #25): with the gate open, ``get_lemmatizer`` returns a
        DIFFERENT engine per language in the SAME process — the multi-language bug.

        A Slovene request gets classla, a Norwegian request gets stanza, and English
        (no registry engine) stays lowercase. The ``lru_cache`` is keyed per code, so
        both live side by side.
        """
        import types

        from app.config import settings

        monkeypatch.setattr(settings, "lemmatizer_type", "classla")  # any non-lowercase → gate open

        fake_classla = types.ModuleType("classla")
        fake_classla.Pipeline = type("FakePipeline", (), {})
        fake_stanza = types.ModuleType("stanza")
        fake_stanza.Pipeline = type("FakePipeline", (), {})
        monkeypatch.setitem(__import__("sys").modules, "classla", fake_classla)
        monkeypatch.setitem(__import__("sys").modules, "stanza", fake_stanza)

        get_lemmatizer.cache_clear()
        sl_lem = get_lemmatizer("sl")
        no_lem = get_lemmatizer("no")
        en_lem = get_lemmatizer("en")

        assert isinstance(sl_lem, ClasslaLemmatizer)
        assert isinstance(no_lem, StanzaLemmatizer)
        assert isinstance(en_lem, LowercaseLemmatizer)
        assert sl_lem is not no_lem
        # Cached per code: re-resolving returns the same instance.
        assert get_lemmatizer("sl") is sl_lem
        get_lemmatizer.cache_clear()


def test_stanza_lang_code_mapping():
    """TT language codes map to Stanza's model codes (``no`` → Bokmål ``nb``)."""
    from app.srs.lemmatizer import _STANZA_LANG_CODES

    assert _STANZA_LANG_CODES["no"] == "nb"
    assert _STANZA_LANG_CODES["nn"] == "nn"
    # Unknown codes pass through unchanged (Stanza uses ISO codes for most langs).
    assert StanzaLemmatizer("sl")._stanza_code == "sl"


def test_suite_pins_lowercase_lemmatizer_regardless_of_env():
    """Regression: the autouse _settings_overrides fixture pins the lemmatizer gate
    to lowercase so the suite never depends on the developer's .env lemmatizer_type
    OR on which NLP engines are installed.

    Without the pin, `lemmatizer_type=classla` in a local .env (or classla merely
    being importable) leaks into the suite and breaks lemma-sensitive
    listen/story/transcript tests (caught by a full ./test.sh run after the flag was
    set in .env). With the gate off, every language resolves to LowercaseLemmatizer."""
    from app.config import settings
    from app.srs.lemmatizer import LowercaseLemmatizer, get_lemmatizer

    assert settings.lemmatizer_type == "lowercase"
    assert isinstance(get_lemmatizer("sl"), LowercaseLemmatizer)
    assert isinstance(get_lemmatizer("no"), LowercaseLemmatizer)


@pytest.fixture(scope="session")
def classla_lemmatizer():
    """Session-scoped ClasslaLemmatizer — one pipeline load for all classla tests.

    Requires ``classla`` to be installed (``uv pip install classla``).
    """
    pytest.importorskip("classla")
    from app.srs.lemmatizer import ClasslaLemmatizer

    lem = ClasslaLemmatizer()
    # Trigger one-time lazy pipeline load so the first test doesn't pay the
    # cost as part of its own timing.
    lem.analyze_sentence("test", "sl")
    return lem


@pytest.mark.classla
class TestClasslaIntegration:
    """Opt-in tests exercising the real classla Slovene pipeline.

    These tests are gated behind ``@pytest.mark.classla`` (skipped unless
    ``--run-classla`` is passed). On top of the marker they also use
    ``pytest.importorskip("classla")`` so CI with ``--run-classla --ignore``
    stays green when classla is not installed.
    """

    def test_analyze_hotel(self, classla_lemmatizer):
        results = classla_lemmatizer.analyze_sentence("v hotelu", "sl")
        assert len(results) >= 2
        ta = results[1]
        assert ta.lemma == "hotel"
        assert ta.upos == "NOUN"

    def test_analyze_dober_from_dobro(self, classla_lemmatizer):
        # "dobro" isolated can be ADV → lemma "dobro"; in adjectival context
        # ("Je to dobro?") it's ADJ → lemma "dober".
        results = classla_lemmatizer.analyze_sentence("Je to dobro?", "sl")
        lookup = {r.surface: r for r in results}
        assert lookup["dobro"].lemma == "dober"
        assert lookup["dobro"].upos == "ADJ"

    def test_arrival_in_ljubljana_transcript(self, classla_lemmatizer):
        text = "Grem v Ljubljano. Sem v hotelu. Je to dobro? Si dober?"
        results = classla_lemmatizer.analyze_sentence(text, "sl")
        lookup = {r.surface.casefold(): r for r in results}
        assert lookup["hotelu"].lemma == "hotel"
        assert lookup["hotelu"].upos == "NOUN"
        assert lookup["sem"].lemma == "biti"
        # Copular biti tags as a verb-class POS. The exact VERB-vs-AUX split is
        # CLASSLA-model-version dependent (older models tagged the locative copula
        # "Sem v hotelu" VERB; the current one tags it AUX, like the adjectival
        # copula "Je to dobro?") and is NOT load-bearing for TT: function_words.py
        # treats VERB and AUX identically, and biti is governed by the
        # clozes_only_verbs registry regardless. The lemma is the real invariant.
        assert lookup["sem"].upos in ("VERB", "AUX")
        assert lookup["je"].lemma == "biti"
        assert lookup["je"].upos == "AUX"
        assert lookup["dobro"].lemma == "dober"
        assert lookup["dobro"].upos == "ADJ"

    def test_analyze_sentence_is_cached(self, classla_lemmatizer):
        """Re-analyzing the same sentence returns the cached list, so the
        transcript endpoint doesn't re-run the pipeline on every refetch."""
        first = classla_lemmatizer.analyze_sentence("Sem v hotelu.", "sl")
        second = classla_lemmatizer.analyze_sentence("Sem v hotelu.", "sl")
        assert second is first


@pytest.fixture(scope="session")
def stanza_lemmatizer():
    """Session-scoped StanzaLemmatizer — one pipeline load for all stanza tests.

    Requires ``stanza`` installed (in the default ``norwegian`` group, so a plain
    ``uv sync`` provides it) and the Norwegian Bokmål model downloaded
    (``uv run python -c "import stanza; stanza.download('nb')"``).
    """
    pytest.importorskip("stanza")
    from app.srs.lemmatizer import StanzaLemmatizer

    lem = StanzaLemmatizer("no")
    # Trigger one-time lazy pipeline load so the first test doesn't pay the cost.
    lem.analyze_sentence("test", "no")
    return lem


@pytest.mark.stanza
class TestStanzaIntegration:
    """Opt-in tests exercising the real Stanza Norwegian Bokmål pipeline.

    Gated behind ``@pytest.mark.stanza`` (skipped unless ``--run-stanza`` is
    passed) plus ``pytest.importorskip("stanza")`` so a run without stanza stays
    green. These are the Norwegian analogue of ``TestClasslaIntegration``.
    """

    def test_lemmatizes_present_tense_verb(self, stanza_lemmatizer):
        # "tenker" (present) → "tenke" (infinitive/lemma). This is exactly the
        # collapse the lowercase lemmatizer misses (each tense becomes its own card).
        results = stanza_lemmatizer.analyze_sentence("Jeg tenker på deg.", "no")
        lookup = {r.surface.casefold(): r for r in results}
        assert lookup["tenker"].lemma == "tenke"

    def test_lemmatizes_modal_verbs(self, stanza_lemmatizer):
        # "vil" → "ville", "kan" → "kunne" (the modals the user flagged in the SRS).
        results = stanza_lemmatizer.analyze_sentence("Jeg vil, men jeg kan ikke.", "no")
        lookup = {r.surface.casefold(): r for r in results}
        assert lookup["vil"].lemma == "ville"
        assert lookup["kan"].lemma == "kunne"

    def test_analyze_sentence_is_cached(self, stanza_lemmatizer):
        first = stanza_lemmatizer.analyze_sentence("Jeg tenker.", "no")
        second = stanza_lemmatizer.analyze_sentence("Jeg tenker.", "no")
        assert second is first

    def test_other_language_falls_back_to_lowercase(self, stanza_lemmatizer):
        # The Norwegian pipeline lowercases codes it isn't wired for, matching
        # ClasslaLemmatizer's cross-language behavior.
        assert stanza_lemmatizer.lemmatize("Tenker", "en") == "tenker"


class TestStubLemmatizer:
    def test_satisfies_protocol(self):
        assert_satisfies_lemmatizer_protocol(StubLemmatizer())

    def test_default_fallback(self):
        stub = StubLemmatizer()
        assert stub.lemmatize("unregistered", "sl") == "unregistered"

    def test_registered_lemma(self):
        stub = StubLemmatizer()
        stub.set_lemma("hotelu", "hotel")
        assert stub.lemmatize("hotelu", "sl") == "hotel"

    def test_registered_analysis(self):
        stub = StubLemmatizer()
        stub.set_analysis("hotelu", "hotel", "Loc", "Sing")
        lemma, case, number = stub.analyze("hotelu", "sl")
        assert lemma == "hotel"
        assert case == "Loc"
        assert number == "Sing"

    def test_sentence_analysis(self):
        stub = StubLemmatizer()
        analyses = [
            TokenAnalysis(surface="v", lemma="v", upos="ADP"),
            TokenAnalysis(surface="hotelu", lemma="hotel", upos="NOUN", case="Loc", number="Sing"),
        ]
        stub.set_sentence("v hotelu", analyses)
        results = stub.analyze_sentence("v hotelu", "sl")
        assert len(results) == 2
        assert results[0].lemma == "v"
        assert results[1].lemma == "hotel"

    def test_set_analysis_preserves_person(self):
        stub = StubLemmatizer()
        stub.set_analysis("sem", "biti", person="1", number="Sing", upos="AUX")
        result = stub.analyze("sem", "sl")
        assert result == ("biti", "", "Sing")

    def test_analyze_sentence_fallback_uses_analyses(self):
        stub = StubLemmatizer()
        stub.set_analysis("hotelu", "hotel", case="Loc", number="Sing", upos="NOUN", gender="Masc")
        stub.set_lemma("hotelu", "hotel")
        results = stub.analyze_sentence("v hotelu", "sl")
        assert len(results) == 2
        assert results[0].surface == "v"
        assert results[0].lemma == "v"
        assert results[0].upos == ""
        assert results[1].surface == "hotelu"
        assert results[1].lemma == "hotel"
        assert results[1].upos == "NOUN"
        assert results[1].case == "Loc"
        assert results[1].number == "Sing"
        assert results[1].gender == "Masc"

    def test_analyze_sentence_fallback_uses_lemma_without_analysis(self):
        stub = StubLemmatizer()
        stub.set_lemma("hotelu", "hotel")
        results = stub.analyze_sentence("v hotelu", "sl")
        assert results[1].lemma == "hotel"
        assert results[1].upos == ""


class TestLemmatizeSurfacesInContext:
    """The sentence-aware helper that fixes POS-ambiguous lemmas (dobro→dober)."""

    def test_context_lemma_wins_with_single_word_fallback(self):
        """In-context lemma is used when the surface is in the analysis; otherwise
        we fall back to single-word ``lemmatize`` (covers both branches)."""
        from app.srs.lemmatizer import lemmatize_surfaces_in_context

        stub = StubLemmatizer()
        # Sentence analysis resolves the adjective reading: dobro -> dober.
        stub.set_sentence(
            "Vse je dobro",
            [
                TokenAnalysis(surface="Vse", lemma="ves"),
                TokenAnalysis(surface="je", lemma="biti"),
                TokenAnalysis(surface="dobro", lemma="dober"),
            ],
        )
        # Single-word fallback would mis-key "dobro" as the adverb — context must win.
        stub.set_lemma("dobro", "dobro")
        # "neznano" is absent from the analysis → exercises the fallback branch.
        stub.set_lemma("neznano", "neznan")

        result = lemmatize_surfaces_in_context(["dobro", "neznano"], "Vse je dobro", stub, "sl")
        assert result == ["dober", "neznan"]

    def test_lowercase_lemmatizer_is_unchanged(self):
        """For the default lemmatizer the helper equals the old per-surface path."""
        from app.srs.lemmatizer import LowercaseLemmatizer, lemmatize_surfaces_in_context

        lem = LowercaseLemmatizer()
        assert lemmatize_surfaces_in_context(["Dobro", "jutro"], "Dobro jutro", lem, "sl") == ["dobro", "jutro"]

    def test_lowercases_capitalized_lemmas_to_match_keyspace(self):
        """Proper-noun lemmas come back capitalized (Ženeve→Ženeva), but the card
        keyspace is lowercase — both the context and fallback paths must lowercase."""
        from app.srs.lemmatizer import TokenAnalysis, lemmatize_surfaces_in_context

        stub = StubLemmatizer()
        stub.set_sentence("Ženeve Pariz", [TokenAnalysis(surface="Ženeve", lemma="Ženeva", upos="PROPN")])
        stub.set_lemma("Pariz", "Pariz")  # absent from the sentence analysis → fallback path

        result = lemmatize_surfaces_in_context(["Ženeve", "Pariz"], "Ženeve Pariz", stub, "sl")
        assert result == ["ženeva", "pariz"]

    def test_analyze_surfaces_in_context_gives_each_surface_its_marker(self):
        """tunatale-u8nz.37: a joined word's analysis names the marker its host dropped;
        a surface the analysis lacks falls back to its single-word lemma with none."""
        from app.srs.lemmatizer import analyze_surfaces_in_context

        stub = StubLemmatizer()
        stub.set_sentence(
            "Mopalit kog isda",
            [
                TokenAnalysis(surface="Mopalit", lemma="palit"),
                TokenAnalysis(surface="kog", lemma="ko", marker="og"),
                TokenAnalysis(surface="isda", lemma="isda"),
            ],
        )
        stub.set_lemma("Bugas", "bugas")
        got = analyze_surfaces_in_context(["Mopalit", "kog", "Bugas"], "Mopalit kog isda", stub, "no")
        assert got == [("palit", ""), ("ko", "og"), ("bugas", "")]


class TestAnalyzeSentenceCached:
    """Coverable caching wrapper: first call computes + persists, second is a hit."""

    def test_no_db_skips_cache(self):
        lem = LowercaseLemmatizer()
        result = analyze_sentence_cached(None, lem, "Dober dan", "sl", "test-v1")
        assert len(result) == 2
        assert result[0] == TokenAnalysis(surface="Dober", lemma="dober")

    def test_empty_model_version_skips_cache(self):
        lem = LowercaseLemmatizer()
        db = SRSDatabase(":memory:")
        try:
            result = analyze_sentence_cached(db, lem, "Dober dan", "sl", "")
            assert len(result) == 2
        finally:
            db.close()

    def test_first_call_persists_and_second_is_hit(self):
        """First call computes and persists; second call returns cached, not re-computed."""
        cache_db = SRSDatabase(":memory:")
        try:
            spy_db = SRSDatabase(":memory:")

            # Populate the cache via one DB
            analyze_sentence_cached(cache_db, LowercaseLemmatizer(), "Dober dan", "sl", "test-v1")

            # Verify it's in the cache DB
            cached = cache_db.get_sentence_analysis("Dober dan", "sl", "test-v1")
            assert cached is not None

            # Read back through a different DB instance with same cache data
            raw = cache_db.get_sentence_analysis("Dober dan", "sl", "test-v1")
            spy_db.set_sentence_analysis("Dober dan", "sl", "test-v1", raw)

            # Second call via spy_db (has the data) should return cached
            result = analyze_sentence_cached(spy_db, LowercaseLemmatizer(), "Dober dan", "sl", "test-v1")
            assert len(result) == 2
            assert result[0].surface == "Dober"
        finally:
            cache_db.close()
            spy_db.close()

    def test_model_version_bump_is_miss(self):
        db = SRSDatabase(":memory:")
        try:
            analyze_sentence_cached(db, LowercaseLemmatizer(), "Dober dan", "sl", "v1")
            # Different version should miss
            result = analyze_sentence_cached(db, LowercaseLemmatizer(), "Dober dan", "sl", "v2")
            assert len(result) == 2
        finally:
            db.close()

    def test_model_version_for_lowercase(self):
        assert model_version_for(LowercaseLemmatizer()) == ""

    def test_classla_cache_version_available_before_pipeline_load(self):
        """model_version_for must be non-empty *before* the ~15s pipeline loads.

        Regression guard: the warmup and the first post-restart request read the
        version pre-analysis. When _cache_version was computed lazily inside
        _ensure_pipeline it stayed "" until the model loaded, so the warmup
        early-returned and the cache lookup was skipped — silently disabling the
        whole persistent cache. Constructing the lemmatizer must not load classla
        (the version comes from package metadata, not the model).
        """
        lem = ClasslaLemmatizer()
        assert lem._nlp is None  # pipeline not loaded by construction
        assert model_version_for(lem) != ""

    def test_analysis_schema_rev_part_of_cache_key(self):
        """The persistent-cache key carries the analysis-schema revision so rows
        serialized under an older TokenAnalysis shape (missing definite/tense/
        verbform) can never be replayed as full-featured analyses."""
        assert _ANALYSIS_SCHEMA_REV == "f3"
        version = model_version_for(ClasslaLemmatizer())
        assert version != ""
        assert version.endswith(f"+{_ANALYSIS_SCHEMA_REV}")

    def test_serialize_deserialize_round_trip(self):
        analyses = [
            TokenAnalysis(surface="Dober", lemma="dober", upos="ADJ"),
            TokenAnalysis(surface="dan", lemma="dan", upos="NOUN", case="Nom", number="Sing"),
            TokenAnalysis(surface="vært", lemma="være", upos="VERB", tense="", verbform="Part"),
        ]
        data = _serialize_analyses(analyses)
        restored = _deserialize_analyses(data)
        assert restored == analyses

    def test_deserialize_old_shape_defaults_new_fields(self):
        """A row cached before the schema rev lacks definite/tense/verbform; the
        loader defaults them to "" — and the rev'd key is what keeps such rows
        from ever being used as full analyses."""
        old = (
            '[{"surface": "er", "lemma": "være", "upos": "VERB", "case": "", "number": "", "person": "", "gender": ""}]'
        )
        restored = _deserialize_analyses(old)
        assert restored == [TokenAnalysis(surface="er", lemma="være", upos="VERB")]
        assert restored[0].definite == ""
        assert restored[0].tense == ""
        assert restored[0].verbform == ""

    def test_deserialize_empty_array(self):
        assert _deserialize_analyses("[]") == []
