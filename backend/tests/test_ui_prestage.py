"""The next study day's UI-label cards get their picture and sound before their sync (tunatale-xnv9.14).

The release adds a label card's row and the mint fetches its media in the SAME sync, so the
learner waited 14-108 s for it. The pass under test runs after a sync, holds the media of the
cards the NEXT study day will release, and the mint reads the hold. It must change nothing
else: not which cards come, not their order, not the day's count.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from app.cards.media.pipeline import MediaResult
from app.cards.media.ui_prestage import HELD_KEY, held_media, prestage_ui_cards
from app.cards.media.vocab_media import read_picture, store_tt_media
from app.common.guid import compute_guid
from app.config import settings
from app.models.srs_item import Direction
from app.plugins.anki_sync.sync import AnkiSync
from app.plugins.anki_sync.sync_writer import OfflineWriter
from app.srs import base_list
from app.srs.anki_mirror.rollover import anki_today
from app.srs.database import SRSDatabase
from app.srs.ui_cards import PER_DAY, UiCard, release_ui_cards
from tests._helpers.anki_sync_create_new import FakeReader, _make_dual_collection_conn
from tests._helpers.col_crt import col_crt_of

LANG = "no"
# Day 2 is the real study day, so the release phase (which reads the clock) needs no patching.
DAY_2 = anki_today
FIRST = [UiCard(w, "", e, "noun", "new") for w, e in (("lampe", "lamp"), ("stol", "chair"), ("bord", "table"))]
SECOND = [UiCard(w, "", e, "noun", "new") for w, e in (("kopp", "cup"), ("skje", "spoon"), ("gaffel", "fork"))]
LATER = [UiCard("kniv", "", "knife", "noun", "new")]
CARDS = FIRST + SECOND + LATER


class Source:
    """Every media source answering, at the ``media_fn`` boundary; ``calls`` is what it was asked."""

    def __init__(self, **answers):
        self.calls: list[tuple[str, dict]] = []
        self.answers = answers

    async def __call__(self, word, english, **kw):
        self.calls.append((word, kw))
        answer = self.answers.get(word)
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return answer
        if kw.get("audio") == "none":
            return _media(word, audio_bytes=None, audio_source=None)
        return _media(word)

    @property
    def words(self) -> list[str]:
        return [word for word, _ in self.calls]


def _media(word: str, **changes) -> MediaResult:
    fields = {
        "audio_bytes": f"snd-{word}".encode(),
        "audio_source": "tts",
        "image_bytes": f"pic-{word}".encode(),
        "image_ext": "png",
        "image_url": f"https://pictures.test/{word}",
        "image_status": "ok",
        "image_source": "pixabay",
    }
    return MediaResult(**{**fields, **changes})


class Rig:
    """One learner's deck and collection, taken from a day-1 sync to a day-2 one."""

    def __init__(self):
        self.db = SRSDatabase(":memory:")
        self.conn = _make_dual_collection_conn()
        self.sync = AnkiSync(
            _anki_col_crt=col_crt_of(self.conn),
            db=self.db,
            _reader=FakeReader(),
            _writer=OfflineWriter(self.conn),
            language_code=LANG,
        )

    async def mint(self, source) -> object:
        return await self.sync.sync_create_new(
            deck_name="0. Slovene", model_name="Slovene Vocabulary", _media_fn=source
        )

    async def day_1(self, cards=CARDS) -> None:
        release_ui_cards(self.db, cards, language_code=LANG, today=DAY_2() - timedelta(days=1))
        await self.mint(Source())

    async def prestage(self, source, cards=CARDS):
        return await prestage_ui_cards(
            self.db, source, language_code=LANG, cards=cards, today=DAY_2() - timedelta(days=1)
        )

    async def day_2(self, source, cards=CARDS):
        release = self.sync.release_ui_cards(cards=cards)
        return release, await self.mint(source)

    def note(self, word: str) -> str:
        return self.conn.execute("SELECT flds FROM notes WHERE sfld = ?", (word,)).fetchone()["flds"]

    def new_cards(self) -> list[tuple]:
        rows = self.conn.execute(
            "SELECT n.sfld, c.ord, c.due FROM cards c JOIN notes n ON n.id = c.nid ORDER BY c.due, c.ord"
        )
        return [tuple(r) for r in rows]

    def coll_id(self, card: UiCard) -> int:
        return self.db.get_collocation_id_by_guid(_guid(card))

    def hold(self) -> dict:
        row = self.db.get_anki_state_cache(HELD_KEY)
        return json.loads(row[0]) if row is not None else {}


