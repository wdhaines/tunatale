"""Application configuration via Pydantic Settings."""

import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# The installed backend package root (``backend/``), used to anchor mutable-path
# defaults that must NOT follow the process CWD. Deploy P0.1: a container, a
# systemd unit, or a restore drill starts somewhere other than ``backend/``, and
# a CWD-relative default silently splits the writer from the reader.
_BACKEND_DIR = Path(__file__).resolve().parent.parent


def tt_home() -> Path:
    """TunaTale's data home: logs, ledgers, caches, backups, its Anki collection.

    ``TT_HOME`` from the process environment, else ``~/.tunatale``. It exists so
    the laptop's live instance can keep its data apart from the dev server's
    (tunatale-qyw0). Relocating ``HOME`` instead would also relocate the macOS
    Keychain lookup for the AnkiWeb password, which then fails as "not found"
    (measured 2026-09-21: exit 44 vs 0). Read from the environment, not from
    ``.env``, because it must be fixed before anything imports a path from here.
    """
    return Path(os.environ.get("TT_HOME") or "~/.tunatale").expanduser()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    groq_api_key: str = ""
    # Per-language DB (one-DB-per-language isolation). Default is the Slovene DB;
    # switch languages by flipping target_language AND database_url together
    # (e.g. sqlite:///./tunatale_no.db for Norwegian).
    database_url: str = "sqlite:///./tunatale_sl.db"
    # Phase 5 — simultaneous multi-language. When non-empty, the app opens one
    # connection per entry (``{"sl": "sqlite:///./tunatale_sl.db", "no": "…_no.db"}``)
    # and resolves the active one per request from the X-TT-Language header. Empty
    # (the default) = single-language: one connection from ``database_url`` bound to
    # ``target_language``. ``target_language`` is the default when no header is sent.
    database_urls: dict[str, str] = {}
    #: Languages set aside (tunatale-aam8.1, owner 2026-12-09): hidden from the
    #: language picker (GET /api/languages) while their database, deck and data
    #: stay as they are, so unparking is removing the code here. JSON list in the
    #: env, e.g. PARKED_LANGUAGES='["sl","tl"]'.
    parked_languages: list[str] = []
    llm_mode: str = "mock"  # mock | live | record | patch
    # gpt-oss-120b replaces llama-3.3-70b-versatile (deprecated by Groq 2026-06-30).
    # It is a reasoning model — main.py pins reasoning_effort=low via
    # reasoning_params_for_model() so it emits content instead of burning the whole
    # budget on reasoning. Free-tier TPM is 8000; WIDER story gen fits, DEEPER (bigger
    # prompt) can approach the ceiling.
    llm_model: str = "openai/gpt-oss-120b"
    # Groq free-tier daily caps for gpt-oss-120b — the binding limits, but TPD
    # appears in no response header, so TT tallies its own spend (UsageLedger) and
    # the rate-limit UI compares against these numbers. Both are ORGANIZATION-level
    # and PER-MODEL: a second API key buys no extra budget, and changing llm_model
    # changes every number. RPD matters because a burst of tiny completions can
    # hit the request ceiling while the token budget still reads healthy: Groq cut it
    # from 1,000 (measured 2026-08-13) to 100 (measured 2026-12-20). The client takes
    # the real number from the response headers; this one covers the time before a call.
    groq_tokens_per_day_limit: int = 200_000
    groq_requests_per_day_limit: int = 100
    # Ollama/secondary fallback when Groq fails; default off — failures fail loudly.
    llm_allow_fallback: bool = False
    llm_usage_ledger_path: Path = Field(default_factory=lambda: tt_home() / "llm_usage.log")

    target_language: str = "sl"

    anki_collection_path: Path = Path("~/Library/Application Support/Anki2/Will/collection.anki2").expanduser()
    anki_media_path: Path = Path("~/Library/Application Support/Anki2/Will/collection.media").expanduser()
    # The single-language fallback deck, by NAME (a CLI/.env override). A
    # registry language syncs by ``anki_deck_id`` instead: ``_tt_settings`` sets
    # the id and clears this name, and ``sync.main`` looks the name up in the
    # collection, so renaming a deck in Anki needs no change here.
    anki_deck_name: str | None = "3. Slovene"
    anki_deck_id: int | None = None
    anki_backup_dir: Path = Field(default_factory=lambda: tt_home() / "anki-backups")
    # Retention cap for the safe_open backup directory. safe_open writes a full
    # ~16 MB collection snapshot on every call; without a cap the directory grows
    # without bound. Keep the N most recent snapshots (~16 MB each); <= 0 disables.
    anki_backup_keep: int = 30
    # Rolling daily backups of the per-language content/SRS DBs (tunatale_sl.db,
    # tunatale_no.db). These hold curricula/lessons + FSRS state that is NOT in
    # Anki, are git-ignored, and had no backup layer until an E2E casing bug
    # wiped the Slovene curricula (2026-06-30, 2026-07-13). Snapshotted once per
    # day at startup into a dir OUTSIDE the repo (an in-repo rm/glob can't reach
    # it); the N most recent daily snapshots are kept. <= 0 disables.
    db_backup_dir: Path = Field(default_factory=lambda: tt_home() / "db-backups")
    db_backup_keep_days: int = 5
    # Pre-migration snapshots, one per schema version ever left behind. A
    # SEPARATE directory from db_backup_dir on purpose: those rotate after
    # db_backup_keep_days, and the snapshot that makes a schema rollback
    # possible has to outlive that window — you learn you need it long after
    # the deploy. Never pruned; see app/storage/db_backup.py.
    migration_backup_dir: Path = Field(default_factory=lambda: tt_home() / "pre-migration-backups")
    # TT's canonical media dir, served at /api/srs/media/{filename} and written
    # by the import side (media/importer.py, anki_sync/import_seed.py) and the
    # add-time vocab path. ONE setting on purpose: this used to be a CWD-relative
    # ``./media`` on the import side while four separate module constants walked
    # __file__ upward on the serve side. They coincided only under the dev CWD.
    # Demonstrated 2026-08-12: with MEDIA_DIR pointed at a restored tree, the
    # media route still served the original bytes from backend/media.
    #
    # Pydantic env overrides do NOT expanduser — ``MEDIA_DIR=~/foo`` is a literal
    # "~". Use absolute paths in env (the container does).
    media_dir: Path = _BACKEND_DIR / "media"
    # Rendered lesson audio. Was not a setting at all before Deploy P0.1 —
    # main.py::lifespan hardcoded ``_BACKEND_DIR / "output/audio"``, which this
    # default reproduces exactly, so a dev with no env change sees no difference.
    audio_dir: Path = _BACKEND_DIR / "output/audio"
    anki_fallback_log: Path = Field(default_factory=lambda: tt_home() / "logs/anki-fallback.log")
    # Durable per-sync soak log: every non-dry sync (CLI or API) appends a
    # SYNC_SOAK heartbeat + one RECOMPUTE_DIVERGENCE line per divergence.
    sync_log: Path = Field(default_factory=lambda: tt_home() / "logs/sync.log")
    # Durable WARNING sink. Everything else on the generation path is volatile:
    # the dev server logs to a tty with no redirect, and /api/llm/activity is a
    # 300-event in-memory ring a --reload empties. bd tunatale-y0bk.6.
    # ⚠️ UTC, unlike sync.log above, which is local — see app/logging_sink.py.
    warning_log: Path = Field(default_factory=lambda: tt_home() / "logs/warnings.log")
    # Where a mock-mode cassette miss is appended, one line each, before it
    # raises. None = off. Only the e2e webServer env sets it, and Playwright's
    # global teardown fails the run on any line: a fail-soft caller (the gloss
    # pass) otherwise swallows the raise and the run stays green (tunatale-1l26.7).
    llm_cassette_miss_log: Path | None = None

    # The browser's equivalent of sync.log. OFF by default and pinned so by a
    # test: this is a write endpoint that appends browser-supplied text to a
    # file, so it is opt-in for a debugging session, never ambient. Exists
    # because a bug that only reproduces on a real phone currently leaves no
    # evidence anywhere — Playwright's tap() cannot reproduce a fingertip losing
    # a hit-test, and a device console dies with the tab.
    client_log: Path = Field(default_factory=lambda: tt_home() / "logs/client.log")
    client_log_enabled: bool = False
    # The phone's media-button log, sent from Settings in one tap (owner,
    # 2026-12-20). Always on, unlike client_log: it writes only on that tap.
    media_trace_log: Path = Field(default_factory=lambda: tt_home() / "logs/media-trace.log")
    # Dated record of every successful write request (tunatale-5i1p.1): which
    # actions get used. Appended by main.py::_count_write_actions.
    action_log: Path = Field(default_factory=lambda: tt_home() / "logs/actions.log")
    # Every API request's duration, and every tap with the wait that followed
    # (tunatale-xnv9.7). Capped; read with `python -m app.timing_log`.
    timing_log: Path = Field(default_factory=lambda: tt_home() / "logs/timings.log")

    # Peer-sync (anki subprocess) config — see sync_orchestrator.py. Also the
    # master toggle main.py reads (alongside plugin importability) to decide
    # whether to mount app.api.anki.router at all — defaults True to preserve
    # the pre-Stage-4 behavior (the router was mounted unconditionally); set
    # False to run TunaTale with the anki_sync plugin fully disabled.
    tt_collection_path: Path = Field(default_factory=lambda: tt_home() / "tt_collection.anki2")
    sync_enabled: bool = True
    sync_endpoint: str = ""  # "" → AnkiWeb default; else self-host URL
    sync_username: str = ""
    # AnkiWeb password. Prefer the macOS Keychain (see sync_keychain_service); this
    # env/.env value is an override fallback and should normally stay EMPTY (plaintext).
    sync_password: str = ""
    # macOS Keychain generic-password service the AnkiWeb password is stored under
    # (account = sync_username). Store it with:
    #   security add-generic-password -s tunatale-ankiweb -a <username> -w
    sync_keychain_service: str = "tunatale-ankiweb"
    # A file whose entire contents are the AnkiWeb password. The portable source:
    # the macOS `security` binary does not exist on Linux, so a deployed box needs
    # somewhere else to read the secret from (tunatale-pkk). Empty → not configured.
    # Prefer this over `sync_password`, which puts the secret in the environment.
    sync_password_file: str = ""
    # Pin for the anki subprocess (`uv run --with anki==X`). Empty → latest anki.
    # Pinned to match the user's desktop Anki (26.09.5 → PyPI `anki==26.9.5`): the sync
    # subprocess must speak the same sync-protocol and mirror the same scheduler the
    # parity code (see .claude/rules/anki-queue-parity.md, "trust the binary") is tuned
    # to. This spec also drives the peer-sync server (via _anki_with_spec) and the
    # oracle harness, so parity is validated against the same version we sync with.
    # The wheel is abi3 (cp310-abi3, requires_python>=3.10), so it imports on 3.14 fine;
    # bump this in lockstep when you upgrade desktop Anki, and re-run oracle + peer-sync.
    #
    # ⚠️ 26.5 → 26.8.1 was NOT a routine bump (2026-08-31). 26.08.1 adopted the
    # non-decreasing SInc(Hard) short-term formula, so it moved together with
    # `_stability_short_term` and the fsrs-rs-python floor; the parity suite is red
    # if any one of the three moves alone. One CI site hardcodes this value
    # (.github/workflows/ci.yml, the anki-gates `Warm anki subprocess env` step that
    # both the oracle-parity and peer-sync gates reuse) — it must move with it, or
    # local and CI ground truth disagree.
    #
    # 26.8.1 → 26.9.3 (2026-10-01) WAS routine: the full parity suite passed 106/106
    # under ANKI_PKG_VERSION=26.9.3 with no TT-side change, while the same suite at
    # 26.5 failed 4 (the SInc(Hard) tests) — the control proving the override reached
    # the oracle rather than a cached 26.8.1.
    #
    # 26.9.3 → 26.9.4 (2026-11-04) was routine too: 118/118 parity under
    # ANKI_PKG_VERSION=26.9.4 with no TT-side change; the 26.5 control again failed
    # exactly the 4 SInc(Hard) tests.
    #
    # 26.9.4 → 26.9.5 (2026-12-03): a security-only release (shared-deck popup
    # links, GHSA-3rcg-pf7w-gcx9). 138/138 parity under ANKI_PKG_VERSION=26.9.5
    # with no TT-side change; the 26.5 control failed the same 4 SInc(Hard) tests.
    #
    # `ANKI_PKG_VERSION=<version>` overrides this, and the oracle harness reads it
    # through _anki_with_spec, so the whole parity suite can be run against any Anki
    # release without editing anything:
    #   ANKI_PKG_VERSION=26.9 uv run pytest tests/test_parity_*.py --run-oracle
    # That is the cheap way to answer "is this Anki release safe for us".
    anki_pkg_version: str = "26.9.5"
    # Interpreter for the anki driver subprocess. It runs isolated + project-free
    # (--no-project), which escapes the project lock's stale protobuf 4.21.2 (dragged in
    # by the classla+anki extras; no cp314 wheel) — a clean resolve pulls a current
    # protobuf that imports fine on 3.14. Pin to an older Python here only if a future
    # anki/protobuf breaks on the latest.
    anki_subprocess_python: str = "3.14"

    anki_model_name: str = ""
    pixabay_api_key: str = ""
    # LanGeek's picture dictionary, tried before Pixabay (app.cards.media.langeek,
    # tunatale-xsbh). Empty turns the source off without a request.
    langeek_api_url: str = "https://api.langeek.co/v1/cs/en/word/"
    # How many production-card images to pre-stage in the background after a sync
    # (app.cards.media.prestage). Promotion mints PRODUCTIONS_PER_SYNC=10 per sync,
    # so a larger number here drains the backlog while keeping every mint free of a
    # live fetch. 0 disables pre-staging entirely. This is a LATENCY knob — it does
    # not change how many cards are minted, which is a settled pedagogical pacing
    # decision (2026-08-15), not a performance one. 0 also stops the pass that fetches
    # the next study day's UI-label cards' media (cards/media/ui_prestage.py).
    prestage_images_limit: int = 20
    #: Word-audio fetches per pass for `prestage_card_audio`
    #: (app.cards.media.audio_prestage): cards already met first, then the next
    #: few in new-card order. A fetch here can be a metered TTS render, so this
    #: is a spend ceiling per pass as well as a latency knob. 0 disables it.
    prestage_audio_limit: int = 20
    #: TTS providers (``app.audio.tts_router.provider_for``) whose card audio is
    #: NOT rendered when a sync mints a card, only by the audio pre-stage when
    #: the card is about to be seen. The metered ones: a seeded list of hundreds
    #: of words is weeks of new cards, and the user does not want to pay for
    #: audio nobody has heard yet (2026-10-06). Azure is absent because the
    #: Speech resource is F0, which throttles rather than bills.
    deferred_card_tts_providers: list[str] = ["gemini"]
    #: Words per pass for `prestage_cloze_sentences` (tunatale-keb0). Lower than
    #: the image limit because each candidate is TWO Groq calls (generate, then
    #: judge) rather than one Groq call plus a Pixabay fetch, and because the
    #: population it serves is small and fixed — the ~27 closed-class words whose
    #: own notes carry no clozable example. It is a backlog to drain, not a
    #: stream to keep up with.
    prestage_cloze_limit: int = 10
    # TTS renders through Azure Speech (the official endpoint; the unofficial
    # Edge Read Aloud adapter was retired by tunatale-i69, so there is no
    # provider switch to configure). The no-automatic-fallback reasoning still
    # stands for any future second provider: a silent mid-render swap would
    # mix two providers' renditions of the "same" voice into one curriculum.
    # See app/audio/tts_factory.py.
    # TTS concurrency and pacing. tts_max_concurrent_requests stays at 1: Azure
    # has never been tested above 1, so concurrency is a separate, untested axis
    # (findings-tts-pacing-2026-08-21.md, "Explicitly OUT of scope") — do not
    # touch this constant without its own ladder.
    #
    # tts_min_request_delay_s lowered 0.6 -> 0.2 per
    # findings-tts-pacing-2026-08-21.md: throughput measured 210-220 req/min at
    # 0.2s vs 87 req/min at 0.6s (a day-8 render: ~1 min vs ~2.5 min). This is
    # NOT a 429 fix — a fixed-setting repetition control at 0.2s produced 429
    # counts of [0, 0, 8, 0] across four identical runs, a spread larger than
    # every difference measured BETWEEN settings across a 5x span of delay
    # (4, 0, 0, 1, 0, 0 for 1.0s down to 0.2s). Lowering the delay buys wall-clock
    # time only; it does not and must not be sold as reducing throttling. Safe to
    # lower only because the burst-amplification bug (a throttled request paying
    # no pacing delay and freeing its slot instantly) is fixed first — see
    # app/audio/azure_tts.py::_do_synthesize.
    tts_max_concurrent_requests: int = 1
    tts_min_request_delay_s: float = 0.2
    # The Azure adapter's pacing override, falling back to
    # tts_min_request_delay_s when unset (None); app/audio/azure_tts.py is the
    # only reader of both. It was split out when a second adapter (Edge, retired
    # in 3f94eb25) shared the generic setting, and Edge's own override went with
    # it. The Gemini adapter reads neither: it paces itself with
    # gemini_tts_min_delay. Concurrency intentionally has no override here; see
    # the "OUT of scope" note above.
    tts_azure_min_request_delay_s: float | None = None
    # Base of the retry ladder the Azure adapter climbs: rung N waits
    # tts_retry_base_delay_s * 2**N, so with MAX_RETRIES = 6 an exhausted clip
    # spends 0.5 * (1+2+4+8+16) = 15.5s in backoff. 0.5 is the spacing
    # MAX_RETRIES was sized against — see app/audio/azure_tts.py::MAX_RETRIES —
    # so lowering it shortens the patience that note argues for, and is a
    # tuning decision, not a free speed-up. Configurable because production
    # builds its adapters through get_tts_service(), which never passed one:
    # the ladder was the only pacing knob no caller could reach.
    tts_retry_base_delay_s: float = 0.5
    # Azure Speech (TTS). Replaces the unofficial Edge Read Aloud endpoint —
    # same underlying neural voices, but an official API with terms and a support
    # channel. F0 (free tier) allows 500K chars/month and THROTTLES at the cap
    # rather than billing over it.
    # Both default EMPTY on purpose: a region default would let a missing .env still
    # produce a well-formed call to the wrong datacenter, so the call site must fail
    # loudly instead. Region is the machine-readable form ("eastus"), not "East US" —
    # it is interpolated straight into the endpoint host.
    azure_speech_key: str = ""
    azure_speech_region: str = ""
    # "0.5 million characters free per month" (Azure pricing page). F0
    # THROTTLES at the cap instead of billing over it, so the first symptom of
    # exhaustion is a render that mysteriously stops working — TT counts its
    # own spend (AzureCharacterLedger) and refuses loudly against this ceiling.
    azure_tts_chars_per_month_limit: int = 500_000
    # Where the Azure character ledger lives; the Groq sibling this mirrors is
    # llm_usage_ledger_path. File-backed so the tally survives restarts.
    azure_tts_usage_ledger_path: Path = Field(default_factory=lambda: tt_home() / "azure_tts_usage.log")
    # The month boundary's TIMEZONE. Azure documents the monthly allowance but
    # NOT when the month turns over — the quotas page defers to the pricing
    # page, which says nothing about the boundary. Rather than guess, it is a
    # knob; defaults to UTC.
    azure_tts_quota_reset_tz: str = "UTC"
    # The OTHER provider, served by Google Cloud Text-to-Speech (tunatale-u8nz.2).
    # Selected by voice id, never by fallback — see app/audio/tts_router.py.
    # Its voices are the Gemini family, and they authenticate with an OAuth
    # access token minted from a SERVICE ACCOUNT; an API key is rejected for
    # them outright (403 aiplatform.endpoints.predict).
    #
    # This is a path, not the key file's contents, and it is a setting rather
    # than an env var google-auth reads for itself because Pydantic loads .env
    # into settings and NOT into os.environ — so google-auth's own
    # GOOGLE_APPLICATION_CREDENTIALS lookup would never see the value. Empty
    # means "use google-auth's own default discovery" (workload identity,
    # metadata server, gcloud), which is why the default is empty and not a
    # path: a missing .env must still boot the app.
    google_application_credentials: str = ""
    # The model anything not pinned to a lesson renders with: a new lesson's
    # first render pins it, and a card from an unpinned or absent set and review
    # audio use it (app/audio/model_pin.py). gemini-3.8 since tunatale-tegj.8:
    # Google retires gemini-2.5-flash-tts on 2027-06-15, and 2.5 lives on only
    # in the lessons pinned to it (Wolff 1-2) and their cards. The Pro tiers cost
    # more and are not bought.
    gemini_tts_model: str = "gemini-3.8-flash-tts"
    # The Vertex project gemini-3.8-flash-tts is billed to (tunatale-tegj.5). Empty
    # means the service-account key's own project_id.
    gemini_vertex_project: str = ""
    # Seconds between request STARTS for this provider. Ten times the Azure
    # pacing (tts_min_request_delay_s, 0.2s), and for a different reason: this project
    # quota 429s after ~30 fast requests, and 429 waits a flat 20s because the
    # quota refills per minute. See app/audio/gemini_tts.py.
    gemini_tts_min_delay: float = 2.0
    # Global lemmatizer gate: "lowercase" (default) forces the deterministic
    # lowercase engine for EVERY language (the CI/test pin, and how a deployment
    # disables the heavy PyTorch pipelines). Any other value ("classla", "stanza",
    # "auto", …) opts in, and the ENGINE is then chosen per language from the
    # registry (app.languages.get_lemmatizer_type: sl→classla, no→stanza). This is
    # per-language, not one-engine-per-process, so multi-language mode
    # (database_urls) analyzes each language with its own model. See get_lemmatizer.
    # "table" is the production value: each language's shipped lemma table, which
    # reproduces its model without PyTorch (app.srs.lemma_table, tunatale-kbb.18).
    lemmatizer_type: str = "lowercase"

    anki_new_per_day_default: int = 20
    anki_reviews_per_day_default: int = 200

    # Lesson audio delivery format. Opus is ~10-20× smaller than WAV for speech,
    # cutting mobile-data use when streaming lessons to a phone. Set to "wav" to
    # restore uncompressed delivery. Codec must be a key of transcode.CODEC_EXT.
    # One render at a time. A render holds a whole lesson as float32 PCM plus
    # its section buffers plus a WAV copy for ffmpeg — ~1 GB peak for a 58-minute
    # review session — and production is a 953 MB box, so two concurrent renders
    # go to swap and take ~50 minutes each (bd tunatale-rwkz.2, measured
    # 2026-09-19). Raise only on a machine whose memory you have actually
    # measured against a full-length lesson.
    max_concurrent_renders: int = 1
    # ffmpeg runs at LOWER priority than the API (positive = nicer on POSIX).
    # The CPU of a render is almost entirely in ffmpeg children, so renicing
    # them lets the kernel serve the learner's requests first and give ffmpeg
    # what is left. From a user report while a render was in flight on the box:
    # "the site is very slow to respond" — load average 3.30, and section
    # exports at 102 s against 40 s for identical code on an idle box
    # (2026-09-19). A render is background work and must schedule like it.
    ffmpeg_nice: int = 10
    audio_delivery_codec: str = "opus"  # opus | aac | mp3 | wav
    audio_delivery_bitrate: str = "28k"

    # Where aligned syllable boundaries are cached between renders, so a re-render
    # never re-runs the model. Boundaries are keyed by (word, voice, rate, model).
    audio_alignment_cache_dir: Path = Field(default_factory=lambda: tt_home() / "alignment-cache")

    # Where synthesized clips are cached BETWEEN renders, keyed by
    # (voice, rate, text) — the sha256 mp3 cache both TTS adapters have always
    # implemented and which nothing in production ever passed a directory to.
    # Wiring it is what makes a failed render resumable: since the burst
    # throttle (fb0a17f) a lesson is a ~24-minute serial run of TTS calls, so
    # one clip failing at minute 23 used to cost all 24 minutes again.
    # Unbounded — nothing evicts from it; see tunatale-rm6v.
    tts_cache_dir: Path = Field(default_factory=lambda: tt_home() / "tts-cache")

    # A render that dies on ONE exhausted clip re-runs itself rather than
    # waiting for a human to notice and press the button again (tunatale-uxm0).
    # The cache above is what makes this converge: every clip that DID
    # synthesize is on disk, so pass 2 only does what pass 1 missed and each
    # pass strictly advances. Bounded, because "try hard" is not "try forever".
    tts_render_max_attempts: int = 3
    # Paid BETWEEN passes, never on the happy path. Throttling is exogenous and
    # driven by load on a shared downstream service
    # (findings-tts-pacing-2026-08-21.md), so an immediate re-run walks straight
    # back into the same window; the cooldown is there to let it pass.
    tts_render_retry_cooldown_s: float = 15.0

    pipeline_autostart: bool = True

    # ── Deployment profile ───────────────────────────────────────────────────
    # "" (or "dev") is the local/Tailscale setup and changes nothing. "prod"
    # arms the startup guard in main.py::lifespan, which REFUSES to boot rather
    # than serve a misconfigured deployment. See prod_profile_problems below.
    tt_env: str = ""

    # Browser origins allowed to call the API cross-origin.
    #
    # This is deliberately NOT a wildcard. The app has no authentication, so
    # `allow_origins=["*"]` (what shipped until this setting existed) meant any
    # page loaded in any browser that could reach the server — localhost, or the
    # MagicDNS name from a tailnet device — could read and write TunaTale data.
    #
    # The normal flows never need these entries at all: the browser talks only to
    # Vite on :5173, which proxies /api to :8000 server-side (frontend/vite.config.ts),
    # and a production build is served same-origin behind Caddy. They exist for
    # direct-to-:8000 use (the /docs "Try it out" console, a curl-alike in a page).
    # ⚠️ pydantic parses a list field from JSON, not CSV: CORS_ORIGINS=["https://x"].
    cors_origins: list[str] = ["http://localhost:5173", "https://localhost:5173"]
    # For origins that can't be enumerated — a MagicDNS name is per-tailnet, so it
    # belongs in a scoped pattern rather than in a literal nobody will update:
    #   CORS_ALLOW_ORIGIN_REGEX=^https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net:5173$
    # Empty = unset. It must never reach Starlette as "", which compiles to a
    # regex matching every origin — main.py::cors_kwargs drops it.
    cors_allow_origin_regex: str = ""

    # Phase 1 gives these teeth (require_user, server-side sessions). They land
    # here as an inert default-False so the prod guard can assert on them now,
    # rather than gating a live CORS fix behind the whole auth phase.
    auth_enabled: bool = False
    session_secret: str = ""
    # argon2 cost for password hashes. "default" is argon2-cffi's own parameters,
    # the only cost a deployment uses; the prod profile refuses anything else.
    # "minimal" exists for the test suite (conftest pins it): the auth tests check
    # route behaviour, and the default cost is ~0.13 s CPU per login.
    password_hash_cost: Literal["default", "minimal"] = "default"

    # Identity lives in its OWN database. The content DBs are per-language
    # (tunatale_sl.db / tunatale_no.db) and get copied, migrated and restored
    # per language, so a users table inside one of them would exist once per
    # language and disagree with itself. Sits alongside them by default.
    auth_database_url: str = "sqlite:///./auth.db"
    # Multi-user (tunatale-3k8). With auth on, ONE account owns the flat DBs
    # above and every other account gets its own files — see
    # app.storage.user_dbs. Empty = the first account ever created is the owner,
    # which is the single-user deployment's only account; a later one is never
    # the owner by accident. Name it here to make a different account the owner.
    # With auth off there is no identity, and the flat DBs serve everyone.
    owner_email: str = ""
    # Where non-owner accounts' decks live: <dir>/<user id>/tunatale_<code>.db.
    # None = a `users` directory beside the owner's DBs, which puts it on the
    # data volume wherever those are (the container's /data, the laptop
    # instance's ~/TunaTaleLive/data) with no extra setting to forget.
    user_data_dir: Path | None = None
    # Default lifetime of a login session, read by
    # app.auth.database.AuthDatabase.create_session. P1.2 rotates the token on
    # login rather than extending an existing session.
    session_ttl_days: int = 30
    # Default lifetime of an invite token, read by
    # app.auth.database.AuthDatabase.create_invite when no explicit ttl is
    # given. Invites are single-use and are not extended.
    invite_ttl_days: int = 7
    # Trusted proxy header for client-IP resolution.  Empty means "read the
    # socket peer", which is right for direct exposure and for local dev.
    # Behind the Caddy reverse proxy the socket peer is the proxy, so every
    # user in the world would share one throttle bucket and the per-IP limit
    # would be worse than useless — set it to X-Forwarded-For there.  See
    # app.auth.throttle.client_ip.
    trusted_proxy_header: str = ""
    # Human pronunciations from Forvo, tried before TTS on a card add. True on a
    # laptop, where it works; production sets FORVO_ENABLED=false because Forvo
    # blocks datacenter IPs — measured 2026-09-11, found from a residential IP
    # and HTTP 403 + an anti-bot challenge from the GCP box, with a nonsense-word
    # control blocked too (so it is the IP, not the content). Left on there,
    # every card add would spend a round-trip being refused and log a warning,
    # which is how a durable warning sink stops being readable. The user's call
    # (tunatale-kbb.13): accept TTS-only rather than buy the $2/mo API.
    forvo_enabled: bool = True
    # The zone the PROCESS keeps, read from the standard `TZ` rather than a
    # TT_-prefixed name because libc is the real consumer: `rollover.py`
    # resolves the study day with a bare `.astimezone()`. Empty is correct for
    # dev (the laptop's own zone is already right) and is refused under
    # TT_ENV=prod, where the container inherits nothing from its host and the
    # fallback — UTC — moves ANKI_ROLLOVER_HOUR away from the user's 4 AM.
    tz: str = ""
    # Where TunaTale is live while THIS instance is parked (tunatale-qyw0), e.g.
    # the laptop's tailnet URL. Non-empty = parked: every /api/* route except
    # /api/health answers 503 naming it, so a stale copy cannot be studied on.
    # Anything graded here would be overwritten by the next hand-back.
    # Written and cleared by switch.sh; empty everywhere else.
    parked_at: str = ""


