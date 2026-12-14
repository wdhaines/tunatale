"""The same-answer apply (tunatale-fau0.3, design O11-O13).

One script, dry run first, then the normal peer-sync: a merged word's other card
is suspended whole, a same-meaning partner's production card is suspended, both
notes name each other on the Also line, and Norwegian's comma fronts lose their
comma. Everything goes through TT's own suspend and field-edit paths, so the push
carries it to Anki: no graves, no schema change.
"""

from __future__ import annotations

import pytest

from app.cards.vocab_notetype import ALSO_FIELD, NORWEGIAN_VOCAB
from app.common.guid import compute_guid
from app.models.srs_item import Direction, SRSState
from app.models.syntactic_unit import BackField, SyntacticUnit
from app.plugins.anki_sync.apply_same_answer import (
    AmbiguousCardError,
    PlanRow,
    apply_changes,
    load_plan,
    main,
    plan_changes,
)
from app.plugins.anki_sync.sync import AnkiSync, OfflineWriter
from app.srs.database import SRSDatabase
from tests._helpers.anki_sync_create_new import FakeReader, _make_dual_collection_conn
from tests._helpers.col_crt import local_col_crt

_DECK, _DECK_ID, _MID = "0. Norwegian", 66662, 1000078


def _add(db: SRSDatabase, text: str, gloss: str = "x", *, code: str = "no", key: str = "", extras=()) -> int:
    unit = SyntacticUnit(
        text=text, translation=gloss, word_count=1, difficulty=1, source="user", disambig_key=key, extras=extras
    )
    db.add_collocation(unit, language_code=code)
    return db.get_collocation_id_by_guid(compute_guid(text, code, key))


def _state(db: SRSDatabase, cid: int, direction: Direction) -> tuple[str, bool]:
    ds = db.get_collocation_by_id(cid)[1].directions[direction]
    return ds.state.value, ds.dirty_fsrs


def _also(db: SRSDatabase, cid: int) -> str | None:
    return next((f.html for f in db.get_collocation_by_id(cid)[1].syntactic_unit.extras if f.label == ALSO_FIELD), None)


def _dirty(db: SRSDatabase, cid: int) -> set[str]:
    return {f for f in db.get_dirty_fields(db.get_collocation_by_id(cid)[1].guid).split(",") if f}


def _review(db: SRSDatabase, cid: int, direction: Direction, reps: int) -> None:
    with db._get_conn() as conn:
        conn.execute(
            "UPDATE collocation_directions SET state = ?, reps = ?, dirty_fsrs = 0 "
            "WHERE collocation_id = ? AND direction = ?",
            (SRSState.REVIEW.value, reps, cid, direction.value),
        )
        conn.commit()


def _dump(db: SRSDatabase) -> list[tuple]:
    with db._get_conn() as conn:
        return [
            tuple(r)
            for table in ("collocations", "collocation_directions")
            for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2")  # noqa: S608 - fixed names
        ]


_PLAN = [
    PlanRow("word", "sen", ("sein",), "", ""),
    PlanRow("meaning", "selskap", ("firma", "bedrift"), "noun", ""),
    PlanRow("meaning", "klare", ("greie",), "verb", ""),
    PlanRow("meaning", "ting", ("greie",), "noun", ""),
    PlanRow("rename", "fram", ("frem",), "adverb", ""),
]


def _deck(db: SRSDatabase) -> dict[str, int]:
    ids = {
        "sen": _add(db, "sen", "late", key="adjective"),
        "sein": _add(db, "sein", "late"),
        "selskap": _add(db, "selskap", "company", key="noun"),
        "firma": _add(db, "firma", "company", key="noun"),
        "bedrift": _add(db, "bedrift", "company", key="noun"),
        "klare": _add(db, "klare", "manage", key="verb"),
        "greie_v": _add(db, "greie", "manage", key="verb"),
        "ting": _add(db, "ting", "thing", key="noun"),
        "greie_n": _add(db, "greie", "thing", key="noun"),
        "fram": _add(db, "fram, frem", "forward", key="adverb"),
    }
    _review(db, ids["sein"], Direction.PRODUCTION, 18)
    return ids


# ── O11: the dry run is the table and writes nothing ─────────────────────────


