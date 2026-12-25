"""FastAPI application for TunaTale language learning."""

import asyncio
import gc
import logging
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import anyio
from fastapi import Depends, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from app import action_log, timing_log
from app.api.health import STATUS_OK, check_health
from app.api.models import HealthResponse, LanguagesResponse
from app.audio.renderer import build_lesson_renderer
from app.audio.tts_factory import get_tts_service
from app.auth.database import AuthDatabase
from app.auth.session import COOKIE_NAME, get_session_user
from app.common.connection_scope import RequestConnections, connection_scope
from app.config import clock_runtime_problems, prod_profile_problems, settings
from app.gc_watch import watch_garbage_collections
from app.generation.pipeline import LessonPipeline
from app.generation.planner import CurriculumPlanner
from app.generation.story import NoReviewVocabularyError, StoryGenerator
from app.languages import get_language, get_preload
from app.llm.activity import ActivityLog
from app.llm.cassette import CassetteLLMClient
from app.llm.client import LLMClient, LLMError, LLMQuotaExceededError, reasoning_params_for_model
from app.llm.usage_ledger import UsageLedger
from app.logging_sink import install_warning_file_handler, llm_failure_mirror
from app.models.lesson import SectionType
from app.srs.database import SRSDatabase
from app.srs.lemmatizer import analyze_sentence_cached, get_lemmatizer, model_version_for
from app.srs.transcript import extract_transcript
from app.storage.db_backup import rotate_db_backups
from app.storage.store import ContentStore
from app.storage.user_dbs import UserDatabases, owner_user_id, user_data_root

logging.basicConfig(level=logging.INFO)
logging.getLogger("app.audio.renderer").setLevel(logging.DEBUG)
# httpx logs every request URL at INFO, and some vendors (Pixabay) take their API
# key in the query string: at INFO the key lands in run/api.log (tunatale-vagg).
logging.getLogger("httpx").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


async def _warm_lemmatizer(srs_dbs: dict[str, SRSDatabase], content_stores: dict[str, ContentStore]) -> None:
    """Fill the persistent sentence-analysis cache from stored lessons.

    Iterates every stored lesson's natural-speed L2 sentences through
    ``analyze_sentence_cached``:
    - **First run ever:** loads classla once, fills the persistent cache.
    - **Every subsequent restart:** all cache hits → the model is never loaded at
      startup → admin list and everything else are instant.

    Warms **each configured language** with its own lemmatizer (multi-language mode
    runs both in one process), so the Slovene classla cache and the Norwegian stanza
    cache both fill. Runs as a background ``asyncio.create_task`` so uvicorn binds the
    port immediately. Swallows per-language errors so a missing model for one language
    degrades to on-demand loading without aborting the others.
    """
    for code, srs_db in srs_dbs.items():
        try:
            lemmatizer = get_lemmatizer(code)
            model_version = model_version_for(lemmatizer)
            if not model_version:
                continue  # cheap lemmatizer; nothing to warm
            lessons = content_stores[code].list_lessons()
            with connection_scope():
                await anyio.to_thread.run_sync(_warm_from_lessons, lessons, srs_db, lemmatizer, model_version)
        except Exception:
            logger.warning("Lemmatizer warm-up failed for %s — continuing with on-demand loading", code)


def _warm_from_lessons(
    lessons: list[tuple[str, str, int, object]],
    srs_db: SRSDatabase,
    lemmatizer: object,
    model_version: str,
) -> None:
    """Synchronous helper: run every stored L2 sentence through the analysis cache."""
    for _lesson_id, _curriculum_id, _day, lesson in lessons:
        natural_speed = next(
            (s for s in lesson.sections if s.section_type == SectionType.NATURAL_SPEED),
            None,
        )
        if natural_speed is None:
            continue
        for phrase in natural_speed.phrases:
            if phrase.language_code != lesson.language_code:
                continue
            analyze_sentence_cached(srs_db, lemmatizer, phrase.text, lesson.language_code, model_version)


