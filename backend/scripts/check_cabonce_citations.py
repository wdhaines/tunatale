"""Check every Cabonce and KWF citation in the Cebuano UI catalog against its source text (local only).

    uv run python scripts/check_cabonce_citations.py [--ocr DIR] [--kwf FILE]

KWF 2022 (owner 2026-12-07, pass 8) is checked the same way: its quote must occur in the guide's
text (~/Books/cebuano-refs/raw/kwf.txt) on the cited page and in the cited section, and a missing
text fails like a missing OCR.

Owner 2026-12-07 (tunatale-xqqz.10, "ref + local check"): a word may cite Cabonce's
English-Cebuano Visayan Dictionary (1983) with a ref {pdf_page, headword, quote}. The OCR is not
shipped, so CI checks only the ref's shape (test_ui_catalog.py::source_errors). This script reads
the cited page (p-NNNN.txt; `pdf_page` is the PDF's page, 4 above the printed page), finds the
headword's entry, and requires the quote in it, spelling folded (accents, o/u, e/i). It exits 1 when the OCR directory is missing: a check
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
# KWF 2022, Giya sa Ortograpiyang Sinugbuánong Binisayâ, as text (pass 8: pulungan 'phrase', §14.2).
DEFAULT_KWF = Path.home() / "Books/cebuano-refs/raw/kwf.txt"
CATALOG = Path(__file__).resolve().parents[1] / "app/plugins/languages/ceb/data/ui_catalog.json"
POS = r"(?:I+\.\s*)?(?:n|v|adj|adv|prep|conj|pron|interj)\b"
# A line that starts an entry: "loadstone, n." or "load, I. n.". Cabonce often starts one on the very
# next line, with no blank line between (review F5, findings-review-2026-12-07-pr524).
NEXT_ENTRY = rf"\n[a-z][a-z' -]*(?:, [a-z' -]+)*,\s*{POS}"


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
    nxt = re.search(NEXT_ENTRY, rest)
    return text[m.start() : m.end() + (nxt.start() if nxt else len(rest))]


def citation_errors(catalog: dict, ocr: Path) -> list[str]:
    errors = []
    for key, entry in catalog["messages"].items():
        for word in entry["words"]:
            if word.get("source") != "cabonce":
                continue
            ref = word["ref"]
            page = ocr / f"p-{ref['pdf_page']:04d}.txt"
            if not page.is_file():
                errors.append(f"{key}: page {ref['pdf_page']} not in the OCR")
                continue
            found = entry_text(page.read_text(errors="replace"), ref["headword"])
            if found is None:
                errors.append(f"{key}: no entry {ref['headword']!r} on page {ref['pdf_page']}")
            elif fold(ref["quote"]) not in fold(found):
                errors.append(f"{key}: {ref['headword']!r} p. {ref['pdf_page']} does not say {ref['quote']!r}")
    return errors


# The guide's page footers: even pages are Cebuano ("78 Giya sa Ortograpiyang ..."), odd pages the
# Filipino parallel ("Gabay sa Ortograpiyang ... 77"). A numbered heading ("14.2. Ang Paggamit sa ...")
# or a chapter line ("15 | KANUS-A GAMITON ...", review N3) opens a section.
KWF_FOOTER = re.compile(r"^\s*(?:(\d{1,3})\s+\S+ sa Ortograpiyang\b.*|\S+ sa Ortograpiyang\b.*?\s(\d{1,3}))\s*$")
KWF_HEADING = re.compile(r"^\s*(?:(\d+(?:\.\d+)+)\.\s|(\d+)\s*\|)")


def kwf_places(kwf_text: str) -> list[tuple[int | None, str | None, str]]:
    """The guide cut at every page footer and section heading: (page, section, folded text) pieces.

    A page's lines precede its footer; a section runs on across footers until the next heading. Text
    after the last footer has no page (None)."""
    pieces: list[tuple[int | None, str | None, list[str]]] = []
    lines: list[str] = []
    section = None
    for line in re.sub(r"-\n(?=[a-z])", "", kwf_text).splitlines():
        footer, heading = KWF_FOOTER.match(line), KWF_HEADING.match(line)
        if footer:
            pieces.append((int(footer.group(1) or footer.group(2)), section, lines))
            lines = []
        elif heading:
            pieces.append((-1, section, lines))
            lines, section = [line], heading.group(1) or heading.group(2)
        else:
            lines.append(line)
    pieces.append((None, section, lines))
    # A heading cuts a page in two; the part before it takes the page of the footer that follows.
    out, page = [], None
    for pg, sec, body in reversed(pieces):
        page = page if pg == -1 else pg
        out.append((page, sec, fold("\n".join(body))))
    return out[::-1]


def kwf_errors(catalog: dict, kwf_text: str) -> list[str]:
    """Each KWF quote occurs in the guide's text, spelling folded and line breaks joined, on the cited
    page and in the cited section (review R6: the quote alone let p. 3 §1.1 pass)."""
    places = kwf_places(kwf_text)
    errors = []
    for key, entry in catalog["messages"].items():
        for word in entry["words"]:
            if word.get("source") != "kwf":
                continue
            ref = word["ref"]
            found = [(page, sec) for page, sec, text in places if fold(ref["quote"]) in text]
            if not found:
                errors.append(f"{key}: KWF p. {ref['page']} §{ref['section']} does not say {ref['quote']!r}")
            elif (ref["page"], ref["section"]) not in found:
                page, sec = found[0]
                errors.append(
                    f"{key}: KWF {ref['quote']!r} is on p. {page if page is not None else '?'} §{sec},"
                    f" not p. {ref['page']} §{ref['section']}"
                )
    return errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ocr", type=Path, default=DEFAULT_OCR)
    ap.add_argument("--kwf", type=Path, default=DEFAULT_KWF)
    ap.add_argument("--catalog", type=Path, default=CATALOG)
    args = ap.parse_args(argv)
    if not args.ocr.is_dir():
        print(f"FAIL: no Cabonce OCR at {args.ocr}; this check cannot run here", file=sys.stderr)
        return 1
    if not args.kwf.is_file():
        print(f"FAIL: no KWF text at {args.kwf}; this check cannot run here", file=sys.stderr)
        return 1
    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    errors = citation_errors(catalog, args.ocr) + kwf_errors(catalog, args.kwf.read_text(errors="replace"))
    for e in errors:
        print(f"FAIL {e}", file=sys.stderr)
    n = sum(w.get("source") == "cabonce" for e in catalog["messages"].values() for w in e["words"])
    k = sum(w.get("source") == "kwf" for e in catalog["messages"].values() for w in e["words"])
    print(f"{n} Cabonce citations, {k} KWF citations, {len(errors)} wrong")
    return 1 if errors else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
