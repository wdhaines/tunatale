"""Tests for the SessionStart hook that folds TTS gave-up warnings into one rolling bead.

The hook must be advisory in both directions: it never writes to the live backlog
in these tests, and in production it prints at most one line and always exits 0.
The fake `bd` below is the whole boundary — every call is recorded, so "no write"
is an assertion about argv, not about a log message that happened to be absent.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_HOOK = _REPO_ROOT / ".claude" / "hooks" / "take_gave_up_bead.py"
_EMITTER = _REPO_ROOT / "backend" / "app" / "audio" / "gemini_tts.py"

_TS = "2026-11-09T23:18:15Z"
_CHECKS = "consonant (scored -7.8); stress (expected KA, heard ON, -1.2)"
_INTRO = (
    "Fed by .claude/hooks/take_gave_up_bead.py from warnings.log. Close this bead "
    "when handled; later lines open a new one. Evict a clip with scripts/reroll_tts_clip.py."
)
_HEADER = "| word | times | last | failed checks |\n| --- | --- | --- | --- |"

_FAKE_BD = """#!/usr/bin/env python3
import json
import os
import sys

with open(os.environ["TT_FAKE_BD_CALLS"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")

if os.environ.get("TT_FAKE_BD_FAIL"):
    sys.stderr.write("fake bd broke\\n")
    sys.exit(1)

if sys.argv[1] == "list":
    with open(os.environ["TT_FAKE_BD_REPLY"], encoding="utf-8") as handle:
        sys.stdout.write(handle.read())
elif sys.argv[1] == "create":
    sys.stdout.write('{"id": "tunatale-fake1"}\\n')
"""


def _load_hook():
    spec = importlib.util.spec_from_file_location("take_gave_up_bead", _HOOK)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "bd"
    fake.write_text(_FAKE_BD)
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])

    calls = tmp_path / "bd-calls.jsonl"
    reply = tmp_path / "bd-reply.json"
    reply.write_text("null")
    monkeypatch.setenv("TT_FAKE_BD_CALLS", str(calls))
    monkeypatch.setenv("TT_FAKE_BD_REPLY", str(reply))
    monkeypatch.delenv("TT_FAKE_BD_FAIL", raising=False)

    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    log = log_dir / "warnings.log"
    log.write_text("")
    monkeypatch.setenv("TT_WARNINGS_LOG", str(log))
    return SimpleNamespace(module=_load_hook(), log=log, calls=calls, reply=reply)


def _calls(env):
    if not env.calls.exists():
        return []
    return [json.loads(line) for line in env.calls.read_text().splitlines()]


def _description(rows):
    return _INTRO + "\n\n" + _HEADER + "\n" + "\n".join(rows)


def _check_line(word="'dali'", checks=_CHECKS, ts=_TS):
    return (
        f"{ts} WARNING app.audio.gemini_tts: TAKE_CHECK_GAVE_UP {word}: 3 takes, every one failed; "
        f"kept the take that failed least: {checks} — cached as it is; "
        "evict it with scripts/reroll_tts_clip.py\n"
    )


def _pause_line(word="'gasolinahan'", ts=_TS):
    return (
        f"{ts} WARNING app.audio.gemini_tts: WORD_TAKE_GAVE_UP {word}: every one of 4 takes paused "
        "inside the word (0.31, 0.29, 0.40, 0.33 s, limit 0.25 s); kept the shortest. "
        "Evict it with scripts/reroll_tts_clip.py\n"
    )


def _created(env):
    calls = _calls(env)
    assert calls[0] == ["list", "--all", "--limit", "0", "--label", "take-gave-up", "--json"]
    assert calls[1][0] == "create"
    return calls[1]


def _option(args, flag):
    return args[args.index(flag) + 1]


# B1
def test_no_counted_lines_is_silent(env, capsys):
    env.log.write_text(f"{_TS} WARNING app.audio.gemini_tts: TAKE_CHECK_REROLL 'dali' failed []; drawing take 2\n")
    assert env.module.main() == 0
    assert capsys.readouterr().out == ""
    assert [call[0] for call in _calls(env)] == ["list"]


# B2
def test_one_gave_up_creates_rolling_bead(env, capsys):
    env.log.write_text(_check_line())
    assert env.module.main() == 0
    assert (
        capsys.readouterr().out == "Take checks gave up on 1 word(s): bd show tunatale-fake1  (close it when handled)\n"
    )
    create = _created(env)
    assert create[1] == "Take checks gave up on 1 word(s) (rolling; close when handled)"
    assert _option(create, "-l") == "take-gave-up"
    assert _option(create, "-p") == "2"
    assert _option(create, "-d") == _description(["| dali | 1 | 2026-11-09 | consonant, stress |"])
    assert create[-1] == "--json"


# B3
def test_repeats_group_by_word_with_union_of_checks(env, capsys):
    env.log.write_text(
        _check_line(checks="consonant (scored -7.8)", ts="2026-11-08T01:00:00Z")
        + _check_line(checks="stress (heard on, -0.4)", ts="2026-11-09T02:00:00Z")
        + _check_line(checks="consonant (scored -6.1)", ts="2026-11-10T03:00:00Z")
        + _pause_line(ts="2026-11-11T04:00:00Z")
    )
    assert env.module.main() == 0
    capsys.readouterr()
    create = _created(env)
    assert create[1] == "Take checks gave up on 2 word(s) (rolling; close when handled)"
    description = _option(create, "-d")
    assert "| dali | 3 | 2026-11-10 | consonant, stress |" in description
    assert "| gasolinahan | 1 | 2026-11-11 | pause |" in description


# B4
def test_closed_bead_timestamp_is_the_cutoff(env, capsys):
    env.reply.write_text(
        json.dumps(
            [{"id": "tunatale-old", "status": "closed", "closed_at": "2026-11-09T00:00:00Z", "description": "old"}]
        )
    )
    env.log.write_text(
        _check_line(checks="consonant", ts="2026-11-08T23:00:00Z")
        + _check_line(checks="stress", ts="2026-11-10T01:00:00Z")
    )
    assert env.module.main() == 0
    capsys.readouterr()
    assert _option(_created(env), "-d") == _description(["| dali | 1 | 2026-11-10 | stress |"])


# B5
def test_rotated_log_counts(env, capsys):
    env.log.write_text(f"{_TS} WARNING app.audio.gemini_tts: TAKE_CHECK_REROLL 'dali' failed []; drawing take 2\n")
    Path(str(env.log) + ".1").write_text(_check_line())
    assert env.module.main() == 0
    capsys.readouterr()
    assert _option(_created(env), "-d") == _description(["| dali | 1 | 2026-11-09 | consonant, stress |"])


# B6
def test_unreadable_log_reports_and_exits_zero(env, capsys):
    if os.geteuid() == 0:
        pytest.skip("root can read chmod 000 files")
    env.log.chmod(0)
    try:
        code = env.module.main()
    finally:
        env.log.chmod(0o600)
    out = capsys.readouterr().out
    assert code == 0
    assert out.startswith(f"take-gave-up: cannot read {env.log}: ")
    assert _calls(env) == []


# B7
def test_missing_log_reports_and_never_calls_bd(env, capsys):
    env.log.unlink()
    assert env.module.main() == 0
    assert capsys.readouterr().out == f"take-gave-up: no warnings log at {env.log}\n"
    assert _calls(env) == []


# B8
def test_failing_bd_reports_and_exits_zero(env, capsys, monkeypatch):
    monkeypatch.setenv("TT_FAKE_BD_FAIL", "1")
    env.log.write_text(_check_line())
    assert env.module.main() == 0
    out = capsys.readouterr().out
    assert out.startswith("take-gave-up: bd failed: ")
    assert "fake bd broke" in out
    assert len(out.splitlines()) == 1


# B9
def test_open_bead_is_updated_only_when_description_differs(env, capsys):
    env.log.write_text(_check_line())
    expected = _description(["| dali | 1 | 2026-11-09 | consonant, stress |"])
    title = "Take checks gave up on 1 word(s) (rolling; close when handled)"
    env.reply.write_text(
        json.dumps([{"id": "tunatale-open", "status": "open", "closed_at": None, "description": expected}])
    )

    assert env.module.main() == 0
    assert (
        capsys.readouterr().out == "Take checks gave up on 1 word(s): bd show tunatale-open  (close it when handled)\n"
    )
    assert [call[0] for call in _calls(env)] == ["list"]

    env.reply.write_text(
        json.dumps([{"id": "tunatale-open", "status": "open", "closed_at": None, "description": "stale"}])
    )
    assert env.module.main() == 0
    capsys.readouterr()
    update = _calls(env)[-1]
    assert update[:2] == ["update", "tunatale-open"]
    assert _option(update, "--title") == title
    assert _option(update, "-d") == expected


# B10
def test_double_quoted_word_with_apostrophe_parses(env, capsys):
    env.log.write_text(_pause_line(word='"na\'y"'))
    assert env.module.main() == 0
    capsys.readouterr()
    assert _option(_created(env), "-d") == _description(["| na'y | 1 | 2026-11-09 | pause |"])


# B11
def test_broken_word_literal_counts_as_unparsed(env, capsys):
    env.log.write_text(_check_line(word="'dali"))
    assert env.module.main() == 0
    capsys.readouterr()
    assert _option(_created(env), "-d") == _description(["| <unparsed> | 1 | 2026-11-09 | consonant, stress |"])


# B12
def test_emitter_log_format_is_still_the_one_parsed(env):
    source = _EMITTER.read_text()
    # Fragments of the emitters' format strings (each is the start or the middle
    # of a longer literal), and the em-dash tail the parser cuts the checks at.
    for fragment in (
        "TAKE_CHECK_GAVE_UP %r%s: ",
        "WORD_TAKE_GAVE_UP %r: ",
        "kept the take that failed least: %s",
        '" — cached as it is',
    ):
        assert fragment in source
    assert {"TAKE_CHECK_GAVE_UP", "WORD_TAKE_GAVE_UP", "TAKE_UNRESOLVED"} <= set(env.module.COUNTED_TOKENS)


# B13 (tunatale-tegj.17): a word said as another word changes the meaning, which is never acceptable (owner).
_WORD = "word ('kiri' said as 'kini', -12.3)"


def test_a_word_said_as_another_leads_and_is_marked_blocking(env, capsys):
    env.log.write_text(_check_line() + _check_line(word="'kiri siya'", checks=_WORD))
    assert env.module.main() == 0
    assert capsys.readouterr().out == (
        "Take checks gave up on 2 word(s), 1 BLOCKING (said as another word): bd show tunatale-fake1"
        "  (close it when handled)\n"
    )
    create = _created(env)
    assert create[1] == (
        "Take checks gave up on 2 word(s), 1 BLOCKING (said as another word) (rolling; close when handled)"
    )
    # "dali" sorts before "kiri siya"; the blocking row still comes first.
    assert _option(create, "-d") == _description(
        ["| kiri siya | 1 | 2026-11-09 | **BLOCKING** word |", "| dali | 1 | 2026-11-09 | consonant, stress |"]
    )


def test_the_blocking_names_are_the_checkers_own(env):
    from app.audio.take_check import BLOCKING_CHECKS

    assert set(env.module.BLOCKING_CHECKS) == set(BLOCKING_CHECKS) == {"word"}