async def _warm_reader(
    srs_dbs: dict[str, SRSDatabase], content_stores: dict[str, ContentStore], stop: threading.Event
) -> None:
    """Load each language's dictionary and read its stored lessons, so no lesson open pays for either.

    Runs in the background after the lemmatizer warm-up, for languages with a ``preload_fn``
    (tunatale-ote1). A failure is logged as an error and the app goes on: the next real lookup
    raises for itself.
    """
    for code, srs_db in srs_dbs.items():
        preload = get_preload(code)
        if preload is None:
            continue
        try:
            with connection_scope():
                await anyio.to_thread.run_sync(_read_every_lesson, code, preload, srs_db, content_stores[code], stop)
        except Exception:
            logger.exception("Reader warm-up failed for %s", code)


def _read_every_lesson(
    code: str, preload: Callable[[], None], srs_db: SRSDatabase, store: ContentStore, stop: threading.Event
) -> None:
    """Build each stored lesson's transcript once, newest first, and throw it away.

    The transcript's own function, called as a request calls it, so the word caches it fills are
    the ones a request reads. Newest first: those are the lessons opened next. *stop* ends it
    between lessons, so a shutdown does not wait for the rest. A lesson that cannot be read is
    logged by name and the others are still read.

    What the dictionary and the lessons leave in memory stays until shutdown, so it is frozen:
    garbage collections pass over it. A collection that walks it reads it back from swap on the
    production box, with every request waiting (18 s during a review, tunatale-xnv9.8). No
    ``gc.collect()`` first, as is often advised: that is the same walk.
    """
    if stop.is_set():
        return
    started = time.perf_counter()
    preload()
    gc.freeze()
    loaded = time.perf_counter()
    read = 0
    for lesson_id in store.lesson_ids_newest_first():
        if stop.is_set():
            break
        try:
            lesson = store.get_lesson(lesson_id)
            if lesson is None:
                continue  # deleted since the list was read
            extract_transcript(lesson, srs_db, get_lemmatizer(lesson.language_code))
        except Exception:
            logger.exception("Reader warm-up could not read lesson %s (%s)", lesson_id, code)
            continue
        read += 1
    gc.freeze()
    logger.info(
        "Reader warm-up for %s: dictionary %.1f s, %d lessons %.1f s",
        code,
        loaded - started,
        read,
        time.perf_counter() - loaded,
    )


def _language_db_map() -> dict[str, str]:
    """Map of language code → SQLite URL to open at startup.

    Multi-language when ``settings.database_urls`` is set (one connection per
    entry, resolved per request from the X-TT-Language header); otherwise the
    single ``database_url`` bound to ``target_language`` (single-language).
    """
    if settings.database_urls:
        return dict(settings.database_urls)
    return {settings.target_language: settings.database_url}


def _user_data_root(db_map: dict[str, str]) -> Path:
    """Where non-owner accounts' decks live — beside the first configured DB by default."""
    return user_data_root(next(iter(db_map.values())), settings.user_data_dir)


