"""Pytest configuration for TunaTale test suite."""

import contextlib
import json
import os
import sqlite3
import subprocess
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest

from app.models.srs_item import Direction
from app.plugins.anki_sync.sync import CardRecord, NoteRecord

pytest.register_assert_rewrite("tests.conftest")


def anki_day_anchor(today: date) -> datetime:
    """A UTC instant guaranteed INSIDE the current Anki-day window — its 4 AM
    rollover start (the count queries treat the start as inclusive).

    Date-sensitive badge/count fixtures must stamp ``last_review`` /
    ``introduced_at`` here, NOT at a naive ``today 12:00``. In the
    ``[midnight, 4 AM)`` local rollover band ``_anki_day_bounds_utc`` shifts the
    active window back a day, so an afternoon ``today`` timestamp lands *outside*
    it and reviewed-/introduced-today counts read 0 — which flaked these tests
    whenever CI ran in that band (~00:00–04:00 UTC). The window start is always
    ``<= now`` and inside ``[start, end)``, so it counts in every wall-clock hour.
    """
    from app.srs.database import _anki_day_bounds_utc

    start_iso, _ = _anki_day_bounds_utc(today)
    return datetime.fromisoformat(start_iso)


def anki_prev_day_anchor(today: date) -> datetime:
    """A UTC instant guaranteed BEFORE the current Anki-day window (one second
    before its 4 AM start) — the robust "reviewed yesterday" stamp.

    A naive ``yesterday 12:00`` is unsafe: in the ``[midnight, 4 AM)`` rollover
    band the active window is ``[yesterday 4 AM, today 4 AM)``, so yesterday noon
    falls *inside* it and an "excludes yesterday" assertion flips.
    """
    return anki_day_anchor(today) - timedelta(seconds=1)


class NoGeminiCredentials:
    """A google-auth credential that is never valid and will not refresh.

    ``RuntimeError``, not ``OSError``: the adapter retries transport errors six
    times with a pacing delay between them, and this has to fail at once.
    """

    valid = False

    def refresh(self, request) -> None:
        raise RuntimeError("Gemini TTS reached from a test with no fake: hand the adapter a token provider")


