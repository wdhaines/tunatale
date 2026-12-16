"""A cue another card shares also plays the line before it (tunatale-fo9q).

Owner 2026-12-15: when two cards would show the same cue (Wolff 3's bare "Oo."
cues three different lines on day 17), the card's front also carries the line
before the cue, and keeps reaching back until the cue is unique deck-wide. The
earlier line plays first and looks secondary. Cebuano only, never English.

The card list stores it as ``cue.before``: the scene lines just before the cue,
earliest first. ``fill_cue_context`` writes it at import, against every cue the
deck already holds; ``validate_story`` refuses a ``before`` that is not the
lines just before the cue in its own scene. No notetype field is added: the
lines go into ``Cue`` and their takes into ``CueAudio``, in playing order.

Card fronts here are Norwegian (tests default to it); nothing is language-specific.
"""

from __future__ import annotations

import copy
import json

import pytest

from app.cards.sentence_notetype import CSS
from app.srs.database import SRSDatabase
from app.srs.lesson_card_mint import deck_cue_chains, mint_lesson_cards
from app.srs.lesson_cards import fill_cue_context, lesson_cards
from app.srs.sentence_card import Cue, CueLine, SentenceCard, cue_key, sentence_card
from app.srs.sentence_note import sentence_note_fields
from app.storage.lesson_io import validate_story

_LINES = [
    ("female-1", "Kari", "Skal vi gå?", "Shall we go?"),  # 1
    ("male-1", "Per", "Ja.", "Yes."),  # 2
    ("female-1", "Kari", "Bra.", "Good."),  # 3: cued by Ja. (2)
    ("male-1", "Per", "Er du sulten?", "Are you hungry?"),  # 4
    ("female-1", "Kari", "Ja.", "Yes."),  # 5
    ("male-1", "Per", "Da spiser vi.", "Then we eat."),  # 6: cued by Ja. (5)
    ("female-1", "Kari", "Takk.", "Thanks."),  # 7: cued by Da spiser vi. (6), unique
]


def _line(role, character, text, english):
    return {"speaker": role, "character": character, "text": text, "translation": english}


def _cue(n: int) -> dict:
    role, character, text, english = _LINES[n - 1]
    return {"speaker": character, "role": role, "text": text, "spoken": text, "english": english, "glosses": []}


def _sentence(line: int, cue: int | None, **extra) -> dict:
    role, character, text, english = _LINES[line - 1]
    return {
        "kind": "sentence",
        "line": line,
        "speaker": character,
        "role": role,
        "text": text,
        "spoken": text,
        "english": english,
        "glosses": [],
        "cue": None if cue is None else _cue(cue),
        "whole": True,
        "blanks": [],
        **extra,
    }


def _story() -> dict:
    return {
        "title": "Middag",
        "key_phrases": [{"phrase": "Bra.", "translation": "Good."}],
        "scenes": [{"label": "Hjemme", "lines": [_line(*row) for row in _LINES]}],
        "cards": {
            "set": "middag",
            "items": [_sentence(1, None, picture="door.svg"), _sentence(3, 2), _sentence(6, 5), _sentence(7, 6)],
        },
    }


def _item(story: dict, line: int) -> dict:
    return next(i for i in story["cards"]["items"] if i.get("line") == line)


def _before_texts(story: dict, line: int) -> list[str]:
    return [b["text"] for b in _item(story, line)["cue"].get("before", [])]


# --------------------------------------------------------------------------
# Oracle (a): the resolver
# --------------------------------------------------------------------------


