"""tt-live: the agent's one door into the LIVE laptop instance (tunatale-v6ip).

Owner decision 2026-12-02 (E1): the agent acts on the live instance through
this wrapper alone, authenticated by the owner's agent token from the macOS
keychain (``python -m app.auth.cli create-agent-token``). This script is that
token's only reader, and it never prints it, logs it, or puts it in argv.

    tt-live health
    tt-live peer-sync ceb
    tt-live patch-item ceb 812 --translation "picture"
    tt-live delete-item ceb 812          # graves the Anki note, deletes the row, syncs
    tt-live render-estimate ceb <lesson> --section key_phrases
    tt-live rerender ceb <lesson> --section key_phrases --max-usd 0.01
    tt-live check-takes                  # hear the takes the box could not check; draws nothing
    tt-live check-takes --max-usd 0.05   # ... and draw the bad ones again, then sync

The suggested permission rules allow ``health``, ``peer-sync`` and
``patch-item`` and leave ``delete-item`` to ask (owner: deletes still ask).

``delete-item`` follows the recipe in the memory note "TT's card delete leaves
the Anki note": ``DELETE /api/srs/items/{id}`` removes only the TT row, so the
Anki note is graved in the live ``tt_collection`` first (through ``safe_open``,
one grave per card plus one per note, ``col.mod`` bumped, ``col.usn``
untouched), then the row is deleted, then one peer-sync carries the graves to
AnkiWeb. A note that backs another TT row too is refused: graving it would
delete that row's card.

Every command but ``health`` first checks that the token is the OWNER's:
``/api/auth/me`` must answer ``OWNER_EMAIL`` from ``$TT_LIVE_ROOT/live.env``
(review F2). ``delete-item`` graves the owner's collection, so an API leg on
another account would delete a different row with the same id.

``rerender`` is the tools menu's Re-render audio (tunatale-9paa): it asks the
server's own estimate first and refuses, rendering nothing, when the Gemini
price exceeds ``--max-usd``, which it requires (AGENTS.md: price a render
before running it). ``--section`` (repeatable) names section types; none means
the whole lesson. A re-render after ``reroll_tts_clip.py`` evicts a take is how
that take is redrawn on the live instance.

``check-takes`` hears every take drawn where the take checks had no model (the
box; tunatale-bcrf), through the live API, which has the models. Hearing is
free. The bad ones are drawn again only when the dearest outcome fits
``--max-usd`` (default 0: none), and then each language with a changed card is
synced. ``--since`` also lists every card word voiced since that moment, for
takes drawn before the list existed.

``patch-item`` sends both fields the route requires, taking the one not given
from the row (read-only).

Live paths default to ``~/TunaTaleLive`` (``TT_LIVE_ROOT``) and the API to
``https://localhost:8100`` (``TT_LIVE_URL``), which is where ``switch.sh``
runs the laptop instance. TLS is verified against mkcert's root CA
(``TT_LIVE_CA``, else ``$(mkcert -CAROOT)/rootCA.pem``). Run ``./switch.sh status`` first if unsure which
side is live: this talks to the laptop only.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.auth.cli import AGENT_KEYCHAIN_SERVICE, AGENT_LABEL
from app.auth.session import COOKIE_NAME
from app.plugins.anki_sync.note_graves import bump_col_mod, grave_cloze_note
from app.plugins.anki_sync.safety import AnkiRunningError, safe_open

DEFAULT_URL = "https://localhost:8100"
DEFAULT_ROOT = Path.home() / "TunaTaleLive"
SYNC_TIMEOUT_S = 1700  # a first sync that mints many cards spends minutes on media
RENDER_TIMEOUT_S = 1700  # a whole-lesson render with take checks spends minutes


class LiveError(Exception):
    """Something the operator must read; reported, never traced."""


def read_token(security: str = "security", label: str = AGENT_LABEL) -> str:
    """The agent token from the keychain. Kept in this process; never printed."""
    result = subprocess.run(
        [security, "find-generic-password", "-s", AGENT_KEYCHAIN_SERVICE, "-a", label, "-w"],
        capture_output=True,
        text=True,
        check=False,
    )
    token = result.stdout.strip()
    if result.returncode != 0 or not token:
        raise LiveError(
            "no agent token in the keychain — the owner mints one with: cd backend && "
            "AUTH_DATABASE_URL=sqlite:///$HOME/TunaTaleLive/data/auth.db "
            "uv run python -m app.auth.cli create-agent-token"
        )
    return token


class LiveClient:
    """HTTP to the live API with the agent cookie. The token never leaves here."""

    def __init__(self, base_url: str, token: str, *, cafile: str | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        # Verified, hostname included: the laptop serves an mkcert certificate,
        # and its root CA is passed in. A missing CA file is an error, never a
        # silent fall back to unverified (review F4).
        if cafile is not None and not Path(cafile).is_file():
            raise LiveError(f"CA file {cafile} not found — set TT_LIVE_CA to mkcert's rootCA.pem")
        self._ssl = ssl.create_default_context(cafile=cafile)

    def request(
        self, method: str, path: str, *, lang: str | None = None, body: dict | None = None, timeout: float = 60
    ) -> dict:
        headers = {"Cookie": f"{COOKIE_NAME}={self._token}", "Accept": "application/json"}
        if lang:
            headers["X-TT-Language"] = lang
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self._base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self._ssl) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            with exc:
                detail = exc.read().decode(errors="replace")[:500]
            raise LiveError(f"{method} {path} -> {exc.code}: {detail}") from None
        except urllib.error.URLError as exc:
            raise LiveError(f"{method} {path}: {exc.reason} (is the laptop instance running?)") from None
        return json.loads(raw) if raw else {}

    def health(self) -> dict:
        return {"health": self.request("GET", "/api/health"), "me": self.request("GET", "/api/auth/me")}

    def peer_sync(self, lang: str) -> dict:
        return self.request("POST", "/api/anki/peer-sync", lang=lang, timeout=SYNC_TIMEOUT_S)

    def patch_item(self, lang: str, item_id: int, fields: dict) -> dict:
        return self.request("PATCH", f"/api/srs/items/{item_id}", lang=lang, body=fields)

    def delete_item(self, lang: str, item_id: int) -> dict:
        return self.request("DELETE", f"/api/srs/items/{item_id}", lang=lang)


def _selection(lesson_id: str, sections: list[str] | None) -> dict:
    return {"lesson_id": lesson_id, "section_types": sections or None}


def render_estimate(client: LiveClient, lang: str, lesson_id: str, sections: list[str] | None) -> dict:
    return client.request("POST", "/api/audio/render-estimate", lang=lang, body=_selection(lesson_id, sections))


def rerender(client: LiveClient, lang: str, lesson_id: str, sections: list[str] | None, *, max_usd: float, out) -> dict:
    """Price, refuse over *max_usd*, then render: the price is the server's, read the moment before."""
    estimate = render_estimate(client, lang, lesson_id, sections)
    out(json.dumps({"estimate": estimate}))
    if estimate["gemini_usd"] > max_usd:
        raise LiveError(
            f"estimate ${estimate['gemini_usd']} ({estimate['new_clips']} new clips) is over --max-usd "
            f"${max_usd}; nothing was rendered"
        )
    body = _selection(lesson_id, sections)
    return client.request("POST", "/api/audio/rerender", lang=lang, body=body, timeout=RENDER_TIMEOUT_S)