def prod_profile_problems(s: Settings) -> list[str]:
    """Everything wrong with *s* as a production profile, as human sentences.

    Pure and profile-agnostic: it does NOT consult ``tt_env``, so both callers
    can decide for themselves when the rules apply — ``main.py`` arms it only on
    ``TT_ENV=prod``, while ``scripts/check_prod_env.py`` applies it to a file
    that claims to be one. Returns every problem at once; a deploy that fails
    one restart per mistake is a deploy nobody finishes.
    """
    problems: list[str] = []
    if s.llm_mode != "live":
        problems.append(
            f"llm_mode is {s.llm_mode!r}, not 'live' — the app would serve recorded"
            " cassette replies and look healthy doing it (set LLM_MODE=live)"
        )
    if not s.auth_enabled:
        problems.append(
            "auth_enabled is False — the API would be open to anyone who can reach it (set AUTH_ENABLED=true)"
        )
    if not s.session_secret:
        problems.append("session_secret is unset — sessions cannot be signed (set SESSION_SECRET)")
    if "*" in s.cors_origins:
        problems.append("cors_origins contains '*' — a wildcard origin on a credentialed API (set an explicit list)")
    if s.cors_allow_origin_regex.strip() in {".*", "^.*$", ".+"}:
        problems.append("cors_allow_origin_regex matches every origin — scope it to the hosts you actually serve")
    if not s.cors_origins and not s.cors_allow_origin_regex:
        problems.append(
            "cors_origins is empty and no cors_allow_origin_regex is set — no browser client could reach the API"
        )
    if s.password_hash_cost != "default":
        problems.append(
            f"password_hash_cost is {s.password_hash_cost!r}, not 'default' — the test suite's"
            " argon2 cost, so a stolen database's hashes would crack cheaply (unset PASSWORD_HASH_COST)"
        )
    if s.auth_enabled and not s.trusted_proxy_header:
        problems.append(
            "trusted_proxy_header is unset — behind the reverse proxy every request"
            " appears to come from the proxy, so login throttling would treat all"
            " callers as one client (set TRUSTED_PROXY_HEADER=X-Forwarded-For)"
        )
    # Azure is the ONLY synthesis engine since edge-tts was retired, and both
    # settings default empty on purpose. Without them the box boots, answers
    # /api/health, and then fails every render and every card's audio.
    for name in ("azure_speech_key", "azure_speech_region"):
        if not getattr(s, name):
            problems.append(
                f"{name} is unset — every lesson render and card audio would fail at the"
                f" first synthesis, on a server that otherwise looks healthy (set {name.upper()})"
            )
    # Shape, not validity: the guard makes no network call. Every Groq key starts
    # "gsk_". On 2026-09-18 the box carried a literal placeholder from its first
    # smoke-test env; it passed every other check, served /api/health 200, and
    # failed the user's first sync with "invalid API key".
    if not s.groq_api_key.startswith("gsk_"):
        problems.append(
            "groq_api_key is unset or not a Groq key (they start with 'gsk_') — every"
            " generation and gloss would fail on a server that otherwise looks healthy"
            " (set GROQ_API_KEY)"
        )
    # The lowercase engine keeps every inflected form as its own word, so deg is
    # not du and a known word shows as NEW (tunatale-kbb.18, 2026-09-18). The
    # heavy model does not fit the host; the shipped lemma table reproduces it.
    if s.lemmatizer_type != "table":
        problems.append(
            f"lemmatizer_type is {s.lemmatizer_type!r}, not 'table' — inflected words would"
            " not resolve to the cards the user knows (deg would not match du), and the"
            " PyTorch model does not fit the host (set LEMMATIZER_TYPE=table)"
        )
    problems += _relative_sqlite_problems(s)
    problems += _zone_problems(s)
    return problems


