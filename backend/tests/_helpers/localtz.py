"""Pin the process-local timezone for a block of test code.

Anki's study-day index is a **local wall-clock** quantity: ``col.sched.today``
counts local calendar dates and rolls over at 4 AM local (see
``app.srs.anki_mirror.protobuf_wire.anki_today_col_day``). So any test asserting
an absolute day index — or an ``elapsed_days`` derived from one — is only
meaningful once it says which zone it means. Pinning is *declaring* the zone,
which is the opposite of the wall-clock assumption CI's ``backend`` (at UTC+3) and
``backend-hostile-hour`` exist to catch.

``TZ`` is set in the environment (not just in a ``tzinfo`` object) because
``datetime.astimezone()`` with no argument consults the C library's zone, and
because ``run_oracle`` spawns Anki in a subprocess that must agree with us about
what day it is.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime


def timezone_with_local_hour(hour: int, now: datetime | None = None) -> str:
    """Name an ``Etc/GMT`` zone whose LOCAL clock is inside *hour* right now.

    Lets a test sit in a wall-clock band deterministically instead of waiting for
    the machine's clock to wander into it — the same trick CI's
    ``.github/actions/hostile-hour-tz`` uses for the 04:00 rollover, which
    existed for a year as the only defence and was never pointed at the Anki
    parity suite (see that action for the 1-run-in-598 measurement).

    ⚠️ ``Etc/GMT`` signs are INVERTED versus the offset they name: ``Etc/GMT-3``
    is UTC+3. The assertion below is what proves the sign was applied the right
    way round rather than producing a plausible zone in the wrong direction.
    """
    utc_hour = (now or datetime.now(UTC)).hour
    offset = (hour - utc_hour) % 24
    if offset > 14:  # Etc/GMT tops out at +14/-12; fold to the negative side
        offset -= 24
    name = f"Etc/GMT-{offset}" if offset >= 0 else f"Etc/GMT+{-offset}"
    with local_timezone(name):
        resolved = datetime.now().hour
    if resolved != hour:  # pragma: no cover - guards a sign error, not a branch
        raise AssertionError(f"{name} gives local hour {resolved}, wanted {hour} — the probe is broken, not the suite")
    return name


def timezone_seconds_before_rollover(lead: int, now: datetime | None = None) -> str:
    """Name a POSIX zone whose LOCAL clock reads ``04:00 - lead`` seconds at *now*.

    ``Etc/GMT`` only spans whole hours, and the band a sub-day step lives in is
    narrower than that: a 1-minute step is day-level from 03:59 local, so a band
    sample needs second resolution. The offset is folded into [-10 h, +14 h] the
    same way :func:`timezone_with_local_hour` folds it, and the assertion below is
    what proves the C library read the POSIX sign the way round we meant rather
    than producing a plausible zone for the wrong instant.

    *now* is an aware UTC instant (the default). The shipped user is
    ``tests/_helpers/rollover_band.py``, which places each test 30 s before the
    rollover.
    """
    now = now or datetime.now(UTC)
    want = (4 * 3600 - lead) % 86400
    seconds_of_day = now.hour * 3600 + now.minute * 60 + now.second
    delta = (want - seconds_of_day) % 86400
    if delta > 14 * 3600:  # POSIX offsets top out at +14/-12; fold to the negative side
        delta -= 86400
    sign, posix = ("+", "-") if delta >= 0 else ("-", "+")
    hours, remainder = divmod(abs(delta), 3600)
    minutes, seconds = divmod(remainder, 60)
    name = f"<{sign}{hours:02d}{minutes:02d}{seconds:02d}>{posix}{hours:02d}:{minutes:02d}:{seconds:02d}"
    with local_timezone(name):
        resolved = datetime.fromtimestamp(now.timestamp())
    resolved_seconds = resolved.hour * 3600 + resolved.minute * 60 + resolved.second
    assert resolved_seconds == want, (
        f"{name} gives a local clock of {resolved:%H:%M:%S}, wanted {want // 3600:02d}:"
        f"{want % 3600 // 60:02d}:{want % 60:02d} — the probe is broken, not the suite"
    )
    return name


@contextmanager
def local_timezone(name: str) -> Iterator[None]:
    """Run the block with ``TZ=name`` applied to both this process and children."""
    previous = os.environ.get("TZ")
    os.environ["TZ"] = name
    time.tzset()
    try:
        yield
    finally:
        if previous is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = previous
        time.tzset()
