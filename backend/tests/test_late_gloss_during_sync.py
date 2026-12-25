"""A meaning that changes while a sync runs, or after the card is in Anki, takes the whole back with it (tunatale-fau0.10).

The mint writes a Cebuano note's dictionary layers (Spelling, Meaning, Verb, Details,
Dictionary entry) from the meaning it read. A gloss that landed after that read was pushed
alone, so the note kept the old meaning's layers and the pull copied them back into TT.

The race is driven by landing the write at chosen points of one sync, not by two threads.
"""

from __future__ import annotations

import pytest

from app.cards.dictionary_extras import also_line, dictionary_extras
from app.cards.vocab_notetype import ALSO_FIELD, CEBUANO_VOCAB, NORWEGIAN_VOCAB
from app.common.guid import compute_guid
from app.models.srs_item import Direction
from app.models.syntactic_unit import SyntacticUnit
from app.plugins.anki_sync.sync import AnkiSync, OfflineReader, OfflineWriter
from app.srs.database import SRSDatabase
from tests._helpers.col_crt import col_crt_of
from tests.test_anki_sync_create_new import _CEB_DECK, _make_cebuano_collection_conn
from tests.test_same_meaning_mint import _NO_DECK, _norwegian_collection

_COLLECTIONS = {
    "ceb": (_make_cebuano_collection_conn, _CEB_DECK, CEBUANO_VOCAB.name),
    "no": (_norwegian_collection, _NO_DECK, NORWEGIAN_VOCAB.name),
}
_LANDINGS = [
    "before the sync",
    "in the media fetch",
    "just before the note",
    "note made, not linked",
    "after the link",
    "after the push",
]
# Between the push and the pull the change is lost instead: the pull finds Anki's English
# differing from a flagged one, records the conflict and takes Anki's.
_BEFORE_THE_PUSH = _LANDINGS[:-1]


class _Synced:
    """A TT deck and its collection, synced through the real reader, writer and engine."""

    def __init__(self, code: str = "ceb") -> None:
        make, self.deck, self.model = _COLLECTIONS[code]
        self.code, self.db, self.conn = code, SRSDatabase(":memory:"), make()

    def add(self, text: str, translation: str, disambig_key: str = "") -> int:
        unit = SyntacticUnit(
            text=text,
            translation=translation,
            word_count=1,
            difficulty=1,
            source="user",
            disambig_key=disambig_key,
        )
        self.db.add_collocation(unit, language_code=self.code)
        return self.db.get_collocation_id_by_guid(compute_guid(text, self.code, disambig_key))

    def item(self, cid: int):
        return self.db.get_collocation_by_id(cid)[1]

    async def sync(self, land=None, when: str = "") -> None:
        """One create, push and pull; *land* runs at the point *when* names."""

        def at(point: str) -> None:
            if point == when:
                land()

        writer = OfflineWriter(self.conn)
        real_create = writer.create_note

        def create_note(*args, **kwargs):
            at("just before the note")
            made = real_create(*args, **kwargs)
            at("note made, not linked")
            return made

        async def media(*args, **kwargs):
            at("in the media fetch")

        writer.create_note = create_note
        engine = AnkiSync(
            _anki_col_crt=col_crt_of(self.conn),
            db=self.db,
            _reader=OfflineReader(self.conn, self.deck, language_code=self.code),
            _writer=writer,
            language_code=self.code,
        )
        at("before the sync")
        await engine.sync_create_new(deck_name=self.deck, model_name=self.model, _media_fn=media)
        at("after the link")
        engine.sync_push()
        at("after the push")
        engine.sync_pull()

    def note(self, cid: int) -> dict[str, str]:
        nid = self.item(cid).anki_note_id
        mid, flds = self.conn.execute("SELECT mid, flds FROM notes WHERE id = ?", (nid,)).fetchone()
        names = [r[0] for r in self.conn.execute("SELECT name FROM fields WHERE ntid = ? ORDER BY ord", (mid,))]
        return dict(zip(names, flds.split("\x1f"), strict=True))

    def write_note(self, cid: int, **fields: str) -> None:
        """What the learner typed in Anki."""
        flds = "\x1f".join({**self.note(cid), **fields}.values())
        self.conn.execute("UPDATE notes SET flds = ? WHERE id = ?", (flds, self.item(cid).anki_note_id))

    def production_queue(self, cid: int) -> int:
        nid = self.item(cid).anki_note_id
        return self.conn.execute("SELECT queue FROM cards WHERE nid = ? AND ord = 1", (nid,)).fetchone()[0]


