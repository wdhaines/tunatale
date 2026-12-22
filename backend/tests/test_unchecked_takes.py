"""A take drawn where the checks cannot run is remembered, then heard where they can (tunatale-bcrf).

Vertex is faked at HTTP (respx) and the checker at its constructor port, as in
``test_gemini38_tts.py``. Every database is a file under ``tmp_path``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
import respx

from app.audio.gemini_tts import GeminiTTSService
from app.audio.model_pin import pinned_model
from app.audio.take_check import Check, TakeChecker
from app.audio.take_recheck import Deck, backfill, recheck
from app.audio.tts_router import RoutingTTSService
from app.audio.unchecked_takes import UncheckedTake, UncheckedTakes, carry_normalized
from app.config import settings
from app.languages import TakeCheckConfig
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase
from app.storage.store import ContentStore
from app.storage.user_dbs import UserDatabases
from tests.test_gemini38_tts import MODEL, URL, _Checker, _reply, _svc

VOICE = "ceb-PH-KoreGemini"
LEGACY = "gemini-2.5-flash-tts"


def _sha(audio: bytes) -> str:
    return hashlib.sha256(audio).hexdigest()


class Ear(_Checker):
    """Fails every take whose bytes hold ``bad``. ``deaf``: its models would not load."""

    def __init__(self, bad: bytes = b"BAD", *, deaf: bool = False) -> None:
        super().__init__()
        self.bad, self.deaf = bad, deaf

    def unavailable(self, *, one_word: bool) -> bool:
        return self.deaf

    def other_word(self, audio: bytes, text: str) -> list:
        return [Check("word", False, -2.0, "'kiri' said as 'kini'")] if self.bad in audio and not self.deaf else []


@dataclass
class Voice:
    """The app's TTS service over a fake Vertex, with a checker that can be swapped (the switch of machine)."""

    cache: Path
    ear: Ear = field(default_factory=lambda: Ear(deaf=True))
    log: UncheckedTakes = field(init=False)
    tts: RoutingTTSService = field(init=False)

    def __post_init__(self) -> None:
        self.log = UncheckedTakes(self.cache / "unchecked")
        kw = {"cache_dir": self.cache, "take_checker": lambda locale: self.ear, "unchecked": self.log}

        async def token() -> str:
            return "t"

        v38 = _svc(cut=lambda audio, n: [audio + b"#%d" % i for i in range(n)], **kw)
        gemini = GeminiTTSService(model=MODEL, min_delay=0, token_provider=token, v38=v38, **kw)
        self.tts = RoutingTTSService(gemini, gemini, cache_dir=self.cache)


@pytest.fixture
def voice() -> Voice:
    return Voice(settings.tts_cache_dir)


@pytest.fixture
def vertex():
    """Vertex answering from a list, then GOOD for ever."""
    answers: list[bytes] = []
    with respx.mock:
        route = respx.post(URL).mock(side_effect=lambda _r: _reply(answers.pop(0) if answers else b"GOOD"))
        route.answers = answers
        yield route


# --- recording ---------------------------------------------------------------


async def test_a_take_no_model_could_hear_is_recorded_with_its_request(voice, vertex, tmp_path):
    with pinned_model(MODEL, "Wolff 3"):
        await voice.tts.synthesize("Unsa ni?", VOICE, tmp_path / "o.mp3", line=True)

    (take,) = voice.log.all()
    assert take.pieces == [{"shas": [_sha(b"MP3:GOOD")], "file": next(voice.cache.glob("*.mp3")).name}]
    assert (take.text, take.voice_id, take.model, take.lesson) == ("Unsa ni?", VOICE, MODEL, "Wolff 3")
    assert take.request == {"text": "Unsa ni?", "line": True}
    assert take.at.endswith("+00:00")


