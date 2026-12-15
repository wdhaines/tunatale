"""Wolff's pitch line on a sentence card's back, drawn as SVG from the lesson file's levels (tunatale-h0q3.46).

Wolff draws a stepped line over every Basic Sentence: one level (1 low .. 4 high) per
syllable, and a break where he writes a pause. The lesson file may carry those
levels per line (``pitch``: ``{"words": [[word, [levels]]], "pauses": [word index]}``,
the shape of the course's ``build/pitch/lNN.json``). The drawing is language-neutral;
the levels are course data and stay out of the repo.

The line goes at the head of the TT Sentence note's ``English`` field, which only the
back template shows, as ``<img src>`` SVG media: no new field, so no schema change.
A light line on a dark card (owner, 2026-12-14: Anki on Android in night mode).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import pytest

from app.cards.pitch_line import canonical, media_name, render_svg, write_pitch_media
from app.srs.database import SRSDatabase
from app.srs.sentence_card import SentenceCard, blank_span, sentence_card
from app.srs.sentence_note import sentence_note_fields

_SVG = "{http://www.w3.org/2000/svg}"
MAQAYU = {"words": [["Maqáyu", [2, 4, 3]]], "pauses": []}
TWO = {"words": [["Maqáyung", [2, 2, 2]], ["búntag", [4, 3]]], "pauses": []}
PAUSED = {"words": [["Ay", [2]], ["salámat", [2, 4, 1]]], "pauses": [0]}


def _paths(svg: str) -> list[list[tuple[float, float]]]:
    """Each run of the line as its (x, y) points, from the one <path>'s M/L/V/H commands."""
    root = ET.fromstring(svg)
    (path,) = root.iter(f"{_SVG}path")
    runs: list[list[tuple[float, float]]] = []
    x = y = 0.0
    for cmd, args in re.findall(r"([MLHV])\s*([-\d.\s,]+)", path.get("d")):
        nums = [float(n) for n in re.split(r"[\s,]+", args.strip()) if n]
        if cmd == "M":
            x, y = nums
            runs.append([(x, y)])
            continue
        if cmd == "L":
            x, y = nums
        elif cmd == "H":
            x = nums[0]
        else:
            y = nums[0]
        runs[-1].append((x, y))
    return runs


def _levels_of(run: list[tuple[float, float]]) -> list[float]:
    """The heights of a run's flat steps, left to right (higher pitch = smaller y)."""
    return [a[1] for a, b in zip(run, run[1:], strict=False) if a[1] == b[1] and b[0] > a[0]]


# ── the renderer ─────────────────────────────────────────────────────────────


def test_it_is_a_standalone_svg_document():
    """An <img src> SVG needs its own XML namespace (memory reference_svg_media_in_anki)."""
    svg = render_svg(canonical(MAQAYU))
    root = ET.fromstring(svg)
    assert root.tag == f"{_SVG}svg"
    assert float(root.get("width")) > 0 and float(root.get("height")) > 0
    assert root.get("viewBox")


def test_one_flat_step_per_syllable_at_its_level():
    (run,) = _paths(render_svg(canonical(MAQAYU)))
    heights = _levels_of(run)
    assert len(heights) == 3
    low, high, mid = heights
    assert high < mid < low  # 4 above 3 above 2


def test_equal_levels_are_one_height_and_words_join_into_one_run():
    (run,) = _paths(render_svg(canonical(TWO)))
    heights = _levels_of(run)
    assert len(heights) == 5
    assert heights[0] == heights[1] == heights[2]
    assert heights[3] < heights[0] and heights[3] < heights[4] < heights[0]


def test_a_pause_breaks_the_line():
    runs = _paths(render_svg(canonical(PAUSED)))
    assert len(runs) == 2
    assert len(_levels_of(runs[0])) == 1 and len(_levels_of(runs[1])) == 3
    assert runs[1][0][0] > runs[0][-1][0]  # a gap, not a joined step


def test_the_words_are_written_under_the_line():
    texts = [t.text for t in ET.fromstring(render_svg(canonical(TWO))).iter(f"{_SVG}text")]
    assert texts == ["Maqáyung", "búntag"]


def test_the_text_is_escaped():
    svg = render_svg(canonical({"words": [["a<b&", [2]]], "pauses": []}))
    assert [t.text for t in ET.fromstring(svg).iter(f"{_SVG}text")] == ["a<b&"]


