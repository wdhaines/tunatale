"""data-transfer.sh backs up dev's directories itself before a pull (12-11).

macOS's /usr/bin/rsync is openrsync, and its --backup-dir fails as soon as a pull
overwrites an existing file ("mkdir: File exists", "fchownat: Operation not
permitted", mode-0 backups). The 2026-12-11 switch to the laptop stopped in its
audio copy that way, with the prod api already stopped. So the pull to dev clones
each directory into the backup first and its rsync carries no --backup-dir; the
push to the box keeps --backup-dir, whose receiver is the box's GNU rsync.
"""

import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "data-transfer.sh"


def _function() -> str:
    found = subprocess.run(
        ["sed", "-n", "/^backup_local_dir()/,/^}/p", str(SCRIPT)], capture_output=True, text=True, check=True
    ).stdout
    assert "backup_local_dir()" in found, "data-transfer.sh no longer defines backup_local_dir()"
    return found


def _run(body: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["/bin/bash", "-c", f"set -euo pipefail\n{_function()}\n{body}"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
    )


def test_a_directory_is_copied_whole_into_the_backup(tmp_path):
    dest, bk = tmp_path / "audio", tmp_path / "bk"
    (dest / "sub").mkdir(parents=True)
    (dest / "a.opus").write_bytes(b"old")
    (dest / "sub" / "b.opus").write_bytes(b"older")
    bk.mkdir()
    out = _run(f'backup_local_dir "{dest}" "{bk}/audio"')
    assert out.returncode == 0, out.stderr
    assert (bk / "audio" / "a.opus").read_bytes() == b"old"
    assert (bk / "audio" / "sub" / "b.opus").read_bytes() == b"older"
    assert (bk / "audio" / "a.opus").stat().st_mode & 0o777 == (dest / "a.opus").stat().st_mode & 0o777


def test_a_missing_directory_backs_up_nothing(tmp_path):
    out = _run(f'backup_local_dir "{tmp_path / "none"}" "{tmp_path / "bk" / "none"}"')
    assert out.returncode == 0, out.stderr
    assert not (tmp_path / "bk").exists()


def test_the_pull_to_dev_carries_no_backup_dir_and_the_push_keeps_one():
    lines = [ln for ln in SCRIPT.read_text().splitlines() if "--delete" in ln and "RSYNC_REMOTE" in ln]
    pull = [ln for ln in lines if ln.rstrip().endswith('"$(field "$e" 2)/"')]
    push = [ln for ln in lines if ln.rstrip().endswith('"${USER_AT}${HOST}:$VOL/$(field "$e" 3)/"')]
    assert pull and push, lines
    assert all("--backup-dir" not in ln for ln in pull), pull
    assert all("--backup-dir" in ln for ln in push), push


def _shims(tmp_path: Path, system: str) -> Path:
    """A uname that answers `system`, and a cp that, given -c, makes $2 and then fails (12-11 review F1)."""
    shims = tmp_path / "shims"
    shims.mkdir()
    (shims / "uname").write_text(f"#!/bin/bash\necho {system}\n")
    (shims / "cp").write_text(
        "#!/bin/bash\n"
        'if [[ "$1" == *c* ]]; then mkdir -p "${@: -1}"; echo "cp: clone failed" >&2; exit 1; fi\n'
        'exec /bin/cp "$@"\n'
    )
    for f in shims.iterdir():
        f.chmod(0o755)
    return shims


def _tree(tmp_path: Path) -> tuple[Path, Path]:
    dest, bk = tmp_path / "audio", tmp_path / "bk"
    (dest / "sub").mkdir(parents=True)
    (dest / "a.opus").write_bytes(b"old")
    (dest / "sub" / "b.opus").write_bytes(b"older")
    return dest, bk


def _run_with(shims: Path, body: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["/bin/bash", "-c", f"set -euo pipefail\n{_function()}\n{body}"],
        capture_output=True,
        text=True,
        env={"PATH": f"{shims}:/usr/bin:/bin"},
    )


def test_a_clone_that_fails_partway_on_macos_fails_loudly_and_never_nests_a_second_copy(tmp_path):
    dest, bk = _tree(tmp_path)
    out = _run_with(_shims(tmp_path, "Darwin"), f'backup_local_dir "{dest}" "{bk}/audio"')
    assert out.returncode != 0
    assert "clone failed" in out.stderr
    assert not (bk / "audio" / "audio").exists()


def test_off_macos_the_copy_is_plain_and_single(tmp_path):
    dest, bk = _tree(tmp_path)
    out = _run_with(_shims(tmp_path, "Linux"), f'backup_local_dir "{dest}" "{bk}/audio"')
    assert out.returncode == 0, out.stderr
    assert (bk / "audio" / "sub" / "b.opus").read_bytes() == b"older"
    assert not (bk / "audio" / "audio").exists()
