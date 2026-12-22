"""Read-only helpers for querying a collection.anki2 SQLite database."""

from __future__ import annotations

import base64
import binascii
import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.cards.field_map import direction_for_ord, get_profile
from app.cards.vocab_notetype import ALSO_FIELD, unmark_same_front
from app.config import ANKI_ROLLOVER_HOUR
from app.models.srs_item import Direction, DirectionState, SRSState
from app.models.syntactic_unit import BackField
from app.srs.anki_mirror.protobuf_wire import review_due_at_for_col_day
from app.srs.anki_mirror.rollover import anki_today, due_at_rollover_utc


@dataclass
class AnkiNote:
    id: int
    anki_guid: str
    mid: int
    mod: int
    tags: list[str]
    fields: list[str]  # split on \x1f
    notetype_name: str = ""  # resolved from mid via the notetypes table; "" if unavailable
    field_names: tuple[str, ...] = ()  # ordered field names (fields table); () if unavailable


@dataclass
class AnkiCard:
    id: int
    note_id: int
    deck_id: int
    ord: int
    queue: int
    reps: int
    lapses: int
    card_type: int  # Anki's cards.type (0=New, 1=Learn, 2=Review, 3=Relearn)
    direction: Direction
    fsrs_state: DirectionState
    mod: int = 0  # Anki's cards.mod — needed for fnvhash(id, mod) sort tiebreak
    # False when Anki's cards.data carries no real FSRS memory state (s/d) — i.e.
    # `parse_fsrs_data` fell back to the placeholder default (stability=1.0). The
    # caller maps this onto CardRecord.fsrs_known so sync_pull preserves TT's real
    # stability instead of overwriting it with the placeholder.
    fsrs_known: bool = True


def compute_due_at(queue: int, due_raw: int, col_crt: int, card_type: int = 0) -> datetime:
    """Convert Anki's queue-dependent due field to a UTC datetime.

    queue 2/3 (review/day-learn): due_raw is days since col.crt epoch → midnight UTC.
    queue 1 (learning): due_raw is an absolute unix timestamp (seconds).
    queue 0 (new): due_raw is a queue position → today at 04:00 UTC.

    queue -1/-2/-3 (suspended/buried): Anki preserves cards.due through bury and
    suspend; only the queue flips. We dispatch on ``card_type`` (the card's
    underlying type — 0=new, 1=learn, 2=review, 3=relearn) so the underlying due
    survives a sync round-trip. Without this, the daily unbury sweep would flip
    state back to review with a stale "today" due_at (Layer 44, 2026-05-20).

    Database corruption: some queue=2/3 cards have Unix timestamps in due_raw
    instead of days since col.crt. Detect this by checking if the value is too large
    to be days since col.crt (i.e., it's a Unix timestamp).
    """
    effective_queue = queue
    if queue in (-1, -2, -3):
        if card_type == 2:
            effective_queue = 2
        elif card_type in (1, 3):
            # (Re)learning: intraday (queue 1, an epoch second) or day-level (queue 3, a
            # col-day). Anki decides by the due's magnitude, not the type
            # (``Card::restore_queue_from_type``, rslib/src/scheduler/filtered/card.rs:
            # ``is_unix_epoch_timestamp(due)``). Mapping type 1 to queue 1 decoded a
            # suspended day-level card to 1970 (PR #570 review F4).
            effective_queue = 1 if due_raw > 1000000000 else 3

    if effective_queue in (2, 3):
        if due_raw > 1000000000:
            return datetime.fromtimestamp(due_raw, tz=UTC)
        return review_due_at_for_col_day(col_crt, due_raw)
    if effective_queue == 1:
        return datetime.fromtimestamp(due_raw, tz=UTC)
    return due_at_rollover_utc(anki_today())


#: Anki's subdeck separator as users write it. The modern ``decks`` table stores
#: the unit separator ``\x1f`` instead; :func:`_all_decks` normalizes to this.
DECK_SEPARATOR = "::"