async def test_a_take_the_checks_heard_is_not_recorded(voice, vertex, tmp_path):
    voice.ear.deaf = False
    await voice.tts.synthesize("Unsa ni?", VOICE, tmp_path / "o.mp3", line=True)
    assert voice.log.all() == []


async def test_a_language_with_no_checker_records_nothing(tmp_path, vertex):
    log = UncheckedTakes(tmp_path / "u")
    await _svc(unchecked=log).synthesize("sila", VOICE, tmp_path / "o.mp3")
    await _svc(unchecked=log, take_checker=lambda locale: None).synthesize("sila", VOICE, tmp_path / "o.mp3")
    assert log.all() == []


async def test_a_cache_hit_is_not_recorded_again(voice, vertex, tmp_path):
    await voice.tts.synthesize("Unsa ni?", VOICE, tmp_path / "o.mp3", line=True)
    voice.log.remove(voice.log.all()[0])
    await voice.tts.synthesize("Unsa ni?", VOICE, tmp_path / "o.mp3", line=True)
    assert voice.log.all() == []


async def test_a_ladder_is_one_record_of_all_its_pieces(voice, vertex, tmp_path):
    ladder = (("ni", (("ni", "ˈni"),)), ("Unsa ni?", None))
    await voice.tts.synthesize("ni", VOICE, tmp_path / "o.mp3", ladder=ladder, ladder_index=0)
    (take,) = voice.log.all()
    assert [p["shas"] for p in take.pieces] == [[_sha(b"MP3:GOOD#0")], [_sha(b"MP3:GOOD#1")]]
    assert sorted(p["file"] for p in take.pieces) == sorted(f.name for f in voice.cache.glob("*.mp3"))
    assert take.text == "Unsa ni?"


@respx.mock
async def test_a_2_5_take_is_recorded_too(voice, tmp_path):
    import base64

    from app.audio.gemini_tts import _SYNTHESIS_URL

    respx.post(_SYNTHESIS_URL).mock(
        return_value=httpx.Response(200, json={"audioContent": base64.b64encode(b"OLD").decode()})
    )
    with pinned_model(LEGACY, "Wolff 1"):
        await voice.tts.synthesize("sila", VOICE, tmp_path / "o.mp3", rate="-10%", phonemes={"sila": "si.ˈla"})
    (take,) = voice.log.all()
    assert take.model == LEGACY
    assert take.request == {"text": "sila", "rate": "-10%", "phonemes": {"sila": "si.ˈla"}}
    voice.ear = Ear()
    voice.ear.doubled = lambda audio, text: [Check("doubled", False, -1.0, "said 'sila' twice")]
    failures, unheard = await voice.tts.hear([b"OLD"], VOICE, LEGACY, take.request)
    assert failures == ["doubled (said 'sila' twice, -1.0)"] and not unheard


async def test_a_take_no_checker_exists_for_is_unheard_not_passed(voice):
    voice.ear = None
    assert await voice.tts.hear([b"x"], VOICE, MODEL, {"text": "sila"}) == ([], True)


def test_a_deployment_with_no_other_learners_has_no_other_decks(tmp_path):
    assert UserDatabases(tmp_path / "users", ["ceb"]).every_deck() == []


def test_the_checker_says_which_of_its_models_is_missing():
    def broken(_id):
        raise ImportError("no torch")

    config = TakeCheckConfig(
        model_id="m",
        model_language="ceb",
        model_factory=broken,
        normalize=lambda t: t,
        swaps={"t": "p"},
        listener_id="l",
        listener_factory=broken,
    )
    checker = TakeChecker(config, decode=lambda a: None)
    assert not checker.unavailable(one_word=True)  # nothing asked yet, so nothing known missing
    checker.listen(b"x", "ta")
    assert checker.unavailable(one_word=True) and not checker.unavailable(one_word=False)
    checker.margin(b"x", "ta")
    assert checker.unavailable(one_word=False)