@pytest.fixture(autouse=True)
def _settings_overrides(monkeypatch, tmp_path):
    """Override settings that touch user data to tmp_path so tests never write to ~/.tunatale.

    Why it exists: a full-suite run on a checkout *without* this fixture wrote
    ~30 synthetic-collection backups into the real ``~/.tunatale/anki-backups``
    and the keep-30 retention cap pruned every real 17 MB snapshot.

    Also pins the lemmatizer to the deterministic ``lowercase`` default so the
    suite never depends on the developer's ``.env`` ``lemmatizer_type`` OR on which
    NLP engines happen to be installed (a local ``classla`` flag, or classla being
    importable, would change computed lemmas and break lemma-sensitive tests). With
    the gate pinned to ``lowercase``, ``get_lemmatizer(code)`` returns
    ``LowercaseLemmatizer`` for every language; the ``lru_cache`` is cleared so no
    stale engine leaks across tests. Tests that want a stub monkeypatch
    ``app.api.srs.get_lemmatizer`` themselves.
    """
    from app.config import settings
    from app.srs.lemmatizer import get_lemmatizer

    monkeypatch.setattr(settings, "anki_backup_dir", tmp_path / "anki-backups")
    # Cheap argon2. Production's cost is ~0.13 s CPU per hash or verify, and the
    # auth tests assert route behaviour (throttle order, status codes, cookies),
    # not hash strength: five logins put a test at 0.7-0.9 s of its 1 s CPU budget,
    # and a busy laptop tipped it over (tests/test_auth_passwords.py::TestCostProfile
    # covers the default cost; the prod profile refuses "minimal").
    monkeypatch.setattr(settings, "password_hash_cost", "minimal")
    # The configured Gemini model, pinned to 2.5 for the suite. The shipped
    # default is 3.8 since tunatale-tegj.8, but most Gemini tests were written
    # about the 2.5 path an unpinned clip took (slicer, enunciation, the cost
    # report, re-roll), and they still describe it: the Wolff 1-2 lessons and
    # their cards live on it until 2027-06-15. Tests of the switch itself set
    # 3.8 (test_gemini_default_switch.py) and read the shipped default off the
    # field, so this pin cannot hide a change to it.
    monkeypatch.setattr(settings, "gemini_tts_model", "gemini-2.5-flash-tts")
    # Startup DB-backup rotation writes here; pin to tmp so the suite never
    # snapshots into the real ~/.tunatale/db-backups.
    monkeypatch.setattr(settings, "db_backup_dir", tmp_path / "db-backups")
    # Same exposure, worse consequence: pre-migration snapshots are NEVER pruned,
    # so anything the suite wrote into the real ~/.tunatale would accumulate
    # forever. The v0-bootstrap skip means an ordinary run writes nothing, but a
    # test that seeds a populated DB and then drives app.main's lifespan would.
    monkeypatch.setattr(settings, "migration_backup_dir", tmp_path / "pre-migration-backups")
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{tmp_path / 'tunatale.db'}")
    # The PLURAL map, pinned for the same reason as the singular one above and then
    # some. `resolve_language_context(code, settings)` prefers `database_urls[code]`
    # whenever `code` is not None — and the peer-sync endpoint always supplies a
    # concrete code (the X-TT-Language middleware defaults it). A developer's .env
    # sets database_urls to the REAL ./tunatale_sl.db / ./tunatale_no.db, so any
    # test that drives peer_sync through the API layer reconciles the user's real
    # collection data. Found 2026-07-30 while draining the mock ledger: the three
    # endpoint tests had peer_sync itself mocked, which is the only reason this
    # never fired. CI has no such .env, so it would have been local-only.
    monkeypatch.setattr(
        settings,
        "database_urls",
        {code: f"sqlite:///{tmp_path / f'tunatale_{code}.db'}" for code in settings.database_urls},
    )
    # Pin the active language + deck to deterministic test values so neither the
    # production defaults (config.py) nor a developer's real .env (which may point
    # at Norwegian) leak in. Synthetic collections use the "0. Slovene" deck and
    # the "sl" language; sync reads settings.target_language for the GUID language
    # (sync_engine) and settings.anki_deck_name for the deck. Tests that need other
    # values monkeypatch over these (autouse runs first).
    monkeypatch.setattr(settings, "anki_deck_name", "0. Slovene")
    monkeypatch.setattr(settings, "target_language", "sl")
    # Peer-sync touches TT's own collection and reads the user's real collection (for
    # curDeck mirroring); pin both to tmp_path so no test reads or mutates the real
    # ~/.tunatale/tt_collection.anki2 or ~/Library/.../collection.anki2.
    monkeypatch.setattr(settings, "tt_collection_path", tmp_path / "tt_collection.anki2")
    monkeypatch.setattr(settings, "anki_collection_path", tmp_path / "collection.anki2")
    # Media-dir resolution / symlink (peer-sync media push) reads this and would
    # otherwise touch the real ~/Library/.../collection.media. Pin to a tmp path
    # that does not exist, so _resolve_media_dir falls back and _ensure_tt_media_linked
    # no-ops in tests.
    monkeypatch.setattr(settings, "anki_media_path", tmp_path / "collection.media")
    monkeypatch.setattr(settings, "sync_log", tmp_path / "logs" / "sync.log")
    # The LLM token-usage ledger otherwise appends to the real ~/.tunatale file
    # (and would read a developer's real spend into tally assertions).
    monkeypatch.setattr(settings, "llm_usage_ledger_path", tmp_path / "llm_usage.log")
    # Same trap, one provider along: the Azure TTS character ledger would
    # otherwise append to the real ~/.tunatale/azure_tts_usage.log.
    monkeypatch.setattr(settings, "azure_tts_usage_ledger_path", tmp_path / "azure_tts_usage.log")
    # The remaining ~/.tunatale paths, found by the property test in
    # test_settings_isolation.py rather than by an incident. The warning log was
    # the costly one: every lifespan-booting test installs the (process-global)
    # file handler at settings.warning_log, so a full gate pushed ~1K fixture
    # warnings into the real log and its rotation deleted the only evidence of a
    # production gloss failure (tunatale-0c2t). The TTS and alignment caches are
    # content-addressed, so a fake clip written there by a test would be reused
    # by the next REAL render of the same key.
    monkeypatch.setattr(settings, "warning_log", tmp_path / "logs" / "warnings.log")
    monkeypatch.setattr(settings, "client_log", tmp_path / "logs" / "client.log")
    monkeypatch.setattr(settings, "media_trace_log", tmp_path / "logs" / "media-trace.log")
    monkeypatch.setattr(settings, "action_log", tmp_path / "logs" / "actions.log")
    monkeypatch.setattr(settings, "timing_log", tmp_path / "logs" / "timings.log")
    monkeypatch.setattr(settings, "anki_fallback_log", tmp_path / "logs" / "anki-fallback.log")
    monkeypatch.setattr(settings, "tts_cache_dir", tmp_path / "tts-cache")
    monkeypatch.setattr(settings, "audio_alignment_cache_dir", tmp_path / "alignment-cache")
    # Add-time vocab media (POST /items, /listen, base cards) reads this key to
    # decide whether to fetch image+audio. A developer's real ``.env`` key would
    # otherwise make card-creating endpoint tests hit Pixabay/Forvo live. Pin
    # empty so generation no-ops by default; tests that exercise it set the key
    # and inject the fetch/query functions (see test_vocab_media_endpoints.py).
    monkeypatch.setattr(settings, "pixabay_api_key", "")
    # LanGeek has no key to blank, so the endpoint is the pin: empty means the
    # search answers "disabled" without a request (tunatale-xsbh). Tests that
    # exercise the client pass their own api_url and a mock transport.
    monkeypatch.setattr(settings, "langeek_api_url", "")
    # Same trap as pixabay above, one provider along: a developer's real .env
    # carries a live AZURE_SPEECH_KEY, so any test that reached a real
    # synthesize() would bill the F0 quota and hit the network. Pinned empty so
    # such a call raises loudly ("AZURE_SPEECH_KEY is
    # not set") instead of silently succeeding against the live endpoint. Tests
    # that exercise the adapter pass an explicit key (see test_azure_tts.py).
    monkeypatch.setattr(settings, "azure_speech_key", "")
    # Same trap, a third provider along, and the one with no key to blank. Gemini
    # resolves credentials through google-auth: a developer's .env names a real
    # service-account file, and with that path pinned empty the adapter falls
    # back to the machine's own default discovery (gcloud), which is just as
    # real. So the pin is the credential: a stand-in that refuses to mint a
    # token, which stops a synthesis before any request is made.
    # Measured 2026-10-08: a Cebuano /listen test with no fake made 22 live
    # requests in one run (real 5-9 KB mp3s in pytest's tmp dir, 108 s). Tests
    # that exercise the adapter hand it a token provider or their own
    # credentials (test_gemini_tts.py).
    import app.audio.gemini_tts as gemini_tts

    monkeypatch.setattr(gemini_tts, "_CREDENTIALS", NoGeminiCredentials())
    # The audio pre-stage (app.cards.media.audio_prestage) runs in the background
    # after a sync and on a deck open, and its fetch is the REAL media pipeline:
    # a Forvo request and a TTS render per card. Off by default, so no endpoint
    # test reaches either by accident; the tests that exercise it set the limit
    # and stand in for the network boundary.
    monkeypatch.setattr(settings, "prestage_audio_limit", 0)
    # TT's canonical media dir (served by the frontend; written by sync media gen
    # and the add-time vocab_media path). Pin to tmp so tests never write the real
    # backend/media. Hardcoded module constants, so patch every module's view:
    # the writer (sync), the server (srs), and the add-time store (vocab_media).
    tt_media = tmp_path / "tt-media"
    tt_media.mkdir(exist_ok=True)
    monkeypatch.setattr("app.plugins.anki_sync.sync._MEDIA_DIR", tt_media)
    monkeypatch.setattr("app.api.srs._MEDIA_DIR", tt_media)
    monkeypatch.setattr("app.cards.media.vocab_media._MEDIA_DIR", tt_media)
    # The fourth writer, and the one this list missed: cloze_tts.py's own comment
    # flagged it ("conftest.py pins the other three by name and never pinned this
    # one"). Three request paths now call synthesize_cloze_audios without an
    # explicit media_dir — add-time clozes, inflection clozes, and the cloze
    # sentence rewrite — so an unpinned default writes mp3s into the real
    # backend/media during a test run.
    monkeypatch.setattr("app.audio.cloze_tts._MEDIA_DIR", tt_media)
    # And the setting they all start from: the take recheck reads it at call time. Its tests name clips by
    # their bytes, so two xdist workers shared one file in backend/media, and one's unlink failed the other.
    monkeypatch.setattr(settings, "media_dir", tt_media)
    # Non-empty so _resolve_sync_password short-circuits and tests never shell out to
    # the real macOS Keychain. Tests of the Keychain path override this to "". The
    # gated --run-peer-sync integration test provides a real throwaway password via
    # the environment, so honour that when present rather than clobbering it.
    # `... or "test-sync-pw"`, not a default arg: a blanked `.env` puts `sync_password=`
    # (empty) into os.environ, and an empty value must still fall back to the dummy so
    # _resolve_sync_password short-circuits (an empty value would shell out to the mocked
    # `security` and consume a driver side-effect). Lowercase matches the Pydantic field
    # and the other peer-sync env vars, so SIM112's uppercase rule doesn't fit.
    monkeypatch.setattr(settings, "sync_password", os.environ.get("sync_password") or "test-sync-pw")  # noqa: SIM112
    monkeypatch.setattr(settings, "lemmatizer_type", "lowercase")
    get_lemmatizer.cache_clear()