def _all_decks(conn: sqlite3.Connection) -> list[tuple[int, str]]:
    """Every ``(deck id, name)``, names in ``::`` form.

    Tries the ``col.decks`` JSON (legacy) first, then the ``decks`` table
    (modern), whose names separate subdecks with ``\x1f`` — normalized here so
    a caller can match ``Parent::Child`` whichever format the collection uses.
    """
    decks: list[tuple[int, str]] = []
    row = conn.execute("SELECT decks FROM col").fetchone()
    if row:
        try:
            deck_data = json.loads(row[0])
            for did, info in deck_data.items():
                if isinstance(info, dict) and isinstance(info.get("name"), str):
                    decks.append((int(did), info["name"]))
        except json.JSONDecodeError, KeyError, ValueError, TypeError:
            pass
    # Both sources, JSON first: an exact lookup keeps the precedence the old
    # find_deck_id had (JSON, then the table).
    try:
        rows = conn.execute("SELECT id, name FROM decks").fetchall()
        decks.extend((r[0], r[1].replace("\x1f", DECK_SEPARATOR)) for r in rows)
    except sqlite3.OperationalError:
        pass
    return decks


def find_deck_id(conn: sqlite3.Connection, deck_name: str) -> int | None:
    """Find deck id by exact name (``Parent::Child`` for a subdeck).

    Tries col.decks JSON (legacy) then the decks table (modern). Exact: a
    subdeck is NOT its parent. Use this to write INTO a deck; to read a
    language's cards use :func:`find_deck_tree_ids`.
    """
    for did, name in _all_decks(conn):
        if name == deck_name:
            return did
    return None


class DeckNotFoundError(LookupError):
    """A registered deck id is absent from the collection."""


def resolve_deck_name(conn: sqlite3.Connection, deck_id: int) -> str:
    """The CURRENT name of deck *deck_id*, in ``Parent::Child`` form.

    Languages register their decks by id because Anki keeps a deck's id when
    the user renames it, and AnkiWeb carries the id to every synced copy of
    the collection (on 2026-11-05 the user renamed ``3. Bisaya`` to
    ``1. Binisayâ``; its id held). Resolve once the collection is open, then
    hand the name to the name-based readers below.

    Raises :class:`DeckNotFoundError` for an id the collection lacks: the deck
    was deleted, or this is a different collection. There is no fallback to a
    name, because reading an empty deck would look like every card was deleted.
    """
    for did, name in _all_decks(conn):
        if did == deck_id:
            return name
    raise DeckNotFoundError(f"Anki deck id {deck_id} is not in this collection (deleted, or a different collection?)")


def find_deck_tree_ids(conn: sqlite3.Connection, deck_name: str) -> list[int]:
    """*deck_name* and every descendant deck, as sorted unique ids.

    A language's cards may live in subdecks only: the Pimsleur Tagalog deck
    keeps all 1,218 cards in ``Level N::Lesson NN`` subdecks and none in the
    parent (tunatale-w4m7.8). A descendant is a name that begins with
    ``deck_name::``; a sibling that merely shares the prefix
    (``deck_name Extra``) is not one. A missing deck has no tree (``[]``);
    a deck with no subdecks is its own one-element tree, so a flat deck reads
    exactly what an exact lookup did.
    """
    prefix = deck_name + DECK_SEPARATOR
    return sorted({did for did, name in _all_decks(conn) if name == deck_name or name.startswith(prefix)})


def _fetch_notetype_meta(conn: sqlite3.Connection) -> dict[int, tuple[str, tuple[str, ...]]]:
    """Map notetype id -> (name, ordered field names) for every notetype.

    Returns an empty map when the modern ``notetypes``/``fields`` tables are
    absent (minimal/legacy test collections) — callers then fall back to the
    positional heuristics. Ordered by integer ``ntid``/``ord`` only, never by
    the unicase-collated ``name`` column (which a raw sqlite3 connection can't
    sort).
    """
    try:
        nt_rows = conn.execute("SELECT id, name FROM notetypes").fetchall()
        f_rows = conn.execute("SELECT ntid, ord, name FROM fields ORDER BY ntid, ord").fetchall()
    except sqlite3.OperationalError:
        return {}
    names_by_ntid: dict[int, list[str]] = {}
    for ntid, _ord, name in f_rows:
        names_by_ntid.setdefault(ntid, []).append(name)
    return {ntid: (name, tuple(names_by_ntid.get(ntid, ()))) for ntid, name in nt_rows}