def _guid(card: UiCard) -> str:
    return compute_guid(card.text, LANG, card.disambig)


@pytest.fixture
def rig():
    return Rig()


def _refuse_network():
    return Source(**{c.text: AssertionError(f"the sync asked the network for {c.text}") for c in CARDS})


class TestTheNextSyncFetchesNothing:
    async def test_the_second_days_mint_makes_no_call_and_its_notes_are_whole(self, rig):
        await rig.day_1()
        ahead = Source()
        report = await rig.prestage(ahead)
        assert ahead.words == [c.text for c in SECOND]
        assert (report.planned, report.held, report.fetched) == (3, 3, 3)

        at_sync = _refuse_network()
        release, created = await rig.day_2(at_sync)

        assert at_sync.calls == []
        assert release.added == [c.key for c in SECOND]
        assert (created.image_ok, created.image_failed) == (3, 0)
        for card in SECOND:
            coll = rig.coll_id(card)
            sound, picture = rig.db.get_audio_filename(coll), rig.db.get_image_filename(coll)
            assert f"[sound:{sound}]" in rig.note(card.text)
            assert f'<img src="{picture}">' in rig.note(card.text)
            assert read_picture(sound) == f"snd-{card.text}".encode()
            assert read_picture(picture) == f"pic-{card.text}".encode()

    async def test_without_the_pass_the_sync_makes_the_calls(self, rig):
        """The control: the same two days, nothing held."""
        await rig.day_1()
        at_sync = Source()
        await rig.day_2(at_sync)
        assert at_sync.words == [c.text for c in SECOND]

    async def test_what_comes_and_in_which_order_is_the_same_either_way(self):
        plain, ahead = Rig(), Rig()
        for rig in (plain, ahead):
            await rig.day_1()
        before = (ahead.new_cards(), ahead.db.ui_cards_released(), len(ahead.db.list_items_without_anki_note()))
        await ahead.prestage(Source())
        after = (ahead.new_cards(), ahead.db.ui_cards_released(), len(ahead.db.list_items_without_anki_note()))
        assert after == before  # no row, no card, no budget spent early
        assert ahead.db.get_collocation_by_guid(_guid(SECOND[0])) is None

        releases = [(await rig.day_2(Source()))[0] for rig in (plain, ahead)]
        assert releases[0] == releases[1]
        assert len(releases[0].added) == PER_DAY
        assert plain.new_cards() == ahead.new_cards()
        assert plain.db.ui_cards_released() == ahead.db.ui_cards_released()

    async def test_a_second_sync_the_same_day_releases_nothing_and_keeps_the_hold(self, rig):
        await rig.day_1()
        await rig.prestage(Source())
        held = rig.hold()
        yesterday = DAY_2() - timedelta(days=1)
        assert release_ui_cards(rig.db, CARDS, language_code=LANG, today=yesterday).added == []

        again = Source()
        report = await rig.prestage(again)
        assert again.calls == []
        assert (report.planned, report.held, report.fetched) == (3, 3, 0)
        assert rig.hold() == held

    async def test_the_pass_after_the_mint_lets_go_of_what_was_used(self, rig):
        await rig.day_1()
        await rig.prestage(Source())
        await rig.day_2(_refuse_network())
        await prestage_ui_cards(rig.db, Source(), language_code=LANG, cards=CARDS, today=DAY_2())
        assert set(rig.hold()) == {_guid(LATER[0])}


