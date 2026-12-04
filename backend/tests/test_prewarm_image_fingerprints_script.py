"""The deploy's pre-warm: fingerprint a language DB's held LanGeek drawings before any live path needs them."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from app.cards.media import vocab_media
from app.common.guid import compute_guid
from app.models.syntactic_unit import SyntacticUnit
from app.srs.database import SRSDatabase

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.prewarm_image_fingerprints import main  # noqa: E402

pytestmark = pytest.mark.ffmpeg


def test_it_fills_the_named_db_from_the_named_media_dir(tmp_path, capsys):
    media = tmp_path / "media"
    media.mkdir()
    jpeg = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x120", "-frames:v", "1", "-f", "mjpeg", "-"],
        capture_output=True,
        check=True,
    ).stdout
    (media / "lgk_now_72abed19.jpg").write_bytes(jpeg)
    url = f"sqlite:///{tmp_path / 'ceb.db'}"
    db = SRSDatabase(url)
    db.add_collocation(SyntacticUnit("karon", "now", 1, 1, "corpus"), "ceb")
    coll = db.get_collocation_id_by_guid(compute_guid("karon", "ceb", ""))
    db.add_media(coll, "image", "lgk_now_72abed19.jpg", "media/lgk_now_72abed19.jpg", "lgk_now_72abed19.jpg", "x", 1)

    assert main(["--language", "ceb", "--db", url, "--media-dir", str(media)]) == 0
    assert "ceb: filled 1, missing 0, unreadable 0" in capsys.readouterr().out
    assert db.langeek_image_fingerprints(exclude_collocation_id=-1)[0][3] is not None

    assert main(["--language", "ceb", "--db", url, "--media-dir", str(media)]) == 0
    assert "ceb: filled 0, missing 0, unreadable 0" in capsys.readouterr().out
    assert vocab_media.fill_langeek_fingerprints(db, media_dir=media) == vocab_media.FillReport(0, 0, 0)


def test_a_wrong_media_dir_fails_loudly_and_writes_nothing(tmp_path, capsys):
    """The review's probe (12-04): a mis-pointed run printed success and blanked all 468 rows."""
    url = f"sqlite:///{tmp_path / 'ceb.db'}"
    db = SRSDatabase(url)
    db.add_collocation(SyntacticUnit("karon", "now", 1, 1, "corpus"), "ceb")
    coll = db.get_collocation_id_by_guid(compute_guid("karon", "ceb", ""))
    db.add_media(coll, "image", "lgk_now_72abed19.jpg", "media/lgk_now_72abed19.jpg", "lgk_now_72abed19.jpg", "x", 1)

    assert main(["--language", "ceb", "--db", url, "--media-dir", str(tmp_path / "no-such-dir")]) == 1
    out = capsys.readouterr()
    assert "ceb: filled 0, missing 1, unreadable 0" in out.out
    assert "1 held drawing has no file" in out.err
    assert db.langeek_image_fingerprints(exclude_collocation_id=-1)[0][3] is None
