"""Media CRUD mixin for SRSDatabase.

Extracted verbatim from app/srs/database.py (god-module split, stage 4).
Read/write/dedupe accessors for the media table — no queue or FSRS logic.
"""

from typing import Any


class DbMediaMixin:
    """Media-table accessors. Mixed into SRSDatabase; relies on SRSDatabaseBase infra."""

    def get_image_filename(self, collocation_id: int) -> str | None:
        """Return the filename of the first image media row for a collocation, or None."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT filename FROM media WHERE collocation_id = ? AND kind = 'image' ORDER BY id DESC LIMIT 1",
                (collocation_id,),
            ).fetchone()
        return row["filename"] if row is not None else None

    def get_picture_band(self, collocation_id: int) -> tuple[str, str | None] | None:
        """``(the picture's own file, the line drawn under it or None)``, or None for a card with no picture."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(base_filename, filename) AS base, band FROM media "
                "WHERE collocation_id = ? AND kind = 'image' ORDER BY id DESC LIMIT 1",
                (collocation_id,),
            ).fetchone()
        return (row["base"], row["band"]) if row is not None else None

    def list_image_pending_ids(self) -> set[int]:
        """Cards whose picture was edited here and not pushed to Anki yet."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT id FROM collocations WHERE ',' || dirty_fields || ',' LIKE '%,image,%'"
            ).fetchall()
        return {row["id"] for row in rows}

    def set_picture_band(self, media_id: int, *, band: str, base_filename: str, base_sha256: str) -> None:
        """Record on a banded picture's row its line and the picture it was drawn on."""
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE media SET band = ?, base_filename = ?, base_sha256 = ? WHERE id = ?",
                (band, base_filename, base_sha256, media_id),
            )
            self._commit(conn)

    def get_image_written_at(self, collocation_id: int) -> str | None:
        """When a collocation's current image row was written (UTC, SQLite's
        ``datetime('now')`` form), or None. Every swap, by hand or by a repair,
        drops the old row and writes a new one, so this is when the picture last changed."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT created_at FROM media WHERE collocation_id = ? AND kind = 'image' ORDER BY id DESC LIMIT 1",
                (collocation_id,),
            ).fetchone()
        return row["created_at"] if row is not None else None

    def mark_image_unavailable(self, collocation_id: int) -> None:
        """Record that this word's image search came back empty.

        Written by ``prestage_production_images``, read by the promotion mint.
        The mint no longer fetches, so "no image in TT" alone cannot distinguish
        *not staged yet* (wait) from *cannot be pictured* (cloze) — this marker is
        that distinction. It also stops the pre-stage spending a live fetch on the
        same unpicturable word every pass.

        Also written by the importers and the pull for a word whose Anki notetype
        has no ``Image`` field (Pimsleur's genanki notetype): no picture could
        ever reach its card, which is the same fact from a different cause
        (tunatale-w4m7.8).
        """
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE collocations SET image_unavailable_at = datetime('now') WHERE id = ?",
                (collocation_id,),
            )
            self._commit(conn)

    def is_image_unavailable(self, collocation_id: int) -> bool:
        """True when a previous pre-stage pass found no picture for this word."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT image_unavailable_at FROM collocations WHERE id = ?",
                (collocation_id,),
            ).fetchone()
        return row is not None and row["image_unavailable_at"] is not None

    def get_audio_filename(self, collocation_id: int) -> str | None:
        """Return the filename of the preferred audio media row (forvo > tts), or None."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT filename FROM media WHERE collocation_id = ? AND kind IN ('audio_forvo','audio_tts') "
                "ORDER BY CASE kind WHEN 'audio_forvo' THEN 0 ELSE 1 END LIMIT 1",
                (collocation_id,),
            ).fetchone()
        return row["filename"] if row is not None else None

    def get_audio_source(self, collocation_id: int) -> str | None:
        """``'forvo'`` or ``'tts'``: where the clip ``get_audio_filename`` picks came from; None without one."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT kind FROM media WHERE collocation_id = ? AND kind IN ('audio_forvo','audio_tts') "
                "ORDER BY CASE kind WHEN 'audio_forvo' THEN 0 ELSE 1 END LIMIT 1",
                (collocation_id,),
            ).fetchone()
        return row["kind"].removeprefix("audio_") if row is not None else None

    def list_seen_vocab_missing_word_audio(self, *, exclude_source: str) -> list[tuple[int, Any]]:
        """``(id, SRSItem)`` for vocab cards in rotation that have no word audio.

        "In rotation" is any direction a learner has met and will meet again —
        not NEW (never shown), not suspended or known (never shown again). Rows
        whose ``source`` is *exclude_source* are left out: the audio pre-stage
        passes the imported-note source, whose audio is the deck's own business.
        Oldest first, so a backlog drains in a stable order across passes.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                """
                SELECT c.* FROM collocations c
                WHERE c.card_type = 'vocab'
                  AND c.source != ?
                  AND NOT EXISTS (
                    SELECT 1 FROM media m
                    WHERE m.collocation_id = c.id AND m.kind IN ('audio_forvo', 'audio_tts')
                  )
                  AND EXISTS (
                    SELECT 1 FROM collocation_directions d
                    WHERE d.collocation_id = c.id AND d.state NOT IN ('new', 'suspended', 'known')
                  )
                ORDER BY c.id ASC
                """,
                (exclude_source,),
            ).fetchall()
            return [(row["id"], self._row_to_item(conn, row)) for row in rows]

    def get_sentence_audio_filename(self, collocation_id: int) -> str | None:
        """Return filename of the audio_tts_sentence media row, or None."""
        return self.get_media_filename(collocation_id, "audio_tts_sentence")

    def get_media_filename(self, collocation_id: int, kind: str) -> str | None:
        """Return the filename of *collocation_id*'s first *kind* media row, or None."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT filename FROM media WHERE collocation_id = ? AND kind = ? LIMIT 1",
                (collocation_id, kind),
            ).fetchone()
        return row["filename"] if row is not None else None

    def has_media_row(self, collocation_id: int, kind: str) -> bool:
        """Return True if at least one media row exists for (collocation_id, kind)."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM media WHERE collocation_id = ? AND kind = ? LIMIT 1",
                (collocation_id, kind),
            ).fetchone()
        return row is not None

    def add_media(
        self,
        collocation_id: int,
        kind: str,
        filename: str,
        path: str,
        anki_filename: str,
        sha256: str,
        size_bytes: int,
        *,
        mtime_ns: int | None = None,
    ) -> int:
        """Insert a media row. Returns the new media id."""
        with self._get_conn() as conn:
            cursor = conn.execute(
                """
                INSERT INTO media (collocation_id, kind, filename, path, anki_filename, sha256, bytes, mtime_ns)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (collocation_id, kind, filename, path, anki_filename, sha256, size_bytes, mtime_ns),
            )
            self._commit(conn)
            return cursor.lastrowid

    def copy_media_row(self, from_collocation_id: int, to_collocation_id: int, kind: str) -> None:
        """Give *to_collocation_id* the first *kind* media row of *from_collocation_id*: same file, no copy on disk."""
        with self._get_conn() as conn:
            conn.execute(
                """
                INSERT INTO media (collocation_id, kind, filename, path, anki_filename, sha256, bytes, mtime_ns)
                SELECT ?, kind, filename, path, anki_filename, sha256, bytes, mtime_ns FROM media
                WHERE collocation_id = ? AND kind = ? ORDER BY id LIMIT 1
                """,
                (to_collocation_id, from_collocation_id, kind),
            )
            self._commit(conn)

    def find_media_by_anki_filename(self, anki_filename: str, *, collocation_id: int) -> dict[str, Any] | None:
        """Return the media row for the given Anki filename on a specific collocation, or None.

        Scoped by ``collocation_id`` so that two collocations referencing the
        same filename (e.g. ``img_yes.jpg`` shared between ``ja`` and ``da``)
        don't cross-contaminate during sync.
        """
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM media WHERE anki_filename = ? AND collocation_id = ?",
                (anki_filename, collocation_id),
            ).fetchone()
        return dict(row) if row is not None else None

    def delete_stale_media_for_kind(self, collocation_id: int, kind: str, keep_anki_filenames: set[str]) -> int:
        """Delete media rows on this collocation/kind whose anki_filename isn't in
        ``keep_anki_filenames``. Used by import_seed to collapse the row set down
        to what Anki currently references. Returns the number of rows deleted.

        Empty keep set is treated as a no-op — defense against accidentally
        nuking all rows when the caller's per-pass tracking failed to record
        anything. Use ``delete_all_media_for_kind`` for the intentional
        "kind vanished from the note" case.
        """
        if not keep_anki_filenames:
            return 0
        placeholders = ",".join("?" * len(keep_anki_filenames))
        with self._get_conn() as conn:
            cur = conn.execute(
                f"DELETE FROM media WHERE collocation_id = ? AND kind = ? AND anki_filename NOT IN ({placeholders})",
                (collocation_id, kind, *keep_anki_filenames),
            )
            self._commit(conn)
            return cur.rowcount

    def delete_all_media_for_kind(self, collocation_id: int, kind: str) -> int:
        """Delete every media row of ``kind`` on this collocation. Returns
        the number of rows deleted.

        Distinct from ``delete_stale_media_for_kind(..., set())`` (which is a
        defensive no-op): this method is the explicit collapse path used when
        a note no longer references any media of a given kind. The canonical
        case is a note whose image field switched from ``<img src="paste-…">``
        to ``<img src="data:…">`` (per RFC 2397 the latter has no file in
        ``collection.media/``); the prior file row must collapse so the UI
        stops serving the old picture.
        """
        with self._get_conn() as conn:
            cur = conn.execute(
                "DELETE FROM media WHERE collocation_id = ? AND kind = ?",
                (collocation_id, kind),
            )
            self._commit(conn)
            return cur.rowcount

    def list_media_kinds_for_collocation(self, collocation_id: int) -> set[str]:
        """Return the set of distinct media kinds currently recorded on this
        collocation. Used by the refresh-media path to decide which kinds need
        a cleanup pass — including kinds that have vanished from the Anki note
        (otherwise their stale rows would persist forever).
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT kind FROM media WHERE collocation_id = ?",
                (collocation_id,),
            ).fetchall()
        return {r[0] for r in rows}

    def list_shared_photo_groups(self) -> list[tuple[str, list[int]]]:
        """Photographs held by two or more non-cloze cards: ``(sha256, [collocation ids])``.

        The rows ``image_digest_owner`` refuses to create, as they stand today
        (tunatale-jlwy): written before that guard existed, or by a path that had
        none. Drawn pictures (``.svg``) are left out, because two words on one
        drawing is a decision the drawn families record themselves (a synonym
        pair such as ania / nia). A cloze row is left out because a cloze note
        has no Image field, so its leftover image shows nowhere. Ids ascend.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT m.sha256, m.collocation_id FROM media m JOIN collocations c ON c.id = m.collocation_id "
                "WHERE m.kind = 'image' AND m.filename NOT LIKE '%.svg' AND c.card_type != 'cloze' "
                "ORDER BY m.sha256, m.collocation_id"
            ).fetchall()
        groups: dict[str, list[int]] = {}
        for row in rows:
            groups.setdefault(row["sha256"], []).append(row["collocation_id"])
        return [(sha, ids) for sha, ids in groups.items() if len(ids) > 1]

    def image_digest_owner(self, sha256: str, *, exclude_collocation_id: int) -> int | None:
        """Which OTHER card already holds an image with these exact bytes?

        Returns that collocation's id, or None if the bytes are unused.

        The cross-card half of a guard that existed only within one pass.
        ``used_image_urls`` and the pre-stage's ``seen_digests`` both live for the
        duration of a single run, so two words fetched in DIFFERENT passes could
        each be handed the same picture — and identical bytes hash to one
        filename, so the second store is a no-op that silently points two cards
        at one file rather than overwriting anything.

        Measured on the Norwegian deck 2026-09-06: 16 image files each shown on
        two or more different words, every one with a live production card —
        `bitte`/`veldig`/`meget` on one "very" picture, `vite`/`kjenne` on one
        "know", `mene`/`tenke` on one "think". 349 glosses are shared by more
        than one card, so the input is plentiful.

        ⚠️ This is a defect about the CARD, not about the file. A production
        front shows the picture and asks for the word; when two words share it
        the prompt admits more than one right answer and marks a right answer
        wrong — the same shape as the underdetermined cloze of tunatale-keb0.

        A photo with a sentence band under it is still that photo (tunatale-fau0.7):
        the band helps the card that has it, not a second one showing it bare.

        ``exclude_collocation_id`` keeps a card's own image from reading as a
        collision when it is re-stored.
        """
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT collocation_id FROM media WHERE kind = 'image' AND COALESCE(base_sha256, sha256) = ? "
                "AND collocation_id IS NOT NULL AND collocation_id != ? LIMIT 1",
                (sha256, exclude_collocation_id),
            ).fetchone()
        return None if row is None else row["collocation_id"]

    def langeek_image_fingerprints(self, *, exclude_collocation_id: int) -> list[tuple[int, int, str, str | None]]:
        """The LanGeek drawings OTHER cards hold: ``(media id, collocation id, filename, fingerprint)``.

        The near-copy half of ``image_digest_owner`` (tunatale-iiwm.15), read by
        ``vocab_media.image_owner``. A NULL fingerprint has not been computed yet;
        ``''`` is a file that could not be read. A banded drawing is named, and so
        fingerprinted, by the file it was drawn on.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT id, collocation_id, COALESCE(base_filename, filename) AS filename, fingerprint "
                "FROM media WHERE kind = 'image' AND COALESCE(base_filename, filename) LIKE 'lgk\\_%' ESCAPE '\\' AND collocation_id IS NOT NULL AND collocation_id != ? "
                "ORDER BY id",
                (exclude_collocation_id,),
            ).fetchall()
        return [(r["id"], r["collocation_id"], r["filename"], r["fingerprint"]) for r in rows]

    def set_media_fingerprints(self, fingerprints: dict[int, str]) -> None:
        """Record computed fingerprints by media id, in one transaction."""
        with self._get_conn() as conn:
            conn.executemany("UPDATE media SET fingerprint = ? WHERE id = ?", [(f, i) for i, f in fingerprints.items()])
            self._commit(conn)

    def find_media_by_sha256(self, collocation_id: int, kind: str, sha256: str) -> dict[str, Any] | None:
        """Return the media row matching ``(collocation_id, kind, sha256)``, or None.

        Used by the refresh-media path to recognize inline (``data:`` URI)
        images on re-import: those have no Anki filename to dedupe against, so
        we identify them content-wise instead.
        """
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM media WHERE collocation_id = ? AND kind = ? AND sha256 = ?",
                (collocation_id, kind, sha256),
            ).fetchone()
        return dict(row) if row is not None else None

    def list_media_by_sha256(self, sha256: str) -> list[dict[str, Any]]:
        """Every media row, on any card and of any kind, whose file is these bytes."""
        with self._get_conn() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM media WHERE sha256 = ? ORDER BY id", (sha256,))]

    def list_word_tts_since(self, created_at: str) -> list[dict[str, Any]]:
        """The app-voice word clips of TunaTale's own vocab cards stored at or after *created_at* (UTC)."""
        with self._get_conn() as conn:
            rows = conn.execute(
                """
                SELECT m.* FROM media m JOIN collocations c ON c.id = m.collocation_id
                WHERE m.kind = 'audio_tts' AND m.created_at >= ? AND c.card_type = 'vocab' AND c.source != 'anki'
                ORDER BY m.id
                """,
                (created_at,),
            )
            return [dict(r) for r in rows]

    def replace_media_file(self, row_id: int, *, filename: str, sha256: str, size_bytes: int) -> None:
        """Point one media row at another file, keeping its card, its kind and its place among its siblings."""
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE media SET filename = ?, path = ?, anki_filename = ?, sha256 = ?, bytes = ?, mtime_ns = NULL"
                " WHERE id = ?",
                (filename, f"media/{filename}", filename, sha256, size_bytes, row_id),
            )
            self._commit(conn)

    def update_media_file(self, row_id: int, sha256: str, size_bytes: int, *, mtime_ns: int | None = None) -> None:
        """Update sha256, size_bytes, and optionally mtime_ns for an existing media row."""
        with self._get_conn() as conn:
            if mtime_ns is not None:
                conn.execute(
                    "UPDATE media SET sha256 = ?, bytes = ?, mtime_ns = ? WHERE id = ?",
                    (sha256, size_bytes, mtime_ns, row_id),
                )
            else:
                conn.execute(
                    "UPDATE media SET sha256 = ?, bytes = ? WHERE id = ?",
                    (sha256, size_bytes, row_id),
                )
            self._commit(conn)

    def list_media_by_collocation_and_filename(self) -> dict[tuple[int, str], dict[str, Any]]:
        """Return all media rows keyed by ``(collocation_id, anki_filename)``.

        Used by the media-refresh path to batch-load every media row in one
        query instead of per-file ``find_media_by_anki_filename`` calls.
        """
        with self._get_conn() as conn:
            rows = conn.execute("SELECT * FROM media WHERE anki_filename IS NOT NULL").fetchall()
        return {(row["collocation_id"], row["anki_filename"]): dict(row) for row in rows}

    def update_media_stat(self, row_id: int, *, mtime_ns: int, size_bytes: int) -> None:
        """Stamp mtime_ns and size_bytes on an existing media row without changing sha256.

        Used by the mtime-skip path when content hash matches but the stat
        metadata was stale or NULL (e.g. first post-migration warm-up).
        """
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE media SET mtime_ns = ?, bytes = ? WHERE id = ?",
                (mtime_ns, size_bytes, row_id),
            )
            self._commit(conn)

    def get_audio_filenames(self, ids: list[int]) -> dict[int, str]:
        """Batched :meth:`get_audio_filename`: ``{collocation_id: filename}``, Forvo over TTS.

        The card list's ``audio_url`` (tunatale-d4h5): one query for a page of cards.
        """
        if not ids:
            return {}
        placeholders = ",".join("?" * len(ids))
        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT collocation_id, filename FROM media WHERE collocation_id IN ({placeholders}) "
                f"AND kind IN ('audio_forvo','audio_tts') "
                f"ORDER BY CASE kind WHEN 'audio_forvo' THEN 0 ELSE 1 END, id",
                ids,
            ).fetchall()
        out: dict[int, str] = {}
        for r in rows:
            out.setdefault(r["collocation_id"], r["filename"])
        return out

    def get_queue_media(self, ids: list[int]) -> dict[int, dict[str, str]]:
        """Every card's review media in one query: ``{collocation_id: {slot: value}}``.

        The slots are what the per-item lookups return, read the same way: ``image``
        (:meth:`get_image_filename`, newest row), ``audio`` and ``audio_source``
        (:meth:`get_audio_filename` / :meth:`get_audio_source`, Forvo over TTS) and
        ``sentence_audio`` (:meth:`get_sentence_audio_filename`). A missing slot means
        None. The review queue serializes ~100 cards per request; asking per card cost
        ~4 round trips each (tunatale-xnv9.3).
        """
        if not ids:
            return {}
        placeholders = ",".join("?" * len(ids))
        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT collocation_id, kind, filename FROM media WHERE collocation_id IN ({placeholders}) "
                "AND kind IN ('image','audio_forvo','audio_tts','audio_tts_sentence') ORDER BY id",
                ids,
            ).fetchall()
        out: dict[int, dict[str, str]] = {}
        for r in rows:
            slots = out.setdefault(r["collocation_id"], {})
            kind = r["kind"]
            if kind == "image":
                slots["image"] = r["filename"]  # ascending id: the last one is the newest
            elif kind == "audio_tts_sentence":
                slots.setdefault("sentence_audio", r["filename"])
            elif kind == "audio_forvo" and slots.get("audio_source") != "forvo":
                slots["audio"], slots["audio_source"] = r["filename"], "forvo"
            elif kind == "audio_tts" and "audio" not in slots:
                slots["audio"], slots["audio_source"] = r["filename"], "tts"
        return out

    def get_image_filenames(self, ids: list[int]) -> dict[int, str]:
        """Batched lookup: return ``{collocation_id: filename}`` for image media.

        Single query over the provided IDs; returns the most-recent image per
        collocation (highest ``id`` = ``ORDER BY id DESC``, first seen wins).
        Empty input returns ``{}``."""
        if not ids:
            return {}
        placeholders = ",".join("?" * len(ids))
        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT collocation_id, filename FROM media "
                f"WHERE collocation_id IN ({placeholders}) AND kind = 'image' "
                f"ORDER BY id DESC",
                ids,
            ).fetchall()
        result: dict[int, str] = {}
        for row in rows:
            cid = row["collocation_id"]
            if cid not in result:
                result[cid] = row["filename"]
        return result
