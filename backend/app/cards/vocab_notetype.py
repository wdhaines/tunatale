"""TT-managed vocabulary notetypes (one per language).

A :class:`VocabNotetype` describes the Anki notetype that TunaTale *mints its
own* cards into for a language — field layout (ord order), the L2/sort field,
and the two card templates (Recognition ord 0, Production ord 1). This is the
*write* side: it is what ``OfflineWriter.create_note`` serializes into and what
the per-language ``create_vocab_notetype`` migration builds in the collection.

The user's *imported* deck may use a different, curated notetype (e.g.
Norwegian's 17-field "6000 Most Frequent Norwegian Words", recognition-only) —
that is the *read* side, handled by ``field_map.NotetypeProfile``. TT never
mints into the imported notetype; new TT cards go into the language's
``VocabNotetype`` so production cards + an Image field fit cleanly.

The Slovene definition reproduces the existing "Slovene Vocabulary" notetype's
field order exactly so the write path stays byte-identical for Slovene.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.srs.anki_mirror.protobuf_wire import encode_tag, encode_varint, encode_varint_field

# Shared field roster for TT vocab notetypes. Only the L2 (first) field name
# differs between languages; the rest are identical so the write path is uniform.
_TAIL_FIELDS: tuple[str, ...] = ("English", "Audio", "Image", "Grammar", "Note", "DisambigKey")

# A dictionary's layers on the card (tunatale-h0q3.2), appended AFTER the shared
# roster so a notetype minted before them gains them by
# ``anki_sync.add_dictionary_fields`` without moving a field. Spelling sits under
# the word (front and back); Meaning and Verb are always on the back; Details,
# and inside it the verbatim entry, open on demand, as on the Norwegian cards.
DICTIONARY_FIELDS: tuple[str, ...] = ("Spelling", "Meaning", "Verb", "Details", "Dictionary entry")

#: The line under the word (tunatale-fau0.1), one field in every vocab notetype that has
#: it, appended LAST so a notetype made before it gains it without moving a field. It
#: holds Cebuano's short/long partner (``short form: dì``, tunatale-0rlg) and a word's
#: other form or same-meaning partner (``also: sein``, the same-answer-words design).
#: ``anki_sync.add_also_field`` brings a live notetype to this layout.
ALSO_FIELD = "Also"

#: Under the word (and its spelling), only when the note has the line.
ALSO_BLOCK = '{{#Also}}<div class="also">{{Also}}</div>{{/Also}}'

#: The recognition front's copy (tunatale-dqsl, owner 2026-12-21): the line gives the answer
#: away there (an easier synonym, the other form), so the front shows only a MARKED line,
#: one whose card would otherwise have the same front as another. A template cannot ask about
#: another card, so the mark is in the field (``mark_same_front``; the sync keeps it) and the
#: CSS hides the rest. It fails closed: an unmarked line has no size.
ALSO_FRONT_BLOCK = '{{#Also}}<div class="also-front">{{Also}}</div>{{/Also}}'

#: The recognition back's copy where the back repeats the front: a marked line is already there.
ALSO_BACK_BLOCK = '{{#Also}}<div class="also also-back">{{Also}}</div>{{/Also}}'

ALSO_FRONT_CSS = (
    ".also-front { font-size: 0; }\n"
    ".also-front .same-front { font-size: 16px; color: #555; }\n"
    ".also-back .same-front { display: none; }\n"
)

_SAME_FRONT_OPEN, _SAME_FRONT_CLOSE = '<span class="same-front">', "</span>"


def mark_same_front(line: str) -> str:
    """The Also field's text for a card that needs its line on the front."""
    return f"{_SAME_FRONT_OPEN}{line}{_SAME_FRONT_CLOSE}"


def unmark_same_front(html: str) -> str:
    """The Also line itself, without the mark; any other text comes back unchanged."""
    if html.startswith(_SAME_FRONT_OPEN) and html.endswith(_SAME_FRONT_CLOSE):
        return html[len(_SAME_FRONT_OPEN) : -len(_SAME_FRONT_CLOSE)]
    return html


ALSO_CSS = ".also { font-size: 16px; color: #555; margin-top: 2px; }\n"

