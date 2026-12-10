"""tt-live, the agent's wrapper around the live instance (tunatale-v6ip).

The HTTP client runs against a real local server; the keychain is a fake
``security`` executable; the grave path runs ``safe_open`` against conftest's
minimal collection under ``tmp_path`` — never a real ``collection.anki2``.
"""

from __future__ import annotations

import json
import sqlite3
import stat
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from scripts.tt_live import LiveClient, LiveError, delete_item, main, plan_delete, read_token
from tests.conftest import build_minimal_anki_db

TOKEN = "agent-token-XYZ"


def _fake_security(tmp_path: Path, *, stdout: str, exit_code: int = 0) -> str:
    script = tmp_path / "security"
    script.write_text(f"#!/bin/sh\nprintf '%s\\n' '{stdout}'\nexit {exit_code}\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script)


class TestReadToken:
    def test_reads_the_keychain_item(self, tmp_path) -> None:
        assert read_token(_fake_security(tmp_path, stdout=TOKEN)) == TOKEN

    def test_missing_item_says_how_to_mint_one(self, tmp_path) -> None:
        with pytest.raises(LiveError, match="create-agent-token"):
            read_token(_fake_security(tmp_path, stdout="", exit_code=44))


@pytest.fixture
def server():
    """A real HTTP server recording each request; answers from ``responses``."""
    seen: list[dict] = []
    responses: dict[tuple[str, str], tuple[int, dict]] = {}

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            seen.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "cookie": self.headers.get("Cookie"),
                    "lang": self.headers.get("X-TT-Language"),
                    "body": body,
                }
            )
            code, payload = responses.get((self.command, self.path), (200, {"ok": True}))
            data = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = do_DELETE = _answer

        def log_message(self, *args) -> None:
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}", seen, responses
    httpd.shutdown()
    httpd.server_close()


class TestLiveClient:
    def test_sends_the_cookie_and_language(self, server) -> None:
        url, seen, _ = server
        client = LiveClient(url, TOKEN)
        client.peer_sync("ceb")
        client.patch_item("ceb", 7, {"translation": "picture"})
        assert [(s["method"], s["path"], s["lang"]) for s in seen] == [
            ("POST", "/api/anki/peer-sync", "ceb"),
            ("PATCH", "/api/srs/items/7", "ceb"),
        ]
        assert {s["cookie"] for s in seen} == {f"tt_session={TOKEN}"}
        assert seen[1]["body"] == {"translation": "picture"}

    def test_http_error_carries_status_and_detail(self, server) -> None:
        url, _, responses = server
        responses[("DELETE", "/api/srs/items/9")] = (404, {"detail": "Item not found"})
        with pytest.raises(LiveError, match="404.*Item not found"):
            LiveClient(url, TOKEN).delete_item("ceb", 9)

    def test_unreachable_api_says_so(self) -> None:
        with pytest.raises(LiveError, match="laptop instance running"):
            LiveClient("http://127.0.0.1:9", TOKEN).request("GET", "/api/health", timeout=2)


class TestMainNeverPrintsTheToken:
    def test_health_and_errors(self, server, capsys) -> None:
        url, _, responses = server
        client = LiveClient(url, TOKEN)
        assert main(["health"], client=client) == 0
        responses[("POST", "/api/anki/peer-sync")] = (409, {"detail": "nope"})
        assert main(["peer-sync", "ceb"], client=client) == 1
        assert main(["patch-item", "ceb", "3"], client=client) == 1  # no fields
        captured = capsys.readouterr()
        assert TOKEN not in captured.out + captured.err
        assert "409" in captured.err