def _layers(extras) -> dict[str, str]:
    return {f.label: f.html for f in extras if f.label != ALSO_FIELD}


def _note_layers(note: dict[str, str]) -> dict[str, str]:
    names = ("Spelling", "Meaning", "Verb", "Details", "Dictionary entry")
    return {n: note[n] for n in names if note[n]}


class TestTheBackFollowsTheMeaning:
    @pytest.mark.parametrize("when", _BEFORE_THE_PUSH)
    @pytest.mark.parametrize(
        ("word", "first", "final"),
        [("balay", "zzz", "house"), ("tulo", "zzz", "three"), ("dayon", "come in", "immediately")],
    )
    async def test_a_gloss_that_lands_during_the_mints_sync(self, word, first, final, when):
        s = _Synced()
        cid = s.add(word, first)
        guid = s.item(cid).guid
        want = _layers(dictionary_extras("ceb", word, final))
        assert want and want != _layers(dictionary_extras("ceb", word, first)), "control: the two backs differ"

        landed = []

        def land():
            landed.append(s.db.set_translation_dirty(guid, final, unless_changed_from=first))

        await s.sync(land, when)
        assert landed == [True]

        assert s.note(cid)["English"] == s.item(cid).syntactic_unit.translation == final
        assert _layers(s.item(cid).syntactic_unit.extras) == want
        assert _note_layers(s.note(cid)) == want

    async def test_a_meaning_edited_in_tt_on_a_card_already_in_anki(self):
        s = _Synced()
        cid = s.add("dayon", "come in")
        await s.sync()
        s.db.update_collocation_fields(cid, text="dayon", translation="immediately")
        await s.sync()
        want = _layers(dictionary_extras("ceb", "dayon", "immediately"))
        assert _layers(s.item(cid).syntactic_unit.extras) == _note_layers(s.note(cid)) == want

    async def test_a_layer_the_new_meaning_does_not_have_is_cleared(self):
        s = _Synced()
        cid = s.add("anak", "zzz")
        await s.sync()
        s.write_note(cid, Verb="the old meaning's verb line")
        want = _layers(dictionary_extras("ceb", "anak", "son, daughter"))
        assert want and "Verb" not in want, "control"
        s.db.update_collocation_fields(cid, text="anak", translation="son, daughter")
        await s.sync()
        assert s.note(cid)["Verb"] == ""

    async def test_a_word_the_dictionary_does_not_have_keeps_what_the_note_holds(self):
        s = _Synced()
        cid = s.add("qqxzy", "first")
        assert dictionary_extras("ceb", "qqxzy", "second") == (), "control"
        await s.sync()
        s.write_note(cid, Meaning="typed by hand")
        s.db.update_collocation_fields(cid, text="qqxzy", translation="second")
        await s.sync()
        assert (s.note(cid)["English"], s.note(cid)["Meaning"]) == ("second", "typed by hand")

    @pytest.mark.parametrize(
        ("word", "old", "new"),
        [
            ("mo", "you (plural)", "you"),
            ("mi", "we (not including you)", "us"),
            ("kini", "this (near you and me)", "these"),
            ("dayon", "come in", "qqzz"),
        ],
    )
    async def test_a_meaning_the_dictionary_cannot_match_keeps_the_back(self, word, old, new):
        """A short-form pair's Also line comes whatever the English is: alone it is no answer (review of PR 687)."""
        s = _Synced()
        cid = s.add(word, old)
        await s.sync()
        before = _note_layers(s.note(cid))
        assert before, "control: it has a back"
        assert _layers(dictionary_extras("ceb", word, new)) == {}, "control: no answer for the new meaning"
        s.db.update_collocation_fields(cid, text=word, translation=new)
        await s.sync()
        assert s.note(cid)["English"] == new
        assert _note_layers(s.note(cid)) == _layers(s.item(cid).syntactic_unit.extras) == before

    async def test_the_also_line_stays_under_its_own_rule(self):
        s = _Synced()
        cid = s.add("dayon", "come in")
        await s.sync()
        s.write_note(cid, Also="also: typed")
        s.db.update_collocation_fields(cid, text="dayon", translation="immediately")
        await s.sync()
        assert s.note(cid)["Also"] == "also: typed"

    async def test_another_notetype_with_the_same_field_name_is_left_alone(self):
        """An imported deck's own Meaning field is not the dictionary's."""
        s = _Synced()
        cid = s.add("dayon", "come in")
        await s.sync()
        s.write_note(cid, Meaning="the import's own")
        s.conn.execute("UPDATE notetypes SET name = 'Imported' WHERE name = ?", (CEBUANO_VOCAB.name,))
        s.db.update_collocation_fields(cid, text="dayon", translation="immediately")
        _push_alone(s)
        assert (s.note(cid)["English"], s.note(cid)["Meaning"]) == ("immediately", "the import's own")

    async def test_a_language_with_no_dictionary_pushes_its_meaning_alone(self):
        s = _Synced("no")
        cid = s.add("mene", "say")
        await s.sync()
        before = s.note(cid)
        s.db.update_collocation_fields(cid, text="mene", translation="think")
        await s.sync()
        assert s.note(cid) == {**before, "English": "think"}