def test_a_light_line_for_a_dark_card():
    root = ET.fromstring(render_svg(canonical(MAQAYU)))
    (path,) = root.iter(f"{_SVG}path")
    stroke = path.get("stroke").lstrip("#")
    assert sum(int(stroke[i : i + 2], 16) for i in (0, 2, 4)) / 3 > 150


def test_the_name_follows_the_drawing():
    assert media_name(canonical(MAQAYU)) == media_name(canonical(dict(MAQAYU)))
    assert media_name(canonical(MAQAYU)) != media_name(canonical(TWO))
    assert re.fullmatch(r"pitch_[0-9a-f]{12}\.svg", media_name(canonical(MAQAYU)))


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("nope", r"must be an object"),
        ({"words": []}, r"words must be a non-empty list"),
        ({"words": [["x", []]]}, r"words\[0\] must be \[word, \[levels 1-4\]\]"),
        ({"words": [["x", [5]]]}, r"words\[0\] must be \[word, \[levels 1-4\]\]"),
        ({"words": [["x", [True]]]}, r"words\[0\] must be \[word, \[levels 1-4\]\]"),
        ({"words": [["", [2]]]}, r"words\[0\] must be \[word, \[levels 1-4\]\]"),
        ({"words": [["x", [2]]], "pauses": [1]}, r"pauses must be word indices before the last word"),
        ({"words": [["x", [2]]], "pauses": "0"}, r"pauses must be word indices before the last word"),
    ],
)
def test_a_malformed_line_is_refused_by_name(raw, message):
    with pytest.raises(ValueError, match=rf"^cards\.items\[1\]\.pitch {message}"):
        canonical(raw, "cards.items[1].pitch")


def test_written_once_into_the_media_dir(tmp_path):
    pitch = canonical(MAQAYU)
    name = write_pitch_media(pitch, tmp_path)
    assert name == media_name(pitch)
    first = (tmp_path / name).read_text(encoding="utf-8")
    assert first == render_svg(pitch)
    (tmp_path / name).write_text("kept", encoding="utf-8")
    assert write_pitch_media(pitch, tmp_path) == name
    assert (tmp_path / name).read_text(encoding="utf-8") == "kept"  # an existing file is left as it is


# ── the card and its note ────────────────────────────────────────────────────

_LINE = SentenceCard(
    lesson_id="wolff-1",
    line_index=1,
    speaker="Ínting",
    text="Maqáyu.",
    spoken="Maqáyu.",
    english="Good.",
    glosses=(),
)


def test_a_card_carries_its_line_through_json():
    card = SentenceCard(**{**_LINE.__dict__, "pitch": canonical(MAQAYU)})
    assert sentence_card(card.unit()).pitch == card.pitch


def test_a_card_with_no_line_serialises_as_before():
    """Stored rows hold: no ``pitch`` key unless the card has one."""
    assert '"pitch"' not in _LINE.to_json()
    assert sentence_card(_LINE.unit()).pitch == ""


def _english(cards, pitch_media=None) -> str:
    fields = sentence_note_fields(
        cards, cue_audio=None, answer_audio=None, source="Wolff 1 · line 1", pitch=pitch_media
    )
    return fields[7]


def test_the_back_leads_with_the_line_and_names_its_file():
    card = SentenceCard(**{**_LINE.__dict__, "pitch": canonical(MAQAYU)})
    name = media_name(card.pitch)
    assert _english([card], name) == f'<img class="tt-pitch" style="display:block;max-width:100%" src="{name}">Good.'


def test_a_line_with_no_pitch_has_the_english_alone():
    assert _english([_LINE]) == "Good."


def test_a_blank_of_the_line_shows_the_same_line():
    card = SentenceCard(**{**_LINE.__dict__, "pitch": canonical(MAQAYU)})
    blank = card.with_blank(blank_span(card.text, "Maqáyu"), "good")
    assert blank.pitch == card.pitch


# ── the lesson file, the mint, the note's media ──────────────────────────────


def test_the_lesson_file_may_give_a_line_its_pitch(language_no):
    from app.storage.lesson_io import validate_story
    from tests.test_lesson_card_list import _item, _story

    story = _story()
    _item(story, 2)["pitch"] = TWO
    validate_story(story, language=language_no)


def test_a_malformed_pitch_is_refused_at_import():
    from app.storage.lesson_io import validate_story
    from tests.test_lesson_card_list import _item, _story

    story = _story()
    _item(story, 2)["pitch"] = {"words": [["x", [9]]]}
    with pytest.raises(ValueError, match=r"^cards\.items\[\d+\]\.pitch words\[0\] must be"):
        validate_story(story)


