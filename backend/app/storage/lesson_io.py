"""Story-JSON export/import for lesson authoring.

Story JSON is source; the Lesson blob in ``lessons.data_json`` is a build
artifact. Export reconstructs the editable Story JSON from a stored Lesson
(or returns the persisted exact source when present); import rebuilds a
Lesson through ``build_lesson_from_story`` — the same build step generation
uses — so authored and generated lessons are identical in shape.

Design: docs/lesson-authoring.md.
"""

from __future__ import annotations

import re

from app.audio.model_pin import KNOWN_GEMINI_MODELS, import_gemini_model
from app.exercises.types import STORY_DRILL_KINDS, exercise_type
from app.generation.drill_instructions import carries_hint, instruction_lines, instruction_voice
from app.generation.english_lines import l2_words_in_english, lesson_names
from app.generation.ids import mint_id
from app.generation.key_phrase_repeats import drop_taught_key_phrases
from app.generation.section_builder import drill_cue_speaker
from app.generation.story import build_lesson_from_story
from app.languages import english_line_refused
from app.models.language import Language
from app.models.lesson import (
    MARKED_WORD,
    Lesson,
    SectionType,
    extract_sentence_translations_from_translated,
    project_key_phrases,
    story_scenes,
)
from app.srs.function_words import sense_lemmas
from app.srs.lesson_cards import validate_cards, validate_exercises
from app.srs.tokenizer import tokenize
from app.storage.store import ContentStore


def _require(entry: object, path: str, fields: tuple[str, ...]) -> None:
    if not isinstance(entry, dict):
        raise ValueError(f"{path} must be an object")
    for field in fields:
        if field not in entry:
            raise ValueError(f"{path} is missing required field '{field}'")
        value = entry[field]
        # Every required field becomes TTS text (or a voice-map key); an empty
        # or non-string value passes a bare presence check but fails much later
        # at render time with an opaque error, so reject it here by name.
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{path}.{field} must be a non-empty string")


def _require_known_speaker(speaker: str, language: Language) -> None:
    """Reject a role the language's voice map does not name.

    ``section_builder._resolve_voice`` raises for exactly this case at build
    time; the door check reports it first, with the same wording, for a
    dialogue line and a drill's ``speaker`` / ``answer_speaker`` alike.
    """
    speaker = speaker.lower()
    if speaker not in language.tts_voice_map:
        raise ValueError(
            f"speaker '{speaker}' is not in the {language.code} voice map; "
            f"known roles: {', '.join(sorted(language.tts_voice_map))}"
        )


def _validate_take_role(take_role: object, scenes: list) -> None:
    """The take-a-role switch (tunatale-h0q3.12): an authored English instruction and name per speaking character.

    The narrator says them (the instruction before a character's tracks, the name at each
    change of speaker on a names track, tunatale-h0q3.92), so they are written by the
    author (only they know how a marked name is said in English and which
    pronoun fits), and a character with no line has nothing for the learner to say.
    """
    if not isinstance(take_role, dict):
        raise ValueError("take_role must be an object")
    if not isinstance(take_role.get("instructions"), dict):
        raise ValueError("take_role.instructions must be an object")
    if not scenes:
        raise ValueError("take_role needs scenes: there is no dialogue to take a role in")
    speaking = list(dict.fromkeys(line["character"] for scene in scenes for line in scene.get("lines", [])))
    for field in ("instructions", "names"):
        _validate_per_character(take_role, field, speaking)


def _validate_per_character(take_role: dict, field: str, speaking: list[str]) -> None:
    """``take_role.<field>``: a non-empty string for each speaking character, and for no one else.

    ``instructions`` is said before a character's tracks; ``names`` is how the
    narrator says the name at each change of speaker (tunatale-h0q3.92);
    ``instructions_l2`` is the instruction in the learner's language (tunatale-h0q3.16).
    """
    entries = take_role.get(field)
    if not isinstance(entries, dict):
        raise ValueError(f"take_role.{field} must be an object")
    for character in speaking:
        if character not in entries:
            raise ValueError(f"take_role.{field} has no entry for {character!r}, who speaks")
    for character, text in entries.items():
        if character not in speaking:
            raise ValueError(f"take_role.{field}.{character} names a character with no line")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"take_role.{field}.{character} must be a non-empty string")


