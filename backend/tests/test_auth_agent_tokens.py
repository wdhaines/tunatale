"""The agent token: a long-lived OWNER session for the agent's tt-live wrapper (tunatale-v6ip).

Owner decision 2026-12-02 (E1): one labelled session for user 1, stored in the
macOS keychain and never printed, revocable and listable from the CLI.

Real ``auth.db`` under ``tmp_path`` throughout; the keychain is a plain fake
object handed to ``main()`` (the real one is driven against a fake ``security``
executable in ``TestSecurityKeychain``), so nothing patches ``app.*``.
"""

from __future__ import annotations

import io
import os
import sqlite3
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.auth.cli import AGENT_KEYCHAIN_SERVICE, KeychainError, SecurityKeychain, main
from app.auth.database import SCHEMA_VERSION, AuthDatabase
from app.auth.session import get_session_user
from app.config import settings

OWNER = "owner@example.com"
SECOND = "second@example.com"
PASSWORD = "correct horse battery staple"


@pytest.fixture
def db() -> AuthDatabase:
    return AuthDatabase(":memory:")


class TestAgentSessionsInTheStore:
    def test_agent_session_authenticates_as_its_user(self, db: AuthDatabase) -> None:
        user = db.create_user(OWNER, PASSWORD)
        token, session = db.create_agent_session(user.id, label="agent", ttl=timedelta(days=365))
        assert get_session_user(db, token) == user
        assert session.expires_at - session.created_at == timedelta(days=365)

    def test_listed_with_label_and_never_with_a_token(self, db: AuthDatabase) -> None:
        user = db.create_user(OWNER, PASSWORD)
        token, _ = db.create_agent_session(user.id, label="agent", ttl=timedelta(days=30))
        db.create_session(user.id)  # an ordinary login is not an agent token
        listed = db.list_agent_sessions()
        assert [(a.label, a.session.user_id) for a in listed] == [("agent", user.id)]
        assert token not in repr(listed)

    def test_minting_again_replaces_the_previous_token(self, db: AuthDatabase) -> None:
        """Rotation: one live token per label, so a lost one is killed by minting anew."""
        user = db.create_user(OWNER, PASSWORD)
        old, _ = db.create_agent_session(user.id, label="agent", ttl=timedelta(days=30))
        new, _ = db.create_agent_session(user.id, label="agent", ttl=timedelta(days=30))
        assert get_session_user(db, old) is None
        assert get_session_user(db, new) == user
        assert len(db.list_agent_sessions()) == 1

    def test_revoke_kills_only_that_label(self, db: AuthDatabase) -> None:
        user = db.create_user(OWNER, PASSWORD)
        agent, _ = db.create_agent_session(user.id, label="agent", ttl=timedelta(days=30))
        other, _ = db.create_agent_session(user.id, label="other", ttl=timedelta(days=30))
        login, _ = db.create_session(user.id)
        assert db.revoke_agent_sessions("agent") == 1
        assert get_session_user(db, agent) is None
        assert get_session_user(db, other) == user
        assert get_session_user(db, login) == user
        assert db.revoke_agent_sessions("agent") == 0

    def test_password_change_revokes_the_agent_token_too(self, db: AuthDatabase) -> None:
        """A password reset after a suspected leak must not leave a backdoor session."""
        user = db.create_user(OWNER, PASSWORD)
        token, _ = db.create_agent_session(user.id, label="agent", ttl=timedelta(days=30))
        db.set_password(user.id, "another long passphrase")
        assert get_session_user(db, token) is None
        assert db.list_agent_sessions() == []

    def test_expired_purge_drops_the_label_row(self, db: AuthDatabase) -> None:
        user = db.create_user(OWNER, PASSWORD)
        db.create_agent_session(user.id, label="agent", ttl=timedelta(days=1))
        assert db.purge_expired_sessions(now=datetime.now(UTC) + timedelta(days=2)) == 1
        assert db.list_agent_sessions() == []

    def test_schema_is_v4_and_opens_a_v3_file(self, tmp_path) -> None:
        """A pure addition: a v3 auth.db (the live one) opens and gains the table."""
        path = tmp_path / "auth.db"
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL,"
            " created_at TEXT NOT NULL, expires_at TEXT NOT NULL, last_seen_at TEXT NOT NULL)"
        )
        conn.execute("PRAGMA user_version = 3")
        conn.commit()
        conn.close()
        assert SCHEMA_VERSION == 4
        store = AuthDatabase(str(path))
        user = store.create_user(OWNER, PASSWORD)
        store.create_agent_session(user.id, label="agent", ttl=timedelta(days=1))
        assert len(store.list_agent_sessions()) == 1


