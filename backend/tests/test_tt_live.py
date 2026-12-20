"""tt-live, the agent's wrapper around the live instance (tunatale-v6ip).

The HTTP client runs against a real local server; the keychain is a fake
``security`` executable; the grave path runs ``safe_open`` against conftest's
minimal collection under ``tmp_path`` — never a real ``collection.anki2``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import ssl
import stat
import subprocess
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from scripts.tt_live import LiveClient, LiveError, check_takes, delete_item, main, plan_delete, read_token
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
    def test_health_and_errors(self, server, capsys, tmp_path) -> None:
        url, _, responses = server
        (tmp_path / "live.env").write_text("OWNER_EMAIL=owner@example.com\n")
        responses[("GET", "/api/auth/me")] = (200, {"email": "owner@example.com"})
        client = LiveClient(url, TOKEN)
        assert main(["health"], client=client, root=tmp_path) == 0
        responses[("POST", "/api/anki/peer-sync")] = (409, {"detail": "nope"})
        assert main(["peer-sync", "ceb"], client=client, root=tmp_path) == 1
        assert main(["patch-item", "ceb", "3"], client=client, root=tmp_path) == 1  # no fields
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


# ── Against the REAL app (review F1/F2, 2026-12-10) ─────────────────────────
#
# The fake server above accepts any body, which is how a one-flag patch-item
# shipped as a 422 (UpdateItemRequest requires both fields). These tests serve
# the real FastAPI app on a loopback socket, with the owner's Norwegian deck in
# a FILE that tt-live reads too, exactly as on the laptop instance.

OWNER_EMAIL = "owner@example.com"
LEARNER_EMAIL = "learner@example.com"


@pytest.fixture
def live_app(tmp_path, monkeypatch):
    import socket
    import time

    import uvicorn

    from app.auth.database import AuthDatabase
    from app.config import settings
    from app.languages import get_language
    from app.main import app
    from app.models.syntactic_unit import SyntacticUnit
    from app.srs.database import SRSDatabase
    from app.storage.store import ContentStore

    root = tmp_path / "live"
    (root / "data" / ".tunatale").mkdir(parents=True)
    (root / "live.env").write_text(f'SYNC_ENABLED=true\nOWNER_EMAIL="{OWNER_EMAIL}"\n')
    srs = SRSDatabase(str(root / "data" / "tunatale_no.db"))
    srs.add_collocation(SyntacticUnit(text="vann", translation="water", word_count=1, difficulty=1, source="corpus"))
    item_id = 1  # the first row of a fresh deck
    assert srs.get_collocation_by_id(item_id) is not None
    auth = AuthDatabase(":memory:")
    owner = auth.create_user(OWNER_EMAIL, "correct horse battery staple")
    learner = auth.create_user(LEARNER_EMAIL, "correct horse battery staple")
    owner_token, _ = auth.create_agent_session(owner.id, label="agent", ttl=timedelta(days=1))
    learner_token, _ = auth.create_session(learner.id)
    state = {
        "srs_dbs": {"no": srs},
        "content_stores": {"no": ContentStore(":memory:")},
        "languages": {"no": get_language("no")},
        "auth_db": auth,
    }
    for name, value in state.items():
        monkeypatch.setattr(app.state, name, value, raising=False)
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "owner_email", "")
    monkeypatch.setattr(settings, "target_language", "no")
    # /api/health probes both by writing a file. They exist on a developer's
    # disk and not on a CI runner, so the fixture provides them (testing.md).
    for name in ("audio_dir", "media_dir"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(settings, name, tmp_path / name)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    url = f"http://127.0.0.1:{port}"
    yield {
        "root": root,
        "srs": srs,
        "item_id": item_id,
        "owner": LiveClient(url, owner_token),
        "learner": LiveClient(url, learner_token),
    }
    server.should_exit = True
    thread.join(timeout=5)


def _row(srs, item_id: int) -> tuple[str, str]:
    _, item, _ = srs.get_collocation_by_id(item_id)
    return item.syntactic_unit.text, item.syntactic_unit.translation


class TestAgainstTheRealApp:
    def test_patch_one_field_keeps_the_other_from_the_row(self, live_app, capsys) -> None:
        """The documented example: --translation alone."""
        rc = main(
            ["patch-item", "no", str(live_app["item_id"]), "--translation", "a drink"],
            client=live_app["owner"],
            root=live_app["root"],
        )
        assert rc == 0, capsys.readouterr().err
        assert _row(live_app["srs"], live_app["item_id"]) == ("vann", "a drink")

    def test_patch_text_alone(self, live_app, capsys) -> None:
        rc = main(
            ["patch-item", "no", str(live_app["item_id"]), "--text", "vannet"],
            client=live_app["owner"],
            root=live_app["root"],
        )
        assert rc == 0, capsys.readouterr().err
        assert _row(live_app["srs"], live_app["item_id"]) == ("vannet", "water")

    def test_delete_item_end_to_end_for_an_unlinked_row(self, live_app, capsys) -> None:
        rc = main(["delete-item", "no", str(live_app["item_id"])], client=live_app["owner"], root=live_app["root"])
        assert rc == 0, capsys.readouterr().err
        assert live_app["srs"].get_collocation_by_id(live_app["item_id"]) is None

    def test_health_says_the_token_is_the_owners(self, live_app, capsys) -> None:
        assert main(["health"], client=live_app["owner"], root=live_app["root"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["owner"] is True


class TestTheTokenMustBeTheOwners:
    """Review F2: delete-item graves the OWNER's collection, so the API leg must be the owner's too."""

    @pytest.mark.parametrize(
        "argv",
        [
            ["delete-item", "no", "{id}"],
            ["patch-item", "no", "{id}", "--translation", "x"],
            ["peer-sync", "no"],
        ],
    )
    def test_another_accounts_token_is_refused_before_any_write(self, live_app, capsys, argv) -> None:
        argv = [a.format(id=live_app["item_id"]) for a in argv]
        assert main(argv, client=live_app["learner"], root=live_app["root"]) == 1
        err = capsys.readouterr().err
        assert "not the owner" in err
        assert LEARNER_EMAIL not in err and OWNER_EMAIL not in err
        assert _row(live_app["srs"], live_app["item_id"]) == ("vann", "water")

    def test_live_env_without_owner_email_is_refused(self, live_app, capsys) -> None:
        (live_app["root"] / "live.env").write_text("SYNC_ENABLED=true\n")
        assert (
            main(["delete-item", "no", str(live_app["item_id"])], client=live_app["owner"], root=live_app["root"]) == 1
        )
        assert "OWNER_EMAIL" in capsys.readouterr().err
        assert live_app["srs"].get_collocation_by_id(live_app["item_id"]) is not None

    def test_health_reports_a_foreign_token(self, live_app, capsys) -> None:
        assert main(["health"], client=live_app["learner"], root=live_app["root"]) == 0
        assert json.loads(capsys.readouterr().out)["owner"] is False


class TestReportedNeverTraced:
    """Review F3: the realistic lock is the phone's sync holding tt_collection."""

    def test_held_collection_is_a_clean_refusal(self, tmp_path, monkeypatch, capsys) -> None:
        from app.plugins.anki_sync.safety import AnkiRunningError

        root = _live_root(tmp_path, [(5, "banka", 1001)])
        (root / "live.env").write_text(f"OWNER_EMAIL={OWNER_EMAIL}\n")
        collection = root / "data" / ".tunatale" / "tt_collection.anki2"
        holder = sqlite3.connect(collection)
        holder.execute("BEGIN EXCLUSIVE")
        try:
            client = OwnerRecordingClient(collection)
            assert main(["delete-item", "ceb", "5"], client=client, root=root) == 1
        finally:
            holder.rollback()
            holder.close()
        err = capsys.readouterr().err
        assert "Traceback" not in err
        assert "sync" in err and "nothing was written" in err
        assert client.calls == []
        assert AnkiRunningError  # the type the lock probe raises

    def test_unknown_language_db_is_a_clean_refusal(self, tmp_path, capsys) -> None:
        root = _live_root(tmp_path, [(5, "banka", 1001)])
        (root / "live.env").write_text(f"OWNER_EMAIL={OWNER_EMAIL}\n")
        client = OwnerRecordingClient(root / "data" / ".tunatale" / "tt_collection.anki2")
        assert main(["delete-item", "xx", "5"], client=client, root=root) == 1
        assert "tunatale_xx.db" in capsys.readouterr().err


