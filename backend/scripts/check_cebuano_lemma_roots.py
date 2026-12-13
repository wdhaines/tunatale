#!/usr/bin/env python
"""Check rule 6b has nothing left to root in the committed Cebuano lemma table (tunatale-ysn9).

CI has neither the kaikki extract nor the corpus, so it cannot rebuild the table.
But rule 6b run on the committed rows, with the committed words, must add
nothing. A table built from the wrong words lacks rows: 118 in the hand-patched
table this check was written on, 4,000+ in the rebuild that read its own output.

It decodes about 33,000 words, about 100 s in one process, so it spreads them over
every core (tunatale-1l26.17). ``--stamp FILE`` (test.sh) skips a run whose inputs
are exactly those of the last pass. CI never passes it: the verdict reads about 45
app modules beyond the plugin, so a sound key would change on most commits.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from app.plugins.languages.ceb.affixes import Lexicon

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.build_cebuano_lemma_table import (  # noqa: E402
    CLOSED_CLASS,
    CORPUS_WORDS,
    OUTPUT,
    Rows,
    apply_wolff_roots,
    committed_rows,
    corpus_capitalised,
    corpus_counts,
    corpus_words,
    load_closed_class,
    wolff_lexicon,
)

NAME = "check_cebuano_lemma_roots"
_SCRIPTS = Path(__file__).resolve().parent
_PLUGIN = _SCRIPTS.parent / "app/plugins/languages/ceb"


def unrooted(
    rows: Rows,
    surfaces: Iterable[str],
    lex: Lexicon,
    keep: Iterable[str],
    counts: dict[str, int] | None = None,
    capitalised: dict[str, int] | None = None,
    jobs: int = 1,
) -> Rows:
    """The readings rule 6b would still add to *rows*, given the corpus counts the build read."""
    return apply_wolff_roots(rows, surfaces, lex, keep, counts=counts, capitalised=capitalised, jobs=jobs) - rows


def input_files() -> list[Path]:
    """Everything the verdict depends on: the plugin's code and data, and the builder."""
    plugin = [p for p in _PLUGIN.rglob("*") if p.is_file() and p.suffix in (".py", ".tsv", ".gz", ".json")]
    builders = [_SCRIPTS / "build_cebuano_lemma_table.py", _SCRIPTS / "build_kaikki_lemma_table.py"]
    return sorted([*plugin, *builders, Path(__file__).resolve()])


def digest(files: Iterable[Path]) -> str:
    h = hashlib.sha256()
    for path in files:
        h.update(f"{path.name}:{hashlib.sha256(path.read_bytes()).hexdigest()}\n".encode())
    return h.hexdigest()


def committed_unrooted() -> Rows:
    keep = {surface for surface, _, _, _ in load_closed_class(CLOSED_CLASS)}
    return unrooted(
        committed_rows(OUTPUT),
        corpus_words(CORPUS_WORDS),
        wolff_lexicon(),
        keep,
        counts=corpus_counts(CORPUS_WORDS),
        capitalised=corpus_capitalised(CORPUS_WORDS),
        jobs=os.cpu_count() or 1,
    )


def check(stamp: Path | None, find=committed_unrooted, files=input_files) -> int:
    key = digest(files())
    if stamp is not None and stamp.exists() and stamp.read_text(encoding="utf-8") == key:
        print(f"{NAME}: OK, inputs unchanged since the last pass")
        return 0
    missing = find()
    if missing:
        print(f"{NAME}: FAIL, rule 6b adds {len(missing)} rows the committed table lacks:")
        for surface, upos, lemma, is_default in sorted(missing)[:20]:
            print(f"  {surface}\t{upos}\t{lemma}\t{is_default}")
        print("Rebuild it: cd backend && uv run python scripts/build_cebuano_lemma_table.py")
        return 1
    if stamp is not None:
        stamp.write_text(key, encoding="utf-8")
    print(f"{NAME}: OK, rule 6b adds nothing")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stamp", type=Path, help="skip when the inputs are those of the pass recorded here")
    return check(ap.parse_args(argv).stamp)


if __name__ == "__main__":
    sys.exit(main())