class FakeKeychain:
    def __init__(self, *, fail: bool = False) -> None:
        self.items: dict[str, str] = {}
        self.fail = fail
        self.deleted: list[str] = []

    def store(self, account: str, secret: str) -> None:
        if self.fail:
            raise KeychainError("keychain locked")
        self.items[account] = secret

    def delete(self, account: str) -> bool:
        self.deleted.append(account)
        return self.items.pop(account, None) is not None


@pytest.fixture
def auth_path(tmp_path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "auth.db"
    monkeypatch.setattr(settings, "auth_database_url", f"sqlite:///{path}")
    monkeypatch.setattr(settings, "owner_email", "")
    return path


def run(argv: list[str], keychain: FakeKeychain) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, env={}, stdin=io.StringIO(""), out=out, err=err, keychain=keychain)
    return code, out.getvalue(), err.getvalue()


class TestCreateAgentTokenCommand:
    def test_stores_the_owner_token_in_the_keychain_and_never_prints_it(self, auth_path) -> None:
        store = AuthDatabase(str(auth_path))
        owner = store.create_user(OWNER, PASSWORD)
        store.create_user(SECOND, PASSWORD)
        keychain = FakeKeychain()
        code, out, err = run(["create-agent-token"], keychain)
        assert code == 0, err
        token = keychain.items["agent"]
        assert get_session_user(store, token) == owner
        assert token not in out + err
        assert f"user {owner.id} ({OWNER})" in out  # review F2: the mint names whose token it is
        assert AGENT_KEYCHAIN_SERVICE in out

    def test_owner_email_setting_picks_the_owner(self, auth_path, monkeypatch: pytest.MonkeyPatch) -> None:
        store = AuthDatabase(str(auth_path))
        store.create_user(OWNER, PASSWORD)
        second = store.create_user(SECOND, PASSWORD)
        monkeypatch.setattr(settings, "owner_email", SECOND)
        keychain = FakeKeychain()
        assert run(["create-agent-token"], keychain)[0] == 0
        assert get_session_user(store, keychain.items["agent"]) == second

    def test_no_owner_fails_and_mints_nothing(self, auth_path) -> None:
        keychain = FakeKeychain()
        code, _, err = run(["create-agent-token"], keychain)
        assert code == 1
        assert "no owner" in err
        assert keychain.items == {}

    def test_keychain_failure_revokes_the_minted_session(self, auth_path) -> None:
        """A token nobody can read must not stay valid in the store."""
        store = AuthDatabase(str(auth_path))
        store.create_user(OWNER, PASSWORD)
        code, _, err = run(["create-agent-token"], FakeKeychain(fail=True))
        assert code == 1
        assert "keychain locked" in err
        assert store.list_agent_sessions() == []

    def test_ttl_days_and_label(self, auth_path) -> None:
        store = AuthDatabase(str(auth_path))
        store.create_user(OWNER, PASSWORD)
        keychain = FakeKeychain()
        assert run(["create-agent-token", "--label", "bot", "--ttl-days", "10"], keychain)[0] == 0
        [listed] = store.list_agent_sessions()
        assert listed.label == "bot"
        assert listed.session.expires_at - listed.session.created_at == timedelta(days=10)
        assert "bot" in keychain.items

    @pytest.mark.parametrize("label", ["two words", 'q"uote', "", "a;b"])
    def test_label_outside_the_token_charset_is_bad_input(self, auth_path, label: str) -> None:
        """Review F6: the label goes into the `security -i` line as the account."""
        AuthDatabase(str(auth_path)).create_user(OWNER, PASSWORD)
        keychain = FakeKeychain()
        with pytest.raises(SystemExit) as exc:
            run(["create-agent-token", "--label", label], keychain)
        assert exc.value.code == 2
        assert keychain.items == {}

    def test_ttl_days_below_one_is_bad_input(self, auth_path) -> None:
        AuthDatabase(str(auth_path)).create_user(OWNER, PASSWORD)
        assert run(["create-agent-token", "--ttl-days", "0"], FakeKeychain())[0] == 2