#: Cebuano's name for the field before tunatale-fau0.1, with the block and CSS rule
#: the retired ``add_short_form_field`` gave it (tunatale-0rlg). Only ``add_also_field`` reads these.
LEGACY_SHORT_FORM_FIELD = "Short form"
LEGACY_SHORT_FORM_BLOCK = '{{#Short form}}<div class="short-form">{{Short form}}</div>{{/Short form}}'
LEGACY_SHORT_FORM_CSS = ".short-form { font-size: 16px; color: #555; margin-top: 2px; }\n"

#: Under the word, only when the note has a spelling.
SPELLING_BLOCK = '{{#Spelling}}<div class="spelling">{{Spelling}}</div>{{/Spelling}}'

#: The end of each back. The entry is always present on a matched note, so it
#: gates the disclosure; Details is then never empty in practice.
DICTIONARY_BLOCK = (
    '{{#Meaning}}<div class="meaning">{{Meaning}}</div>{{/Meaning}}'
    '{{#Verb}}<div class="verb">{{Verb}}</div>{{/Verb}}'
    '{{#Dictionary entry}}<details class="dict"><summary>Details</summary>{{Details}}'
    '<details class="dict"><summary>Dictionary entry</summary>{{Dictionary entry}}</details>'
    "</details>{{/Dictionary entry}}"
)

DICTIONARY_CSS = (
    ".spelling { font-size: 22px; color: #333; margin-top: 2px; }\n"
    ".meaning { font-size: 18px; margin-top: 8px; }\n"
    ".verb    { font-size: 15px; color: #555; }\n"
    "details.dict { text-align: left; font-size: 16px; margin-top: 8px; }\n"
    "details.dict summary { color: #36c; cursor: pointer; }\n"
    ".wolff-pos, .wolff-h { font-size: 13px; font-weight: bold; color: #555; margin-top: 6px; }\n"
    ".wolff-cite { font-size: 13px; color: #777; }\n"
)

# The Verb field's table (tunatale-iiwm.7, the owner's layout B3): one table per sense so
# the not-begun and begun columns line up, a trigger row naming the subject, each example
# folded under its row. Colours are relative to the text so Anki's night mode reads too.
# The first and last lines delimit the block for ``refresh_dictionary_css``, which brings
# a notetype made before it (or with an older copy of it) up to date.
VERB_TABLE_CSS = (
    "/* tt:verb-table */\n"
    "table.wolff-verb { width: 100%; border-collapse: collapse; margin: 6px 0 4px; text-align: left; font-size: 15px; }\n"
    "table.wolff-verb th { font-size: 11px; font-weight: bold; letter-spacing: .06em; text-transform: uppercase;"
    " opacity: .65; text-align: left; padding: 2px 6px 4px 0; }\n"
    "table.wolff-verb td { padding: 5px 6px 5px 0; border-top: 1px solid rgba(128, 128, 128, .3); vertical-align: top; }\n"
    "table.wolff-verb td:first-child { width: 40%; }\n"
    ".verb .wolff-kind, .verb .wolff-h { text-align: left; }\n"
    ".wolff-trigger td { border-top: 0; padding-top: 12px; }\n"
    ".wolff-role, .wolff-short { font-size: 13px; opacity: .7; }\n"
    ".wolff-here td { background: rgba(255, 196, 0, .22); }\n"
    ".wolff-dim td { opacity: .6; }\n"
    ".wolff-ex td { border-top: 0; padding: 0 0 8px 12px; font-size: 14px; }\n"
    ".wolff-ex summary { cursor: pointer; color: #36c; font-size: 12px; }\n"
    ".nightMode .wolff-ex summary { color: #8ab4f8; }\n"
    ".nightMode .verb, .nightMode .wolff-h { color: #ccc; }\n"
    ".wolff-ceb { font-style: italic; }\n"
    ".wolff-en { opacity: .75; }\n"
    "/* /tt:verb-table */\n"
)
DICTIONARY_CSS += VERB_TABLE_CSS


