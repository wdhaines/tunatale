#!/usr/bin/env python3
"""Replay the one-word take checks (stress, sound) on saved, labelled Cebuano takes.

The checks in ``app.audio.take_check`` (``TakeChecker.listen``) shipped on
numbers measured by research probes over the owner's labelled takes
(tunatale-h0q3.40, tunatale-gma0 S3, 2026-12-01). This runs the SHIPPED code,
with the real listener model, over the same clips and writes what each check
said about each one, so the shipped code can be compared clip by clip with the
probes, and the tables re-read from it.

    uv run python scripts/measure_listener.py ~/TunaTaleLive/research/ceb-stress-labels-2026-11-05 out.json

The first argument is the folder holding ``detector-2026-11-10/labels_fa.json``,
``detector-2026-11-10/cards_in.json``, the clips they name, and
``detector-2026-11-30/card-clips/``. It needs the listener model (about 3.9 GB,
downloaded on first use) and takes a few minutes on a laptop CPU.

The stress table printed at the end uses Part A's selection and truth (run.py):
labelled takes with a heard syllable, and the deck survey's two-plus-syllable
cards outside the 'other' list.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from app.audio.take_check import TakeChecker
from app.plugins.languages.ceb.take_check import take_check_config

WRONG = set(
    [
        "ari",
        "biktima",
        "bilar",
        "dali",
        "gasolinahan",
        "sabot",
        "simbahan",
        "tiyo",
        "tuo",
        "balikbalik",
        "bilin",
        "bintana",
        "inday",
        "kalma",
        "kaon",
        "nanay",
        "tambol",
    ]
)
OTHER = set(["Babay", "bus", "dyis", "hulagway", "iningles", "kagabii", "lamesa"])


def spelling(syllables: list[str], stressed: int | None) -> str | None:
    """As ``synth_plan.stress_spelling`` builds it: glottal hyphens stripped from each syllable."""
    if stressed is None or len(syllables) < 2:
        return None
    return "-".join(s.strip("-").upper() if i == stressed else s.strip("-").lower() for i, s in enumerate(syllables))


def main(root: Path, out: Path) -> None:
    checker = TakeChecker(take_check_config())
    clips = []
    for x in json.loads((root / "detector-2026-11-10/labels_fa.json").read_text()):
        clips.append(("labels", x["file"], x["word"], x["syllables"], x["syllables"].index(x["expected"]), x))
    for c in json.loads((root / "detector-2026-11-10/cards_in.json").read_text()):
        file = "detector-2026-11-30/card-clips/" + c["file"]
        clips.append(("cards", file, c["word"], c["syllables"], c["expected_idx"], c))
    rows = []
    for n, (kind, file, word, syllables, stressed, x) in enumerate(clips, 1):
        checks = {c.name: c for c in checker.listen((root / file).read_bytes(), word, spelling(syllables, stressed))}
        row = {"kind": kind, "file": file, "word": word, "syllables": syllables, "stressed": stressed}
        for name, c in checks.items():
            row[name] = {"passed": c.passed, "margin": c.margin, "reason": c.reason}
        if kind == "labels":
            row["heard"] = x["heard"]
        rows.append(row)
        print(f"{n}/{len(clips)} {word}: " + ", ".join(f"{k} {v.passed}" for k, v in checks.items()), flush=True)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1))

    for kind in ("labels", "cards"):
        wrong = right = caught = discarded = 0
        for r in rows:
            if r["kind"] != kind or len(r["syllables"]) < 2 or "stress" not in r:
                continue
            if kind == "labels":
                if r["heard"] not in r["syllables"]:
                    continue
                is_wrong = r["heard"] != r["syllables"][r["stressed"]]
            else:
                if r["stressed"] is None or r["word"] in OTHER:
                    continue
                is_wrong = r["word"] in WRONG
            failed = not r["stress"]["passed"]
            wrong += is_wrong
            right += not is_wrong
            caught += is_wrong and failed
            discarded += failed and not is_wrong
        print(f"stress, {kind}: wrong caught {caught}/{wrong}, right discarded {discarded}/{right}")


if __name__ == "__main__":
    main(Path(sys.argv[1]).expanduser(), Path(sys.argv[2]))