_APP_STATE_SNAPSHOT: dict = {}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_setup(item):
    """Snapshot ``app.state`` before ANY of the test's fixtures run.

    ``app.state`` is process-global and ~20 test files assign to it directly
    (``app.state.llm = mock_llm``) without restoring. Serially a later file
    happened to reset it; under ``pytest -n auto`` a worker ran
    ``test_multi_user_routing`` right after ``test_review_session_manual_create``
    and hit ``/api/llm/*`` with a leaked MagicMock (CI, 2026-09-27: "'MagicMock'
    object can't be awaited"). Reproduce: run those two files in that order.

    Hooks, not an autouse fixture: a fixture's teardown runs BEFORE the
    ``monkeypatch`` undo of fixtures that monkeypatched ``app.state`` (it was
    instantiated earlier), so clearing there made the undo raise KeyError.
    Restoring after the whole teardown sidesteps the ordering. Safe because no
    module/session/class-scoped fixture touches ``app.state`` (checked
    2026-09-27); only the attribute table is restored, not objects mutated in
    place.
    """
    from app.main import app

    _APP_STATE_SNAPSHOT[item.nodeid] = dict(app.state._state)
    yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item, nextitem):
    yield
    snapshot = _APP_STATE_SNAPSHOT.pop(item.nodeid, None)
    if snapshot is not None:
        from app.main import app

        app.state._state.clear()
        app.state._state.update(snapshot)


@pytest.fixture(autouse=True)
def _autoclose_sqlite_connections(monkeypatch):
    """Track and close every sqlite3.Connection opened during a test.

    Belt-and-suspenders safety net: individual tests should still wrap
    sqlite3.connect calls in `with closing(...)`. This fixture catches any
    that slip through and prevents ResourceWarning noise from hiding real
    warnings.
    """
    real_connect = sqlite3.connect
    opened: list[sqlite3.Connection] = []

    def tracking_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        return conn

    monkeypatch.setattr(sqlite3, "connect", tracking_connect)
    yield
    for conn in opened:
        with contextlib.suppress(sqlite3.ProgrammingError):
            conn.close()
    # The Norwegian lexicon keeps one connection per thread across lookups; one
    # opened in this test is now closed, so drop it rather than hand the next
    # test a dead connection (tunatale-ivbw).
    from app.plugins.languages.no.lexicon_syllables import close_shared_lexicons

    close_shared_lexicons()


@pytest.fixture
def language():
    """Slovene language configuration.

    ⚠️ NOT the default for new tests — see ``language_no``. Kept as-is because
    ~100 existing test modules depend on it; renaming or re-pointing it would be
    a large diff across parity-sensitive tests for no behavioural gain.
    """
    from app.languages import get_language

    return get_language("sl")


@pytest.fixture
def language_no():
    """Norwegian language configuration — the default for NEW tests.

    Norwegian is the active development language (2026-09-09), and the `no`
    plugin registers facets `sl` does not: ``lemma_plausible_fn``,
    ``breakdown_spans_fn``, ``alignment``, a syllabifier. A Slovene test silently
    skips those paths, so a bug living in one is unreachable.

    That is not hypothetical. `tunatale-q5pl` — the listen preview naming a word
    `snøm`, a lemma fragment no card is ever keyed on — survived because EVERY
    preview test is Slovene and ``get_lemma_plausible("sl")`` is ``None``, which
    makes the screen a no-op and the bug invisible.

    ⚠️ Stub the lemmatizer rather than loading stanza:
    ``tests/_helpers/lemmatizer.py::StubLemmatizer``.
    """
    from app.languages import get_language

    return get_language("no")


@pytest.fixture
def srs_db():
    """In-memory SRS database, empty at test start."""
    from app.srs.database import SRSDatabase

    with SRSDatabase(":memory:") as db:
        yield db


def make_card_record(
    *,
    anki_card_id: int = 90010,
    ord: int = 0,
    queue: int = 2,
    reps: int = 5,
    lapses: int = 0,
    stability: float = 5.0,
    difficulty: float = 4.5,
    due_date: date | None = None,
    due_at: datetime | None = None,
    fsrs_known: bool = True,
    card_type: int = 0,  # Anki's cards.type (0=New, 1=Learn, 2=Review, 3=Relearn)
    **overrides,
) -> CardRecord:
    """Create a CardRecord with sensible defaults for sync tests."""
    if due_at is None:
        if due_date is None:
            due_date = date.today()
        due_at = datetime.combine(due_date, time(4, 0), tzinfo=UTC)
    # The Slovene/Norwegian shape: ord 0 is recognition. A test of a notetype
    # where it is not (Pimsleur) passes direction= explicitly.
    overrides.setdefault("direction", Direction.RECOGNITION if ord == 0 else Direction.PRODUCTION)
    return CardRecord(
        anki_card_id=anki_card_id,
        ord=ord,
        queue=queue,
        reps=reps,
        lapses=lapses,
        card_type=card_type,
        stability=stability,
        difficulty=difficulty,
        due_at=due_at,
        fsrs_known=fsrs_known,
        **overrides,
    )


def make_note_record(
    *,
    anki_note_id: int = 9001,
    anki_guid: str | None = None,
    l2_text: str = "banka",
    translation: str = "bank",
    sentence_translation: str = "",
    disambig_key: str = "",
    mod: int = 0,
    cards: list | None = None,
    note: str | None = "",
    **overrides,
) -> NoteRecord:
    """Create a NoteRecord with sensible defaults for sync tests."""
    from app.common.guid import compute_guid

    if anki_guid is None:
        anki_guid = compute_guid(l2_text, "sl", disambig_key)
    if cards is None:
        cards = [make_card_record()]
    return NoteRecord(
        anki_note_id=anki_note_id,
        anki_guid=anki_guid,
        l2_text=l2_text,
        translation=translation,
        sentence_translation=sentence_translation,
        note=note,
        disambig_key=disambig_key,
        mod=mod,
        cards=cards,
        **overrides,
    )


