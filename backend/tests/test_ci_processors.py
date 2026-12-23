"""Which processor tests what (tunatale-9i5k.7).

The box is x64 and the laptop is arm64. CI's two backend jobs run on arm64 (free, and steadier),
so the box's own processor is tested only by the suite deploy.yml runs before it builds an image.
Losing that job, or its place before the build, would ship untested code with every check green.
"""

from pathlib import Path

import yaml

_GITHUB = Path(__file__).resolve().parents[2] / ".github"
_X64 = "ubuntu-latest"
_ARM64 = "ubuntu-26.04-arm"


def _jobs(name: str) -> dict:
    return yaml.safe_load((_GITHUB / "workflows" / name).read_text(encoding="utf-8"))["jobs"]


def _runs(job: dict) -> str:
    return "\n".join(step.get("run", "") for step in job["steps"])


def _image_steps(job: dict) -> list[dict]:
    return [step for step in job["steps"] if step.get("uses", "").startswith("docker/build-push-action")]


def test_only_the_two_backend_jobs_run_on_arm64():
    assert {name: job["runs-on"] for name, job in _jobs("ci.yml").items()} == {
        "backend": _ARM64,
        "backend-hostile-hour": _ARM64,
        "frontend": _X64,
        "e2e": _X64,
        "anki-gates": _X64,
    }


def test_no_image_is_built_before_the_suite_passes_on_x64():
    jobs = _jobs("deploy.yml")
    assert jobs["suite"]["runs-on"] == _X64
    # Every job that can push an image, not only the one called `build`.
    pushing = {name for name, job in jobs.items() if _image_steps(job)}
    assert pushing == {"build"}
    assert jobs["build"]["needs"] == "suite"
    # `if:` or `continue-on-error` is how a red suite could still reach the build.
    for job in jobs.values():
        assert not {"if", "continue-on-error"} & job.keys()
        assert not any({"if", "continue-on-error"} & step.keys() for step in job["steps"])


def test_the_deploy_suite_is_the_whole_suite_audio_included():
    suite = _jobs("deploy.yml")["suite"]
    (pytest_line,) = [line for line in _runs(suite).splitlines() if "pytest" in line]
    assert pytest_line.strip() == "uv run pytest -n auto"
    assert any(step.get("uses") == "./.github/actions/setup-ffmpeg" for step in suite["steps"])
    # The same lean install as CI's, or the suite tests packages the image does not carry.
    assert "uv sync --no-default-groups --group dev" in _runs(suite)
    assert suite["env"]["UV_NO_SYNC"] == "1"


def test_the_commit_built_is_the_commit_tested():
    # A branch can move while the suite runs, so the build must not resolve the ref again.
    jobs = _jobs("deploy.yml")
    (checkout,) = [step for step in jobs["build"]["steps"] if step.get("uses", "").startswith("actions/checkout")]
    assert checkout["with"]["ref"] == "${{ needs.suite.outputs.sha }}"
    assert jobs["suite"]["outputs"]["sha"] == "${{ steps.rev.outputs.sha }}"
    # The tag names the commit too: github.sha is the dispatching branch's head, not the ref's.
    tags = [step["with"]["tags"].strip() for step in _image_steps(jobs["build"])]
    assert len(tags) == 2
    assert all(tag.endswith(":${{ needs.suite.outputs.sha }}") and "\n" not in tag for tag in tags)


def test_compiled_python_files_are_shared_across_processors():
    # Only `backend` (arm64) saves them, and `anki-gates` (x64) restores them. With the processor in
    # the key it would find nothing and stay green, only slower.
    action = yaml.safe_load((_GITHUB / "actions/compiled-python/action.yml").read_text(encoding="utf-8"))
    (restore,) = [step for step in action["runs"]["steps"] if step.get("id") == "restore"]
    assert "runner.arch" not in restore["with"]["key"] + restore["with"]["restore-keys"]