def _assert_prod_profile() -> None:
    """Refuse to boot a misconfigured production process.

    Armed only by ``TT_ENV=prod``; a dev or Tailscale boot never reaches the
    checks. It RAISES rather than warns because the failures it catches all
    produce a server that looks healthy — a ``mock`` LLM serves recorded
    replies, an unauthenticated API answers every request cheerfully — so a log
    line at startup is a log line nobody reads until the damage is done.
    """
    if settings.tt_env != "prod":
        return
    # The runtime clock check runs HERE and not in check_prod_env.py: it reads
    # the live process's zone resolution, which only the box can answer.
    problems = prod_profile_problems(settings) + clock_runtime_problems(settings)
    if problems:
        raise RuntimeError("Refusing to start with TT_ENV=prod:\n  - " + "\n  - ".join(problems))


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.languages import discover

    _assert_prod_profile()
    discover()

    # Durable WARNING sink, installed here rather than at import so the path
    # comes from Settings and a test can point it somewhere else. Fails open.
    install_warning_file_handler(settings.warning_log)

    activity_log = ActivityLog()
    real_client = LLMClient(
        groq_api_key=settings.groq_api_key,
        groq_model=settings.llm_model,
        groq_extra_body_params=reasoning_params_for_model(settings.llm_model),
        usage_ledger=UsageLedger(settings.llm_usage_ledger_path),
        # Wrapped, not raw: LLMClient warns on some failure paths and not
        # others (a hard failure with allow_fallback=False raises silently), and
        # every outcome passes through this callback. See llm_failure_mirror.
        on_call=llm_failure_mirror(activity_log.record_llm_call),
        allow_fallback=settings.llm_allow_fallback,
        tokens_per_day_limit=settings.groq_tokens_per_day_limit,
        requests_per_day_limit=settings.groq_requests_per_day_limit,
    )
    _BACKEND_DIR = Path(__file__).parent.parent
    cassette_path = _BACKEND_DIR / "tests/cassettes/e2e.json"

    # Wrap with cassettes unless explicitly in live mode
    if settings.llm_mode != "live":
        llm = CassetteLLMClient(
            mode=settings.llm_mode,
            cassette_path=cassette_path,
            real_client=real_client,
            miss_log=settings.llm_cassette_miss_log,
        )
    else:
        llm = real_client

    # One connection set per configured language. The per-request middleware picks
    # the active one; the parity-sensitive queue/badge queries stay unmodified —
    # isolation is which connection serves the request, not a WHERE clause.
    db_map = _language_db_map()
    default_code = settings.target_language if settings.target_language in db_map else next(iter(db_map))

    # Snapshot each DB before opening it (rolling daily backups, kept N days).
    # rotate_db_backups is fully self-guarding — it never raises, so a backup
    # problem can't block startup. See app/storage/db_backup.py for the why.
    rotate_db_backups(
        [url.removeprefix("sqlite:///") for url in db_map.values()],
        settings.db_backup_dir,
        keep_days=settings.db_backup_keep_days,
    )

    srs_dbs: dict[str, SRSDatabase] = {}
    content_stores: dict[str, ContentStore] = {}
    languages = {}
    for code, url in db_map.items():
        path = url.removeprefix("sqlite:///")
        srs_dbs[code] = SRSDatabase(path, pre_migration_backup_dir=settings.migration_backup_dir)
        content_stores[code] = ContentStore(path)
        languages[code] = get_language(code)

    # Identity store. Opened here rather than lazily per request because a
    # missing app.state.auth_db makes require_user fail CLOSED — every request
    # 401s, including a correct login — and a lazy open would turn that into a
    # first-request surprise instead of a startup one. Not per-language: see
    # settings.auth_database_url.
    app.state.auth_db = AuthDatabase(settings.auth_database_url)
    # Every OTHER account's decks (tunatale-3k8). Opened lazily per request,
    # never at startup, and backed up on first open rather than here.
    app.state.user_dbs = UserDatabases(
        _user_data_root(db_map),
        list(db_map),
        backup_dir=settings.db_backup_dir,
        backup_keep_days=settings.db_backup_keep_days,
        migration_backup_dir=settings.migration_backup_dir,
    )

    app.state.srs_dbs = srs_dbs
    app.state.content_stores = content_stores
    app.state.languages = languages
    # Singular defaults (the active language): the middleware's single-language
    # fallback, the lemmatizer warm-up, and any non-request-scoped consumer.
    app.state.srs_db = srs_dbs[default_code]
    app.state.content_store = content_stores[default_code]
    app.state.language = languages[default_code]

    app.state.activity_log = activity_log
    app.state.llm = llm
    app.state.curriculum_planner = CurriculumPlanner(llm)
    app.state.story_generator = StoryGenerator(llm)
    tts = get_tts_service(cache_dir=settings.tts_cache_dir)
    # NOT WIRED, deliberately (tunatale-k318.4). The audio slicer cut breakdown
    # chunks out of one whole-word render; the lexicon <phoneme> path replaced it
    # for every chunk that wants IPA, and the one chunk still left over was
    # judged BY EAR to sound better from plain synthesis than from a slice --
    # the slice had audible speed artifacts (tunatale-k318.2).
    #
    # ``app.audio.slicer`` and ``app/plugins/languages/no/alignment.py`` remain
    # in the tree, tested, and are reachable by re-adding ``build_slicers`` here
    # and passing the result to the renderer. Keep them: combining the lexicon
    # with the slicer is a live future idea, just not one that has been designed.
    # ``test_main_lifespan`` asserts this stays unwired so it cannot creep back.
    # Empty for a language with no pronunciation lexicon; a language that HAS
    # one but whose database was never built degrades inside the planner (one
    # warning, then plain synthesis), because the database is a build artifact
    # and a fresh clone must still render.
    app.state.renderer = build_lesson_renderer(tts, db_map, settings)
    app.state.tts = tts
    # Empty for a language with no pronunciation lexicon.
    if app.state.renderer._phoneme_planners:
        logger.info("Lexicon pronunciation enabled for: %s", ", ".join(sorted(app.state.renderer._phoneme_planners)))
    # A setting since Deploy P0.1, so a container can put audio on its data
    # volume. The default reproduces the former `_BACKEND_DIR / "output/audio"`.
    app.state.audio_dir = settings.audio_dir

    pipeline = LessonPipeline(
        story_generator=app.state.story_generator,
        renderer=app.state.renderer,
        audio_dir=app.state.audio_dir,
        content_stores=content_stores,
        languages=languages,
        srs_dbs=srs_dbs,
        activity_log=activity_log,
        llm_client=real_client,
        user_dbs=app.state.user_dbs,
    )
    app.state.pipeline = pipeline
    if settings.pipeline_autostart:
        pipeline.start()

    # Warm the lemmatizer in the background so the first /listen or /transcript request
    # doesn't pay the model-load cost. Critically, this must NOT be awaited before the
    # yield: awaiting the classla pipeline load (~15s) here blocks uvicorn's startup
    # event, so the port never binds and every frontend /api/* request is refused until
    # "Done loading processors!". As a background task, the port binds immediately and
    # classla still warms eagerly. A no-op for the default lowercase lemmatizer.
    stop_warming = threading.Event()

    async def warm() -> None:
        await _warm_lemmatizer(srs_dbs, content_stores)
        await _warm_reader(srs_dbs, content_stores, stop_warming)

    warmup_task = asyncio.create_task(warm())

    logger.info("TunaTale backend starting up")
    with watch_garbage_collections():
        yield

    # Let the warm-up settle on shutdown. Both halves swallow their own exceptions, so
    # this never raises; the lesson reading stops at the next lesson.
    stop_warming.set()
    await warmup_task
    gc.unfreeze()
    await pipeline.shutdown()
    for db in srs_dbs.values():
        db.close()
    for store in content_stores.values():
        store.close()
    app.state.auth_db.close()
    logger.info("TunaTale backend shutting down")