def test_the_dry_run_lists_every_change_and_writes_nothing():
    db = SRSDatabase(":memory:")
    ids = _deck(db)
    before = _dump(db)

    changes = plan_changes(db, "no", _PLAN)

    assert _dump(db) == before
    assert [(c.kind, c.row_id, c.detail) for c in changes] == [
        ("rename", ids["fram"], "fram, frem -> fram"),
        ("also", ids["fram"], "also: frem"),
        ("also", ids["sen"], "also: sein"),
        ("suspend", ids["sein"], "recognition (0 reviews)"),
        ("suspend", ids["sein"], "production (18 reviews)"),
        ("also", ids["selskap"], "also: firma, bedrift"),
        ("also", ids["firma"], "also: selskap"),
        ("suspend", ids["firma"], "production (0 reviews)"),
        ("also", ids["bedrift"], "also: selskap"),
        ("suspend", ids["bedrift"], "production (0 reviews)"),
        ("also", ids["klare"], "also: greie"),
        ("also", ids["greie_v"], "also: klare"),
        ("suspend", ids["greie_v"], "production (0 reviews)"),
        ("also", ids["ting"], "also: greie"),
        ("also", ids["greie_n"], "also: ting"),
        ("suspend", ids["greie_n"], "production (0 reviews)"),
    ]


# ── the apply ────────────────────────────────────────────────────────────────


def test_the_apply_suspends_names_and_renames_through_tts_own_paths():
    db = SRSDatabase(":memory:")
    ids = _deck(db)

    apply_changes(db, plan_changes(db, "no", _PLAN))

    assert _state(db, ids["sein"], Direction.RECOGNITION) == ("suspended", True)
    assert _state(db, ids["sein"], Direction.PRODUCTION) == ("suspended", True)
    assert db.get_collocation_by_id(ids["sein"])[1].directions[Direction.PRODUCTION].reps == 18  # set aside, kept
    for word in ("firma", "bedrift", "greie_v", "greie_n"):
        assert _state(db, ids[word], Direction.PRODUCTION) == ("suspended", True), word
        assert _state(db, ids[word], Direction.RECOGNITION) == ("new", False), word
    for word in ("sen", "selskap", "klare", "ting"):
        assert _state(db, ids[word], Direction.PRODUCTION) == ("new", False), word
    assert _also(db, ids["sen"]) == "also: sein"
    assert _also(db, ids["selskap"]) == "also: firma, bedrift"
    assert _also(db, ids["greie_v"]) == "also: klare"
    assert _also(db, ids["greie_n"]) == "also: ting"
    assert "also" in _dirty(db, ids["selskap"]) and "also" in _dirty(db, ids["firma"])

    fram = db.get_collocation_by_id(ids["fram"])
    assert fram[1].syntactic_unit.text == "fram"
    assert fram[1].guid == compute_guid("fram", "no", "adverb")
    assert _also(db, ids["fram"]) == "also: frem"
    assert {"text", "also"} <= _dirty(db, ids["fram"])
    with db._get_conn() as conn:
        assert conn.execute("SELECT lemma FROM collocations WHERE id = ?", (ids["fram"],)).fetchone()[0] == "fram"


def test_after_the_rename_every_spelling_finds_the_card_by_lemma():
    """The reviewer's fau0.3 check: a renamed main is reachable by lemma, and its variant through it."""
    from app.srs.transcript import choose_lemma_card

    db = SRSDatabase(":memory:")
    ids = _deck(db)
    apply_changes(db, plan_changes(db, "no", _PLAN))
    for token in ("fram", "frem"):
        assert choose_lemma_card(db, token, None, None, "no").card[0] == ids["fram"], token


# ── O13: a second run changes nothing ────────────────────────────────────────


def test_a_second_run_plans_nothing():
    db = SRSDatabase(":memory:")
    _deck(db)
    apply_changes(db, plan_changes(db, "no", _PLAN))
    assert plan_changes(db, "no", _PLAN) == []


# ── refusals and gaps ────────────────────────────────────────────────────────


def test_an_ambiguous_word_refuses_before_anything_is_written():
    db = SRSDatabase(":memory:")
    _add(db, "selskap", "company", key="noun")
    _add(db, "firma", "company", key="noun")
    _add(db, "firma", "firm", key="noun2")  # two cards of the class-less ask below
    before = _dump(db)
    with pytest.raises(AmbiguousCardError, match="firma"):
        plan_changes(db, "no", [PlanRow("meaning", "selskap", ("firma",), "", "")])
    assert _dump(db) == before


def test_a_class_picks_one_sense_and_an_unkeyed_card_wins_among_senses():
    """The live shape of Cebuano dayon: 615 'immediately' unkeyed, 913 'come in' keyed. Words
    outside the same-meaning table here, so the mint rule does not pair them first."""
    db = SRSDatabase(":memory:")
    plain = _add(db, "dagan", "run", code="ceb")
    keyed = _add(db, "dagan", "flow", code="ceb", key="flow")
    other = _add(db, "lumba", "run, race", code="ceb")
    changes = plan_changes(db, "ceb", [PlanRow("meaning", "dagan", ("lumba",), "", "")])
    assert {c.row_id for c in changes} == {plain, other}
    assert keyed not in {c.row_id for c in changes}