class TestFillCueContext:
    def test_a_cue_two_cards_share_gets_the_line_before_it(self):
        story = _story()
        assert fill_cue_context(story, {}) == []
        assert _before_texts(story, 3) == ["Skal vi gå?"]
        assert _before_texts(story, 6) == ["Er du sulten?"]

    def test_the_line_before_is_the_scene_line_with_its_speaker_voice_and_english(self):
        story = _story()
        fill_cue_context(story, {})
        assert _item(story, 3)["cue"]["before"] == [
            {
                "speaker": "Kari",
                "role": "female-1",
                "text": "Skal vi gå?",
                "spoken": "Skal vi gå?",
                "english": "Shall we go?",
            }
        ]

    def test_a_listed_line_lends_its_card_text_and_speaker(self):
        """The card list's own item for the earlier line is what the deck shows for it (accents, names)."""
        story = _story()
        _item(story, 1)["text"] = "Skal vi gå, da?"
        fill_cue_context(story, {})
        assert _item(story, 3)["cue"]["before"][0]["text"] == "Skal vi gå, da?"
        assert _item(story, 3)["cue"]["before"][0]["spoken"] == "Skal vi gå?"

    def test_a_unique_cue_stays_one_line(self):
        story = _story()
        fill_cue_context(story, {})
        assert "before" not in _item(story, 7)["cue"]

    def test_a_cue_already_in_the_deck_for_another_answer_counts(self):
        story = _story()
        del story["cards"]["items"][2]  # line 6 is not listed: 'Ja.' cues line 3 alone in the list
        assert fill_cue_context(story, {cue_key(["Ja."]): {"sent:other-set:9"}}) == []
        assert _before_texts(story, 3) == ["Skal vi gå?"]

    def test_the_lists_own_earlier_rows_do_not_count(self):
        """A re-import sees its own cards in the deck under the same set: they are the same cards."""
        story = _story()
        del story["cards"]["items"][2]
        fill_cue_context(story, {cue_key(["Ja."]): {"sent:middag:3"}, cue_key(["Ja.", "x"]): {"sent:other:1"}})
        assert "before" not in _item(story, 3)["cue"]

    def test_it_reaches_back_until_the_cue_is_unique(self):
        story = _story()
        lines = story["scenes"][0]["lines"]
        lines[3] = _line("female-1", "Kari", "Skal vi gå?", "Shall we go?")  # line 4 = line 1's text
        _item(story, 6)["cue"] = _cue(5)
        fill_cue_context(story, {})
        assert _before_texts(story, 3) == ["Skal vi gå?"]  # line 3 can reach no further (line 1 opens the scene)
        assert _before_texts(story, 6) == ["Bra.", "Skal vi gå?"]

    def test_it_stops_at_the_scene_start_and_shows_the_scene_opener_picture(self):
        """Line 5's cue 'Ja.' opens its scene, so nothing comes before it: the scene's picture tells it apart."""
        story = _story()
        lines = story["scenes"][0]["lines"]
        story["scenes"] = [{"label": "Hjemme", "lines": lines[:3]}, {"label": "Senere", "lines": lines[4:7]}]
        opener = _sentence(5, None, picture="table.svg", scene="Later, at the table.")
        answer = _sentence(6, 5)
        opener["line"], answer["line"] = 4, 5
        story["cards"]["items"] = [_sentence(1, None, picture="door.svg"), _sentence(3, 2), opener, answer]
        assert fill_cue_context(story, {cue_key(["Ja."]): {"sent:other:1"}}) == []
        assert _before_texts(story, 3) == ["Skal vi gå?"]
        assert _before_texts(story, 5) == []
        assert (_item(story, 5)["picture"], _item(story, 5)["scene"]) == ("table.svg", "Later, at the table.")

    def test_a_cue_it_cannot_tell_apart_is_reported(self):
        story = _story()
        lines = story["scenes"][0]["lines"]
        story["scenes"] = [{"label": "A", "lines": lines[1:3]}, {"label": "B", "lines": lines[4:6]}]
        story["cards"]["items"] = [_sentence(3, 2), _sentence(6, 5)]
        for item, n in ((story["cards"]["items"][0], 2), (story["cards"]["items"][1], 4)):
            item["line"] = n
        assert fill_cue_context(story, {}) == [2, 4]

    def test_an_authors_before_is_kept(self):
        story = _story()
        _item(story, 3)["cue"]["before"] = [
            {"speaker": "Kari", "role": "female-1", "text": "Skal vi gå?", "spoken": "Skal vi gå?", "english": "?"}
        ]
        fill_cue_context(story, {})
        assert _item(story, 3)["cue"]["before"][0]["english"] == "?"

    def test_the_filled_story_validates(self, language_no):
        story = _story()
        fill_cue_context(story, {})
        validate_story(story, language=language_no)