app = FastAPI(title="TunaTale", version="0.1.0", lifespan=lifespan)


@app.exception_handler(LLMQuotaExceededError)
async def llm_quota_exceeded_handler(request: Request, exc: LLMQuotaExceededError) -> JSONResponse:
    # 429, not the neighbouring 502: nothing upstream failed — TT declined
    # to call because the day budget is exhausted. A 502 would read as "the
    # provider failed" and trigger retries that cannot succeed.
    return JSONResponse(status_code=429, content={"detail": str(exc)})


@app.exception_handler(LLMError)
async def llm_error_handler(request: Request, exc: LLMError) -> JSONResponse:
    # complete() raises a bare 429/HTTP error rather than degrading to a fallback
    # provider; 502 gives the client the retry detail, never a raw 500 traceback.
    return JSONResponse(status_code=502, content={"detail": str(exc)})


@app.exception_handler(NoReviewVocabularyError)
async def no_review_vocabulary_error_handler(request: Request, exc: NoReviewVocabularyError) -> JSONResponse:
    # 409, not 502: nothing upstream failed and nothing is malformed —
    # a REVIEW story or prompt was asked for with nothing due to review. The two
    # auto-create paths in review_sessions.py catch it first to reword it.
    return JSONResponse(status_code=409, content={"detail": str(exc)})