@dataclass(frozen=True)
class VocabNotetype:
    """A TT-managed vocabulary notetype (Recognition + Production templates)."""

    name: str
    l2_field: str  # field ord 0 — the L2 word + the note's sort field
    l2_css_class: str  # CSS class wrapping the L2 word in the card templates
    dictionary: bool = False  # carries DICTIONARY_FIELDS and their template blocks
    also: bool = False  # carries ALSO_FIELD and its block, under the word (and spelling)

    @property
    def field_names(self) -> tuple[str, ...]:
        """Field names in ord order (L2 first = sort field)."""
        return (
            self.l2_field,
            *_TAIL_FIELDS,
            *(DICTIONARY_FIELDS if self.dictionary else ()),
            *((ALSO_FIELD,) if self.also else ()),
        )

    @property
    def word_div(self) -> str:
        """The L2 word as both templates write it; the spelling goes right after it."""
        return f'<div class="{self.l2_css_class}">{{{{{self.l2_field}}}}}</div>'


SLOVENE_VOCAB = VocabNotetype(name="Slovene Vocabulary", l2_field="Slovene", l2_css_class="slovene")
NORWEGIAN_VOCAB = VocabNotetype(name="Norwegian Vocabulary", l2_field="Norwegian", l2_css_class="norwegian", also=True)
TAGALOG_VOCAB = VocabNotetype(name="Tagalog Vocabulary", l2_field="Tagalog", l2_css_class="tagalog")
# Wolff's dictionary in Handbook spelling (tunatale-h0q3.2).
CEBUANO_VOCAB = VocabNotetype(
    name="Cebuano Vocabulary", l2_field="Cebuano", l2_css_class="cebuano", dictionary=True, also=True
)


# ── Card templates + CSS (parametrised by the L2 field/class) ─────────────


def _css(l2_class: str) -> str:
    return (
        ".card {\n"
        " font-family: arial;\n"
        " font-size: 22px;\n"
        " text-align: center;\n"
        " color: black;\n"
        " background-color: white;\n"
        "}\n"
        f".{l2_class} {{ font-size: 28px; font-weight: bold; }}\n"
        ".english { font-size: 22px; }\n"
        ".gram    { font-size: 16px; color: #555; }\n"
        ".note    { font-size: 16px; color: #a00; margin-top: 8px; }\n"
        ".img img { max-height: 240px; }\n"
    )


def _recognition_qfmt(l2_field: str, l2_class: str) -> str:
    return f'{{{{Audio}}}}<div class="{l2_class}">{{{{{l2_field}}}}}</div>'


def _recognition_afmt() -> str:
    return (
        '{{FrontSide}}<hr id="answer">'
        "{{Image}}"
        '<div class="english">{{English}}</div>'
        '<div class="gram">{{Grammar}}</div>'
        '<div class="note">{{Note}}</div>'
    )


def _production_qfmt() -> str:
    return "{{Image}}"


def _production_afmt(l2_field: str, l2_class: str) -> str:
    return (
        '{{FrontSide}}<hr id="answer">'
        "{{Audio}}"
        f'<div class="{l2_class}">{{{{{l2_field}}}}}</div>'
        '<div class="english">{{English}}</div>'
        '<div class="gram">{{Grammar}}</div>'
        '<div class="note">{{Note}}</div>'
    )


def with_dictionary(vocab: VocabNotetype, qfmt: str, afmt: str, *, recognition: bool) -> tuple[str, str]:
    """One template's text with the dictionary blocks added.

    The spelling goes under the word where the word is written: the recognition
    front (its back repeats it through ``{{FrontSide}}``) and the production
    back. Both backs end with the layers. Raises ``ValueError`` unless the side
    that shows the word writes it exactly once, so a hand-edited template is
    refused rather than guessed at.
    """
    word = vocab.word_div
    side = qfmt if recognition else afmt
    if side.count(word) != 1:
        raise ValueError(f"template does not write the word as {word!r} exactly once — refusing to guess its layout")
    also = (ALSO_FRONT_BLOCK if recognition else ALSO_BLOCK) if vocab.also else ""
    side = side.replace(word, word + SPELLING_BLOCK + also)
    if recognition:
        return side, (with_also_on_the_back(afmt) if vocab.also else afmt) + DICTIONARY_BLOCK
    return qfmt, side + DICTIONARY_BLOCK


def with_also_on_the_back(afmt: str) -> str:
    """A TT recognition back with the Also line under the answer. Raises unless it writes the answer exactly once."""
    answer = '<div class="english">{{English}}</div>'
    if afmt.count(answer) != 1:
        raise ValueError(
            f"template does not write the answer as {answer!r} exactly once — refusing to guess its layout"
        )
    return afmt.replace(answer, answer + ALSO_BACK_BLOCK)