class TestValidateBefore:
    def _filled(self) -> dict:
        story = _story()
        fill_cue_context(story, {})
        return story

    def test_before_must_be_the_lines_just_before_the_cue(self, language_no):
        story = self._filled()
        _item(story, 6)["cue"]["before"][0]["spoken"] = "Skal vi gå?"
        with pytest.raises(ValueError, match=r"cards.items\[2\].cue.before is not the 1 line\(s\) just before"):
            validate_story(story, language=language_no)

    def test_before_cannot_cross_the_scene_start(self, language_no):
        story = self._filled()
        _item(story, 3)["cue"]["before"].insert(0, copy.deepcopy(_item(story, 3)["cue"]["before"][0]))
        with pytest.raises(ValueError, match=r"cards.items\[1\].cue.before is not the 2 line\(s\) just before"):
            validate_story(story, language=language_no)

    def test_before_lines_need_their_fields_and_a_known_voice(self, language_no):
        story = self._filled()
        _item(story, 3)["cue"]["before"][0]["role"] = "nobody"
        with pytest.raises(ValueError, match=r"cue.before\[0\].role 'nobody' is not in the no voice map"):
            validate_story(story, language=language_no)
        story = self._filled()
        del _item(story, 3)["cue"]["before"][0]["english"]
        with pytest.raises(ValueError, match=r"cue.before\[0\].english must be a non-empty string"):
            validate_story(story, language=language_no)

    def test_before_must_be_a_non_empty_list(self, language_no):
        story = self._filled()
        _item(story, 3)["cue"]["before"] = []
        with pytest.raises(ValueError, match=r"cue.before must be a non-empty list"):
            validate_story(story, language=language_no)


# --------------------------------------------------------------------------
# The card carries it, and a card without one is stored as before
# --------------------------------------------------------------------------


def _built(story: dict, line: int) -> SentenceCard:
    return next(c for lc in lesson_cards(story) if (c := sentence_card(lc.unit)) and c.line_index == line)


class TestCardCarriesIt:
    def test_lesson_cards_put_the_lines_on_the_cue(self):
        story = _story()
        fill_cue_context(story, {})
        assert _built(story, 3).cue.before == (
            CueLine("Kari", "female-1", "Skal vi gå?", "Skal vi gå?", "Shall we go?"),
        )
        assert _built(story, 7).cue.before == ()

    def test_card_data_round_trips(self):
        story = _story()
        fill_cue_context(story, {})
        card = _built(story, 3)
        assert SentenceCard.from_json(card.to_json()) == card

    def test_a_cue_with_no_lines_before_stores_as_it_did(self):
        """Every row minted before fo9q keeps its card_data byte for byte: no rewrite on the next update pass."""
        card = SentenceCard("l", 2, "Per", "Ja.", "Ja.", "Yes.", (), cue=Cue("Kari", "Hei.", "Hei.", "Hi."))
        assert "before" not in json.loads(card.to_json())["cue"]

    def test_deck_cue_chains_reads_every_sentence_cue(self):
        db = SRSDatabase(":memory:")
        story = _story()
        fill_cue_context(story, {})
        mint_lesson_cards(db, "no", story)
        chains = deck_cue_chains(db, "no")
        assert chains[cue_key(["Skal vi gå?", "Ja."])] == {"sent:middag:3"}
        assert chains[cue_key(["Da spiser vi."])] == {"sent:middag:7"}


# --------------------------------------------------------------------------
# Oracle (c)/(d): the note — no field added, the earlier line first and secondary
# --------------------------------------------------------------------------


def _card() -> SentenceCard:
    return SentenceCard(
        "l",
        3,
        "Kari",
        "Bra.",
        "Bra.",
        "Good.",
        (),
        cue=Cue(
            "Per",
            "Ja.",
            "Ja.",
            "Yes.",
            before=(CueLine("Kari", "female-1", "Skal vi gå?", "Skal vi gå?", "Shall we go?"),),
        ),
    )