def cors_kwargs() -> dict:
    """CORS configuration, read from settings rather than hardcoded.

    Replaces ``allow_origins=["*"] + allow_credentials=True`` on an app with no
    authentication — under which any page the browser loaded could read and
    write TunaTale data over localhost or the tailnet.

    Methods and headers are enumerated too, not just origins. The headers
    are load-bearing and a lockdown that drops them is a broken deploy, not a
    safe one: ``X-TT-Language`` is how the frontend selects its language,
    ``Range`` is how the audio player seeks, and ``Idempotency-Key`` is what
    keeps one paste from becoming two review sessions. ``X-TT-Tap`` rides on any
    request a tap caused (``app/timing_log.py``). None is CORS-safelisted, so all
    of them must be named — and the idempotency one fails QUIETLY if it is
    dropped, with deduplication simply off.
    """
    kwargs: dict = {
        "allow_origins": list(settings.cors_origins),
        "allow_credentials": True,
        "allow_methods": ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        "allow_headers": ["Content-Type", "X-TT-Language", "Range", "Idempotency-Key", "X-TT-Tap"],
        "expose_headers": ["Content-Range", "Accept-Ranges", "Content-Length"],
    }
    # Only when set: Starlette compiles whatever it receives, and re.compile("")
    # matches EVERY origin — passing the empty default through would silently
    # restore the wildcard this function exists to remove.
    if settings.cors_allow_origin_regex:
        kwargs["allow_origin_regex"] = settings.cors_allow_origin_regex
    return kwargs


# Added first, so it is the innermost: the scope ends as the route's response starts, before
# anything outside it compresses or sends the body (tunatale-xnv9.15).
app.add_middleware(RequestConnections)

app.add_middleware(CORSMiddleware, **cors_kwargs())

# For the laptop instance: nothing in front of it compresses, and a long lesson opens on
# 772 KB of JSON (66 KB compressed). Starlette leaves audio, pictures and byte ranges as
# they are. On the box Caddy asks for plain answers and compresses them itself.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)


def _session_user(request):
    """The request's logged-in user, or None. Same lookup as ``require_user``."""
    token = request.cookies.get(COOKIE_NAME)
    if token is None:
        return None
    return get_session_user(getattr(request.app.state, "auth_db", None), token)


def _unknown_language(code: str) -> JSONResponse:
    # No configured list in the body: this runs before auth, and
    # /api/languages (auth-gated) is where a client learns the set.
    return JSONResponse(
        status_code=400,
        content={"detail": f"Unknown language {code!r}: not configured on this server"},
    )


def _language_free(path: str) -> bool:
    """Routes a non-owner may reach whatever language they do or do not have.

    ``/api/languages`` is how a client learns its set. ``/api/auth/*`` and
    ``/api/health`` read no language data at all, and refusing them traps an
    account with no deck yet — which is every freshly invited one
    (tunatale-1mh): ``me`` answers 400, the SPA reads that as "not signed in",
    signing in again lands in the same place, and ``logout`` is refused too.
    """
    return path in ("/api/languages", "/api/health") or path.startswith("/api/auth/")


