"""Apply the same-answer rule to a live TT deck (tunatale-fau0.3).

Every card's front has one right answer (design same-answer-words-2026-12). The
plan (``same_answer_plan/<language>.tsv``, owner-approved 2026-12-02) lists:

- ``word``: one word carded twice. Every card of each other is suspended (never
  deleted: Anki keeps a suspended card's reviews attached), and the kept card
  names them on its Also line, except a spelling the language's converter decides
  (Cebuano o/u: igsoon is igsuon, owner 2026-12-04), which is no second word.
- ``meaning``: two words, one meaning. A picture-only production front would have
  two right answers, so each other's PRODUCTION card is suspended, and both notes
  name each other.
- ``rename``: a Norwegian comma front ``fram, frem`` becomes ``fram``, with
  ``also: frem`` (owner: "without a comma").

TT-side only, through TT's own paths (``set_suspended``, ``update_collocation_fields``,
``add_also_line``), so the next normal peer-sync carries everything to Anki: the
suspensions as ``queue=-1``, the lines into the Also field, the rename into field 0.
No graves, no schema change, no second sync path.

Usage (the dry run is the default; ``--apply`` backs the DB up first):

    uv run python -m app.plugins.anki_sync.apply_same_answer --language no --db <tunatale_no.db>
    uv run python -m app.plugins.anki_sync.apply_same_answer --language no --db <tunatale_no.db> --apply
"""

from __future__ import annotations

import argparse
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.languages import get_spelling_key
from app.models.srs_item import Direction, SRSState
from app.srs.database import SRSDatabase
from app.srs.db_collocations import spelled_form

_PLANS = Path(__file__).parent / "same_answer_plan"


class AmbiguousCardError(ValueError):
    """A plan word names several cards (or a rename would collide); nothing is written."""


@dataclass(frozen=True)
class PlanRow:
    kind: str  # word | meaning | rename
    kept: str
    others: tuple[str, ...]
    word_class: str
    note: str


@dataclass(frozen=True)
class Change:
    kind: str  # rename | also | unalso | suspend | missing
    row_id: int | None
    text: str
    detail: str
    direction: Direction | None = None
    new_text: str = ""

    def describe(self) -> str:
        where = f"{self.row_id:>6} " if self.row_id is not None else "     - "
        return f"{self.kind:<8}{where}{self.text:<22}{self.detail}"


def load_plan(language_code: str) -> list[PlanRow]:
    """The committed plan for *language_code*; ``[]`` when it has none."""
    path = _PLANS / f"{language_code}.tsv"
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#") or line.startswith("kind\t"):
            continue
        cols = (line.split("\t") + ["", "", "", "", ""])[:5]
        others = tuple(o.strip() for o in cols[2].split(",") if o.strip())
        rows.append(PlanRow(cols[0], cols[1].strip(), others, cols[3].strip(), cols[4].strip()))
    return rows


def _find(db: SRSDatabase, code: str, text: str, word_class: str) -> int | None:
    """The one card *text* (of *word_class*) names, None when there is none; raises when several."""
    found = db.get_vocab_ids_by_text(code, text)
    if word_class:
        keyed = [r for r in found if r[1] == word_class]
        found = keyed or ([r for r in found if not r[1]] if len(found) == 1 else [])
    elif len(found) > 1:
        # A keyed card is one sense among several; the plan means the unkeyed one, or it is unclear.
        found = [r for r in found if not r[1]] or found
    if len(found) > 1:
        raise AmbiguousCardError(f"{text!r} ({word_class or 'no class'}) names cards {[r[0] for r in found]}")
    return found[0][0] if found else None


def _spelled(db: SRSDatabase, row_id: int) -> str:
    unit = db.get_collocation_by_id(row_id)[1].syntactic_unit
    return spelled_form(unit.text, unit.extras)


def _also(db: SRSDatabase, row_id: int, line: str) -> list[Change]:
    unit = db.get_collocation_by_id(row_id)[1].syntactic_unit
    current = next((f.html for f in unit.extras if f.label == "Also"), "")
    return [] if line in current else [Change("also", row_id, unit.text, line)]


def _suspend(db: SRSDatabase, row_id: int, directions: tuple[Direction, ...]) -> list[Change]:
    item = db.get_collocation_by_id(row_id)[1]
    return [
        Change("suspend", row_id, item.syntactic_unit.text, f"{d.value} ({ds.reps} reviews)", direction=d)
        for d in directions
        if (ds := item.directions.get(d)) is not None and ds.state != SRSState.SUSPENDED
    ]