class TestNoteFields:
    def test_cue_field_holds_the_earlier_line_first_marked_secondary(self):
        fields = sentence_note_fields(
            [_card()], cue_audio="cue.mp3", answer_audio=None, source="s", cue_before_audio=["b1.mp3"]
        )
        assert fields[3] == '<div class="tt-before"><span class="tt-bw">Kari</span> Skal vi gå?</div>Ja.'

    def test_cue_audio_plays_the_earlier_line_first(self):
        fields = sentence_note_fields(
            [_card()], cue_audio="cue.mp3", answer_audio=None, source="s", cue_before_audio=["b1.mp3"]
        )
        assert fields[4] == "[sound:b1.mp3][sound:cue.mp3]"

    def test_an_earlier_line_without_its_take_has_no_sound(self):
        fields = sentence_note_fields(
            [_card()], cue_audio="cue.mp3", answer_audio=None, source="s", cue_before_audio=[None]
        )
        assert fields[4] == "[sound:cue.mp3]"

    def test_a_one_line_cue_writes_what_it_wrote_before(self):
        card = SentenceCard("l", 3, "Kari", "Bra.", "Bra.", "Good.", (), cue=Cue("Per", "Ja.", "Ja.", "Yes."))
        fields = sentence_note_fields([card], cue_audio="cue.mp3", answer_audio=None, source="s")
        assert (fields[3], fields[4]) == ("Ja.", "[sound:cue.mp3]")

    def test_the_css_styles_the_earlier_line_as_secondary(self):
        assert ".tt-before {" in CSS and ".tt-before .tt-bw {" in CSS


# --------------------------------------------------------------------------
# The earlier line's take: the lesson's own, in that line's voice
# --------------------------------------------------------------------------


def test_the_earlier_lines_take_is_attached_in_its_own_voice(tmp_path):
    from app.audio.sentence_card_audio import attach_sentence_card_audio
    from app.models.lesson import Lesson, Phrase, Section, SectionType
    from tests.test_lesson_take import NB_A, NB_B, _instrument_paths
    from tests.test_sentence_card_audio import _setup

    card = _card()
    db, _guid, cid, cache, media = _setup(tmp_path, card)
    lesson = Lesson(
        "t",
        "no",
        [
            Section(
                SectionType.NATURAL_SPEED,
                [Phrase("Skal vi gå?", NB_A, "no"), Phrase("Ja.", NB_B, "no"), Phrase("Bra.", NB_A, "no")],
            )
        ],
    )
    paths = _instrument_paths(lesson, cache)
    paths[("Skal vi gå?", NB_A, False)].write_bytes(b"before")
    paths[("Ja.", NB_B, False)].write_bytes(b"cue")
    paths[("Bra.", NB_A, False)].write_bytes(b"answer")

    attach_sentence_card_audio(
        db,
        cid,
        card,
        lesson,
        cache_dir=cache,
        media_dir=media,
        answer_voice=NB_A,
        cue_voice=NB_B,
        voice_map={"female-1": NB_A, "male-1": NB_B},
    )

    before = db.get_media_filename(cid, "audio_cue_before_1")
    assert (media / before).read_bytes() == b"before"
    assert (media / db.get_media_filename(cid, "audio_cue")).read_bytes() == b"cue"


def test_sync_and_the_review_payload_carry_the_earlier_line():
    """Oracle (b)/(c) at the payload: the fields both apps draw from, take for take."""
    from app.cards.sentence_notetype import FIELD_NAMES
    from tests.test_anki_sentence_note_sync import LANG, _add, _row_id
    from tests.test_note_assembly import _attach, _payload, _sync_plan

    db = SRSDatabase(":memory:")
    cid = _row_id(db, _add(db, _card()))
    _attach(db, cid, {"audio_cue": "cue.mp3", "audio_cue_before_1": "b1.mp3", "audio_tts_sentence": "a.mp3"})

    fields, media, _ords = _sync_plan(db, _card().line_key, LANG)
    assert fields[3].startswith('<div class="tt-before">')
    assert fields[4] == "[sound:b1.mp3][sound:cue.mp3]"
    assert "b1.mp3" in media
    served = _payload(db, cid, LANG)["sentence_note"]["fields"]
    assert served == dict(zip(FIELD_NAMES, fields, strict=True))


# --------------------------------------------------------------------------
# Where a card list comes in: the import, and the in-place replace
# --------------------------------------------------------------------------


