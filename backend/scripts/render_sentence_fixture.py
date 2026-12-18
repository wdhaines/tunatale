#!/usr/bin/env python3
"""Render the parity fixture: each case's "TT Sentence" card front and back, by Anki's own engine (h0q3.81).

TT's Review card renders the notetype's template with a small TS renderer
(``frontend/src/lib/sentence-card/render.ts``). Its vitest compares that
renderer's output, case by case, with what Anki rendered here, so the two
cannot disagree unnoticed. Each case's fields come from the builders sync writes
notes with (``app.srs.sentence_note``), on literal inputs.

Run with the anki package, which the app never imports::

    cd backend && uv run --with anki python scripts/render_sentence_fixture.py

Rerun after any edit to ``app/cards/sentence_notetype.py`` (``dump_sentence_template.py
--check`` fails until you do), or to the cases below.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cards.sentence_notetype import AFMT, CSS, FIELD_NAMES, NAME, QFMT  # noqa: E402
from app.srs.drill_card import DrillCard, DrillStep, drill_cards  # noqa: E402
from app.srs.sentence_card import Cue, CueLine, Gloss, SentenceCard, blank_span  # noqa: E402
from app.srs.sentence_note import PICTURE_MEDIA, cloze_ords, drill_note_fields, sentence_note_fields  # noqa: E402
from scripts.dump_sentence_template import FIXTURE_PATH, template  # noqa: E402

LINE = SentenceCard(
    lesson_id="wolff-1",
    line_index=4,
    speaker="Ínting",
    text="Nâa ba si Místir Abáya?",
    spoken="Nâa ba si Místir Abáya?",
    english="Is Mr. Abaya there?",
    glosses=(Gloss("nâa", "there (near you)"), Gloss("ba", "_question_ particle")),
    cue=Cue(
        speaker="Inday",
        text="Únsa may átò?",
        spoken="Únsa may átò?",
        english="What can I do for you?",
        glosses=(Gloss("únsa", "what"),),
    ),
)
NAA = LINE.with_blank(blank_span(LINE.text, "nâa"), "there (near you)")
BA = LINE.with_blank(blank_span(LINE.text, "ba"), "yes/no _question_ particle")
OPENER = SentenceCard(
    lesson_id="wolff-1",
    line_index=1,
    speaker="Inday",
    text="Maáyung búntag.",
    spoken="Maáyung búntag.",
    english="Good morning.",
    glosses=(Gloss("maáyu", "good"), Gloss("búntag", "morning")),
    picture="wolff1_opener.png",
)
SAME = SentenceCard(
    lesson_id="wolff-1",
    line_index=7,
    speaker="Inday",
    text="Ania na <ang> sulat.",
    spoken="Ania na ang sulat.",
    english="Here is the letter & the card.",
    glosses=(),
    cue=Cue(speaker="Inday", text="Kadiyút.", spoken="Kadiyút.", english="Just a moment."),
)
#: A generated line cued by the narrator: lettered speaker, no cue label (tunatale-h0q3.75).
NARRATED = SentenceCard(
    lesson_id="dag-1",
    line_index=2,
    speaker="A",
    text="Maáyung búntag.",
    spoken="Maáyung búntag.",
    english="Good morning.",
    glosses=(Gloss("búntag", "morning"),),
    cue=Cue(
        speaker="",
        text="Búntag na.",
        spoken="Búntag na.",
        english="It is morning.",
        glosses=(Gloss("búntag", "morning"),),
    ),
)
#: A cue another card shares, so the front plays the line before it first (tunatale-fo9q).
SHARED_CUE = SentenceCard(
    lesson_id="wolff-3",
    line_index=4,
    speaker="Perla",
    text="Tuas Banawa.",
    spoken="Tuas Banawa.",
    english="Over in Banawa.",
    glosses=(Gloss("tuas", "over there"),),
    cue=Cue(
        speaker="Miss Wilby",
        text="Oo.",
        spoken="Oo.",
        english="Yes.",
        before=(
            CueLine(
                "Perla",
                "female-5",
                "Aa, kadtong abangan natos balay?",
                "Aa, kadtong abangan natos balay?",
                "Ah, the one we are going to rent the house from?",
            ),
        ),
    ),
)

NO_CUE = SentenceCard(
    lesson_id="wolff-2",
    line_index=3,
    speaker="Pedro",
    text="Muadtu ku sa merkádu.",
    spoken="Muadtu ku sa merkádu.",
    english="I'll go to the market.",
    glosses=(Gloss("merkádu", "market"),),
)
NO_CUE_BLANK = NO_CUE.with_blank(blank_span(NO_CUE.text, "merkádu"), "market")

SUBSTITUTION = {
    "kind": "substitution",
    "model": "Han er her.",
    "steps": [
        # Part English (tunatale-h0q3.79), drawn as layout A on the back (h0q3.105).
        {"cue": "hun", "answer": "Hun er her.", "english": "She is here.", "cue_english": "she"},
        {"cue": "de", "answer": "De er her.", "english": "They are here.", "cue_english": "they"},
        {"cue": "vi", "answer": "Vi er der.", "english": "We are there."},
    ],
}
TRANSFORMATION = {
    "kind": "transformation",
    "instruction": "Ask where.",
    "steps": [
        {"cue": "Han er der.", "answer": "Hvor er han?"},
        {"cue": "Hun er her.", "answer": "Hvor er hun?"},
    ],
}
CHOICE = {
    "kind": "choice",
    "title": "Wolff 1 · exercise IV",
    "grammar": "1 A 2",
    "choices": ["dinhi", "diha", "didto"],
    "picture": "wolff1_p21.png",
    "steps": [
        {
            "item": 1,
            "answer": "[Nâa] siya [dinhi].",
            "also": "diha",
            "who": "C → A",
            "english": "He is here.",
        },
        {"item": 2, "cue": "Asa si Pedro?", "answer": "[Didto] siya.", "english": "He's there."},
    ],
}
AFFIX = DrillCard(
    card_set="affix-mo-mi",
    drill=1,
    kind="substitution",
    model="Mokaon ko.",
    steps=(DrillStep("inom", "Moinom ko.", "I'll drink."), DrillStep("lakaw", "Molakaw ko.", "I'll walk.")),
)


def _line(cards: list[SentenceCard], of: SentenceCard, *, takes: bool = True) -> tuple[list[str], int]:
    ords = cloze_ords(cards)
    fields = sentence_note_fields(
        cards,
        cue_audio="cue.mp3" if takes and cards[0].cue else None,
        answer_audio="answer.mp3" if takes else None,
        source=f"{of.lesson_id} · line {of.line_index}",
        ords=ords,
        cue_before_audio=[f"before_{k}.mp3" if takes else None for k in range(1, len(cards[0].cue.before) + 1)]
        if cards[0].cue
        else None,
    )
    return fields, ords[of.key] - 1


def _drill(card: DrillCard, passed: int, source: str, picture: bool = True) -> tuple[list[str], int]:
    view = card.view(passed)
    kinds = (view.before_cue_media, view.before_media, view.cue_media, view.answer_media)
    media = {k: f"{k}.mp3" for k in kinds if k}
    if picture and view.picture:
        media[PICTURE_MEDIA] = view.picture
    return drill_note_fields(view, media=media, source=source), 0


def cases() -> dict[str, tuple[list[str], int]]:
    (sub,) = drill_cards("wolff-1-practice", 1, SUBSTITUTION)
    (trans,) = drill_cards("wolff-1-practice", 2, TRANSFORMATION)
    (choice,) = drill_cards("wolff-1-practice", 1, CHOICE, exercise=True)
    no_picture = DrillCard(**{**choice.__dict__, "picture": ""})
    return {
        "opener-picture": _line([OPENER], OPENER),
        "cue-whole-line": _line([LINE], LINE),
        "cue-whole-line-nested-blanks": _line([NAA, BA, LINE], LINE),
        "one-word-blank": _line([NAA, BA, LINE], NAA),
        "second-blank": _line([NAA, BA, LINE], BA),
        "same-speaker": _line([SAME], SAME, takes=False),
        "narrator-cue": _line([NARRATED], NARRATED),
        "shared-cue-line-before": _line([SHARED_CUE], SHARED_CUE),
        "line-no-cue": _line([NO_CUE_BLANK, NO_CUE], NO_CUE_BLANK),
        "substitution-drill": _drill(sub, 1, "Wolff 1 practice · drill 1"),
        "transformation-drill": _drill(trans, 1, "Wolff 1 practice · drill 2"),
        "affix-drill": _drill(AFFIX, 0, "Affix drill: mo- / mi-"),
        "exercise-choices": _drill(choice, 0, "Wolff 1 · exercise IV"),
        "exercise-question": _drill(choice, 1, "Wolff 1 · exercise IV"),
        "exercise-no-picture": _drill(no_picture, 0, "Wolff 1 · exercise IV"),
    }


_STYLE = re.compile(r"<style>.*?</style>", re.DOTALL)


def main() -> int:
    from anki.collection import Collection  # the anki package: this script only, never the app

    with tempfile.TemporaryDirectory() as tmp:
        col = Collection(str(Path(tmp) / "fixture.anki2"))
        mm = col.models
        model = mm.new(NAME)
        model["type"] = 1  # cloze
        for name in FIELD_NAMES:
            mm.add_field(model, mm.new_field(name))
        tmpl = mm.new_template(NAME)
        tmpl["qfmt"], tmpl["afmt"] = QFMT, AFMT
        mm.add_template(model, tmpl)
        model["css"] = CSS
        mm.add(model)
        model = mm.by_name(NAME)
        out = []
        for name, (fields, ord_) in cases().items():
            note = col.new_note(model)
            for field, value in zip(FIELD_NAMES, fields, strict=True):
                note[field] = value
            col.add_note(note, 1)
            card = next(c for c in note.cards() if c.ord == ord_)
            rendered = card.render_output(reload=True)
            out.append(
                {
                    "name": name,
                    "fields": dict(zip(FIELD_NAMES, fields, strict=True)),
                    "ord": ord_,
                    "front": _STYLE.sub("", rendered.question_text),
                    "back": _STYLE.sub("", rendered.answer_text),
                    "front_av": [getattr(t, "filename", "") for t in rendered.question_av_tags],
                    "back_av": [getattr(t, "filename", "") for t in rendered.answer_av_tags],
                }
            )
        col.close(downgrade=False)
    import anki.buildinfo

    data = {"sha256": template()["sha256"], "anki": anki.buildinfo.version, "cases": out}
    FIXTURE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Wrote {FIXTURE_PATH}: {len(out)} cases, anki {anki.buildinfo.version}")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI guard
    sys.exit(main())