def build_minimal_anki_db(
    tmp_path: Path,
    deck_name: str = "0. Slovene",
    deck_id: int = 12345,
    use_decks_table: bool = False,
    col_crt: int | None = None,
    decks_table_with_real_common: bool = False,
) -> Path:
    """Create a minimal collection.anki2 for testing.

    Contains 5 notes with 2 cards each (recognition ord=0, production ord=1).
    Note 5 (knjiga) has empty cards.data to trigger the fallback log.
    Production card of note 3 (miza) is suspended (queue=-1).
    col_crt defaults to 1704067200 (2024-01-01 UTC) so tests can compute expected due_dates.

    When *decks_table_with_real_common* is True, the decks row gets a real
    protobuf ``common`` blob (field 3=4513, field 7=37803) instead of ``'{}'``.
    Implies ``use_decks_table=True``.
    """
    if col_crt is None:
        col_crt = 1704067200  # 2024-01-01 00:00:00 UTC
    db_path = tmp_path / "collection.anki2"
    conn = sqlite3.connect(str(db_path))

    conn.execute("""CREATE TABLE col (
        id INTEGER, crt INTEGER, mod INTEGER, scm INTEGER, ver INTEGER,
        dty INTEGER, usn INTEGER, ls INTEGER, conf TEXT, models TEXT,
        decks TEXT, dconf TEXT, tags TEXT)""")
    conn.execute("""CREATE TABLE notes (
        id INTEGER, guid TEXT, mid INTEGER, mod INTEGER, usn INTEGER,
        tags TEXT, flds TEXT, sfld TEXT, csum INTEGER, flags INTEGER, data TEXT)""")
    conn.execute("""CREATE TABLE cards (
        id INTEGER, nid INTEGER, did INTEGER, ord INTEGER, mod INTEGER,
        usn INTEGER, type INTEGER, queue INTEGER, due INTEGER, ivl INTEGER,
        factor INTEGER, reps INTEGER, lapses INTEGER, left INTEGER,
        odue INTEGER, odid INTEGER, flags INTEGER, data TEXT)""")
    conn.execute("""CREATE TABLE revlog (
        id INTEGER, cid INTEGER, usn INTEGER, ease INTEGER, ivl INTEGER,
        lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER)""")

    if use_decks_table or decks_table_with_real_common:
        conn.execute("CREATE TABLE decks (id INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, common BLOB)")
        if decks_table_with_real_common:
            _REAL_BLOB = bytes.fromhex("18A12338ABA702")
            conn.execute("INSERT INTO decks VALUES (?, ?, 0, 0, ?)", (deck_id, deck_name, _REAL_BLOB))
        else:
            conn.execute("INSERT INTO decks VALUES (?, ?, 0, 0, '{}')", (deck_id, deck_name))
        decks_json = json.dumps({})
    else:
        decks_json = json.dumps(
            {
                "1": {"id": 1, "name": "Default"},
                str(deck_id): {"id": deck_id, "name": deck_name},
            }
        )

    conn.execute(
        "INSERT INTO col VALUES (1,?,0,0,11,0,0,0,'{}','{}',?,'{}','{}')",
        (col_crt, decks_json),
    )

    # 5 notes: plain text, HTML class="slovene", plain, plain, plain
    notes = [
        (1001, "anki_guid_1", 1000001, 0, 0, "", "banka\x1fbank", "banka", 0, 0, ""),
        (1002, "anki_guid_2", 1000001, 0, 0, "", '<span class="slovene">hiša</span>\x1fhouse', "hiša", 0, 0, ""),
        (1003, "anki_guid_3", 1000001, 0, 0, "", "miza\x1ftable", "miza", 0, 0, ""),
        (1004, "anki_guid_4", 1000001, 0, 0, "", "stol\x1fchair", "stol", 0, 0, ""),
        (1005, "anki_guid_5", 1000001, 0, 0, "", "knjiga\x1fbook", "knjiga", 0, 0, ""),
    ]
    conn.executemany("INSERT INTO notes VALUES (?,?,?,?,?,?,?,?,?,?,?)", notes)

    # 10 cards (2 per note). Note 1005 has empty data. Note 1003 production is suspended.
    cards = []
    for note_id, _, _, _, _, _, _, _, _, _, _ in notes:
        if note_id == 1005:
            rec_data = ""
            prod_data = ""
        else:
            rec_data = json.dumps({"s": 10.5, "d": 4.8})
            prod_data = json.dumps({"s": 5.2, "d": 5.1})
        prod_queue = -1 if note_id == 1003 else 2
        cards.append((note_id * 10, note_id, deck_id, 0, 0, 0, 2, 2, 10, 21, 2500, 5, 0, 0, 0, 0, 0, rec_data))
        cards.append(
            (note_id * 10 + 1, note_id, deck_id, 1, 0, 0, 2, prod_queue, 20, 14, 2500, 3, 0, 0, 0, 0, 0, prod_data)
        )

    conn.executemany("INSERT INTO cards VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", cards)
    conn.commit()
    conn.close()
    return db_path


def build_norwegian_anki_db(
    tmp_path: Path,
    deck_name: str = "0. 6000 Most Frequent Norwegian Words [Part 1]",
    deck_id: int = 22345,
    with_homographs: bool = False,
) -> Path:
    """Create a minimal collection.anki2 using the Norwegian field-map notetype.

    Unlike ``build_minimal_anki_db``, this writes the modern ``notetypes`` +
    ``fields`` tables so ``_fetch_notetype_meta`` resolves a real notetype name
    and the field-role profile kicks in. One recognition-only note (1 card),
    matching the real Norwegian deck. The L2 word sits at field index 1 and the
    English gloss at index 3 — NOT index 0/1 — so the test proves extraction is
    by field *name*, not position.

    When *with_homographs* is True, adds two notes sharing the surface "løfte"
    with different Word class (noun "promise" / verb "lift") so a test can pin
    that the Word-class disambig keeps homographs as separate collocations.
    """
    norwegian_mid = 1694414741634
    db_path = tmp_path / "collection.anki2"
    conn = sqlite3.connect(str(db_path))

    conn.execute("""CREATE TABLE col (
        id INTEGER, crt INTEGER, mod INTEGER, scm INTEGER, ver INTEGER,
        dty INTEGER, usn INTEGER, ls INTEGER, conf TEXT, models TEXT,
        decks TEXT, dconf TEXT, tags TEXT)""")
    conn.execute("""CREATE TABLE notes (
        id INTEGER, guid TEXT, mid INTEGER, mod INTEGER, usn INTEGER,
        tags TEXT, flds TEXT, sfld TEXT, csum INTEGER, flags INTEGER, data TEXT)""")
    conn.execute("""CREATE TABLE cards (
        id INTEGER, nid INTEGER, did INTEGER, ord INTEGER, mod INTEGER,
        usn INTEGER, type INTEGER, queue INTEGER, due INTEGER, ivl INTEGER,
        factor INTEGER, reps INTEGER, lapses INTEGER, left INTEGER,
        odue INTEGER, odid INTEGER, flags INTEGER, data TEXT)""")
    conn.execute("""CREATE TABLE revlog (
        id INTEGER, cid INTEGER, usn INTEGER, ease INTEGER, ivl INTEGER,
        lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER)""")
    conn.execute("CREATE TABLE notetypes (id INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB)")
    conn.execute("CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT, config BLOB)")

    conn.execute(
        "INSERT INTO notetypes VALUES (?, ?, 0, 0, NULL)", (norwegian_mid, "6000 Most Frequent Norwegian Words")
    )
    for ord_, name in enumerate(["Frequency index", "Norwegian word", "Word class", "Article", "English translation"]):
        conn.execute("INSERT INTO fields VALUES (?, ?, ?, NULL)", (norwegian_mid, ord_, name))

    decks_json = json.dumps({"1": {"id": 1, "name": "Default"}, str(deck_id): {"id": deck_id, "name": deck_name}})
    conn.execute("INSERT INTO col VALUES (1,1704067200,0,0,11,0,0,0,'{}','{}',?,'{}','{}')", (decks_json,))

    # flds: Frequency index | Norwegian word | Word class | Article | English translation
    # (være is a verb → blank Article)
    conn.execute(
        "INSERT INTO notes VALUES (3001, 'no_guid_1', ?, 0, 0, '', '1\x1fvære\x1fverb\x1f\x1fto be', 'være', 0, 0, '')",
        (norwegian_mid,),
    )
    # Single recognition card (ord=0), with FSRS memory state.
    conn.execute(
        "INSERT INTO cards VALUES (30010, 3001, ?, 0, 0, 0, 2, 2, 10, 21, 2500, 5, 0, 0, 0, 0, 0, ?)",
        (deck_id, json.dumps({"s": 15.78, "d": 8.7})),
    )

    if with_homographs:
        # Same surface "løfte", different Word class → must NOT merge.
        conn.execute(
            "INSERT INTO notes VALUES (3002, 'no_guid_2', ?, 0, 0, '', "
            "'1534\x1fløfte\x1fnoun\x1fet\x1fpromise', 'løfte', 0, 0, '')",
            (norwegian_mid,),
        )
        conn.execute(
            "INSERT INTO notes VALUES (3003, 'no_guid_3', ?, 0, 0, '', "
            "'1535\x1fløfte\x1fverb\x1f\x1flift', 'løfte', 0, 0, '')",
            (norwegian_mid,),
        )
        conn.execute(
            "INSERT INTO cards VALUES (30020, 3002, ?, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, '')", (deck_id,)
        )
        conn.execute(
            "INSERT INTO cards VALUES (30030, 3003, ?, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, '')", (deck_id,)
        )

    conn.commit()
    conn.close()
    return db_path