# What a drill's narrator says in English (tunatale-h0q3.109): a word of the lesson's language may be
# marked in these, and is refused in them unmarked.
_ENGLISH_LINES = ("instruction", "instruction_note", "shown_english")


def _story_l2_texts(story: dict) -> list[str]:
    """Every line of its own language *story* says: key phrases, dialogue, and each drill's and exercise's forms."""
    texts = [kp.get("phrase", "") for kp in story.get("key_phrases") or [] if isinstance(kp, dict)]
    texts += [
        line.get("text", "")
        for scene in story_scenes(story)
        if isinstance(scene, dict)
        for line in scene.get("lines") or []
        if isinstance(line, dict)
    ]
    for drill in [*(story.get("drills") or []), *(story.get("exercises") or [])]:
        if isinstance(drill, dict):
            texts.append(drill.get("model") or "")
            texts += [
                step.get(k) or ""
                for step in drill.get("steps") or []
                if isinstance(step, dict)
                for k in ("cue", "answer")
            ]
    return [t for t in texts if isinstance(t, str)]


def _validate_english_line(text: str, path: str, language: Language | None, names: frozenset[str]) -> None:
    """A drill's English line: at most one marked word, a word and well formed, and no unmarked word of the lesson's.

    The narrator's voice reads a Cebuano word as English ("ako" as A-K-O, the owner,
    2026-12-17), so a line names one only when it is about it, marked ``{may}``.
    """
    marks = MARKED_WORD.findall(text)
    if "{" in MARKED_WORD.sub("", text) or "}" in MARKED_WORD.sub("", text):
        raise ValueError(f"{path} has a brace with no pair: mark a word as {{word}}")
    if len(marks) > 1:
        raise ValueError(f"{path} marks {len(marks)} words: one at most, the word the line is about")
    if marks and not re.fullmatch(r"[^\W\d_]+(?:['’-][^\W\d_]+)*", marks[0]):
        raise ValueError(f"{path} marks {marks[0]!r}: one word")
    if language is None:
        return
    for word in l2_words_in_english(text, language.code, names=names):
        advice = english_line_refused(language.code).get(word) or (
            f"say it in English, or mark it {{{word}}} if the line is about the word"
        )
        raise ValueError(f"{path} says {word!r} unmarked, which the English voice reads as English: {advice}")


def _validate_senses(line: dict, path: str, language: Language | None) -> None:
    """``senses``: what words of this line mean in it, as ``[[word position from 0, gloss], ...]`` (tunatale-iiwm.19).

    The reader, Grade and every badge asked for with this lesson read it, so a bad
    one breaks them all. With a *language*, a spelling that is several words
    (``sense_lemmas``) must be given a sense its table knows: one it does not know
    would drop the use's card without a word. And a line that says any sense says
    one for each such word, which also catches a position that is one word off.
    """
    senses = line["senses"]
    if not isinstance(senses, list):
        raise ValueError(f"{path} must be a list of [word position, gloss] pairs")
    words = tokenize(line["text"])
    given: dict[int, str] = {}
    for entry in senses:
        match entry:
            case [int(position), str(gloss)] if not isinstance(position, bool) and gloss.strip():
                pass
            case _:
                raise ValueError(f"{path}: {entry!r} is not a [word position, gloss] pair")
        if not 0 <= position < len(words):
            raise ValueError(f"{path}: {line['text']!r} has no word {position} (counted from 0)")
        if position in given:
            raise ValueError(f"{path} gives word {position} twice")
        given[position] = gloss
    if language is None or not given:
        return
    many = sense_lemmas(language.code)
    for position, word in enumerate(words):
        if word.casefold() not in many:
            continue
        if position not in given:
            raise ValueError(f"{path} gives no sense to {word!r}, word {position}: it is several words in one spelling")
        if not many.names_sense(word, given[position]):
            raise ValueError(f"{path}: {given[position]!r} is no sense of {word!r} that function_words.json knows")


def _validate_shown(drill: dict, path: str) -> None:
    """``shown`` and ``shown_english`` (tunatale-h0q3.109): the steps said for the learner, and the model's English."""
    steps = len(drill["steps"])
    if "shown" in drill:
        shown = drill["shown"]
        if not isinstance(shown, int) or isinstance(shown, bool) or not 1 <= shown < steps:
            raise ValueError(f"{path}.shown must be a whole number from 1 to {steps - 1}: the learner says the rest")
    if "shown_english" in drill:
        _require(drill, path, ("shown_english",))
        if "shown" not in drill:
            raise ValueError(f"{path}.shown_english needs shown: it is said before the steps shown")
        if not exercise_type(drill["kind"]).has_model:
            raise ValueError(f"{path}.shown_english is the model's English: only a substitution drill has a model")