def _live_root(tmp_path: Path, rows: list[tuple[int, str, int | None]]) -> Path:
    """A ~/TunaTaleLive look-alike: data/tunatale_ceb.db + data/.tunatale/tt_collection.anki2."""
    data = tmp_path / "live" / "data"
    tt_home = data / ".tunatale"
    tt_home.mkdir(parents=True)
    tt = sqlite3.connect(data / "tunatale_ceb.db")
    tt.execute("CREATE TABLE collocations (id INTEGER PRIMARY KEY, text TEXT, anki_note_id INTEGER)")
    tt.executemany("INSERT INTO collocations VALUES (?, ?, ?)", rows)
    tt.commit()
    tt.close()
    built = build_minimal_anki_db(tmp_path)
    collection = tt_home / "tt_collection.anki2"
    built.rename(collection)
    conn = sqlite3.connect(collection)
    conn.execute(
        "CREATE TABLE graves (oid INTEGER NOT NULL, type INTEGER NOT NULL, usn INTEGER NOT NULL, PRIMARY KEY (oid, type))"
    )
    conn.commit()
    conn.close()
    return tmp_path / "live"


class RecordingClient:
    def __init__(self, collection: Path) -> None:
        self.calls: list[tuple] = []
        self._collection = collection

    def delete_item(self, lang: str, item_id: int) -> dict:
        # The grave must already be committed when the row goes.
        conn = sqlite3.connect(self._collection)
        graves = conn.execute("SELECT count(*) FROM graves").fetchone()[0]
        conn.close()
        self.calls.append(("delete", lang, item_id, graves))
        return {"status": "deleted"}

    def peer_sync(self, lang: str) -> dict:
        self.calls.append(("sync", lang))
        return {"ok": True}


class TestDeleteItem:
    def test_graves_then_deletes_then_syncs(self, tmp_path) -> None:
        root = _live_root(tmp_path, [(5, "banka", 1001), (6, "miza", 1003)])
        collection = root / "data" / ".tunatale" / "tt_collection.anki2"
        before = sqlite3.connect(collection)
        usn_before, mod_before = before.execute("SELECT usn, mod FROM col").fetchone()
        cids = [r[0] for r in before.execute("SELECT id FROM cards WHERE nid = 1001")]
        before.close()
        client = RecordingClient(collection)
        lines: list[str] = []

        delete_item(client, "ceb", 5, root=root, out=lines.append)

        assert client.calls == [("delete", "ceb", 5, len(cids) + 1), ("sync", "ceb")]
        conn = sqlite3.connect(collection)
        graves = set(conn.execute("SELECT oid, type, usn FROM graves"))
        assert graves == {(cid, 0, -1) for cid in cids} | {(1001, 1, -1)}
        assert conn.execute("SELECT count(*) FROM notes WHERE id = 1001").fetchone()[0] == 0
        usn_after, mod_after = conn.execute("SELECT usn, mod FROM col").fetchone()
        conn.close()
        assert usn_after == usn_before  # the sync anchor never moves on a delete
        assert mod_after > mod_before
        assert any("graved Anki note 1001" in line for line in lines)
        assert list((root / "data" / ".tunatale" / "anki-backups").iterdir())  # safe_open backed up first

    def test_shared_note_is_refused_before_anything_changes(self, tmp_path) -> None:
        root = _live_root(tmp_path, [(5, "banka", 1001), (8, "banka", 1001)])
        client = RecordingClient(root / "data" / ".tunatale" / "tt_collection.anki2")
        with pytest.raises(LiveError, match=r"shares Anki note 1001 with item\(s\) \[8\]"):
            delete_item(client, "ceb", 5, root=root, out=print)
        assert client.calls == []

    def test_unlinked_row_is_deleted_without_a_grave_or_sync(self, tmp_path) -> None:
        root = _live_root(tmp_path, [(5, "banka", None)])
        client = RecordingClient(root / "data" / ".tunatale" / "tt_collection.anki2")
        delete_item(client, "ceb", 5, root=root, out=print)
        assert client.calls == [("delete", "ceb", 5, 0)]

    def test_unknown_item(self, tmp_path) -> None:
        root = _live_root(tmp_path, [])
        with pytest.raises(LiveError, match="no item 5"):
            plan_delete(root / "data" / "tunatale_ceb.db", 5)