def test_a_missing_card_is_reported_and_its_partner_left_alone():
    """Learner 2 holds only some of the words; a pair with one side missing is no pair, and a
    merged word whose kept card is missing must not lose its only card."""
    db = SRSDatabase(":memory:")
    sein = _add(db, "sein", "late")
    synes = _add(db, "synes", "think", key="verb")
    plan = [PlanRow("word", "sen", ("sein",), "", ""), PlanRow("meaning", "mene", ("synes",), "verb", "")]
    changes = plan_changes(db, "no", plan)
    assert [(c.kind, c.text) for c in changes] == [("missing", "sen"), ("missing", "mene")]
    apply_changes(db, changes)
    assert _state(db, sein, Direction.PRODUCTION) == ("new", False)
    assert _state(db, synes, Direction.PRODUCTION) == ("new", False)


def test_a_missing_other_still_lets_the_rest_of_its_group_apply():
    db = SRSDatabase(":memory:")
    selskap = _add(db, "selskap", "company", key="noun")
    firma = _add(db, "firma", "company", key="noun")
    changes = plan_changes(db, "no", [PlanRow("meaning", "selskap", ("firma", "bedrift"), "noun", "")])
    assert [(c.kind, c.row_id or c.text, c.detail) for c in changes] == [
        ("missing", "bedrift", "no card"),
        ("also", selskap, "also: firma"),
        ("also", firma, "also: selskap"),
        ("suspend", firma, "production (0 reviews)"),
    ]


def test_a_rename_onto_an_existing_front_refuses():
    db = SRSDatabase(":memory:")
    _add(db, "fram, frem", "forward", key="adverb")
    _add(db, "fram", "forward", key="adverb")
    with pytest.raises(AmbiguousCardError, match="fram"):
        plan_changes(db, "no", [PlanRow("rename", "fram", ("frem",), "adverb", "")])


def test_an_existing_line_is_kept_and_cebuano_uses_wolffs_marks():
    db = SRSDatabase(":memory:")
    ospital = _add(db, "ospital", "hospital", code="ceb", extras=(BackField(ALSO_FIELD, "short form: x", "headword"),))
    _add(db, "hospital", "hospital", code="ceb")
    apply_changes(db, plan_changes(db, "ceb", [PlanRow("word", "ospital", ("hospital",), "", "")]))
    assert _also(db, ospital) == "short form: x; also: hospitál"


def test_an_already_suspended_card_is_not_planned_again():
    db = SRSDatabase(":memory:")
    _add(db, "ospital", "hospital", code="ceb")
    hospital = _add(db, "hospital", "hospital", code="ceb")
    db.set_suspended(hospital, True)
    changes = plan_changes(db, "ceb", [PlanRow("word", "ospital", ("hospital",), "", "")])
    assert [c.kind for c in changes] == ["also"]


# ── a spelling the converter decides is no second word (owner, 2026-12-04) ──


def test_an_o_u_spelling_is_suspended_but_never_named():
    db = SRSDatabase(":memory:")
    igsuon = _add(db, "igsuon", "sibling", code="ceb", extras=(BackField("Spelling", "igsûon", "headword"),))
    igsoon = _add(db, "igsoon", "sibling", code="ceb", extras=(BackField("Spelling", "igsôon", "headword"),))
    changes = plan_changes(db, "ceb", [PlanRow("word", "igsuon", ("igsoon",), "", "")])
    assert [(c.kind, c.row_id) for c in changes] == [("suspend", igsoon), ("suspend", igsoon)]
    apply_changes(db, changes)
    assert _also(db, igsuon) is None


def test_the_line_an_earlier_apply_wrote_comes_off_and_flags_the_push():
    db = SRSDatabase(":memory:")
    spelling = BackField("Spelling", "igsûon", "headword")
    igsuon = _add(
        db, "igsuon", "sibling", code="ceb", extras=(spelling, BackField(ALSO_FIELD, "also: igsôon", "headword"))
    )
    igsoon = _add(db, "igsoon", "sibling", code="ceb", extras=(BackField("Spelling", "igsôon", "headword"),))
    db.set_suspended(igsoon, True)
    plan = [PlanRow("word", "igsuon", ("igsoon",), "", "")]

    changes = plan_changes(db, "ceb", plan)
    assert [(c.kind, c.row_id, c.detail) for c in changes] == [("unalso", igsuon, "also: igsôon")]
    assert apply_changes(db, changes) == 1
    assert _also(db, igsuon) is None
    assert _dirty(db, igsuon) == {"also"}
    assert db.get_collocation_by_id(igsuon)[1].syntactic_unit.extras == (spelling,)
    assert plan_changes(db, "ceb", plan) == []