def check_takes(client: LiveClient, *, max_usd: float, since: str | None, out) -> bool:
    """Hear the unchecked takes, replace what *max_usd* allows, sync what changed. False: some still wait."""
    body = {"max_usd": max_usd, **({"since": since} if since else {})}
    report = client.request("POST", "/api/admin/unchecked-takes/check", body=body, timeout=RENDER_TIMEOUT_S)
    out(json.dumps(report, ensure_ascii=False))
    for lang in report["languages"]:
        out(json.dumps(client.peer_sync(lang)))
    bad = [t["text"] for t in report["failed"] if not t["redrawn"]]
    if report["unheard"]:
        out(f"{report['unheard']} take(s) could not be heard: the check models did not load (see warnings.log)")
    if bad and report["max_usd"] > max_usd:
        out(
            f"{len(bad)} bad take(s) still play: {', '.join(bad)}. Drawing them again costs at most "
            f"${report['max_usd']:.4f}: tt-live check-takes --max-usd {math.ceil(report['max_usd'] * 100) / 100:.2f}"
        )
    elif bad:
        out(f"{len(bad)} bad take(s) could not be drawn again: {', '.join(bad)} (see warnings.log)")
    if report["lessons_not_rendered"]:
        out(f"render these lessons again from the tools menu: {', '.join(report['lessons_not_rendered'])}")
    return not (bad or report["unheard"] or report["lessons_not_rendered"])


