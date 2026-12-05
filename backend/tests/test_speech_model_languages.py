"""Every speech model hears the language it listens to (owner, 2026-12-04; AGENTS.md § Key Conventions).

"Norwegian for Cebuano is a priori bad." A model that listens to a language's
audio (the slicer's aligner, a take check's consonant model, its one-word
listener) is trained on that language. A related language is allowed only where
the learner's language is under-resourced AND a side-by-side measurement on the
owner's labels shows the relative does better, and that measurement is written
here beside the exception. An unrelated language never.

Each config declares the language its model hears (ISO 639-3). For a
multilingual model the declaration IS the adapter the factory loads, so it
cannot drift from what runs; for a one-language model the table below says what
the checkpoint was trained on, so a label cannot disagree with the weights.
"""

from __future__ import annotations

import pytest

from app.languages import get_alignment, get_take_check_for_tts_locale, get_tts_locale, known_language_codes

# Each registered language, as ISO 639-3. A new language must be added here
# before its first speech model can pass.
OWN = {"sl": "slv", "no": "nob", "ceb": "ceb", "tl": "tgl", "en": "eng"}

# Checkpoints trained on one language, and that language.
ONE_LANGUAGE_MODELS = {"NbAiLab/nb-wav2vec2-300m-bokmaal": "nob"}
# Checkpoints whose language is chosen per load (an adapter): the declaration is the adapter.
MULTILINGUAL_MODELS = {"facebook/mms-1b-all"}

# Exceptions: (learner language, role, model language) -> the measurement that earned it.
# Per ROLE: a relative measured better at one question has earned nothing for another.
NEAREST_RELATIVE = {
    ("ceb", "one-word listener", "tgl"): (
        "Cebuano is under-resourced next to Tagalog. MMS-1b's Cebuano adapter was trained on Spanish-era "
        "spelling (misspells 65/117 right takes: victima, calma). 2026-12-01, owner's 22 wrong-sound takes: "
        "Tagalog adapter caught 13, Cebuano 5, Norwegian 3. For consonant swaps Cebuano's own adapter measured "
        "better (2026-12-04, tunatale-f9bp), so this is the listener's alone."
    ),
}


def _speech_models(code: str) -> list[tuple[str, str, str]]:
    """(role, model id, declared language) for every model *code* registers."""
    found = []
    alignment = get_alignment(code)
    if alignment is not None:
        found.append(("aligner", alignment.model_id, alignment.model_language))
    locale = get_tts_locale(code)
    check = get_take_check_for_tts_locale(locale) if locale else None
    if check is not None:
        found.append(("consonant check", check.model_id, check.model_language))
        if check.listener_id is not None:
            found.append(("one-word listener", check.listener_id, check.listener_language))
    return found


@pytest.mark.parametrize("code", sorted(known_language_codes()))
def test_every_speech_model_hears_the_language_or_a_measured_nearest_relative(code):
    assert code in OWN, f"add {code!r} to OWN (its ISO 639-3 code) before it registers a speech model"
    for role, model_id, language in _speech_models(code):
        if model_id in ONE_LANGUAGE_MODELS:
            assert language == ONE_LANGUAGE_MODELS[model_id], (
                f"{code} {role}: {model_id} is trained on {ONE_LANGUAGE_MODELS[model_id]}, declared {language}"
            )
        else:
            assert model_id in MULTILINGUAL_MODELS, f"{code} {role}: say what language {model_id} is trained on"
        assert language == OWN[code] or (code, role, language) in NEAREST_RELATIVE, (
            f"{code} {role} hears {language}: use a {OWN[code]} model, or measure a nearest relative "
            "against the owner's labels and record it in NEAREST_RELATIVE"
        )


def test_cebuano_is_never_heard_by_the_norwegian_model():
    """The regression this file exists for: the consonant check ran on Norwegian until 2026-12-04."""
    assert all(language != "nob" for _, _, language in _speech_models("ceb"))


def test_an_exception_earned_by_one_role_does_not_cover_another(monkeypatch):
    """Review 2026-12-04, F3: Tagalog earned the listener, not the consonant check."""
    import tests.test_speech_model_languages as me

    monkeypatch.setattr(me, "_speech_models", lambda code: [("consonant check", "facebook/mms-1b-all", "tgl")])
    with pytest.raises(AssertionError, match="consonant check hears tgl"):
        test_every_speech_model_hears_the_language_or_a_measured_nearest_relative("ceb")


def test_the_table_has_no_exception_nothing_uses():
    used = {(code, role, language) for code in known_language_codes() for role, _, language in _speech_models(code)}
    assert set(NEAREST_RELATIVE) <= used
