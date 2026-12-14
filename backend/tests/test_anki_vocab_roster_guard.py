"""A sync refuses a collection whose vocab notetype lacks a field TT declares (tunatale-fau0.1, review A1).

``create_note`` builds a note's fields from the COLLECTION's field names, so a field
TT writes and the notetype lacks is dropped without a word: new code syncing before
``add_also_field`` has run would mint Cebuano cards with no short-form line, and the
pull would heal the line off 25 existing cards. The sync stops instead, naming the
migration, before any phase reads or writes.
"""

from __future__ import annotations

import dataclasses
import sqlite3

import pytest

from app.cards.vocab_notetype import CEBUANO_VOCAB, LEGACY_SHORT_FORM_FIELD, NORWEGIAN_VOCAB, create_vocab_notetype
from app.plugins.anki_sync.sync import AnkiSync, OfflineReader, VocabRosterError
from app.srs.database import SRSDatabase
from tests._helpers.anki_sync_pull import FakeWriter
from tests._helpers.col_crt import local_col_crt

_SCHEMA = """
    CREATE TABLE notetypes (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB);
    CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT, config BLOB, PRIMARY KEY (ntid, ord));
    CREATE TABLE templates (ntid INTEGER, ord INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB,
        PRIMARY KEY (ntid, ord));
"""


def _sync(conn: sqlite3.Connection, code: str) -> AnkiSync:
    return AnkiSync(
        # These collections are a notetypes table only, no col, so there is no crt of theirs to pass.
        _anki_col_crt=local_col_crt(),
        db=SRSDatabase(":memory:"),
        _reader=OfflineReader(conn, "Deck", language_code=code),
        _writer=FakeWriter(),
        language_code=code,
    )


def _collection(vocab=None, extra: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(_SCHEMA)
    if vocab is not None:
        create_vocab_notetype(conn, vocab, 1, 1)
    if extra is not None:
        conn.execute("INSERT INTO fields VALUES (1, 99, ?, x'')", (extra,))
    return conn


def test_the_live_cebuano_roster_before_the_migration_is_refused_naming_it():
    conn = _collection(dataclasses.replace(CEBUANO_VOCAB, also=False), extra=LEGACY_SHORT_FORM_FIELD)
    with pytest.raises(VocabRosterError, match="add_also_field") as e:
        _sync(conn, "ceb").check_vocab_notetype_roster()
    assert "'Also'" in str(e.value)


def test_a_norwegian_notetype_without_the_field_is_refused():
    conn = _collection(dataclasses.replace(NORWEGIAN_VOCAB, also=False))
    with pytest.raises(VocabRosterError, match="Norwegian Vocabulary"):
        _sync(conn, "no").check_vocab_notetype_roster()


@pytest.mark.parametrize(("vocab", "code"), [(CEBUANO_VOCAB, "ceb"), (NORWEGIAN_VOCAB, "no")])
def test_a_migrated_roster_passes(vocab, code):
    _sync(_collection(vocab), code).check_vocab_notetype_roster()


def test_a_collection_without_the_notetype_passes():
    """Nothing to drop a field from: the notetype is made by its own migration."""
    _sync(_collection(), "no").check_vocab_notetype_roster()


def test_a_language_with_no_vocab_notetype_passes():
    _sync(_collection(), "en").check_vocab_notetype_roster()


def test_a_collection_with_no_notetypes_table_passes():
    conn = sqlite3.connect(":memory:")
    _sync(conn, "no").check_vocab_notetype_roster()
