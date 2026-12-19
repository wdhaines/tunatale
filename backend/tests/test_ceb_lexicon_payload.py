"""The compact Wolff lexicon built ahead of time, into the image (tunatale-ote1, PR C).

On the box the child that builds the lexicon at startup pushed the API into swap: the dictionary
took 228 s to load, and a later lesson froze the server for 25 s while its pages were read back.
So ``python -m app.build_data`` writes the child's output to a file, stamped with a key over
everything the build depends on, and the app reads that file when the key is its own.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

import pytest

from app import build_data
from app.languages import BuiltPayload, get_built_data
from app.plugins.languages.ceb import lexicon_compact, wolff_cards
from app.plugins.languages.ceb.lexicon_compact import folder_key, keyed_files, read_payload, write_payload
from app.plugins.languages.ceb.wolff_cards import WolffLexicon, build_payload, committed_lexicon, payload_is_current
from tests._helpers.ceb_lexicon_corpus import corpus, outputs

CEB = Path(wolff_cards.__file__).parent

_BUILDS = pytest.mark.slow(reason="builds the whole Wolff lexicon, the thing the payload holds")


@pytest.fixture
def no_child(monkeypatch):
    def started(*args, **kwargs):
        raise AssertionError("a child was started")

    monkeypatch.setattr(subprocess, "Popen", started)


@pytest.fixture
def folder(tmp_path) -> Path:
    root = tmp_path / "plugin"
    (root / "data").mkdir(parents=True)
    (root / "code.py").write_text("A = 1")
    (root / "data" / "table.tsv").write_text("a\tb")
    return root


# ── the key ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "change",
    [
        lambda r: (r / "code.py").write_text("A = 2"),
        lambda r: (r / "data" / "table.tsv").write_text("a\tc"),
        lambda r: (r / "data" / "new.json").write_text(""),
        lambda r: (r / "code.py").rename(r / "other.py"),
        lambda r: (r / "data" / "table.tsv").unlink(),
    ],
    ids=["code", "data", "new file", "rename", "removed"],
)
def test_the_key_changes_with_any_file_of_the_folder(folder, change):
    before = folder_key(folder)
    change(folder)
    assert folder_key(folder) != before


def test_the_key_ignores_what_is_built_into_the_folder(folder):
    """Any of these in the key, and the running app never matches what the image build stamped."""
    before = folder_key(folder)
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "code.cpython-314.pyc").write_bytes(b"x")
    (folder / "data" / "lemmas.sqlite3").write_bytes(b"x")
    (folder / "data" / "lemmas.sqlite3.12.tmp-journal").write_bytes(b"x")
    (folder / "data" / "lexicon.pickle").write_bytes(b"x")
    (folder / "data" / "lexicon.pickle.build.tmp").write_bytes(b"x")
    (folder / ".DS_Store").write_bytes(b"x")
    assert folder_key(folder) == before


def test_the_key_changes_with_the_python_version(folder, monkeypatch):
    before = folder_key(folder)
    monkeypatch.setattr(lexicon_compact.sys, "version", "3.99.0")
    assert folder_key(folder) != before


def test_the_key_covers_exactly_the_plugin_files_git_ships():
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "."],
        cwd=CEB,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    shipped = {name for name in listed if (CEB / name).exists()}
    assert "wolff_cards.py" in shipped and "data/wolff_lexicon.json.gz" in shipped
    assert {p.relative_to(CEB).as_posix() for p in keyed_files(CEB)} == shipped


_OUTSIDE_PROBE = """
import sys
from app.plugins.languages.ceb import wolff_cards
ran, opened = set(), set()
mon = sys.monitoring
def start(code, _):
    ran.add(code.co_filename)
    return mon.DISABLE
mon.use_tool_id(3, "probe")
mon.register_callback(3, mon.events.PY_START, start)
mon.set_events(3, mon.events.PY_START)
sys.addaudithook(lambda event, args: opened.add(str(args[0])) if event == "open" else None)
wolff_cards.build_lexicon().to_compact()
print("\\n".join(sorted(p for p in ran | opened if "/app/" in p)))
"""


@_BUILDS
def test_the_build_uses_no_code_or_data_outside_the_plugin_folder():
    """What makes the folder's hash a sound key. If this fails, the new dependency goes in the key."""
    out = subprocess.run([sys.executable, "-c", _OUTSIDE_PROBE], capture_output=True, text=True, check=True)
    used = out.stdout.splitlines()
    assert str(CEB / "wolff_cards.py") in used and str(CEB / "data" / "wolff_lexicon.json.gz") in used
    assert [p for p in used if not p.startswith(f"{CEB}/")] == []


