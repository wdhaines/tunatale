"""The box's start-up pre-warm fetches the anki the sync driver will ask for (tunatale-xnv9.9).

`init` used to ask uv for a bare `anki`, so it cached the newest release and the driver's first
start downloaded the pinned one all the same.
"""

from __future__ import annotations

import sys

import pytest

from app.config import settings
from app.plugins.anki_sync import prewarm
from app.plugins.anki_sync.sync_orchestrator import _driver_cmd


@pytest.mark.parametrize("version", ["26.9.5", "25.02", ""])
def test_the_prewarm_asks_uv_for_what_the_driver_asks_for(monkeypatch, version):
    """Everything up to the script is the driver's: requirement, interpreter and flags."""
    monkeypatch.setattr(settings, "anki_pkg_version", version)
    cmd = prewarm.prewarm_cmd()
    assert cmd[: cmd.index("-c")] == _driver_cmd()[:-1]
    assert cmd[cmd.index("--with") + 1] == (f"anki=={version}" if version else "anki")


def test_a_finished_prewarm_says_what_it_warmed(monkeypatch, capsys):
    monkeypatch.setattr(prewarm, "prewarm_cmd", lambda: [sys.executable, "-c", ""])
    prewarm.main()
    out = capsys.readouterr()
    assert "pre-warmed" in out.out
    assert out.err == ""


def test_a_failed_download_is_reported_but_does_not_stop_the_start(monkeypatch, capsys):
    """PyPI being down must not keep the app down: the driver fetches anki itself at the first sync."""
    monkeypatch.setattr(prewarm, "prewarm_cmd", lambda: [sys.executable, "-c", "raise SystemExit(3)"])
    prewarm.main()
    out = capsys.readouterr()
    assert "pre-warmed" not in out.out
    assert "FAILED (exit 3)" in out.err


def test_a_version_that_cannot_be_read_stops_the_start(monkeypatch):
    def unreadable() -> list[str]:
        raise RuntimeError("no version")

    monkeypatch.setattr(prewarm, "prewarm_cmd", unreadable)
    with pytest.raises(RuntimeError, match="no version"):
        prewarm.main()
