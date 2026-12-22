"""The line a card's sentence band says: what may stand there, and where lines come from (tunatale-fau0.7).

A line is one target-language sentence with the card's word blanked as ``___``. The
blank asks for the word as the card spells it, so a line comes from an example that
says that form. An example that inflects the word, or is too long for the band, needs
rewording: the model does that, from the example and nothing else, when the learner
asks. It never invents a use the dictionary does not give.
"""

from __future__ import annotations

import html
import json
import logging
import re
import unicodedata
from collections.abc import Sequence
from typing import Any, NamedTuple

from app.cards.example_sentences import ExampleSentence, parse_example_sentences
from app.cards.sentence_band import _FRAME_MAX_CHARS, FRAME_BLANK, _frame_text
from app.llm.call_sites import CallSite
from app.models.syntactic_unit import BackField

logger = logging.getLogger(__name__)

_TAG = re.compile(r"<[^>]+>")
#: ``"sentence" (<em>English</em>)``: the Norwegian deck's Dictionary entry.
_QUOTED = re.compile(r'"([^"<>]+)"\s*\(<em>(.+?)</em>\)', re.DOTALL)
#: ``<i>sentence</i> English``, and its verb-table form: Wolff's Details and Verb.
_ITALIC = re.compile(r"<br>\s*<i>([^<>]+)</i>([^<>]+)")
_PAIRED = re.compile(r'<div class="wolff-ceb">(.+?)</div>\s*<div class="wolff-en">(.+?)</div>', re.DOTALL)
#: Wolff's stress marks. The tilde stays: ñ is a letter.
_STRESS = {"\u0300", "\u0301", "\u0302"}
#: Wolff's next entry, run on after an example's English: "Turn to the right. wala ug — see wala."
#: It starts in lower case or with a bracket; an abbreviation (S.o., P.C., lit.) or a trailing-off ... ends no sentence.
_NEXT_ENTRY = re.compile(r"(?<=[.?!])(?<!\blit\.)(?<!\betc\.)(?<!\b[A-Za-z]\.)(?<!\.\.)\s+(?=[a-z\[]).*")
_SENTENCE_END = re.compile(r"(?<=[.?!])\s+")
#: At most this many examples go to the model: one card's own, so the prompt stays short.
_MAX_EXAMPLES = 6


class BandLine(NamedTuple):
    line: str
    english: str


def _text(markup: str) -> str:
    return " ".join(html.unescape(_TAG.sub("", markup)).split())


def _unstressed(text: str) -> str:
    bare = "".join(c for c in unicodedata.normalize("NFD", text) if c not in _STRESS)
    return unicodedata.normalize("NFC", bare)


def card_examples(extras: Sequence[BackField]) -> list[ExampleSentence]:
    """Every example the card's own dictionary fields give, in the fields' order."""
    found: list[ExampleSentence] = []
    for extra in extras:
        if extra.label == "Examples":
            found += parse_example_sentences(extra.html)
        elif extra.label == "Dictionary entry":
            found += [ExampleSentence(_text(a), _text(b)) for a, b in _QUOTED.findall(extra.html)]
        elif extra.label in ("Details", "Verb"):
            pairs = _ITALIC.findall(extra.html) + _PAIRED.findall(extra.html)
            found += [ExampleSentence(_unstressed(_text(a)), _NEXT_ENTRY.sub("", _text(b))) for a, b in pairs]
    return found


def _uses(word: str, text: str) -> list[re.Match[str]]:
    return list(re.finditer(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.IGNORECASE))


def check_line(line: str, words: Sequence[str]) -> str | None:
    """What stops *line* from being a band for a card spelled *words*, or ``None``."""
    drawn = line.replace(FRAME_BLANK, "", 1)
    if not all(c.isprintable() or unicodedata.category(c) == "Zs" for c in line):
        return "The line holds a character that cannot be drawn."  # pasted: it would break the picture file
    try:
        _frame_text(line)
    except ValueError:
        if line.count(FRAME_BLANK) != 1:
            return f"The line needs exactly one {FRAME_BLANK} where the word goes."
        return f"The line is {len(line) + 1} characters; at most {_FRAME_MAX_CHARS} fit under the picture."
    if not re.search(r"\w", drawn.replace("_", "")):
        return "The line needs words around the blank."
    printed = next((word for word in words if _uses(word, drawn)), None)
    return f"The line gives the answer away: it says \u201c{printed}\u201d." if printed is not None else None