def with_also(vocab: VocabNotetype, side: str, block: str = ALSO_BLOCK) -> str:
    """*side* with the Also line right after the word, for a notetype with no dictionary layers.

    Raises ``ValueError`` unless the side writes the word exactly once, as ``with_dictionary`` does.
    """
    word = vocab.word_div
    if side.count(word) != 1:
        raise ValueError(f"template does not write the word as {word!r} exactly once — refusing to guess its layout")
    return side.replace(word, word + block)


# ── Protobuf config builders (minimal, integrity-check-safe) ──────────────
#
# Anki stores notetype/field/template definitions as serialized protobuf in the
# *.config BLOB columns. Anki tolerates sparse configs; we emit only what newly
# inserted rows need to survive PRAGMA integrity_check and render on open.


def _length_delimited(field_number: int, payload: bytes) -> bytes:
    return encode_tag(field_number, 2) + encode_varint(len(payload)) + payload


def build_field_config(font: str = "Arial", font_size: int = 20) -> bytes:
    """Protobuf blob for one ``fields.config`` row."""
    other_json = b'{"media":[],"preventDeletion":false,"id":null,"tag":null}'
    return (
        _length_delimited(3, font.encode("utf-8"))
        + encode_varint_field(4, font_size)
        + _length_delimited(255, other_json)
    )


def build_template_config(qfmt: str, afmt: str) -> bytes:
    """Protobuf blob for one ``templates.config`` row."""
    other_json = b'{"id":null}'
    return (
        _length_delimited(1, qfmt.encode("utf-8"))
        + _length_delimited(2, afmt.encode("utf-8"))
        + _length_delimited(255, other_json)
    )


def build_notetype_config(css: str) -> bytes:
    """Protobuf blob for one ``notetypes.config`` row."""
    other_json = b'{"tags":[],"vers":[]}'
    return _length_delimited(3, css.encode("utf-8")) + _length_delimited(255, other_json)


def create_vocab_notetype(conn, vocab: VocabNotetype, mid: int, now_ts: int) -> None:
    """Insert *vocab*'s notetype + fields + templates rows into *conn*.

    Caller is responsible for the surrounding transaction and the ``col.scm`` /
    ``col.mod`` bump (a notetype insert is a schema change — see
    ``.claude/rules/anki-sync.md``). Rows carry ``usn = -1``.
    """
    css = (
        _css(vocab.l2_css_class)
        + (DICTIONARY_CSS if vocab.dictionary else "")
        + (ALSO_CSS + ALSO_FRONT_CSS if vocab.also else "")
    )
    conn.execute(
        "INSERT INTO notetypes (id, name, mtime_secs, usn, config) VALUES (?, ?, ?, -1, ?)",
        (mid, vocab.name, now_ts, build_notetype_config(css)),
    )
    for ord_, name in enumerate(vocab.field_names):
        conn.execute(
            "INSERT INTO fields (ntid, ord, name, config) VALUES (?, ?, ?, ?)",
            (mid, ord_, name, build_field_config()),
        )
    templates = [
        ("Recognition", _recognition_qfmt(vocab.l2_field, vocab.l2_css_class), _recognition_afmt()),
        ("Production", _production_qfmt(), _production_afmt(vocab.l2_field, vocab.l2_css_class)),
    ]
    for ord_, (tname, qfmt, afmt) in enumerate(templates):
        if vocab.dictionary:
            qfmt, afmt = with_dictionary(vocab, qfmt, afmt, recognition=ord_ == 0)
        elif vocab.also:
            # Under the answer on the recognition back, and under the word on the
            # production back. The recognition front shows only a marked line.
            if ord_ == 0:
                qfmt, afmt = with_also(vocab, qfmt, ALSO_FRONT_BLOCK), with_also_on_the_back(afmt)
            else:
                afmt = with_also(vocab, afmt)
        conn.execute(
            "INSERT INTO templates (ntid, ord, name, mtime_secs, usn, config) VALUES (?, ?, ?, ?, -1, ?)",
            (mid, ord_, tname, now_ts, build_template_config(qfmt, afmt)),
        )
