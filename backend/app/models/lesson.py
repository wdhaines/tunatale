"""Lesson, Section, and Phrase domain models.

Pimsleur lesson format ported from micro-demo-0.0/tunatale/core/models/.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum

from app.common.titles import strip_day_prefix
from app.models.language import NARRATOR_VOICE


def _phrase_from_dict(d: dict) -> Phrase:
    """Build a Phrase from a JSON dict, normalizing syllable_span back to tuple."""
    d = dict(d)
    span = d.get("syllable_span")
    if isinstance(span, list):
        d["syllable_span"] = tuple(span)
    # The stress is written as a JSON list like syllable_span; a lesson stored
    # before this key existed simply has no ``stressed`` and reads back None.
    stress = d.get("stressed")
    if isinstance(stress, list):
        d["stressed"] = tuple(stress)
    return Phrase(**d)


@dataclass
class KeyPhraseInfo:
    """A key phrase with its L1 translation, stored on the Lesson for deferred SRS registration."""

    phrase: str
    translation: str


def project_key_phrases(key_phrases: Iterable[KeyPhraseInfo]) -> list[dict[str, str]]:
    """Project key phrases to the ``{"phrase", "translation"}`` shape every serializer emits.

    Shared by the lesson store, the API serializers and the SRS transcript
    response so the shape is defined once beside the model.
    """
    return [{"phrase": kp.phrase, "translation": kp.translation} for kp in key_phrases]


class SectionType(Enum):
    """Pimsleur section types for each lesson.

    The bilingual sections come in two orderings: TRANSLATED / SLOW_TRANSLATED
    play the L2 line first then its English translation; EN_TRANSLATED /
    SLOW_EN_TRANSLATED play the English translation first then the L2 line.

    AFFIX_DRILL is the section the lesson drills in: a rule-built drill on one
    affix pattern (``app.generation.affix_drill``), where the narrator asks for
    a form, the learner says it into a pause, and the answer follows. A story
    that authors its own ``drills`` gets them in the same section type
    (``section_builder.build_story_drill_section``) — same player phase, and
    the same cue and pause rules.

    TAKE_ROLE is the learner playing one character of the dialogue
    (tunatale-h0q3.12): one section per (character, cue form), built when the
    story carries ``take_role`` (``section_builder.build_take_role_sections``).
    The section's ``role`` names the character and ``english_cue`` the cue form.
    Its lines are copies of the Natural Speed and English Before phrases, so a
    render adds no clip of the dialogue.
    """

    KEY_PHRASES = "key_phrases"
    NATURAL_SPEED = "natural_speed"
    SLOW_SPEED = "slow_speed"
    TRANSLATED = "translated"
    SLOW_TRANSLATED = "slow_translated"
    EN_TRANSLATED = "en_translated"
    SLOW_EN_TRANSLATED = "slow_en_translated"
    AFFIX_DRILL = "affix_drill"
    TAKE_ROLE = "take_role"


# The ``Phrase.role`` of a drill line that asks the learner for a form. It is
# what tells the pause calculator to wait for an answer rather than for the next
# line: a prompt and the narrator's other English are otherwise the same phrase.
DRILL_PROMPT_ROLE = "prompt"

# The drill's grammar hint, which may follow its one ``narrator`` instruction,
# always in English and in the narrator's voice (tunatale-h0q3.16). A role of its
# own because the player counts drills by their ``narrator`` lines.
INSTRUCTION_NOTE_ROLE = "instruction_note"

# A drill that opens with its first steps done for the learner (tunatale-h0q3.109):
# the narrator's English inside that opening (the model's English, "Listen.",
# "Next", "Now you."), and the steps said for the learner, a cue and its answer. Not
# ``prompt`` and ``answer``: the player counts the learner's steps by their prompts.
# START_SENTENCE is the last shown answer said again after "Now you.", because the
# learner's first cue changes that sentence (tunatale-3rhp).
DRILL_OPENING_ROLE = "opening"
DRILL_SHOWN_CUE_ROLE = "shown_cue"
DRILL_SHOWN_ANSWER_ROLE = "shown_answer"
DRILL_START_SENTENCE_ROLE = "start_sentence"
INSTRUCTION_FOLLOWER_ROLES = frozenset({INSTRUCTION_NOTE_ROLE, DRILL_OPENING_ROLE})

# A word of the learner's language inside an English line, marked ``{may}``
# (tunatale-h0q3.109): said in the key-phrase voice, joined to the English around it
# (``synth_plan.cut_marked_words``). One word a line, the line's subject.
MARKED_WORD = re.compile(r"\{([^{}]*)\}")


def unmarked(text: str) -> str:
    """*text* as a screen shows it: a marked word without its braces."""
    return MARKED_WORD.sub(r"\1", text)


def marked_pieces(text: str) -> list[tuple[str, bool]]:
    """*text* cut at its marks: each piece with whether it is the marked word, in order.

    A piece with no word in it (the "." after a final mark) is dropped, and the
    spaces at a cut go with it: the pieces are said one after another.
    """
    pieces: list[tuple[str, bool]] = []
    for i, piece in enumerate(MARKED_WORD.split(text)):
        piece = piece.strip()
        if i % 2 or re.search(r"\w", piece):
            pieces.append((piece, bool(i % 2)))
    return pieces


# The other roles of a TAKE_ROLE section's lines (tunatale-h0q3.12). A line of
# the learner's character is an ANSWER: the learner says it into the pause
# after it. ANSWER_NEXT is the learner's line that another of theirs follows,
# so the pause holds room to say it and then to find the next. CONTEXT is a
# line of another character that cues nothing: it is heard, then the next.
TAKE_ROLE_ANSWER = "answer"
TAKE_ROLE_ANSWER_NEXT = "answer_next"
TAKE_ROLE_CONTEXT = "context"
# The narrator saying a character's name before their turn, on a names track
# (tunatale-h0q3.92). NAME is another character's (or, with English cues, any
# character's); YOUR_TURN is the learner's own on a Cebuano-cue track, where
# it is the signal to speak, so the think pause follows it.
TAKE_ROLE_NAME = "name"
TAKE_ROLE_YOUR_TURN = "your_turn"
# The narrator's "Next" before each later line of the learner's multi-line turn
# (owner 2026-12-08/09, tunatale-h0q3.96). It is the cue for that line, so the
# think pause follows it, and it stays in the turn's cue item. Since it exists a
# builder makes no ANSWER_NEXT; that role and its pause remain for lessons
# stored before it.
TAKE_ROLE_NEXT = "next"
TAKE_ROLE_NEXT_TEXT = "Next"


@dataclass
class Phrase:
    """A single phrase with TTS voice settings."""

    text: str
    voice_id: str
    language_code: str
    rate: str = "+0%"
    pitch: str = "+0Hz"
    volume: str = "+0%"
    role: str = ""
    source_word: str | None = None
    syllable_span: tuple[int, int] | None = None
    upos: str = ""
    # The narrator's focus: the span of ``text`` its English carries as stress,
    # a span of a drill step's own text (``generation.affix_drill.DrillStep``).
    # None for every target-language line — only the English is ever stressed.
    stressed: tuple[int, int] | None = None


@dataclass
class Section:
    """A section within a lesson, grouping phrases of the same Pimsleur type."""

    section_type: SectionType
    phrases: list[Phrase] = field(default_factory=list)
    # A TAKE_ROLE section's character, and whether its cues are English
    # (``True``) or the line before (``False``). Unset on every other section,
    # and left out of the stored form at these defaults, so a lesson without
    # take-a-role is stored byte for byte as it was before them.
    role: str | None = None
    english_cue: bool = False
    # Whether the narrator names the speaker at each change of turn (tunatale-h0q3.92).
    names: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.section_type, SectionType):
            raise ValueError(f"section_type must be a SectionType enum, got {type(self.section_type)}")


def story_gloss_words(story: dict, kinds: Iterable[str]) -> frozenset[str]:
    """The words a Story JSON's dialogue glosses mark as one of *kinds* (``name``, ``loan``;
    tunatale-lat6), folded as the drill compares words: no case, hyphens or end punctuation."""
    wanted = frozenset(kinds)
    words = (
        str(g.get("word") or g.get("lemma") or "").casefold().replace("-", "").strip(".,!?;:")
        for g in story.get("dialogue_glosses", [])
        if isinstance(g, dict) and g.get("kind") in wanted
    )
    return frozenset(words) - {""}


def _story_reading(story: dict, field_name: str) -> dict[str, str]:
    return {
        str(g["word"]).casefold(): str(g[field_name])
        for g in story.get("dialogue_glosses", [])
        if isinstance(g, dict) and g.get("word") and g.get(field_name)
    }


def story_hosts(story: dict) -> dict[str, str]:
    """A course word's host, by the casefolded word: its lemma in that lesson (tunatale-h0q3.65).

    A course converter writes it from the book's own build-up rows (Wolff splits
    'nang' into nà + the linker), so the lemmatizer's guess (manang) never picks the card.
    """
    return _story_reading(story, "host")


def story_line_characters(story: dict) -> list[tuple[str, str | None]]:
    """Each dialogue line the Natural Speed section keeps, as (text, character), in order (tunatale-h0q3.97).

    The section builder's own filter (``section_builder._build_translated_phrases``
    without translations): a scene with a label, a line with a speaker and a text.
    The character is ``None`` where the line names none (narration, a generated story).
    """
    lines: list[tuple[str, str | None]] = []
    for scene in story.get("scenes") or []:
        if not isinstance(scene, dict) or not scene.get("label"):
            continue
        for line in scene.get("lines", []):
            if not isinstance(line, dict) or not line.get("speaker") or not line.get("text"):
                continue
            character = line.get("character")
            lines.append((line["text"], (character.strip() or None) if isinstance(character, str) else None))
    return lines


def story_line_senses(story: dict) -> list[tuple[str, dict[int, str]]]:
    """Each dialogue line the Natural Speed section keeps, as (text, its words' senses), in order (tunatale-iiwm.19).

    ``senses`` is ``[[word position from 0, gloss], ...]``: what a word means in this
    line, where that is not the one gloss the lesson gives its spelling. The same
    lines as :func:`story_line_characters`.
    """
    return [
        (line["text"], {int(position): gloss for position, gloss in line.get("senses") or []})
        for scene in story.get("scenes") or []
        if isinstance(scene, dict) and scene.get("label")
        for line in scene.get("lines", [])
        if isinstance(line, dict) and line.get("speaker") and line.get("text")
    ]


#: The dialogue gloss kinds a name carries: a person, and any other name (a place, a title, a brand).
NAME_KINDS = frozenset({"name", "person"})


def _marked_words(story: dict, kinds: Iterable[str]) -> frozenset[str]:
    """The tokens, casefolded, whose gloss says one of *kinds*."""
    return frozenset(
        str(g["word"]).casefold()
        for g in story.get("dialogue_glosses", [])
        if isinstance(g, dict) and g.get("word") and g.get("kind") in kinds
    )


def story_lemmas(story: dict) -> dict[str, str]:
    """The lemma a lesson fixes for a word, by the casefolded word: its host, or the word itself
    when the lesson marks it a name or a loan (the table read Kapitol as ka- + pitol; tunatale-iiwm.13)."""
    return {w: w for w in _marked_words(story, NAME_KINDS | {"loan"})} | story_hosts(story)


def story_people(story: dict) -> frozenset[str]:
    """The people's names in a lesson, which are never offered as cards (owner, 2026-11-29)."""
    return _marked_words(story, {"person"})


def story_markers(story: dict) -> dict[str, tuple[str, ...]]:
    """The markers a course word joins to its host, by the casefolded word (tunatale-u8nz.37).

    A course converter writes them from the book's build-up rows: ``kog`` is ko +
    ``["og"]``, ``mang`` is man + ``["ang"]``. A word without the field names none.
    """
    return {
        str(g["word"]).casefold(): tuple(str(m) for m in g["markers"])
        for g in story.get("dialogue_glosses", [])
        if isinstance(g, dict) and g.get("word") and isinstance(g.get("markers"), list)
    }


def story_parts(story: dict) -> dict[str, str]:
    """A course word's parts line, by the casefolded word ('nà that + -ng linker (nga)')."""
    return _story_reading(story, "parts")


def story_drill_spellings(story: dict) -> dict[str, str]:
    """The written spelling of each text the lesson's own drills speak (tunatale-h0q3.63), by the spoken text.

    A text written two ways in one lesson is left out: it is shown as spoken.
    """
    written: dict[str, str] = {}
    clashing: set[str] = set()
    for drill in story.get("drills") or []:
        parts = [(drill, "model"), *((step, k) for step in drill["steps"] for k in ("cue", "answer"))]
        for part, key in parts:
            spoken, spelled = part.get(key), part.get(f"{key}_written")
            if spoken and spelled and written.setdefault(spoken, spelled) != spelled:
                clashing.add(spoken)
    return {spoken: spelled for spoken, spelled in written.items() if spoken not in clashing}


def story_scenes(story: dict) -> list:
    """The dialogue a story SAYS: its ``scenes``, or a Take a Role lesson's ``take_role.scenes`` (tunatale-h0q3.110).

    Only the readers that build what a lesson speaks read a role lesson's lines through here
    (its sections, their readings, the normaliser, validation). The readers that offer cards
    (Grade's sentence lines, the lesson card list, the card part of a price) read
    ``story["scenes"]`` on purpose: a role lesson's lines are already the dialogue lesson's cards.
    """
    scenes = story.get("scenes")
    if scenes:
        return scenes
    take_role = story.get("take_role")
    if isinstance(take_role, dict) and isinstance(take_role.get("scenes"), list):
        return take_role["scenes"]
    return []


def story_said(story: dict) -> dict[str, str]:
    """How each text the lesson speaks is SAID, by the spoken text (tunatale-h0q3.99).

    A story may give, beside a line, its ``said`` form: the same words one for
    one, spelled the way they sound (Wolff's phonemic spelling for a Cebuano
    course). Key phrases and scene lines carry ``said``; a drill's model, cues
    and answers carry ``model_said``, ``cue_said`` and ``answer_said``. A text
    said two ways in one lesson is left out: it is read from its letters.
    """
    parts: list[tuple[dict, str, str]] = [(p, "phrase", "said") for p in story.get("key_phrases") or []]
    parts += [(line, "text", "said") for scene in story_scenes(story) for line in scene.get("lines") or []]
    for drill in story.get("drills") or []:
        parts.append((drill, "model", "model_said"))
        parts += [(step, k, f"{k}_said") for step in drill.get("steps") or [] for k in ("cue", "answer")]
    said: dict[str, str] = {}
    clashing: set[str] = set()
    for part, key, said_key in parts:
        spoken, form = part.get(key), part.get(said_key)
        if spoken and form and said.setdefault(spoken, form) != form:
            clashing.add(spoken)
    return {spoken: form for spoken, form in said.items() if spoken not in clashing}


def lesson_story(lesson: Lesson) -> dict:
    """The Story JSON a lesson was built from, or ``{}``."""
    return (lesson.generation_metadata or {}).get("story") or {}


def lesson_drills(lesson: Lesson) -> list[dict]:
    """The drills *lesson* says in a story file's shape: the author's, then the one built for it (tunatale-frl5.3).

    A built drill is kept in ``generation_metadata["practice"]``, never in the
    story, so an export stays what the author wrote. The readers that offer
    cards read ``story["drills"]`` on purpose: a built drill makes none.
    """
    metadata = lesson.generation_metadata or {}
    story = metadata.get("story")
    authored = story.get("drills") if isinstance(story, dict) else None
    built = (metadata.get("practice") or {}).get("drills") or []
    return [*(authored if isinstance(authored, list) else []), *built]


@dataclass
class Lesson:
    """A complete TunaTale audio lesson."""

    title: str
    language_code: str
    sections: list[Section] = field(default_factory=list)
    narrator_voice: str = NARRATOR_VOICE
    key_phrases: list[KeyPhraseInfo] = field(default_factory=list)
    generation_metadata: dict = field(default_factory=dict)
    # ``thematic`` (a story) or ``grammar`` (an affix drill and nothing else);
    # the same two values as ``CurriculumDay.kind``. On the lesson too, so that
    # whatever holds a lesson knows what it is without finding its day.
    kind: str = "thematic"
    # The Gemini TTS model this lesson's clips are rendered with (tunatale-tegj.4).
    # ``None`` until its first render pins the configured one; every lesson stored
    # before the pin existed is backfilled to 2.5 when its store opens. One model
    # per lesson (owner, 2026-12-09): changing it re-renders the whole lesson.
    gemini_model: str | None = None

    def __post_init__(self) -> None:
        # The story LLM writes its own (unreliable) day number into the title;
        # the UI numbers days from their position instead. See app/common/titles.py.
        self.title = strip_day_prefix(self.title)

    def to_json(self) -> str:
        data = {
            "title": self.title,
            "language_code": self.language_code,
            "kind": self.kind,
            "narrator_voice": self.narrator_voice,
            # Written even when None: an explicit null is a lesson made after the
            # pin existed, which the store's backfill must leave alone.
            "gemini_model": self.gemini_model,
            "key_phrases": project_key_phrases(self.key_phrases),
            "sections": [
                {
                    "section_type": s.section_type.value,
                    **({"role": s.role} if s.role is not None else {}),
                    **({"english_cue": True} if s.english_cue else {}),
                    **({"names": True} if s.names else {}),
                    "phrases": [
                        {
                            "text": p.text,
                            "voice_id": p.voice_id,
                            "language_code": p.language_code,
                            "rate": p.rate,
                            "pitch": p.pitch,
                            "volume": p.volume,
                            "role": p.role,
                            "source_word": p.source_word,
                            "syllable_span": list(p.syllable_span) if p.syllable_span is not None else None,
                            "upos": p.upos,
                            "stressed": list(p.stressed) if p.stressed is not None else None,
                        }
                        for p in s.phrases
                    ],
                }
                for s in self.sections
            ],
            "generation_metadata": self.generation_metadata,
        }
        return json.dumps(data, ensure_ascii=False)

    @classmethod
    def from_json(cls, json_str: str) -> Lesson:
        data = json.loads(json_str)
        sections = [
            Section(
                section_type=SectionType(s["section_type"]),
                phrases=[_phrase_from_dict(p) for p in s["phrases"]],
                role=s.get("role"),
                english_cue=bool(s.get("english_cue", False)),
                names=bool(s.get("names", False)),
            )
            for s in data.get("sections", [])
        ]
        key_phrases = [KeyPhraseInfo(**kp) for kp in data.get("key_phrases", [])]
        return cls(
            title=data["title"],
            language_code=data["language_code"],
            sections=sections,
            narrator_voice=data.get("narrator_voice", NARRATOR_VOICE),
            key_phrases=key_phrases,
            generation_metadata=data.get("generation_metadata", {}),
            kind=data.get("kind", "thematic"),
            gemini_model=data.get("gemini_model"),
        )


# Which part of a lesson each section type belongs to, for the curriculum page's
# row outline. The bilingual and slow variants are all the dialogue: the learner
# sees one dialogue, not six recordings of it.
_OUTLINE_PART = {
    SectionType.KEY_PHRASES: "key_phrases",
    SectionType.NATURAL_SPEED: "dialogue",
    SectionType.SLOW_SPEED: "dialogue",
    SectionType.TRANSLATED: "dialogue",
    SectionType.SLOW_TRANSLATED: "dialogue",
    SectionType.EN_TRANSLATED: "dialogue",
    SectionType.SLOW_EN_TRANSLATED: "dialogue",
    SectionType.AFFIX_DRILL: "drill",
    # The learner's turn in the dialogue they already have: the row shows the
    # dialogue, not a seventh recording of it.
    SectionType.TAKE_ROLE: "dialogue",
}


#: The passes a dialogues-only run plays, by the name the learner's switches use (tunatale-h0q3.119).
DIALOGUE_PASSES = {
    "natural": SectionType.NATURAL_SPEED,
    "enunciated": SectionType.SLOW_SPEED,
    "english": SectionType.TRANSLATED,
}


def has_dialogue_pass(lesson: Lesson) -> bool:
    """Whether *lesson* is a dialogue lesson: it has one of the three passes, not only the learner's turns."""
    return any(s.section_type in DIALOGUE_PASSES.values() for s in lesson.sections)


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _shown(drill: dict) -> int:
    """How many of *drill*'s first steps are said for the learner: ``shown``, or none."""
    shown = drill.get("shown")
    return shown if isinstance(shown, int) and not isinstance(shown, bool) else 0


def lesson_outline(lesson: Lesson) -> dict:
    """What a lesson holds, for a curriculum row that opens in place (tunatale-cs3p).

    ``parts`` are the distinct parts in section order; ``drills`` are the drills
    the story authored and the one built for it (:func:`lesson_drills`), each as its
    kind, model sentence, instruction (as shown: a marked word without its
    braces) and the count of steps the learner says (the shown ones are said
    for them). Only a substitution drill
    has a model; a transformation has an instruction, a question-and-answer
    drill neither (``section_builder.Drill``). An affix drill asked in English has
    the part but no drills. ``generation_metadata`` is free-form JSON, so
    an entry without a steps list is skipped and a non-text field reads as "".
    """
    parts: list[str] = []
    for section in lesson.sections:
        part = _OUTLINE_PART[section.section_type]
        # A lesson of the learner's turns alone is Take a Role, with no dialogue of its own (tunatale-h0q3.110).
        if all(s.section_type is SectionType.TAKE_ROLE for s in lesson.sections):
            part = "take_role"
        if part not in parts:
            parts.append(part)
    drills = [
        {
            "kind": _text(d.get("kind")),
            "model": _text(d.get("model")),
            "instruction": unmarked(_text(d.get("instruction"))),
            # The steps the learner says: a drill that shows its first ones goes on after them.
            "steps": len(d["steps"]) - _shown(d),
        }
        for d in lesson_drills(lesson)
        if isinstance(d, dict) and isinstance(d.get("steps"), list)
    ]
    return {"parts": parts, "drills": drills}


def extract_sentence_translations_from_translated(lesson: Lesson) -> dict[str, str]:
    """Recover {L2_sentence: EN_translation} from a stored Lesson's TRANSLATED section.

    Used to backfill `generation_metadata['sentence_translations']` on lessons
    generated before that field existed. The TRANSLATED section emits
    alternating L2/EN phrases (with stray EN-EN label lines like
    "Translated"/"At the Cafe" at the top); we pair each L2 phrase with the
    immediately-following EN phrase. First occurrence wins on duplicate L2 keys.
    """
    out: dict[str, str] = {}
    l2_code = lesson.language_code
    for section in lesson.sections:
        if section.section_type is not SectionType.TRANSLATED:
            continue
        phrases = section.phrases
        for i in range(len(phrases) - 1):
            cur, nxt = phrases[i], phrases[i + 1]
            if cur.language_code == l2_code and nxt.language_code == "en" and cur.text and cur.text not in out:
                out[cur.text] = nxt.text
    return out
