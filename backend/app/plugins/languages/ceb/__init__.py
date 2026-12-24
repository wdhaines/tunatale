"""Cebuano language plugin."""

from functools import cache, lru_cache
from pathlib import Path

from app.cards.field_map import BackFieldSpec, NotetypeProfile
from app.cards.spatial_picture import spatial_note
from app.cards.vocab_notetype import ALSO_FIELD, CEBUANO_VOCAB
from app.languages import BuiltPayload, CourseStep, LanguageConfig, read_same_meaning, read_spelling_pairs, register
from app.models.language import NARRATOR_VOICE, Language
from app.plugins.languages.ceb.a1_morphology import CEBUANO_A1_MORPHOLOGY
from app.plugins.languages.ceb.app_labels import app_label_line
from app.plugins.languages.ceb.contractions import RIVALS
from app.plugins.languages.ceb.handbook_spelling import sound_key, strip_accents
from app.plugins.languages.ceb.joined_parts import joined_parts
from app.plugins.languages.ceb.marks import mark_word, spell_for_tts
from app.plugins.languages.ceb.modern_usage import modern_usage_note
from app.plugins.languages.ceb.phoneme_plan import card_word_final_stop, card_word_stress, create_phoneme_planner
from app.plugins.languages.ceb.preprocessor import CebuanoPreprocessor
from app.plugins.languages.ceb.short_forms import short_form_line, short_form_pairs
from app.plugins.languages.ceb.syllabify import syllabify_cebuano_word
from app.plugins.languages.ceb.take_check import take_check_config
from app.plugins.languages.ceb.wolff_cards import PAYLOAD_PATH, build_payload, payload_is_current

_DATA = Path(__file__).parent / "data"
_style_notes = (_DATA / "style.md").read_text(encoding="utf-8").strip()
# The CEFR levels in the affix chart's terms (tunatale-u8nz.35): Cebuano verbs mark reality status
# (realis begun / irrealis not begun) and trigger, not tense, so the default table's 'present
# tense' at A1 asked for something the language cannot do. Never 'focus', never 'tense' (memory
# project_affix_reference_terminology). Paced by Wolff (owner 2026-12-17): each level names only
# what Wolff's Beginning Cebuano introduces in its range, A1 = Lessons 1-5, A2 = 6-9, B1 = 10-15,
# B2 = Part Two. Wording and sources: .beads-tasks/briefs/findings-review-2026-12-16-pr588.md;
# the order is pinned by tests/test_cefr_per_language.py::WOLFF_LESSON.
_CEFR_DESCRIPTIONS = {
    "A1": (
        "Short simple sentences; agent trigger verbs only, in realis and irrealis: mo-/mi-, mag-/nag-, maN-/naN- and "
        "potential maka-/naka-; the irrealis also for habits and after gusto, mahimo, kinahanglan, dili and wala "
        "(wala siya moadto); connectors ug, pero, kay, and ug or kun for 'if, when'; nga joins a modifier or a short "
        "verb phrase to its noun"
    ),
    "A2": (
        "Simple connected sentences; adds the patient and circumstance triggers (-on/gi-, -an/gi-...-an) and their "
        "potentials (ma-, na-: nakita); the patient trigger is commoner than the agent, and the trigger follows what "
        "the sentence is about (what someone does, or what happens to someone or something); wala with the dependent "
        "form (-a, -i: wala pa nako lutoa), also the patient and circumstance imperative (lutoa, bantayi); pag- and "
        "inig- clauses meaning 'when'"
    ),
    "B1": (
        "Multi-clause sentences; adds the instrument trigger (i-), stative ma-/na- (natingala, mahadlok), paN- in the "
        "patient and circumstance triggers, the agent imperative from the bare base or pag- (dala, pagdala), causative "
        "pa-, the accidental -an/-i, and nga before a clause after verbs of saying or knowing (niingon siya nga ...)"
    ),
    "B2": "Complex sentences, nuanced register and a variety of styles, idiomatic expressions",
}