@app.middleware("http")
async def _resolve_language_state(request, call_next):
    """Bind the request's connection set onto ``request.state``, by user AND language.

    The active language is the ``X-TT-Language`` header, defaulting to
    ``settings.target_language``. When the app has per-language maps
    (``srs_dbs``), the request is served from the matching connection; otherwise
    — single-language tests that only set the singular ``app.state.srs_db`` — it
    falls back to those. Routes read ``request.state.{srs_db,content_store,language}``
    so isolation is which connection serves the request, not a per-query filter.

    WHOSE connection is the session's (tunatale-3k8). With auth off, or for the
    owner, it is the flat per-language DBs above. Any other account is served
    from its own files (``app.storage.user_dbs``), may select only the languages
    it has a deck for, and defaults to the first of them. An anonymous request
    under auth binds nothing at all: every data route 401s in ``require_user``,
    and binding the owner's DBs to it would make a forgotten dependency a leak.

    An unconfigured code is refused with a 400 rather than served as the default:
    that fallback silently read and wrote the default language's DB (e.g. a
    client selecting a language whose DB this deployment does not have yet).
    ``/api/languages`` alone is exempt and answers with the default, because it
    is how a client holding a stale stored code learns the configured set and
    heals itself — refusing it too would strand that client.
    """
    requested = request.headers.get("x-tt-language")
    state = request.app.state
    user = _session_user(request) if settings.auth_enabled else None
    request.state.user_id = None if user is None else user.id
    request.state.srs_db = request.state.content_store = request.state.language = None
    if settings.auth_enabled and user is None:
        request.state.is_owner = False
        request.state.language_code = requested or settings.target_language
        return await call_next(request)
    if user is not None and user.id != owner_user_id(getattr(state, "auth_db", None), settings.owner_email):
        return await _serve_from_user_files(request, call_next, user.id, requested)

    request.state.is_owner = True
    code = requested or settings.target_language
    srs_dbs = getattr(state, "srs_dbs", None)
    if srs_dbs is not None:
        if code not in srs_dbs:
            if request.url.path != "/api/languages":
                return _unknown_language(code)
            code = settings.target_language
        request.state.srs_db = srs_dbs[code]
        request.state.content_store = state.content_stores[code]
        request.state.language = state.languages[code]
    else:
        request.state.srs_db = getattr(state, "srs_db", None)
        request.state.content_store = getattr(state, "content_store", None)
        request.state.language = getattr(state, "language", None)
    request.state.language_code = code
    return await call_next(request)


async def _serve_from_user_files(request, call_next, user_id: int, requested: str | None):
    """The non-owner half of ``_resolve_language_state``."""
    request.state.is_owner = False
    user_dbs = getattr(request.app.state, "user_dbs", None)
    codes = [] if user_dbs is None else user_dbs.languages_for(user_id)
    request.state.user_languages = codes
    code = requested or (codes[0] if codes else "")
    if code not in codes:
        if not _language_free(request.url.path):
            if not codes:
                return JSONResponse(status_code=400, content={"detail": "No language is set up for this account yet"})
            return _unknown_language(code)
        code = codes[0] if codes else ""
    if code:
        request.state.srs_db, request.state.content_store = user_dbs.get(user_id, code)
        request.state.language = get_language(code)
    request.state.language_code = code
    return await call_next(request)


@app.middleware("http")
async def _refuse_while_parked(request, call_next):
    """Refuse the whole API while this instance is parked (tunatale-qyw0).

    Declared after the language middleware so it wraps it: a parked request is
    answered before anything opens a database. ``/api/health`` is exempt by
    EXACT path, because the container healthcheck and uptime monitoring poll
    it and a parked box is still a healthy one. Read per request so switch.sh
    can park and unpark with an .env edit and a restart, and tests can
    monkeypatch it.
    """
    target = settings.parked_at
    path = request.url.path
    if target and path.startswith("/api/") and path != "/api/health":
        return JSONResponse(
            status_code=503,
            content={"detail": f"TunaTale is running elsewhere right now: {target}", "parked_at": target},
        )
    return await call_next(request)


