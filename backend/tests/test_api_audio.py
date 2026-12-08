"""Tests for audio + phrase + cloze TTS endpoints."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.models import GetLessonAudioResponse, RenderAudioResponse, RenderAudioSection, RenderSectionCue
from app.main import app
from app.models.curriculum import Curriculum
from app.models.lesson import Lesson, Phrase, Section, SectionType
from app.models.srs_item import Direction, SRSState
from tests._helpers.api_app_state import _clean_app_state  # noqa: F401


@pytest.fixture(autouse=True)
def _settings_audio_dir_follows_the_test_tree(tmp_path, monkeypatch):
    """These tests set ``app.state.audio_dir`` but ``resolve_audio_path`` reads
    ``settings.audio_dir``, and since tunatale-kbb.15 step 3 a row stores only a
    basename — so without this every lookup resolves against the REAL
    ``backend/output/audio`` instead of the test tree.

    In production the two are the same object (``main.py`` sets
    ``app.state.audio_dir = settings.audio_dir``); only a test can pull them
    apart, which is what ``TestBasenameStorageInvariant`` exists to keep true.
    """
    from app.config import settings as _settings

    monkeypatch.setattr(_settings, "audio_dir", tmp_path)


def _make_mock_lesson_with_sections() -> Lesson:
    return Lesson(
        title="Day 1: Ordering Coffee",
        language_code="sl",
        sections=[
            Section(
                section_type=SectionType.KEY_PHRASES,
                phrases=[Phrase(text="dober dan", voice_id="sl-SI-PetraNeural", language_code="sl")],
            ),
            Section(
                section_type=SectionType.NATURAL_SPEED,
                phrases=[Phrase(text="hvala", voice_id="sl-SI-PetraNeural", language_code="sl")],
            ),
        ],
    )


def _fake_render(lesson, full_path, section_paths=None, *, on_progress=None):
    """Fake renderer.render: writes minimal audio bytes and returns mock cues.

    Mirrors the real signature, including ``full_path=None`` for a render that
    produces section files only.
    """
    if full_path is not None:
        full_path.write_bytes(b"audio")
    if section_paths:
        for sp in section_paths:
            sp.write_bytes(b"section audio")
    from app.audio.cues import Cue

    cues = [
        Cue(
            index=0,
            start_ms=0,
            end_ms=1000,
            section_index=None,
            section_type=None,
            phrase_index=0,
            role="narrator",
            language_code="en",
            text=lesson.title,
            ref={"kind": "narration"},
        )
    ]
    idx = 1
    for si, section in enumerate(lesson.sections):
        for pi, phrase in enumerate(section.phrases):
            cues.append(
                Cue(
                    index=idx,
                    start_ms=idx * 1000,
                    end_ms=(idx + 1) * 1000,
                    section_index=si,
                    section_type=section.section_type.value,
                    phrase_index=pi,
                    role=phrase.role,
                    language_code=phrase.language_code,
                    text=phrase.text,
                    ref={"kind": "line", "target_index": 0},
                )
            )
            idx += 1
    return cues


class TestAudioEndpoints:
    """Tests for audio render and retrieval endpoints."""

    async def test_render_audio_returns_404_for_missing_lesson(self):
        from app.storage.store import ContentStore

        app.state.content_store = ContentStore(":memory:")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/audio/render", json={"lesson_id": "nonexistent"})
        assert response.status_code == 404

    async def test_audio_render_returns_200(self, tmp_path):
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "test-lesson-id"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/audio/render", json={"lesson_id": lesson_id})

        assert response.status_code == 200
        data = response.json()
        assert "audio_id" in data
        assert store.get_audio_file_row(data["audio_id"]) is not None

    async def test_render_writes_no_full_lesson_file(self, tmp_path):
        """A render produces the section files only; the full row keeps the timeline.

        The full-lesson concatenation is ~140s of a ~345s render and nothing
        plays it, so it is not encoded. The row is NOT deleted — ``GET
        /api/audio/lesson/{id}`` 404s the whole payload without it, and the
        player needs its full-timeline cues — so what changes is one column.
        """
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "lesson-no-full-file"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            assert response.status_code == 200
            data = response.json()

            # The full row is still there, with the cues the player navigates by.
            full_row = store.get_audio_file_row(data["audio_id"])
            assert full_row is not None
            assert full_row["section_index"] is None
            assert full_row["file_path"] is None, f"a full file was still written: {full_row}"
            assert json.loads(full_row["cues_json"]) == data["cues"]

            # Exactly the section files, each one named for its row's audio_id.
            section_ids = {s["audio_id"] for s in data["sections"]}
            written = sorted(p.name for p in tmp_path.iterdir() if p.is_file())
            assert len(written) == len(section_ids), f"audio_dir holds {written}"
            assert all(any(name.startswith(sid) for sid in section_ids) for name in written), written

            # And the lesson payload is served exactly as before.
            got = await client.get(f"/api/audio/lesson/{lesson_id}")
            assert got.status_code == 200
            served = got.json()
            assert served["audio_id"] == data["audio_id"]
            assert served["cues"] == data["cues"]
            assert [s["audio_id"] for s in served["sections"]] == [s["audio_id"] for s in data["sections"]]

    async def test_rerender_after_a_fileless_full_row_succeeds(self, tmp_path):
        """A second render must not trip over the first one's NULL file_path.

        The re-render path reads every existing row to unlink its files, and
        ``Path(None)`` is a TypeError — so this is the first thing that breaks
        if a NULL is not skipped where the rows are read.
        """
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "lesson-rerender-null"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first = await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            assert first.status_code == 200
            second = await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            assert second.status_code == 200, second.text
            assert second.json()["audio_id"] != first.json()["audio_id"]
            assert store.get_audio_file_row(second.json()["audio_id"])["file_path"] is None

    async def test_render_returns_sections_in_response(self, tmp_path):
        """POST /api/audio/render response includes a sections array."""
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "lesson-sections-test"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/audio/render", json={"lesson_id": lesson_id})

        assert response.status_code == 200
        data = response.json()
        assert "sections" in data
        assert len(data["sections"]) == len(mock_lesson.sections)

        sec = data["sections"][0]
        assert "audio_id" in sec
        assert sec["section_index"] == 0
        assert sec["section_type"] == "key_phrases"
        assert sec["title"] == "Key Phrases"

    async def test_render_replaces_existing_rows(self, tmp_path):
        """Re-rendering a lesson replaces stale rows so count is exactly len(sections)+1."""
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "lesson-replace-test"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        expected_count = len(mock_lesson.sections) + 1  # sections + full row

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # First render
            resp1 = await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            assert resp1.status_code == 200
            after_first = store.list_audio_files_for_lesson(lesson_id)
            assert len(after_first) == expected_count, (
                f"Expected {expected_count} rows after first render, got {len(after_first)}"
            )

            # Second render — should replace, not append
            resp2 = await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            assert resp2.status_code == 200
            after_second = store.list_audio_files_for_lesson(lesson_id)
            assert len(after_second) == expected_count, (
                f"Expected {expected_count} rows after re-render, got {len(after_second)}"
            )

            # Audio IDs should be different (new cohort)
            assert resp1.json()["audio_id"] != resp2.json()["audio_id"]

    async def test_failed_rerender_preserves_existing_rows(self, tmp_path):
        """A render that raises must not leave the lesson without audio rows.

        Guards backlog 14: the old code deleted rows *before* rendering, so a
        render failure 404'd the lesson even though the old files were still on
        disk. Now rows are deleted only after a successful render.
        """
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "lesson-failed-rerender"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        expected_count = len(mock_lesson.sections) + 1

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp1 = await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            assert resp1.status_code == 200
            assert len(store.list_audio_files_for_lesson(lesson_id)) == expected_count

            # Second render fails mid-flight — now returns 503.
            mock_renderer.render = AsyncMock(side_effect=RuntimeError("renderer blew up"))
            resp2 = await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            assert resp2.status_code == 503
            assert "renderer blew up" in resp2.json()["detail"]

            # The old rows must survive — the lesson still has its audio.
            after_fail = store.list_audio_files_for_lesson(lesson_id)
            assert len(after_fail) == expected_count, "failed render wiped the existing audio rows"

    async def test_successful_rerender_unlinks_old_files(self, tmp_path):
        """A successful re-render removes the previous cohort's files from disk.

        Guards backlog 14 part 2: every render mints new UUID paths, so without
        an explicit unlink the old files leaked forever.
        """

        from app.audio.paths import resolve_audio_path
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "lesson-unlink-old"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            # The file-less rows are excluded on purpose: this test is about
            # files leaking on disk, and the full-lesson row now has no file to
            # leak (tunatale-guzo.3). `resolve_audio_path(None)` is a TypeError.
            old_paths = [r["file_path"] for r in store.list_audio_files_for_lesson(lesson_id) if r["file_path"]]
            assert old_paths and all(resolve_audio_path(p).exists() for p in old_paths)

            await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            new_paths = [r["file_path"] for r in store.list_audio_files_for_lesson(lesson_id) if r["file_path"]]

            assert all(not resolve_audio_path(p).exists() for p in old_paths), "old cohort files were not unlinked"
            assert all(resolve_audio_path(p).exists() for p in new_paths), "new cohort files should be on disk"
            assert set(old_paths).isdisjoint(new_paths)

    async def test_render_returns_cues_in_post_response(self, tmp_path):
        """POST /api/audio/render includes cues in the response body."""
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "lesson-cues-post"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/audio/render", json={"lesson_id": lesson_id})

        assert response.status_code == 200
        data = response.json()
        assert "cues" in data
        assert len(data["cues"]) > 0
        first = data["cues"][0]
        assert "start_ms" in first
        assert "end_ms" in first
        assert "index" in first
        assert "text" in first

    async def test_render_persists_cues_in_store(self, tmp_path):
        """After render, cues are persisted on the full-lesson audio row."""
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "lesson-cues-persist"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/audio/render", json={"lesson_id": lesson_id})

        assert response.status_code == 200
        data = response.json()
        full_row = store.get_audio_file_row(data["audio_id"])
        assert full_row is not None
        assert full_row["cues_json"] is not None

    async def test_render_audio_response_keys_match_model(self, tmp_path):
        """Oracle for the response_model flip (openapi ledger batch 7)."""
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "lesson-render-keys"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/audio/render", json={"lesson_id": lesson_id})

        assert response.status_code == 200
        data = response.json()
        assert set(data.keys()) == {"audio_id", "lesson_id", "sections", "cues", "role_rotation_offset"}
        assert set(data["sections"][0].keys()) == {
            "audio_id",
            "section_index",
            "section_type",
            "title",
            "role",
            "english_cue",
            "names",
        }
        # Set on a take_role section only (tunatale-h0q3.12).
        assert {(s["role"], s["english_cue"], s["names"]) for s in data["sections"]} == {(None, None, None)}
        assert set(data["cues"][0].keys()) == {
            "index",
            "start_ms",
            "end_ms",
            "section_index",
            "section_type",
            "phrase_index",
            "role",
            "language_code",
            "text",
            "ref",
        }
        # ref is built as {"kind": "narration"} (no target_index) on the title
        # cue and {"kind": "line", "target_index": N} on L2 line cues — both
        # branches must survive the response model (exclude_unset).
        assert set(data["cues"][0]["ref"].keys()) == {"kind"}
        assert set(data["cues"][1]["ref"].keys()) == {"kind", "target_index"}
        assert set(RenderAudioResponse.model_fields) == {
            "audio_id",
            "lesson_id",
            "sections",
            "cues",
            "role_rotation_offset",
        }
        assert set(RenderAudioSection.model_fields) == {
            "audio_id",
            "section_index",
            "section_type",
            "title",
            "role",
            "english_cue",
            "names",
        }
        assert set(RenderSectionCue.model_fields) == {
            "index",
            "start_ms",
            "end_ms",
            "section_index",
            "section_type",
            "phrase_index",
            "role",
            "language_code",
            "text",
            "ref",
        }

    async def test_get_lesson_audio_keys_match_model(self, tmp_path):
        """Oracle for the response_model flip (bp-ledger-burndown stage 3)."""
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "lesson-keys-test"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            response = await client.get(f"/api/audio/lesson/{lesson_id}")

        assert set(response.json().keys()) == {"audio_id", "lesson_id", "sections", "cues", "role_rotation_offset"}
        assert set(GetLessonAudioResponse.model_fields) == {
            "audio_id",
            "lesson_id",
            "sections",
            "cues",
            "role_rotation_offset",
        }

    async def test_get_lesson_audio_endpoint(self, tmp_path):
        """GET /api/audio/lesson/{lesson_id} returns existing audio files list."""
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "lesson-lookup-test"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        # First render
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            response = await client.get(f"/api/audio/lesson/{lesson_id}")

        assert response.status_code == 200
        data = response.json()
        assert "audio_id" in data
        assert "sections" in data
        assert len(data["sections"]) == len(mock_lesson.sections)

    async def test_get_lesson_audio_includes_cues(self, tmp_path):
        """GET /api/audio/lesson/{id} includes cues in the response."""
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "lesson-cues-get"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            response = await client.get(f"/api/audio/lesson/{lesson_id}")

        assert response.status_code == 200
        data = response.json()
        assert "cues" in data
        assert len(data["cues"]) > 0

        # A7: each section carries its own rebased cue list (not just the full
        # track). Without this the frontend's per-variant subtitle sync is dead.
        for s in data["sections"]:
            assert "cues" in s
        natural = next(s for s in data["sections"] if s["section_type"] == "natural_speed")
        assert natural["cues"] is not None
        assert natural["cues"][0]["start_ms"] == 0  # rebased to its own zero

    async def test_get_lesson_audio_scrubs_slow_section_cue_text(self, tmp_path):
        """A7 + A6: a slow section's cues expose natural text through the API,
        never the ellipsis-broken text that drives TTS."""
        from app.storage.store import ContentStore

        lesson = Lesson(
            title="T",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[Phrase(text="hvala", voice_id="sl-SI-PetraNeural", language_code="sl")],
                ),
                Section(
                    section_type=SectionType.SLOW_SPEED,
                    phrases=[Phrase(text="hva ... la", voice_id="sl-SI-PetraNeural", language_code="sl")],
                ),
            ],
        )
        store = ContentStore(":memory:")
        lesson_id = "lesson-slow-scrub"
        store.save_lesson(lesson_id, "cur", 1, lesson)

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)
        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            response = await client.get(f"/api/audio/lesson/{lesson_id}")

        data = response.json()
        slow = next(s for s in data["sections"] if s["section_type"] == "slow_speed")
        line_texts = [
            c["text"] for c in slow["cues"] if c["language_code"] == "sl" and (c["ref"] or {}).get("kind") == "line"
        ]
        assert line_texts == ["hvala"]
        assert all(" ... " not in t for t in line_texts)

    async def test_get_lesson_audio_returns_null_cues_for_old_lesson(self, tmp_path):
        """GET /api/audio/lesson/{id} returns cues:null for lessons without manifest."""
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        lesson_id = "old-no-cues"

        # Insert a full-lesson row with cues_json=NULL (simulating pre-manifest lesson)
        store.save_audio_file("old-full-id", lesson_id, "/tmp/old.wav")
        store.save_audio_file(
            "old-sec-id", lesson_id, "/tmp/old-sec.wav", section_index=0, section_type="natural_speed"
        )

        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(f"/api/audio/lesson/{lesson_id}")

        assert response.status_code == 200
        data = response.json()
        assert "cues" in data
        assert data["cues"] is None

    async def test_get_lesson_audio_returns_404_when_not_rendered(self):
        """GET /api/audio/lesson/{lesson_id} returns 404 when no audio exists."""
        from app.storage.store import ContentStore

        app.state.content_store = ContentStore(":memory:")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/lesson/never-rendered-id")
        assert response.status_code == 404

    async def test_get_audio_sets_content_disposition(self, tmp_path):
        """GET /api/audio/{audio_id} sets Content-Disposition with sanitized filename."""
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        curriculum = Curriculum(id="c-dl", topic="ordering coffee", language_code="sl", cefr_level="A2")
        store.save_curriculum("c-dl", curriculum)
        lesson_id = "lesson-download-test"
        store.save_lesson(lesson_id, "c-dl", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            render_resp = await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            data = render_resp.json()

            # A section id, not the full one: a render no longer encodes the
            # full lesson, so the full row is the one id with no file behind it
            # (tunatale-guzo.3). The header is a property of the endpoint, not
            # of which row is asked for.
            section_audio_id = data["sections"][0]["audio_id"]
            response = await client.get(f"/api/audio/{section_audio_id}")

        assert response.status_code == 200
        cd = response.headers.get("content-disposition", "")
        assert "attachment" in cd
        # Default delivery codec is opus, so the rendered file is served as .opus.
        assert ".opus" in cd
        assert "ordering_coffee" in cd.lower()

    async def test_get_audio_serves_ogg_media_type_for_opus_file(self, tmp_path):
        """A stored .opus file is served as audio/ogg (media type inferred from suffix)."""
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        opus = tmp_path / "audio.opus"
        opus.write_bytes(b"OggS-fake-opus")
        store.save_audio_file("opus-audio", "ghost-lesson", str(opus))
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/opus-audio")

        assert response.status_code == 200
        assert response.headers["content-type"] == "audio/ogg"
        assert ".opus" in response.headers.get("content-disposition", "")

    async def test_get_audio_serves_a_row_recorded_on_another_machine(self, tmp_path, monkeypatch):
        """A DB carried to a new host still serves its audio.

        Measured on the real Norwegian DB (tunatale-kbb.15): 100 of 104
        ``audio_files`` rows store an absolute path naming the author's home
        directory. Moving the data to the production box makes every one of them
        point at a path that does not exist there, and the endpoint 404s — the
        bytes migrate fine, only the recorded string does not travel.
        """
        from app.config import settings
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        # The file exists HERE, under this machine's audio dir…
        monkeypatch.setattr(settings, "audio_dir", tmp_path)
        (tmp_path / "moved.opus").write_bytes(b"OggS-fake-opus")
        # …while the row still names where it was written on the OLD machine.
        store.save_audio_file("moved-audio", "ghost-lesson", "/Users/someone-else/backend/output/audio/moved.opus")
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/moved-audio")

        assert response.status_code == 200
        assert response.content == b"OggS-fake-opus"

    async def test_get_audio_serves_a_row_stored_relative_to_the_old_cwd(self, tmp_path, monkeypatch):
        """The other 4 of 104 rows are relative, and resolve against the CWD.

        In the container the CWD is ``/app``, not the audio directory, so these
        miss for a different reason than the absolute ones. Same fix.
        """
        from app.config import settings
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        monkeypatch.setattr(settings, "audio_dir", tmp_path)
        (tmp_path / "rel.opus").write_bytes(b"OggS-fake-opus")
        store.save_audio_file("rel-audio", "ghost-lesson", "output/audio/rel.opus")
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/rel-audio")

        assert response.status_code == 200

    async def test_get_audio_still_404s_when_the_file_is_genuinely_absent(self, tmp_path, monkeypatch):
        """The control, and the one outcome the fix must not produce.

        "Resolve harder" must not become "assume it is there": a row whose file
        is really gone has to stay a 404, or a missing render reads as success.
        """
        from app.config import settings
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        monkeypatch.setattr(settings, "audio_dir", tmp_path)
        store.save_audio_file("gone-audio", "ghost-lesson", "/Users/someone-else/backend/output/audio/gone.opus")
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/gone-audio")

        assert response.status_code == 404

    async def test_get_audio_serves_wav_media_type_for_wav_file(self, tmp_path):
        """A pre-existing .wav file still serves as audio/wav (back-compat)."""
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        wav = tmp_path / "audio.wav"
        wav.write_bytes(b"RIFF-fake-wav")
        store.save_audio_file("wav-audio", "ghost-lesson", str(wav))
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/wav-audio")

        assert response.status_code == 200
        assert response.headers["content-type"] == "audio/wav"

    async def test_get_audio_section_content_disposition(self, tmp_path):
        """GET /api/audio/{section_audio_id} includes topic, day, and section type in filename."""
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        curriculum = Curriculum(id="c-sec-dl", topic="ordering coffee", language_code="sl", cefr_level="A2")
        store.save_curriculum("c-sec-dl", curriculum)
        lesson_id = "lesson-sec-dl-test"
        store.save_lesson(lesson_id, "c-sec-dl", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            render_resp = await client.post("/api/audio/render", json={"lesson_id": lesson_id})
            sec_audio_id = render_resp.json()["sections"][0]["audio_id"]
            response = await client.get(f"/api/audio/{sec_audio_id}")

        assert response.status_code == 200
        cd = response.headers.get("content-disposition", "")
        assert "attachment" in cd
        assert "Key_Phrases" in cd
        assert "ordering_coffee" in cd.lower()
        assert "Day01" in cd

    async def test_audio_get_returns_404_when_missing(self):
        from app.storage.store import ContentStore

        app.state.content_store = ContentStore(":memory:")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/nonexistent-id")
        assert response.status_code == 404

    async def test_get_lesson_audio_returns_404_when_no_full_row(self):
        """GET /audio/lesson/{id} returns 404 when only section rows exist (no full-lesson row)."""
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        # Save a section-only row (section_index=0, no full row)
        store.save_audio_file("sec-1", "lesson-x", "/tmp/sec.wav", section_index=0, section_type="key_phrases")
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/lesson/lesson-x")

        assert response.status_code == 404
        assert "Full lesson audio" in response.json()["detail"]

    async def test_get_lesson_audio_falls_back_for_unknown_section_type(self):
        """GET /audio/lesson/{id} gracefully uses raw string when section_type is unrecognized."""
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        # Full row
        store.save_audio_file("full-1", "lesson-y", "/tmp/full.wav")
        # Section row with unknown section_type
        store.save_audio_file("sec-2", "lesson-y", "/tmp/sec.wav", section_index=0, section_type="unknown_custom")
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/lesson/lesson-y")

        assert response.status_code == 200
        data = response.json()
        # The title should fall back to the raw section_type string
        assert data["sections"][0]["title"] == "unknown_custom"

    async def test_get_audio_returns_404_when_file_missing_on_disk(self, tmp_path):
        """GET /api/audio/{audio_id} returns 404 when DB row exists but file is absent."""
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        nonexistent_path = str(tmp_path / "does_not_exist.wav")
        store.save_audio_file("audio-gone", "lesson-z", nonexistent_path)
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/audio-gone")

        assert response.status_code == 404
        assert "missing" in response.json()["detail"]

    # ── ZIP download endpoint tests ───────────────────────────────────────

    async def test_zip_download_returns_zip_with_sections(self, tmp_path):
        """GET /api/audio/lesson/{id}/zip returns a ZIP containing all section WAVs."""
        import io
        import zipfile

        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        curriculum = Curriculum(id="c1", topic="ordering coffee", language_code="sl", cefr_level="A2")
        store.save_curriculum("c1", curriculum)
        store.save_lesson("lesson-zip-1", "c1", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/audio/render", json={"lesson_id": "lesson-zip-1"})
            response = await client.get("/api/audio/lesson/lesson-zip-1/zip")

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        z = zipfile.ZipFile(io.BytesIO(response.content))
        names = z.namelist()
        # one per section, and no _00_Full: the full concatenation is not encoded
        assert len(names) == len(mock_lesson.sections)
        assert not any("_00_Full" in name for name in names)

    async def test_zip_download_filenames_include_topic_and_day(self, tmp_path):
        """ZIP filenames include sanitized curriculum topic and zero-padded day."""
        import io
        import zipfile

        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        curriculum = Curriculum(id="c2", topic="ordering coffee", language_code="sl", cefr_level="A2")
        store.save_curriculum("c2", curriculum)
        store.save_lesson("lesson-zip-2", "c2", 3, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/audio/render", json={"lesson_id": "lesson-zip-2"})
            response = await client.get("/api/audio/lesson/lesson-zip-2/zip")

        assert response.status_code == 200
        z = zipfile.ZipFile(io.BytesIO(response.content))
        names = z.namelist()
        for name in names:
            assert "ordering_coffee" in name.lower()
            assert "Day03" in name
        # Sections only — there is no 00 slot for a full file that is not
        # encoded. opus is the default codec.
        assert names[0].endswith("_01_Key_Phrases.opus")
        assert names[1].endswith("_02_Natural_Speed.opus")

    async def test_zip_download_content_disposition_header(self, tmp_path):
        """ZIP Content-Disposition includes topic and day in the filename."""
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        curriculum = Curriculum(id="c3", topic="ordering coffee", language_code="sl", cefr_level="A2")
        store.save_curriculum("c3", curriculum)
        store.save_lesson("lesson-zip-3", "c3", 2, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/audio/render", json={"lesson_id": "lesson-zip-3"})
            response = await client.get("/api/audio/lesson/lesson-zip-3/zip")

        assert response.status_code == 200
        cd = response.headers.get("content-disposition", "")
        assert "attachment" in cd
        assert ".zip" in cd
        assert "ordering_coffee" in cd.lower()
        assert "Day02" in cd

    async def test_zip_download_returns_404_when_no_audio(self):
        """GET /api/audio/lesson/{id}/zip returns 404 when no audio exists."""
        from app.storage.store import ContentStore

        app.state.content_store = ContentStore(":memory:")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/lesson/no-audio/zip")
        assert response.status_code == 404

    async def test_zip_download_returns_404_when_no_sections(self):
        """GET /api/audio/lesson/{id}/zip returns 404 when only a full-lesson row exists."""
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        store.save_audio_file("full-only", "lesson-no-sec", "/tmp/full.wav")
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/lesson/lesson-no-sec/zip")
        assert response.status_code == 404
        assert "section" in response.json()["detail"].lower()

    async def test_zip_download_falls_back_when_curriculum_missing(self, tmp_path):
        """ZIP endpoint uses lesson title as fallback when curriculum is not found."""
        import io
        import zipfile

        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        # Save lesson with a curriculum_id that has no corresponding curriculum row
        store.save_lesson("lesson-zip-fallback", "missing-c", 5, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post("/api/audio/render", json={"lesson_id": "lesson-zip-fallback"})
            response = await client.get("/api/audio/lesson/lesson-zip-fallback/zip")

        assert response.status_code == 200
        z = zipfile.ZipFile(io.BytesIO(response.content))
        names = z.namelist()
        # sections only; the fallback naming applies to each of them
        assert len(names) == len(mock_lesson.sections)
        assert all("Day05" in name for name in names)

    async def test_get_audio_404s_for_a_row_with_no_file(self, tmp_path):
        """A full-lesson row is a timeline record, not a download: 404, not 500.

        `resolve_audio_path(None)` is a TypeError, so without the guard this is
        a 500 on the id every lesson payload points at.
        """
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        store.save_audio_file("full-nofile", "lesson-nofile", None, cues_json="[]")
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/full-nofile")
        assert response.status_code == 404
        assert response.json()["detail"] == "Audio file missing"

    async def test_zip_of_a_lesson_with_no_full_file_has_every_section(self, tmp_path):
        """The ZIP is the sections a listener can actually use."""
        import io
        import zipfile

        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        store.save_audio_file("full-nofile", "lesson-zip-nofile", None, cues_json="[]")
        for i, sec_type in enumerate(("key_phrases", "natural_speed")):
            path = tmp_path / f"sec{i}.opus"
            path.write_bytes(b"audio")
            store.save_audio_file(f"sec{i}", "lesson-zip-nofile", str(path), section_index=i, section_type=sec_type)
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/lesson/lesson-zip-nofile/zip")

        assert response.status_code == 200
        names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
        assert len(names) == 2, names
        assert not any("_00_Full" in name for name in names), names

    async def test_zip_still_includes_a_legacy_full_file(self, tmp_path):
        """A lesson rendered before guzo.3 has a full file, and keeps its 00 slot.

        The new-filename tests above all render fresh, so nothing covers the
        other population: the drop is on a row with no FILE, not on the full row.
        """
        import io
        import zipfile

        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        full = tmp_path / "legacy-full.opus"
        full.write_bytes(b"audio")
        store.save_audio_file("full-legacy", "lesson-legacy-zip", str(full), cues_json="[]")
        for i, sec_type in enumerate(("key_phrases", "natural_speed")):
            path = tmp_path / f"lsec{i}.opus"
            path.write_bytes(b"audio")
            store.save_audio_file(f"lsec{i}", "lesson-legacy-zip", str(path), section_index=i, section_type=sec_type)
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/lesson/lesson-legacy-zip/zip")

        assert response.status_code == 200
        names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
        assert len(names) == 3, names
        assert names[0].endswith("_00_Full.opus"), names

    async def test_zip_download_returns_404_when_section_file_missing_on_disk(self, tmp_path):
        """ZIP endpoint returns 404 when a section file is absent from disk."""
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        store.save_audio_file("full-x", "lesson-missing-file", str(tmp_path / "full.wav"))
        store.save_audio_file(
            "sec-x", "lesson-missing-file", str(tmp_path / "missing.wav"), section_index=0, section_type="key_phrases"
        )
        # Write the full file but NOT the section file
        (tmp_path / "full.wav").write_bytes(b"audio")
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/lesson/lesson-missing-file/zip")
        assert response.status_code == 404
        assert "missing" in response.json()["detail"].lower()

    async def test_zip_download_falls_back_to_defaults_when_lesson_row_missing(self, tmp_path):
        """ZIP uses fallback topic/day when no lesson row exists in the DB."""
        import io
        import zipfile

        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        # Save only audio rows — no lesson row in lessons table
        sec_path = tmp_path / "sec.wav"
        sec_path.write_bytes(b"audio")
        store.save_audio_file(
            "sec-no-lesson", "lesson-ghost", str(sec_path), section_index=0, section_type="key_phrases"
        )
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/lesson/lesson-ghost/zip")

        assert response.status_code == 200
        z = zipfile.ZipFile(io.BytesIO(response.content))
        assert len(z.namelist()) == 1

    async def test_build_section_filename_falls_back_for_unknown_section_type(self, tmp_path):
        """_build_section_filename uses the raw string for unrecognized section types."""
        from app.api.audio import _build_section_filename

        name = _build_section_filename("topic", 1, 0, "custom_unknown")
        assert "custom_unknown" in name
        assert name.endswith(".wav")

    async def test_get_audio_falls_back_when_no_lesson_row(self, tmp_path):
        """GET /api/audio/{id} uses fallback name when lesson row is absent."""
        from app.storage.store import ContentStore

        store = ContentStore(":memory:")
        wav = tmp_path / "audio.wav"
        wav.write_bytes(b"data")
        # Save audio row but no lesson row
        store.save_audio_file("audio-no-lesson", "ghost-lesson", str(wav))
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/audio-no-lesson")

        assert response.status_code == 200
        cd = response.headers.get("content-disposition", "")
        assert "audio" in cd
        assert ".wav" in cd

    async def test_get_audio_uses_lesson_title_when_curriculum_missing(self, tmp_path):
        """GET /api/audio/{id} falls back to lesson title when curriculum row is absent."""
        from app.storage.store import ContentStore

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=_fake_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        # Save lesson with no matching curriculum
        store.save_lesson("lesson-no-c", "nonexistent-curriculum", 2, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            render_resp = await client.post("/api/audio/render", json={"lesson_id": "lesson-no-c"})
            sec_id = render_resp.json()["sections"][0]["audio_id"]
            response = await client.get(f"/api/audio/{sec_id}")

        assert response.status_code == 200
        cd = response.headers.get("content-disposition", "")
        assert ".opus" in cd
        # Lesson title is "Day 1: Ordering Coffee" → sanitized
        assert "Day_1" in cd or "Ordering_Coffee" in cd


class TestCreatePhraseIntegration:
    """Integration tests for multi-word phrase creation via POST /api/srs/items."""

    async def test_create_multiword_item_returns_201(self):
        """POST /api/srs/items with word_count=2 creates a SyntacticUnit with lemma=None."""
        from app.srs.database import SRSDatabase

        db = SRSDatabase(":memory:")
        app.state.srs_db = db

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/srs/items",
                json={"text": "centru mesta", "language_code": "sl", "word_count": 2, "translation": ""},
            )

        assert response.status_code == 201
        data = response.json()
        assert data["text"] == "centru mesta"
        # Multi-word items have no lemma
        assert data.get("translation") == ""

    async def test_create_multiword_item_duplicate_returns_409(self):
        """Second POST with same text returns 409 Conflict."""
        from app.srs.database import SRSDatabase

        db = SRSDatabase(":memory:")
        app.state.srs_db = db

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post(
                "/api/srs/items",
                json={"text": "centru mesta", "language_code": "sl", "word_count": 2, "translation": ""},
            )
            response = await client.post(
                "/api/srs/items",
                json={"text": "centru mesta", "language_code": "sl", "word_count": 2, "translation": ""},
            )

        assert response.status_code == 409

    async def test_create_phrase_then_transcript_shows_collocation_span(self):
        """After creating 'centru mesta', transcript tokens for that phrase
        share a collocation_span_id and collocation_lemma='centru mesta'."""
        from app.models.lesson import Lesson, Phrase, Section, SectionType
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        lesson = Lesson(
            title="Day 1",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(
                            text="v centru mesta",
                            voice_id="female-1",
                            language_code="sl",
                            role="female-1",
                        )
                    ],
                )
            ],
            key_phrases=[],
        )

        db = SRSDatabase(":memory:")
        store = ContentStore(":memory:")
        store.save_lesson("lesson-phrase", "curriculum-1", 1, lesson)
        app.state.srs_db = db
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Create the phrase
            create_resp = await client.post(
                "/api/srs/items",
                json={"text": "centru mesta", "language_code": "sl", "word_count": 2, "translation": "city centre"},
            )
            assert create_resp.status_code == 201

            # Fetch transcript — match_spans should pick up the new collocation
            transcript_resp = await client.get("/api/srs/content/lesson-phrase/transcript")
            assert transcript_resp.status_code == 200

        data = transcript_resp.json()
        words = data["dialogue_lines"][0]["words"]

        # Find centru and mesta tokens
        centru = next((w for w in words if w["surface"] == "centru"), None)
        mesta = next((w for w in words if w["surface"] == "mesta"), None)

        assert centru is not None, "centru token not found"
        assert mesta is not None, "mesta token not found"
        assert centru["collocation_span_id"] is not None
        assert mesta["collocation_span_id"] is not None
        assert centru["collocation_span_id"] == mesta["collocation_span_id"]
        assert centru["collocation_lemma"] == "centru mesta"


class TestClozeTTSIntegration:
    """Tests for cloze TTS audio generation via /listen and /review-queue."""

    async def test_review_queue_returns_word_audio_url_for_cloze(self):
        """Cloze cards in the review queue have word_audio_url set; vocab cards do not."""
        from datetime import date

        from app.models.srs_item import DirectionState
        from app.models.syntactic_unit import SyntacticUnit
        from app.srs.database import SRSDatabase

        db = SRSDatabase(":memory:")
        app.state.srs_db = db

        # Cloze collocation
        cloze_unit = SyntacticUnit(
            text="je",
            translation="is",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="je",
            card_type="cloze",
            source_sentence="Kje je banka?",
        )
        cloze_dir = {
            Direction.PRODUCTION: DirectionState(
                Direction.PRODUCTION,
                date.today(),
                state=SRSState.NEW,
            )
        }
        cloze_id = db.upsert_by_guid(cloze_unit, "sl", cloze_dir)

        db.add_media(cloze_id, "audio_tts_sentence", "tts_sentence_abc.mp3", "/tmp/s.mp3", "", "s1", 100)
        db.add_media(cloze_id, "audio_tts", "tts_je.mp3", "/tmp/w.mp3", "", "w1", 100)

        # Vocab collocation
        vocab_unit = SyntacticUnit(
            text="banka",
            translation="bank",
            word_count=1,
            difficulty=1,
            source="llm",
            lemma="banka",
        )
        dirs = {
            Direction.RECOGNITION: DirectionState(Direction.RECOGNITION, date.today(), state=SRSState.NEW),
            Direction.PRODUCTION: DirectionState(Direction.PRODUCTION, date.today(), state=SRSState.NEW),
        }
        vocab_id = db.upsert_by_guid(vocab_unit, "sl", dirs)
        db.add_media(vocab_id, "audio_tts", "tts_banka.mp3", "/tmp/w.mp3", "", "w2", 100)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/srs/review-queue", params={"session_start": "1"})
        assert response.status_code == 200

        items = response.json()["queue"]
        cloze_items = [i for i in items if i.get("card_type") == "cloze"]
        vocab_items = [i for i in items if i.get("card_type") == "vocab"]

        assert len(cloze_items) >= 1
        assert len(vocab_items) >= 1

        for ci in cloze_items:
            assert ci.get("word_audio_url") is not None, f"cloze {ci['text']} missing word_audio_url"
            assert ci.get("audio_url") is not None, f"cloze {ci['text']} missing audio_url"

        for vi in vocab_items:
            assert vi.get("word_audio_url") is None, f"vocab {vi['text']} should not have word_audio_url"
            assert vi.get("audio_url") is not None, f"vocab {vi['text']} missing audio_url"

    async def test_save_creates_media_for_new_cloze(self, monkeypatch):
        """New cloze from the Grade save gets both audio_tts_sentence and audio_tts media rows."""
        import app.audio.cloze_tts as cloze_tts_mod

        async def _fake_tts(text, voice="sl-SI-PetraNeural"):
            return b"fake-mp3"

        monkeypatch.setattr(cloze_tts_mod, "generate_tts_audio", _fake_tts)

        from app.models.lesson import Lesson, Phrase, Section, SectionType
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        lesson = Lesson(
            title="Day 1",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(text="Kje je banka?", voice_id="female-1", language_code="sl", role="female-1"),
                    ],
                )
            ],
            key_phrases=[],
        )

        db = SRSDatabase(":memory:")
        store = ContentStore(":memory:")
        store.save_lesson("lesson-ct", "curriculum-1", 1, lesson)
        app.state.srs_db = db
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-ct/grade", json={})
        assert response.status_code == 200

        for lemma in ("kje", "je"):
            coll = db.get_collocation_by_lemma_with_id(lemma)
            assert coll is not None, f"{lemma} should exist"
            coll_id, _ = coll
            sent_fn = db.get_sentence_audio_filename(coll_id)
            word_fn = db.get_audio_filename(coll_id)
            assert sent_fn is not None, f"{lemma} missing sentence audio filename"
            assert word_fn is not None, f"{lemma} missing word audio filename"
            assert sent_fn.startswith("tts_sentence_")
            assert word_fn.startswith("tts_")

    async def test_save_tolerates_synthesizer_error_new_cloze(self, monkeypatch):
        """New function-word cloze card is created even if TTS fails."""
        import app.api.srs as srs_mod

        async def _broken_synth(db, collocation_id, sentence, word, *, voice=None):
            raise RuntimeError("TTS failed")

        monkeypatch.setattr(srs_mod, "synthesize_cloze_audios", _broken_synth)

        from app.models.lesson import Lesson, Phrase, Section, SectionType
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        lesson = Lesson(
            title="Day 1",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(
                            text="Kje je banka v Ljubljani?", voice_id="female-1", language_code="sl", role="female-1"
                        ),
                    ],
                )
            ],
            key_phrases=[],
            generation_metadata={
                "token_glosses": {
                    "kje": "where",
                    "je": "is",
                    "banka": "bank",
                    "v": "in",
                    "ljubljana": "Ljubljana",
                },
                "sentence_translations": {
                    "Kje je banka v Ljubljani?": "Where is the bank in Ljubljana?",
                },
            },
        )

        db = SRSDatabase(":memory:")

        store = ContentStore(":memory:")
        store.save_lesson("lesson-ct2", "curriculum-1", 1, lesson)
        app.state.srs_db = db
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-ct2/grade", json={})
        assert response.status_code == 200

        # Function-word cloze card should still exist
        coll = db.get_collocation_by_lemma("kje")
        assert coll is not None

    async def test_save_threads_language_voice_into_cloze_synth(self, monkeypatch):
        """Backlog #28: cloze audio is synthesized in the lesson language's voice,
        not the hardcoded Slovene default (guards the srs.py call-site wiring)."""
        import app.api.srs as srs_mod

        captured: list[str | None] = []

        async def _capture(db, collocation_id, sentence, word, *, voice=None):
            captured.append(voice)

        monkeypatch.setattr(srs_mod, "synthesize_cloze_audios", _capture)

        from app.models.lesson import Lesson, Phrase, Section, SectionType
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        lesson = Lesson(
            title="Day 1",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[Phrase(text="Kje je banka?", voice_id="female-1", language_code="sl", role="female-1")],
                )
            ],
            key_phrases=[],
        )
        db = SRSDatabase(":memory:")
        store = ContentStore(":memory:")
        store.save_lesson("lesson-ctv", "curriculum-1", 1, lesson)
        app.state.srs_db = db
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-ctv/grade", json={})
        assert response.status_code == 200
        # Every synth call for a Slovene lesson uses the Slovene voice.
        assert captured and all(v == "sl-SI-PetraNeural" for v in captured)

    async def test_save_tolerates_synthesizer_error_existing_cloze(self, monkeypatch):
        """Existing cloze card audio backfill failure doesn't crash the endpoint."""
        import app.api.srs as srs_mod

        calls = [0]

        async def _succeed_once_then_fail(db, collocation_id, sentence, word, *, voice=None):
            calls[0] += 1
            if calls[0] > 1:
                raise RuntimeError("TTS failed on second call")
            return None

        monkeypatch.setattr(srs_mod, "synthesize_cloze_audios", _succeed_once_then_fail)

        from app.models.lesson import Lesson, Phrase, Section, SectionType
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        lesson = Lesson(
            title="Day 1",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[
                        Phrase(text="Kje je banka?", voice_id="female-1", language_code="sl", role="female-1"),
                    ],
                )
            ],
            key_phrases=[],
        )

        db = SRSDatabase(":memory:")
        store = ContentStore(":memory:")
        store.save_lesson("lesson-ct3", "curriculum-1", 1, lesson)
        app.state.srs_db = db
        app.state.content_store = store

        # First save creates cloze cards and succeeds at TTS
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-ct3/grade", json={})
        assert response.status_code == 200
        assert calls[0] >= 1  # at least one TTS call succeeded

        # Second save should hit the existing cloze backfill path with failure
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/srs/content/lesson-ct3/grade", json={})
        assert response.status_code == 200

        # Cloze card should still exist
        coll = db.get_collocation_by_lemma("kje")
        assert coll is not None

    async def test_save_does_not_resynthesize_a_cloze_that_already_has_audio(self, monkeypatch):
        """A second save of the same lesson must not re-render sentence audio.

        The false arm of ``if sent and not db.get_sentence_audio_filename(...)``.
        It used to be reached by accident: ``app.audio.cloze_tts._MEDIA_DIR`` was
        the only one of the four media constants conftest did not pin, so the
        first save found a real mp3 already sitting in the developer's
        gitignored ``backend/media``, wrote a media row off it, and the second
        save skipped. Pinning that constant removed the accident along with the
        coverage; this asserts the behaviour on purpose instead.
        """
        import app.api.srs as srs_mod
        from app.models.lesson import Lesson, Phrase, Section, SectionType
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        lesson = Lesson(
            title="Day 1",
            language_code="sl",
            sections=[
                Section(
                    section_type=SectionType.NATURAL_SPEED,
                    phrases=[Phrase(text="Kje je banka?", voice_id="female-1", language_code="sl", role="female-1")],
                )
            ],
            key_phrases=[],
        )
        db = SRSDatabase(":memory:")
        store = ContentStore(":memory:")
        store.save_lesson("lesson-ct4", "curriculum-1", 1, lesson)
        app.state.srs_db = db
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.post("/api/srs/content/lesson-ct4/grade", json={})).status_code == 200

        # Stand in for a render that landed: give every cloze row its sentence clip.
        for lemma in ("kje", "je"):
            coll = db.get_collocation_by_lemma(lemma)
            coll_id = db.get_collocation_id_by_guid(coll.guid)
            db.add_media(
                coll_id, "audio_tts_sentence", "tts_sentence_x.mp3", "/tmp/x.mp3", "tts_sentence_x.mp3", "0" * 64, 1
            )

        calls: list[int] = []

        async def _count(db_, collocation_id, sentence, word, *, voice=None):
            calls.append(collocation_id)

        monkeypatch.setattr(srs_mod, "synthesize_cloze_audios", _count)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.post("/api/srs/content/lesson-ct4/grade", json={})).status_code == 200

        assert calls == []