def fetch_notes_for_deck_tree(conn: sqlite3.Connection, deck_name: str) -> list[AnkiNote]:
    """Fetch every note with a card anywhere in *deck_name*'s tree (see
    :func:`find_deck_tree_ids`). ``[]`` when the deck does not exist."""
    return _fetch_notes_for_deck_ids(conn, find_deck_tree_ids(conn, deck_name))


def fetch_notes_for_deck(conn: sqlite3.Connection, deck_id: int) -> list[AnkiNote]:
    """Fetch all notes that have at least one card in the given deck (exact)."""
    return _fetch_notes_for_deck_ids(conn, [deck_id])


def _fetch_notes_for_deck_ids(conn: sqlite3.Connection, deck_ids: list[int]) -> list[AnkiNote]:
    """Notes with at least one card in any of *deck_ids*, each note once."""
    if not deck_ids:
        return []
    placeholders = ",".join("?" * len(deck_ids))
    rows = conn.execute(
        f"""
        SELECT DISTINCT n.id, n.guid, n.mid, n.mod, n.tags, n.flds
        FROM notes n
        JOIN cards c ON c.nid = n.id
        WHERE c.did IN ({placeholders})
        """,
        deck_ids,
    ).fetchall()
    nt_meta = _fetch_notetype_meta(conn)
    notes = []
    for r in rows:
        fields = r[5].split("\x1f")
        tags = [t for t in r[4].strip().split() if t]
        notetype_name, field_names = nt_meta.get(r[2], ("", ()))
        notes.append(
            AnkiNote(
                id=r[0],
                anki_guid=r[1],
                mid=r[2],
                mod=r[3],
                tags=tags,
                fields=fields,
                notetype_name=notetype_name,
                field_names=field_names,
            )
        )
    return notes


def fsrs_memory_state_present(data_str: str) -> bool:
    """True iff Anki's ``cards.data`` carries real FSRS memory state (both ``s``
    and ``d``).

    This is exactly the condition under which ``parse_fsrs_data`` returns a real
    stability rather than its placeholder fallback (``stability=1.0``). A card
    that was graded only in TunaTale and pushed — but never reviewed or optimized
    on the Anki side — ends up with ``{"lrt": ...}`` (a timestamp, no ``s``/``d``)
    or empty data; sync_pull must NOT treat that placeholder as authoritative.
    """
    if not data_str or not data_str.strip():
        return False
    try:
        data = json.loads(data_str)
    except json.JSONDecodeError, ValueError:
        return False
    return isinstance(data, dict) and "s" in data and "d" in data


