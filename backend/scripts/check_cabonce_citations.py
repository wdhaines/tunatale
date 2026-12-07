"""Check every Cabonce citation in the Cebuano UI catalog against the dictionary's OCR (local only).

    uv run python scripts/check_cabonce_citations.py [--ocr DIR]

Owner 2026-12-07 (tunatale-xqqz.10, "ref + local check"): a word may cite Cabonce's
English-Cebuano Visayan Dictionary (1983) with a ref {page, headword, quote}. The OCR is not
shipped, so CI checks only the ref's shape (test_ui_catalog.py::source_errors). This script reads
the cited page (p-NNNN.txt, the PDF page), finds the headword's entry, and requires the quote in
it, spelling folded (accents, o/u, e/i). It exits 1 when the OCR directory is missing: a check
that cannot run is a failure, never a pass.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

DEFAULT_OCR = Path.home() / "Books/cebuano-refs/raw/cabonce-ocr"
CATALOG = Path(__file__).resolve().parents[1] / "app/plugins/languages/ceb/data/ui_catalog.json"
POS = r"(?:I+\.\s*)?(?:n|v|adj|adv|prep|conj|pron|interj)\b"


def fold(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[q?\-'’‘]", "", s.replace("o", "u").replace("e", "i"))
    return re.sub(r"\s+", " ", s)


def entry_text(page_text: str, headword: str) -> str | None:
    """The headword's entry on the page: from `headword, <pos>` to the next entry's start."""
    text = re.sub(r"-\n(?=[a-z])", "", page_text)
    m = re.search(rf"(?m)^{re.escape(headword)},\s*{POS}", text)
    if not m:
        return None
    rest = text[m.end() :]
    nxt = re.search(rf"\n\s*\n[a-z][a-z' -]*,\s*{POS}", rest)
    return text[m.start() : m.end() + (nxt.start() if nxt else len(rest))]


def citation_errors(catalog: dict, ocr: Path) -> list[str]:
    errors = []
    for key, entry in catalog["messages"].items():
        for word in entry["words"]:
            if word.get("source") != "cabonce":
                continue
            ref = word["ref"]
            page = ocr / f"p-{ref['page']:04d}.txt"
            if not page.is_file():
                errors.append(f"{key}: page {ref['page']} not in the OCR")
                continue
            found = entry_text(page.read_text(errors="replace"), ref["headword"])
            if found is None:
                errors.append(f"{key}: no entry {ref['headword']!r} on page {ref['page']}")
            elif fold(ref["quote"]) not in fold(found):
                errors.append(f"{key}: {ref['headword']!r} p. {ref['page']} does not say {ref['quote']!r}")
    return errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ocr", type=Path, default=DEFAULT_OCR)
    ap.add_argument("--catalog", type=Path, default=CATALOG)
    args = ap.parse_args(argv)
    if not args.ocr.is_dir():
        print(f"FAIL: no Cabonce OCR at {args.ocr}; this check cannot run here", file=sys.stderr)
        return 1
    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    errors = citation_errors(catalog, args.ocr)
    for e in errors:
        print(f"FAIL {e}", file=sys.stderr)
    n = sum(w.get("source") == "cabonce" for e in catalog["messages"].values() for w in e["words"])
    print(f"{n} Cabonce citations, {len(errors)} wrong")
    return 1 if errors else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