class OwnerRecordingClient(RecordingClient):
    def request(self, method: str, path: str, **_: object) -> dict:
        assert (method, path) == ("GET", "/api/auth/me")
        return {"email": OWNER_EMAIL}


class TestMainDeletePath:
    def test_main_runs_the_grave_path_under_the_live_root(self, tmp_path, capsys) -> None:
        root = _live_root(tmp_path, [(5, "banka", 1001)])
        (root / "live.env").write_text(f"OWNER_EMAIL={OWNER_EMAIL}\n")
        client = OwnerRecordingClient(root / "data" / ".tunatale" / "tt_collection.anki2")
        assert main(["delete-item", "ceb", "5"], client=client, root=root) == 0
        assert [c[0] for c in client.calls] == ["delete", "sync"]


class TestTls:
    """Review F4: verify the laptop's mkcert certificate instead of switching checks off."""

    def test_https_verifies_with_the_given_ca(self, tmp_path) -> None:
        client = LiveClient("https://localhost:8100", TOKEN, cafile=None)
        assert client._ssl.verify_mode == ssl.CERT_REQUIRED
        assert client._ssl.check_hostname is True

    def test_missing_ca_file_is_loud(self, tmp_path) -> None:
        with pytest.raises(LiveError, match="CA"):
            LiveClient("https://localhost:8100", TOKEN, cafile=str(tmp_path / "nope.pem"))


