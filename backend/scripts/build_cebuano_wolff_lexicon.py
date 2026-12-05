#!/usr/bin/env python
"""Build the Wolff lexicon the Cebuano cards read (tunatale-h0q3.2).

    uv run python scripts/build_cebuano_wolff_lexicon.py            # write data/wolff_lexicon.json.gz
    uv run python scripts/build_cebuano_wolff_lexicon.py --report   # also: how the deck's words match

Every paragraph of Wolff's dictionary (Project Gutenberg #40074, public domain)
is parsed by ``ceb/wolff_dictionary.py`` and stored by
``ceb/wolff_cards.py::entry_record``, with its forms and one example per sense
converted to the Handbook spelling. The conversion needs the news-corpus counts
and the loan lists, which is why it happens here and not at runtime; the inputs
are the oracle script's (``scripts/wolff_handbook_oracle.py``).

``--report`` runs every word of the deck's lists (``base625.tsv`` and the
reviewed rows of ``next_words.tsv``) through the card matcher and prints the
words that get nothing, by reason: those go to the owner.

The build also writes ``wolff_lexicon.inputs.json``: a digest of what it read from each committed table
(the lemma-keyed and whole-word corpus counts, and the course spellings), taken with the build's own
loaders, so header lines and unread columns do not count. A committed-data test compares it with the
tables in the repo, so a table change that may stale the lexicon fails in CI, not only at deploy
(tunatale-o0km). The off-repo inputs, wordfreq and the code are deploy's check_wolff_lexicon_fresh.py.
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import gzip
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

from app.plugins.languages.ceb.handbook_spelling import (
    COURSE_SPELLINGS,
    load_course_spellings,
    read_course_spellings,
)
from app.plugins.languages.ceb.wolff_cards import LEXICON_PATH, Miss, WolffLexicon, add_attested, entry_record
from app.plugins.languages.ceb.wolff_dictionary import parse_entry
from scripts.wolff_handbook_oracle import (
    DEFAULT_DICTIONARY,
    DEFAULT_EN_SOUNDS,
    FREQUENCY,
    WORD_FREQUENCY,
    Dictionary,
    corpus_counts,
    entry_paragraphs,
    load_lexicon,
)

DATA = LEXICON_PATH.parent


def inputs_path(lexicon: Path) -> Path:
    """The record of what *lexicon* was built from: wolff_lexicon.json.gz -> wolff_lexicon.inputs.json."""
    return lexicon.with_name(lexicon.name.removesuffix(".json.gz") + ".inputs.json")


INPUTS_PATH = inputs_path(LEXICON_PATH)

ABOUT = (
    "Digests of the committed tables wolff_lexicon.json.gz was built from. Written by "
    "scripts/build_cebuano_wolff_lexicon.py and checked by "
    "tests/test_build_cebuano_wolff_lexicon.py; never edit by hand, rebuild the lexicon."
)

STALE = (
    "wolff_lexicon.json.gz was built from other versions of {moved}. Its Handbook spellings (hb) are "
    "chosen from those tables, so it may be stale. Rebuild it on the laptop (the build reads Wolff's "
    "dictionary and en_cmu.tsv under ~/Books): cd backend && uv run python "
    "scripts/build_cebuano_wolff_lexicon.py, then commit wolff_lexicon.json.gz and "
    "wolff_lexicon.inputs.json together. Most rebuilds change only wolff_lexicon.inputs.json."
)


def _digest(mapping: Mapping[str, object]) -> str:
    encoded = json.dumps(sorted(mapping.items()), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def input_digests(
    frequency: Path = FREQUENCY, words: Path = WORD_FREQUENCY, course: Path = COURSE_SPELLINGS
) -> dict[str, str]:
    """Table name -> a digest of what the build reads from it, through the build's own loaders.

    The inputs are the ones a build was measured to open (an audit hook on open(), 2026-12-05).
    The build's other reader of the surface table, ``wolff_dictionary._cebuano_counts``, reads the
    same two columns as ``corpus_counts``; a reader that starts using another column must be
    digested here too. The build's own previous lexicon (``_wolff_heads``) is not an input: its
    heads come from the dictionary alone.
    """
    return {
        frequency.name: _digest(corpus_counts(frequency)),
        words.name: _digest(corpus_counts(words)),
        course.name: _digest(read_course_spellings(course)),
    }


def stale_inputs(recorded: Mapping[str, str], current: Mapping[str, str]) -> list[str]:
    return sorted(k for k in recorded.keys() | current.keys() if recorded.get(k) != current.get(k))


def stale_message(moved: list[str]) -> str:
    return STALE.format(moved=", ".join(moved))


def write_lexicon(records: list[dict], raw: bytes, out: Path) -> None:
    meta = {
        "source": "John U. Wolff, A Dictionary of Cebuano Visayan (1972), Project Gutenberg #40074",
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "entries": len(records),
    }
    payload = json.dumps({"meta": meta, "entries": records}, ensure_ascii=False, separators=(",", ":"))
    with gzip.GzipFile(out, "wb", mtime=0) as fh:
        fh.write(payload.encode("utf-8"))
    record = json.dumps({"about": ABOUT, "inputs": input_digests()}, ensure_ascii=False, indent=2)
    inputs_path(out).write_text(record + "\n", encoding="utf-8")


def is_entry(paragraph: str) -> bool:
    """The appendix headings (BIRDS, PLANTS...) are not entries."""
    head = paragraph.split(" ")[0]
    return not head.isupper()


def build(dictionary_text: str, en_sounds: Path) -> list[dict]:
    import wordfreq

    paragraphs = [p for p in entry_paragraphs(dictionary_text) if is_entry(p)]
    english = set(wordfreq.top_n_list("en", 30000))
    lex = load_lexicon(Dictionary(paragraphs, english), en_sounds)
    lex = dataclasses.replace(lex, course=load_course_spellings())
    entries = [parse_entry(p) for p in paragraphs]
    records = [entry_record(e, lex) for e in entries]
    add_attested(entries, records, lex)  # words Wolff prints but does not list (tunatale-h0q3.21)
    return records


def deck_words() -> list[tuple[str, str]]:
    """(cebuano, english) for the deck's lists: the 625 base words and the reviewed next words."""
    out = []
    for name, keep in (("base625.tsv", None), ("next_words.tsv", "reviewed")):
        for line in (DATA / name).read_text(encoding="utf-8").splitlines():
            if line.startswith("#") or line.startswith("category\t"):
                continue
            cols = line.split("\t")
            if keep is None or cols[3] == keep:
                out.append((cols[2], cols[1]))
    return out


