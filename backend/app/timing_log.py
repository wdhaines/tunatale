"""How long each API request took, and how long the learner waited after a tap (tunatale-xnv9.7).

WHY. Timing one slow lesson open on the box took a per-second recorder and the access log
side by side: the access log has no durations, and nothing said when the learner tapped
(owner 2026-12-19: "the logs should show taps").

One file, two kinds of line, joined by the tap's id, which the client sends as ``X-TT-Tap``
on the requests a tap caused::

    <end time> REQ <tap or -> GET /api/story/{lesson_id} 200 900ms lang=ceb user=1
    <tap time> TAP <tap> open / /c/[curriculumId] 3120ms requests=4 end=done \
        freeze=206 pointer=coarse lang=ceb user=1

``freeze`` is the longest the page stood still during the wait (tunatale-xnv9.22): with it the
speed test's idea of a phone can be checked against the learner's own. ``python -m app.timing_log`` prints the slowest taps, each split into server and the rest
(network, and the phone's own work).

⚠️ NO LEARNER TEXT. A request is its route TEMPLATE, never a path or a query; a request no
route matched is ``-``. A tap names SvelteKit route ids, checked by ``TapTiming``.

Like ``action_log``: no ``settings`` import at module level, no side effects on import.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

TAP_HEADER = "x-tt-tap"
TAP_ID = r"[a-z0-9]{1,16}"
#: The newest lines are kept, up to this many bytes, with the ones before them in ``<name>.1``.
MAX_BYTES = 5_000_000
#: The container's own poll, and the send this log is filled by.
_NOT_TIMED = frozenset({"/api/health", "/api/tap-log"})

_REQ = re.compile(r"(\S+) REQ (\S+) (\S+ \S+) (\d{3}) (\d+)ms ")
_TAP = re.compile(
    r"(\S+) TAP (\S+) (\S+) (\S+) (\S+) (\d+)ms requests=(\d+) end=(\S+) (?:freeze=(\d+|-) pointer=(\S+) )?"
)


def is_timed(path: str) -> bool:
    return path.startswith("/api/") and path not in _NOT_TIMED


def _who(language: str | None, user_id: int | None) -> str:
    # A signed-out request's language is its header as sent, so only a code is written.
    code = language if language and re.fullmatch(r"[a-z]{2,3}", language) else "-"
    return f"lang={code} user={'-' if user_id is None else user_id}"


def request_line(
    *,
    when: datetime,
    tap: str | None,
    method: str,
    route: str | None,
    status: int,
    ms: int,
    language: str | None,
    user_id: int | None,
) -> str:
    tap_id = tap if tap and re.fullmatch(TAP_ID, tap) else "-"
    stamp = when.isoformat(timespec="milliseconds")
    return f"{stamp} REQ {tap_id} {method} {route or '-'} {status} {ms}ms {_who(language, user_id)}"


def tap_line(
    *,
    when: datetime,
    tap: str,
    action: str,
    screen: str,
    to: str,
    ms: int,
    requests: int,
    end: str,
    freeze: int | None,
    coarse: bool | None,
    language: str | None,
    user_id: int | None,
) -> str:
    stamp = when.isoformat(timespec="milliseconds")
    device = (
        ""
        if coarse is None
        else f"freeze={'-' if freeze is None else freeze} pointer={'coarse' if coarse else 'fine'} "
    )
    return (
        f"{stamp} TAP {tap} {action} {screen} {to or '-'} {ms}ms requests={requests} end={end} {device}"
        f"{_who(language, user_id)}"
    )


def _rotated(path: Path) -> Path:
    return path.with_name(f"{path.name}.1")


def append(path: Path, lines: Sequence[str]) -> None:
    """Append *lines*, first moving a full file aside. Creates the parent directory if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size >= MAX_BYTES:
        path.replace(_rotated(path))
    with path.open("a", encoding="utf-8") as fh:
        fh.writelines(f"{line}\n" for line in lines)


class TapWait(NamedTuple):
    """One tap, its wait, and the part of it the server was working."""

    when: datetime
    action: str
    screen: str
    to: str
    ms: int
    requests: int
    end: str
    server_ms: int
    slowest: str
    freeze: int | None
    pointer: str


def _covered_ms(spans: Iterable[tuple[float, float]]) -> int:
    """The time covered by *spans* (start, end in seconds), overlaps counted once."""
    total, reached = 0.0, float("-inf")
    for start, end in sorted(spans):
        total += max(0.0, end - max(start, reached))
        reached = max(reached, end)
    return round(total * 1000)


def _parse(paths: Iterable[Path]) -> tuple[list[re.Match], dict[str, list[tuple[float, int, str]]], int]:
    """The taps, each tap id's requests as (end, ms, route), and how many lines were not understood."""
    taps, requests, unread = [], {}, 0
    for path in paths:
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            req, tap = _REQ.match(line), _TAP.match(line)
            try:
                when = datetime.fromisoformat(line.split(" ", 1)[0])
            except ValueError:
                when = None
            if when is None or not (req or tap):
                unread += 1
            elif tap:
                taps.append(tap)
            else:
                requests.setdefault(req[2], []).append((when.timestamp(), int(req[5]), req[3]))
    return taps, requests, unread


def _waits(path: Path) -> tuple[list[TapWait], int]:
    taps, requests, unread = _parse([_rotated(path), path])
    out = []
    for tap in taps:
        mine = requests.get(tap[2], [])
        slowest = max(mine, key=lambda r: r[1], default=None)
        out.append(
            TapWait(
                when=datetime.fromisoformat(tap[1]),
                action=tap[3],
                screen=tap[4],
                to=tap[5],
                ms=int(tap[6]),
                requests=int(tap[7]),
                end=tap[8],
                server_ms=_covered_ms((end - ms / 1000, end) for end, ms, _ in mine),
                slowest=f"{slowest[2]} {slowest[1]}ms" if slowest else "-",
                freeze=None if tap[9] in (None, "-") else int(tap[9]),
                pointer=tap[10] or "-",
            )
        )
    return out, unread


def read_taps(path: Path) -> list[TapWait]:
    """Every tap in *path* and the file before it, in the order written."""
    return _waits(path)[0]


def main(argv: list[str] | None = None) -> int:
    """Print the 30 slowest taps; ``argv[0]`` overrides the configured path."""
    if argv:
        path = Path(argv[0])
    else:
        from app.config import settings

        path = settings.timing_log
    waits, unread = _waits(path)
    for w in sorted(waits, key=lambda w: w.ms, reverse=True)[:30]:
        where = w.screen if w.to == "-" else f"{w.screen} -> {w.to}"
        rest = max(0, w.ms - w.server_ms)
        device = "" if w.freeze is None else f"  freeze={w.freeze} pointer={w.pointer}"
        print(
            f"{w.when.astimezone():%Y-%m-%d %H:%M:%S} {w.ms:>6} ms (server {w.server_ms}, rest {rest}) "
            f"{w.end} {w.action} {where}  requests={w.requests} slowest={w.slowest}{device}"
        )
    if unread:
        print(f"lines not understood: {unread}")
    return 0


def from_epoch_ms(at: int) -> datetime:
    """The phone's tap time as this machine's local time, with its offset."""
    return datetime.fromtimestamp(at / 1000, UTC).astimezone()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