def _relative_sqlite_problems(s: Settings) -> list[str]:
    """SQLite files the app opens that sit at a path relative to the CWD.

    In a container the CWD is the image's own filesystem, which is replaced on
    every redeploy — so a relative path is a database that silently resets. The
    accounts DB did exactly that on 2026-09-18 (``./auth.db``): the first redeploy
    after creating an account deleted it. ``sqlite:////x`` is absolute;
    ``sqlite:///x`` is relative. The single ``database_url`` is only checked when
    ``database_urls`` is empty, because otherwise it is not what the app opens.
    """
    urls = {"auth_database_url": s.auth_database_url}
    if s.database_urls:
        urls |= {f"database_urls[{code!r}]": url for code, url in s.database_urls.items()}
    else:
        urls["database_url"] = s.database_url
    return [
        f"{name} is {url!r}, a path relative to the working directory — in a container"
        " that is the image's own filesystem, so the database is lost on every"
        " redeploy (use an absolute path on the data volume, e.g. sqlite:////data/...)"
        for name, url in urls.items()
        if url.startswith("sqlite:///") and not url.startswith("sqlite:////")
    ]


def _zone_problems(s: Settings) -> list[str]:
    """Whether ``tz`` NAMES a usable zone. Not whether the process keeps it."""
    if not s.tz:
        return [
            "tz is unset — a container inherits no zone from its host, so the"
            " process would resolve local time as UTC and ANKI_ROLLOVER_HOUR"
            " (4 AM local) would fire at 04:00 UTC, putting the study-day"
            " boundary hours away from where Anki puts it on the user's own"
            " devices (set TZ to an IANA zone, e.g. TZ=America/New_York)"
        ]
    try:
        ZoneInfo(s.tz)
    except ZoneInfoNotFoundError, ValueError:
        return [
            f"tz is {s.tz!r}, which this process cannot resolve to a zone —"
            " either it is not an IANA name (use 'America/New_York', not 'EST')"
            " or the image has no zone data installed"
        ]
    return []