class TestAudioErrorMapping:
    """TTS RuntimeError → 503 with adapter message."""

    async def test_renderer_runtime_error_returns_503(self, tmp_path):
        from app.storage.store import ContentStore

        async def failing_render(lesson, full_path, section_paths=None, *, on_progress=None):
            raise RuntimeError("Azure TTS synthesis failed after 3 attempts")

        mock_renderer = AsyncMock()
        mock_renderer.render = AsyncMock(side_effect=failing_render)

        mock_lesson = _make_mock_lesson_with_sections()
        store = ContentStore(":memory:")
        lesson_id = "test-fail-lesson"
        store.save_lesson(lesson_id, "some-curriculum-id", 1, mock_lesson)

        app.state.renderer = mock_renderer
        app.state.audio_dir = tmp_path
        app.state.content_store = store

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/audio/render", json={"lesson_id": lesson_id})

        assert response.status_code == 503
        assert "Azure TTS synthesis failed" in response.json()["detail"]


class TestAudioUrlsWithoutALanguageHeader:
    """An ``<audio src>`` or a download link cannot send ``X-TT-Language``, so
    the request resolves to the DEFAULT language's store. The first Tagalog
    lesson on the live instance (2026-09-23) rendered fine, and its section
    tracks then 404'd from the player because the default store was another
    language's. Audio ids are UUIDs, unique across languages, so a miss in the
    request's store is looked up in the others.

    Here the default is ``sl`` and the audio lives in ``no`` — the same shape.
    """

    @pytest.fixture
    def two_language_app(self, monkeypatch):
        from app.config import settings as _settings
        from app.languages import get_language
        from app.srs.database import SRSDatabase
        from app.storage.store import ContentStore

        monkeypatch.setattr(_settings, "target_language", "sl")
        dbs = {"sl": SRSDatabase(":memory:"), "no": SRSDatabase(":memory:")}
        stores = {"sl": ContentStore(":memory:"), "no": ContentStore(":memory:")}
        app.state.srs_dbs = dbs
        app.state.content_stores = stores
        app.state.languages = {"sl": get_language("sl"), "no": get_language("no")}
        app.state.srs_db = dbs["sl"]
        app.state.content_store = stores["sl"]
        app.state.language = get_language("sl")
        try:
            yield stores
        finally:
            for db in dbs.values():
                db.close()
            for attr in ("srs_dbs", "content_stores", "languages", "srs_db", "content_store", "language"):
                if hasattr(app.state, attr):
                    delattr(app.state, attr)

    def _norwegian_lesson_with_audio(self, stores, tmp_path) -> None:
        no = stores["no"]
        no.save_curriculum("c-no", Curriculum(id="c-no", topic="en tur i fjellet", language_code="no", cefr_level="A2"))
        no.save_lesson("lesson-no", "c-no", 3, _make_mock_lesson_with_sections())
        (tmp_path / "full.opus").write_bytes(b"OggS-full")
        (tmp_path / "sec.opus").write_bytes(b"OggS-sec")
        no.save_audio_file("full-no", "lesson-no", str(tmp_path / "full.opus"))
        no.save_audio_file(
            "sec-no", "lesson-no", str(tmp_path / "sec.opus"), section_index=0, section_type="key_phrases"
        )

    async def test_a_track_in_another_languages_store_is_served(self, two_language_app, tmp_path):
        self._norwegian_lesson_with_audio(two_language_app, tmp_path)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/sec-no")
        assert response.status_code == 200
        assert response.content == b"OggS-sec"
        # The filename's topic and day come from the store that HAS the row.
        cd = response.headers["content-disposition"]
        assert "en_tur_i_fjellet" in cd.lower()
        assert "Day03" in cd

    async def test_the_zip_for_a_lesson_in_another_languages_store_is_served(self, two_language_app, tmp_path):
        self._norwegian_lesson_with_audio(two_language_app, tmp_path)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/audio/lesson/lesson-no/zip")
        assert response.status_code == 200
        assert "en_tur_i_fjellet_Day03" in response.headers["content-disposition"]

    async def test_an_id_in_no_store_still_404s(self, two_language_app, tmp_path):
        self._norwegian_lesson_with_audio(two_language_app, tmp_path)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/api/audio/never-rendered")).status_code == 404
            assert (await client.get("/api/audio/lesson/never-rendered/zip")).status_code == 404
