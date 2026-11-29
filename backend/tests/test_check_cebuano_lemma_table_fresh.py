"""The Cebuano lemma table's freshness check, which deploy.sh runs (tunatale-ysn9)."""

from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from scripts.check_cebuano_lemma_table_fresh import check, main

COMMITTED = "#source_version=kaikki-x\nabot\tVERB\tabot\t1\nbalay\tNOUN\tbalay\t1\n"


def _write(path: Path, text: str) -> Path:
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.write(text)
    return path


@pytest.fixture
def files(tmp_path):
    source = tmp_path / "kaikki.jsonl"
    source.write_text("", encoding="utf-8")
    return _write(tmp_path / "table.tsv.gz", COMMITTED), source


def _build(text: str):
    return lambda _source, output: _write(output, text)


def test_a_missing_source_is_skipped_loudly(files, tmp_path, capsys):
    missing = tmp_path / "absent.jsonl"
    assert main(["--table", str(files[0]), "--source", str(missing)]) == 0
    out = capsys.readouterr().out
    assert "SKIPPED" in out
    assert str(missing) in out


def test_a_table_equal_to_its_rebuild_is_ok(files, capsys):
    assert check(*files, build=_build(COMMITTED)) == 0
    assert "OK, 3 lines" in capsys.readouterr().out


def test_a_lost_row_is_stale_and_named(files, capsys):
    assert check(*files, build=_build(COMMITTED.replace("abot\tVERB\tabot\t1\n", ""))) == 1
    out = capsys.readouterr().out
    assert "only in the committed file: 1; only in the rebuild: 0" in out
    assert "- abot\tVERB\tabot\t1" in out
    assert "build_cebuano_lemma_table.py" in out


def test_a_new_source_version_alone_is_stale(files):
    assert check(*files, build=_build(COMMITTED.replace("kaikki-x", "kaikki-y"))) == 1


def test_a_different_order_is_stale(files, capsys):
    head, a, b = COMMITTED.splitlines()
    assert check(*files, build=_build(f"{head}\n{b}\n{a}\n")) == 1
    assert "different order" in capsys.readouterr().out


def test_deploy_runs_the_check_and_refuses_a_stale_table():
    deploy = (Path(__file__).resolve().parents[2] / "deploy.sh").read_text(encoding="utf-8")
    command = deploy.index("scripts/check_cebuano_lemma_table_fresh.py")
    assert '|| die "the Cebuano lemma table is stale' in deploy[command : command + 200]
