"""Price, and with ``--go`` synthesize, the speech of a lesson file's exercise cards (tunatale-h0q3.45).

A course exercise is in no lesson audio (design ``design-h0q3.45-exercise-cards-2026-12.md`` § S4),
so its clips are made here, once, into the TTS cache; the mint and the listen then attach
them as they do a drill's takes. Nothing here touches a database.

Without ``--go`` it prints what is missing and its price, and stops: quote the
incremental figure before any render (``.claude/rules/paid-vendors.md``). With
``--go`` it sends only the clips the cache lacks, so a second run sends nothing.

Run from ``backend/``::

    uv run python scripts/voice_exercises.py --language ceb ~/Books/wolff/tt/wolff-01-practice-2.json
    uv run python scripts/voice_exercises.py --language ceb ~/Books/wolff/tt/wolff-01-practice-2.json --go

A file is a lesson import file (``{"curriculum_id", "day", "story"}``) or a bare story.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from app.audio.exercise_card_audio import exercise_lesson, price_exercises, synthesize_exercises
from app.audio.tts_factory import get_tts_service
from app.config import settings
from app.languages import get_language
from app.srs.drill_card import drill_card
from app.srs.lesson_cards import lesson_cards
from app.storage.lesson_io import validate_story


def _lessons(paths: list[Path], code: str) -> list:
    language = get_language(code)
    lessons = []
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        story = data.get("story", data)
        validate_story(story, language)
        for card in lesson_cards(story):
            drill = drill_card(card.unit)
            if drill is None or not drill.exercise:
                continue
            # The file's model: an exercise is said on its lesson's (tunatale-tegj.8). A
            # file naming none renders on the configured model, which is wrong for a
            # Wolff 1-2 file (pinned to 2.5 in the store, not in the file): the model
            # is printed so a price on the wrong one shows.
            model = story.get("gemini_model")
            lessons.append(exercise_lesson(drill, code, language.tts_voice_map[card.role], model))
            shown = model or f"{settings.gemini_tts_model} (configured)"
            print(f"{path.name}\t{drill.key}\t{len(drill.media_kinds())} clips\t{card.role}\t{shown}")
    return lessons


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--language", required=True)
    ap.add_argument("files", nargs="+", type=Path, help="lesson files whose card lists name exercises")
    ap.add_argument("--go", action="store_true", help="synthesize the missing clips (default: price only)")
    args = ap.parse_args(argv)
    lessons = _lessons(args.files, args.language)
    if not lessons:
        print("no exercise cards in these files")
        return 0
    cost = price_exercises(lessons, args.language, cache_dir=settings.tts_cache_dir)
    print(
        f"incremental: {cost.new_clips} new clips, {cost.cached_clips} cached; "
        f"{cost.billable_chars} Azure characters, USD {cost.gemini_usd:.3f} Gemini"
    )
    if not args.go:
        print("priced only: nothing synthesized (--go to send the new clips)")
        return 0
    tts = get_tts_service(cache_dir=settings.tts_cache_dir)
    sent = asyncio.run(synthesize_exercises(lessons, args.language, tts=tts, cache_dir=settings.tts_cache_dir))
    print(f"sent {sent} requests")
    return 0


if __name__ == "__main__":
    sys.exit(main())
