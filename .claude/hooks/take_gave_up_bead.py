#!/usr/bin/env python3
"""Fold Cebuano TTS gave-up warnings into one rolling bead at SessionStart.

Closing the bead is the owner's "handled" mark: only warning lines newer than its
closed_at count afterwards, so there is no cursor file to lose. The hook is
advisory — it prints at most one line and exits 0 on every path, including failure.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

LABEL = "take-gave-up"
COUNTED_TOKENS = ("TAKE_CHECK_GAVE_UP", "WORD_TAKE_GAVE_UP", "TAKE_UNRESOLVED")
# A failure that changes the meaning, never acceptable (owner, 2026-12-17): its rows lead.
# The names are app.audio.take_check.BLOCKING_CHECKS (a hook cannot import the app).
BLOCKING_CHECKS = ("word",)

_WORD_RE = re.compile(r"\s*(?P<literal>'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\")")
_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)")
_FAILURES_MARK = "kept the take that failed least: "
_CACHE_MARK = " — cached"

DESCRIPTION_INTRO = (
    "Fed by .claude/hooks/take_gave_up_bead.py from warnings.log. Close this bead when handled; "
    "later lines open a new one. Evict a clip with scripts/reroll_tts_clip.py."
)
TABLE_HEADER = "| word | times | last | failed checks |\n| --- | --- | --- | --- |"
TITLE_TEMPLATE = "Take checks gave up on {n} word(s){blocking} (rolling; close when handled)"
OUTPUT_TEMPLATE = "Take checks gave up on {n} word(s){blocking}: bd show {bead_id}  (close it when handled)"
BLOCKING_TEMPLATE = ", {n} BLOCKING (said as another word)"


class BDFailure(Exception):
    """A bd call failed; the first line of the reason is printed to the session."""


def _first_line(text):
    lines = str(text).splitlines()
    return lines[0] if lines else str(text)


def _log_path():
    override = os.environ.get("TT_WARNINGS_LOG")
    if override:
        return Path(override)
    return Path.home() / "TunaTaleLive" / "data" / ".tunatale" / "logs" / "warnings.log"


def _log_files(main_path):
    return [main_path] + [Path(f"{main_path}.{index}") for index in range(1, 4)]


def _checks_for(token, tail):
    if token == "WORD_TAKE_GAVE_UP":
        return {"pause"}
    if token == "TAKE_UNRESOLVED":
        return {"unresolved"}
    checks = set()
    if _FAILURES_MARK in tail:
        failures = tail.split(_FAILURES_MARK, 1)[1].split(_CACHE_MARK, 1)[0]
        for item in failures.split("; "):
            name = item.split(" (", 1)[0].strip()
            if name:
                checks.add(name)
    return checks


def parse_line(line):
    """Return (timestamp, word, checks) for a counted line, else None.

    The word is Python %r output, so it is parsed as a literal rather than by
    stripping quotes: a word containing an apostrophe is double-quoted by %r.
    An unparseable word still counts, under the literal name <unparsed>.
    """
    token = next((item for item in COUNTED_TOKENS if item in line), None)
    if token is None:
        return None
    timestamp_match = _TS_RE.match(line)
    timestamp = timestamp_match.group(1) if timestamp_match else ""
    tail = line.split(token, 1)[1]
    literal_match = _WORD_RE.match(tail)
    word = "<unparsed>"
    if literal_match:
        try:
            word = ast.literal_eval(literal_match.group("literal"))
        except (ValueError, SyntaxError):
            word = "<unparsed>"
    if not isinstance(word, str):
        word = "<unparsed>"
    return timestamp, word, _checks_for(token, tail)


def group_warnings(lines, cutoff=None):
    """Group counted lines by word, keeping the count, last timestamp and check union."""
    groups = {}
    for line in lines:
        parsed = parse_line(line)
        if parsed is None:
            continue
        timestamp, word, checks = parsed
        if cutoff and timestamp and timestamp <= cutoff:
            continue
        entry = groups.setdefault(word, {"count": 0, "last": "", "checks": set()})
        entry["count"] += 1
        if timestamp > entry["last"]:
            entry["last"] = timestamp
        entry["checks"].update(checks)
    return groups


def is_blocking(entry):
    return not entry["checks"].isdisjoint(BLOCKING_CHECKS)


def render_description(groups):
    """Render the one intro line and a markdown table of grouped words, blocking ones first, then by word."""
    rows = []
    for word in sorted(groups, key=lambda w: (not is_blocking(groups[w]), w)):
        entry = groups[word]
        mark = "**BLOCKING** " if is_blocking(entry) else ""
        rows.append(
            f"| {word} | {entry['count']} | {entry['last'][:10]} | {mark}{', '.join(sorted(entry['checks']))} |"
        )
    return DESCRIPTION_INTRO + "\n\n" + TABLE_HEADER + "\n" + "\n".join(rows)


def bd_call(args):
    try:
        proc = subprocess.run(["bd"] + args, capture_output=True, timeout=10)
    except Exception as exc:
        raise BDFailure(str(exc)) from exc
    if proc.returncode != 0:
        reason = proc.stderr.decode("utf-8", "replace").strip() or proc.stdout.decode("utf-8", "replace").strip()
        raise BDFailure(reason or f"exit {proc.returncode}")
    return proc.stdout.decode("utf-8", "replace")


def load_beads(label=LABEL):
    raw = bd_call(["list", "--all", "--limit", "0", "--label", label, "--json"]).strip()
    if not raw or raw == "null":
        return []
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise BDFailure(str(exc)) from exc
    if data is None:
        return []
    if not isinstance(data, list):
        raise BDFailure("bd list returned non-list JSON")
    return [bead for bead in data if isinstance(bead, dict)]


def create_bead(title, description, label=LABEL):
    raw = bd_call(["create", title, "-l", label, "-p", "2", "-d", description, "--json"])
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise BDFailure(str(exc)) from exc
    bead_id = data.get("id") if isinstance(data, dict) else None
    if not bead_id:
        raise BDFailure("bd create returned no id")
    return str(bead_id)


def update_bead(bead_id, title, description):
    bd_call(["update", bead_id, "--title", title, "-d", description])


def _closed_cutoff(beads):
    dates = [bead.get("closed_at") for bead in beads if bead.get("status") == "closed" and bead.get("closed_at")]
    return max(dates, default=None)


def open_bead(beads):
    return next((bead for bead in beads if bead.get("status") in ("open", "in_progress") and bead.get("id")), None)


def _run():
    main_path = _log_path()
    if not main_path.exists():
        print(f"take-gave-up: no warnings log at {main_path}")
        return 0

    lines = []
    for path in _log_files(main_path):
        if not path.exists():
            continue
        try:
            lines.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError as exc:
            print(f"take-gave-up: cannot read {path}: {exc}")
            return 0

    beads = load_beads()
    groups = group_warnings(lines, _closed_cutoff(beads))
    if not groups:
        return 0

    blocked = sum(is_blocking(entry) for entry in groups.values())
    blocking = BLOCKING_TEMPLATE.format(n=blocked) if blocked else ""
    title = TITLE_TEMPLATE.format(n=len(groups), blocking=blocking)
    description = render_description(groups)
    current = open_bead(beads)
    if current is None:
        bead_id = create_bead(title, description)
    else:
        bead_id = str(current["id"])
        if current.get("description") != description:
            update_bead(bead_id, title, description)
    print(OUTPUT_TEMPLATE.format(n=len(groups), blocking=blocking, bead_id=bead_id))
    return 0


def main() -> int:
    try:
        return _run()
    except BDFailure as exc:
        print(f"take-gave-up: bd failed: {_first_line(exc)}")
    except Exception as exc:
        print(f"take-gave-up: error: {exc!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
