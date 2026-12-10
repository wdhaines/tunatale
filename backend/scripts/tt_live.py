"""tt-live: the agent's one door into the LIVE laptop instance (tunatale-v6ip).

Owner decision 2026-12-02 (E1): the agent acts on the live instance through
this wrapper alone, authenticated by the owner's agent token from the macOS
keychain (``python -m app.auth.cli create-agent-token``). This script is that
token's only reader, and it never prints it, logs it, or puts it in argv.

    tt-live health
    tt-live peer-sync ceb
    tt-live patch-item ceb 812 --translation "picture"
    tt-live delete-item ceb 812          # graves the Anki note, deletes the row, syncs

The suggested permission rules allow ``health``, ``peer-sync`` and
``patch-item`` and leave ``delete-item`` to ask (owner: deletes still ask).

``delete-item`` follows the recipe in the memory note "TT's card delete leaves
the Anki note": ``DELETE /api/srs/items/{id}`` removes only the TT row, so the
Anki note is graved in the live ``tt_collection`` first (through ``safe_open``,
one grave per card plus one per note, ``col.mod`` bumped, ``col.usn``
untouched), then the row is deleted, then one peer-sync carries the graves to
AnkiWeb. A note that backs another TT row too is refused: graving it would
delete that row's card.

Live paths default to ``~/TunaTaleLive`` (``TT_LIVE_ROOT``) and the API to
``https://localhost:8100`` (``TT_LIVE_URL``), which is where ``switch.sh``
runs the laptop instance. Run ``./switch.sh status`` first if unsure which
side is live: this talks to the laptop only.
"""

from __future__ import annotations

import argparse
import json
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
from app.plugins.anki_sync.migrate_number_clozes import bump_col_mod, grave_cloze_note
from app.plugins.anki_sync.safety import safe_open

DEFAULT_URL = "https://localhost:8100"
DEFAULT_ROOT = Path.home() / "TunaTaleLive"
SYNC_TIMEOUT_S = 1700  # a first sync that mints many cards spends minutes on media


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

    def __init__(self, base_url: str, token: str) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        # The laptop instance serves a local mkcert certificate on localhost.
        self._ssl = ssl.create_default_context()
        self._ssl.check_hostname = False
        self._ssl.verify_mode = ssl.CERT_NONE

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


@dataclass(frozen=True)
class DeletePlan:
    item_id: int
    text: str
    note_id: int | None


def plan_delete(tt_db: Path, item_id: int) -> DeletePlan:
    """Read (read-only) which Anki note the row owns, refusing a shared note."""
    conn = sqlite3.connect(f"file:{tt_db}?mode=ro", uri=True)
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
        if ctx.conn.execute("SELECT usn FROM col").fetchone()[0] != usn_before:  # grave_cloze_note never writes col
            ctx.conn.rollback()
            raise LiveError("col.usn moved while graving — rolled back")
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
    return parser


def main(argv: list[str] | None = None, *, client: LiveClient | None = None) -> int:
    args = build_parser().parse_args(argv)

    def out(line: str) -> None:
        print(line, flush=True)

    try:
        if client is None:
            client = LiveClient(os.environ.get("TT_LIVE_URL", DEFAULT_URL), read_token())
        if args.command == "health":
            out(json.dumps(client.health()))
        elif args.command == "peer-sync":
            out(json.dumps(client.peer_sync(args.lang)))
        elif args.command == "patch-item":
            fields = {k: v for k, v in (("text", args.text), ("translation", args.translation)) if v is not None}
            if not fields:
                raise LiveError("patch-item needs --text and/or --translation")
            out(json.dumps(client.patch_item(args.lang, args.item_id, fields)))
        else:
            root = Path(os.environ.get("TT_LIVE_ROOT", DEFAULT_ROOT))
            delete_item(client, args.lang, args.item_id, root=root, out=out)
    except LiveError as exc:
        print(f"tt-live {args.command}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