# The same ranges by lesson (tunatale-ny9k): the ``group`` of a Wolff plan day -> its level. Part
# Two (B2) is left out: we do not have the book, so how its lessons are numbered is not known.
_WOLFF_STEPS = {
    f"wolff-{n}": CourseStep("A1" if n <= 5 else "A2" if n <= 9 else "B1", f"Wolff {n}") for n in range(1, 16)
}


@cache
def _same_meaning() -> dict[str, tuple[str, ...]]:
    """``same_meaning.tsv`` as word -> partners (tunatale-fau0.2)."""
    return read_same_meaning(_DATA / "same_meaning.tsv")


@cache
def _spelling_key(word: str) -> str:
    """The converter decides e/i and o/u (Raisanen rules), so igsoon and igsuon are one word."""
    return sound_key(strip_accents(word).casefold())


def _spelling_variants() -> dict[str, str]:
    """``spelling_variants.tsv`` as variant -> main, casefolded (the card-front guard and matching)."""
    return read_spelling_pairs(_DATA / "spelling_variants.tsv")


def _wolff_note_fields(word: str, english: str, disambig: str = "") -> dict[str, str]:
    """Wolff's layers for a card, by note field name; ``{}`` when none of them apply."""
    from app.plugins.languages.ceb.wolff_cards import Miss, load_lexicon

    fields = load_lexicon().card_fields(word, english)
    layers = {} if isinstance(fields, Miss) else fields.as_note_fields()
    lines = (
        short_form_line(word, english, disambig),
        spatial_note(word, "ceb", english),
        app_label_line(word, english),
        modern_usage_note(word, english),
    )
    line = "; ".join(part for part in lines if part)
    return {**layers, ALSO_FIELD: line} if line else layers


@lru_cache(maxsize=20_000)
def _wolff_parts(word: str, english: str) -> str | None:
    """*word* glossed by its parts from Wolff (tunatale-h0q3.26), or None. Cached: the
    decoder takes ~7 ms a word, and every lesson page load rebuilds its transcript."""
    from app.plugins.languages.ceb.wolff_cards import load_lexicon

    return load_lexicon().parts_line(word, english)


@lru_cache(maxsize=4_096)
def _wolff_cloze_parts(word: str, lemma: str, english: str) -> str | None:
    """An inflection cloze's *word* by its parts, the root picked by *lemma* (tunatale-h0q3.35)."""
    from app.plugins.languages.ceb.wolff_cards import load_lexicon

    return load_lexicon().lemma_parts_line(word, lemma, english)


@lru_cache(maxsize=20_000)
def _chart_link(word: str, english: str) -> tuple[str, tuple[str, ...], str] | None:
    """*word*'s place in the verb chart (tunatale-h0q3.47), or None. Cached like the parts line."""
    from app.plugins.languages.ceb.chart_links import word_link

    return word_link(word, english)


def _chart_card_html(text: str) -> str:
    from app.plugins.languages.ceb.chart_links import card_html

    return card_html(text)


def _wolff_prefix(word: str) -> str | None:
    """*word*'s prefix when it comes off leaving the root (tunatale-lat6), or None."""
    from app.plugins.languages.ceb.wolff_cards import load_lexicon

    return load_lexicon().prefix(word)


def _preload_wolff() -> None:
    from app.plugins.languages.ceb.wolff_cards import load_lexicon

    load_lexicon()


def _wolff_gloss(word: str) -> str:
    """Wolff's short gloss for a word, or "" when its letters do not settle the entry."""
    from app.plugins.languages.ceb.wolff_cards import load_lexicon

    return load_lexicon().short_gloss(word)


