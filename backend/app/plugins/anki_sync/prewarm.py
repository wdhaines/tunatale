"""Fetch the sync driver's anki into uv's cache before the app starts (`init` in docker-compose.yml).

Run as ``python -m app.plugins.anki_sync.prewarm``. The command is the driver's own, so the
version it caches is always the one the first sync will ask for (tunatale-xnv9.9).
"""

from __future__ import annotations

import subprocess
import sys

from app.plugins.anki_sync.sync_orchestrator import _driver_cmd


def prewarm_cmd() -> list[str]:
    """The driver's command with its script swapped for a bare import."""
    return [*_driver_cmd()[:-1], "-c", "import anki"]


def main() -> None:
    """Warm the cache. A command that cannot be built raises; a failed download is only reported,
    because the driver fetches anki itself at the first sync and the app must start without PyPI."""
    cmd = prewarm_cmd()
    code = subprocess.run(cmd, check=False).returncode
    if code:
        print(f"anki pre-warm FAILED (exit {code}), the first sync will download it: {cmd}", file=sys.stderr)
    else:
        print(f"pre-warmed: {cmd}")


if __name__ == "__main__":  # pragma: no cover
    main()
