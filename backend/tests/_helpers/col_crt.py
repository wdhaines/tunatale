"""The ``col.crt`` a test hands ``AnkiSync`` (tunatale-oksv).

``AnkiSync`` requires the collection's crt, as ``sync.py::main`` always passes
it. A test that builds the engine over a real collection passes that
collection's own crt (:func:`col_crt_of`); a test over a fake reader, which has
no collection, passes :func:`local_col_crt`, the shape a real Anki collection's
crt has: 04:00 local time on its creation date.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime


def local_col_crt() -> int:
    """04:00 local on 2024-01-01, read in the process zone at call time.

    A real collection's crt sits on its creation date at the local rollover hour.
    Evaluated per call, not at import, so a test that pins a timezone first gets
    the crt that zone's collection would have.
    """
    return int(datetime(2024, 1, 1, 4, 0).astimezone().timestamp())


def col_crt_of(conn: sqlite3.Connection) -> int:
    """The crt stored in the collection *conn* opens."""
    return conn.execute("SELECT crt FROM col").fetchone()[0]
