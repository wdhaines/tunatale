"""Record which tests read the Anki rollover, then re-run them just before 04:00 — one
plugin, two flags, so CI samples the band that no job sits in (tunatale-1l26.15).

Why: a test that grades on the real clock with a sub-day learning step assumes the
next rollover is far away. From ``04:00 - step`` to 04:00 local the step is day-level
in Anki (``maybe_as_days``, Layer 107) and TT agrees, so an "intraday" assertion fails
only in that band. The full suite runs at a fixed offset, ``backend-hostile-hour``'s
full run sits at 04:xx (after the band), and a run at UTC lands in the band by chance
about 1 run in 32. PR #570 made 22 old tests band-sensitive by changing product
semantics, which is why the defence must sample behaviour, not test source.

How:

- ``--record-rollover-readers=PATH``, during a full run, notes every test that calls
  :func:`app.srs.anki_mirror.rollover.local_next_rollover` — the one function
  ``secs_until_rollover``, the relearn-step check and ``queue_stats.next_day_at`` all
  go through — by watching its code object with ``sys.monitoring`` PY_START. Nothing is
  patched, so behaviour is unchanged. Under xdist each worker hands its set to the
  controller through ``workeroutput`` and the controller writes one sorted file. The
  run exits nonzero when it recorded no readers, or when a watched function was never
  hit (a rename would otherwise read as "no readers").
- ``--rollover-band`` sets ``TZ`` to a POSIX zone, at second resolution, whose local
  clock reads ``04:00 - 30 s`` before each test's setup, and restores the previous zone
  after teardown (absent stays absent). It asserts the probe landed within 2 s of the
  target, so a broken zone is a loud failure rather than a green test elsewhere. A
  test's own ``local_noon`` pin still wins, because fixtures are set up after this hook.
- The flags are mutually exclusive: record during the full run, then band-run the file
  it wrote (``--rollover-band @rollover-readers.txt``). Only one function is watched
  today; the mapping in :func:`_watched` takes a second entry without other changes.

What it does not catch (state it so green reads correctly): sensitivity that skips
``local_next_rollover``, steps under 30 s, tests the recording run does not run
(``ffmpeg``-marked, oracle, peer-sync), and a window that ends before 03:59:30. The
measured oracle and the CI wiring are in ``.github/workflows/ci.yml`` above the band
step. ``tests/test_rollover_band.py`` pins all of this with ``pytester``.
"""

from __future__ import annotations

import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

#: ``sys.monitoring`` tool id. Coverage owns ``COVERAGE_ID`` (1); 4 is idle here, and the
#: id is freed at session end so a pytester run can register again in the same process.
TOOL_ID = 4
#: How long before the 04:00 rollover each band-placed test starts.
LEAD_SECONDS = 30
#: Slack allowed between the target and the measured seconds-to-rollover.
BAND_TOLERANCE = 2


def _watched() -> dict[object, str]:
    """The code objects whose PY_START marks a test as a rollover reader.

    One entry today. Adding
    :func:`app.srs.anki_mirror.rollover.anki_day_bounds_utc_dt` back is one more line
    (it costs 4x the readers and found nothing the current set did not — design § 5).
    """
    from app.srs.anki_mirror import rollover

    return {rollover.local_next_rollover.__code__: "local_next_rollover"}


class RolloverBand:
    def __init__(self, record_path: str | None, band: bool) -> None:
        if record_path and band:
            raise pytest.UsageError(
                "--record-rollover-readers and --rollover-band are mutually exclusive: "
                "record during the full run, then band-run the file it wrote."
            )
        self.record_path = record_path
        self.band = band
        self.current: str | None = None
        self.watched: dict[object, str] = {}
        self.readers: set[str] = set()
        self.hit: dict[str, bool] = {}
        self.from_workers: set[str] = set()
        self.hit_from_workers: dict[str, bool] = {}
        self.monitoring = False

    # ── recorder ─────────────────────────────────────────────────────────────────

    def pytest_configure(self, config: pytest.Config) -> None:
        if not self.record_path:
            return
        self.watched = _watched()
        self.hit = dict.fromkeys(self.watched.values(), False)
        monitoring = sys.monitoring
        monitoring.use_tool_id(TOOL_ID, "rollover-readers")
        monitoring.register_callback(TOOL_ID, monitoring.events.PY_START, self._on_start)
        for code in self.watched:
            monitoring.set_local_events(TOOL_ID, code, monitoring.events.PY_START)
        self.monitoring = True

    def _on_start(self, code, instruction_offset) -> None:
        if self.current is not None:
            self.readers.add(self.current)
            self.hit[self.watched[code]] = True

    def _free_monitoring(self) -> None:
        if self.monitoring:
            sys.monitoring.free_tool_id(TOOL_ID)
            self.monitoring = False

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item, nextitem):
        self.current = item.nodeid
        previous = self._enter_band()
        try:
            yield
        finally:
            self.current = None
            self._leave_band(previous)

    def _enter_band(self) -> tuple[bool, str | None]:
        """Place this test 30 s before the rollover; return what to restore."""
        if not self.band:
            return False, None
        from app.srs.fsrs import secs_until_rollover
        from tests._helpers.localtz import timezone_seconds_before_rollover

        previous = os.environ.get("TZ")
        os.environ["TZ"] = timezone_seconds_before_rollover(LEAD_SECONDS)
        time.tzset()
        until = secs_until_rollover(datetime.now(UTC))
        assert LEAD_SECONDS - BAND_TOLERANCE <= until <= LEAD_SECONDS, (
            f"band probe broken: {until}s to rollover, wanted {LEAD_SECONDS - BAND_TOLERANCE}-{LEAD_SECONDS}"
        )
        return True, previous

    def _leave_band(self, banded: tuple[bool, str | None]) -> None:
        entered, previous = banded
        if not entered:
            return
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        time.tzset()

    # ── controller side: one file, one node id per line ──────────────────────────

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        # tryfirst: before xdist's own hook ships a worker's workeroutput to the controller.
        self._free_monitoring()
        if not self.record_path:
            return
        workeroutput = getattr(session.config, "workeroutput", None)
        if workeroutput is not None:  # an xdist worker: the controller writes the file
            workeroutput["rollover_readers"] = sorted(self.readers)
            workeroutput["rollover_hit"] = dict(self.hit)
            return
        readers = self.readers | self.from_workers
        hit = dict(self.hit)
        for name, was_hit in self.hit_from_workers.items():
            hit[name] = hit.get(name, False) or was_hit
        Path(self.record_path).write_text("".join(f"{reader}\n" for reader in sorted(readers)))
        unhit = [name for name, was_hit in hit.items() if not was_hit]
        print(f"\nrollover readers: {len(readers)} tests -> {self.record_path}; unhit: {unhit}")
        if (not readers or unhit) and session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def pytest_testnodedown(self, node, error) -> None:
        output = getattr(node, "workeroutput", {})
        self.from_workers.update(output.get("rollover_readers", ()))
        for name, was_hit in output.get("rollover_hit", {}).items():
            self.hit_from_workers[name] = self.hit_from_workers.get(name, False) or was_hit