def _exe(directory: Path, name: str, body: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class TestWiring:
    def test_main_builds_its_client_from_the_keychain_and_mkcert(self, server, tmp_path, monkeypatch, capsys) -> None:
        """No injected client: the token comes from `security`, the CA from `mkcert -CAROOT`."""
        url, seen, responses = server
        bin_dir = tmp_path / "bin"
        _exe(bin_dir, "security", f"echo {TOKEN}")
        _exe(bin_dir, "mkcert", f"echo {tmp_path}")
        subprocess.run(  # a real CA file, as mkcert's would be; the http URL never uses it
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=tt-test",
                "-keyout",
                str(tmp_path / "rootCA-key.pem"),
                "-out",
                str(tmp_path / "rootCA.pem"),
            ],
            check=True,
            capture_output=True,
        )
        monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
        monkeypatch.delenv("TT_LIVE_CA", raising=False)
        monkeypatch.setenv("TT_LIVE_URL", url)
        responses[("GET", "/api/auth/me")] = (200, {"email": OWNER_EMAIL})
        (tmp_path / "live.env").write_text(f"export OWNER_EMAIL='{OWNER_EMAIL}'\n")
        assert main(["health"], root=tmp_path) == 0
        assert {s["cookie"] for s in seen} == {f"tt_session={TOKEN}"}
        assert json.loads(capsys.readouterr().out)["owner"] is True

    def test_ca_from_env_wins(self, monkeypatch) -> None:
        from scripts.tt_live import mkcert_ca

        monkeypatch.setenv("TT_LIVE_CA", "/x/rootCA.pem")
        assert mkcert_ca() == "/x/rootCA.pem"

    def test_no_mkcert_means_system_trust(self, tmp_path, monkeypatch) -> None:
        from scripts.tt_live import mkcert_ca

        monkeypatch.delenv("TT_LIVE_CA", raising=False)
        monkeypatch.setenv("PATH", str(tmp_path))
        assert mkcert_ca() is None

    def test_no_live_env_is_a_refusal(self, server, tmp_path, capsys) -> None:
        url, _, _ = server
        assert main(["peer-sync", "ceb"], client=LiveClient(url, TOKEN), root=tmp_path) == 1
        assert "OWNER_EMAIL" in capsys.readouterr().err

    def test_patch_of_a_missing_row(self, live_app, capsys) -> None:
        assert main(["patch-item", "no", "999", "--text", "x"], client=live_app["owner"], root=live_app["root"]) == 1
        assert "no item 999" in capsys.readouterr().err


