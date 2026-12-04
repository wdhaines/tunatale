"""``scripts/dump_sentence_template.py --check`` (tunatale-h0q3.81 oracle 4): TT's copy of the template is fresh."""

from __future__ import annotations

import json
import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(_SCRIPTS))

import dump_sentence_template as dst  # noqa: E402


def _write(tmp_path: Path, *, template: dict | None = None, sha: str | None = None) -> tuple[Path, Path]:
    t, f = tmp_path / "notetype.json", tmp_path / "fixture.json"
    t.write_text(dst.render(template or dst.template()), encoding="utf-8")
    f.write_text(json.dumps({"sha256": sha or dst.template()["sha256"], "cases": []}), encoding="utf-8")
    return t, f


def test_the_committed_copies_are_fresh():
    """The real files: what ./test.sh and CI run."""
    assert dst.check() == []


def test_fresh_copies_pass(tmp_path):
    assert dst.check(*_write(tmp_path)) == []


def test_a_css_edit_not_dumped_is_stale(tmp_path, monkeypatch):
    """The sabotage: one CSS line changed in sentence_notetype.py without regenerating."""
    import app.cards.sentence_notetype as nt

    t, f = _write(tmp_path)
    monkeypatch.setattr(nt, "CSS", nt.CSS.replace("font-size: 18px", "font-size: 19px", 1))
    problems = dst.check(t, f)
    assert len(problems) == 2
    assert "notetype.json is not sentence_notetype.py's template" in problems[0]
    assert "rendered from another template" in problems[1]


def test_a_fixture_rendered_from_another_template_is_stale(tmp_path):
    problems = dst.check(*_write(tmp_path, sha="0" * 64))
    assert problems == [f"fixture.json was rendered from another template. {dst.FIX_FIXTURE}"]


def test_missing_files_are_stale(tmp_path):
    problems = dst.check(tmp_path / "none.json", tmp_path / "nofix.json")
    assert [p.split(" ", 1)[0] for p in problems] == ["none.json", "nofix.json"]


def test_main_writes_and_checks(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(dst, "FRONTEND_DIR", tmp_path)
    monkeypatch.setattr(dst, "TEMPLATE_PATH", tmp_path / "notetype.json")
    monkeypatch.setattr(dst, "FIXTURE_PATH", tmp_path / "fixture.json")
    assert dst.main([]) == 0
    assert json.loads((tmp_path / "notetype.json").read_text())["qfmt"] == dst.template()["qfmt"]
    assert dst.main(["--check"]) == 1  # no fixture
    (tmp_path / "fixture.json").write_text(json.dumps({"sha256": dst.template()["sha256"]}))
    assert dst.main(["--check"]) == 0
    assert "fresh" in capsys.readouterr().out