def _validate_instructions_l2(story: dict, scenes: list, drills: list[dict], language: Language | None) -> None:
    """The opt-in to instructions in the learner's language (tunatale-h0q3.16).

    The narrator switches whole lines, so a hint written onto the end of one
    would stay in the way: it goes in the drill's ``instruction_note``. And the
    voice that says the instruction may not be the one that then says the drill's
    first cue, half a second later.
    """
    if story["instructions_l2"] is not True:
        raise ValueError("instructions_l2 must be true when present")
    if "take_role" in story:
        speaking = list(dict.fromkeys(line["character"] for scene in scenes for line in scene.get("lines", [])))
        _validate_per_character(story["take_role"], "instructions_l2", speaking)
    if language is None:
        return
    lines = instruction_lines(language)
    voice = instruction_voice(language)
    for i, drill in enumerate(drills):
        if carries_hint(drill.get("instruction") or "", lines):
            raise ValueError(
                f"drills[{i}].instruction goes on after a line the narrator says in {language.name}: "
                "put the hint in instruction_note"
            )
        speaker = drill_cue_speaker(drill, scenes)
        if language.tts_voice_map[speaker] == voice:
            raise ValueError(f"drills[{i}] is cued by {speaker!r}, the voice that says the instructions: name another")


def validate_story(story: object, language: Language | None = None) -> None:
    """Reject malformed Story JSON with a clear message (not a deep KeyError).

    Requirements mirror the hard key accesses in ``build_lesson_from_story``
    and the section builders — including ``lines[].translation``, which
    ``build_translated_section`` reads unconditionally. Required fields must be
    non-empty strings: they all end up as TTS phrases (a "" line renders fine
    at import and then breaks audio rendering).

    When a *language* is passed, an unknown ``lines[].speaker`` is rejected
    too — ``_resolve_voice`` raises for exactly that case at render time, and
    red over a warning is the user's standing preference. The same goes for an
    optional ``drills`` list (tunatale-h0q3.3): its ``kind`` must be one the
    builder knows, a substitution drill needs its ``model``, every drill needs
    steps with a cue and an answer, and a ``speaker`` / ``answer_speaker`` is a
    known role when a *language* is given.
    """
    if not isinstance(story, dict):
        raise ValueError("story must be a JSON object")
    if "gemini_model" in story and story["gemini_model"] not in KNOWN_GEMINI_MODELS:
        raise ValueError(f"gemini_model must be one of {sorted(KNOWN_GEMINI_MODELS)}, got {story['gemini_model']!r}")
    title = story.get("title")
    if title is not None and (not isinstance(title, str) or not title.strip()):
        raise ValueError("title must be a non-empty string when present")
    key_phrases = story.get("key_phrases", [])
    scenes = story.get("scenes", [])
    scenes_path = "scenes"
    take_role = story.get("take_role")
    if isinstance(take_role, dict) and "scenes" in take_role:
        # A Take a Role lesson (tunatale-h0q3.110): the dialogue's lines, for the learner's turns
        # alone. Anything beside them would be a second copy of the dialogue lesson's (its
        # scenes would mint every line again on Grade), or a part this lesson has no place for.
        for field in ("scenes", "key_phrases", "drills", "cards", "exercises"):
            if field in story:
                raise ValueError(f"a Take a Role lesson keeps its lines in take_role.scenes and has no {field}")
        scenes, scenes_path = take_role["scenes"], "take_role.scenes"
    if not isinstance(key_phrases, list):
        raise ValueError("key_phrases must be a list")
    if not isinstance(scenes, list):
        raise ValueError(f"{scenes_path} must be a list")
    if not key_phrases and not scenes and not story.get("drills") and not story.get("exercises"):
        raise ValueError("story needs at least one of 'key_phrases', 'scenes', 'drills' or 'exercises'")
    if not key_phrases and not scenes and not story.get("drills"):
        # Review R4 (tunatale-h0q3.86): no section to build; build_lesson_from_story refuses it too.
        raise ValueError("a story of exercises alone builds no lesson: add a key phrase, a scene or a drill")
    for i, kp in enumerate(key_phrases):
        _require(kp, f"key_phrases[{i}]", ("phrase", "translation"))
    known = set(language.tts_voice_map) if language is not None else None
    for i, scene in enumerate(scenes):
        _require(scene, f"{scenes_path}[{i}]", ("label",))
        lines = scene.get("lines", [])
        if not isinstance(lines, list):
            raise ValueError(f"{scenes_path}[{i}].lines must be a list")
        for j, line in enumerate(lines):
            _require(line, f"{scenes_path}[{i}].lines[{j}]", ("speaker", "text", "translation"))
            if known is not None:
                _require_known_speaker(line["speaker"], language)
            if "senses" in line:
                _validate_senses(line, f"{scenes_path}[{i}].lines[{j}].senses", language)
            if "character" in line or "take_role" in story:
                _require(line, f"{scenes_path}[{i}].lines[{j}]", ("character",))
    if "take_role" in story:
        _validate_take_role(story["take_role"], scenes)
    drills = story.get("drills", [])
    if not isinstance(drills, list):
        raise ValueError("drills must be a list")

    names = lesson_names(_story_l2_texts(story))

    def validate_drill(drill: dict, path: str) -> None:
        _require(drill, path, ("kind",))
        kind = drill["kind"]
        if kind not in STORY_DRILL_KINDS:
            raise ValueError(f"{path}.kind must be one of {', '.join(sorted(STORY_DRILL_KINDS))}")
        if exercise_type(kind).has_model:
            _require(drill, path, ("model",))
        for field in ("model_written", "model_english"):
            if field in drill:
                _require(drill, path, (field,))
        if exercise_type(kind).opening is None or "instruction" in drill:
            _require(drill, path, ("instruction",))
        if "instruction_note" in drill:
            _require(drill, path, ("instruction_note",))
        for field in ("speaker", "answer_speaker"):
            if field in drill:
                _require(drill, path, (field,))
                if known is not None:
                    _require_known_speaker(drill[field], language)
        steps = drill.get("steps")
        if not isinstance(steps, list) or not steps:
            raise ValueError(f"{path}.steps must be a non-empty list")
        for j, step in enumerate(steps):
            step_path = f"{path}.steps[{j}]"
            _require(step, step_path, ("cue", "answer"))
            _require(
                step,
                step_path,
                tuple(f for f in ("cue_written", "answer_written", "english", "cue_english") if f in step),
            )
        _validate_shown(drill, path)
        for field in _ENGLISH_LINES:
            if field in drill:
                _validate_english_line(drill[field], f"{path}.{field}", language, names)

    for i, drill in enumerate(drills):
        validate_drill(drill, f"drills[{i}]")
    if not isinstance(story.get("closing_drill", True), bool):
        raise ValueError("closing_drill must be true or false when present")
    if "instructions_l2" in story:
        _validate_instructions_l2(story, scenes, drills, language)
    exercises = story.get("exercises", [])
    validate_exercises(exercises, validate_drill)
    if "cards" in story:
        scene_texts = [line["text"] for scene in scenes for line in scene.get("lines", [])]
        # Each line's scene, as the 0-based position of that scene's first line.
        scene_start: list[int] = []
        for scene in scenes:
            scene_start += [len(scene_start)] * len(scene.get("lines", []))
        validate_cards(
            story["cards"],
            scene_texts=scene_texts,
            language=language,
            drill_count=len(drills),
            exercise_count=len(exercises),
            scene_start=scene_start,
        )