class TestImportFills:
    async def test_the_import_stores_the_filled_list_and_mints_it(self):
        from tests.test_lesson_card_mint import TestImportMints, _post

        db = TestImportMints()._setup()
        db.record_listen("old-1")
        story = _story()
        story["dialogue_glosses"] = [{"word": "ja", "translation": "yes"}]
        resp = await _post("/api/story/import", {"curriculum_id": "c1", "day": 2, "story": story})
        assert resp.status_code == 201
        rows = {k: SentenceCard.from_json(raw) for k, raw in db.list_drill_card_data("sl")}
        assert rows["sent:middag:3"].cue.chain == ("Skal vi gå?", "Ja.")
        assert rows["sent:middag:6"].cue.chain == ("Er du sulten?", "Ja.")
        assert rows["sent:middag:7"].cue.chain == ("Da spiser vi.",)

    async def test_a_cue_left_shared_is_logged_by_line(self, caplog):
        from tests.test_lesson_card_mint import TestImportMints, _post

        TestImportMints()._setup()
        story = _story()
        story["dialogue_glosses"] = [{"word": "ja", "translation": "yes"}]
        lines = story["scenes"][0]["lines"]
        story["scenes"] = [{"label": "A", "lines": lines[1:3]}, {"label": "B", "lines": lines[4:6]}]
        story["cards"]["items"] = [_sentence(3, 2), _sentence(6, 5)]
        story["cards"]["items"][0]["line"], story["cards"]["items"][1]["line"] = 2, 4
        resp = await _post("/api/story/import", {"curriculum_id": "c1", "day": 2, "story": story})
        assert resp.status_code == 201
        assert [r.getMessage() for r in caplog.records if "LESSON_CUE_SHARED" in r.getMessage()] == [
            "LESSON_CUE_SHARED set=middag line=2 — its cue opens its scene and another card shows it too",
            "LESSON_CUE_SHARED set=middag line=4 — its cue opens its scene and another card shows it too",
        ]


def test_replace_card_list_fills_the_list_it_stores():
    from app.models.lesson import Lesson
    from app.srs.lesson_card_mint import replace_card_list
    from app.storage.store import ContentStore

    store = ContentStore(":memory:")
    story = _story()
    story["cards"]["items"] = [story["cards"]["items"][0]]
    store.save_lesson(
        "l-1", "c1", 1, Lesson(title="t", language_code="no", sections=[], generation_metadata={"story": story})
    )
    db = SRSDatabase(":memory:")

    replace_card_list(store, db, "l-1", _story()["cards"])

    stored = store.get_lesson("l-1").generation_metadata["story"]["cards"]
    assert _before_texts({"cards": stored}, 3) == ["Skal vi gå?"]


def test_a_list_stored_without_its_scenes_is_left_as_it_is():
    story = _story()
    del story["scenes"]
    before = copy.deepcopy(story)
    assert fill_cue_context(story, {cue_key(["Ja."]): {"sent:other:1"}}) == []
    assert story == before


class TestEdges:
    def test_a_shared_cue_on_a_card_with_its_own_picture_is_told_apart_by_it(self):
        story = _story()
        lines = story["scenes"][0]["lines"]
        story["scenes"] = [{"label": "A", "lines": lines[1:3]}, {"label": "B", "lines": lines[4:6]}]
        story["cards"]["items"] = [_sentence(3, 2, picture="a.svg"), _sentence(6, 5)]
        story["cards"]["items"][0]["line"], story["cards"]["items"][1]["line"] = 2, 4
        story["cards"]["items"].insert(0, _sentence(5, None, picture="b.svg"))
        story["cards"]["items"][0]["line"] = 3
        assert fill_cue_context(story, {}) == []
        assert _item(story, 2)["picture"] == "a.svg"
        assert (_item(story, 4)["picture"], "scene" in _item(story, 4)) == ("b.svg", False)

    def test_a_before_line_must_be_an_object_with_a_speaker_string(self, language_no):
        story = _story()
        fill_cue_context(story, {})
        _item(story, 3)["cue"]["before"] = ["Skal vi gå?"]
        with pytest.raises(ValueError, match=r"cue.before\[0\] must be an object"):
            validate_story(story, language=language_no)
        story = _story()
        fill_cue_context(story, {})
        del _item(story, 3)["cue"]["before"][0]["speaker"]
        with pytest.raises(ValueError, match=r"cue.before\[0\].speaker must be a string"):
            validate_story(story, language=language_no)


# --------------------------------------------------------------------------
# Review of PR #601 (findings-review-2026-12-16-pr601.md): F2 and F1
# --------------------------------------------------------------------------