class TestShimRunsTheLiveCheckout:
    """Owner 2026-12-10: the code that writes live data is the code the live instance runs."""

    SHIM = Path(__file__).resolve().parents[2] / "tt-live"

    def test_execs_the_live_checkouts_interpreter_in_its_backend(self, tmp_path) -> None:
        backend = tmp_path / "app" / "backend"
        _exe(backend / ".venv" / "bin", "python", 'echo "cwd=$(pwd) args=$*"')
        result = subprocess.run(
            [str(self.SHIM), "peer-sync", "ceb"],
            env={**os.environ, "TT_LIVE_ROOT": str(tmp_path)},
            capture_output=True,
            text=True,
            check=True,
        )
        assert result.stdout.strip() == f"cwd={backend.resolve()} args=-m scripts.tt_live peer-sync ceb"

    def test_no_live_checkout_is_loud(self, tmp_path) -> None:
        result = subprocess.run(
            [str(self.SHIM), "health"],
            env={**os.environ, "TT_LIVE_ROOT": str(tmp_path)},
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode != 0
        assert "switch.sh" in result.stderr


class RenderClient:
    """Answers /api/auth/me as the owner and the two render routes, recording each call."""

    def __init__(self, gemini_usd: float = 0.0004, new_clips: int = 4) -> None:
        self.calls: list[tuple[str, str, str | None, dict | None]] = []
        self._estimate = {
            "billable_chars": 0,
            "new_clips": new_clips,
            "cached_clips": 80,
            "gemini_usd": gemini_usd,
            "monthly_allowance": 500000,
        }

    def request(self, method: str, path: str, *, lang=None, body=None, timeout: float = 60) -> dict:
        if path == "/api/auth/me":
            return {"email": OWNER_EMAIL}
        self.calls.append((method, path, lang, body))
        if path == "/api/audio/render-estimate":
            return self._estimate
        assert path == "/api/audio/rerender", path
        assert timeout >= 600, "a render takes minutes; the default 60 s would abandon it mid-way"
        return {"audio_id": "a1", "lesson_id": body["lesson_id"], "sections": [], "cues": []}


class TestRerender:
    """``rerender`` prices first and refuses over the cap (AGENTS.md: price a render before running it)."""

    def _root(self, tmp_path: Path) -> Path:
        root = tmp_path / "live"
        root.mkdir()
        (root / "live.env").write_text(f"OWNER_EMAIL={OWNER_EMAIL}\n")
        return root

    def test_prices_then_renders_only_the_named_sections(self, tmp_path, capsys) -> None:
        client = RenderClient()
        argv = ["rerender", "ceb", "les-1", "--section", "key_phrases", "--max-usd", "0.01"]
        assert main(argv, client=client, root=self._root(tmp_path)) == 0
        body = {"lesson_id": "les-1", "section_types": ["key_phrases"]}
        assert client.calls == [
            ("POST", "/api/audio/render-estimate", "ceb", body),
            ("POST", "/api/audio/rerender", "ceb", body),
        ]
        out = capsys.readouterr().out
        assert '"gemini_usd": 0.0004' in out and '"audio_id": "a1"' in out

    def test_over_the_cap_is_refused_before_any_render(self, tmp_path, capsys) -> None:
        client = RenderClient(gemini_usd=0.02)
        argv = ["rerender", "ceb", "les-1", "--section", "key_phrases", "--max-usd", "0.01"]
        assert main(argv, client=client, root=self._root(tmp_path)) == 1
        assert [c[1] for c in client.calls] == ["/api/audio/render-estimate"]
        err = capsys.readouterr().err
        assert "0.02" in err and "0.01" in err and "nothing was rendered" in err

    def test_no_section_means_the_whole_lesson(self, tmp_path) -> None:
        client = RenderClient()
        assert main(["rerender", "ceb", "les-1", "--max-usd", "0.01"], client=client, root=self._root(tmp_path)) == 0
        assert all(c[3] == {"lesson_id": "les-1", "section_types": None} for c in client.calls)

    def test_the_cap_is_required(self, tmp_path) -> None:
        with pytest.raises(SystemExit):
            main(["rerender", "ceb", "les-1"], client=RenderClient(), root=self._root(tmp_path))

    def test_render_estimate_alone_never_renders(self, tmp_path, capsys) -> None:
        client = RenderClient()
        argv = ["render-estimate", "ceb", "les-1", "--section", "key_phrases", "--section", "dialogue"]
        assert main(argv, client=client, root=self._root(tmp_path)) == 0
        assert client.calls == [
            (
                "POST",
                "/api/audio/render-estimate",
                "ceb",
                {"lesson_id": "les-1", "section_types": ["key_phrases", "dialogue"]},
            )
        ]
        assert '"new_clips": 4' in capsys.readouterr().out


class TestCheckTakes:
    _CHECK = ("POST", "/api/admin/unchecked-takes/check")

    @staticmethod
    def _report(**kw) -> dict:
        base = {"listed": 0, "waiting": 1, "passed": 1, "gone": 0, "unheard": 0, "failed": [], "max_usd": 0.0}
        return base | {"cards": 0, "languages": [], "lessons": [], "lessons_not_rendered": []} | kw

    def _run(self, server, report: dict, **kw):
        url, seen, responses = server
        responses[self._CHECK] = (200, report)
        lines: list[str] = []
        ok = check_takes(LiveClient(url, TOKEN), out=lines.append, **({"max_usd": 0.0, "since": None} | kw))
        return ok, lines, seen

    def test_all_good_draws_and_syncs_nothing(self, server) -> None:
        ok, lines, seen = self._run(server, self._report())
        assert ok and len(lines) == 1
        assert [(s["path"], s["body"]) for s in seen] == [(self._CHECK[1], {"max_usd": 0.0})]

    def test_a_bad_take_is_named_with_the_command_that_pays_for_it(self, server) -> None:
        failed = [{"text": "kiri", "lesson": None, "failures": ["word"], "redrawn": False}]
        ok, lines, _ = self._run(server, self._report(failed=failed, max_usd=0.0021), since="2026-12-19T18:57:00Z")
        assert not ok
        assert "kiri" in lines[-1] and "at most $0.0021" in lines[-1] and "--max-usd 0.01" in lines[-1]

    def test_the_languages_changed_are_synced(self, server) -> None:
        failed = [{"text": "kiri", "lesson": None, "failures": ["word"], "redrawn": True}]
        ok, _, seen = self._run(server, self._report(failed=failed, max_usd=0.002, languages=["ceb"]), max_usd=0.01)
        assert ok
        assert [(s["path"], s["lang"]) for s in seen][1:] == [("/api/anki/peer-sync", "ceb")]

    def test_what_is_left_undone_is_said(self, server) -> None:
        failed = [{"text": "kiri", "lesson": None, "failures": ["word"], "redrawn": False}]
        report = self._report(failed=failed, max_usd=0.002, unheard=2, lessons_not_rendered=["L"])
        ok, lines, _ = self._run(server, report, max_usd=0.01)
        assert not ok
        assert "2 take(s) could not be heard" in lines[1]
        assert "could not be drawn again: kiri" in lines[2]
        assert lines[3].endswith(": L")

    def test_the_command_exits_1_while_takes_wait(self, server, tmp_path, capsys) -> None:
        url, _, responses = server
        (tmp_path / "live.env").write_text("OWNER_EMAIL=o@example.com\n")
        responses[("GET", "/api/auth/me")] = (200, {"email": "o@example.com"})
        client = LiveClient(url, TOKEN)
        responses[self._CHECK] = (200, self._report(unheard=1))
        assert main(["check-takes"], client=client, root=tmp_path) == 1
        responses[self._CHECK] = (200, self._report())
        assert main(["check-takes", "--since", "2026-12-19T18:57:00Z"], client=client, root=tmp_path) == 0
