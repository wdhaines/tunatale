"""Natural pause calculator — ports exact prototype ratios."""

from __future__ import annotations

from app.models.lesson import (
    DRILL_PROMPT_ROLE,
    DRILL_SHOWN_ANSWER_ROLE,
    DRILL_SHOWN_CUE_ROLE,
    TAKE_ROLE_ANSWER,
    TAKE_ROLE_ANSWER_NEXT,
    TAKE_ROLE_NEXT,
    TAKE_ROLE_YOUR_TURN,
    SectionType,
)

_BASE_PHRASE_PAUSE_MS = 500  # prototype's silence_between_phrases (0.5 s)
_SLOW_SPEED_FACTOR = 1.2
_SECTION_BOUNDARY_PAUSE_MS = 3000
_ENGLISH_LANG = "en"
# The affix drill. After a prompt the learner has to find the form and then say
# it, so the gap is thinking time plus the length of the answer that follows.
# After a form there is room to say it back: its own length, as in Key Phrases,
# but a one-word form is over in half a second and that is no room at all.
# Both are first values, chosen before anyone had heard a drill.
_DRILL_THINK_MS = 2000
_DRILL_REPEAT_FLOOR_MS = 1000
# Key Phrases on a 3.8 lesson (tunatale-yi7g). The gap is the clip's length, and
# 3.8 says a key phrase much faster than 2.5 did, so the learner lost the room
# to answer. Measured 2026-12-16 on the live Cebuano deck: a 2.5 Key Phrases
# clip lasts 913 ms + 93.4 ms a character (n=2151); 372 of 395 3.8 clips were
# shorter. So a 3.8 key phrase gets at least the gap a 2.5 take of its text had:
# this onset plus its characters at 2.5's speaking rate (the 2.5 adapter's
# ``gemini_tts.CHARS_PER_SECOND``, which the fit's 10.7 matches; a test keeps
# the two one number). Kept here, not imported: the adapter pulls in google-auth.
_LEGACY_KEY_PHRASE_ONSET_MS = 900
_LEGACY_CHARS_PER_SECOND = 11.0

_BOUNDARY_PAUSES: dict[str, int] = {
    "syllable": 300,
    "sentence": 2000,
}


class NaturalPauseCalculator:
    """Inter-phrase pause calculator matching the micro-demo-0.0 prototype."""

    def get_section_boundary_pause(self) -> int:
        """Return the pause (ms) inserted between lesson sections."""
        return _SECTION_BOUNDARY_PAUSE_MS

    def get_phrase_pause(
        self,
        audio_duration_s: float,
        word_count: int,
        section_type: SectionType,
        language_code: str = _ENGLISH_LANG,
        *,
        role: str = "",
        next_duration_s: float | None = None,
        text: str = "",
        v38: bool = False,
    ) -> int:
        """Pause in ms to insert after a phrase.

        - Key Phrases + L2: audio-duration-based (1:1), floor 500 ms; on a
          lesson pinned to a 3.8 model (`v38`), no less than a 2.5 take of
          `text` lasted (tunatale-yi7g).
        - Key Phrases + English narrator: base 500 ms.
        - Enunciated (SLOW_SPEED) + L2: base 500 ms × 1.2.
        - Enunciated (SLOW_SPEED) + English narrator: base 500 ms (no slow factor).
        - Natural Speed / English After (any language): base 500 ms.
        - Affix Drill + a prompt (`role`): 2 s to think, plus `next_duration_s`,
          the length of the answer that follows it (nothing, if nothing does).
        - Affix Drill + L2: audio-duration-based (1:1), floor 1 s.
        - Affix Drill + the narrator's other English, and an instruction in
          any language (tunatale-h0q3.16): base 500 ms.
        - Affix Drill + a step done for the learner before their turn
          (tunatale-h0q3.109): its cue waits as a prompt does, so the learner can
          try it, and its answer gets its own length, floor 1 s, plus 2 s before
          the next one (tunatale-3rhp).

        - Take a Role (tunatale-h0q3.12), by the line's role:
          a prompt (the line or English before the learner's), or on a names
          track the learner's own name (tunatale-h0q3.92), or the narrator's
          "Next" inside a turn (tunatale-h0q3.96), 2 s plus the learner's line
          after it; the learner's line, its own length, floor
          1 s; the learner's line with another of theirs after it, that room
          plus 2 s plus the next line; anything else (context, narration,
          another character's name), base 500 ms.

        `role` and `next_duration_s` are read by the Affix Drill and Take a Role alone;
        `text` and `v38` by Key Phrases alone.

        `word_count` is retained for backward compatibility with the renderer
        call site and is currently unused.
        """
        del word_count  # unused; kept for API stability

        is_l2 = language_code != _ENGLISH_LANG

        if section_type == SectionType.AFFIX_DRILL:
            if role in (DRILL_PROMPT_ROLE, DRILL_SHOWN_CUE_ROLE):
                return _DRILL_THINK_MS + int((next_duration_s or 0.0) * 1000)
            # The narrator's instruction is never a form to repeat, in any language.
            if not is_l2 or role == "narrator":
                return _BASE_PHRASE_PAUSE_MS
            said = max(_DRILL_REPEAT_FLOOR_MS, int(audio_duration_s * 1000))
            return said + _DRILL_THINK_MS if role == DRILL_SHOWN_ANSWER_ROLE else said

        if section_type == SectionType.TAKE_ROLE:
            said = max(_DRILL_REPEAT_FLOOR_MS, int(audio_duration_s * 1000))
            if role in (DRILL_PROMPT_ROLE, TAKE_ROLE_YOUR_TURN, TAKE_ROLE_NEXT):
                return _DRILL_THINK_MS + int((next_duration_s or 0.0) * 1000)
            if role == TAKE_ROLE_ANSWER_NEXT:
                return said + _DRILL_THINK_MS + int((next_duration_s or 0.0) * 1000)
            if role == TAKE_ROLE_ANSWER:
                return said
            return _BASE_PHRASE_PAUSE_MS

        if section_type == SectionType.KEY_PHRASES and is_l2:
            pause = max(_BASE_PHRASE_PAUSE_MS, int(audio_duration_s * 1000))
            if v38:
                legacy = _LEGACY_KEY_PHRASE_ONSET_MS + int(len(text) / _LEGACY_CHARS_PER_SECOND * 1000)
                pause = max(pause, legacy)
            return pause

        if section_type == SectionType.SLOW_SPEED and is_l2:
            return int(_BASE_PHRASE_PAUSE_MS * _SLOW_SPEED_FACTOR)

        if section_type in (SectionType.SLOW_TRANSLATED, SectionType.SLOW_EN_TRANSLATED) and is_l2:
            return int(_BASE_PHRASE_PAUSE_MS * _SLOW_SPEED_FACTOR)

        return _BASE_PHRASE_PAUSE_MS
