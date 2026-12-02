"""Anki peer-sync orchestrator (anki-free core module).

Drives the sync bracket:

  1. ``sync_collection`` via driver (pull server → tt_collection)
  2. ``sync.main()`` — TT's existing push/pull against tt_collection
  3. ``sync_collection`` via driver (push tt_collection → server)

Uses ``app.plugins.anki_sync.sync_driver`` via subprocess for the anki-side operations.
"""

from __future__ import annotations

import atexit
import collections
import contextlib
import json
import logging
import os
import select
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from app.config import settings
from app.plugins.anki_sync.secrets import SecretRequest, build_secret_sources, resolve_secret

# The driver imports `anki` (+ protobuf), which does NOT import on Python 3.14.
# It is also self-contained (stdlib + anki only, no `app.*` imports), so we run it
# isolated + project-free under a separate interpreter (settings.anki_subprocess_python)
# and invoke it by file path rather than `-m app.plugins.anki_sync.sync_driver`.
_DRIVER_PATH = str(Path(__file__).with_name("sync_driver.py"))

# backend/ — the directory the server runs from (start-dev.sh `cd backend`) and the
# anchor for the default CWD-relative `sqlite:///./tunatale.db`. From
# app/plugins/anki_sync/ (one level deeper than the pre-Stage-4 app/anki/).
_BACKEND_DIR = Path(__file__).resolve().parent.parent.parent.parent

# ── Persistent driver process ────────────────────────────────────────────────
_DRIVER_PROC: subprocess.Popen | None = None
_DRIVER_LOCK = threading.Lock()
_STDERR_LINES = 200  # bounded deque of most-recent stderr lines for error messages


def _drain_stderr(proc: subprocess.Popen, buf: collections.deque[str]) -> None:
    """Daemon thread: read driver stderr into *buf* (avoids pipe deadlock).

    Appends live into the shared deque (bound to the proc by ``_ensure_driver``)
    so ``_kill_driver`` can read what accumulated so far after joining the
    thread — publishing only at EOF would lose the context exactly when the
    process died mid-command and the error message needs it.
    """
    try:
        assert proc.stderr is not None
        for raw in proc.stderr:
            buf.append(raw)
    except ValueError, OSError:
        pass  # pipe closed under us (kill path closes our read end)