class TestCueKey:
    def test_case_and_punctuation_do_not_tell_cues_apart(self):
        """F2: 'Aa, diay.' (day 17) and 'Aa, diay?' (day 25) are the same cue to the learner."""
        assert cue_key(["Aa, diay."]) == cue_key(["aa diay?"]) == ("aa diay",)
        assert cue_key(["Ja!"]) == cue_key(["ja."])
        assert cue_key(["Ja.", "Nei."]) != cue_key(["Ja."])

    def test_a_deck_cue_in_other_punctuation_is_shared(self):
        story = _story()
        del story["cards"]["items"][2]
        fill_cue_context(story, {cue_key(["Ja?"]): {"sent:other:1"}})
        assert _before_texts(story, 3) == ["Skal vi gå?"]

    def test_two_listed_cues_in_other_punctuation_are_shared(self):
        story = _story()
        story["scenes"][0]["lines"][4]["text"] = "Ja!"
        cue = _item(story, 6)["cue"]
        cue["text"] = cue["spoken"] = "Ja!"
        fill_cue_context(story, {})
        assert _before_texts(story, 3) == ["Skal vi gå?"]
        assert _before_texts(story, 6) == ["Er du sulten?"]


class TestStoredListsCount:
    """F1: a list attached before its day is studied has no rows yet, but its cues are the deck's soon."""

    def _store_with(self, story: dict):
        from app.models.lesson import Lesson
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        from app.models.curriculum import Curriculum, CurriculumDay

        day = CurriculumDay(day=1, title="d", focus="f", learning_objective="o", collocations=[])
        store.save_curriculum("c1", Curriculum(id="c1", topic="t", language_code="no", cefr_level="A1", days=[day]))
        store.save_lesson(
            "l-1", "c1", 1, Lesson(title="t", language_code="no", sections=[], generation_metadata={"story": story})
        )
        return store

    def test_a_stored_unminted_list_counts(self):
        from app.srs.lesson_card_mint import fill_deck_cue_context

        first = _story()
        first["cards"]["set"] = "lista"
        first["cards"]["items"] = [first["cards"]["items"][1]]  # line 3, cued by 'Ja.'
        store = self._store_with(first)
        second = _story()
        second["cards"]["set"] = "listb"
        second["cards"]["items"] = [second["cards"]["items"][1]]
        _item(second, 3)["cue"] = _cue(5)  # 'Ja.' again, a later line
        _item(second, 3)["line"] = 6
        _item(second, 6).update({k: v for k, v in _sentence(6, 5).items() if k != "cue"})

        fill_deck_cue_context(SRSDatabase(":memory:"), "no", second, store=store)

        assert _before_texts(second, 6) == ["Er du sulten?"]

    def test_the_lists_own_stored_copy_does_not_count(self):
        from app.srs.lesson_card_mint import fill_deck_cue_context

        story = _story()
        del story["cards"]["items"][2]
        store = self._store_with(copy.deepcopy(story))
        fill_deck_cue_context(SRSDatabase(":memory:"), "no", story, store=store)
        assert "before" not in _item(story, 3)["cue"]

    def test_stored_cue_chains_reads_each_days_latest_lesson(self):
        from app.models.lesson import Lesson
        from app.srs.lesson_card_mint import stored_cue_chains

        old = _story()
        store = self._store_with(old)
        new = _story()
        new["cards"]["items"] = [new["cards"]["items"][3]]  # the re-import keeps only line 7
        store.save_lesson(
            "l-2", "c1", 1, Lesson(title="t", language_code="no", sections=[], generation_metadata={"story": new})
        )
        assert stored_cue_chains(store) == {cue_key(["Da spiser vi."]): {"sent:middag:7"}}


def test_a_stored_list_from_before_the_own_scene_rule_is_left_as_it_is():
    """F4: a cue that is not an earlier line of its scene (stored before validation said so) is skipped."""
    story = _story()
    _item(story, 3)["cue"] = _cue(5)  # 'Ja.' at line 5, after line 3
    _item(story, 3)["cue"]["text"] = _item(story, 3)["cue"]["spoken"] = "Takk."
    before = copy.deepcopy(_item(story, 3))
    fill_cue_context(story, {})
    assert _item(story, 3) == before
