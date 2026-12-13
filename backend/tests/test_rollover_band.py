"""The rollover-band plugin (tests/_helpers/rollover_band.py) records the tests that read
the Anki rollover and re-runs them with the local clock 30 s before 04:00."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests._helpers.localtz import local_timezone, timezone_seconds_before_rollover

pytest_plugins = ["pytester"]

_BACKEND = Path(__file__).resolve().parents[1]

#: An inner conftest that mirrors the suite's wiring: both options beside each other,
#: the plugin registered only when one is given, and the real ``local_noon`` pin (the
#: inner run has its own tests/ tree, so it cannot inherit the outer fixture).
_CONFTEST = """
import sys

sys.path.insert(0, {backend!r})

import pytest

from tests._helpers.localtz import local_timezone, timezone_with_local_hour
from tests._helpers.rollover_band import RolloverBand


def pytest_addoption(parser):
    parser.addoption("--record-rollover-readers", default=None)
    parser.addoption("--rollover-band", action="store_true", default=False)


def pytest_configure(config):
    record = config.getoption("--record-rollover-readers")
    band = config.getoption("--rollover-band")
    if record or band:
        config.pluginmanager.register(RolloverBand(record, band), "rollover-band")


@pytest.fixture
def local_noon():
    with local_timezone(timezone_with_local_hour(12)):
        yield
"""

_READERS = """
def test_reads_the_rollover():
    from app.srs.anki_mirror.rollover import local_next_rollover

    local_next_rollover()


def test_does_not_read_it():
    pass
"""

_BAND_PROBE = """
from datetime import UTC, datetime

from app.srs.fsrs import secs_until_rollover


def test_reads_the_clock():
    assert 28 <= secs_until_rollover(datetime.now(UTC)) <= 30
"""

_STEP_IS_INTRADAY = """
from datetime import UTC, datetime

from app.srs.fsrs import secs_until_rollover


def test_a_ten_minute_step_is_intraday():
    assert secs_until_rollover(datetime.now(UTC)) > 600
"""

_STEP_IS_INTRADAY_PINNED = """
import pytest
from datetime import UTC, datetime

from app.srs.fsrs import secs_until_rollover


@pytest.mark.usefixtures("local_noon")
def test_a_ten_minute_step_is_intraday():
    assert secs_until_rollover(datetime.now(UTC)) > 600
"""


@pytest.mark.parametrize(
    ("utc_now", "zone"),
    [
        (datetime(2026, 6, 1, 1, 0, 0, tzinfo=UTC), "<+025930>-02:59:30"),
        (datetime(2026, 6, 1, 3, 59, 30, tzinfo=UTC), "<+000000>-00:00:00"),
        (datetime(2026, 6, 1, 12, 59, 0, tzinfo=UTC), "<-085930>+08:59:30"),
        (datetime(2026, 6, 1, 13, 0, 0, tzinfo=UTC), "<-090030>+09:00:30"),
        (datetime(2026, 6, 1, 15, 0, 0, tzinfo=UTC), "<+125930>-12:59:30"),
        (datetime(2026, 6, 1, 23, 59, 59, tzinfo=UTC), "<+035931>-03:59:31"),
    ],
)
def test_timezone_seconds_before_rollover_names_the_band(utc_now: datetime, zone: str):
    assert timezone_seconds_before_rollover(30, utc_now) == zone


def test_timezone_seconds_before_rollover_defaults_to_the_real_clock():
    with local_timezone(timezone_seconds_before_rollover(30)):
        now = datetime.now()
    assert (now.hour, now.minute) == (3, 59)
    assert now.second >= 30


def _conftest(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(_CONFTEST.format(backend=str(_BACKEND)))


def _readers(pytester: pytest.Pytester) -> list[str]:
    return (pytester.path / "readers.txt").read_text().splitlines()


def test_readers_are_recorded_with_and_without_xdist(pytester: pytest.Pytester):
    _conftest(pytester)
    pytester.makepyfile(_READERS)

    plain = pytester.runpytest_subprocess("-p", "no:cacheprovider", "--record-rollover-readers=readers.txt")
    plain.assert_outcomes(passed=2)
    serial = _readers(pytester)

    workers = pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "--record-rollover-readers=readers.txt", "-n", "2"
    )
    workers.assert_outcomes(passed=2)
    assert _readers(pytester) == serial
    # A recorded reader must also mark its watched function hit, or the run exits red.
    assert plain.ret == workers.ret == pytest.ExitCode.OK

    assert len(serial) == 1
    assert serial[0].endswith("::test_reads_the_rollover")


def test_zero_readers_fails_the_run(pytester: pytest.Pytester):
    _conftest(pytester)
    pytester.makepyfile("def test_quiet():\n    pass\n")

    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "--record-rollover-readers=readers.txt")

    assert result.ret == pytest.ExitCode.TESTS_FAILED
    assert _readers(pytester) == []
    assert "unhit" in result.stdout.str()


def test_the_band_puts_the_clock_thirty_seconds_before_the_rollover(pytester: pytest.Pytester):
    _conftest(pytester)
    pytester.makepyfile(_BAND_PROBE)

    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "--rollover-band")

    result.assert_outcomes(passed=1)


def test_a_ten_minute_step_is_band_sensitive(pytester: pytest.Pytester, local_noon):
    """The control arm needs a noon zone of its own: from 03:50 to 04:00 local the
    10-minute step is already day-level, so the outer test would start red."""
    _conftest(pytester)
    pytester.makepyfile(_STEP_IS_INTRADAY)

    control = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    control.assert_outcomes(passed=1)

    banded = pytester.runpytest_subprocess("-p", "no:cacheprovider", "--rollover-band")
    banded.assert_outcomes(failed=1)


def test_a_local_noon_pin_still_wins_under_the_band(pytester: pytest.Pytester):
    _conftest(pytester)
    pytester.makepyfile(_STEP_IS_INTRADAY_PINNED)

    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "--rollover-band")

    result.assert_outcomes(passed=1)


#: Appended to the inner conftest: the zone the band leaves behind once every test is done.
_TZ_AT_FINISH = """

def pytest_sessionfinish(session):
    import os

    with open("tz-after.txt", "w") as out:
        out.write(repr(os.environ.get("TZ")))
"""


@pytest.mark.parametrize("before", [None, "Etc/GMT-5"])
def test_the_band_restores_the_zone_it_found(pytester: pytest.Pytester, monkeypatch, before):
    """Absent stays absent, and a set zone comes back, after each band-placed test."""
    if before is None:
        monkeypatch.delenv("TZ", raising=False)
    else:
        monkeypatch.setenv("TZ", before)
    pytester.makeconftest(_CONFTEST.format(backend=str(_BACKEND)) + _TZ_AT_FINISH)
    pytester.makepyfile(_BAND_PROBE)

    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "--rollover-band")

    result.assert_outcomes(passed=1)
    assert (pytester.path / "tz-after.txt").read_text() == repr(before)


def test_both_flags_together_are_a_usage_error(pytester: pytest.Pytester):
    _conftest(pytester)
    pytester.makepyfile("def test_quiet():\n    pass\n")

    result = pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "--record-rollover-readers=readers.txt", "--rollover-band"
    )

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert "mutually exclusive" in result.stdout.str() + result.stderr.str()