@pytest.fixture
def fake_anki_db(tmp_path):
    """Minimal collection.anki2 with 5 notes (deck '0. Slovene'), legacy format."""
    return build_minimal_anki_db(tmp_path)


@pytest.fixture
def fake_anki_db_modern(tmp_path):
    """Minimal collection.anki2 with separate decks table (modern Anki format)."""
    return build_minimal_anki_db(tmp_path, use_decks_table=True)


# Basic notetype id the real user's collection uses (kept for tests that need a
# matching pre-migration mid).
BASIC_NOTETYPE_MID = 1519651961633

# ``fake_anki_db_slovene_pairs`` note ids, exposed so assertions can reference them
# without repeating magic numbers. 2001/2002 are the ``jabolko`` pair, 2007..2010
# are the four homonym ``barva`` notes, etc. See ``build_slovene_pairs_anki_db``.
SLOVENE_PAIRS_IDS = {
    "jabolko_recognition": 2001,
    "jabolko_production": 2002,
    "pes_recognition": 2003,
    "pes_production": 2004,
    "macka_recognition": 2005,
    "macka_production": 2006,
    "barva_color_recognition": 2007,
    "barva_color_production": 2008,
    "barva_paint_recognition": 2009,
    "barva_paint_production": 2010,
    "hisa_recognition_only": 2011,
    "okno_production_only": 2012,
    "zmeda_unknown": 2013,
}


def _recognition_fields(
    slovene: str, english: str, audio_base: str, image: str, grammar: str = "", note: str = ""
) -> str:
    front = f'[sound:{audio_base}.mp3]<div class="slovene">{slovene}</div>'
    back = f'<img src="{image}"><div class="english">{english}</div>'
    if grammar:
        back += f'<div class="gram">{grammar}</div>'
    if note:
        back += f'<div class="note">{note}</div>'
    return front + "\x1f" + back


def _production_fields(
    slovene: str, english: str, audio_base: str, image: str, grammar: str = "", note: str = ""
) -> str:
    front = f'<div class="img"><img src="{image}"></div>'
    back = f'[sound:{audio_base}.mp3]<div class="slovene">{slovene}</div><div class="english">{english}</div>'
    if grammar:
        back += f'<div class="gram">{grammar}</div>'
    if note:
        back += f'<div class="note">{note}</div>'
    return front + "\x1f" + back


def _unknown_fields(slovene: str, english: str) -> str:
    # Bare text in fields[0] with no [sound:] prefix and no <div class="img">
    # wrapper — gives ``parse_notes`` no direction hint.
    return f'<div class="slovene">{slovene}</div>' + "\x1f" + f'<div class="english">{english}</div>'


