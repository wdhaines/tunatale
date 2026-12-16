"""The e2e backend makes no media request to a live vendor.

Playwright starts real backends (``frontend/playwright.config.ts``), and its specs seed cards
through POST /items and /listen, whose add-time media fetch tries LanGeek, then Pixabay and
Forvo. ``backend/tests/conftest.py`` pins every one of those off for pytest; the e2e server
needs the same pins in its own env, or a developer's run reaches the vendors.

A key-gated source is off with its key blank, but a keyless one needs its own switch.
Forvo leaked that way first (tunatale-hup0). LanGeek leaked the same way until 2026-12-16:
a cloud gate's proxy logged a blocked api.langeek.co, and a probe in the e2e servers counted
4 lookups in one run ('image test', 'remove test', 'url test', 'pair test').
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_CONFIG = Path(__file__).resolve().parents[2] / "frontend" / "playwright.config.ts"

# setting -> the value that turns the source off (app/config.py), as the e2e env must spell it
_OFF = {
    "PIXABAY_API_KEY": "''",
    "AZURE_SPEECH_KEY": "''",
    "FORVO_ENABLED": "'false'",
    "LANGEEK_API_URL": "''",
}


@pytest.mark.parametrize(("name", "off"), sorted(_OFF.items()))
def test_the_e2e_backend_env_turns_each_media_source_off(name, off):
    config = _CONFIG.read_text(encoding="utf-8")
    assert re.findall(rf"^\s*{name}:\s*([^,]+),", config, flags=re.M) == [off]