@app.middleware("http")
async def _count_write_actions(request, call_next):
    """Append one dated line per successful write request (tunatale-5i1p.1).

    The instrument for "which actions get used". It records the route TEMPLATE
    (``/api/srs/items/{item_id}``), never the concrete path or a request body.
    A failed append never fails the request: the write it reports already happened.
    """
    response = await call_next(request)
    route = getattr(request.scope.get("route"), "path", request.url.path)
    if action_log.is_counted(request.method, route, response.status_code):
        try:
            action_log.record(
                settings.action_log,
                when=datetime.now().astimezone(),
                method=request.method,
                route=route,
                language=getattr(request.state, "language_code", None),
                user_id=getattr(request.state, "user_id", None),
            )
        except OSError:
            logger.warning("ACTION_LOG_WRITE_FAILED path=%s", settings.action_log, exc_info=True)
    return response


@app.middleware("http")
async def _time_requests(request, call_next):
    """Append one line per API request: route template, status, duration (tunatale-xnv9.7).

    Declared last, so it is the outermost and its time includes every other
    middleware's. A failed append never fails the request.
    """
    if not timing_log.is_timed(request.url.path):
        return await call_next(request)
    started, status = time.perf_counter(), 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        line = timing_log.request_line(
            when=datetime.now().astimezone(),
            tap=request.headers.get(timing_log.TAP_HEADER),
            method=request.method,
            route=getattr(request.scope.get("route"), "path", None),
            status=status,
            ms=round((time.perf_counter() - started) * 1000),
            language=getattr(request.state, "language_code", None),
            user_id=getattr(request.state, "user_id", None),
        )
        try:
            timing_log.append(settings.timing_log, [line])
        except OSError:
            logger.warning("TIMING_LOG_WRITE_FAILED path=%s", settings.timing_log, exc_info=True)


from app.api import admin, anki, audio, curriculum, generation, reference, srs, ui_catalog  # noqa: E402
from app.api import auth as auth_api  # noqa: E402
from app.api import cefr_level as cefr_level_api  # noqa: E402
from app.api import client_log as client_log_api  # noqa: E402
from app.api import llm as llm_api  # noqa: E402
from app.api import media_trace as media_trace_api  # noqa: E402
from app.api import review_sessions as review_sessions_api  # noqa: E402
from app.api import srs_audio as srs_audio_api  # noqa: E402
from app.api import srs_grade as srs_grade_api  # noqa: E402
from app.api import srs_images as srs_images_api  # noqa: E402
from app.api import tap_log as tap_log_api  # noqa: E402
from app.auth.dependencies import require_owner, require_user  # noqa: E402


def _anki_sync_importable() -> bool:
    """Check whether the optional anki_sync plugin is importable.

    ``find_spec`` can raise (not just return None) when a parent package is
    broken or partially installed; treat any failure as "not available"
    rather than letting it crash app startup.
    """
    import importlib.util

    try:
        return importlib.util.find_spec("app.plugins.anki_sync") is not None
    except ImportError, ValueError, ModuleNotFoundError:
        return False


# Who may do what beyond "logged in" (tunatale-3k8): OWNER = process-global
# state that is the owner's by construction (Anki sync, admin). Order matters —
# require_user first, so an anonymous caller is told 401 rather than 403.
# Lesson surfaces are every account's (tunatale-98zf.3): the request resolves
# the caller's own stores and LessonPipeline jobs carry the account, so a
# learner's lesson lands in the learner's files. They share one Groq budget.
OWNER = [Depends(require_user), Depends(require_owner)]
USER = [Depends(require_user)]
app.include_router(curriculum.router, dependencies=USER)
app.include_router(generation.router, dependencies=USER)
app.include_router(srs.router, dependencies=[Depends(require_user)])
app.include_router(srs_grade_api.router, dependencies=[Depends(require_user)])
app.include_router(srs_images_api.router, dependencies=[Depends(require_user)])
app.include_router(srs_audio_api.router, dependencies=[Depends(require_user)])
app.include_router(audio.router, dependencies=USER)
app.include_router(reference.router, dependencies=USER)
app.include_router(ui_catalog.router, dependencies=USER)
app.include_router(cefr_level_api.router, dependencies=USER)
app.include_router(review_sessions_api.router, dependencies=USER)
if settings.sync_enabled and _anki_sync_importable():
    app.include_router(anki.router, dependencies=OWNER)