class TestTheMintsOwnGuardsHold:
    async def test_a_held_picture_another_card_took_meanwhile_is_refused(self, rig, caplog):
        await rig.day_1()
        await rig.prestage(Source())
        kopp = SECOND[0]
        taken = f"pic-{kopp.text}".encode()
        store_tt_media(rig.db, rig.coll_id(FIRST[0]), "image", "img_other.png", taken)

        # The mint's one retry, asked for a picture alone; it finds another.
        at_sync = Source(kopp=_media("kopp", image_bytes=b"another cup", image_url="https://pictures.test/2"))
        await rig.day_2(at_sync)
        assert at_sync.words == ["kopp"]
        kw = at_sync.calls[0][1]
        assert kw["audio"] == "none"
        assert "https://pictures.test/kopp" in kw["used_image_urls"]
        assert read_picture(rig.db.get_image_filename(rig.coll_id(kopp))) == b"another cup"

    async def test_a_picture_another_card_shows_already_is_not_held(self, rig):
        await rig.day_1()
        store_tt_media(rig.db, rig.coll_id(FIRST[0]), "image", "img_other.png", b"pic-kopp")
        report = await rig.prestage(Source())  # the retry brings the same picture again
        assert report.missed == 1
        assert _guid(SECOND[0]) not in rig.hold()

    async def test_a_drawn_word_asks_for_sound_alone_and_keeps_its_drawing(self, rig):
        five = [UiCard("fem", "", "five", "number", "new")]
        source = Source(fem=_media("fem", image_bytes=None, image_ext=None, image_url=None, image_status="skipped"))
        await rig.prestage(source, cards=five)
        assert source.calls[0][1]["skip_image"] is True
        at_sync = Source()
        await rig.day_2(at_sync, cards=five)
        assert at_sync.calls == []
        assert rig.db.get_image_filename(rig.coll_id(five[0])).endswith(".svg")
        assert "[sound:" in rig.note("fem")

    async def test_a_metered_voice_is_not_rendered_ahead(self, rig, monkeypatch):
        """Forvo alone, as at the mint; and its "no recording" is an answer, not a miss."""
        monkeypatch.setattr(settings, "deferred_card_tts_providers", ["azure"])
        await rig.day_1()
        silent = {c.text: _media(c.text, audio_bytes=None, audio_source=None) for c in SECOND}
        source = Source(**silent)
        await rig.prestage(source)
        assert {kw["audio"] for _, kw in source.calls} == {"forvo"}
        at_sync = _refuse_network()
        await rig.day_2(at_sync)
        assert at_sync.calls == []
        assert "[sound:" not in rig.note("kopp")

    async def test_a_word_with_no_picture_anywhere_is_an_answer(self, rig):
        await rig.day_1()
        none = _media("kopp", image_bytes=None, image_ext=None, image_url=None, image_status="no_results")
        await rig.prestage(Source(kopp=none))
        _, created = await rig.day_2(_refuse_network())
        assert (created.image_ok, created.image_no_results) == (2, 1)
        assert "<img" not in rig.note("kopp")

    async def test_a_held_picture_is_barred_for_the_cards_after_it(self, rig):
        await rig.day_1()
        await rig.prestage(Source(skje=RuntimeError("no network")))
        at_sync = Source()
        await rig.day_2(at_sync)
        assert at_sync.words == ["skje"]
        assert "https://pictures.test/kopp" in at_sync.calls[0][1]["used_image_urls"]


class TestAMissFallsBackToTheSync:
    @pytest.mark.parametrize(
        "answer",
        [
            RuntimeError("no network"),
            _media("kopp", image_bytes=None, image_status="rate_limited"),
            _media("kopp", audio_bytes=None, audio_source=None),
            MediaResult(),
        ],
        ids=["raised", "picture-not-searched", "no-sound", "nothing-at-all"],
    )
    async def test_a_failed_fetch_is_not_held_and_costs_the_others_nothing(self, rig, answer):
        await rig.day_1()
        report = await rig.prestage(Source(kopp=answer))
        assert (report.held, report.missed) == (2, 1)
        at_sync = Source()
        await rig.day_2(at_sync)
        assert at_sync.words == ["kopp"]
        assert "[sound:" in rig.note("kopp") and "<img" in rig.note("kopp")

    async def test_an_edited_list_is_fetched_at_the_sync(self, rig):
        """A new word has no hold, and a changed gloss makes the old picture the wrong one."""
        await rig.day_1()
        await rig.prestage(Source())
        glass = UiCard("glass", "", "glass", "noun", "new")
        mug = UiCard("kopp", "", "mug", "noun", "new")
        at_sync = Source()
        await rig.day_2(at_sync, cards=[*FIRST, mug, glass, SECOND[1]])
        assert at_sync.words == ["kopp", "glass"]

    async def test_a_held_file_that_is_gone_is_fetched_at_the_sync(self, rig):
        await rig.day_1()
        await rig.prestage(Source())
        (settings.media_dir / rig.hold()[_guid(SECOND[0])]["image_file"]).unlink()
        assert held_media(rig.db, _guid(SECOND[0]), "cup") is None
        at_sync = Source()
        await rig.day_2(at_sync)
        assert at_sync.words == ["kopp"]