def fetch_cards_for_notes(
    conn: sqlite3.Connection,
    note_ids: list[int],
    fallback_log_path: Path | None = None,
    *,
    language_code: str,
) -> list[AnkiCard]:
    """Fetch all cards for the given note IDs, parsing FSRS state from cards.data.

    Each card's direction comes from its note's notetype as read for
    *language_code* (``field_map.direction_for_ord``) — not from ``ord == 0``,
    which swaps every card of a notetype whose Card 1 is production.
    """
    if not note_ids:
        return []

    col_row = conn.execute("SELECT crt FROM col LIMIT 1").fetchone()
    col_crt: int = int(col_row[0]) if col_row else 0
    nt_meta = _fetch_notetype_meta(conn)

    placeholders = ",".join("?" * len(note_ids))
    # Also select `left` and `type` columns for learning step tracking, and the
    # note's notetype, which decides what each ord means.
    rows = conn.execute(
        "SELECT c.id, c.nid, c.did, c.ord, c.queue, c.reps, c.lapses, c.data, c.due, c.ivl, IFNULL(c.left,0),"
        f" c.type, c.mod, n.mid FROM cards c LEFT JOIN notes n ON n.id = c.nid WHERE c.nid IN ({placeholders})",
        note_ids,
    ).fetchall()
    cards = []
    for r in rows:
        card_id, note_id, deck_id, ord_, queue, reps, lapses, data_str, due_raw, ivl, left_val, card_type, card_mod = (
            r[0],
            r[1],
            r[2],
            r[3],
            r[4],
            r[5],
            r[6],
            r[7] or "",
            r[8] or 0,
            r[9] or 0,
            r[10] or 0,
            r[11] or 0,
            r[12] or 0,
        )
        notetype_name = nt_meta.get(r[13], ("", ()))[0]
        direction = direction_for_ord(notetype_name, ord_, language_code)
        fsrs = parse_fsrs_data(
            card_id=card_id,
            direction=direction,
            data_str=data_str,
            queue=queue,
            reps=reps,
            lapses=lapses,
            fallback_log_path=fallback_log_path,
            col_crt=col_crt,
            due_raw=due_raw,
            ivl=ivl,
            left=left_val,
            card_type=card_type,
        )
        cards.append(
            AnkiCard(
                id=card_id,
                note_id=note_id,
                deck_id=deck_id,
                ord=ord_,
                queue=queue,
                reps=reps,
                lapses=lapses,
                card_type=card_type,
                direction=direction,
                fsrs_state=fsrs,
                mod=card_mod,
                fsrs_known=fsrs_memory_state_present(data_str),
            )
        )
    return cards


def queue_to_state(queue: int, card_type: int, reps: int) -> SRSState:
    """Map Anki's (queue, type, reps) to TT's SRSState: the one mapping, used by
    import (``parse_fsrs_data``) and pull (``sync_engine``) alike (tunatale-1tbf).

    `queue` is authoritative for Anki's current placement and TT mirrors it.
    Layer 30: a ``reps``-first rule mapped ``(queue=2, reps=0)`` to NEW, surfacing
    graduated cards whose count Anki's "Forget" or a manual edit had cleared as
    fresh new cards. The converse holds too: a card reset to new keeps its count,
    so ``(queue=0, reps>0)`` is NEW.
    """
    if queue == -1:
        return SRSState.SUSPENDED
    if queue in (-2, -3):
        return SRSState.BURIED
    if queue in (1, 3):
        # Day learning (queue 3) holds new cards too: a learning step that crosses the
        # 04:00 rollover leaves type 1 (tunatale-da8b). The type tells them apart.
        return SRSState.RELEARNING if card_type == 3 else SRSState.LEARNING
    if queue == 2:
        return SRSState.REVIEW
    if queue == 0:
        return SRSState.NEW
    # Fallback for unknown queue values (shouldn't happen against modern Anki).
    return SRSState.NEW if reps == 0 else SRSState.REVIEW