class TestRevokeAndListCommands:
    def test_revoke_kills_the_session_and_the_keychain_item(self, auth_path) -> None:
        store = AuthDatabase(str(auth_path))
        store.create_user(OWNER, PASSWORD)
        keychain = FakeKeychain()
        run(["create-agent-token"], keychain)
        token = keychain.items["agent"]
        code, out, _ = run(["revoke-agent-token"], keychain)
        assert code == 0
        assert get_session_user(store, token) is None
        assert keychain.items == {}
        assert "revoked 1" in out

    def test_revoke_with_nothing_to_revoke_still_clears_the_keychain(self, auth_path) -> None:
        keychain = FakeKeychain()
        keychain.items["agent"] = "stale"
        code, out, _ = run(["revoke-agent-token"], keychain)
        assert code == 0
        assert "revoked 0" in out
        assert keychain.deleted == ["agent"]

    def test_list_shows_label_user_and_expiry(self, auth_path) -> None:
        store = AuthDatabase(str(auth_path))
        owner = store.create_user(OWNER, PASSWORD)
        keychain = FakeKeychain()
        run(["create-agent-token"], keychain)
        code, out, _ = run(["list-agent-tokens"], keychain)
        assert code == 0
        assert out.startswith(f"agent\t{owner.id}\t{OWNER}\t")
        assert keychain.items["agent"] not in out

    def test_list_empty(self, auth_path) -> None:
        assert run(["list-agent-tokens"], FakeKeychain())[1] == "no agent tokens\n"


def _fake_security(tmp_path, *, exit_code: int = 0) -> tuple[str, str]:
    """An executable standing in for /usr/bin/security: logs argv and stdin."""
    log = tmp_path / "security.log"
    script = tmp_path / "security"
    script.write_text(f'#!/bin/sh\necho "ARGV $*" >> {log}\ncat >> {log}\nexit {exit_code}\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script), str(log)


class TestSecurityKeychain:
    def test_store_sends_the_secret_on_stdin_never_argv(self, tmp_path) -> None:
        """argv is world-readable in ps; the secret goes through `security -i`'s stdin."""
        binary, log = _fake_security(tmp_path)
        SecurityKeychain(binary).store("agent", "-tok_EN")
        text = Path(log).read_text()
        argv_lines = [line for line in text.splitlines() if line.startswith("ARGV")]
        assert argv_lines == ["ARGV -i"]
        assert f'add-generic-password -U -s {AGENT_KEYCHAIN_SERVICE} -a agent -w "-tok_EN"' in text

    def test_store_failure_raises(self, tmp_path) -> None:
        binary, _ = _fake_security(tmp_path, exit_code=1)
        with pytest.raises(KeychainError):
            SecurityKeychain(binary).store("agent", "tok")

    def test_store_refuses_a_secret_that_would_break_the_quoting(self, tmp_path) -> None:
        binary, log = _fake_security(tmp_path)
        with pytest.raises(KeychainError):
            SecurityKeychain(binary).store("agent", 'a" -A')
        assert not os.path.exists(log)

    def test_store_refuses_an_account_that_would_break_the_line(self, tmp_path) -> None:
        binary, log = _fake_security(tmp_path)
        with pytest.raises(KeychainError):
            SecurityKeychain(binary).store("a b", "tok")
        assert not os.path.exists(log)

    def test_delete_reports_whether_an_item_went(self, tmp_path) -> None:
        binary, log = _fake_security(tmp_path)
        assert SecurityKeychain(binary).delete("agent") is True
        assert f"ARGV delete-generic-password -s {AGENT_KEYCHAIN_SERVICE} -a agent" in Path(log).read_text()

    def test_delete_of_a_missing_item_is_false(self, tmp_path) -> None:
        binary, _ = _fake_security(tmp_path, exit_code=44)  # errSecItemNotFound
        assert SecurityKeychain(binary).delete("agent") is False