def test_a_language_with_no_listener_is_not_missing_one():
    config = TakeCheckConfig(
        model_id="m", model_language="ceb", model_factory=lambda _: None, normalize=lambda t: t, swaps={}
    )
    assert not TakeChecker(config).unavailable(one_word=True)


def test_an_unreadable_record_is_loud_and_kept(tmp_path, caplog):
    log = UncheckedTakes(tmp_path)
    (tmp_path / "x.json").write_text("{")
    assert log.all() == []
    assert "UNCHECKED_TAKE_UNREADABLE x.json" in caplog.text
    assert (tmp_path / "x.json").exists()


async def test_a_take_is_kept_when_its_record_cannot_be_written(vertex, tmp_path, caplog):
    (tmp_path / "u").write_text("a file where the folder goes")
    svc = _svc(unchecked=UncheckedTakes(tmp_path / "u"), take_checker=lambda locale: Ear(deaf=True))
    await svc.synthesize("sila", VOICE, tmp_path / "o.mp3")
    assert (tmp_path / "o.mp3").read_bytes() == b"MP3:GOOD"
    assert "UNCHECKED_TAKE_NOT_RECORDED 'sila'" in caplog.text


def test_normalizing_a_clip_no_one_recorded_changes_nothing(tmp_path):
    carry_normalized(b"a", b"b")
    assert not (settings.tts_cache_dir / "unchecked").exists()


def test_no_test_shares_the_apps_media_folder(tmp_path):
    """These tests name a clip by its bytes, so two xdist workers wrote and removed one file in backend/media
    (gate of 2026-12-22: a take read as gone). Each test has its own folder."""
    assert settings.media_dir.is_relative_to(tmp_path)


# --- hearing them --------------------------------------------------------------


@pytest.fixture
def deck(tmp_path) -> Deck:
    path = str(tmp_path / "ceb.db")
    return Deck("ceb", SRSDatabase(path), ContentStore(path), owner=True)


def _card(deck: Deck, text: str = "kiri") -> int:
    deck.srs_db.add_collocation(
        SyntacticUnit(text=text, translation="this", word_count=1, difficulty=1, source="user"), language_code="ceb"
    )
    return next(i for i, item, _ in deck.srs_db.list_collocations(limit=50)[0] if item.syntactic_unit.text == text)


def _store(deck: Deck, coll_id: int, name: str, audio: bytes, kind: str = "audio_tts") -> None:
    settings.media_dir.mkdir(parents=True, exist_ok=True)
    (settings.media_dir / name).write_bytes(audio)
    deck.srs_db.add_media(coll_id, kind, name, f"media/{name}", name, _sha(audio), len(audio))


def _dirty(deck: Deck, coll_id: int) -> str:
    return deck.srs_db.get_dirty_fields(deck.srs_db.get_guid_by_collocation_id(coll_id)) or ""


async def _no_lessons(_deck, _id, _lesson) -> None:
    raise AssertionError("no lesson plays this take")


async def _run(voice, decks, *, max_usd=1.0, render=_no_lessons):
    return await recheck(
        voice.log,
        voice.tts,
        decks,
        cache_dir=voice.cache,
        media_dir=settings.media_dir,
        max_usd=max_usd,
        render_lesson=render,
        normalize=lambda audio: b"N:" + audio,
    )


async def _card_take(voice, deck, tmp_path, *, normalized: bool = True) -> int:
    """A card's word drawn on the box, its loudness set, and stored as the pipeline stores it."""
    await voice.tts.synthesize("kiri", VOICE, tmp_path / "o.mp3")
    for clip in voice.cache.glob("*.mp3"):
        clip.unlink()  # a card's take is in no cache file
    audio = (tmp_path / "o.mp3").read_bytes()
    if normalized:
        carry_normalized(audio, b"N:" + audio)
        audio = b"N:" + audio
    coll_id = _card(deck)
    _store(deck, coll_id, f"tts_kiri_{_sha(audio)[:8]}.mp3", audio)
    return coll_id