def mkcert_ca() -> str | None:
    """``TT_LIVE_CA``, else mkcert's root CA, else None (system trust only)."""
    if ca := os.environ.get("TT_LIVE_CA"):
        return ca
    try:
        root = subprocess.run(["mkcert", "-CAROOT"], capture_output=True, text=True, check=True).stdout.strip()
    except OSError, subprocess.CalledProcessError:
        return None
    return str(Path(root) / "rootCA.pem")


def live_owner_email(root: Path) -> str | None:
    """``OWNER_EMAIL`` from the instance's live.env. Read, compared, never printed.

    Only that one line is parsed: live.env also holds SESSION_SECRET.
    """
    path = root / "live.env"
    if not path.is_file():
        return None
    for line in path.read_text().splitlines():
        key, sep, value = line.removeprefix("export ").partition("=")
        if sep and key.strip() == "OWNER_EMAIL":
            return value.strip().strip("'\"").lower() or None
    return None


def is_owner(client: LiveClient, root: Path) -> bool:
    expected = live_owner_email(root)
    if expected is None:
        raise LiveError(f"{root / 'live.env'} sets no OWNER_EMAIL, so whose token this is cannot be checked")
    email = str(client.request("GET", "/api/auth/me").get("email", ""))
    return email.lower() == expected


def require_owner(client: LiveClient, root: Path) -> None:
    if not is_owner(client, root):
        raise LiveError("the agent token is not the owner's (live.env OWNER_EMAIL) — re-mint it; nothing was written")