def export_lesson(store: ContentStore, lesson_id: str) -> dict:
    """Export a stored lesson as a self-describing editable Story-JSON file."""
    row = store.get_lesson_row(lesson_id)
    if row is None:
        raise KeyError(f"Lesson not found: {lesson_id}")
    lesson = Lesson.from_json(row["data_json"])
    # Prefer the exact persisted source (present on lessons built since
    # 2026-07); reconstruction is the fallback for legacy lessons.
    story = lesson.generation_metadata.get("story") or _reconstruct_story(lesson)
    return {
        "curriculum_id": row["curriculum_id"],
        "day": row["day"],
        "story": story,
    }


def export_review_session(store: ContentStore, session_id: str) -> dict:
    """Export a stored review session as its editable Story-JSON source.

    The mirror of :func:`export_lesson` on the session surface. The blob is the
    same shape, but the envelope differs by design: a session has no
    ``curriculum_id``/``day``, and it is keyed by its own id and date — the two
    things regeneration preserves (``store.delete_review_session_audio``).

    ⚠️ The lesson comes from ``store.get_review_session`` rather than
    ``row["data_json"]``: the row helper returns only the metadata columns, so
    the body is fetched and parsed by the store method that selects it.
    """
    row = store.get_review_session_row(session_id)
    if row is None:
        raise KeyError(f"Review session not found: {session_id}")
    lesson = store.get_review_session(session_id)
    # Prefer the exact persisted source (present on sessions built since the
    # story began being stored); reconstruction is the fallback for legacy ones.
    story = lesson.generation_metadata.get("story") or _reconstruct_story(lesson)
    return {
        "session_id": row["id"],
        "session_date": row["session_date"],
        "story": story,
    }


