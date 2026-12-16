#!/usr/bin/env python
"""Build the English part-of-speech table the Cebuano card's Meaning reads (tunatale-iiwm.17).

    uv run --with nltk python scripts/build_english_pos.py [--nltk-data DIR]

Design: ``.beads-tasks/briefs/design-gloss-pos-2026-12-12.md`` § 2. For each common English word,
WordNet 3.0's tagged-use counts (SemCor, ``Lemma.count()``) as noun, verb and adjective
(satellites count as adjectives): ``ceb/data/english_pos.json.gz``, ``{word: [n, v, a]}``, words
with no tagged use left out. The surface form is counted first and its WordNet base only when the
surface has no synset of that part of speech, so ``meeting`` is a noun before it is ``meet``.

A part-of-speech SET would be too loose (``medicine``, ``spoon``, ``pay`` each have noun and verb
synsets); the counts separate them. The file is kept apart from ``english_relations.json.gz`` on
purpose: rebuilding that table today does not reproduce the committed one, and a rebuild would move
card matching as a side effect. Inputs: wordfreq's top English words, as the relations build.
"""

from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path

from app.plugins.languages.ceb.wolff_cards import POS_PATH

TOP_ENGLISH = 50_000
_WN = {"n": 0, "v": 1, "a": 2, "s": 2}


def counts(wn, word: str) -> list[int]:
    """[noun, verb, adjective] tagged uses of *word*, its surface form first."""
    out = [0, 0, 0]
    for pos, slot in _WN.items():
        base = word if wn.synsets(word, pos) else (wn.morphy(word, pos) or word)
        out[slot] += sum(
            lemma.count() for s in wn.synsets(base, pos) for lemma in s.lemmas() if lemma.name().lower() == base
        )
    return out


def build(wn, vocabulary: set[str]) -> dict[str, list[int]]:
    table = {w: c for w in sorted(vocabulary) if any(c := counts(wn, w))}
    return table


def main() -> None:  # pragma: no cover - needs nltk + the WordNet corpus
    import nltk
    from wordfreq import top_n_list

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--nltk-data", type=Path, help="Where the WordNet corpus is (downloaded there if absent)")
    args = parser.parse_args()
    if args.nltk_data:
        nltk.data.path.insert(0, str(args.nltk_data))
    nltk.download("wordnet", download_dir=str(args.nltk_data) if args.nltk_data else None, quiet=True)
    from nltk.corpus import wordnet as wn

    vocabulary = {w for w in top_n_list("en", TOP_ENGLISH) if w.isalpha() and w.isascii()}
    table = build(wn, vocabulary)
    raw = json.dumps(table, separators=(",", ":"), sort_keys=True).encode()
    with gzip.GzipFile(POS_PATH, "wb", mtime=0) as fh:
        fh.write(raw)
    print(f"wrote {POS_PATH} ({POS_PATH.stat().st_size // 1024} KB): {len(table)} words")


if __name__ == "__main__":  # pragma: no cover
    main()