# ── the file ─────────────────────────────────────────────────────────────────


def test_a_payload_is_read_only_under_its_own_key(tmp_path):
    path = tmp_path / "x.pickle"
    write_payload(path, "k1", {"a": (1, 2)})
    assert read_payload(path, "k1") == {"a": (1, 2)}
    assert read_payload(path, "k2") is None
    assert read_payload(tmp_path / "absent.pickle", "k1") is None


def test_a_payload_under_another_key_is_never_unpickled(tmp_path):
    path = tmp_path / "x.pickle"
    path.write_bytes(b"k1\nnot a pickle")
    assert read_payload(path, "k2") is None


# ── the app's lexicon: from the file, or loudly from a child ─────────────────


@_BUILDS
def test_the_lexicon_comes_from_a_current_payload_without_a_child(tmp_path, no_child, caplog):
    path = tmp_path / "lex.pickle"
    build_payload(path)
    assert payload_is_current(path)
    with caplog.at_level(logging.WARNING):
        lex = committed_lexicon(path)
    assert caplog.records == []
    plain = wolff_cards.build_lexicon()
    rows = corpus(plain, every=400, roots=2, ui_every=40)
    assert [outputs(lex, r) for r in rows] == [outputs(plain, r) for r in rows]


@pytest.mark.parametrize("stale", [False, True], ids=["absent", "stale"])
def test_without_a_current_payload_a_child_builds_it_and_a_warning_says_so(tmp_path, monkeypatch, caplog, stale):
    path = tmp_path / "lex.pickle"
    if stale:
        write_payload(path, "another build's key", {})
    built = object.__new__(WolffLexicon)
    monkeypatch.setattr(wolff_cards, "lexicon_from_child", lambda: built)
    assert not payload_is_current(path)
    with caplog.at_level(logging.WARNING):
        assert committed_lexicon(path) is built
    [record] = caplog.records
    assert str(path) in record.getMessage() and "app.build_data" in record.getMessage()


# ── built and checked with the other built data ──────────────────────────────


def test_cebuano_registers_the_payload_with_build_data():
    assert BuiltPayload(wolff_cards.PAYLOAD_PATH, payload_is_current, build_payload) in get_built_data("ceb")


def test_the_dockerfile_builds_the_data_and_then_checks_it():
    """The check runs in a second process, after every build: a key that does not repeat fails the
    image build, not the box's next restart."""
    text = (Path(__file__).parents[2] / "Dockerfile").read_text()
    build, check = "python -m app.build_data \\\n", "python -m app.build_data --check"
    assert text.index("COPY backend/app ./app") < text.index(build) < text.index(check)


class TestBuildDataWithAPayload:
    @pytest.fixture
    def art(self, tmp_path) -> BuiltPayload:
        return BuiltPayload(
            path=tmp_path / "p.pickle",
            is_current=lambda p: p.exists() and p.read_text() == "new",
            build=lambda p: p.write_text("new") and None,
        )

    def test_it_is_built_when_missing_or_stale_and_left_alone_when_current(self, art):
        assert build_data.ensure(art) == art.path
        assert art.path.read_text() == "new"
        art.path.write_text("old")
        build_data.ensure(art)
        assert art.path.read_text() == "new"
        before = art.path.stat().st_mtime_ns
        build_data.ensure(art)
        assert art.path.stat().st_mtime_ns == before

    def test_a_failed_build_leaves_nothing_behind(self, tmp_path):
        def fail(path: Path) -> None:
            path.write_text("half")
            raise RuntimeError("no")

        art = BuiltPayload(path=tmp_path / "p.pickle", is_current=lambda p: False, build=fail)
        with pytest.raises(RuntimeError):
            build_data.ensure(art)
        assert list(tmp_path.glob("p.pickle*")) == []

    def test_check_names_a_missing_one(self, art, capsys):
        assert build_data.main(["--check"], artifacts=[art], lemma_tables=[]) == 1
        assert str(art.path) in capsys.readouterr().err
        build_data.main([], artifacts=[art], lemma_tables=[])
        assert build_data.main(["--check"], artifacts=[art], lemma_tables=[]) == 0