def read_item(tt_db: Path, item_id: int) -> tuple[str, str]:
    """(text, translation) of one row, read-only."""
    conn = _open_ro(tt_db)
    try:
        row = conn.execute("SELECT text, translation FROM collocations WHERE id = ?", (item_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise LiveError(f"no item {item_id} in {tt_db.name}")
    return row[0], row[1]


def _open_ro(tt_db: Path) -> sqlite3.Connection:
    if not tt_db.is_file():
        raise LiveError(f"no live database {tt_db} — is the language code right?")
    return sqlite3.connect(f"file:{tt_db}?mode=ro", uri=True)


@dataclass(frozen=True)
class DeletePlan:
    item_id: int
    text: str
    note_id: int | None


def plan_delete(tt_db: Path, item_id: int) -> DeletePlan:
    """Read (read-only) which Anki note the row owns, refusing a shared note."""
    conn = _open_ro(tt_db)
    try:
        row = conn.execute("SELECT text, anki_note_id FROM collocations WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise LiveError(f"no item {item_id} in {tt_db.name}")
        text, note_id = row
        if note_id is not None:
            others = [
                r[0]
                for r in conn.execute(
                    "SELECT id FROM collocations WHERE anki_note_id = ? AND id != ?", (note_id, item_id)
                )
            ]
            if others:
                raise LiveError(
                    f"item {item_id} ({text!r}) shares Anki note {note_id} with item(s) {others}; "
                    "graving it would delete their card too — refused"
                )
    finally:
        conn.close()
    return DeletePlan(item_id=item_id, text=text, note_id=note_id)


def grave_note(collection: Path, backup_dir: Path, note_id: int) -> int:
    """Grave one note in the live tt_collection; returns the cards removed.

    ``safe_open`` neither commits nor rolls back, so the commit is here, after
    the check that the sync anchor ``col.usn`` did not move.
    """
    with safe_open(collection, backup_dir=backup_dir, mode="rw") as ctx:
        usn_before = ctx.conn.execute("SELECT usn FROM col").fetchone()[0]
        removed = grave_cloze_note(ctx.conn, note_id)
        bump_col_mod(ctx.conn)
        # grave_cloze_note never writes col, so this holds by construction; it
        # is asserted because a moved sync anchor arms a forced full sync.
        assert ctx.conn.execute("SELECT usn FROM col").fetchone()[0] == usn_before
        ctx.conn.commit()
    return removed


def delete_item(
    client: LiveClient,
    lang: str,
    item_id: int,
    *,
    root: Path,
    out: Callable[[str], None],
) -> None:
    """Grave the Anki note, delete the TT row, then sync — in that order."""
    plan = plan_delete(root / "data" / f"tunatale_{lang}.db", item_id)
    if plan.note_id is None:
        out(f"item {item_id} ({plan.text!r}) has no Anki note; deleting the TT row only")
    else:
        tt_home = root / "data" / ".tunatale"
        removed = grave_note(tt_home / "tt_collection.anki2", tt_home / "anki-backups", plan.note_id)
        out(f"graved Anki note {plan.note_id} ({removed} card(s)) for item {item_id} ({plan.text!r})")
    client.delete_item(lang, item_id)
    out(f"deleted TT item {item_id}")
    if plan.note_id is not None:
        out(json.dumps(client.peer_sync(lang)))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tt-live", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("health", help="API health and whose token this is")
    p_sync = sub.add_parser("peer-sync", help="one language's sync, as the Sync button does")
    p_sync.add_argument("lang")
    p_patch = sub.add_parser("patch-item", help="correct an item's text or translation")
    p_patch.add_argument("lang")
    p_patch.add_argument("item_id", type=int)
    p_patch.add_argument("--text")
    p_patch.add_argument("--translation")
    p_delete = sub.add_parser("delete-item", help="grave the Anki note, delete the TT row, sync")
    p_delete.add_argument("lang")
    p_delete.add_argument("item_id", type=int)
    p_takes = sub.add_parser("check-takes", help="hear the takes the box could not check; replace the bad ones")
    p_takes.add_argument("--max-usd", type=float, default=0.0, help="draw bad takes again up to this (default: none)")
    p_takes.add_argument("--since", help="also list card words voiced since this moment (ISO 8601 with a zone)")
    for name, help_ in (
        ("render-estimate", "what re-rendering a lesson (or some sections) would cost"),
        ("rerender", "re-render a lesson (or some sections), refused over --max-usd"),
    ):
        p_render = sub.add_parser(name, help=help_)
        p_render.add_argument("lang")
        p_render.add_argument("lesson_id")
        p_render.add_argument("--section", action="append", dest="sections", help="a section type (repeatable)")
        if name == "rerender":
            p_render.add_argument("--max-usd", type=float, required=True, help="refuse above this Gemini estimate")
    return parser


def main(argv: list[str] | None = None, *, client: LiveClient | None = None, root: Path | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = root or Path(os.environ.get("TT_LIVE_ROOT", DEFAULT_ROOT))

    def out(line: str) -> None:
        print(line, flush=True)

    try:
        if client is None:
            client = LiveClient(os.environ.get("TT_LIVE_URL", DEFAULT_URL), read_token(), cafile=mkcert_ca())
        if args.command == "health":
            report = client.health()
            report["owner"] = is_owner(client, root)
            out(json.dumps(report))
            return 0
        require_owner(client, root)
        if args.command == "peer-sync":
            out(json.dumps(client.peer_sync(args.lang)))
        elif args.command == "patch-item":
            if args.text is None and args.translation is None:
                raise LiveError("patch-item needs --text and/or --translation")
            text, translation = read_item(root / "data" / f"tunatale_{args.lang}.db", args.item_id)
            fields = {
                "text": text if args.text is None else args.text,
                "translation": translation if args.translation is None else args.translation,
            }
            out(json.dumps(client.patch_item(args.lang, args.item_id, fields)))
        elif args.command == "render-estimate":
            out(json.dumps(render_estimate(client, args.lang, args.lesson_id, args.sections)))
        elif args.command == "check-takes":
            return 0 if check_takes(client, max_usd=args.max_usd, since=args.since, out=out) else 1
        elif args.command == "rerender":
            done = rerender(client, args.lang, args.lesson_id, args.sections, max_usd=args.max_usd, out=out)
            out(json.dumps(done))
        else:
            delete_item(client, args.lang, args.item_id, root=root, out=out)
    except AnkiRunningError:
        # tt_collection is only ever held by the live API's own sync (the phone
        # or the Sync button), never by desktop Anki (review F3).
        print(f"tt-live {args.command}: a sync holds tt_collection; nothing was written — retry", file=sys.stderr)
        return 1
    except (LiveError, sqlite3.Error) as exc:
        print(f"tt-live {args.command}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