def _ensure_driver() -> subprocess.Popen:
    """Spawn the driver subprocess if not already running. Must be called under _DRIVER_LOCK."""
    global _DRIVER_PROC
    if _DRIVER_PROC is not None and _DRIVER_PROC.poll() is None:
        return _DRIVER_PROC
    proc = subprocess.Popen(
        _driver_cmd(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
    )
    buf: collections.deque[str] = collections.deque(maxlen=_STDERR_LINES)
    proc._stderr_buf = buf  # type: ignore[attr-defined]
    t = threading.Thread(target=_drain_stderr, args=(proc, buf), daemon=True)
    t.start()
    proc._stderr_thread = t  # type: ignore[attr-defined]
    _DRIVER_PROC = proc
    return proc


def _kill_driver() -> str:
    """Kill the current driver process (under _DRIVER_LOCK); return its stderr.

    Closes our pipe ends (else each dead driver leaks three file objects —
    ResourceWarning under tests) and joins the drain thread so the returned
    stderr text is complete. The capture must happen HERE, not in a later
    module-global lookup: this function clears ``_DRIVER_PROC``, so any
    "read the last dead process" accessor would see None and return nothing.
    """
    global _DRIVER_PROC
    proc = _DRIVER_PROC
    _DRIVER_PROC = None
    if proc is None:
        return ""
    with contextlib.suppress(OSError):
        proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()
    thread = getattr(proc, "_stderr_thread", None)
    if thread is not None:
        thread.join(timeout=1)
    return "".join(getattr(proc, "_stderr_buf", []))


logger = logging.getLogger(__name__)


def _tt_media_dir() -> Path:
    """tt_collection's own media folder (anki derives ``<stem>.media``)."""
    return settings.tt_collection_path.with_suffix(".media")


def _resolve_media_dir() -> Path:
    """Where TT writes generated media on the peer path.

    Use the real Anki ``collection.media`` when it exists — one physical library,
    no duplicate (the user's requirement). Fall back to tt_collection's own media
    folder when Anki isn't installed, where it's the sole copy.
    """
    real = settings.anki_media_path
    return real if real.exists() else _tt_media_dir()


def _ensure_tt_media_linked() -> None:
    """Point tt_collection's media dir at the real Anki library via symlink.

    The driver's media sync operates on tt_collection's OWN media dir
    (``<stem>.media``). For our sync to *push* media that lives in the real
    ``collection.media``, that dir must be the same physical folder — hence the
    symlink. No-op when Anki isn't installed (tt keeps its own dir as the sole
    copy) or when the link already exists. Never clobbers a non-empty real dir,
    so we don't destroy media a prior TT-only setup accumulated there.
    """
    real = settings.anki_media_path
    if not real.exists():
        return
    tt_media = _tt_media_dir()
    if tt_media.is_symlink():
        return  # idempotent — already linked
    if tt_media.exists() and any(tt_media.iterdir()):
        logger.warning(
            "tt_collection.media (%s) is a non-empty real dir; leaving it as-is rather than "
            "replacing with a symlink to %s. Media push will use the local dir.",
            tt_media,
            real,
        )
        return
    if tt_media.exists():
        tt_media.rmdir()  # empty dir → safe to replace with the link
    tt_media.symlink_to(real, target_is_directory=True)


@dataclass
class PeerSyncReport:
    auth_success: bool = False
    pull_required: int | None = None
    pull_message: str = ""
    tt_push_pull_exit: int | None = None
    push_required: int | None = None
    push_message: str = ""
    dry_run: bool = False
    #: Line keys the reconcile held because the collection has no "TT Sentence" notetype.
    held_sentence_lines: list[str] = field(default_factory=list)
    # Per-leg wall times (seconds), keyed by leg name. Populated by peer_sync and
    # logged as a PEER_SYNC_TIMING line so an occasional slow sync can be diagnosed
    # from sync.log after the fact rather than reproduced live.
    timings: dict[str, float] = field(default_factory=dict)


class PeerSyncError(Exception):
    """Raised when a peer-sync step fails."""


def _full_sync_required(required: int | None) -> bool:
    """True if the server demands a full sync/upload/download.

    Mirrors proto ``SyncCollectionResponse.ChangesRequired``: ``{0 NO_CHANGES,
    1 NORMAL_SYNC}`` mean the incremental sync completed; ``{2 FULL_SYNC,
    3 FULL_DOWNLOAD, 4 FULL_UPLOAD}`` all mean incremental did NOT happen and a
    full operation is required — none of which we perform implicitly.
    """
    return required in (2, 3, 4)


def _full_sync_error(leg: str, required: int | None, server_message: str) -> PeerSyncError:
    """Build an actionable FULL_SYNC abort error for the *leg* ("pull"/"push").

    The bare "Run bootstrap first" wording was opaque in the UI popover (it named
    no command and no cause). This spells out why it happened and the exact fix.
    """
    msg = (server_message or "").strip()
    return PeerSyncError(
        f"AnkiWeb requires a one-way FULL_SYNC (required={required}) on the {leg} leg, so "
        "TunaTale aborted rather than risk clobbering data. This happens when Anki desktop "
        "does a full one-way sync with AnkiWeb — e.g. choosing 'Upload to AnkiWeb' after a "
        "schema / notetype / deck-preset change — which leaves TunaTale's sync mirror behind "
        "the server. Fix by re-downloading the mirror, then sync again:\n"
        "    cd backend && uv run python -m app.plugins.anki_sync.sync_orchestrator --bootstrap\n"
        "This is download-only: it does NOT modify your Anki desktop collection or AnkiWeb."
        + (f"\nServer message: {msg}" if msg else "")
    )


def _absolute_sqlite_url(url: str) -> str | None:
    """Anchor a CWD-relative on-disk sqlite URL to the backend dir.

    Returns the absolute URL, or ``None`` (caller keeps the original) when the URL
    is non-sqlite, in-memory (``:memory:``), or already absolute — only a relative
    on-disk path is CWD-sensitive and needs anchoring.
    """
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        return None
    path = url[len(prefix) :]
    if path.startswith(":") or os.path.isabs(path):
        return None
    return f"{prefix}{(_BACKEND_DIR / path).resolve()}"


def _tt_settings(language_code: str | None = None):
    """Clone settings: anki_collection_path → tt_collection, db path made absolute.

    peer_sync runs inside the long-running server and re-invokes ``tt_sync_main``,
    which builds its ``SRSDatabase`` from ``settings.database_url``. The default
    ``sqlite:///./tunatale.db`` is CWD-relative: invoked from any CWD other than
    backend/ (e.g. the orchestrator CLI from the repo root) it resolves to a
    *different*, empty db — so the real db never gets pull-merged and the soak mode
    mislabels as ``legacy``. Anchor it so the canonical db is opened regardless of CWD.

    ``language_code`` selects the per-language db + deck (Phase 5 multi-language).
    When it names a configured language (``settings.database_urls``), override
    ``database_url``, the deck (``anki_deck_id``, with ``anki_deck_name`` cleared)
    and ``target_language`` so the reconcile runs against the language the UI is
    actually syncing. Without this the Sync
    button always reconciled the .env default language's deck/db (e.g. a Slovene
    grade pushed nothing because the reconcile targeted the Norwegian deck). A
    ``None`` / unconfigured code falls back to the singular defaults unchanged.
    """
    from app.languages import resolve_language_context

    ctx = resolve_language_context(language_code, settings)
    abs_url = _absolute_sqlite_url(ctx.db_url)
    return settings.model_copy(
        update={
            "anki_collection_path": settings.tt_collection_path,
            "database_url": abs_url if abs_url is not None else ctx.db_url,
            "anki_deck_name": ctx.deck_name,
            "anki_deck_id": ctx.deck_id,
            "target_language": ctx.target_language,
        }
    )


def _anki_with_spec() -> str:
    """`--with` spec for the driver subprocess. Empty version → latest anki (a bare
    ``anki==`` would be a malformed specifier)."""
    version = settings.anki_pkg_version
    return f"anki=={version}" if version else "anki"


def _driver_cmd() -> list[str]:
    """Command to run the anki driver subprocess: isolated, project-free, on an
    anki-compatible interpreter (anki's protobuf can't import on 3.14)."""
    return [
        "uv",
        "run",
        "--isolated",
        "--no-project",
        "--python",
        settings.anki_subprocess_python,
        "--with",
        _anki_with_spec(),
        "python",
        _DRIVER_PATH,
    ]


def _atexit_shutdown_driver() -> None:
    """Close driver stdin on interpreter exit — the driver exits on EOF."""
    with _DRIVER_LOCK:
        proc = _DRIVER_PROC
        if proc is not None and proc.poll() is None and proc.stdin:
            with contextlib.suppress(OSError):
                proc.stdin.close()


atexit.register(_atexit_shutdown_driver)


def _run_driver(command: dict, timeout: int = 120) -> dict:
    """Send *command* to the persistent driver subprocess, return parsed result.

    The driver speaks a line protocol: one JSON object per line on stdin/stdout.
    On timeout, EOF, or malformed response: kill, respawn, retry once.  Second
    failure raises ``PeerSyncError`` (same shape as before, including stderr).
    """
    with _DRIVER_LOCK:
        return _run_driver_locked(command, timeout)


def _run_driver_locked(command: dict, timeout: int) -> dict:
    """Core driver interaction under the lock.  Retries once on transport failure.

    Every transport failure — write to a dead process, response timeout, EOF,
    non-JSON output, a pipe we closed — funnels through ONE except path:
    kill (capturing stderr for the message), respawn, retry. ``TimeoutError``/
    ``EOFError`` are raised locally to reuse that path; ``json.JSONDecodeError``
    is a ``ValueError`` subclass and ``BrokenPipeError`` an ``OSError`` one.
    A driver-reported ``error`` result is an application error, not transport:
    the process is healthy, so it raises without burning the retry.
    """
    last_err: str | None = None
    for _attempt in range(2):
        proc = _ensure_driver()
        assert proc.stdin is not None
        assert proc.stdout is not None
        try:
            proc.stdin.write(json.dumps(command) + "\n")
            proc.stdin.flush()
            # Read one result line with timeout via select (macOS/Linux).
            ready, _, _ = select.select([proc.stdout], [], [], timeout)
            if not ready:
                raise TimeoutError(f"Driver timed out after {timeout}s")
            line = proc.stdout.readline()
            if not line:
                raise EOFError("Driver stdout closed (EOF)")
            try:
                result = json.loads(line)
            except json.JSONDecodeError as e:
                raise ValueError(f"Driver output not valid JSON: {e}\nstdout: {line!r}") from None
        except (TimeoutError, EOFError, OSError, ValueError) as e:
            last_err = f"{e}\nstderr: {_kill_driver()}"
            continue

        if "error" in result:
            raise PeerSyncError(f"Driver error: {result['error']}")
        return result

    raise PeerSyncError(f"Driver failed after retry: {last_err}")


def _keychain_password(service: str, account: str) -> str | None:
    """Fetch a generic password from the macOS Keychain via the `security` CLI.

    Returns None if absent or if `security`/Keychain is unavailable. The password is
    never logged or echoed.
    """
    try:
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", service, "-a", account, "-w"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError, subprocess.TimeoutExpired:
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def _resolve_sync_password(platform: str = sys.platform) -> str:
    """The AnkiWeb password, from the first source on this machine that has it.

    The chain lives in ``app.plugins.anki_sync.secrets``: the ``sync_password``
    setting, then ``sync_password_file``, then — on macOS only — the Keychain.

    ⚠️ **macOS behaviour is unchanged, deliberately** (tunatale-pkk). Same
    lookup, same order, and the same error text pointing at
    ``security add-generic-password``: that message is what the user's own setup
    instructions rest on. Only the non-darwin branch is new, where ``security``
    does not exist and advising it was the bug.

    ``platform`` is a parameter so the Linux chain is reachable from a test
    without patching a module global.
    """
    request = SecretRequest(service=settings.sync_keychain_service, account=settings.sync_username)
    sources = build_secret_sources(
        static_value=settings.sync_password,
        file_path=Path(settings.sync_password_file).expanduser() if settings.sync_password_file else None,
        platform=platform,
    )
    pw = resolve_secret(request, sources)
    if pw:
        return pw
    if platform == "darwin":
        raise PeerSyncError(
            "No AnkiWeb password found. Store it in the macOS Keychain:\n"
            f"  security add-generic-password -s {settings.sync_keychain_service} "
            f"-a {settings.sync_username or '<your-ankiweb-username>'} -w\n"
            "(or set sync_password in backend/.env as a less-secure fallback)."
        )
    raise PeerSyncError(
        "No AnkiWeb password found. The macOS Keychain is not available on this "
        f"platform ({platform}), so set one of:\n"
        "  sync_password_file — a file whose contents are the password\n"
        "  sync_password      — the password itself (plaintext; prefer the file)\n"
        "Both are read from the environment or backend/.env."
    )


def _read_real_curdeck(real_collection_path: Path) -> bytes | None:
    """Read the live ``curDeck`` blob from the user's *real* Anki collection.

    ``curDeck`` (the currently-selected deck) is a natively-synced Anki *config*
    value, and Anki uploads the **entire** config blob unconditionally on every
    sync (``rslib`` ``changed_config`` → ``get_all_config``; no per-key usn/mtime
    gating). So TT cannot avoid pushing ``curDeck`` — it can only push the *right*
    value. We mirror the user's real selection so TT stays faithful instead of
    re-asserting whatever stale deck its own collection happens to hold.

    Read-only via ``mode=ro`` (NOT ``immutable=1``, NOT a file copy): Anki keeps the
    collection in WAL mode while open, and only a real read-only connection to the
    original file sees committed WAL data — ``immutable=1`` or copying the bare
    ``.anki2`` reads a stale checkpoint. ``safe_open`` is unusable here: its Gate-1
    lock probe aborts when Anki is running, but peer-sync's whole premise is that
    Anki stays open, and this is a single-row read, not a mutation.

    Returns ``None`` (caller leaves TT's ``curDeck`` untouched) if the collection
    or row is absent or unreadable — a deck-mirroring hiccup must never break sync.
    """
    if not real_collection_path.exists():
        return None
    try:
        # timeout=0.3: this is a best-effort single-row read — when Anki holds a
        # hard lock (observed 2026-06-11: an open dialog kept the collection
        # exclusively locked for hours), sqlite's default 5s busy timeout turned
        # every sync's mirror step into a constant +5.2s stall.
        con = sqlite3.connect(f"file:{real_collection_path}?mode=ro", uri=True, timeout=0.3)
        try:
            row = con.execute("SELECT val FROM config WHERE key = 'curDeck'").fetchone()
        finally:
            con.close()
    except sqlite3.Error as exc:
        # Not silent: a skipped mirror means the push may re-assert TT's stale
        # curDeck — the 188a08b regression class. Surface it so a wedged-lock
        # state is visible in the server log instead of only as slow syncs.
        logger.warning("curDeck mirror skipped: real collection unreadable (%s)", exc)
        return None
    return row[0] if row else None


_PUSHABLE_TABLES = ("cards", "notes", "revlog", "graves")


def _has_pending_push(collection_path: Path) -> bool:
    """True if tt_collection has anything to upload — any ``usn = -1`` row.

    The reconcile's ``sync_push`` stamps ``usn = -1`` on every row it writes toward
    Anki (cards/notes/revlog/graves). When there are none, the push leg's
    ``sync_collection`` is a pure no-op handshake — yet still a 2–4s AnkiWeb
    round-trip — so we skip it. (``col.mod`` is the wrong signal: the reconcile's
    *pull* direction bumps it too, for changes that never need pushing back.)
    Plain connection — tt_collection is TT-owned, never held by the Anki GUI.
    Unreadable / missing → ``True`` (push, the safe default; a stale skip would
    only defer the upload one sync, but we don't risk it).
    """
    if not collection_path.exists():
        return True
    try:
        con = sqlite3.connect(collection_path)
        try:
            for table in _PUSHABLE_TABLES:
                if con.execute(f"SELECT 1 FROM {table} WHERE usn = -1 LIMIT 1").fetchone():  # noqa: S608
                    return True
        finally:
            con.close()
    except sqlite3.Error:
        return True
    return False


def _mirror_real_curdeck_into_tt(real_collection_path: Path, tt_collection_path: Path) -> None:
    """Set TT's ``curDeck`` to the user's real Anki selection before a sync.

    Makes a peer-sync faithful: TT asserts whatever deck the user actually has
    selected rather than imposing one, so it never switches the user's deck out
    from under them. No-op if either collection or the source value is unavailable.
    See :func:`_read_real_curdeck` for why the whole-config-blob upload forces this
    value-mirroring approach rather than excluding ``curDeck`` from the push.
    """
    val = _read_real_curdeck(real_collection_path)
    if val is None or not tt_collection_path.exists():
        return
    try:
        con = sqlite3.connect(tt_collection_path, timeout=0.3)
        try:
            con.execute(
                "UPDATE config SET val = ?, mtime_secs = ? WHERE key = 'curDeck'",
                (val, int(time.time())),
            )
            # Bump col.mod so TT is the newer side. Anki syncs the WHOLE config blob
            # last-writer-wins by col.mod (not per-key usn/mtime_secs): rslib
            # sync/collection/changes.rs uploads config only when local_is_newer
            # (col.mod), and meta.rs compares col.mod. Without this bump TT is never
            # newer, so the bidirectional pull leg's set_all_config wipes the value we
            # just mirrored and reverts to the server's stale curDeck — the deck keeps
            # switching out from under the user. Bumping col.mod (NOT col.usn — see
            # .claude/rules/anki-sync.md Layer 61) makes TT win and the server withhold
            # its config (no revert).
            con.execute("UPDATE col SET mod = ?", (int(time.time() * 1000),))
            con.commit()
        finally:
            con.close()
    except sqlite3.Error as exc:
        # Same contract as the read side: a mirroring hiccup must never break
        # (or stall) the sync — skip fast and leave a visible trace.
        logger.warning("curDeck mirror skipped: tt_collection write failed (%s)", exc)


def _login() -> dict:
    """Authenticate to the sync server and return the serialized SyncAuth dict."""
    return _run_driver(
        {
            "op": "login",
            "username": settings.sync_username,
            "password": _resolve_sync_password(),
            "endpoint": settings.sync_endpoint,
        }
    )


# AnkiWeb sync auth (the ``hkey``) is a long-lived session token. Anki authenticates
# once and reuses it across every sync; re-logging in each time costs a whole driver
# subprocess plus a deliberately-slow password round-trip. Cache it in the long-running
# server process and only re-login on a miss or when a sync rejects it (see peer_sync).
_AUTH_CACHE: dict | None = None


def _get_auth(*, refresh: bool = False) -> dict:
    """Return the cached sync auth, logging in on a miss or when *refresh* is set."""
    global _AUTH_CACHE
    if refresh or _AUTH_CACHE is None:
        _AUTH_CACHE = _login()
    return _AUTH_CACHE


def _sync_leg(auth: dict, *, sync_media: bool = False) -> dict:
    """Run one bidirectional ``sync_collection`` leg against tt_collection.

    ``sync_media=True`` also runs anki's media sync (and waits for it) so
    TT-generated media reaches AnkiWeb and other devices.
    """
    return _run_driver(
        {
            "op": "sync",
            "collection_path": str(settings.tt_collection_path),
            "auth": auth,
            "sync_media": sync_media,
        }
    )


def _media_pending() -> int:
    """Check how many media files need upload from tt_collection's media sidecar.

    Returns the count of dirty media entries, or -1 if unreadable/missing.
    """
    result = _run_driver({"op": "media_pending", "collection_path": str(settings.tt_collection_path)})
    return result.get("pending", -1)


def peer_sync(dry_run: bool = False, *, media_fn=None, language_code: str | None = None) -> PeerSyncReport:
    """Execute the full peer-sync bracket.

    Returns a ``PeerSyncReport`` with per-step outcomes.
    Raises ``PeerSyncError`` if any step fails.
    """
    report = PeerSyncReport(dry_run=dry_run)
    t_start = time.perf_counter()

    had_cached_auth = _AUTH_CACHE is not None
    t0 = time.perf_counter()
    try:
        auth = _get_auth()
    except PeerSyncError as e:
        raise PeerSyncError(f"Login failed: {e}") from None
    report.timings["auth"] = time.perf_counter() - t0
    report.auth_success = True

    # Point tt_collection's media dir at the real Anki library (when present) so
    # generated media lands in one place and the push leg's media sync uploads it.
    _ensure_tt_media_linked()

    # Anki uploads the whole config blob on every sync — including the pull leg, which
    # is itself a bidirectional sync_collection — so mirror the user's real selected
    # deck before each leg. Without this TT re-asserts whatever curDeck its own
    # collection holds and switches the user's deck out from under them.
    t0 = time.perf_counter()
    _mirror_real_curdeck_into_tt(settings.anki_collection_path, settings.tt_collection_path)
    report.timings["mirror_pre"] = time.perf_counter() - t0

    # Media-enabled: the "pull" leg is a *bidirectional* sync_collection that also
    # pushes any dirty collection rows, so it's the leg that always runs and is where
    # media must sync. (Media only on the conditional push leg strands files: this
    # leg pushes the rows first, clearing has_pending, so the push leg — and its
    # media sync — gets skipped.) The push leg stays media-enabled too, to cover
    # media generated during the reconcile (those are new pending rows).
    t0 = time.perf_counter()
    try:
        sync_out = _sync_leg(auth, sync_media=True)
    except PeerSyncError:
        # A cached hkey can go stale (password change, server invalidation). The pull
        # leg runs before any TT write, so it's safe to re-login and retry once here.
        # Only do so when the auth was cached — a *fresh* login that still fails isn't
        # an expiry, so re-logging in won't help.
        if not had_cached_auth:
            raise
        auth = _get_auth(refresh=True)
        sync_out = _sync_leg(auth, sync_media=True)
    report.timings["pull"] = time.perf_counter() - t0
    report.pull_required = sync_out.get("required")
    report.pull_message = sync_out.get("server_message", "")

    if _full_sync_required(sync_out.get("required")):
        raise _full_sync_error("pull", sync_out.get("required"), sync_out.get("server_message", ""))

    from app.plugins.anki_sync.sync import main as tt_sync_main

    t0 = time.perf_counter()
    reconciled: dict = {}
    report.tt_push_pull_exit = tt_sync_main(
        argv=["--dry-run"] if dry_run else [],
        _settings=_tt_settings(language_code),
        _media_fn=media_fn,
        _media_dir=_resolve_media_dir(),
        _report=reconciled,
    )
    report.held_sentence_lines = reconciled.get("held_sentence_lines", [])
    report.timings["reconcile"] = time.perf_counter() - t0
    if report.tt_push_pull_exit != 0:
        reason = reconciled.get("error")
        raise PeerSyncError(
            f"TT sync against tt_collection failed (exit={report.tt_push_pull_exit}) — "
            "aborting before push to avoid pushing a partially-synced collection." + (f" {reason}" if reason else "")
        )

    if not dry_run:
        # Skip the push round-trip when there's nothing to upload: the pull leg already
        # synced TT's state (config included) to the server, so with no pending rows the
        # push would be a pure 2–4s AnkiWeb no-op. Profiled as the common case — the user
        # usually grades in Anki, not TT, so the reconcile writes nothing pushable.
        t0 = time.perf_counter()
        has_pending = _has_pending_push(settings.tt_collection_path)
        report.timings["pending_check"] = time.perf_counter() - t0
        if not has_pending:
            report.push_required = 0
            report.push_message = "skipped: no local changes to push"
        else:
            # The pull leg may have pulled the server's curDeck back into TT; re-mirror
            # the user's real selection so the push asserts the right deck, not a stale one.
            t0 = time.perf_counter()
            _mirror_real_curdeck_into_tt(settings.anki_collection_path, settings.tt_collection_path)
            report.timings["mirror_pre_push"] = time.perf_counter() - t0
            # Only sync media on the push leg when there are pending media uploads
            # or the media state is unknown.  The pull leg (always sync_media=True)
            # is the only channel for server→TT media edits — the push leg's media
            # sync is purely for files generated during the reconcile.
            t0 = time.perf_counter()
            pending_media = _media_pending()
            report.timings["media_pending_check"] = time.perf_counter() - t0
            t0 = time.perf_counter()
            push_out = _sync_leg(auth, sync_media=(pending_media != 0))
            report.timings["push"] = time.perf_counter() - t0
            report.push_required = push_out.get("required")
            report.push_message = push_out.get("server_message", "")
            if _full_sync_required(push_out.get("required")):
                raise _full_sync_error("push", push_out.get("required"), push_out.get("server_message", ""))

    report.timings["total"] = time.perf_counter() - t_start
    _write_peer_sync_timing_log(settings.sync_log, report)
    return report


def _write_peer_sync_timing_log(path: Path, report: PeerSyncReport) -> None:
    """Append one greppable ``PEER_SYNC_TIMING`` line per successful peer-sync.

    Per-leg wall times (auth / mirror_pre / pull / reconcile / pending_check /
    mirror_pre_push / push / total) let us diagnose an occasional slow sync from
    ``~/.tunatale/logs/sync.log`` after the fact — i.e. *which* leg hung — instead
    of trying to reproduce the conditions live. Written only on the success path
    (an aborting sync raises a visible error that already names the failing leg).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().isoformat(timespec="seconds")
    legs = " ".join(f"{name}={secs:.2f}" for name, secs in report.timings.items())
    with open(path, "a") as f:
        f.write(f"{ts} PEER_SYNC_TIMING dry_run={report.dry_run} {legs}\n")


def bootstrap_collection() -> None:
    """Bootstrap a TT-owned collection via full download from sync server.

    Creates a minimal empty collection if *tt_collection_path* doesn't exist,
    then overwrites it with the server's full collection. Safe to re-run on an
    existing collection (re-downloads from server).
    """
    path = settings.tt_collection_path
    needs_create = not path.exists()

    auth = _login()

    if needs_create:
        _run_driver(
            {
                "op": "create_collection",
                "collection_path": str(path),
            }
        )

    _run_driver(
        {
            "op": "full_download",
            "collection_path": str(path),
            "auth": auth,
        }
    )


def main_cli() -> None:
    """CLI entry point: ``python -m app.plugins.anki_sync.sync_orchestrator [--bootstrap]``."""
    import argparse

    parser = argparse.ArgumentParser(description="TunaTale Anki peer-sync orchestrator")
    parser.add_argument("--bootstrap", action="store_true", help="Full-download from sync server")
    parser.add_argument("--dry-run", action="store_true", help="Skip push to server")
    args = parser.parse_args()

    if args.bootstrap:
        bootstrap_collection()
        print("Bootstrap complete.")
    else:
        report = peer_sync(dry_run=args.dry_run)
        print(
            f"Pull: required={report.pull_required}, msg={report.pull_message}\n"
            f"TT: exit={report.tt_push_pull_exit}\n"
            f"Push: required={report.push_required}, msg={report.push_message}"
        )


if __name__ == "__main__":  # pragma: no cover
    main_cli()
