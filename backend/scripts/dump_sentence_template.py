#!/usr/bin/env python3
"""Write the "TT Sentence" notetype's template and CSS for TT's Review card (tunatale-h0q3.81).

TT draws sentence, drill and exercise cards with the notetype's own template, so
the two apps cannot drift. ``app/cards/sentence_notetype.py`` is the one source:
this script copies its ``QFMT``, ``AFMT`` and ``CSS`` into a committed frontend
file, the way ``dump_openapi.py`` copies the API schema.

Usage::

    uv run python scripts/dump_sentence_template.py          # write
    uv run python scripts/dump_sentence_template.py --check  # ./test.sh + CI

``--check`` fails when the committed copy differs from the module, and when the
parity fixture (Anki's own rendering, ``scripts/render_sentence_fixture.py``)
was rendered from another template: a template edit must regenerate both.

Exit 0 = written / fresh; exit 1 = stale.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend" / "src" / "lib" / "sentence-card"
TEMPLATE_PATH = FRONTEND_DIR / "notetype.json"
FIXTURE_PATH = FRONTEND_DIR / "anki-render.fixture.json"

FIX = "Fix: cd backend && uv run python scripts/dump_sentence_template.py"
FIX_FIXTURE = "Fix: cd backend && uv run --with anki python scripts/render_sentence_fixture.py"


def template() -> dict[str, object]:
    """The notetype's template, its CSS, its field names and their hash, as the frontend reads them."""
    from app.cards.sentence_notetype import AFMT, CSS, FIELD_NAMES, NAME, QFMT

    digest = hashlib.sha256(json.dumps([QFMT, AFMT, CSS], ensure_ascii=False).encode()).hexdigest()
    return {"name": NAME, "fields": list(FIELD_NAMES), "qfmt": QFMT, "afmt": AFMT, "css": CSS, "sha256": digest}


def render(data: dict[str, object]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


def check(template_path: Path | None = None, fixture_path: Path | None = None) -> list[str]:
    """Every way the committed copies are stale, as messages; empty when fresh."""
    template_path = template_path or TEMPLATE_PATH
    fixture_path = fixture_path or FIXTURE_PATH
    want = template()
    problems = []
    if not template_path.exists() or template_path.read_text(encoding="utf-8") != render(want):
        problems.append(f"{template_path.name} is not sentence_notetype.py's template. {FIX}")
    if not fixture_path.exists():
        problems.append(f"{fixture_path.name} is missing. {FIX_FIXTURE}")
    elif json.loads(fixture_path.read_text(encoding="utf-8")).get("sha256") != want["sha256"]:
        problems.append(f"{fixture_path.name} was rendered from another template. {FIX_FIXTURE}")
    return problems


def main(argv: list[str]) -> int:
    if "--check" in argv:
        problems = check()
        for p in problems:
            print(f"FAIL: {p}", file=sys.stderr)
        if not problems:
            print("Sentence card template: fresh")
        return 1 if problems else 0
    FRONTEND_DIR.mkdir(parents=True, exist_ok=True)
    TEMPLATE_PATH.write_text(render(template()), encoding="utf-8")
    print(f"Wrote {TEMPLATE_PATH}")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI guard
    sys.exit(main(sys.argv[1:]))