async def test_a_good_take_is_cleared_and_nothing_is_drawn(voice, vertex, deck, tmp_path):
    coll_id = await _card_take(voice, deck, tmp_path)
    before = deck.srs_db.get_audio_filename(coll_id)
    voice.ear = Ear()
    report = await _run(voice, [deck])
    assert (report.waiting, report.passed, report.failed) == (1, 1, [])
    assert voice.log.all() == [] and vertex.call_count == 1
    assert deck.srs_db.get_audio_filename(coll_id) == before and "audio" not in _dirty(deck, coll_id)


async def test_a_bad_card_take_is_replaced_and_its_card_plays_the_new_one(voice, vertex, deck, tmp_path):
    vertex.answers.append(b"BAD")
    coll_id = await _card_take(voice, deck, tmp_path)
    old = deck.srs_db.get_audio_filename(coll_id)
    voice.ear = Ear()

    report = await _run(voice, [deck])

    new = deck.srs_db.get_audio_filename(coll_id)
    assert new == f"tts_kiri_{_sha(b'N:MP3:GOOD')[:8]}.mp3" != old
    assert (settings.media_dir / new).read_bytes() == b"N:MP3:GOOD"
    assert "audio" in _dirty(deck, coll_id)
    assert voice.log.all() == []
    assert report.languages == ["ceb"] and report.cards == 1
    (failed,) = report.failed
    assert (failed.text, failed.redrawn) == ("kiri", True)
    assert failed.failures == ["word ('kiri' said as 'kini', -2.0)"]
    # Only its word row was touched, and the file another report may still play is left.
    assert (settings.media_dir / old).exists()


async def test_over_the_price_nothing_is_drawn_and_the_bad_take_still_waits(voice, vertex, deck, tmp_path):
    vertex.answers.append(b"BAD")
    coll_id = await _card_take(voice, deck, tmp_path)
    old = deck.srs_db.get_audio_filename(coll_id)
    voice.ear = Ear()
    report = await _run(voice, [deck], max_usd=0.0)
    assert vertex.call_count == 1 and len(voice.log.all()) == 1
    assert deck.srs_db.get_audio_filename(coll_id) == old
    assert report.failed[0].redrawn is False and 0 < report.max_usd < 0.01
    assert report.languages == []


async def test_where_the_models_are_still_missing_every_take_stays_listed(voice, vertex, deck, tmp_path):
    await _card_take(voice, deck, tmp_path)
    report = await _run(voice, [deck])
    assert (report.unheard, report.passed, report.failed) == (1, 0, [])
    assert len(voice.log.all()) == 1


async def test_a_take_nothing_plays_any_more_is_dropped(voice, vertex, deck, tmp_path):
    coll_id = await _card_take(voice, deck, tmp_path)
    deck.srs_db.delete_all_media_for_kind(coll_id, "audio_tts")
    voice.ear = Ear()
    report = await _run(voice, [deck])
    assert report.gone == 1 and voice.log.all() == []


async def test_a_file_missing_from_disk_counts_as_gone(voice, vertex, deck, tmp_path):
    coll_id = await _card_take(voice, deck, tmp_path)
    (settings.media_dir / deck.srs_db.get_audio_filename(coll_id)).unlink()
    voice.ear = Ear()
    assert (await _run(voice, [deck])).gone == 1


async def test_two_cards_playing_one_bad_take_are_one_language_to_sync(voice, vertex, deck, tmp_path):
    vertex.answers.append(b"BAD")
    await _card_take(voice, deck, tmp_path)
    _store(deck, _card(deck, "kini"), "tts_kini_00000000.mp3", b"N:MP3:BAD")
    voice.ear = Ear()
    report = await _run(voice, [deck])
    assert (report.cards, report.languages) == (2, ["ceb"])