class TestMovedCards:
    """A waiting card the release moves up: its media is fetched ahead only if the sync would fetch it."""

    WAITING = UiCard("kopp", "", "cup", "noun", "queued")

    def _wait(self, rig) -> int:
        word = base_list.BaseWord(400, "noun", "cup", "kopp", "reviewed")
        base_list.mint_base_words(rig.db, [word], language_code=LANG, list_name="625")
        return rig.coll_id(self.WAITING)

    async def test_one_with_no_note_yet_is_held(self, rig):
        self._wait(rig)
        source = Source()
        await rig.prestage(source, cards=[self.WAITING])
        assert source.words == ["kopp"]
        release, _ = await rig.day_2(_refuse_network(), cards=[self.WAITING])
        assert release.moved == [rig.coll_id(self.WAITING)]
        assert "[sound:" in rig.note("kopp") and "<img" in rig.note("kopp")

    async def test_one_with_its_media_is_left_alone(self, rig):
        coll = self._wait(rig)
        store_tt_media(rig.db, coll, "image", "img_cup.png", b"cup")
        store_tt_media(rig.db, coll, "audio_tts", "tts_kopp.mp3", b"kopp")
        source = Source()
        report = await rig.prestage(source, cards=[self.WAITING])
        assert (source.calls, report.planned) == ([], 0)

    async def test_one_already_in_anki_is_left_alone(self, rig):
        """The sync mints nothing for it, so it would fetch nothing either."""
        self._wait(rig)
        rig.db.set_anki_ids(_guid(self.WAITING), 501, {Direction.RECOGNITION: 5010, Direction.PRODUCTION: 5011})
        source = Source()
        report = await rig.prestage(source, cards=[self.WAITING])
        assert (source.calls, report.planned) == ([], 0)


class TestThePass:
    async def test_it_leaves_one_line_in_the_sync_log(self, rig):
        await rig.day_1()
        boom = RuntimeError("boom key=abc123")
        await rig.prestage(Source(kopp=boom, skje=boom))
        line = settings.sync_log.read_text(encoding="utf-8").splitlines()[-1]
        assert "PRESTAGE_UI_CARDS planned=3 held=1 fetched=1 missed=2" in line
        assert line.count("RuntimeError:boom") == 1 and "abc123" not in line

    async def test_the_sync_says_what_it_used_and_what_it_fetched(self, rig):
        """Without it a lost hold reads as a slow day: the pass's own line still says held=3."""
        await rig.day_1()
        await rig.prestage(Source())
        (settings.media_dir / rig.hold()[_guid(SECOND[0])]["image_file"]).unlink()
        await rig.day_2(Source())
        lines = settings.sync_log.read_text(encoding="utf-8").splitlines()
        assert lines[-1].endswith(" HELD_MEDIA used=2 fetched=1")

        await rig.mint(Source())  # nothing to mint: no line
        assert settings.sync_log.read_text(encoding="utf-8").splitlines() == lines

    async def test_the_registered_list_is_read_when_none_is_given(self, rig):
        report = await prestage_ui_cards(rig.db, Source(), language_code=LANG)
        assert report.planned == PER_DAY

    async def test_a_language_with_no_list_does_nothing(self, rig):
        source = Source()
        report = await prestage_ui_cards(rig.db, source, language_code="tl")
        assert (source.calls, report.planned) == ([], 0)

    async def test_two_passes_at_once_fetch_each_card_once(self, rig):
        """Two quick syncs: the second pass steps aside."""
        second: list = []

        class Overlapping(Source):
            async def __call__(self, word, english, **kw):
                if not self.calls:
                    second.append(await rig.prestage(Source(), cards=SECOND))
                return await super().__call__(word, english, **kw)

        source = Overlapping()
        await rig.prestage(source, cards=SECOND)
        assert second[0].skipped_busy
        assert source.words == [c.text for c in SECOND]
