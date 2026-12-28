"""gemini-3.8-flash-tts on Vertex ``generateContent`` (tunatale-tegj.5).

Google retires gemini-2.5-flash-tts on 2027-06-15, and its successor is not a
new ``model_name`` on the same endpoint: it is a Gemini model on Vertex's
``generateContent``, with the voice's instructions in
``parts[].speechMetadata.style`` and the text a verbatim transcript (tegj.1).
A lesson pinned to a 3.8 model (``Lesson.gemini_model``) renders here; the 2.5
adapter hands every such request over (``GeminiTTSService.synthesize``).

The request shapes are measured, one per kind of phrase, and nothing here is
new (``.beads-tasks/briefs/design-wolff3-38-test-2026-12.md`` § 2.2):

- **A line** (dialogue, a drill sentence, a question): the text as written,
  ``STYLE_D``, the teacher style. Round 1 config L 25/30; the pace is round
  6b's (tegj.16, decided 2026-12-14): ``STYLE_D``, no stretch.
- **Every text** above and below is sent in the language's spelling last
  (``LanguageConfig.tts_spelling_fn``, after the marks): Cebuano splits a
  doubled vowel (A-a, Na-ay) and sends Tuas as Tu-as, the owner's ear on
  Wolff 3's pilot (tegj.18, 2026-12-14). A text with nothing to change keeps
  its cache file, so only the texts it respells are drawn again.
- **A slow line** is its words said alone as pieces, joined by
  :func:`app.audio.ladder_cut.join_words` at the pace the owner picked.
- **A single step** (a drill piece, a one-word step): ``STYLE_PIECE`` for one
  word, ``STYLE_FRAG`` for more, each word through the language's marks (an
  acute on the stressed vowel: 3.8 cannot read IPA, round 1's canary), no
  trailing ``?`` or ``.``. Round 3: one word right within 3 takes 20/20.
- **A word named its stress** (a drill cue, a card's word): the 2.5 adapter's
  ``_stress_prompt`` as the style, the word through the marks. Round 4 ST-MN
  28/29 (low confidence).

**Every style names the language.** With none, 3.8 drifted to English or
Spanish on 8 of 38 takes in round 4, and no check catches that drift (tegj.13):
it is prevented, not detected. A voice whose locale names no language is refused.

There is no ``speakingRate``: a phrase with any rate but ``+0%`` is refused,
never sent. The teacher style speaks faster than 2.5 (0.0726 s/char, about 13.8
chars/s, against 2.5's 11.0), so the repeat guard here has its own limit
(:func:`line_limit_seconds`), or a doubled line would pass it.

The stress check is **report-only** here (design § 3): on round 4's words it
flagged 6 the owner heard right, and a give-up keeps the take that failed least,
so gating would replace right takes with wrong ones. Each failure is logged as
``STRESS_REPORT`` for the check page.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import subprocess
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.audio.gemini_tts import (
    GAVE_UP,
    MAX_LINE_TAKES,
    MAX_WORD_TAKES,
    WORD_PAUSE_LIMIT_SECONDS,
    GeminiTTSService,
    UnusableLineError,
    _off_loop,
    _parse_voice_id,
    _request,
    _stress_prompt,
    failure_texts,
)
from app.audio.ladder_cut import cut_ladder, join_words
from app.audio.ports import Enunciation, Ladder
from app.audio.take_check import Check, TakeChecker
from app.audio.word_gaps import _OUTPUT
from app.languages import (
    get_spelling_marks_for_tts_locale,
    get_tts_spelling_for_tts_locale,
    language_name_for_tts_locale,
)

logger = logging.getLogger(__name__)

# The research scripts' constants, verbatim but for the language's name
# (round 2-4 draw.py). The style is part of every cache key.
STYLE_L = "Say exactly this {language} phrase, once, with nothing before or after it."
# The line style: round 2 D's string verbatim, the pace round 6b chose (tegj.16, 2026-12-14).
STYLE_D = STYLE_L + " Speak clearly and unhurriedly, like a teacher modelling the phrase for a beginner."
STYLE_PIECE = "Say only this one {language} syllable or word, exactly once, with nothing before or after it."
STYLE_FRAG = "Say only these {language} words, exactly as written, once, with nothing before or after them."
# A build-up ladder's one request (round 5 LN-M: split right 8/8, 56/56 pieces right).
STYLE_MIN = "Read this {language} text aloud."
LADDER_JOIN = " <long pause> "
# Draws of a ladder before it falls back to single steps: the take check's four.
LADDER_TAKES = 4

# The pace STYLE_D speaks at: 0.0726 s/char measured in round 6b (tegj.16), so 1 / 0.0726. The cost report
# reads it for a build-up ladder. Unchanged on the live lessons (tunatale-tegj.6): 832 lines of 13 characters
# or more speak at a median 0.0760 s/char, from Algieba's 0.0679 to Kore's 0.0828.
CHARS_PER_SECOND = 1 / 0.0726

# The repeat guard on a line (tunatale-tegj.6, 2026-12-23): a take that SPEAKS for longer than its text
# allows was said twice. 2.5's guard is 1.8 times the length at a steady pace, and a steady pace is the
# wrong shape for 3.8: every line has a fixed part, so a long line said twice passed (1 simulated repeat
# in 5). A line said once speaks for about 0.31 s + 0.0648 s a character; the limit is 1.55 times that,
# the smallest factor (in steps of 0.05) that turned away no take of the half it was chosen on.
# Measured on 939 takes in STYLE_D (849 kept live Wolff 3-4 lines, 90 research takes no guard saw), fit
# and factor chosen on one half of the texts and scored on the other (481 takes). "Repeat" is a
# simulation, twice the seconds a take speaks for: 3.8 has not been heard repeating a whole line.
#
#     held-out takes          n     said once, over    repeat, under
#     7-12 characters        10       0  (1.8x: 0)      0 %  (1.8x: 0 %)
#     13-24                 183       0  (0)            7.1 % (12.0 %)
#     25 and up             288       0  (0)            7.6 % (28.5 %)
#
# The room above is thin: the slowest single saying is at 0.995 of its limit. A line that fails all its
# takes with lengths alike is the sign the numbers are wrong for it. Changed for new takes only.
LINE_ONSET_SECONDS = 0.31
LINE_SECONDS_PER_CHAR = 0.0648
LINE_REPEAT_FACTOR = 1.55

# Bumped when a style's wording or a request shape changes: every 3.8 clip
# cached under the old one is then a miss.
STYLE_VERSION = 1

_LOCATION = "global"
_HOST = "aiplatform.googleapis.com"


# A line's last punctuation, which a single step does not carry (round 3).
_STEP_END = "?.!"

# How many letters more than its text a whole line may be heard with (tunatale-tegj.34). One letter
# over is most often a contraction said in full (kaadtos -> kaadto sa), which the owner accepts: it
# was 201 of Wolff 5's 425 redraws. On the 532 labelled takes of tegj.15 every added word was in a
# single step or a piece, so those and lone words are spared none; an added word of one letter in a
# whole line has no label, and would pass.
LINE_SPARE_LETTERS = 1

# What a slow line's word sheds before it is said alone: its punctuation, at either edge.
_WORD_EDGE = "¿¡?!.,;:—–-\"' "


def line_limit_seconds(text: str) -> float:
    """The most a take of the line *text* may speak for before it is a repeat (the table at ``LINE_REPEAT_FACTOR``)."""
    return LINE_REPEAT_FACTOR * (LINE_ONSET_SECONDS + LINE_SECONDS_PER_CHAR * len(text))


def cache_digest(key: str) -> str:
    """The 16-hex file name a cache key maps to (the 2.5 adapter's scheme)."""
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def vertex_url(project: str, model: str) -> str:
    """The generateContent endpoint for *model* in *project*, locations/global (tegj.1)."""
    return (
        f"https://{_HOST}/v1/projects/{project}/locations/{_LOCATION}/publishers/google/models/{model}:generateContent"
    )


def wav_to_mp3(wav: bytes) -> bytes:
    """The reply's RIFF WAV as the cache's MP3 (the 2.5 adapter's output settings)."""
    proc = subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-nostats", "-i", "pipe:0", *_OUTPUT],  # noqa: S607
        input=wav,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg could not encode the take: {proc.stderr.decode(errors='replace')[-300:]}")
    return proc.stdout


def _default_project() -> str:
    """The Vertex project: the setting, else the service account's own."""
    from app.audio.gemini_tts import _default_credentials
    from app.config import settings

    if settings.gemini_vertex_project:
        return settings.gemini_vertex_project
    project = getattr(_default_credentials(), "project_id", None)
    if not project:
        raise RuntimeError("No Vertex project: set GEMINI_VERTEX_PROJECT or use a service-account key that names one.")
    return project


def _is_sentence(text: str) -> bool:
    """A drill sentence or question sent without the line flag: several words, capitalised, punctuated."""
    stripped = text.strip()
    return len(stripped.split()) > 1 and stripped[:1].isupper() and stripped[-1:] in _STEP_END


@dataclass(frozen=True)
class Planned:
    """One 3.8 request as :meth:`Gemini38TTSService.planned` names it."""

    path: Path  # the request's identity in the cache (a ladder's own key)
    files: tuple[Path, ...]  # all present = a hit
    spoken: str  # what the voice says, which the audio bills
    sent: str  # the text sent
    style: str
    pieces: int  # a ladder's piece count, else 1
    kind: str  # the cache key's kind: line, stress, piece or ladder


class Gemini38TTSService(GeminiTTSService):
    """The ``TTSService`` port on gemini-3.8-flash-tts.

    Inherits the 2.5 adapter's pacing, request lock, 429 cooldown, 401 refresh,
    retry ladder and take check; sends to Vertex instead, in the shapes above.
    """

    def __init__(
        self,
        *,
        project: str | None = None,
        to_mp3: Callable[[bytes], bytes] | None = None,
        marks: Callable[[str], Callable[[str, str], str] | None] | None = None,
        join: Callable[[list[bytes]], bytes] | None = None,
        cut: Callable[[bytes, int], list[bytes] | None] | None = None,
        spell: Callable[[str], Callable[[str], str] | None] | None = None,
        **kw: Any,
    ) -> None:
        super().__init__(**kw)
        self._join = join if join is not None else join_words
        self._cut = cut if cut is not None else cut_ladder
        # One draw per request in flight, keyed like the cache: a ladder's
        # pieces asked at once, a word two slow lines share (:meth:`_once`).
        self._inflight: dict[str, asyncio.Future[Any]] = {}
        self._project = project
        self._to_mp3 = to_mp3 if to_mp3 is not None else wav_to_mp3
        self._marks_for = marks if marks is not None else get_spelling_marks_for_tts_locale
        # The language's last word on every text sent, after the marks (tunatale-tegj.18).
        self._spell_for = spell if spell is not None else get_tts_spelling_for_tts_locale

    # ------------------------------------------------------------------
    # TTSService Protocol implementation
    # ------------------------------------------------------------------

    async def synthesize(
        self,
        text: str,
        voice_id: str,
        output_path: Path,
        rate: str = "+0%",
        phonemes: Mapping[str, str] | None = None,
        speak_locale: str | None = None,
        enunciation: Enunciation | None = None,
        line: bool = False,
        stressed: tuple[int, int] | None = None,
        stress_spelling: str | None = None,
        ladder: Ladder | None = None,
        ladder_index: int | None = None,
    ) -> None:
        """Render *text* in the request shape of its kind (module docstring).

        *speak_locale* and *stressed* are ignored, as on 2.5. An *enunciation*
        of two or more words is a slow line: each word said alone as a piece,
        cached per word, and the takes joined (design § 2.2). A *ladder* is a
        build-up said in one request and cut at its pauses; this call writes
        its piece *ladder_index*.
        """
        if rate != "+0%":
            raise ValueError(
                f"{text[:40]!r} asks for rate {rate}, and gemini-3.8-flash-tts has no speaking rate: "
                "a 3.8 line's pace is its style (STYLE_D), never a phrase's rate."
            )
        locale, name = _parse_voice_id(voice_id)
        language = language_name_for_tts_locale(locale)
        if not language:
            raise ValueError(
                f"{voice_id!r}: its locale {locale!r} names no language, and every 3.8 style must name one"
            )
        if ladder is not None:
            pieces = await self._ladder_pieces(ladder, voice_id, locale, name, language)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(pieces[ladder_index if ladder_index is not None else len(ladder) - 1])
            return
        if enunciation is not None and len(enunciation) > 1:
            await self._slow_line(enunciation, voice_id, output_path, phonemes)
            return

        kind, sent, style = self._shape(text, phonemes, line, stress_spelling, locale, language)
        audio = await self._once(
            self._cache_key(kind, sent, voice_id, style),
            lambda: self._take(
                kind,
                sent,
                style,
                voice_id,
                _request(text=text, phonemes=phonemes, line=line, stress_spelling=stress_spelling),
            ),
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(audio)

    def _once(self, key: str, make: Callable[[], Awaitable[Any]]) -> Awaitable[Any]:
        """The one draw of the request *key* names, shared by every call that asks while it runs.

        Two slow lines rendered at once that say one word would each miss the
        cache and draw it (review F3): one take, not two of the same word.
        The future is dropped the moment it settles (F2): the cache holds the
        take by then, so a later ask reads the file, and one evicted by
        ``reroll_tts_clip.py`` is drawn afresh on the same long-lived server.
        Only the callback removes a key, and only once its own future is done,
        so a newer future is never dropped for an older one's failure (N2).
        """
        future = self._inflight.get(key)
        if future is None:
            future = asyncio.ensure_future(make())
            self._inflight[key] = future
            future.add_done_callback(lambda _f: self._inflight.pop(key))
        return asyncio.shield(future)

    async def _take(
        self,
        kind: str,
        sent: str,
        style: str,
        voice_id: str,
        asked: dict[str, Any],
    ) -> bytes:
        """The cached take of one request (*asked*: as it came to us), else a fresh one, checked and cached."""
        text = asked["text"]
        locale, name = _parse_voice_id(voice_id)
        cached = self.cache_path(kind, sent, voice_id, style) if self._cache_dir is not None else None
        if cached is not None and cached.exists():
            return cached.read_bytes()

        self._refuse_retired(text)

        async def request() -> bytes:
            return await self._with_retry(lambda: self._generate(sent, locale, name, style))

        if kind == "line":

            async def draw() -> bytes:
                return await self._guarded_line(text, request)
        elif kind == "stress":

            async def draw() -> bytes:
                return await self._guarded_word(text, request)
        else:
            draw = request

        questions = self._questions_of(text, kind, sent, name)
        one_word = questions["word"]
        audio = await self._checked(await draw(), text, locale, draw, **questions)
        if kind == "stress" and one_word is not None:
            await self._report_stress(audio, one_word, asked["stress_spelling"], locale, name)
        if cached is not None:
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(audio)
        self._list_unchecked([(audio, cached)], voice_id, text, asked, one_word=one_word is not None)
        return audio

    @staticmethod
    def _questions_of(text: str, kind: str, sent: str, name: str) -> dict[str, Any]:
        """What the take check asks of a 3.8 take: its kind decides, and the stress is never asked (design § 3)."""
        word = text.strip().rstrip(_STEP_END) if kind != "line" and len(sent.split()) == 1 else None
        return {"word": word, "stress": None, "voice": name, "careful": word is not None, "line": kind == "line"}

    def _questions(self, voice_id: str, request: Mapping[str, Any]) -> dict[str, Any]:
        locale, name = _parse_voice_id(voice_id)
        kind, sent, _style = self._shape(
            request["text"],
            request.get("phonemes"),
            request.get("line", False),
            request.get("stress_spelling"),
            locale,
            language_name_for_tts_locale(locale) or "",
        )
        return self._questions_of(request["text"], kind, sent, name)

    async def _heard(
        self, checker: TakeChecker, audios: list[bytes], request: Mapping[str, Any], questions: dict[str, Any]
    ) -> tuple[list[str], bool]:
        """A ladder's pieces are asked what its own render asks (:meth:`_flagged`); any other take as on 2.5."""
        if "ladder" not in request:
            return await super()._heard(checker, audios, request, questions)
        flagged = await self._flagged(checker, audios, [text for text, _ in request["ladder"]])
        failures = [f"{text!r}: {'; '.join(failure_texts(failed))}" for text, failed in flagged]
        return failures, checker.unavailable(one_word=False)

    async def _ladder_pieces(self, ladder: Ladder, voice_id: str, locale: str, name: str, language: str) -> list[bytes]:
        """Every piece of *ladder*, rendered once for all the calls that ask for one."""
        sent, style = self._ladder_shape(ladder, locale, language)
        return await self._once(
            self._cache_key("ladder", sent, voice_id, style),
            lambda: self._render_ladder(ladder, sent, style, voice_id, locale, name),
        )

    def _shape(
        self,
        text: str,
        phonemes: Mapping[str, str] | None,
        line: bool,
        stress_spelling: str | None,
        locale: str,
        language: str,
    ) -> tuple[str, str, str]:
        """(kind, text as sent, style) of one request that is not a slow line or a ladder."""
        if line or _is_sentence(text):
            return "line", self._spelled(text, locale), STYLE_D.format(language=language)
        if stress_spelling is not None:
            sent = self._spelled(self._marked(text, phonemes, locale), locale)
            return "stress", sent, _stress_prompt(f"{language} ", stress_spelling)
        return "piece", *self._piece(text, phonemes, locale, language)

    def _ladder_shape(self, ladder: Ladder, locale: str, language: str) -> tuple[str, str]:
        """A ladder's one request: its steps through the marks, then the phrase as written; each in the
        language's spelling; and its style."""
        steps = [
            self._marked(text.strip().rstrip(_STEP_END), dict(r) if r else None, locale) for text, r in ladder[:-1]
        ]
        sent = [self._spelled(t, locale) for t in [*steps, ladder[-1][0]]]
        return LADDER_JOIN.join(sent), STYLE_MIN.format(language=language)

    @staticmethod
    def _slow_words(enunciation: Enunciation) -> list[str]:
        """A slow line's words as each is said alone, in order, punctuation shed."""
        return ["".join(parts).strip(_WORD_EDGE) for parts in enunciation]

    def planned(
        self,
        text: str,
        voice_id: str,
        *,
        phonemes: Mapping[str, str] | None = None,
        enunciation: Enunciation | None = None,
        line: bool = False,
        stress_spelling: str | None = None,
        ladder: Ladder | None = None,
    ) -> list[Planned]:
        """The requests :meth:`synthesize` would send for these arguments, sending nothing.

        One per request, each with the cache files that make it a hit (a
        ladder's: every cut piece), the text it speaks and the text and style it
        sends. The cost report and the re-roll script read it, so they address
        the files the render writes (``test_gemini38_tts.py`` pins the two
        together). A ladder's single-step fallback is not planned: it is the
        rare case the check page lists. Needs a cache directory.
        """
        locale, _name = _parse_voice_id(voice_id)
        language = language_name_for_tts_locale(locale) or ""
        if ladder is not None:
            sent, style = self._ladder_shape(ladder, locale, language)
            files = self._piece_files(sent, voice_id, style, len(ladder)) or []
            spoken = " ".join(t for t, _ in ladder)
            return [
                Planned(
                    self.cache_path("ladder", sent, voice_id, style),
                    tuple(files),
                    spoken,
                    sent,
                    style,
                    len(ladder),
                    "ladder",
                )
            ]
        if enunciation is not None and len(enunciation) > 1:
            out: dict[Path, Planned] = {}
            for word in self._slow_words(enunciation):
                for p in self.planned(word, voice_id, phonemes=phonemes):
                    out.setdefault(p.path, p)
            return list(out.values())
        kind, sent, style = self._shape(text, phonemes, line, stress_spelling, locale, language)
        path = self.cache_path(kind, sent, voice_id, style)
        return [
            Planned(
                path, (path,), text.strip() if kind == "line" else text.strip().rstrip(_STEP_END), sent, style, 1, kind
            )
        ]

    def _piece_files(self, sent: str, voice_id: str, style: str, n: int) -> list[Path] | None:
        """Where a ladder's *n* cut pieces are cached: files derived from the ladder's key."""
        if self._cache_dir is None:
            return None
        stem = self.cache_path("ladder", sent, voice_id, style).stem
        return [self._cache_dir / f"{stem}.{i}.mp3" for i in range(n)]

    async def _render_ladder(
        self, ladder: Ladder, sent: str, style: str, voice_id: str, locale: str, name: str
    ) -> list[bytes]:
        """The ladder's take with the right piece count and fewest flagged pieces, cut; else single steps.

        The split gate: the cut must give one piece per ladder text. Each piece
        is heard for added words and for a word said as another, and the last
        (the phrase) for a contraction said in full (design § 2.3). Four draws
        at most; none cut right falls back to each piece rendered as a single
        step (``LADDER_FELL_BACK``). The take kept has the fewest pieces with a
        word said as another, then the fewest flagged; a piece kept with such a
        word is logged as a take given up on, so the gave-up bead counts it.
        """
        files = self._piece_files(sent, voice_id, style, len(ladder))
        if files is not None and all(f.exists() for f in files):
            return [f.read_bytes() for f in files]
        self._refuse_retired(sent)
        checker = self._take_checker(locale) if self._take_checker is not None else None
        texts = [text for text, _ in ladder]
        best: tuple[tuple[int, int], list[tuple[str, list[Check]]], list[bytes]] | None = None
        for _ in range(LADDER_TAKES):
            audio = await self._with_retry(lambda: self._generate(sent, locale, name, style))
            pieces = await _off_loop(self._cut, audio, len(ladder))
            if pieces is None:
                logger.info("LADDER_SPLIT_WRONG %r: the take did not cut into %d pieces", texts[-1], len(ladder))
                continue
            flagged = await self._flagged(checker, pieces, texts)
            rank = (sum(any(c.blocking for c in failed) for _, failed in flagged), len(flagged))
            if best is None or rank < best[0]:
                best = (rank, flagged, pieces)
            if not flagged:
                break
        if best is None:
            logger.warning(
                "LADDER_FELL_BACK %r: no take cut into %d pieces; said as single steps", texts[-1], len(ladder)
            )
            pieces = await self._single_steps(ladder, voice_id)
        else:
            _, flagged, pieces = best
            if flagged:
                logger.warning("LADDER_GAVE_UP %r: kept the take with %d flagged pieces", texts[-1], len(flagged))
            for text, failed in flagged:
                if any(c.blocking for c in failed):
                    failures = "; ".join(failure_texts(failed))
                    logger.warning(GAVE_UP, text, " (build-up piece)", LADDER_TAKES, failures)
        if files is not None:
            files[0].parent.mkdir(parents=True, exist_ok=True)
            for f, piece in zip(files, pieces, strict=True):
                f.write_bytes(piece)
        clips = list(zip(pieces, files if files is not None else [None] * len(pieces), strict=True))
        self._list_unchecked(clips, voice_id, texts[-1], {"text": texts[-1], "ladder": ladder})
        return pieces

    async def _flagged(
        self, checker: TakeChecker | None, pieces: list[bytes], texts: list[str]
    ) -> list[tuple[str, list[Check]]]:
        """The pieces of a ladder take that fail a check, each with what it failed: an added word
        or a word said as another on every piece, a contraction said in full on the last."""
        if checker is None:
            return []
        flagged = []
        for i, (piece, text) in enumerate(zip(pieces, texts, strict=True)):
            checks = await _off_loop(checker.added, piece, text) + await _off_loop(checker.other_word, piece, text)
            if i == len(pieces) - 1:
                checks += await _off_loop(checker.contracted, piece, text)
            failed = [c for c in checks if not c.passed]
            if failed:
                flagged.append((text, failed))
        return flagged

    async def _single_steps(self, ladder: Ladder, voice_id: str) -> list[bytes]:
        """Each piece of *ladder* said as a single step, the fallback (design § 2.2)."""
        out = []
        with tempfile.TemporaryDirectory() as tmp:
            for i, (text, reading) in enumerate(ladder):
                path = Path(tmp) / f"s{i}.mp3"
                await self.synthesize(text, voice_id, path, phonemes=dict(reading) if reading else None)
                out.append(path.read_bytes())
        return out

    async def _slow_line(
        self, enunciation: Enunciation, voice_id: str, output_path: Path, phonemes: Mapping[str, str] | None
    ) -> None:
        """A slow line: each word as a lone piece take, then joined by the ladder cutter.

        Each word is rendered through :meth:`synthesize` as a piece, so it is
        cached under the very key a drill piece of that word uses, and a word
        said twice in the line is drawn once. Its punctuation is dropped: a lone
        word carries none (round 3).
        """
        takes: dict[str, bytes] = {}
        order: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            for i, word in enumerate(self._slow_words(enunciation)):
                order.append(word)
                if word in takes:
                    continue
                path = Path(tmp) / f"w{i}.mp3"
                await self.synthesize(word, voice_id, path, phonemes=phonemes)
                takes[word] = path.read_bytes()
        audio = await _off_loop(self._join, [takes[w] for w in order])
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(audio)

    def _piece(self, text: str, phonemes: Mapping[str, str] | None, locale: str, language: str) -> tuple[str, str]:
        """A single step's text as sent (through the marks, no closing punctuation) and its style."""
        sent = self._spelled(self._marked(text.strip().rstrip(_STEP_END), phonemes, locale), locale)
        return sent, (STYLE_PIECE if len(sent.split()) == 1 else STYLE_FRAG).format(language=language)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    async def _more_checks(self, checker: TakeChecker, take: bytes, text: str, *, line: bool) -> list[Check]:
        """The checks new with 3.8 (design § 2.3): an added word, and a word said as another
        (tunatale-tegj.17: a change of meaning is never acceptable, in a lone word either), on
        every take; a contraction said in full on a whole *line* only, where it was measured
        (owner, review F5, 2026-12-14), and on a line only too, an opening Aa said as one a
        (tunatale-tegj.25: measured on natural-speed lines; a slow line is lone-word takes, where
        the decode misses it). A ladder's pieces are heard in :meth:`_flagged`."""
        spare = LINE_SPARE_LETTERS if line and len(text.split()) > 1 else 0
        every = await _off_loop(checker.added, take, text, spare) + await _off_loop(checker.other_word, take, text)
        if not line:
            return every
        return (
            every + await _off_loop(checker.contracted, take, text) + await _off_loop(checker.doubled_vowel, take, text)
        )

    def cache_path(self, kind: str, sent: str, voice_id: str, style: str) -> Path:
        """The cache file of one 3.8 request: model, voice, kind, style and the text as sent.

        ``gemini38|`` keeps the key space apart from the 2.5 adapter's in the one
        cache directory.
        """
        return self._cache_dir / f"{cache_digest(self._cache_key(kind, sent, voice_id, style))}.mp3"  # type: ignore[operator]

    def _cache_key(self, kind: str, sent: str, voice_id: str, style: str) -> str:
        """One 3.8 request's identity: the cache file's name hashes it, and :meth:`_once` keys by it."""
        return f"gemini38|{self.current_model()}|{voice_id}|{kind}|s{STYLE_VERSION}|{style}|{sent}"

    def _spelled(self, text: str, locale: str) -> str:
        """*text* in the spelling the language sends 3.8 (Cebuano: A-a), else as it is."""
        spell = self._spell_for(locale)
        return spell(text) if spell is not None else text

    def _marked(self, text: str, phonemes: Mapping[str, str] | None, locale: str) -> str:
        """*text* with each word through the language's marks, where its reading is known.

        A word with no reading, or one the converter cannot read (its vowel
        letters do not match its syllables), is sent as written and logged
        ``MARKS_UNREAD``, never guessed.
        """
        mark = self._marks_for(locale)
        if mark is None or not phonemes:
            return text
        out = []
        for token in text.split():
            bare = token.strip("¿¡?!.,;:")
            ipa = phonemes.get(bare) or phonemes.get(bare.lower())
            if not ipa:
                out.append(token)
                continue
            try:
                out.append(token.replace(bare, mark(bare, ipa), 1))
            except ValueError as exc:
                logger.info("MARKS_UNREAD %r: %s; sent as written", bare, exc)
                out.append(token)
        return " ".join(out)

    def _body(self, text: str, locale: str, name: str, style: str) -> dict:
        """The generateContent body, as rounds 1-6 sent it."""
        return {
            "contents": [{"role": "user", "parts": [{"text": text, "speechMetadata": {"style": style}}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": name}}, "languageCode": locale},
            },
        }

    async def _generate(self, text: str, locale: str, name: str, style: str) -> bytes:
        """One request: the reply's WAV, encoded to MP3."""
        project = self._project if self._project is not None else _default_project()
        payload = await self._post(
            vertex_url(project, self.current_model()),
            self._body(text, locale, name, style),
            {"x-goog-user-project": project},
        )
        candidate = (payload.get("candidates") or [{}])[0]
        part = next((p for p in candidate.get("content", {}).get("parts", []) if "inlineData" in p), None)
        if part is None:
            raise RuntimeError(f"gemini-3.8 answered {text[:40]!r} with no audio part: {str(candidate)[:300]}")
        return await _off_loop(self._to_mp3, base64.b64decode(part["inlineData"]["data"]))

    async def _guarded_line(self, text: str, request: Callable[[], Awaitable[bytes]]) -> bytes:
        """A take of a line that spoke no longer than the repeat guard allows, or ``UnusableLineError``.

        The limit is :func:`line_limit_seconds`, this style's own: under 2.5's a doubled 3.8 line would pass.
        """
        limit = line_limit_seconds(text)
        spoke: list[str] = []
        for take in range(1, MAX_LINE_TAKES + 1):
            audio = await request()
            seconds = await _off_loop(self._speech_seconds, audio)
            if seconds <= limit:
                return audio
            spoke.append(f"take {take} spoke for {seconds:.2f} s")
        raise UnusableLineError(
            f"gemini-3.8 said {text!r} too long on every take ({'; '.join(spoke)}), against {limit:.2f} s. Nothing cached."
        )

    async def _guarded_word(self, text: str, request: Callable[[], Awaitable[bytes]]) -> bytes:
        """A take of a word told its stress with no pause inside it, else the shortest pause (as on 2.5)."""
        takes: list[tuple[float, bytes]] = []
        for _ in range(MAX_WORD_TAKES):
            audio = await request()
            pause = await _off_loop(self._longest_pause, audio)
            if pause <= WORD_PAUSE_LIMIT_SECONDS:
                return audio
            takes.append((pause, audio))
        logger.warning("WORD_TAKE_GAVE_UP %r: every take paused inside the word; kept the shortest", text)
        return min(takes, key=lambda t: t[0])[1]

    async def _report_stress(self, audio: bytes, word: str, spelling: str | None, locale: str, voice: str) -> None:
        """Log the stress check's verdict on the kept take, never acting on it (design § 3)."""
        checker = self._take_checker(locale) if self._take_checker is not None else None
        if checker is None or spelling is None or not checker.hears_stress_on(voice):
            return
        failed = [
            c for c in await _off_loop(checker.listen, audio, word, spelling) if c.name == "stress" and not c.passed
        ]
        for check in failed:
            logger.warning(
                "STRESS_REPORT %r (%s): %s, %.1f; report-only on 3.8", word, spelling, check.reason, check.margin
            )