async def test_every_learners_card_gets_the_new_take(voice, vertex, deck, tmp_path):
    vertex.answers.append(b"BAD")
    await _card_take(voice, deck, tmp_path)
    path = str(tmp_path / "other.db")
    other = Deck("ceb", SRSDatabase(path), ContentStore(path), owner=False)
    theirs = _card(other)
    _store(other, theirs, "tts_kiri_x.mp3", b"N:MP3:BAD")
    voice.ear = Ear()
    report = await _run(voice, [deck, other])
    assert report.cards == 2
    assert other.srs_db.get_audio_filename(theirs) == f"tts_kiri_x_{_sha(b'N:MP3:GOOD')[:8]}.mp3"
    # Named by the request, not by its bytes: left there, the next card would be given the bad take again.
    assert not (settings.media_dir / "tts_kiri_x.mp3").exists()
    assert (voice.cache.parent / "tts-cache-rerolled" / "tts_kiri_x.mp3").read_bytes() == b"N:MP3:BAD"


async def test_a_failed_draw_puts_the_old_clip_back_and_keeps_the_record(voice, vertex, deck, tmp_path, caplog):
    vertex.answers.append(b"BAD")
    await voice.tts.synthesize("Unsa ni?", VOICE, tmp_path / "o.mp3", line=True)
    (clip,) = voice.cache.glob("*.mp3")
    vertex.mock(return_value=httpx.Response(400, text="no"))
    voice.ear = Ear()
    report = await _run(voice, [deck])
    assert clip.read_bytes() == b"MP3:BAD" and len(voice.log.all()) == 1
    assert report.failed[0].redrawn is False
    assert "UNCHECKED_TAKE_REDRAW_FAILED 'Unsa ni?'" in caplog.text


def _lesson(title: str, line: str) -> Lesson:
    return Lesson(
        title=title,
        language_code="ceb",
        sections=[Section(SectionType.NATURAL_SPEED, [Phrase(line, VOICE, "ceb")])],
        narrator_voice=None,
        gemini_model=MODEL,
    )


async def test_a_bad_lesson_take_is_redrawn_and_only_the_lessons_playing_it_are_rendered(
    vertex, deck, tmp_path, monkeypatch
):
    """The clip keeps its cache name, so the lesson's own render picks the new one up."""
    voice = Voice(settings.tts_cache_dir)
    # The lesson's own plan addresses the clip, so the adapter must spell as the live one does.
    from app.languages import get_tts_spelling_for_tts_locale

    voice.tts._gemini._v38._spell_for = get_tts_spelling_for_tts_locale
    vertex.answers.append(b"BAD")
    with pinned_model(MODEL, "L"):
        await voice.tts.synthesize("Unsa ni?", VOICE, tmp_path / "o.mp3", line=True)
    (clip,) = voice.cache.glob("*.mp3")
    lessons = {"plays": _lesson("L", "Unsa ni?"), "other": _lesson("M", "Asa ka?"), "silent": _lesson("N", "Unsa ni?")}
    monkeypatch.setattr(deck.store, "list_lessons", lambda: [(i, "c", 1, x) for i, x in lessons.items()])
    monkeypatch.setattr(deck.store, "lesson_ids_with_audio", lambda ids: {"plays", "other"} & set(ids))
    rendered = []

    async def render(d, lesson_id, lesson):
        rendered.append((d.code, lesson_id, lesson.title))

    voice.ear = Ear()
    report = await _run(voice, [deck], render=render)
    assert rendered == [("ceb", "plays", "L")] and report.lessons == ["L"]
    assert clip.read_bytes() == b"MP3:GOOD" and voice.log.all() == []
    (moved,) = (voice.cache.parent / "tts-cache-rerolled").iterdir()
    assert moved.read_bytes() == b"MP3:BAD"