def _rename(db: SRSDatabase, code: str, row: PlanRow) -> list[Change]:
    front = ", ".join((row.kept, *row.others))
    old = _find(db, code, front, row.word_class)
    target = _find(db, code, row.kept, row.word_class)
    if old is not None and target is not None:
        raise AmbiguousCardError(f"renaming {front!r} onto {row.kept!r}: card {target} already has that front")
    if old is None and target is None:
        return [Change("missing", None, front, "no card")]
    line = f"also: {', '.join(row.others)}"
    if old is None:
        return _also(db, target, line)
    rename = Change("rename", old, front, f"{front} -> {row.kept}", new_text=row.kept)
    return [rename, Change("also", old, front, line)]


def _word_line(db: SRSDatabase, code: str, kept: int, present: list[tuple[str, int]]) -> list[Change]:
    """The kept card's Also line for one word carded twice: it names only the spellings
    that are another word to the learner. One the converter decides (Cebuano's o/u,
    igsoon/igsuon, owner 2026-12-04) is not named, and the line the first apply
    wrote naming every other comes off."""
    key = get_spelling_key(code)
    unit = db.get_collocation_by_id(kept)[1].syntactic_unit
    named = [oid for o, oid in present if key is None or key(o) != key(unit.text)]
    first_apply = f"also: {', '.join(_spelled(db, oid) for _, oid in present)}"
    line = f"also: {', '.join(_spelled(db, oid) for oid in named)}" if named else ""
    current = next((f.html for f in unit.extras if f.label == "Also"), "")
    changes = []
    if first_apply != line and first_apply in current.split("; "):
        changes.append(Change("unalso", kept, unit.text, first_apply))
    return changes + (_also(db, kept, line) if line else [])


def _group(db: SRSDatabase, code: str, row: PlanRow) -> list[Change]:
    kept = _find(db, code, row.kept, row.word_class)
    if kept is None:
        return [Change("missing", None, row.kept, "no card")]
    others = [(o, _find(db, code, o, row.word_class)) for o in row.others]
    changes = [Change("missing", None, o, "no card") for o, oid in others if oid is None]
    present = [oid for _, oid in others if oid is not None]
    if not present:
        return changes
    if row.kind == "word":
        changes += _word_line(db, code, kept, [(o, oid) for o, oid in others if oid is not None])
    else:
        changes += _also(db, kept, f"also: {', '.join(_spelled(db, oid) for oid in present)}")
    for oid in present:
        if row.kind == "word":
            changes += _suspend(db, oid, (Direction.RECOGNITION, Direction.PRODUCTION))
        else:
            changes += _also(db, oid, f"also: {_spelled(db, kept)}")
            changes += _suspend(db, oid, (Direction.PRODUCTION,))
    return changes


def plan_changes(db: SRSDatabase, language_code: str, plan: list[PlanRow] | None = None) -> list[Change]:
    """Every change the apply would make, in order; reads only. Raises before anything on an ambiguity."""
    plan = load_plan(language_code) if plan is None else plan
    renames = [c for row in plan if row.kind == "rename" for c in _rename(db, language_code, row)]
    groups = [c for row in plan if row.kind != "rename" for c in _group(db, language_code, row)]
    return renames + groups


def apply_changes(db: SRSDatabase, changes: list[Change]) -> int:
    """Make *changes* through TT's own write paths. Returns how many were made."""
    made = 0
    for change in changes:
        if change.kind == "rename":
            unit = db.get_collocation_by_id(change.row_id)[1].syntactic_unit
            db.update_collocation_fields(change.row_id, text=change.new_text, translation=unit.translation)
        elif change.kind == "also":
            db.add_also_line(change.row_id, change.detail)
        elif change.kind == "unalso":
            db.remove_also_line(change.row_id, change.detail)
        elif change.kind == "suspend":
            db.set_suspended(change.row_id, True, change.direction)
        else:
            continue
        made += 1
    return made


def _backup(path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    target = path.with_name(f"{path.name}.pre-fau0.3-{stamp}")
    src, dst = sqlite3.connect(path), sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    return target


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--language", required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if not args.db.is_file():
        # SRSDatabase would create an empty DB there and report "nothing to change".
        parser.error(f"no database at {args.db}")

    db = SRSDatabase(str(args.db))
    changes = plan_changes(db, args.language)
    for change in changes:
        print(change.describe())
    counts = {kind: sum(c.kind == kind for c in changes) for kind in ("rename", "also", "unalso", "suspend", "missing")}
    print(" ".join(f"{k}={v}" for k, v in counts.items()))
    if not any(c.kind != "missing" for c in changes):
        print("nothing to change")
        return
    if not args.apply:
        print("DRY RUN: nothing written; --apply to make these changes")
        return
    backup = _backup(args.db)
    made = apply_changes(db, changes)
    print(f"APPLIED {made} changes; backup {backup}")


if __name__ == "__main__":  # pragma: no cover - CLI guard
    main()
