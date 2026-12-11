"""IPA read off a word's SPELLING, for a chunk no pronunciation lexicon covers.

Norwegian and Tagalog resolve a fragment from a lexicon of real readings, and
Cebuano has neither. A language whose spelling is close enough to phonemic can
be read letter by letter instead, which is what this class does: the plugin
supplies the letter and digraph tables, and the shared logic — where a syllable
opens on a glottal stop, that a digraph is one sound, that a lone syllable
carries a primary-stress mark — lives here so no language has to restate it.

It is core, not a plugin, for the same reason the registry is: a plugin may not
import another plugin, so the shared logic cannot live inside either of them.
What is per-language and therefore NOT here: the tables, and the syllabifier.
The syllabifier must be the SAME function whose output ``BreakdownChunk.span``
indexes (``app.generation.syllabify.syllabify_word`` for a language with no
syllabifier of its own), or a span names the wrong letters and the audio
transcribes a syllable the caption never showed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from app.generation.section_builder import _SENTENCE_PUNCTUATION


def _bare(text: str) -> str:
    """*text* without leading and trailing sentence punctuation.

    The set is the one the breakdown strips, and NOT ``\\W``: ``-`` and ``'`` are
    letters in Cebuano and Tagalog rather than punctuation on a word — the
    hyphen marks a glottal stop (kanus-a, pag-anhi) and the apostrophe is a
    contraction (napulo'g) — so stripping them would change what the learner
    hears, not merely how the word is cut up.
    """
    return text.strip(_SENTENCE_PUNCTUATION)


class SpelledPhonemePlanner:
    """IPA for sub-word chunks, read off the spelling of a language's word.

    Implements :class:`app.languages.PhonemePlanner`. A whole word is NOT
    special: unlike the lexicon-backed planners there is nothing to look the
    word up in, so a span covering all of its syllables is planned like any
    other, and only a refusal returns ``None``. :meth:`plan_word` is that span
    written out for the caller that has a whole word and no span.
    """

    def __init__(
        self,
        letter_ipa: Mapping[str, str],
        digraph_ipa: Mapping[str, str],
        syllabify: Callable[[str], list[str]],
        onset_vowels: str = "aeiou",
        whole_word_ipa: Mapping[str, str] | None = None,
        line_word_ipa: Mapping[str, str] | None = None,
        syllable_break: str = "",
        stress: Callable[[str], int | None] | None = None,
        final_stop: Callable[[str], bool] | None = None,
        said_reading: Callable[[str, str | None], str | None] | None = None,
        said_line_stress: bool = False,
    ) -> None:
        """
        Args:
            letter_ipa: one letter to its IPA. A character absent from the map
                contributes nothing.
            digraph_ipa: two letters to one IPA sound, tried BEFORE the single
                letters, so ``ng`` is one sound and not ``nɡ``.
            syllabify: cuts the stripped word into the pieces a span indexes.
            onset_vowels: the letters a syllable may start with in this
                language. A piece starting with one of them opens on a glottal
                stop, which is a sound the spelling does not write down.
            whole_word_ipa: lowercase whole words whose reading the spelling
                cannot produce (a written form that omits sounds). Used only
                when a span covers the WHOLE word, and returned verbatim;
                a span inside such a word is still spelled.
            line_word_ipa: lowercase whole words whose reading INSIDE A LINE
                the spelling gets wrong — borrowed names, mostly. Used only by
                :meth:`plan_line_word`; a chunk of the same word is unaffected.
            syllable_break: written between the syllables of a reading of two
                or more, ``"."`` for a language that wants them shown. Empty
                runs them together. Neither override table is touched by it: a
                reading written by hand is returned as written.
            stress: the stressed syllable of a WHOLE word, as an index into the
                pieces ``syllabify`` cuts it into, or ``None`` when the plugin
                cannot say. Asked with the bare lowercase word; a mark opens
                that syllable. A chunk of a word is never stressed this way:
                the stress belongs to the word, not to a piece of it.
            final_stop: whether a WHOLE word ends in a glottal stop the spelling
                does not write. Asked with the bare lowercase word; when it
                says so, ``ʔ`` ends the reading of the word and of any chunk
                holding its last syllable. A line's word is read without it, as
                without the stress: the stop was heard on lone words only
                (tunatale-h0q3.10 A2, 2026-12-06: 12 of 24 takes written so,
                against 4 of 24 without).
            said_reading: the IPA of one word in the spelling a lesson gives
                for how it is SAID (a story's ``said`` forms: a source whose
                spelling writes the sounds, stress and stops, where the modern
                spelling does not), or ``None`` when it cannot be read. The
                ``plan_said_*`` methods read through it; without it they
                answer ``None`` and the caller reads the word as it always did.
            said_line_stress: whether a word read from its said form inside a
                LINE keeps the stress the form marks. A drill step and a piece
                of a word always keep it, as their modern readings do.
        """
        self._letter_ipa = letter_ipa
        self._digraph_ipa = digraph_ipa
        self._syllabify = syllabify
        self._onset_vowels = onset_vowels
        self._whole_word_ipa = dict(whole_word_ipa or {})
        self._line_word_ipa = dict(line_word_ipa or {})
        self._syllable_break = syllable_break
        self._stress = stress or (lambda word: None)
        self._final_stop = final_stop or (lambda word: False)
        self._said_reading = said_reading or (lambda said, written: None)
        self._said_line_stress = said_line_stress

    def _spell(self, syllable: str) -> str:
        """The IPA of one syllable, written out. Never called on an empty piece
        (:meth:`plan_chunk` refuses those first)."""
        first = syllable[:1]
        out = "ʔ" if first in self._onset_vowels else ""
        i = 0
        while i < len(syllable):
            pair = syllable[i : i + 2]
            if pair in self._digraph_ipa:
                out += self._digraph_ipa[pair]
                i += 2
            else:
                out += self._letter_ipa.get(syllable[i], "")
                i += 1
        return out

    def plan_chunk(
        self,
        source_word: str,
        span: tuple[int, int],
        upos: str | None = None,
        chunk_text: str | None = None,
    ) -> str | None:
        """IPA for syllables ``span`` of *source_word*, or ``None`` for plain synthesis.

        ``None`` when the span does not fit the word, when the syllabifier
        returns an empty piece, and when *chunk_text* names other letters than
        the span now does (a lesson stored before the boundaries moved: IPA for
        the new split would play a syllable its caption does not name).

        *upos* is accepted and ignored. It picks among a whole word's REAL
        readings, and there are none here to pick between.
        """
        return self._plan(source_word, span, chunk_text, self._syllable_break, stressed=True)

    def _plan(
        self, source_word: str, span: tuple[int, int], chunk_text: str | None, syllable_break: str, *, stressed: bool
    ) -> str | None:
        """:meth:`plan_chunk`, with what is written between syllables, and whether a
        whole word carries the plugin's stress and final stop, named by the caller."""
        pieces = [p.lower() for p in self._syllabify(_bare(source_word))]
        start, stop = span
        if not 0 <= start < stop <= len(pieces) or not all(pieces):
            return None
        if chunk_text is not None and _bare(chunk_text).lower() != "".join(pieces[start:stop]):
            return None
        whole = (start, stop) == (0, len(pieces))
        if whole and (override := self._whole_word_ipa.get("".join(pieces))) is not None:
            return override
        stop_sound = "ʔ" if stressed and stop == len(pieces) and self._final_stop("".join(pieces)) else ""
        if stop - start == 1:
            return "ˈ" + self._spell(pieces[start]) + stop_sound
        stress = self._stress("".join(pieces)) if whole and stressed else None
        return (
            syllable_break.join("ˈ" * (i == stress) + self._spell(p) for i, p in enumerate(pieces[start:stop], start))
            + stop_sound
        )

    def plan_word(self, word: str) -> str | None:
        """The IPA of the WHOLE *word*, or ``None`` for plain synthesis.

        :meth:`plan_chunk` needs a span, and a caller holding a whole word has
        none to pass — a breakdown chunk knows which syllables of its source word
        it is, and a multi-word drill step does not. So this is the same span,
        ``(0, every syllable)``, filled in from the same strip and the same
        split :meth:`plan_chunk` will do: a word planned through different
        letters than its own chunks are would give two readings of one word.

        Nothing new is decided here. A whole word was never special for this
        class (unlike the lexicon-backed planners there is nothing to look it up
        in), so the whole-word overrides apply as they always did, and an empty
        or all-punctuation word refuses exactly as an empty span does.
        """
        return self.plan_chunk(word, (0, len(self._syllabify(_bare(word)))))

    def plan_line_word(self, word: str, *, run_together: bool = False) -> str | None:
        """The IPA of *word* as one word of a spoken LINE, or ``None``.

        :meth:`plan_word`, with the two things a sentence changes
        (tunatale-tyfk, the user's listening test of 2026-10-06):

        * The lone syllable's stress mark is dropped. :meth:`plan_chunk` marks a
          one-syllable piece so a drilled fragment is said with weight; in a
          line the one-syllable words are the particles (``sa``, ``si``, ``ka``,
          ``ang``), and marking them and nothing else stresses the line exactly
          backwards.
        * ``line_word_ipa`` is consulted first, for the words a line contains
          and a drill mostly does not: names.
        * The plugin's stress is left out. A line's reading is the request the
          owner chose by ear, word for word; stress was heard on lone words
          only (2026-10-19), and a line keeps what was heard until it is.

        *run_together* leaves the syllable break out of the reading, for a line
        whose caller wants its words whole (an Enunciated line: see
        ``synth_plan``). It changes nothing for a planner that writes no break.

        ``None`` for a word with nothing to read, a digit included: a bare
        stress mark is not a reading, and the caller refuses the whole line
        rather than send one with a hole in it.
        """
        fixed = self._line_word_ipa.get(_bare(word).lower())
        if fixed is not None:
            return fixed
        syllable_break = "" if run_together else self._syllable_break
        ipa = self._plan(word, (0, len(self._syllabify(_bare(word)))), None, syllable_break, stressed=False)
        if ipa is None:
            return None
        return ipa.removeprefix("ˈ") or None

    def plan_said_word(self, said: str, written: str | None = None) -> str | None:
        """The IPA of a whole word read from its said form *said*, or ``None``.

        *written* is the word as the lesson spells it, for a reader that takes
        anything from it (Cebuano takes its vowel letters).

        The said form is the lesson's record of how the word sounds, so it
        replaces the reading of the modern letters outright, stress and final
        stop included. ``None`` when the planner has no reader or the form has
        nothing to read: the caller then reads the modern word.
        """
        return self._said_reading(said, written)

    def plan_said_line_word(self, said: str, *, written: str | None = None, run_together: bool = False) -> str | None:
        """:meth:`plan_said_word` for one word of a spoken LINE, or ``None``.

        The stress stays only where the plugin asked for it in lines
        (``said_line_stress``); *run_together* drops the syllable breaks, as in
        :meth:`plan_line_word`.
        """
        ipa = self.plan_said_word(said, written)
        if ipa is None:
            return None
        if not self._said_line_stress:
            ipa = ipa.replace("ˈ", "")
        return ipa.replace(self._syllable_break, "") if run_together and self._syllable_break else ipa

    def plan_said_chunk(
        self, source_word: str, span: tuple[int, int], said: str, chunk_text: str | None = None
    ) -> str | None:
        """Syllables ``span`` of *source_word*, taken from the reading of its said form, or ``None``.

        The breakdown cuts the WRITTEN word, so a piece is the said syllables at
        the same places, and only when the two count the same syllables: where
        they do not, no piece of the reading is the caption's, and ``None``
        sends the caller back to the modern reading. A piece of one syllable is
        marked as every drilled piece is. A piece of several keeps the word's
        stress where the stressed syllable falls inside it, and carries none
        otherwise: left unmarked, the voice put its own stress on the piece, and
        the owner heard nagdalî's piece said DA-li (tunatale-p5ua, 2026-12-11).
        """
        reading = self.plan_said_word(said, source_word)
        pieces = [p.lower() for p in self._syllabify(_bare(source_word))]
        start, stop = span
        if reading is None or not self._syllable_break or not 0 <= start < stop <= len(pieces):
            return None
        if chunk_text is not None and _bare(chunk_text).lower() != "".join(pieces[start:stop]):
            return None
        syllables = reading.split(self._syllable_break)
        if len(syllables) != len(pieces):
            return None
        if (start, stop) == (0, len(pieces)):
            return reading
        part = syllables[start:stop]
        return "ˈ" + part[0].replace("ˈ", "") if len(part) == 1 else self._syllable_break.join(part)
