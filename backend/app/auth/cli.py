"""Account management from the command line.

There is deliberately **no self-serve signup**: every account comes into
existence either because an operator ran ``create-user`` here — including the
first one, on a freshly deployed box — or because someone redeemed an
admin-minted invite from ``create-invite``. See ``docs/deployment.md`` §
"Creating the first account" for the exact ``docker compose exec`` invocation.

    uv run python -m app.auth.cli create-user alice@example.com
    uv run python -m app.auth.cli create-invite
    uv run python -m app.auth.cli set-password alice@example.com
    uv run python -m app.auth.cli list-users
    uv run python -m app.auth.cli deactivate-user alice@example.com
    uv run python -m app.auth.cli create-agent-token      # owner session -> macOS keychain
    uv run python -m app.auth.cli list-agent-tokens
    uv run python -m app.auth.cli revoke-agent-token

The agent token (tunatale-v6ip, owner decision 2026-12-02) is a long-lived
session for the deployment's OWNER, labelled ``agent``. It goes straight into
the macOS keychain (service ``tunatale-agent``, account = the label) and is
never printed; ``tt-live`` is its only reader. Minting again replaces it, and a
password change or deactivation revokes it like any other session.

⚠️ **There is no ``--password`` flag, and adding one would be a security bug.**
A password in argv is visible in shell history, in ``ps`` output to every user
on the box, and in any process-accounting log. The only two sources are stdin
and the ``TT_AUTH_PASSWORD`` environment variable:

    read -rs NEW_PASSWORD                       # prompts, does not echo
    printf '%s\n' "$NEW_PASSWORD" | uv run python -m app.auth.cli create-user alice@example.com
    TT_AUTH_PASSWORD="$NEW_PASSWORD" uv run python -m app.auth.cli create-user alice@example.com

The examples read a shell variable rather than showing a literal on purpose: a
runbook that prints ``TT_AUTH_PASSWORD=hunter2`` invites the reader to paste a
real password into the exact shell history this module exists to keep it out
of. (It also trips secret scanners, which is the cheap half of the reason.)

An interactive terminal is prompted via ``getpass``, which does not echo.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from datetime import timedelta
from typing import Protocol, TextIO

from app.auth.database import AuthDatabase, EmailExistsError, NoAccountsError
from app.config import settings
from app.storage.user_dbs import owner_user_id

#: Environment variable read as the password when set and non-empty.
PASSWORD_ENV = "TT_AUTH_PASSWORD"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BAD_INPUT = 2


#: Keychain service the agent token is stored under; the account is its label.
AGENT_KEYCHAIN_SERVICE = "tunatale-agent"
AGENT_LABEL = "agent"
AGENT_TTL_DAYS = 365

# What may go unquoted into the `security -i` line: the token alphabet
# (URL-safe base64). Labels are held to it too (review F6, 2026-12-10).
_SAFE_WORD = re.compile(r"[A-Za-z0-9_-]+")


def agent_label(value: str) -> str:
    """argparse type for --label: refuse what could break the keychain command."""
    if not _SAFE_WORD.fullmatch(value):
        raise argparse.ArgumentTypeError("a label is letters, digits, '_' and '-' only")
    return value


class InputError(Exception):
    """The operator gave us something unusable — reported, never traced."""


class KeychainError(Exception):
    """The keychain refused a write."""


class Keychain(Protocol):
    def store(self, account: str, secret: str) -> None: ...

    def delete(self, account: str) -> bool: ...


class SecurityKeychain:
    """The macOS login keychain through ``security(1)``.

    The secret goes on ``security -i``'s STDIN, never in argv: argv is
    readable by every process on the machine through ``ps`` for as long as the
    command runs, which is the leak the password commands above avoid too.
    """

    def __init__(self, binary: str = "security") -> None:
        self._binary = binary

    def store(self, account: str, secret: str) -> None:
        # A quote or whitespace would end the word and let the rest be read as
        # more options. Tokens are URL-safe base64 and labels are checked at
        # parse time, so this never fires on a real one; it is here so a future
        # caller cannot inject.
        if not (_SAFE_WORD.fullmatch(secret) and _SAFE_WORD.fullmatch(account)):
            raise KeychainError("account or secret has characters the keychain command cannot carry")
        command = f'add-generic-password -U -s {AGENT_KEYCHAIN_SERVICE} -a {account} -w "{secret}"\n'
        result = subprocess.run([self._binary, "-i"], input=command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise KeychainError(f"security exited {result.returncode}")

    def delete(self, account: str) -> bool:
        result = subprocess.run(
            [self._binary, "delete-generic-password", "-s", AGENT_KEYCHAIN_SERVICE, "-a", account],
            capture_output=True,
            check=False,
        )
        return result.returncode == 0  # 44 = errSecItemNotFound: nothing to remove


def read_password(env: Mapping[str, str], stdin: TextIO) -> str:
    """Obtain a password from the environment, a pipe, or an interactive prompt.

    Never from argv — see this module's docstring. The precedence is
    environment first so that an automated deploy can supply one without a
    pipe, then the tty prompt, then a piped line.
    """
    from_env = env.get(PASSWORD_ENV)
    if from_env:
        return from_env
    if stdin.isatty():
        return getpass.getpass("Password: ")
    password = stdin.readline().rstrip("\n")
    if not password:
        raise InputError(f"no password supplied — pipe one on stdin or set {PASSWORD_ENV}")
    return password


def _open_db() -> AuthDatabase:
    return AuthDatabase(settings.auth_database_url)


def _cmd_create_user(args: argparse.Namespace, env: Mapping[str, str], stdin: TextIO, out: TextIO) -> int:
    """Create an account. Refuses to touch an email that already exists.

    The refusal matters more than it looks: the obvious alternative — an
    upsert — turns a typo'd ``create-user`` on an existing address into a
    silent password reset for that account, which is an account takeover
    wearing a convenience feature's clothes.
    """
    password = read_password(env, stdin)
    db = _open_db()
    try:
        user = db.create_user(args.email, password)
    except EmailExistsError:
        print(
            f"create-user: {args.email!r} already exists — use set-password to change its password",
            file=sys.stderr,
        )
        return EXIT_FAILED
    finally:
        db.close()
    print(f"created user {user.id}: {user.email}", file=out)
    return EXIT_OK


def _cmd_create_invite(args: argparse.Namespace, env: Mapping[str, str], stdin: TextIO, out: TextIO) -> int:
    """Mint a single-use invite and print its redeem link.

    The token goes in the URL FRAGMENT (``/invite#…``), never a query string: a
    fragment is not sent to the server, so it stays out of the reverse proxy's
    access log and out of any ``Referer``. Only its hash is stored, so a lost
    link cannot be recovered — mint a new one.
    """
    if args.ttl_days is not None and args.ttl_days < 1:
        raise InputError("--ttl-days must be at least 1")
    db = _open_db()
    try:
        ttl = timedelta(days=args.ttl_days) if args.ttl_days is not None else None
        token, invite = db.create_invite(ttl=ttl)
    except NoAccountsError:
        print(
            "create-invite: no accounts exist yet — run create-user first",
            file=sys.stderr,
        )
        return EXIT_FAILED
    finally:
        db.close()
    print(f"invite created; expires {invite.expires_at.isoformat()}", file=out)
    print(f"redeem at: /invite#{token}", file=out)
    return EXIT_OK


def _cmd_set_password(args: argparse.Namespace, env: Mapping[str, str], stdin: TextIO, out: TextIO) -> int:
    """Change an existing account's password, logging its sessions out.

    The session invalidation is ``AuthDatabase.set_password``'s doing, not
    this command's, and it is the point: changing a password because it may
    have leaked is useless if the sessions opened with it keep working.
    """
    password = read_password(env, stdin)
    db = _open_db()
    try:
        user = db.get_user_by_email(args.email)
        if user is None:
            print(f"set-password: no user with email {args.email!r}", file=sys.stderr)
            return EXIT_FAILED
        db.set_password(user.id, password)
    finally:
        db.close()
    print(f"password updated for {user.email}; existing sessions were revoked", file=out)
    return EXIT_OK


def _cmd_list_users(args: argparse.Namespace, env: Mapping[str, str], stdin: TextIO, out: TextIO) -> int:
    """List accounts. Never prints a password hash."""
    db = _open_db()
    try:
        users = db.list_users()
    finally:
        db.close()
    if not users:
        print("no users", file=out)
        return EXIT_OK
    for user in users:
        state = "active" if user.is_active else "INACTIVE"
        print(f"{user.id}\t{user.email}\t{state}\t{user.created_at.isoformat()}", file=out)
    return EXIT_OK


def _cmd_deactivate_user(args: argparse.Namespace, env: Mapping[str, str], stdin: TextIO, out: TextIO) -> int:
    """Deactivate an account and revoke its sessions.

    Deactivation rather than deletion: the account's sessions and its identity
    stay referenceable, and there is no cascade to reason about. Reactivating
    is ``set_active(True)``, which this CLI deliberately does not expose —
    re-enabling an account someone disabled should take more thought than
    retrieving a command from shell history.
    """
    db = _open_db()
    try:
        user = db.get_user_by_email(args.email)
        if user is None:
            print(f"deactivate-user: no user with email {args.email!r}", file=sys.stderr)
            return EXIT_FAILED
        db.set_active(user.id, False)
    finally:
        db.close()
    print(f"deactivated {user.email}; its sessions were revoked", file=out)
    return EXIT_OK


def _cmd_create_agent_token(args: argparse.Namespace, env: Mapping[str, str], stdin: TextIO, out: TextIO) -> int:
    """Mint the owner's agent token into the keychain. Never prints it.

    If the keychain write fails the new session is revoked at once: a valid
    token that nothing can read is a credential with no owner.
    """
    if args.ttl_days < 1:
        raise InputError("--ttl-days must be at least 1")
    db = _open_db()
    try:
        user_id = owner_user_id(db, settings.owner_email)
        user = None if user_id is None else db.get_user_by_id(user_id)
        if user is None:
            print("create-agent-token: no owner account (see OWNER_EMAIL)", file=args.err)
            return EXIT_FAILED
        token, session = db.create_agent_session(user.id, label=args.label, ttl=timedelta(days=args.ttl_days))
        try:
            args.keychain.store(args.label, token)
        except KeychainError as exc:
            db.revoke_agent_sessions(args.label)
            print(f"create-agent-token: keychain write failed ({exc}); the token was revoked", file=args.err)
            return EXIT_FAILED
    finally:
        db.close()
    print(
        f"agent token {args.label!r} for user {user.id} ({user.email}) stored in keychain service "
        f"{AGENT_KEYCHAIN_SERVICE}; expires {session.expires_at.isoformat()}",
        file=out,
    )
    return EXIT_OK


def _cmd_revoke_agent_token(args: argparse.Namespace, env: Mapping[str, str], stdin: TextIO, out: TextIO) -> int:
    """Revoke the labelled sessions and drop the keychain item."""
    db = _open_db()
    try:
        count = db.revoke_agent_sessions(args.label)
    finally:
        db.close()
    removed = args.keychain.delete(args.label)
    print(f"revoked {count} session(s) labelled {args.label!r}; keychain item removed: {removed}", file=out)
    return EXIT_OK


def _cmd_list_agent_tokens(args: argparse.Namespace, env: Mapping[str, str], stdin: TextIO, out: TextIO) -> int:
    """List agent tokens: label, user, email, created, expires. Never a token."""
    db = _open_db()
    try:
        agents = db.list_agent_sessions()
        emails = {u.id: u.email for u in db.list_users()}
    finally:
        db.close()
    if not agents:
        print("no agent tokens", file=out)
        return EXIT_OK
    for agent in agents:
        s = agent.session
        print(
            f"{agent.label}\t{s.user_id}\t{emails.get(s.user_id, '?')}\t"
            f"{s.created_at.isoformat()}\t{s.expires_at.isoformat()}",
            file=out,
        )
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.auth.cli",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create-user", help="create an account (password from stdin or $TT_AUTH_PASSWORD)")
    p_create.add_argument("email")
    p_create.set_defaults(handler=_cmd_create_user)

    p_invite = sub.add_parser("create-invite", help="mint a single-use invite link")
    p_invite.add_argument(
        "--ttl-days", type=int, default=None, help="days until the invite expires (default: the setting)"
    )
    p_invite.set_defaults(handler=_cmd_create_invite)

    p_set = sub.add_parser("set-password", help="change a password and revoke that account's sessions")
    p_set.add_argument("email")
    p_set.set_defaults(handler=_cmd_set_password)

    p_list = sub.add_parser("list-users", help="list accounts")
    p_list.set_defaults(handler=_cmd_list_users)

    p_deactivate = sub.add_parser("deactivate-user", help="deactivate an account and revoke its sessions")
    p_deactivate.add_argument("email")
    p_deactivate.set_defaults(handler=_cmd_deactivate_user)

    p_agent = sub.add_parser("create-agent-token", help="mint the owner's agent token into the macOS keychain")
    p_agent.add_argument("--label", type=agent_label, default=AGENT_LABEL)
    p_agent.add_argument("--ttl-days", type=int, default=AGENT_TTL_DAYS)
    p_agent.set_defaults(handler=_cmd_create_agent_token)

    p_revoke = sub.add_parser("revoke-agent-token", help="revoke the agent token and drop its keychain item")
    p_revoke.add_argument("--label", type=agent_label, default=AGENT_LABEL)
    p_revoke.set_defaults(handler=_cmd_revoke_agent_token)

    p_agents = sub.add_parser("list-agent-tokens", help="list agent tokens (never prints one)")
    p_agents.set_defaults(handler=_cmd_list_agent_tokens)

    return parser


def main(
    argv: list[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    stdin: TextIO | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
    keychain: Keychain | None = None,
) -> int:
    """Entry point. ``env``/``stdin``/``out``/``err``/``keychain`` are injectable so tests need no mocks."""
    args = build_parser().parse_args(argv)
    args.err = err or sys.stderr
    args.keychain = keychain or SecurityKeychain()
    try:
        return args.handler(
            args, os.environ if env is None else env, sys.stdin if stdin is None else stdin, out or sys.stdout
        )
    except InputError as exc:
        print(f"{args.command}: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT


if __name__ == "__main__":  # pragma: no cover - CLI entry guard
    sys.exit(main())