def _cards_with_pitch():
    from tests.test_lesson_card_list import _cards

    cards = _cards()
    item = next(i for i in cards["items"] if i.get("line") == 2)
    item["pitch"] = TWO
    return cards


def test_every_card_of_the_line_carries_it():
    from app.srs.lesson_cards import lesson_cards

    line2 = [sentence_card(c.unit) for c in lesson_cards({"cards": _cards_with_pitch()})]
    line2 = [c for c in line2 if c is not None and c.line_index == 2]
    assert line2 and {c.pitch for c in line2} == {canonical(TWO)}
    others = [c for c in (sentence_card(x.unit) for x in lesson_cards({"cards": _cards_with_pitch()})) if c]
    assert {c.pitch for c in others if c.line_index != 2} == {""}


def test_the_mint_writes_the_drawing_and_the_note_names_it(tmp_path, language_no):
    from app.srs.lesson_card_mint import mint_lesson_cards
    from app.srs.note_assembly import line_note_parts
    from app.srs.sentence_note import cloze_ords
    from tests.test_lesson_card_update import LANG, LINE2, _attach, _by_key, _lesson

    db = SRSDatabase(":memory:")
    cache, media = tmp_path / "cache", tmp_path / "media"
    media.mkdir()
    cards = _cards_with_pitch()
    mint_lesson_cards(db, LANG, {"cards": cards})
    _attach(db, cards, _lesson(cache), cache, media, language_no.tts_voice_map)

    name = media_name(canonical(TWO))
    assert (media / name).read_text(encoding="utf-8") == render_svg(canonical(TWO))
    rows = [r for r in _by_key(db).values() if r["sibling_group"] == LINE2]
    line = [sentence_card(db.get_collocation_by_id(r["id"])[1].syntactic_unit) for r in rows]
    parts = line_note_parts(db, [r["id"] for r in rows], line, cloze_ords(line))
    assert name in parts.media
    assert parts.fields[7].startswith(f'<img class="tt-pitch" style="display:block;max-width:100%" src="{name}">')
    assert [p.name for p in media.iterdir() if p.name.startswith("pitch_")] == [name]  # the control: one drawing


def test_a_line_with_no_pitch_writes_and_names_nothing(tmp_path, language_no):
    from app.srs.lesson_card_mint import mint_lesson_cards
    from app.srs.note_assembly import line_note_parts
    from app.srs.sentence_note import cloze_ords
    from tests.test_lesson_card_list import _cards
    from tests.test_lesson_card_update import LANG, LINE2, _attach, _by_key, _lesson

    db = SRSDatabase(":memory:")
    cache, media = tmp_path / "cache", tmp_path / "media"
    media.mkdir()
    mint_lesson_cards(db, LANG, {"cards": _cards()})
    _attach(db, _cards(), _lesson(cache), cache, media, language_no.tts_voice_map)

    assert not [p for p in media.iterdir() if p.name.startswith("pitch_")]
    rows = [r for r in _by_key(db).values() if r["sibling_group"] == LINE2]
    line = [sentence_card(db.get_collocation_by_id(r["id"])[1].syntactic_unit) for r in rows]
    parts = line_note_parts(db, [r["id"] for r in rows], line, cloze_ords(line))
    assert not [m for m in parts.media if m.startswith("pitch_")]
    assert "tt-pitch" not in parts.fields[7]


def test_a_re_import_that_adds_the_line_reaches_every_row_and_flags_the_linked_note():
    from app.srs.lesson_card_mint import mint_lesson_cards
    from tests.test_lesson_card_list import _cards
    from tests.test_lesson_card_update import LANG, LINE2, _by_key

    db = SRSDatabase(":memory:")
    mint_lesson_cards(db, LANG, {"cards": _cards()})
    before = _by_key(db)
    line2 = [k for k, r in before.items() if r["sibling_group"] == LINE2]
    with db._get_conn() as conn:  # as a synced line stands: linked to its note, nothing to push
        conn.executemany(
            "UPDATE collocations SET anki_note_id = 7, dirty_fields = '' WHERE disambig_key = ?", [(k,) for k in line2]
        )
        conn.commit()

    mint_lesson_cards(db, LANG, {"cards": _cards_with_pitch()})

    after = _by_key(db)
    for key in line2:
        assert sentence_card(db.get_collocation_by_id(after[key]["id"])[1].syntactic_unit).pitch == canonical(TWO)
        assert "card_data" in after[key]["dirty_fields"]
        assert after[key]["id"] == before[key]["id"]
    assert after["sent:test-01:3:5-9"] == before["sent:test-01:3:5-9"]  # the control: another line untouched