def build_slovene_pairs_anki_db(tmp_path: Path) -> Path:
    """Build a modern-format Anki DB with 13 notes modeling the real user's 0. Slovene deck.

    Layout:
      - 3 paired words (jabolko, pes, mačka)                 — 6 notes, 6 cards
      - 1 homonym "barva" (2 meanings × 2 directions)         — 4 notes, 4 cards
      - 1 recognition-only singleton (hiša)                   — 1 note,  1 card
      - 1 production-only singleton (okno)                    — 1 note,  1 card
      - 1 unknown-direction note (zmeda)                      — 1 note,  1 card

    Cards from each pair-partner get distinct ``revlog`` rows so the merge-apply
    tests can assert that reparenting a card does not drop review history.
    """
    import sqlite3

    db_path = tmp_path / "collection.anki2"
    deck_id = 12345
    basic_mid = BASIC_NOTETYPE_MID

    conn = sqlite3.connect(str(db_path))
    conn.execute("""CREATE TABLE col (
        id INTEGER, crt INTEGER, mod INTEGER, scm INTEGER, ver INTEGER,
        dty INTEGER, usn INTEGER, ls INTEGER, conf TEXT, models TEXT,
        decks TEXT, dconf TEXT, tags TEXT)""")
    conn.execute("""CREATE TABLE notes (
        id INTEGER PRIMARY KEY, guid TEXT, mid INTEGER, mod INTEGER, usn INTEGER,
        tags TEXT, flds TEXT, sfld TEXT, csum INTEGER, flags INTEGER, data TEXT)""")
    conn.execute("""CREATE TABLE cards (
        id INTEGER PRIMARY KEY, nid INTEGER, did INTEGER, ord INTEGER, mod INTEGER,
        usn INTEGER, type INTEGER, queue INTEGER, due INTEGER, ivl INTEGER,
        factor INTEGER, reps INTEGER, lapses INTEGER, left INTEGER,
        odue INTEGER, odid INTEGER, flags INTEGER, data TEXT)""")
    conn.execute("""CREATE TABLE revlog (
        id INTEGER PRIMARY KEY, cid INTEGER, usn INTEGER, ease INTEGER, ivl INTEGER,
        lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER)""")
    conn.execute("""CREATE TABLE decks (
        id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, common BLOB, kind BLOB)""")
    conn.execute("""CREATE TABLE notetypes (
        id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB)""")
    conn.execute("""CREATE TABLE fields (
        ntid INTEGER, ord INTEGER, name TEXT, config BLOB, PRIMARY KEY (ntid, ord))""")
    conn.execute("""CREATE TABLE templates (
        ntid INTEGER, ord INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB, PRIMARY KEY (ntid, ord))""")

    col_crt = 1704067200  # 2024-01-01 UTC
    conn.execute(
        "INSERT INTO col VALUES (1,?,0,0,18,0,0,0,'{}','{}','{}','{}','{}')",
        (col_crt,),
    )
    conn.executemany(
        "INSERT INTO decks VALUES (?, ?, 0, 0, x'', x'')",
        [(1, "Default"), (deck_id, "0. Slovene")],
    )

    # Pre-migration Basic notetype (1 template). Minimal configs — tests don't
    # exercise Anki's renderer so opaque bytes are fine.
    conn.execute("INSERT INTO notetypes VALUES (?, 'Basic', 0, 0, x'')", (basic_mid,))
    conn.executemany(
        "INSERT INTO fields VALUES (?, ?, ?, x'')",
        [(basic_mid, 0, "Front"), (basic_mid, 1, "Back")],
    )
    conn.execute(
        "INSERT INTO templates VALUES (?, 0, 'Card 1', 0, 0, x'')",
        (basic_mid,),
    )

    notes = [
        # id, guid, fields, sfld
        (2001, "guid_jab_rec", _recognition_fields("jabolko", "apple", "sl_jabolko", "jabolko.jpg", "n."), "jabolko"),
        (2002, "guid_jab_pro", _production_fields("jabolko", "apple", "sl_jabolko", "jabolko.jpg", "n."), "jabolko"),
        (2003, "guid_pes_rec", _recognition_fields("pes", "dog", "sl_pes", "dog.jpg"), "pes"),
        (2004, "guid_pes_pro", _production_fields("pes", "dog", "sl_pes", "dog.jpg"), "pes"),
        (2005, "guid_mac_rec", _recognition_fields("mačka", "cat", "sl_macka", "cat.jpg"), "mačka"),
        (2006, "guid_mac_pro", _production_fields("mačka", "cat", "sl_macka", "cat.jpg"), "mačka"),
        # Homonym: same slovene "barva" maps to two distinct english meanings.
        # User flags these in the note field.
        (
            2007,
            "guid_barva_col_rec",
            _recognition_fields("barva", "color", "sl_barva_color", "color.jpg", note="⚠ same word as paint"),
            "barva",
        ),
        (
            2008,
            "guid_barva_col_pro",
            _production_fields("barva", "color", "sl_barva_color", "color.jpg", note="⚠ same word as paint"),
            "barva",
        ),
        (
            2009,
            "guid_barva_pai_rec",
            _recognition_fields("barva", "paint", "sl_barva_paint", "paint.jpg", note="⚠ same word as color"),
            "barva",
        ),
        (
            2010,
            "guid_barva_pai_pro",
            _production_fields("barva", "paint", "sl_barva_paint", "paint.jpg", note="⚠ same word as color"),
            "barva",
        ),
        # Singletons
        (2011, "guid_hisa_rec", _recognition_fields("hiša", "house", "sl_hisa", "house.jpg"), "hiša"),
        (2012, "guid_okno_pro", _production_fields("okno", "window", "sl_okno", "window.jpg"), "okno"),
        # Unknown-direction: no [sound:] in field[0], no <div class="img"> wrapper
        (2013, "guid_zmeda_unk", _unknown_fields("zmeda", "confusion"), "zmeda"),
    ]
    conn.executemany(
        "INSERT INTO notes VALUES (?, ?, ?, 0, 0, '', ?, ?, 0, 0, '')",
        [(nid, guid, basic_mid, fields, sfld) for (nid, guid, fields, sfld) in notes],
    )

    # Each note gets exactly 1 card (ord=0, Basic has 1 template). Recognition
    # cards have reps=5 so tests can verify FSRS state preservation. Production
    # partner cards have reps=1 where present — real data shows production cards
    # are almost entirely new but a few have received review.
    card_rows: list[tuple] = []
    # card_id = note_id * 10 keeps the correspondence readable in failures.
    reviewed_reps = {
        2001: 5,
        2003: 5,
        2005: 5,
        2007: 5,
        2009: 5,
        2011: 5,  # recognition
        2002: 1,
        2004: 1,
        2006: 1,
        2008: 1,
        2010: 1,  # production w/ reps
        2012: 0,
        2013: 0,
    }
    due_by_note = {
        2001: 10,
        2002: 20,
        2003: 11,
        2004: 21,
        2005: 12,
        2006: 22,
        2007: 13,
        2008: 23,
        2009: 14,
        2010: 24,
        2011: 15,
        2012: 25,
        2013: 0,
    }
    for nid, _guid, _flds, _sfld in notes:
        reps = reviewed_reps[nid]
        queue = 0 if reps == 0 else 2
        data = json.dumps({"s": 7.5, "d": 4.8}) if reps > 0 else ""
        card_rows.append(
            (
                nid * 10,
                nid,
                deck_id,
                0,
                0,
                0,
                2 if reps > 0 else 0,
                queue,
                due_by_note[nid],
                21 if reps > 0 else 0,
                2500 if reps > 0 else 0,
                reps,
                0,
                0,
                0,
                0,
                0,
                data,
            )
        )
    conn.executemany(
        "INSERT INTO cards VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        card_rows,
    )

    # Revlog: pair partners each get one entry; homonym partners get one; singletons
    # and unknown-direction notes have none. Gives us 10 revlog rows.
    revlog_rows: list[tuple] = []
    revlog_id = 1_700_000_000_000
    for nid in (2001, 2002, 2003, 2004, 2005, 2006, 2007, 2008, 2009, 2010):
        revlog_rows.append((revlog_id, nid * 10, 0, 3, 21, 10, 2500, 1200, 1))
        revlog_id += 1
    conn.executemany(
        "INSERT INTO revlog VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        revlog_rows,
    )
    conn.commit()
    conn.close()
    return db_path


@pytest.fixture
def fake_anki_db_slovene_pairs(tmp_path):
    """Realistic Slovene-deck fixture with pairs, homonyms, singletons, unknowns."""
    return build_slovene_pairs_anki_db(tmp_path)


def seed_direction(
    db,
    *,
    text: str,
    translation: str = "t",
    direction=None,
    state=None,
    due_date: date | None = None,
    due_at: datetime | None = None,
    stability: float = 1.0,
    difficulty: float = 5.0,
    reps: int = 0,
    lapses: int = 0,
    anki_card_id: int = 0,
    **extra_dstate,
) -> int:
    """Create one collocation + one direction in TT's DB for tests.

    Returns the row_id so tests can pass it to API routes or
    db.update_direction_by_id().
    """
    from app.models.srs_item import Direction, DirectionState, SRSState
    from app.models.syntactic_unit import SyntacticUnit

    _direction = Direction.RECOGNITION if direction is None else direction
    _state = SRSState.REVIEW if state is None else state

    unit = SyntacticUnit(text=text, translation=translation, word_count=1, difficulty=1, source="test")
    db.add_collocation(unit, language_code="sl")
    item = db.get_collocation(text)
    assert item is not None, f"seed_direction: collocation '{text}' not found after add_collocation"
    with db._get_conn() as conn:
        row_id = conn.execute("SELECT id FROM collocations WHERE text = ?", (text,)).fetchone()
    assert row_id is not None, f"seed_direction: id for '{text}' not found"
    if due_at is None:
        due_at = datetime.combine(due_date or date.today(), time(4, 0), tzinfo=UTC)
    dstate = DirectionState(
        direction=_direction,
        state=_state,
        due_at=due_at,
        stability=stability,
        difficulty=difficulty,
        reps=reps,
        lapses=lapses,
        anki_card_id=anki_card_id,
        **extra_dstate,
    )
    db.update_direction(item.guid, _direction, dstate)
    return row_id["id"]