def _reconstruct_story(lesson: Lesson) -> dict:
    """Rebuild Story JSON from the expanded Lesson (legacy lessons lack a stored source).

    The NATURAL_SPEED section is the dialogue's canonical form: phrase 0 is the
    section title, each narrator/EN phrase afterwards opens a scene, and every
    L2 phrase is a line whose ``role`` is the original ``speaker``.
    """
    translations = lesson.generation_metadata.get(
        "sentence_translations"
    ) or extract_sentence_translations_from_translated(lesson)

    natural = next(
        (s for s in lesson.sections if s.section_type is SectionType.NATURAL_SPEED),
        None,
    )
    scenes: list[dict] = []
    phrases = natural.phrases[1:] if natural is not None else []
    for phrase in phrases:
        if phrase.role == "narrator" and phrase.language_code == "en":
            scenes.append({"label": phrase.text, "lines": []})
        elif scenes:
            scenes[-1]["lines"].append(
                {
                    "speaker": phrase.role,
                    "text": phrase.text,
                    "translation": translations.get(phrase.text, ""),
                }
            )

    token_glosses = lesson.generation_metadata.get("token_glosses", {})
    return {
        "title": lesson.title,
        "key_phrases": project_key_phrases(lesson.key_phrases),
        "scenes": scenes,
        "dialogue_glosses": [{"word": w, "translation": t} for w, t in token_glosses.items()],
        "morphology_focus": lesson.generation_metadata.get("morphology_focus", []),
    }


def import_lesson(store: ContentStore, file: dict, language: Language) -> tuple[str, Lesson]:
    """Rebuild and save a Lesson from a self-describing Story-JSON file.

    Append semantics: every import mints a fresh lesson id; the latest lesson
    per day wins (``get_latest_lesson_by_day``), exactly like regeneration.
    """
    story = file.get("story")
    validate_story(story, language=language)
    # The set the EXPORTED prompt asked for, not a fresh selection: recomputing
    # here diverges exactly when time has passed between paste-out and paste-back,
    # which is the case the check exists for (tunatale-fgeq.1). Absent means
    # unmeasurable, so the meter simply reports 0 of 0.
    curriculum = store.get_curriculum(file["curriculum_id"])
    review_words = curriculum.review_request(file["day"]) if curriculum is not None else ()
    story = drop_taught_key_phrases(store, file["curriculum_id"], file["day"], story, language.code)
    lesson = build_lesson_from_story(story, language=language, review_words=review_words)
    # The day's latest lesson is the one this replaces (latest wins): its model stands (review 2026-12-18 F1).
    current = store.get_latest_lesson_by_day(file["curriculum_id"], file["day"])
    lesson.gemini_model = import_gemini_model(store, story, current[0] if current is not None else None)
    lesson_id = mint_id(lesson.title)
    store.save_lesson(lesson_id, file["curriculum_id"], file["day"], lesson)
    sync_curriculum_day_title(store, file["curriculum_id"], file["day"], lesson.title)
    return lesson_id, lesson


def sync_curriculum_day_title(store: ContentStore, curriculum_id: str, day: int, title: str) -> None:
    curriculum = store.get_curriculum(curriculum_id)
    if curriculum is None:
        return
    for d in curriculum.days:
        if d.day == day:
            d.title = title
            break
    store.save_curriculum(curriculum_id, curriculum)