def test_only_the_collapsed_line_comes_off_a_shared_also_line():
    db = SRSDatabase(":memory:")
    line = BackField(ALSO_FIELD, "short form: x; also: igsôon", "headword")
    igsuon = _add(db, "igsuon", "sibling", code="ceb", extras=(line,))
    _add(db, "igsoon", "sibling", code="ceb", extras=(BackField("Spelling", "igsôon", "headword"),))
    apply_changes(db, plan_changes(db, "ceb", [PlanRow("word", "igsuon", ("igsoon",), "", "")]))
    assert _also(db, igsuon) == "short form: x"


def test_removing_a_line_that_is_not_there_writes_nothing():
    db = SRSDatabase(":memory:")
    sen = _add(db, "sen", "late")
    assert db.remove_also_line(sen, "also: sein") is False
    db.add_also_line(sen, "also: syv")
    assert db.remove_also_line(sen, "also: sein") is False
    assert _also(db, sen) == "also: syv"


# ── the committed plans ──────────────────────────────────────────────────────


def test_the_committed_plans_hold_the_designs_counts():
    no, ceb = load_plan("no"), load_plan("ceb")
    assert sum(len(r.others) for r in no if r.kind == "meaning") == 41  # 5 sorted + 36 from the groups
    assert [r.kept for r in no if r.kind == "word"] == ["sen", "sju", "trøtt"]
    assert len([r for r in no if r.kind == "rename"]) == 10
    assert len([r for r in ceb if r.kind == "meaning"]) == 14
    # iiwm.9 (owner 2026-12-03): ngadto keeps the production card, it has the reviews.
    assert PlanRow("meaning", "ngadto", ("didto",), "", "Wolff 2 A 1; ngadto has the reviews") in ceb
    assert [r.kept for r in ceb if r.kind == "word"] == ["ospital", "igsuon"]
    assert load_plan("sl") == []


# ── through the real writer: the push carries it, nothing else moves ────────


def _collection():
    conn = _make_dual_collection_conn()
    conn.execute("INSERT INTO decks VALUES (?, ?, 0, 0, x'')", (_DECK_ID, _DECK))
    conn.execute("INSERT INTO notetypes VALUES (?, ?, 0, 0, x'')", (_MID, NORWEGIAN_VOCAB.name))
    conn.executemany(
        "INSERT INTO fields VALUES (?, ?, ?, x'')", [(_MID, i, n) for i, n in enumerate(NORWEGIAN_VOCAB.field_names)]
    )
    conn.executemany(
        "INSERT INTO templates VALUES (?, ?, ?, 0, 0, x'')", [(_MID, 0, "Recognition"), (_MID, 1, "Production")]
    )
    conn.execute("CREATE TABLE IF NOT EXISTS graves (oid INTEGER, type INTEGER, usn INTEGER)")
    conn.commit()
    return conn


async def test_the_push_writes_queue_minus_one_the_line_and_the_new_front():
    db = SRSDatabase(":memory:")
    ids = _deck(db)
    conn = _collection()
    sync = AnkiSync(
        _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=OfflineWriter(conn), language_code="no"
    )
    await sync.sync_create_new(deck_name=_DECK, model_name=NORWEGIAN_VOCAB.name)
    with db._get_conn() as tt:  # Anki holds sein's reviews before the apply, as live
        tt.execute("UPDATE collocation_directions SET dirty_fsrs = 1 WHERE collocation_id = ?", (ids["sein"],))
        tt.commit()
    sync.sync_push()
    scm = conn.execute("SELECT scm FROM col").fetchone()[0]
    revlog = conn.execute("SELECT COUNT(*) FROM revlog").fetchone()[0]

    apply_changes(db, plan_changes(db, "no", _PLAN))
    sync.sync_push()

    def note(cid: int) -> tuple[dict[str, str], dict[int, int]]:
        nid = db.get_collocation_by_id(cid)[1].anki_note_id
        flds = conn.execute("SELECT flds FROM notes WHERE id = ?", (nid,)).fetchone()[0]
        queues = {r["ord"]: r["queue"] for r in conn.execute("SELECT ord, queue FROM cards WHERE nid = ?", (nid,))}
        return dict(zip(NORWEGIAN_VOCAB.field_names, flds.split("\x1f"), strict=True)), queues

    assert note(ids["sein"])[1] == {0: -1, 1: -1}
    assert note(ids["firma"])[1] == {0: 0, 1: -1}
    assert note(ids["selskap"]) == ({**note(ids["selskap"])[0], ALSO_FIELD: "also: firma, bedrift"}, {0: 0, 1: 0})
    fram_fields, fram_queues = note(ids["fram"])
    assert (fram_fields["Norwegian"], fram_fields[ALSO_FIELD], fram_queues) == ("fram", "also: frem", {0: 0, 1: 0})
    assert conn.execute("SELECT scm FROM col").fetchone()[0] == scm
    assert conn.execute("SELECT COUNT(*) FROM revlog").fetchone()[0] == revlog
    assert conn.execute("SELECT COUNT(*) FROM graves").fetchone()[0] == 0
    with db._get_conn() as tt:
        assert tt.execute("SELECT COUNT(*) FROM collocations WHERE dirty_fields != ''").fetchone()[0] == 0
        assert tt.execute("SELECT COUNT(*) FROM collocation_directions WHERE dirty_fsrs = 1").fetchone()[0] == 0