register(
    "ceb",
    LanguageConfig(
        language=Language(
            code="ceb",
            name="Cebuano",
            native_name="Binisaya",
            script="latin",
            tts_locale="ceb-PH",
            tts_voice_map={
                "narrator": NARRATOR_VOICE,
                # Narration lines keep the Cebuano voice that read them before
                # the role existed (Orus, lent by male-2); only their English
                # moves to the narrator (user, 2026-09-30, tunatale-fx5n).
                "narration": "ceb-PH-OrusGemini",
                # Gemini-TTS voices (the user's decision, 2026-09-25,
                # tunatale-u8nz.1), rendered through Cloud TTS with
                # languageCode=ceb-PH by app/audio/gemini_tts.py. The id shape
                # <locale>-<Name>Gemini mirrors Azure's <locale>-<Name>Neural on
                # purpose, so the registry-wide voice invariants (the locale
                # sliced off the id) hold unchanged, and the router dispatches
                # on the suffix.
                # Cast picked by PITCH DISTANCE, the tl/nb method (tunatale-u8nz.2,
                # 2026-09-25): median F0 (Praat) of the 8-sentence Cebuano sample
                # set, gemini-2.5-flash-tts, rate 1.0:
                #   F: Leda 215.1 | Kore 209.4 | Aoede 206.5 | Despina 185.5
                #   M: Orus 139.2 | Iapetus 128.5 | Puck 109.2 | Charon 107.2
                # Kore and Charon stay (the user heard them in the voice samples).
                # The provisional second voices were near-duplicates of them,
                # Aoede at 2.9 Hz from Kore and Puck at 2.0 Hz from Charon, far
                # under the nb cast's 13.7 Hz minimum gap. Despina (23.9 Hz from
                # Kore) and Orus (32.0 Hz from Charon) are the widest pairs.
                # ⚠️ Renders vary per call, so these are one render's numbers;
                # gaps of 24-32 Hz are robust to that, a 3 Hz one was not.
                # On gemini-3.8 (tunatale-tegj.27, 2026-12-17, read only; .beads-tasks/briefs/
                # findings-tegj27-cast-pitch-38-2026-12-17.md), median of per-take medians,
                # Praat 65-450 Hz, (takes):
                #   30 Wolff 1-2 lines, shipped style: Charon 114.3 (30) | Orus 152.7 (20) |
                #     Algenib 110.6 (11) | Kore 191.1 (12) | Despina 179.0 (12)
                #   live Wolff 3 lessons: Charon 117.2 (421, drills) | Orus 141.4 (66, drills),
                #     156.8 (18, dialogue) | Gacrux 153.1 (28) | Achernar 178.2 (3) |
                #     Kore 188.7 (30) | Aoede 189.0 (38)
                # Charon and Orus still separate (24-38 Hz, three sets).
                # ⚠️ Compare voices on the SAME lines: each character's lines carry
                # their own pitch, so medians over different lines mislead.
                "female-1": "ceb-PH-KoreGemini",
                "female-2": "ceb-PH-DespinaGemini",
                "male-1": "ceb-PH-CharonGemini",
                "male-2": "ceb-PH-OrusGemini",
                # male-3 (Gamelo, Dr. Fernandez): Wolff 1 has three men, and
                # Gamelo borrowing Charon made Inting and him one voice
                # (tunatale-h0q3.4). Algenib, the owner's pick by ear on 2.5,
                # did not separate enough in the lessons, and on 3.8 he sits at
                # Charon's pitch (117.0 vs 118.0 Hz, gap 1.0, CI -9.4..11.7).
                # Re-picked on 3.8, 2026-12-17 (tunatale-tegj.20): 13 other male
                # voices on male-3's own 8 lines, one take each. Algieba is the
                # only one at least 13.7 Hz from both others with one sign on 7
                # of 8 lines: 16.0 Hz below Charon, 37.8 below Orus. By pitch
                # only, not yet by ear. Wolff 1-2 as stored still say Algenib.
                "male-3": "ceb-PH-AlgiebaGemini",
                # female-3..5 by the owner's ear, 2026-12-15 (tunatale-tegj.24),
                # on gemini-3.8 from 14 female voices on the characters' own
                # Wolff 3 lines: Wolff 3 puts Miss Wilby (Kore), Perla, Mrs.
                # Abellana and Inday in one scene. Gacrux is Abellana (low, ~166
                # Hz; Pulcherrima too masculine in some takes), Achernar Inday
                # (high, ~242 Hz; Leda the backup). Perla moved off Despina,
                # which the owner heard as too close to Kore, to Aoede (fewest
                # contraction expansions, distinct from Kore). Despina stays
                # female-2: Wolff 2's Dodong's wife speaks with it.
                "female-3": "ceb-PH-GacruxGemini",
                "female-4": "ceb-PH-AchernarGemini",
                "female-5": "ceb-PH-AoedeGemini",
                "female": "ceb-PH-KoreGemini",
                "male": "ceb-PH-CharonGemini",
            },
            # Who reads each role's English (tunatale-ucpg, the user's option 2,
            # 2026-09-29): pitch-matched Azure stand-ins for all four Gemini
            # voices, not the Gemini voices themselves, so the English bills
            # against the free Azure allowance and renders deterministically.
            # English median F0 on one dialogue line: Emma 204.1, Nancy 175.8,
            # Adam 105.9, Dustin 141.0 (vs Kore 209.4, Despina 185.5,
            # Charon 107.2, Orus 139.2 above).
            # male-1 is the exception to the pitch match (tunatale-fx5n,
            # 2026-10-01). Once narration's English moved to the narrator, the
            # user found Adam too close to him on this lesson's own lines, and
            # chose by ear from nine voices reading them. Pitch did not predict
            # it: Adam sat 10 Hz below the narrator's line and Lewis 27 above
            # (142.8 vs 115.6), but what the user heard was Adam's ACCENT
            # changing with the text, the same voice sounding southern on a
            # Norwegian lesson's English and not on this one's. Audition a
            # stand-in on the lesson's own lines, beside the voice it has to
            # differ from.
            # ⚠️ Lewis was the SECOND pick. Brandon, the first, clips short
            # one-word lines ("Why?", "Yes.", "No.": 110-150 ms of sound in
            # every request shape tried). An audition on two full sentences
            # cannot show that, so check a candidate's one-word lines too.
            tts_en_voice_map={
                "narration": NARRATOR_VOICE,
                "female-1": "en-US-EmmaMultilingualNeural",
                "female-2": "en-US-NancyMultilingualNeural",
                "male-1": "en-US-LewisMultilingualNeural",
                "male-2": "en-US-DustinMultilingualNeural",
                # The owner's pick by ear, 2026-12-07, from 13 voices on the
                # characters' own English: the deepest, as male-3's Cebuano
                # voice is among the men (Algenib then, Algieba since
                # 2026-12-17).
                "male-3": "fr-FR-RemyMultilingualNeural",
                # The owner's picks by ear, 2026-12-15 (tunatale-tegj.24), from
                # 13 voices on each character's own English beside Emma (Miss
                # Wilby's); every one voices "So long." / "I'm fine." /
                # "Good morning." with 0.6-0.9 s of speech, but that does not
                # show a clipped ONE-word line: check "Yes." too (Cora below).
                "female-3": "en-US-LolaMultilingualNeural",
                "female-4": "en-US-EvelynMultilingualNeural",
                # Perla: the owner's second pick, 2026-12-17 (tunatale-rm9p).
                # Cora, the first, clips every lone word ("Yes." 90 ms of
                # voice, against 390 for Phoebe and 480 for Emma).
                "female-5": "en-US-PhoebeMultilingualNeural",
                "female": "en-US-EmmaMultilingualNeural",
                "male": "en-US-LewisMultilingualNeural",
            },
            # Per-voice loudness gains (dB) applied at assembly, target −20.0
            # LUFS: integrated loudness of the same 8 Cebuano sentences per
            # voice (ffmpeg ebur128), 2026-09-25. Gemini renders run loud
            # (-14.0 to -18.7 LUFS), so every gain is a cut.
            # English lines resolve their gain in Language.english()'s table
            # (the renderer keys on the text's language), so the narrator has
            # no entry here.
            # Unchanged on gemini-3.8 (tunatale-tegj.6, 2026-12-23): 849 live Wolff
            # 3-4 lines sit within 1 dB of the cast's median level (-20.4) for
            # every voice: Kore -0.3 (43 lines), Despina +0.9 (11), Charon +0.8
            # (533), Orus -1.0 (150), Algieba 0.0 (24), Gacrux +0.5 (37), Achernar
            # -0.1 (3), Aoede 0.0 (48). The widest pair is Charon over Orus, 1.8.
            tts_voice_gain_db={
                "ceb-PH-KoreGemini": -6.0,
                "ceb-PH-DespinaGemini": -5.6,
                "ceb-PH-CharonGemini": -3.1,
                "ceb-PH-OrusGemini": -5.0,
                # Not on the 8-sentence set: anchored to Charon on two Wolff
                # lines both read, 2026-12-07 (-16.7 vs -17.5 LUFS). Out of the
                # cast since 2026-12-17; the stored Wolff 1-2 lessons still say
                # male-3 with him, so his gain stays.
                "ceb-PH-AlgenibGemini": -2.3,
                # The 8 audition lines of 2026-12-17 (gemini-3.8), mean LUFS
                # Charon -15.98, Orus -15.58, Algieba -15.13. Anchored to Charon
                # he is -3.95, to Orus -5.45 (their own gains are 2.5-era and sit
                # 1.5 dB apart on 3.8), so the mean; straight to -20.0 is -4.9.
                "ceb-PH-AlgiebaGemini": -4.7,
                # Not on the 8-sentence set: anchored to Kore on the 2026-12-15
                # audition lines every voice read (gemini-3.8, mean of Kore's
                # LUFS minus the voice's: Gacrux +1.05 on 4, Achernar +1.28 on
                # 4, Aoede +3.04 on 7). Cross-check on the same lines: Despina
                # comes out -6.1 / -6.6 against its 2.5-era -5.6.
                "ceb-PH-GacruxGemini": -5.0,
                "ceb-PH-AchernarGemini": -4.7,
                "ceb-PH-AoedeGemini": -3.0,
            },
        ),
        preprocessor_factory=CebuanoPreprocessor,
        deck_id=1790360755220,  # "1. Binisayâ" (was "3. Bisaya" until 2026-11-05)
        mint_deck_id=1790360755221,  # "1. Binisayâ::TunaTale"
        vocab_notetype=CEBUANO_VOCAB,
        # TT's own vocab notes store the headword as plain text, with no L2
        # markup class, so without this the reader has to GUESS which field is
        # the Cebuano. Cebuano has no letters that tell it apart from English,
        # so there is no scorer to guess with, and the first Cebuano mint (74
        # starter cards, u8nz.7) failed its sync on exactly that. TT wrote the
        # notetype, so name its fields instead.
        notetype_profiles={
            CEBUANO_VOCAB.name: NotetypeProfile(
                l2=CEBUANO_VOCAB.l2_field,
                translation="English",
                disambig="DisambigKey",
                # Wolff's dictionary in layers, as the owner chose it from the
                # mockup (layout A with layers, tunatale-h0q3.2): the Handbook
                # spelling under the word, Meaning and the verb's affixes always
                # on the back, the rest behind Details, the entry innermost.
                back_fields=(
                    BackFieldSpec("Spelling", "Spelling", "headword"),
                    BackFieldSpec(ALSO_FIELD, ALSO_FIELD, "headword"),
                    BackFieldSpec("Meaning", "Meaning", "summary"),
                    BackFieldSpec("Verb", "Verb", "summary"),
                    BackFieldSpec("Details", "Details", "details"),
                    BackFieldSpec("Dictionary entry", "Dictionary entry", "deep"),
                ),
            ),
        },
        # The same fields on a card TT mints, filled from Wolff when the card's
        # English settles the entry.
        dictionary_fields_fn=_wolff_note_fields,
        short_form_pairs_fn=short_form_pairs,
        contraction_rivals_fn=lambda: RIVALS,
        # A new card's English when the model cannot gloss it (offline, tunatale-iiwm.5).
        dictionary_gloss_fn=_wolff_gloss,
        # A lesson word glossed by its parts, for the reader's popup (tunatale-h0q3.26).
        parts_fn=_wolff_parts,
        # ...and on an inflection cloze's back, in place of the grammar hint (tunatale-h0q3.35).
        cloze_parts_fn=_wolff_cloze_parts,
        # ...and a joined word's host + marker ('unsa + -y', 'ko + -g (og)'), written by this
        # plugin's own tails (tunatale-u8nz.37; out of core since tunatale-xz8x).
        joined_parts_fn=joined_parts,
        # The reader's and the card's links into the verb chart (tunatale-h0q3.47).
        chart_link_fn=_chart_link,
        chart_card_html_fn=_chart_card_html,
        prefix_fn=_wolff_prefix,
        preload_fn=_preload_wolff,
        # ...and that dictionary, built ahead of time: in the image on the server (tunatale-ote1).
        built_data=(BuiltPayload(PAYLOAD_PATH, payload_is_current, build_payload),),
        # A card word's stress by its sense, when its reading has none (tunatale-p5ua).
        card_word_stress_fn=card_word_stress,
        # ...and its final glottal stop by its sense (review of #510, F2).
        card_word_final_stop_fn=card_word_final_stop,
        # The style guide's first job is keeping Tagalog OUT: close kin, and
        # dominant in training data (tunatale-u8nz.4). All three data files are
        # orchestrator-drafted and not yet native-checked (tunatale-u8nz.9).
        style_notes=_style_notes,
        cefr_descriptions=_CEFR_DESCRIPTIONS,
        course_steps=_WOLFF_STEPS,
        function_words_path=_DATA / "function_words.json",
        numbers_path=_DATA / "numbers.json",
        spatial_path=_DATA / "spatial.json",
        pronouns_path=_DATA / "pronouns.json",
        verb_chart_path=_DATA / "verb_chart.json",
        calendar_path=_DATA / "calendar.json",
        # Every word cites Wolff's dictionary; tests/test_ui_catalog.py checks each
        # citation against the shipped lexicon (tunatale-xqqz.2).
        ui_catalog_path=_DATA / "ui_catalog.json",
        # What the narrator says before a drill, in Cebuano (tunatale-h0q3.16).
        drill_instructions_path=_DATA / "drill_instructions.json",
        # The catalog's missing words, released 3 a day by the sync (tunatale-xqqz.4).
        ui_cards_path=_DATA / "ui_cards.tsv",
        # The Gemini drill voices are told what to say by an instruction rather
        # than by markup, and that instruction needs the fragment's IPA — which
        # is what this factory supplies (tunatale-u8nz.1). It is the FIRST
        # planner not built on a pronunciation lexicon: the reading comes off
        # the spelling, in core, with only the letter table here.
        phoneme_planner_factory=create_phoneme_planner,
        # Multi-word drill steps get a per-word IPA map too, and only here
        # (brief-ceb-phrase-ipa, 2026-09-25): plain Gemini said "ilubong ugma"
        # as "ilubong uglak", and in the user's blind A/B the reading fixed it
        # (2 of 2 right, 2 of 3 wrong without). Deliberately NOT a default — the
        # channel is the adapter's, and Tagalog's drill runs on Azure, where a
        # per-word map would wrap every word in <phoneme> and change audio
        # nobody has listened to.
        ipa_for_drill_phrases=True,
        # A comma front reads as one word only for a listed pair (tunatale-0iri).
        # Since tunatale-0rlg such a card's front is the long form and the short
        # form has its own line, but a deck may still hold a comma front.
        variant_separator=",",
        spelling_key_fn=_spelling_key,
        variant_pairs_fn=_spelling_variants,
        spelling_pairs_fn=_spelling_variants,
        same_meaning_fn=_same_meaning,
        # Enunciated lines carry the whole line's reading (tunatale-tyfk, the
        # user's ear, 2026-10-06): the voice is asked to pause after each word
        # and told how the line sounds, in one request. Per-word requests
        # "sounded American", and the reading is what the heard version had.
        ipa_for_enunciated_lines=True,
        # The natural-speed lines carry it too (tunatale-u8nz.26, the owner's
        # ear, 2026-10-12): read plain, this voice says "ugna" for "ugma" now
        # and then, and told the line's reading it did not.
        ipa_for_natural_lines=True,
        # And a card's word audio (the owner's A/B, 2026-10-19): read plain,
        # "away" came out English and "semana" as "kasemana".
        ipa_for_card_words=True,
        # Onset maximization with Cebuano phonotactics (tunatale-u8nz.6): `ng`
        # opens a syllable (pa|nga|lan) and loan clusters do too (es|kwe|la|han),
        # where the generic default cut pan|ga|lan and esk|we|la|han. The
        # phoneme planner and the breakdown both split through syllabify_word,
        # so registering it here moves both together.
        syllabifier_fn=syllabify_cebuano_word,
        # Roots first (tunatale-u8nz.5): affixed forms lemmatize to their root,
        # built from Wiktionary by scripts/build_cebuano_lemma_table.py.
        lemma_table_path=_DATA / "cebuano_lemmas.tsv.gz",
        lemmatizer_type="table",
        # wordfreq has no "ceb". Root-keyed counts from FineWeb-2's native
        # Cebuano news (tunatale-u8nz.6), built by
        # scripts/build_cebuano_frequency.py; see data/ATTRIBUTION.md.
        frequency_table_path=_DATA / "cebuano_frequency.tsv.gz",
        # The same news by written form: tells a Cebuano word in a drill's English
        # line (tunatale-h0q3.109), where 'ako' must be marked and 'to' is English.
        surface_frequency_path=_DATA / "cebuano_surface_frequency.tsv.gz",
        # English has 'may' too, so the frequencies cannot tell which one a line
        # says; a line about the Cebuano word marks it (design-drill-openings-2026-12.md).
        english_line_refused={"may": 'write "can" for the English, or mark the Cebuano word {may}'},
        # Stage 2 (tunatale-u8nz.20): an affixed form (milakaw) becomes an
        # inflection cloze on its root card once the root is in production review.
        a1_morphology=CEBUANO_A1_MORPHOLOGY,
        # A take that says a t as p or b is drawn again (tunatale-ve4p.29).
        take_check=take_check_config(),
        spelling_marks_fn=mark_word,
        # Doubled vowels split, Tuas as Tu-as, on every 3.8 request (tunatale-tegj.18).
        tts_spelling_fn=spell_for_tts,
        # Deliberately omitted until their owning beads ship:
        # - planner_example: get_planner_example picks the LOWEST-SORTING other
        #   language that supplies one, and "ceb" sorts before every other
        #   registered code. A Cebuano example would therefore silently replace
        #   the example shown to EVERY other language — and Tagalog, a close
        #   relative, would be shown Cebuano. That is exactly the
        #   planner-language contamination the selector exists to prevent.
        # - l2_scorer: nothing to score with (see notetype_profiles above); a
        #   deck the user imports will need its own profile, as Tagalog's did.
    ),
)
