"""The two prods' runtimes and settings, compared out loud (tunatale-fc8f).

PARKED_LANGUAGES was set on the laptop and never on the box, because the switch copies data
and not settings; the owner found out from the language picker. A setting must match unless
``DELIBERATE`` says why it does not, so a new one is compared from the day it is added.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from app.config import Settings
from scripts import compare_instances as ci

SCRIPT = Path(ci.__file__)
BACKEND = SCRIPT.parents[1]


def _report(**over) -> dict:
    base = {
        "runtime": {
            "python": "3.14.10",
            "sqlite": "3.53.1",
            "openssl": "3.5.9",
            "ffmpeg": "9.1",
            "libopus": "1.6.1",
            "lame": "4.0",
            "utc_offset": "-5",
        },
        "packages": {"fastapi": "1.0"},
        "settings": {"parked_languages": ["sl", "tl"], "groq_api_key": "sha256:aa"},
    }
    return {part: {**values, **over.get(part, {})} for part, values in base.items()}


def test_two_matching_instances_have_no_differences():
    assert ci.differences(_report(), _report()) == []


def test_a_setting_only_one_side_has_set_is_named_with_both_values():
    [line] = ci.differences(_report(), _report(settings={"parked_languages": []}))
    assert "PARKED_LANGUAGES" in line
    assert '["sl", "tl"]' in line and "[]" in line


@pytest.mark.parametrize("what", ["python", "sqlite", "openssl", "ffmpeg", "libopus", "lame", "utc_offset"])
def test_a_runtime_that_differs_is_a_difference(what):
    [line] = ci.differences(_report(), _report(runtime={what: "other"}))
    assert what in line


@pytest.mark.parametrize(
    ("said", "versions"),
    [
        ("ffmpeg version 9.1-tunatale-opus1.6.1-lame4.0 Copyright (c)", ("9.1", "1.6.1", "4.0")),
        (
            "ffmpeg version 7.1.6-0+deb13u1 Copyright (c)",
            ("7.1.6-0+deb13u1", "not the pinned build", "not the pinned build"),
        ),
    ],
)
def test_the_encoders_versions_are_read_from_the_builds_own_name(tmp_path, monkeypatch, said, versions):
    """Another ffmpeg does not say what it was linked with, and then it is not the pinned one."""
    fake = tmp_path / "ffmpeg"
    fake.write_text(f"#!/bin/sh\necho '{said}'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    assert tuple(ci.ffmpeg_versions().values()) == versions


def test_a_shared_package_must_match_and_one_the_box_alone_has_is_named():
    [line] = ci.differences(_report(), _report(packages={"fastapi": "2.0"}))
    assert "fastapi" in line
    [line] = ci.differences(_report(), _report(packages={"surprise": "1"}))
    assert "surprise" in line


def test_the_laptops_alignment_packages_are_deliberate():
    assert ci.differences(_report(packages={"torch": "3"}), _report()) == []


def test_a_setting_one_sides_code_does_not_have_is_named():
    """Two commits can differ while a switch is under way; silence would read as a match."""
    [line] = ci.differences(_report(settings={"brand_new": 1}), _report())
    assert "BRAND_NEW" in line and "box" in line


def test_every_deliberate_difference_is_a_real_setting_with_a_reason():
    assert set(ci.DELIBERATE) <= set(Settings.model_fields)
    assert all(len(reason) > 10 for reason in ci.DELIBERATE.values())


def _run_report(**env) -> dict:
    """As switch.sh runs it: piped into the instance's own interpreter, whatever its commit.

    From an empty folder, because Settings reads ``.env`` from the working directory and a
    developer's own DATABASE_URLS there is merged into the one given here.
    """
    with tempfile.TemporaryDirectory() as empty:
        done = subprocess.run(
            [sys.executable, "-", "report"],
            input=SCRIPT.read_text(),
            capture_output=True,
            text=True,
            check=True,
            cwd=empty,
            env={"PATH": os.environ["PATH"], "PYTHONPATH": str(BACKEND), **env},
        )
    return json.loads(done.stdout)


def test_the_report_reads_the_instance_and_never_prints_a_secret():
    got = _run_report(
        PARKED_LANGUAGES='["sl"]',
        GROQ_API_KEY="very-secret-value",
        SYNC_USERNAME="someone@example.com",
        OWNER_EMAIL="owner@example.com",
        DATABASE_URLS='{"no": "sqlite:////x/no.db", "ceb": "sqlite:////x/ceb.db"}',
    )
    assert got["settings"]["parked_languages"] == ["sl"]
    assert got["settings"]["database_urls"] == ["ceb", "no"]  # the languages; the paths are each side's own
    assert not set(got["settings"]) & set(ci.DELIBERATE)
    text = json.dumps(got)
    assert "very-secret-value" not in text and "example.com" not in text
    assert got["settings"]["groq_api_key"].startswith("sha256:")
    assert got["runtime"]["python"] == ".".join(map(str, sys.version_info[:3]))
    assert set(got["runtime"]) == {"python", "sqlite", "openssl", "ffmpeg", "libopus", "lame", "utc_offset"}
    assert "fastapi" in got["packages"]


def test_a_secret_set_on_one_side_only_is_not_the_same_as_one_that_is_unset():
    with_key, without = _run_report(GROQ_API_KEY="k"), _run_report(GROQ_API_KEY="")
    assert without["settings"]["groq_api_key"] == ""
    [line] = [d for d in ci.differences(with_key, without) if "GROQ" in d]
    assert "GROQ_API_KEY" in line


def test_an_instance_without_ffmpeg_still_reports():
    """CI's hostile-hour job has none, and neither may a half-installed laptop."""
    assert _run_report(PATH="/nonexistent")["runtime"]["ffmpeg"] == "not installed"


def test_the_command_line_says_so_either_way(tmp_path, capsys):
    a, b = tmp_path / "laptop.json", tmp_path / "box.json"
    a.write_text(json.dumps(_report()))
    b.write_text(json.dumps(_report()))
    assert ci.main(["compare", str(a), str(b)]) == 0
    assert "match" in capsys.readouterr().out
    b.write_text(json.dumps(_report(settings={"parked_languages": []})))
    assert ci.main(["compare", str(a), str(b)]) == 1
    out = capsys.readouterr().out
    assert "DIFFER" in out and "PARKED_LANGUAGES" in out