async def test_the_push_clears_the_anki_field_when_the_line_comes_off():
    db = SRSDatabase(":memory:")
    sen = _add(db, "sen", "late", key="adjective")
    conn = _collection()
    sync = AnkiSync(
        _anki_col_crt=local_col_crt(), db=db, _reader=FakeReader(), _writer=OfflineWriter(conn), language_code="no"
    )
    db.add_also_line(sen, "also: sein")
    await sync.sync_create_new(deck_name=_DECK, model_name=NORWEGIAN_VOCAB.name)
    sync.sync_push()
    nid = db.get_collocation_by_id(sen)[1].anki_note_id

    def also_field() -> str:
        flds = conn.execute("SELECT flds FROM notes WHERE id = ?", (nid,)).fetchone()[0]
        return dict(zip(NORWEGIAN_VOCAB.field_names, flds.split("\x1f"), strict=True))[ALSO_FIELD]

    assert also_field() == "also: sein"
    assert db.remove_also_line(sen, "also: sein") is True
    sync.sync_push()
    assert also_field() == ""


# ── the command ──────────────────────────────────────────────────────────────


def test_the_command_dry_runs_by_default_and_backs_up_before_an_apply(tmp_path, capsys):
    path = tmp_path / "tunatale_no.db"
    db = SRSDatabase(f"sqlite:///{path}")
    sein = _add(db, "sein", "late")
    _add(db, "sen", "late", key="adjective")

    main(["--language", "no", "--db", str(path)])
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "suspend" in out and "sein" in out
    assert _state(db, sein, Direction.PRODUCTION) == ("new", False)
    assert list(tmp_path.glob("*.pre-fau0.3-*")) == []

    main(["--language", "no", "--db", str(path), "--apply"])
    assert "APPLIED" in capsys.readouterr().out
    assert _state(db, sein, Direction.PRODUCTION) == ("suspended", True)
    (backup,) = tmp_path.glob("tunatale_no.db.pre-fau0.3-*")
    assert _state(SRSDatabase(f"sqlite:///{backup}"), sein, Direction.PRODUCTION) == ("new", False)

    main(["--language", "no", "--db", str(path), "--apply"])
    assert "nothing to change" in capsys.readouterr().out


def test_the_command_refuses_a_path_with_no_database(tmp_path):
    """A mistyped path must not become an empty DB that reports 'nothing to change'."""
    with pytest.raises(SystemExit):
        main(["--language", "no", "--db", str(tmp_path / "missing.db")])
    assert not (tmp_path / "missing.db").exists()


def test_a_group_whose_others_are_all_missing_changes_nothing():
    db = SRSDatabase(":memory:")
    _add(db, "selskap", "company", key="noun")
    changes = plan_changes(db, "no", [PlanRow("meaning", "selskap", ("firma", "bedrift"), "noun", "")])
    assert [(c.kind, c.text) for c in changes] == [("missing", "firma"), ("missing", "bedrift")]


def test_adding_a_line_that_is_there_writes_nothing():
    db = SRSDatabase(":memory:")
    sen = _add(db, "sen", "late")
    assert db.add_also_line(sen, "also: sein") is True
    with db._get_conn() as conn:
        conn.execute("UPDATE collocations SET dirty_fields = '' WHERE id = ?", (sen,))
        conn.commit()
    assert db.add_also_line(sen, "also: sein") is False
    assert _dirty(db, sen) == set()
