"""Slovene language plugin."""

from pathlib import Path

from app.cards.vocab_notetype import SLOVENE_VOCAB
from app.languages import LanguageConfig, PlannerExample, register
from app.models.language import NARRATOR_VOICE, Language
from app.plugins.languages.sl.a1_morphology import SLOVENE_A1_MORPHOLOGY
from app.plugins.languages.sl.l2_scoring import score_slovene_l2
from app.plugins.languages.sl.preprocessor import SlovenePreprocessor
from app.plugins.languages.sl.syllabify import syllabify_slovene_word

_style_notes = (Path(__file__).parent / "data" / "style.md").read_text(encoding="utf-8").strip()

register(
    "sl",
    LanguageConfig(
        language=Language(
            code="sl",
            name="Slovene",
            native_name="slovenščina",
            script="latin",
            tts_locale="sl-SI",
            tts_voice_map={
                "narrator": NARRATOR_VOICE,
                # Narration lines in the dialogue (description no character says
                # aloud) are the narrator's in BOTH languages, so they sound like
                # the titles (user, 2026-09-30, tunatale-fx5n). Davis reads the
                # L2 text under this language's <lang> tag.
                "narration": NARRATOR_VOICE,
                "female-1": "sl-SI-PetraNeural",
                # Azure serves sl-SI with exactly TWO voices, Petra and Rok, so
                # two of the four dialogue roles cannot be filled natively at
                # all: every Slovene lesson put its second woman and second man
                # in the first one's voice. These two are Multilingual Neural
                # voices speaking Slovene under a <lang xml:lang="sl-SI">
                # wrapper, chosen by measurement on 2026-09-12 (tunatale-rag.4)
                # against the native pair as controls, 15 sentences of real
                # generated lesson text:
                #   Azure STT round-trip, wrapped: every candidate 0 errors in
                #   62 words, identical to Petra and Rok. Intelligibility does
                #   not discriminate, so loudness did.
                #   Integrated LUFS vs the same-gender native (pass within 1.0):
                #     Petra -17.6 | Emma -18.1 d0.5 PASS | Seraphina -19.1 d1.5
                #     | Ava -20.0 d2.4 | Vivienne -20.3 d2.7
                #     Rok   -18.8 | Florian -19.4 d0.6 PASS | William -20.7 d1.9
                # Exactly one candidate per slot passed both gates. Dragon HD
                # (the user's ear preference) was ruled out on cost: a separate
                # billing line at $22/1M with no free allowance, and
                # nondeterministic by design, which leaves no hash-based
                # pronunciation oracle.
                # ⚠️ Petra and Rok are themselves 1.2 LUFS apart, so Slovene
                # dialogue needs loudness normalisation regardless of this
                # change — these voices sit INSIDE that existing spread.
                # Takes effect for lessons generated from here on: a stored
                # lesson blob pins a resolved voice_id per phrase. There are no
                # stored Slovene lessons today, so nothing to backfill.
                "female-2": "en-US-EmmaMultilingualNeural",
                "male-1": "sl-SI-RokNeural",
                "male-2": "de-DE-FlorianMultilingualNeural",
                "female": "sl-SI-PetraNeural",
                "male": "sl-SI-RokNeural",
            },
            # Who reads each role's English (tunatale-ucpg, 2026-09-29), the
            # Norwegian rule: Emma and Florian are Multilingual and read their
            # own (Florian with a German accent, as Giuseppe's is Italian in
            # nb); Petra and Rok speak only sl-SI and get stand-ins. Median F0
            # on 6 Slovene lines: Petra 185.7, Emma 166.9, Florian 122.5,
            # Rok 91.0. Petra -> Nancy 175.8, clear of Emma's 204.1 but below
            # her, where Petra sits above: the owner took Nancy over Amanda
            # (234.0, "a bit slow and stilted"), 2026-12-19. Rok -> Adam 105.9,
            # below Florian's English 135.1.
            tts_en_voice_map={
                "narration": NARRATOR_VOICE,
                "female-1": "en-US-NancyMultilingualNeural",
                "female-2": "en-US-EmmaMultilingualNeural",
                "male-1": "en-US-AdamMultilingualNeural",
                "male-2": "de-DE-FlorianMultilingualNeural",
                "female": "en-US-NancyMultilingualNeural",
                "male": "en-US-AdamMultilingualNeural",
            },
            # Per-voice loudness gains (dB) applied at assembly, target −20.0
            # LUFS — derived from rag.4's final comment (Petra −17.6, Rok −18.8,
            # Emma −18.1, Florian −19.4), one sentence set. Petra and Rok are
            # themselves 1.2 LUFS apart; this closes that gap while preserving
            # intra-voice dynamics.
            # English lines resolve their gain in Language.english()'s table
            # (the renderer keys on the text's language), so the narrator has
            # no entry here.
            tts_voice_gain_db={
                # The narrator reading sl narration (tunatale-fx5n), measured
                # 2026-09-30 against Emma on the same 8 lines of the e2e cassette's Ljubljana cafe story, same
                # synthesize() SSML, ebur128 mean: Davis -21.45 vs Emma -18.07 LUFS,
                # so Emma's -1.9 + (-18.07 - (-21.45)) = +1.5.
                NARRATOR_VOICE: 1.5,
                "sl-SI-PetraNeural": -2.4,
                "sl-SI-RokNeural": -1.2,
                "en-US-EmmaMultilingualNeural": -1.9,
                "de-DE-FlorianMultilingualNeural": -0.6,
            },
        ),
        preprocessor_factory=SlovenePreprocessor,
        deck_id=1,  # "3. Slovene" (was "1. Slovene"); Anki's original Default deck
        vocab_notetype=SLOVENE_VOCAB,
        l2_scorer=score_slovene_l2,
        lemmatizer_type="classla",
        morphology_profile="slavic",
        syllabifier_fn=syllabify_slovene_word,
        planner_example=PlannerExample(
            language_code="sl",
            day=5,
            title="At the bakery",
            focus="Ordering pastries and paying",
            collocations=("en kruh, prosim", "koliko stane?"),
            learning_objective="Order food and handle payment in simple exchanges.",
            story_guidance="A quick visit to a Ljubljana bakery; friendly small talk with the baker.",
        ),
        style_notes=_style_notes,
        function_words_path=Path(__file__).parent / "data" / "function_words.json",
        numbers_path=Path(__file__).parent / "data" / "numbers.json",
        spatial_path=Path(__file__).parent / "data" / "spatial.json",
        pronouns_path=Path(__file__).parent / "data" / "pronouns.json",
        calendar_path=Path(__file__).parent / "data" / "calendar.json",
        ui_catalog_path=Path(__file__).parent / "data" / "ui_catalog.json",
        # The words the labels still wait on, released 3 a day by the sync (tunatale-ka0f).
        ui_cards_path=Path(__file__).parent / "data" / "ui_cards.tsv",
        wordfreq_lang="sl",
        a1_morphology=SLOVENE_A1_MORPHOLOGY,
    ),
)