def parse_fsrs_data(
    card_id: int,
    direction: Direction,
    data_str: str,
    queue: int,
    reps: int,
    lapses: int,
    fallback_log_path: Path | None = None,
    col_crt: int = 0,
    due_raw: int = 0,
    ivl: int = 0,
    left: int = 0,
    card_type: int = 0,
) -> DirectionState:
    """Parse FSRS state from cards.data JSON. Falls back to NEW on missing/malformed data."""

    due_at = compute_due_at(queue, due_raw, col_crt, card_type=card_type)

    # Compute last_review for review/relearning queues
    # BUT: if reps=0, the card is NEW regardless of queue, so last_review must be None
    last_review = None if reps == 0 else _compute_last_review(queue, due_raw, ivl, col_crt)

    state = queue_to_state(queue, card_type, reps)

    try:
        if data_str and data_str.strip():
            data = json.loads(data_str)
            stability = float(data["s"])
            difficulty = float(data["d"])
            # `lrt` (last_review_time, seconds since epoch) is Anki's authoritative
            # FSRS-scheduler-effective last-review timestamp, used by Anki's own
            # `extract_fsrs_retrievability` SQL function (rslib/src/storage/sqlite.rs).
            # For cards graded multiple times in one session (Again → relearning
            # step → graduate), `lrt` sticks to the FSRS-touched grade while
            # MAX(revlog.id) per card advances on every step. Using lrt is what
            # makes TT's R-asc order match Anki's. Fall back to the day-level
            # `_compute_last_review` value when lrt is absent (pre-FSRS cards).
            lrt_seconds = data.get("lrt")
            resolved_last_review = (
                datetime.fromtimestamp(lrt_seconds, tz=UTC) if lrt_seconds is not None else last_review
            )
            return DirectionState(
                direction=direction,
                due_at=due_at,
                stability=stability,
                difficulty=difficulty,
                reps=reps,
                lapses=lapses,
                state=state,
                anki_card_id=card_id,
                anki_due=due_raw,
                last_review=resolved_last_review,
                left=left if left != 0 else None,
            )
    except json.JSONDecodeError, KeyError, TypeError, ValueError:
        pass

    # Fallback
    if fallback_log_path is not None:
        fallback_log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(fallback_log_path, "a") as f:
            f.write(f"{card_id}\n")

    return DirectionState(
        direction=direction,
        due_at=due_at,
        stability=1.0,
        difficulty=5.0,
        reps=reps,
        lapses=lapses,
        state=state,
        anki_card_id=card_id,
        anki_due=due_raw,
        last_review=last_review,
        left=left if left != 0 else None,
    )