def report(lexicon: WolffLexicon, words: list[tuple[str, str]]) -> str:
    misses: dict[str, list[str]] = collections.defaultdict(list)
    matched = 0
    for ceb, en in words:
        r = lexicon.card_fields(ceb, en)
        if isinstance(r, Miss):
            misses[r.reason].append(f"{ceb} '{en}'" + (f" -> {', '.join(r.candidates)}" if r.candidates else ""))
        else:
            matched += 1
    lines = [f"deck words: {len(words)}; matched {matched} ({100 * matched / max(len(words), 1):.1f}%)"]
    for reason, ws in sorted(misses.items()):
        lines.append(f"\n{reason}: {len(ws)}")
        lines.extend(f"  {w}" for w in ws)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dictionary", type=Path, default=DEFAULT_DICTIONARY)
    ap.add_argument("--en-sounds", type=Path, default=DEFAULT_EN_SOUNDS)
    ap.add_argument("--out", type=Path, default=LEXICON_PATH)
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args(argv)

    raw = args.dictionary.read_bytes()
    records = build(raw.decode("utf-8"), args.en_sounds)
    write_lexicon(records, raw, args.out)
    print(f"wrote {args.out} ({len(records)} entries, {args.out.stat().st_size // 1024} KiB)")
    if args.report:
        print(report(WolffLexicon(records), deck_words()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
