"""One-shot: rebuild each stored lesson from its OWN stored Story JSON.

A lesson blob pins a resolved ``voice_id`` per phrase, so a change to a
language's ``tts_voice_map`` reaches new lessons only. When ``tunatale-rag.4``
un-collapsed ``male-2`` (and ``female-2`` before it), the lessons already on disk
kept speaking the old voice — two characters in one voice — and no amount of
re-rendering fixes that, because the render faithfully speaks the ``voice_id`` it
is handed.

This walks the LATEST lesson per day, rebuilds it from the Story JSON stored in
its own ``generation_metadata.story`` (no LLM call, no network beyond TTS), and
re-renders it. The rebuild runs today's ``build_lesson_from_story``, which
re-resolves every ``speaker`` through the CURRENT voice map.

MEASURED ON THE REAL NORWEGIAN CORPUS, 2026-09-12, before any of it ran
(9 lessons, latest per day):

    section types + phrase counts   IDENTICAL on all 9 — a rebuild is not a
                                    re-generation; the lesson keeps its shape
    voice_id                        714 phrases change
                                      male-2   Finn     -> William   (300)
                                      female-2 Pernille -> Iselin    (414)
    text                             63 phrases change, all of them FIXES of
                                    spurious mid-word splits the generator used
                                    to emit: 'selv, følgelig.' -> 'selvfølgelig.',
                                    'for, står' -> 'forstår', 'på gul, vet' ->
                                    'på gulvet'
    upos                            447 phrases gain/alter an annotation
    Azure renders                   380 cache misses, 18,159 chars (~$0.27);
                                    1,283 of 1,663 clips are already cached

⚠️ female-2 is the lesson this script IS. That slot was un-collapsed to Iselin
weeks earlier and the change silently never reached a single stored lesson, which
is why 414 phrases of it are still Pernille. A voice-map edit without a rebuild
is half a change.

IDEMPOTENT, and the signal is honest: a lesson is "already current" only when the
rebuilt blob is BYTE-IDENTICAL to the stored one. That is a usable check because
the rebuild is deterministic — verified by building all 9 lessons twice and
comparing (the lemmatizer runs during the rebuild, so this was not a given, and
``review_request`` reads stored curriculum metadata rather than live SRS state,
so it does not drift either).

RESUMABLE. Audio is rendered BEFORE the blob is persisted, the same ordering and
the same reason as ``scripts/rename_section_titles.py``: if the render dies —
and it will, the provider throttles, a real render has been measured failing
27.3% of clips — the stored lesson still holds the OLD voices, so the next run
still sees it as stale and retries. Persisting first would leave a lesson whose
transcript claims a voice its audio never speaks, looking current forever.

A lesson with no stored Story JSON is SKIPPED, loudly, never reconstructed.
``lesson_io._reconstruct_story`` exists for export and is lossy; guessing the
source of real content in order to overwrite that content is not a trade this
script is allowed to make.

Usage:
    uv run python scripts/rebuild_lessons_from_story.py --dry-run
    uv run python scripts/rebuild_lessons_from_story.py --go
    uv run python scripts/rebuild_lessons_from_story.py --go --day 8   # one lesson
    uv run python scripts/rebuild_lessons_from_story.py --go --day 8 --voices-only
        # stored text, new voices: for a VOICE change heard by ear, where
        # today's builders would also rewrite drifted key-phrase drills
    uv run python scripts/rebuild_lessons_from_story.py --go --language ceb --sense-glosses
        # stored lesson, NO render; only the tooltips of words with a second
        # sense move to the rebuilt gloss (Cebuano 'ako' keeps the lesson's "my")
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.audio.render_cost import record_takes  # noqa: E402
from app.audio.render_service import reassemble_lesson_audio  # noqa: E402
from app.audio.renderer import build_lesson_renderer  # noqa: E402
from app.audio.tts_factory import get_tts_service  # noqa: E402
from app.cards.pronoun_picture import has_second_sense  # noqa: E402
from app.config import settings  # noqa: E402
from app.generation.drill_instructions import switch_instructions  # noqa: E402
from app.generation.known_buildups import trim_well_known_buildups  # noqa: E402
from app.generation.story import build_lesson_from_story  # noqa: E402
from app.generation.story_pattern import add_day_drill  # noqa: E402
from app.languages import (  # noqa: E402
    get_language,
    resolve_db_path,
)
from app.models.lesson import INSTRUCTION_FOLLOWER_ROLES, Lesson, Section  # noqa: E402
from app.srs.database import SRSDatabase  # noqa: E402
from app.storage.store import ContentStore  # noqa: E402


def rebuild(
    store: ContentStore, lesson: Lesson, day: int, curriculum_id: str, language, *, srs_db, owner: bool
) -> Lesson | None:
    """Rebuild *lesson* from its stored Story JSON, or ``None`` if it has none.

    ``review_words`` comes from the curriculum's recorded request for that day —
    what the exported prompt actually asked for — not a fresh selection, so the
    rebuild cannot drift as SRS state moves under it. Every measured lesson has
    an empty request, which is "unmeasurable", not "nothing requested".
    """
    story = lesson.generation_metadata.get("story")
    if not story:
        return None
    curriculum = store.get_curriculum(curriculum_id)
    review_words = curriculum.review_request(day) if curriculum is not None else ()
    rebuilt = build_lesson_from_story(story, language=language, review_words=review_words)
    # The closing affix drill is not in the Story JSON: it is added when a
    # lesson is published into its day, so a rebuild has to add it too or the
    # rebuilt lesson would lose the drill the stored one ends on. Its whole
    # lines are chosen against the learner's deck AS IT IS NOW (*srs_db*), so a
    # rebuild can end on lines the first build held back.
    add_day_drill(
        rebuilt, language, curriculum, day, srs_db=srs_db, lemmatizer=None, store=store, owner=owner, rebuilt=True
    )
    # As publishing does: an opted-in lesson's instructions, by the words known now.
    switch_instructions(rebuilt, language, srs_db=srs_db)
    # As publishing does: words the learner knows well are not taken apart.
    if srs_db is not None:
        trim_well_known_buildups(rebuilt, srs_db, None)
    # Metadata MERGED, rebuilt over stored, as a re-gloss does (story.py): what was
    # written after the build is not in the Story JSON (the render's takes,
    # take-a-role's offset) and survives, while every built field is replaced
    # (tunatale-hipm). But not the practice: a lesson that lost or changed it would keep
    # the old one's record beside sections that no longer hold it.
    kept = {k: v for k, v in lesson.generation_metadata.items() if k not in ("affix_drill", "practice")}
    return replace(rebuilt, generation_metadata={**kept, **rebuilt.generation_metadata})


def _latest_lessons(store: ContentStore) -> list[tuple[str, str, int, Lesson]]:
    """The latest lesson per (curriculum, day) — exactly what the app serves.

    ``list_lessons`` returns superseded versions too. Rebuilding one of those
    would spend renders on a blob no reader ever opens, and (worse) ``day 8``
    in the real corpus has two lessons, so walking everything would rewrite a
    lesson the UI has already replaced.
    """
    out: list[tuple[str, str, int, Lesson]] = []
    for curriculum in store.list_curricula():
        for entry in store.get_lesson_days(curriculum["id"]):
            row = store.get_lesson_row(entry["lesson_id"])
            if row is None:  # pragma: no cover - get_lesson_days just named it
                continue
            out.append((row["id"], row["curriculum_id"], row["day"], Lesson.from_json(row["data_json"])))
    return out


def voices_only(stored: Lesson, rebuilt: Lesson) -> tuple[Lesson, list[str]]:
    """The STORED lesson, re-voiced from *rebuilt*. Returns it and the sections kept.

    A full rebuild runs today's section builders, and those have moved on: on
    2026-09-29 the live day-11 Norwegian lesson rebuilt with 67 key-phrase texts
    changed (170 -> 172 phrases) while its six dialogue sections came out
    text-identical. A voice change that the user is judging BY EAR must not
    arrive with different drills in it (tunatale-ucpg).

    So, per section: when the rebuilt section lines up with the stored one —
    same languages and roles, phrase for phrase, and the same ENGLISH text —
    its voices are copied onto the stored phrases, whose text is kept. L2 text
    is deliberately not compared: a voice is a function of the role, never of
    the L2 wording, and the live laptop venv respells enunciated L2 ('forsvare'
    -> 'for, svare', 2026-09-29) in all three slow sections while every role
    and English line is unchanged. When a section does not line up (key-phrase
    drills whose count changed), it is KEPT and only its narrator lines move to
    the new narrator, the one voice reassignable without the builder: every
    English phrase whose voice is the lesson's old narrator.

    A type can hold several sections: a Take a Role lesson has four per character.
    Each is paired with the rebuilt section of the same character and cues, and
    sections alike in all of that by their order (tunatale-aq6m).
    """

    def shape(section: Section) -> list[tuple[str, str | None, str | None]]:
        return [(p.language_code, p.role, p.text if p.language_code == "en" else None) for p in section.phrases]

    def keyed(lesson: Lesson) -> list[tuple[tuple, Section]]:
        seen: Counter[tuple] = Counter()
        out = []
        for section in lesson.sections:
            kind = (section.section_type, section.role, section.english_cue, section.names)
            out.append(((*kind, seen[kind]), section))
            seen[kind] += 1
        return out

    rebuilt_by_key = dict(keyed(rebuilt))
    kept: list[str] = []
    sections: list[Section] = []
    for key, ss in keyed(stored):
        rs = rebuilt_by_key.get(key)
        if rs is not None and shape(ss) == shape(rs):
            phrases = [replace(sp, voice_id=rp.voice_id) for sp, rp in zip(ss.phrases, rs.phrases, strict=True)]
        else:
            kept.append(ss.section_type.value)
            phrases = [
                replace(p, voice_id=rebuilt.narrator_voice)
                if (p.role == "narrator" or p.role in INSTRUCTION_FOLLOWER_ROLES)
                and p.voice_id == stored.narrator_voice
                else p
                for p in ss.phrases
            ]
        sections.append(replace(ss, phrases=phrases))
    return replace(stored, sections=sections, narrator_voice=rebuilt.narrator_voice), kept


def sense_glosses(stored: Lesson, rebuilt: Lesson, language_code: str) -> Lesson:
    """The STORED lesson, with *rebuilt*'s tooltip for each word that has a second sense.

    A word with a second sense keeps the lesson's own gloss (the user,
    2026-10-22), where lessons stored before that hold the pronoun table's (ako
    "I; my, mine"). Only those words move: on a copy of the live Cebuano DB a
    whole-map refresh also undid tooltips corrected by hand after import
    (lungon "coffin" back to the import pass's "altar"). No render: a tooltip is
    not in the audio.
    """
    old = stored.generation_metadata.get("token_glosses", {})
    new = rebuilt.generation_metadata["token_glosses"]
    tooltips = {**old, **{k: v for k, v in new.items() if k in old and has_second_sense(k, language_code)}}
    return replace(stored, generation_metadata={**stored.generation_metadata, "token_glosses": tooltips})


def describe_glosses(stored: Lesson, rebuilt: Lesson) -> str:
    """Every tooltip the refresh would change, old -> new (``None`` = absent)."""
    old = stored.generation_metadata.get("token_glosses", {})
    new = rebuilt.generation_metadata["token_glosses"]
    changed = [
        f"{k} {old.get(k)!r} -> {new.get(k)!r}" for k in sorted(old.keys() | new.keys()) if old.get(k) != new.get(k)
    ]
    noun = "gloss" if len(changed) == 1 else "glosses"
    return f"{len(changed)} {noun}: " + "; ".join(changed)


def describe(stored: Lesson, rebuilt: Lesson) -> str:
    """A one-line summary of what the rebuild would change, for the plan output.

    Counts PHRASES, not sections: the number a reader wants is "how many lines
    change voice", and a section-level count hides that a section of 121 phrases
    changed 12 of them.
    """
    if [(s.section_type, len(s.phrases)) for s in stored.sections] != [
        (s.section_type, len(s.phrases)) for s in rebuilt.sections
    ]:
        return "STRUCTURE DIFFERS — not a voice swap; inspect before rebuilding"
    voices = texts = 0
    for ss, rs in zip(stored.sections, rebuilt.sections, strict=True):
        for sp, rp in zip(ss.phrases, rs.phrases, strict=True):
            voices += sp.voice_id != rp.voice_id
            texts += sp.text != rp.text
    return f"{voices} voice, {texts} text"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--go", action="store_true")
    ap.add_argument("--day", type=int, action="append", help="only these days (repeatable)")
    ap.add_argument(
        "--learner",
        action="store_true",
        help="--db is another learner's, not the owner's: a pattern the owner only reviews is taught",
    )
    ap.add_argument("--db", default=None, help="content DB path (default: the configured DB for --language)")
    ap.add_argument("--audio-dir", default=None)
    ap.add_argument("--language", default=None, help="default: settings.target_language")
    ap.add_argument(
        "--voices-only",
        action="store_true",
        help="keep the stored text and move only the voices (see voices_only)",
    )
    ap.add_argument(
        "--sense-glosses",
        action="store_true",
        help="keep the stored lesson; refresh only second-sense words' tooltips; never render (see sense_glosses)",
    )
    args = ap.parse_args()
    if args.dry_run == args.go:
        ap.error("pass exactly one of --dry-run / --go")
    if args.voices_only and args.sense_glosses:
        ap.error("--voices-only and --sense-glosses each keep what the other changes; pass one")

    code = args.language or settings.target_language
    # resolve_db_path, not settings.database_urls[code]: the latter KeyErrors on a
    # single-language install, where resolve_language_context falls back to the
    # singular setting. scripts/check_singular_database_url.py names this fix.
    db_path = args.db or str(resolve_db_path(code, settings))
    audio_dir = Path(args.audio_dir) if args.audio_dir else settings.audio_dir
    language = get_language(code)

    store = ContentStore(db_path)
    # The same file: the learner's deck lives beside their lessons.
    srs_db = SRSDatabase(db_path, pre_migration_backup_dir=settings.migration_backup_dir)
    tts = get_tts_service(cache_dir=settings.tts_cache_dir)
    renderer = build_lesson_renderer(tts, [code], settings)

    rebuilt_count = skipped = failed = 0
    for lesson_id, curriculum_id, day, stored in _latest_lessons(store):
        if stored.language_code != code:
            continue
        if args.day and day not in args.day:
            continue
        label = f"day {day:>2}  {lesson_id[:44]:46}"
        fresh = rebuild(store, stored, day, curriculum_id, language, srs_db=srs_db, owner=not args.learner)
        if fresh is None:
            print(f"  --  {label} NO stored Story JSON; skipped (never reconstructed)")
            skipped += 1
            continue
        kept: list[str] = []
        if args.voices_only:
            fresh, kept = voices_only(stored, fresh)
        if args.sense_glosses:
            fresh = sense_glosses(stored, fresh, code)
        if fresh.to_json() == stored.to_json():
            print(f"  ==  {label} already current; skipped")
            skipped += 1
            continue
        action = describe_glosses(stored, fresh) if args.sense_glosses else describe(stored, fresh)
        if kept:
            action += f" (kept stored text: {', '.join(kept)})"
        if args.dry_run:
            print(f"  ->  {label} would rebuild: {action}")
            rebuilt_count += 1
            continue
        if args.sense_glosses:
            store.update_lesson_data(lesson_id, fresh)
            print(f"  OK  {label} refreshed: {action}")
            rebuilt_count += 1
            continue
        try:
            # AUDIO FIRST, then the blob. The render is handed the in-memory
            # rebuilt lesson and reads only the audio rows, so it needs no
            # persist; and a run that dies mid-render leaves the stored lesson
            # on the OLD voices, which is what makes the next run retry it.
            await reassemble_lesson_audio(
                store=store,
                renderer=renderer,
                tts=tts,
                audio_dir=audio_dir,
                lesson_id=lesson_id,
                lesson=fresh,
                # Every section, because a voice change lands in every section
                # the speaker appears in and a text fix lands in the breakdowns
                # too. Naming a subset would leave a lesson half in each voice.
                section_types=tuple({s.section_type for s in fresh.sections}),
            )
            # The render recorded its card takes into the STORED blob, which this
            # write replaces: record them onto the rebuilt lesson, the one that
            # was rendered, or a card minted later misses its take (tunatale-hipm).
            record_takes(fresh, cache_dir=settings.tts_cache_dir)
            store.update_lesson_data(lesson_id, fresh)
            print(f"  OK  {label} rebuilt: {action}")
            rebuilt_count += 1
        except Exception as e:  # noqa: BLE001 - one bad lesson must not abort the rest
            print(f"  !!  {label} FAILED: {type(e).__name__}: {e}")
            failed += 1

    verb = "would rebuild" if args.dry_run else "rebuilt"
    print(f"\n{verb}={rebuilt_count}  skipped={skipped}  failed={failed}")
    if failed:
        print("Re-run to retry the failures: the resume signal is the stored blob itself.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