def _push_alone(s: _Synced) -> None:
    """The push alone: the reader skips a notetype it has no profile for."""
    AnkiSync(
        _anki_col_crt=col_crt_of(s.conn),
        db=s.db,
        _reader=OfflineReader(s.conn, s.deck, language_code=s.code),
        _writer=OfflineWriter(s.conn),
        language_code=s.code,
    ).sync_push()


@pytest.mark.parametrize("when", _LANDINGS)
@pytest.mark.parametrize(
    ("code", "have", "have_en", "new", "first", "final", "paired"),
    [
        ("no", "mene", "think", "synes", "zzz", "think", True),
        ("no", "mene", "come in", "synes", "come in", "zzz", False),
        ("ceb", "dayon", "think", "gilayon", "zzz", "think", True),
        ("ceb", "dayon", "come in", "gilayon", "come in", "zzz", False),
        ("ceb", "dayon", "immediately, right away", "gilayon", "right now", "immediately", True),
        ("ceb", "dayon", "come in, immediately", "gilayon", "immediately", "at once", False),
        ("ceb", "gahapon", "yesterday", "kagahapon", "one's past", "yesterday", True),
        ("ceb", "gahapon", "yesterday", "kagahapon", "yesterday", "the past", False),
    ],
)
async def test_both_apps_agree_on_the_pair_wherever_the_gloss_lands(
    code, have, have_en, new, first, final, paired, when
):
    """The review of #651's 48 cases: the production card, the Also line and the flags, two syncs later."""
    s = _Synced(code)
    partner = s.add(have, have_en)
    await s.sync()
    cid = s.add(new, first)
    guid = s.item(cid).guid
    landed = []
    await s.sync(lambda: landed.append(s.db.set_translation_dirty(guid, final, unless_changed_from=first)), when)
    assert landed == [True]
    await s.sync()
    await s.sync()

    for i in (partner, cid):
        item, note = s.item(i), s.note(i)
        production = item.directions[Direction.PRODUCTION]
        assert (production.state.value == "suspended") == (s.production_queue(i) == -1)
        assert (also_line(item.syntactic_unit.extras) or "") == note[ALSO_FIELD]
        assert not production.dirty_fsrs
        assert not s.db.get_dirty_fields(item.guid)
    assert s.note(cid)["English"] == (final if when in _BEFORE_THE_PUSH else first)
    if when in _LANDINGS[:4]:  # not linked yet, so the late gloss pairs it as an insert would
        assert (s.production_queue(cid) == -1) is paired