def band_lines(words: Sequence[str], examples: Sequence[ExampleSentence]) -> list[BandLine]:
    """The lines *examples* give as they stand: the whole example, else one sentence of it, that says the word once."""
    lines: list[BandLine] = []
    for example in examples:
        said, meant = _SENTENCE_END.split(example.l2), _SENTENCE_END.split(example.gloss)
        english = dict(zip(said, meant, strict=True)) if len(said) == len(meant) else {}
        for text in dict.fromkeys([example.l2, *said]):
            use = next((uses[0] for word in words if len(uses := _uses(word, text)) == 1), None)
            if use is None:
                continue
            line = text[: use.start()] + FRAME_BLANK + text[use.end() :]
            if line[-1].isalnum() or line.endswith(FRAME_BLANK):
                line += "."  # the deck's fields often leave the full stop after the English
            if check_line(line, words) is None:
                if line not in [b.line for b in lines]:
                    lines.append(BandLine(line, english.get(text, example.gloss)))
                break
    return lines


_ADAPT_SYSTEM_PROMPT = (
    "You rewrite dictionary examples for a language flashcard. You get a word, its English meaning and numbered "
    "example sentences in the word's language. The examples often inflect the word. Rewrite each one as a short "
    "sentence that contains the word letter for letter as given, exactly once: an ending added or changed is wrong. "
    "Change the sentence around it instead. For a verb given as an infinitive, use a sentence that takes an "
    "infinitive, such as a question or a wish with a modal verb: in English, 'She looks after the child' for the "
    "word 'look' becomes 'Can you look after the child?'. For a noun given without an ending, use one that takes the "
    "bare form. Keep the example's own use of the word; never use another sense and never add facts. Each sentence "
    "must be natural and correct, wholly in the word's own language with no English in it, and at most {limit} characters. Skip an example that cannot be done. "
    'Reply with ONLY a JSON list: [{{"example": 1, "sentence": "...", "english": "its translation"}}]'
)


def _half_english(sentence: str, english: str) -> bool:
    """Whether most of *sentence* is its own translation: "Can you mahal your land?" (the model, on Cebuano)."""
    said = re.findall(r"\w+", sentence.casefold())
    meant = set(re.findall(r"\w+", english.casefold()))
    return 2 * sum(word in meant for word in said) > len(said)


async def adapt_examples(
    words: Sequence[str], english: str, language: str, examples: Sequence[ExampleSentence], llm: Any
) -> list[BandLine]:
    """*examples* reworded by the model to say the base form and fit.

    The model writes the whole sentence and the blank is made here: asked for the
    blank, it blanked the inflected form ("Hun ___ barnet" for passer), which nothing
    could tell from a right line. One that does not say the word as spelled is dropped.
    """
    if not examples:
        return []
    asked = examples[:_MAX_EXAMPLES]
    prompt = "\n".join(
        [f"Language: {language}", f"Word: {words[0]}", f"Meaning: {english}"]
        + [f"{i}. {e.l2} = {e.gloss}" for i, e in enumerate(asked, 1)]
        + [f'Every sentence is in {language} and contains exactly "{words[0]}".']
    )
    try:
        raw = await llm.complete(
            prompt,
            system_prompt=_ADAPT_SYSTEM_PROMPT.format(limit=_FRAME_MAX_CHARS - len("____") + len(words[0])),
            temperature=0.0,
            max_tokens=1500,
            call_site=CallSite.PICTURE_BAND,
        )
        replies = json.loads(raw[raw.index("[") : raw.rindex("]") + 1])
    except Exception as exc:  # noqa: BLE001 — the learner can still type a line
        logger.warning("picture band: no adapted line for %r: %s", words[0], exc)
        return []
    sentences = [
        ExampleSentence(sentence.strip(), meaning.strip())
        for reply in replies
        if isinstance(reply, dict)
        and reply.get("example") in range(1, len(asked) + 1)
        and isinstance(sentence := reply.get("sentence"), str)
        and isinstance(meaning := reply.get("english"), str)
        and not _half_english(sentence, meaning)
    ]
    return band_lines(words, sentences)