def clock_runtime_problems(s: Settings, now: datetime | None = None) -> list[str]:
    """Whether the RUNNING PROCESS actually keeps the zone ``tz`` names.

    Separate from ``prod_profile_problems`` because it is not a property of the
    settings: it reads the live clock, so only the box can answer it and
    ``scripts/check_prod_env.py`` deliberately cannot.

    The failure it catches is silent by construction.
    ``app.srs.anki_mirror.rollover._local_now`` resolves the local day with a
    bare ``.astimezone()``, which asks **libc** — and libc, handed a ``TZ`` it
    has no zone data for, does not raise. It falls back to UTC. So ``TZ`` is
    set, the name is a real zone, ``zoneinfo`` resolves it happily from the
    bundled ``tzdata`` wheel, and every study-day boundary is still in the
    wrong place. Comparing the two resolutions is what separates them.

    Says nothing when ``tz`` is unset or unresolvable: those are
    ``_zone_problems``' to report, and one boot should not print the same
    misconfiguration twice.
    """
    if not s.tz:
        return []
    try:
        zone = ZoneInfo(s.tz)
    except ZoneInfoNotFoundError, ValueError:
        return []

    now = now or datetime.now()
    process_offset = now.astimezone().utcoffset()
    named_offset = now.replace(tzinfo=zone).utcoffset()
    if process_offset != named_offset:
        return [
            f"TZ={s.tz} names a zone at UTC{_offset_text(named_offset)}, but this"
            f" process resolves local time as UTC{_offset_text(process_offset)}."
            " libc is not reading that zone — the image is probably missing"
            " /usr/share/zoneinfo (install tzdata). Every SRS day boundary would"
            " be silently wrong."
        ]
    return []


def _offset_text(offset: timedelta | None) -> str:
    """``+02:00`` / ``-05:00`` — for a message a human has to act on at 3 AM."""
    total = int((offset or timedelta()).total_seconds())
    sign = "-" if total < 0 else "+"
    hours, remainder = divmod(abs(total), 3600)
    return f"{sign}{hours:02d}:{remainder // 60:02d}"


settings = Settings()


# Anki rolls the study day over at this *local* hour (default 4 AM), not at
# midnight — a grade timestamped between local midnight and the rollover belongs
# to the PRIOR Anki day. The rollover arithmetic is single-sourced in
# `app.srs.anki_mirror.rollover` (local-day domain: `local_today_rollover`,
# `anki_day_bounds_utc`, `anki_today`; due_at convention: `due_at_rollover_utc`);
# `app.srs.anki_mirror.protobuf_wire` owns the separate col-day index domain
# (`compute_anki_day_index`, `review_due_at_for_col_day`). Both derive from this
# constant. Promote to a Settings field if it ever needs to be config-driven
# (Anki stores it per-collection).
ANKI_ROLLOVER_HOUR = 4
