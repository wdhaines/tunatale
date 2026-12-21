"""The backfill_dictionary_extras CLI: a learner's TT DB with no Anki gets Wolff's layers (tunatale-h0q3.2)."""

from __future__ import annotations

import pytest

from app.cards.dictionary_extras import dictionary_extras
from app.models.syntactic_unit import BackField, SyntacticUnit
from app.srs.database import SRSDatabase
from scripts.backfill_dictionary_extras import main


def _unit(text: str, translation: str, **kw) -> SyntacticUnit:
    return SyntacticUnit(text=text, translation=translation, word_count=1, difficulty=1, source="corpus", **kw)


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "users" / "2" / "tunatale_ceb.db"
    path.parent.mkdir(parents=True)
    db = SRSDatabase(str(path))
    db.add_collocation(_unit("maayo", "good"), language_code="ceb")
    # A card from before the layers were filled at creation: the case this script is for.
    db.set_extras(db.get_collocation_id_by_guid(db.get_collocation("maayo").guid), ())
    db.add_collocation(_unit("xyzzy", "nothing"), language_code="ceb")
    # Already carries a layer (a hand fix, or a previous run): left alone.
    db.add_collocation(_unit("tulo", "three", extras=(BackField("Spelling", "tuló (hand)", "headword"),)), "ceb")
    # Unrelated extras on a card: kept, and the layers are added after them.
    db.add_collocation(_unit("tan-aw", "to look", extras=(BackField("Note", "n", "details"),)), "ceb")
    db.close()
    return path


def _extras(path, text):
    db = SRSDatabase(str(path))
    try:
        return db.get_collocation(text).syntactic_unit.extras
    finally:
        db.close()


def test_a_dry_run_reports_and_writes_nothing(db_path, capsys):
    assert main(["--db", str(db_path), "--language", "ceb"]) == 0
    out = capsys.readouterr().out
    assert "[DRY RUN]" in out and "would fill 2" in out and "1 already" in out
    assert "xyzzy\tnothing" in out
    assert _extras(db_path, "maayo") == ()
    assert not list(db_path.parent.glob("*.pre-h0q32-*"))


def test_apply_backs_up_then_fills_and_never_overwrites(db_path, capsys):
    assert main(["--db", str(db_path), "--language", "ceb", "--apply"]) == 0
    assert "[DONE]" in capsys.readouterr().out
    assert len(list(db_path.parent.glob("tunatale_ceb.db.pre-h0q32-*"))) == 1
    assert _extras(db_path, "maayo") == dictionary_extras("ceb", "maayo", "good")
    assert _extras(db_path, "tulo") == (BackField("Spelling", "tuló (hand)", "headword"),)
    assert _extras(db_path, "tan-aw") == (
        BackField("Note", "n", "details"),
        *dictionary_extras("ceb", "tan-aw", "to look"),
    )
    assert _extras(db_path, "xyzzy") == ()


def test_a_card_linked_to_anki_is_never_touched_and_the_rest_are(db_path, capsys):
    # Its note owns the extras, through the pull; a card not pushed yet has no note,
    # and nothing else brings it a dictionary change (tunatale-3a69).
    db = SRSDatabase(str(db_path))
    db.set_anki_ids(db.get_collocation("maayo").guid, 123, {})
    db.add_collocation(_unit("usa", "one", extras=(BackField("Spelling", "stale", "headword"),)), "ceb")
    db.set_anki_ids(db.get_collocation("usa").guid, 124, {})
    db.close()
    assert main(["--db", str(db_path), "--language", "ceb", "--apply", "--refresh"]) == 0
    out = capsys.readouterr().out
    assert "2 linked to Anki left alone" in out
    assert _extras(db_path, "maayo") == ()  # linked: not filled
    assert _extras(db_path, "usa") == (BackField("Spelling", "stale", "headword"),)  # linked: not refreshed
    assert _extras(db_path, "tulo") == dictionary_extras("ceb", "tulo", "three")  # unlinked: refreshed
    assert _extras(db_path, "tan-aw")[1:] == dictionary_extras("ceb", "tan-aw", "to look")  # unlinked: filled


def test_refuses_a_language_without_a_dictionary(db_path, capsys):
    assert main(["--db", str(db_path), "--language", "no"]) == 1
    assert "no dictionary" in capsys.readouterr().err


def test_refuses_a_missing_db(tmp_path, capsys):
    assert main(["--db", str(tmp_path / "nope.db"), "--language", "ceb"]) == 1
    assert "not found" in capsys.readouterr().err


def test_refresh_replaces_layers_that_differ_and_keeps_other_extras(db_path, capsys):
    assert main(["--db", str(db_path), "--language", "ceb", "--apply"]) == 0
    assert main(["--db", str(db_path), "--language", "ceb", "--apply", "--refresh"]) == 0
    out = capsys.readouterr().out
    assert "refreshed 1" in out  # tulo's hand-set layer
    assert _extras(db_path, "tulo") == dictionary_extras("ceb", "tulo", "three")
    assert _extras(db_path, "tan-aw") == (
        BackField("Note", "n", "details"),
        *dictionary_extras("ceb", "tan-aw", "to look"),
    )


def test_a_keyed_card_gets_the_short_form_of_its_own_sense(tmp_path, capsys):
    """tunatale-0rlg: the owner ta says nátò, the subject ta says kitá. Written the
    way a learner 2 card was before the field: extras empty, key set."""
    db_path = tmp_path / "ceb.db"
    db = SRSDatabase(str(db_path))
    db.add_collocation(
        SyntacticUnit(
            text="ta",
            translation="our (including you); by us",
            word_count=1,
            difficulty=1,
            source="user",
            disambig_key="genitive",
        ),
        language_code="ceb",
    )
    row = db.list_vocab_for_extras("ceb")[0]
    db.set_extras(row.id, ())
    assert main(["--db", str(db_path), "--language", "ceb", "--apply"]) == 0
    extras = db.list_vocab_for_extras("ceb")[0].extras
    assert BackField("Also", "short for nátò", "headword") in extras


def test_refresh_keeps_a_same_meaning_also_line(tmp_path, capsys):
    """The Also line also carries the same-meaning pairing (tunatale-fau0.2, 'also: áwto'), which
    the dictionary does not give. A refresh replaces the dictionary's part and keeps that line
    (tunatale-hzkt: a dry run on learner 2 would have dropped kotse/awto and nanay/inahan)."""
    path = tmp_path / "tunatale_ceb.db"
    db = SRSDatabase(str(path))
    db.add_collocation(_unit("kotse", "car", extras=(BackField("Also", "also: áwto", "headword"),)), "ceb")
    # The dictionary's part is stale ('short form: x'), and the pairing sits after it.
    db.add_collocation(
        _unit("dili", "not", extras=(BackField("Also", "short form: x; also: wala", "headword"),)), "ceb"
    )
    db.close()

    assert main(["--db", str(path), "--language", "ceb", "--apply", "--refresh"]) == 0

    assert _extras(path, "kotse") == (
        *dictionary_extras("ceb", "kotse", "car"),
        BackField("Also", "also: áwto", "headword"),
    )
    dili = dictionary_extras("ceb", "dili", "not")
    also = next(f for f in dili if f.label == "Also")
    assert _extras(path, "dili") == tuple(
        BackField("Also", f"{also.html}; also: wala", also.tier) if f is also else f for f in dili
    )
    # A second refresh finds nothing to do.
    assert main(["--db", str(path), "--language", "ceb", "--refresh"]) == 0
    assert "refreshed 0" in capsys.readouterr().out.splitlines()[-1]