def _compute_last_review(
    queue: int,
    due_raw: int,
    ivl: int,
    col_crt: int,
    rollover_hour: int = ANKI_ROLLOVER_HOUR,
) -> datetime | None:
    """Compute last_review datetime (midnight UTC) for queue 2/3 cards.

    Anki only persists day-level last review; we promote to midnight UTC so the
    field type matches DirectionState.last_review and round-trips cleanly through
    DB writes that expect datetime.

    The datetime is placed at midnight UTC of the first calendar day that falls
    within the same Anki col_day as ``due_raw - ivl``.  This preserves
    ``compute_anki_day_index(col_crt, rollover_hour, result) == due_raw - ivl``
    — matching the review_col_day Anki stores — while keeping the midnight-UTC
    marker that signals the day-level branch in ``_elapsed_days_for_fsrs``.

    Layer 45 fix: old code stripped col_crt's time-of-day via ``.date()``,
    placing midnight in the *previous* col_day when col_crt is not on the
    col-day boundary, creating a persistent -1 offset against Anki.
    """
    if queue not in (2, 3):
        return None
    review_col_day = due_raw - ivl
    col_day_start = col_crt - rollover_hour * 3600
    first_midnight = col_day_start if col_day_start % 86400 == 0 else (col_day_start // 86400 + 1) * 86400
    last_review_ts = first_midnight + review_col_day * 86400
    return datetime.fromtimestamp(last_review_ts, tz=UTC)


_IMG_SRC_RE = re.compile(r'<img(?:[^"]|"[^"]*")*?\bsrc="([^"]+)"')
_DATA_IMG_BASE64_RE = re.compile(r"^data:image/([a-zA-Z0-9+\-.]+);base64,(.+)$", re.DOTALL)


@dataclass(frozen=True)
class InlineImage:
    """A base64-decoded inline image from a ``data:`` URI."""

    ext: str
    data: bytes


def _normalize_image_ext(mime_subtype: str) -> str:
    s = mime_subtype.lower()
    if s == "jpeg":
        return "jpg"
    if s == "svg+xml":
        return "svg"
    return s


def list_media_refs(fields: list[str]) -> list[str]:
    """Extract media filenames referenced in field HTML.

    The img-src pattern handles `>` characters inside quoted attribute values
    by matching either a non-quote chunk or a fully-quoted string between
    `<img` and `src="..."`. Without this, an alt attribute like
    `alt="Army Guard > National Guard"` would terminate `[^>]+` early and
    the src filename would be missed — silently breaking
    `_refresh_media_for_collocation` for any note whose alt text contains
    `>` (common for pasted images from web breadcrumbs).

    ``data:`` URIs are inline (RFC 2397) and never correspond to a file in
    ``collection.media/``; passing them downstream causes ``OSError [Errno 63]
    File name too long`` when the refresh tries to stat them. Use
    ``extract_inline_images`` to materialize those instead.
    """
    refs: list[str] = []
    for field in fields:
        refs.extend(re.findall(r"\[sound:([^\]]+)\]", field))
        for src in _IMG_SRC_RE.findall(field):
            if src.startswith("data:"):
                continue
            refs.append(src)
    return refs


def extract_inline_images(fields: list[str]) -> list[InlineImage]:
    """Return base64-decoded inline images from ``data:image/...;base64,...`` URIs.

    Counterpart to ``list_media_refs``: that helper deliberately drops data:
    URIs (they don't correspond to files in ``collection.media/``); this one
    returns the decoded bytes so the refresh-media path can materialize them
    into a TT-side file. Only base64-encoded image data URIs are recognized —
    URL-encoded data URIs and non-image MIME types are skipped.

    Discovered while resolving the kratek-image incident (2026-05-21): three
    notes had pasted rich-text fragments whose ``<img>`` tags carried base64
    inline images instead of saved file references, and TT couldn't honor
    them at all without decoding the URI directly.
    """
    images: list[InlineImage] = []
    for field in fields:
        for src in _IMG_SRC_RE.findall(field):
            m = _DATA_IMG_BASE64_RE.match(src)
            if m is None:
                continue
            try:
                data = base64.b64decode(m.group(2), validate=True)
            except binascii.Error, ValueError:
                continue
            images.append(InlineImage(ext=_normalize_image_ext(m.group(1)), data=data))
    return images


def extract_translation(field_html: str) -> str:
    """Strip HTML from a translation field, returning plain text."""
    return re.sub(r"<[^>]+>", "", field_html).strip()


def _l2_markup_re(l2_css_class: str) -> re.Pattern[str]:
    """Regex matching the element that wraps the L2 word for *l2_css_class*.

    The class is the ACTIVE language's ``VocabNotetype.l2_css_class`` (``slovene``,
    ``norwegian``, …) — never a literal. A language-agnostic ``class="[^"]*"``
    would be wrong: it would also match the ``english``/``gram`` wrappers the
    same card templates emit, and hand back the gloss.
    """
    return re.compile(rf'class="{re.escape(l2_css_class)}"[^>]*>\s*([^<]+?)\s*<')


def extract_l2(field_html: str, l2_css_class: str) -> str:
    """Extract L2 text from a field, preferring elements with the L2 markup class."""
    m = _l2_markup_re(l2_css_class).search(field_html)
    if m:
        return m.group(1).strip()
    clean = re.sub(r"<[^>]+>", "", field_html)
    return clean.strip()


_B_THEN_I_PATTERN = re.compile(
    r"^\s*<b>([^<]+)</b>\s*<br\s*/?>\s*<i>([^<]+)</i>",
    re.IGNORECASE,
)


def extract_gloss_from_fields(fields: list[str]) -> str | None:
    """Return the English gloss when a field uses the `<b>L2</b><br><i>EN</i>` pattern.

    Slovene Pronunciation/Basic notetype cards put both the L2 word and its
    English gloss in the same field with HTML formatting (e.g.
    ``<b>nič</b><br><i>nothing</i>``). The naive HTML-strip used by
    `extract_translation` joins them into ``ničnothing``; this helper recovers
    the English gloss cleanly. Returns None when no field matches the pattern.
    """
    for field in fields:
        m = _B_THEN_I_PATTERN.match(field)
        if m:
            return m.group(2).strip()
    return None


_QA_INTERROGATIVES = frozenset(
    [
        "what",
        "how",
        "where",
        "when",
        "why",
        "who",
        "which",
        "whose",
        "whom",
        "can",
        "could",
        "would",
        "should",
        "do",
        "does",
        "did",
        "is",
        "are",
        "was",
        "were",
        "has",
        "have",
        "had",
        "will",
        "may",
        "might",
    ]
)


def extract_l2_from_fields(
    fields: list[str],
    l2_css_class: str,
    l2_scorer: Callable[[str], float] | None = None,
) -> str:
    """Return the L2 text from fields, preferring the L2 markup class.

    ``l2_css_class`` is the active language's ``VocabNotetype.l2_css_class``,
    resolved through the registry by the caller.

    Anki notes with inverse card layouts put the image in ``fields[0]`` and the
    target-language word in ``fields[1]``; callers should pass the whole list so
    we find the L2 text regardless of which slot it lives in.

    When no field carries the markup, falls back to the field whose stripped
    text contains Slovene characters (č, š, ž, etc.) or fewer English stopwords,
    to avoid returning long English questions from phonics cards. That fallback
    is Slovene-shaped, which is exactly why the markup pass must key on the
    right class — see TestL2MarkupIsPerLanguage.
    """
    # First pass: find the field carrying the language's L2 markup class.
    markup_re = _l2_markup_re(l2_css_class)
    for field in fields:
        m = markup_re.search(field)
        if m:
            return m.group(1).strip()

    # Second pass (Layer 31): `<b>L2</b><br><i>EN</i>` pattern used by the
    # Pronunciation/Basic notetype. The HTML-strip fallback would concatenate
    # the two inner texts (``ničnothing``); pick the `<b>` group instead.
    for field in fields:
        m = _B_THEN_I_PATTERN.match(field)
        if m:
            return m.group(1).strip()

    # Q&A pass: if Field 0 is an English question (starts with an interrogative
    # like What/How/Where/... and ends with "?"), it IS the L2-side prompt for
    # the card. Without this, an IPA-laden answer in Field 1 can outscore the
    # question on the Slovene-char heuristic — see the 11 phonology Q&A notes
    # (cid 790–801) that ended up reversed in TT before this rule.
    if fields:
        first = re.sub(r"<[^>]+>", "", fields[0]).strip()
        if first.endswith("?"):
            first_word = first.split()[0].lower().strip("'") if first.split() else ""
            if first_word in _QA_INTERROGATIVES:
                return first

    # Second pass: no field carries the L2 markup class, so the target-language
    # field must be identified by inspection.
    #
    # ⚠️ The scorer is LANGUAGE-SPECIFIC and comes from the language's own plugin
    # (`app.languages.get_l2_scorer`). It used to be a Slovene character set
    # inlined here, applied to every language — so a Norwegian note scored
    # `snøm` at 0.0 (ø in no set) and an example sentence at 0.5 (the æ in være,
    # counted only as IPA). The sentence won by half a point and was written to
    # Anki as a headword (tunatale-yaan).

    scorable = [c for c in (re.sub(r"<[^>]+>", "", f).strip() for f in fields) if c]
    if not scorable:
        # Nothing to choose between; no scorer needed, and demanding one here
        # would turn "this note is empty" into a crash.
        return ""
    if len(scorable) == 1:
        # One candidate is not a choice either: a scorer could only pick this
        # field, so a language without one (Tagalog) still reads it.
        return scorable[0]
    if l2_scorer is None:
        msg = (
            "No L2 scorer for this language: cannot identify the target-language "
            "field in a note that carries no L2 markup class. Register `l2_scorer` "
            "in the language's plugin (app.cards.l2_scoring.make_l2_scorer). "
            "Refusing rather than guessing with another language's letters — "
            "guessing is what wrote an example sentence into Anki as a headword "
            "(tunatale-yaan)."
        )
        raise ValueError(msg)
    _l2_score = l2_scorer

    best_field = ""
    best_score = float("-inf")
    for field in fields:
        clean = re.sub(r"<[^>]+>", "", field).strip()
        if not clean:
            continue
        score = _l2_score(clean)
        # Strict `>`: on a true score tie, the EARLIER field wins. The deck
        # has mixed forward (L2 in fields[0]) and inverse (L2 in fields[1+])
        # layouts, but the inverse case is handled in the first pass via
        # class="slovene". When no class marker exists, forward layout is the
        # safe default — picking later would regress vocab cards like
        # "banka"/"bank" where neither has Slovene-specific characters.
        if score > best_score:
            best_score = score
            best_field = clean

    return best_field


def extract_disambig_from_fields(fields: list[str]) -> str:
    """Return field index 6 (DisambigKey), stripped, or '' if absent."""
    return fields[6].strip() if len(fields) > 6 else ""


_STYLE_SCRIPT_RE = re.compile(r"<(style|script)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_SOUND_RE = re.compile(r"\[sound:[^\]]+\]")


def sanitize_back_html(html: str) -> str:
    """Clean an Anki field's HTML for safe inline rendering on the card back.

    Removes ``<style>``/``<script>`` blocks (Anki's inflection tables carry an
    inline ``<style>`` that would otherwise leak global CSS into the app) and
    ``[sound:…]`` tokens (audio is handled by the media pipeline, not this text
    field). Other markup — tables, lists, ``<em>``/``<strong>`` — is preserved.
    """
    cleaned = _STYLE_SCRIPT_RE.sub("", html)
    cleaned = _SOUND_RE.sub("", cleaned)
    return cleaned.strip()


def extract_back_fields(note: AnkiNote, language_code: str | None) -> tuple[BackField, ...]:
    """Return the profile-declared rich back-of-card fields present on *note*.

    Reads each declared field by name, sanitizes its HTML, and keeps it only
    when non-empty — so a card surfaces exactly the secondary info it actually
    carries. Empty for notes whose notetype has no profile or no ``back_fields``.
    """
    profile = get_profile(note.notetype_name, language_code)
    if profile is None:
        return ()
    by_name = dict(zip(note.field_names, note.fields, strict=False))
    result: list[BackField] = []
    for spec in profile.back_fields:
        html = sanitize_back_html(by_name.get(spec.field_name, ""))
        if spec.field_name == ALSO_FIELD:
            html = unmark_same_front(html)  # the mark is for Anki's template, not part of the line
        if html:
            result.append(BackField(label=spec.label, html=html, tier=spec.tier))
    return tuple(result)


def extract_via_profile(
    note: AnkiNote, l2_css_class: str, language_code: str | None
) -> tuple[str, str, str, str | None, tuple[BackField, ...]] | None:
    """Return ``(l2, translation, disambig, article, extras)`` via *note*'s profile,
    as read for *language_code* (a language may own a profile; see ``get_profile``).

    Returns ``None`` when the note's notetype has no profile — the caller then
    falls back to the positional/HTML heuristics. Reads each role's field *by
    name* (robust to the field's position), then applies the same single-field
    cleaners the heuristics use (``extract_l2`` / ``extract_translation``).
    ``article`` is the gender/indefinite article (en/ei/et) for noun headwords;
    ``""`` when the field is blank, ``None`` when the profile has no article field. ``extras``
    are the rich back-of-card fields (IPA, inflections, dictionary entry…); ``()``
    when the profile declares none.
    """
    profile = get_profile(note.notetype_name, language_code)
    if profile is None:
        return None
    by_name = dict(zip(note.field_names, note.fields, strict=False))
    l2 = extract_l2(by_name.get(profile.l2, ""), l2_css_class)
    translation = extract_translation(by_name.get(profile.translation, ""))
    # profile.disambig may be None (no such field) — dict.get(None, "") is "".
    disambig = by_name.get(profile.disambig, "").strip()
    # No Article field is no opinion (None), as on the heuristic path: "" would tell the
    # pull "Anki says blank" and wipe the article TT set at mint (tunatale-fau0.1, when
    # TT's own Norwegian notetype gained a profile).
    article = by_name.get(profile.article, "").strip() if profile.article else None
    return l2, translation, disambig, article, extract_back_fields(note, language_code)