_CASSETTES_DIR = Path(__file__).parent / "cassettes"


# Re-export fixtures so tests anywhere in the suite can request them.
from tests._helpers.sync_server import selfhost_sync_server  # noqa: E402, F401
from tests.anki_oracle.harness_fixtures import anki_queue, synthetic_collection  # noqa: E402, F401


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--llm-mode",
        choices=["mock", "live", "record", "patch"],
        default="mock",
        help="LLM mode for cassette fixtures: mock (replay), live, record, or patch.",
    )
    parser.addoption(
        "--run-oracle",
        action="store_true",
        default=False,
        help="Run @pytest.mark.oracle tests (spawns `uv run --with anki` subprocesses).",
    )
    parser.addoption(
        "--run-classla",
        action="store_true",
        default=False,
        help="Run @pytest.mark.classla tests (exercises the real classla Slovene pipeline).",
    )
    parser.addoption(
        "--run-stanza",
        action="store_true",
        default=False,
        help="Run @pytest.mark.stanza tests (exercises the real Stanza Norwegian pipeline).",
    )
    parser.addoption(
        "--run-peer-sync",
        action="store_true",
        default=False,
        help="Run @pytest.mark.peer_sync tests (requires self-host sync server).",
    )
    parser.addoption(
        "--cpu-budget",
        choices=["off", "report", "enforce"],
        default="off",
        help="Per-test CPU budget (tests/_helpers/cpu_budget.py): report offenders, or fail the run on them.",
    )
    parser.addoption(
        "--cpu-budget-scale",
        type=float,
        default=1.0,
        help="Multiply every CPU budget: an environment's measured residual after calibration (an x86 cloud session passes it).",
    )
    parser.addoption(
        "--record-rollover-readers",
        default=None,
        metavar="PATH",
        help="Write the node ids of tests that read the Anki rollover to PATH (tests/_helpers/rollover_band.py).",
    )
    parser.addoption(
        "--rollover-band",
        action="store_true",
        default=False,
        help="Run each test with the local clock 30 s before the 04:00 rollover (tests/_helpers/rollover_band.py).",
    )


def _put_pinned_ffmpeg_first() -> None:
    """A bare ``uv run pytest`` uses the build ``./test.sh`` does, if there is one (tunatale-xnv9.10).

    It never compiles here: without a build the tests run on whatever ffmpeg the machine has,
    and ``test_ffmpeg_pin.py`` says so."""
    found = subprocess.run(
        [Path(__file__).resolve().parents[2] / "build-ffmpeg.sh", "find"], capture_output=True, text=True, check=False
    )
    folder = found.stdout.strip()
    if folder and folder not in os.environ["PATH"].split(os.pathsep):
        os.environ["PATH"] = os.pathsep.join([folder, os.environ["PATH"]])


