"""Reuse SQLite connections for the length of one request (tunatale-xnv9.15).

``SRSDatabase`` and ``ContentStore`` open a connection per call, which keeps every call's rules
simple but costs a connect, the pragmas, a re-read of the schema and a close each time: one
due-counts request opened 377, and that was 14-32% of the app's busy time.

Inside a :func:`connection_scope` a call borrows an idle connection instead, commits, and gives
it back. The rules a call relies on stay those of a connection of its own:

- **Its own while it runs.** An idle connection is lent to one call at a time, so two threads
  never share one, and a call made inside another gets a second.
- **Committed when it returns**, so its write is visible to everyone and its lock is released.
- **Dropped when it fails.** The connection is closed, not given back, and its half-finished
  write goes with it.

The scope belongs to a CONTEXT, not a thread: async requests take turns on one thread, and one
request's work moves to worker threads, which copy its context. Work that outlives the scope (a
background task) goes back to a connection per call.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from starlette.types import ASGIApp, Message, Receive, Scope, Send


class ConnectionScope:
    """The idle connections of one scope, by the store that opened them."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._idle: dict[object, list[sqlite3.Connection]] = {}
        self.open = True

    def take(self, store: object) -> sqlite3.Connection | None:
        """An idle connection of *store*'s, no longer idle; None when there is none."""
        with self._lock:
            idle = self._idle.get(store)
            return idle.pop() if idle else None

    def give_back(self, store: object, conn: sqlite3.Connection) -> None:
        """Keep *conn* for the next call, or close it when the scope has ended meanwhile."""
        with self._lock:
            if self.open:
                self._idle.setdefault(store, []).append(conn)
                return
        conn.close()

    def end(self) -> None:
        """Close the idle connections. One still lent closes when its call gives it back."""
        with self._lock:
            self.open = False
            idle, self._idle = self._idle, {}
        for conns in idle.values():
            for conn in conns:
                conn.close()


_current: ContextVar[ConnectionScope | None] = ContextVar("connection_scope", default=None)


@contextmanager
def connection_scope() -> Iterator[ConnectionScope]:
    """Reuse connections until the block ends. Inside an open scope, that one goes on."""
    outer = _current.get()
    if outer is not None and outer.open:
        yield outer
        return
    scope = ConnectionScope()
    token = _current.set(scope)
    try:
        yield scope
    finally:
        _current.reset(token)
        scope.end()


@contextmanager
def lent_connection(store: object, connect: Callable[[], sqlite3.Connection]) -> Iterator[sqlite3.Connection]:
    """One call's connection to *store*: an idle one of the current scope's, or a new one."""
    scope = _current.get()
    conn = (scope.take(store) if scope is not None else None) or connect()
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.close()
        raise
    if scope is None:
        conn.close()
    else:
        scope.give_back(store, conn)


class RequestConnections:
    """ASGI middleware: one connection scope per HTTP request, ended when its response starts.

    A handler has done its queries by then, and a lesson's audio can take minutes to send. A
    plain ASGI class, not ``@app.middleware``: it has to see the response start.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        with connection_scope() as connections:

            async def send_and_end(message: Message) -> None:
                if message["type"] == "http.response.start":
                    connections.end()
                await send(message)

            await self.app(scope, receive, send_and_end)