app.include_router(admin.router, dependencies=OWNER)
# Authenticated like every other write path: it appends browser-supplied text to
# a file on disk. It is ALSO off by default (settings.client_log_enabled) — auth
# says who may write, the flag says whether the channel exists at all, and a
# debug channel wants both.
app.include_router(client_log_api.router, dependencies=[Depends(require_user)])
# The phone's media-button log, sent from Settings (app/api/media_trace.py).
app.include_router(media_trace_api.router, dependencies=[Depends(require_user)])
app.include_router(tap_log_api.router, dependencies=[Depends(require_user)])
app.include_router(llm_api.router, dependencies=USER)
app.include_router(auth_api.router)  # NO router-level dependency — login/logout are unauthenticated


def _state_dependencies(plural: str, singular: str) -> list:
    """Every configured instance, preferring the plural map, else the singular.

    Mirrors the fallback the ``languages`` handler uses: multi-language
    deployments set ``app.state.<plural>`` in the lifespan, while tests that
    seed state directly set only ``app.state.<singular>``. Values only — the
    keys are language codes and must not reach the response.
    """
    many = getattr(app.state, plural, None)
    if many:
        return list(many.values())
    one = getattr(app.state, singular, None)
    return [] if one is None else [one]


@app.get("/api/health", response_model=HealthResponse)
async def health(response: Response):
    """Verify the real dependencies, so a green light means the app can serve.

    Returns 503 when anything fails rather than 200-with-an-unhealthy-body: the
    container healthcheck, the uptime monitor and the cutover checklist all read
    the status code natively, and a consumer that forgot to parse the body would
    otherwise fail *open* — the exact class of bug this replaced.
    """
    status, checks = await check_health(
        srs_dbs=_state_dependencies("srs_dbs", "srs_db"),
        content_stores=_state_dependencies("content_stores", "content_store"),
        audio_dir=settings.audio_dir,
        media_dir=settings.media_dir,
    )
    if status != STATUS_OK:
        response.status_code = 503
    return {"status": status, "checks": checks}


@app.get("/api/languages", response_model=LanguagesResponse, dependencies=[Depends(require_user)])
async def languages(request: Request):
    """Configured languages (for the frontend selector) + the request's active one.

    Lists every language with an open connection; single-language deployments
    return one entry. ``active`` is the language the X-TT-Language header resolved
    to for this request.
    """
    if not request.state.is_owner:
        # Only the languages this account has a deck for, and never sync: the
        # one sync there is belongs to the owner (require_owner).
        codes = getattr(request.state, "user_languages", [])
        return {
            "languages": [{"code": code, "name": get_language(code).name} for code in codes],
            "active": request.state.language_code,
            "sync_available": False,
        }
    langs = getattr(request.app.state, "languages", None)
    if langs is None:
        # Single-language test fallback: the singular app.state.language.
        lang = getattr(request.app.state, "language", None)
        items = [{"code": lang.code, "name": lang.name}] if lang is not None else []
    else:
        items = [{"code": code, "name": lang.name} for code, lang in langs.items()]
    active = request.state.language_code
    # A parked language leaves the picker (tunatale-aam8.1); one that is the
    # request's own stays only if parking would otherwise list nothing.
    listed = [item for item in items if item["code"] not in settings.parked_languages]
    if not listed:
        listed = [item for item in items if item["code"] == active]
    codes = [item["code"] for item in listed]
    if codes and active not in codes:
        # The store keeps a stored code only if listed, else takes `active`.
        active = settings.target_language if settings.target_language in codes else codes[0]
    return {
        "languages": listed,
        "active": active,
        "sync_available": bool(settings.sync_enabled and _anki_sync_importable()),
    }