async def test_a_lesson_that_fails_to_render_is_named(vertex, deck, voice, tmp_path, monkeypatch, caplog):
    vertex.answers.append(b"BAD")
    with pinned_model(MODEL, "L"):
        await voice.tts.synthesize("Asa ka?", VOICE, tmp_path / "o.mp3", line=True)
    monkeypatch.setattr(deck.store, "list_lessons", lambda: [("plays", "c", 1, _lesson("L", "Asa ka?"))])
    monkeypatch.setattr(deck.store, "lesson_ids_with_audio", lambda ids: set(ids))

    async def render(*_a):
        raise RuntimeError("ffmpeg")

    voice.ear = Ear()
    report = await _run(voice, [deck], render=render)
    assert report.lessons == [] and report.lessons_not_rendered == ["L"]
    assert "UNCHECKED_TAKE_LESSON_NOT_RENDERED 'L'" in caplog.text


async def test_a_bad_ladder_is_drawn_again_whole(voice, vertex, deck, tmp_path):
    vertex.answers.append(b"BAD")
    ladder = (("ni", (("ni", "ˈni"),)), ("Unsa ni?", None))
    await voice.tts.synthesize("ni", VOICE, tmp_path / "o.mp3", ladder=ladder, ladder_index=0)
    voice.ear = Ear()
    report = await _run(voice, [deck])
    assert report.failed[0].redrawn and voice.log.all() == []
    assert sorted(f.read_bytes() for f in voice.cache.glob("*.mp3")) == [b"MP3:GOOD#0", b"MP3:GOOD#1"]


async def test_a_take_no_draw_fixes_is_kept_and_counted_as_given_up(voice, vertex, deck, tmp_path, caplog):
    """Every draw fails: the take that failed least is kept, as any render does, and the gave-up bead counts it."""
    vertex.mock(side_effect=lambda _r: _reply(b"BAD"))
    await _card_take(voice, deck, tmp_path)
    voice.ear = Ear()
    report = await _run(voice, [deck])
    assert report.failed[0].redrawn and voice.log.all() == []
    assert "TAKE_CHECK_GAVE_UP 'kiri'" in caplog.text


# --- the cards drawn before the list existed -------------------------------------


def test_backfill_lists_the_word_audio_made_since_a_moment(voice, deck):
    for word, made in (("hatod", "2026-12-20 03:10:36"), ("balay", "2026-12-01 00:00:00")):
        coll_id = _card(deck, word)
        _store(deck, coll_id, f"tts_{word}.mp3", word.encode())
        with deck.srs_db._get_conn() as conn:
            conn.execute("UPDATE media SET created_at = ? WHERE collocation_id = ?", (made, coll_id))
            conn.commit()
    forvo = _card(deck, "tana")
    _store(deck, forvo, "ceb_tana.mp3", b"forvo", kind="audio_forvo")

    assert backfill(voice.log, [deck], "2026-12-19 18:57:00") == 1
    (take,) = voice.log.all()
    assert take.text == "hatod" and take.voice_id == VOICE
    assert take.pieces == [{"shas": ["", _sha(b"hatod")], "file": None}]
    assert take.request["text"] == "hatod" and take.request["stress_spelling"]
    assert backfill(voice.log, [deck], "2026-12-19 18:57:00") == 0  # already listed


def test_backfill_passes_over_a_language_whose_takes_are_not_checked(voice, tmp_path):
    path = str(tmp_path / "no.db")
    deck = Deck("no", SRSDatabase(path), ContentStore(path), owner=True)
    _store(deck, _card(deck, "forteller"), "tts_forteller.mp3", b"x")
    assert backfill(voice.log, [deck], "2000-01-01 00:00:00") == 0


def test_a_record_round_trips(tmp_path):
    log = UncheckedTakes(tmp_path)
    take = UncheckedTake(
        pieces=[{"shas": ["a"], "file": None}],
        voice_id=VOICE,
        model=MODEL,
        lesson=None,
        text="ta",
        request={"text": "ta"},
    )
    log.add(take)
    assert log.all() == [take]
    assert json.loads(next(tmp_path.glob("*.json")).read_text())["text"] == "ta"