def pytest_configure(config: pytest.Config) -> None:
    _put_pinned_ffmpeg_first()
    if config.getoption("--cpu-budget") != "off":
        from tests._helpers.cpu_budget import CpuBudget

        config.pluginmanager.register(
            CpuBudget(
                enforce=config.getoption("--cpu-budget") == "enforce",
                allowance=config.getoption("--cpu-budget-scale"),
            ),
            "cpu-budget",
        )
    rollover_record = config.getoption("--record-rollover-readers")
    rollover_band = config.getoption("--rollover-band")
    if rollover_record or rollover_band:
        from tests._helpers.rollover_band import RolloverBand

        config.pluginmanager.register(RolloverBand(rollover_record, rollover_band), "rollover-band")
    config.addinivalue_line(
        "markers",
        "slow(reason): a test that must be slow; raises its CPU budget (tests/_helpers/cpu_budget.py).",
    )
    config.addinivalue_line(
        "markers",
        "oracle: requires --run-oracle (drives Anki's scheduler via subprocess).",
    )
    config.addinivalue_line(
        "markers",
        "classla: requires --run-classla (exercises the real classla Slovene pipeline).",
    )
    config.addinivalue_line(
        "markers",
        "stanza: requires --run-stanza (exercises the real Stanza Norwegian pipeline).",
    )
    config.addinivalue_line(
        "markers",
        "peer_sync: requires --run-peer-sync (drives Anki sync subprocess against a self-host server).",
    )
    # ⚠️ UNLIKE THE FOUR ABOVE, this one is not an opt-in gate — there is no
    # --run-ffmpeg and these tests always run locally and in the `backend` job.
    #
    # ⚠️ HOW TO CHECK THE MARKER IS COMPLETE, and how NOT to. ffmpeg must be
    # ABSENT from PATH, not present-and-failing. A shim that exists and exits 1
    # was the first probe used here (2026-09-01) and it under-reported: a caller
    # that catches CalledProcessError and falls back survives a failing binary
    # but dies on a missing one with FileNotFoundError. That gap reddened main
    # (run 33575171747) with two tests in test_anki_media_pipeline.py that the
    # shim had passed. Build the probe by symlinking every PATH binary EXCEPT
    # ffmpeg/ffprobe into a scratch dir and running with PATH set to just that:
    #     TZ=UTC PATH="$CLEAN" uv run pytest -n 4 --no-cov -q -m "not ffmpeg"
    # It must report zero failures.
    # It exists so CI's `backend-hostile-hour` job can deselect them with
    # `-m "not ffmpeg"` and skip installing ffmpeg altogether (12 modules, 236
    # tests as of 2026-09-19 — read the current figure with
    # `uv run pytest --collect-only -q -m ffmpeg`, since a written count rots).
    # Marking a test with it therefore REMOVES the 04:xx clock run and the rollover
    # band from it (CI's `backend`, at UTC+3, still runs it);
    # mark only tests that genuinely shell out to the binary.
    #
    # ⚠️ PIN SYNC_ENABLED=true WHEN RUNNING THE PROBE ABOVE, exactly as test.sh
    # does. Without it the dev .env leaves the Anki sync routes unregistered and
    # test_api_anki fails with 404s that look like the marker being incomplete
    # and are nothing of the kind (mis-diagnosed this way on 2026-09-19).
    config.addinivalue_line(
        "markers",
        "ffmpeg: shells out to a real ffmpeg binary on PATH.",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    # Slow tests first (a stable sort, so the rest keep their order): one that starts last holds
    # up the end of the run while the other workers sit idle.
    items.sort(key=lambda item: item.get_closest_marker("slow") is None)
    from tests._helpers.oracle_files import missed

    if hidden := missed(items):
        raise pytest.UsageError(
            "CI's Anki parity runs would not load these tests, because their file does not say "
            f"'mark.oracle' (tests/_helpers/oracle_files.py): {', '.join(hidden)}"
        )
    if not config.getoption("--run-classla"):
        skip_classla = pytest.mark.skip(reason="--run-classla not specified")
        for item in items:
            if "classla" in item.keywords:
                item.add_marker(skip_classla)
    if not config.getoption("--run-stanza"):
        skip_stanza = pytest.mark.skip(reason="--run-stanza not specified")
        for item in items:
            if "stanza" in item.keywords:
                item.add_marker(skip_stanza)
    if not config.getoption("--run-peer-sync"):
        skip_peer_sync = pytest.mark.skip(reason="--run-peer-sync not specified")
        for item in items:
            if "peer_sync" in item.keywords:
                item.add_marker(skip_peer_sync)
    if not config.getoption("--run-oracle"):
        skip_oracle = pytest.mark.skip(reason="--run-oracle not specified")
        for item in items:
            if "oracle" in item.keywords:
                item.add_marker(skip_oracle)


@pytest.fixture
def llm_mode(request: pytest.FixtureRequest) -> str:
    return request.config.getoption("--llm-mode")  # type: ignore[return-value]


@pytest.fixture
def api_app_state():
    """Seed app.state with fresh in-memory SRSDatabase, ContentStore, and Language.

    Use in API tests that exercise routes reading from app.state. Yields the
    SRSDatabase for direct seeding inside the test, then tears down all four
    state attributes.
    """
    from app.languages import get_language
    from app.main import app
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    db = SRSDatabase(":memory:")
    store = ContentStore(":memory:")
    app.state.srs_db = db
    app.state.content_store = store
    app.state.language = get_language("sl")
    try:
        yield db
    finally:
        db.close()
        store.close()
        for attr in ("srs_db", "content_store", "language", "llm", "llm_client"):
            if hasattr(app.state, attr):
                delattr(app.state, attr)


@pytest.fixture
async def cassette_llm(request: pytest.FixtureRequest, llm_mode: str):
    """Yield a CassetteLLMClient configured for the current --llm-mode."""
    from app.llm.cassette import CassetteLLMClient

    cls_name = request.node.cls.__name__ if request.node.cls else "_noclass"
    test_name = request.node.name
    cassette_path = _CASSETTES_DIR / f"{cls_name}__{test_name}.json"

    if llm_mode == "mock":
        if not cassette_path.exists():
            pytest.skip(f"No cassette at {cassette_path} — run with --llm-mode=record first.")
        client = CassetteLLMClient(mode="mock", cassette_path=cassette_path)
        yield client
        return

    if llm_mode == "patch" and not cassette_path.exists():
        pytest.skip(f"No cassette at {cassette_path} — run with --llm-mode=record first.")

    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        pytest.skip("GROQ_API_KEY not set — cannot run in live/record/patch mode.")

    from app.config import settings
    from app.llm.client import LLMClient, reasoning_params_for_model

    # Record against the SAME model production uses (settings.llm_model, currently
    # gpt-oss-120b), with its reasoning params — otherwise cassettes are recorded
    # under a different model than the app actually runs. The bare LLMClient default
    # is the now-deprecated llama-3.3-70b-versatile.
    real_client = LLMClient(
        groq_api_key=api_key,
        groq_model=settings.llm_model,
        groq_extra_body_params=reasoning_params_for_model(settings.llm_model),
    )
    client = CassetteLLMClient(mode=llm_mode, cassette_path=cassette_path, real_client=real_client)
    yield client
    client.save()


# ── Sociable peer-sync fixtures ───────────────────────────────────────────────
#
# Shared by test_anki_sync_orchestrator.py (TestSociableSync) and
# test_api_anki.py (the peer-sync endpoint). Both drive the REAL peer_sync
# against a real on-disk collection with only the driver subprocess faked —
# `_run_driver` is the designated process boundary in mock_allowlist.txt.
# They live here rather than in one test module so the endpoint tests can reach
# them without importing across test files.

SOCIABLE_CLOZE_NOTETYPE_MID = 1704067201
SOCIABLE_AUTH_RESPONSE = {"hkey": "test-hkey", "endpoint": "http://localhost:8080/"}
SOCIABLE_NORMAL_SYNC = {"required": 1, "server_message": "OK"}


@pytest.fixture
def local_noon():
    """Pin a zone whose local clock reads 12:xx now.

    A test that grades on the real clock with a sub-day learning step expects an
    intraday due (queue 1, an instant). From ~03:15 local a step reaches the 04:00
    rollover, and Anki makes it day-level (queue 3, a day: Layers 107 and 109), so such
    a test failed in that band and passed everywhere else. ``backend-hostile-hour``
    samples 04:xx, after the band, so its band step re-runs every test that reads the
    rollover at 03:59:30 (tests/_helpers/rollover_band.py) (PR #570, found at 03:54 in
    Pacific/Marquesas). Noon is twelve hours from either rollover side.
    """
    from tests._helpers.localtz import local_timezone, timezone_with_local_hour

    with local_timezone(timezone_with_local_hour(12)):
        yield


@pytest.fixture
def sociable_tt_collection(monkeypatch):
    """Create a real on-disk Anki collection at settings.tt_collection_path.

    Deck is set to ``settings.anki_deck_name`` (``0. Slovene``) with the ``Cloze``
    notetype. Pins ``anki_model_name`` so model discovery doesn't need notes in
    the collection.
    """
    from app.config import settings
    from tests.anki_oracle.synthetic_collection import SyntheticCollection

    coll = SyntheticCollection(settings.tt_collection_path)
    coll.set_deck(settings.anki_deck_name, 1)
    coll.add_notetype(SOCIABLE_CLOZE_NOTETYPE_MID, "Cloze", ("Text", "Back Extra"), template_count=1)
    coll.save()

    monkeypatch.setattr(settings, "anki_model_name", "Cloze")
    return coll


@pytest.fixture
def fake_driver(monkeypatch):
    """Replace ``_run_driver`` with canned responses so auth/sync legs complete.

    Mirrors :func:`_run_driver`'s real signature exactly
    ``(command: dict, timeout: int = 120) -> dict``.

    Yields the op log (a list of commands received) for assertion use.
    """
    import app.plugins.anki_sync.sync_orchestrator as so

    op_log: list[dict] = []

    def _fake(command: dict, timeout: int = 120) -> dict:
        op_log.append(command)
        op = command.get("op", "")
        if op == "login":
            return SOCIABLE_AUTH_RESPONSE
        if op == "sync":
            return SOCIABLE_NORMAL_SYNC
        if op == "media_pending":
            return {"pending": 0}
        return {"error": f"unknown op: {op}"}

    monkeypatch.setattr(so, "_run_driver", _fake)
    return op_log


@pytest.fixture(autouse=True)
def _clear_pixabay_search_cache():
    """Isolate the 24h Pixabay search cache (tunatale-kbb.12) between tests.

    ``pixabay._search_cache`` is module-level and process-lived. Without this,
    one test's cached result set is visible to every later test that searches
    the same ``(query, per_page)`` — including tests that substitute a fake
    transport, which would then assert against another test's hits while making
    no request of their own. That is a silent wrong-reason pass, not a failure,
    so it is worth an autouse fixture rather than per-file discipline.
    """
    from app.cards.media import pixabay

    pixabay._search_cache.clear()
    yield
    pixabay._search_cache.clear()
