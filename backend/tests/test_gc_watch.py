"""A garbage collection that holds every request is logged, with what it read back from disk (tunatale-xnv9.8)."""

from __future__ import annotations

import gc
import logging
import re
import resource
from types import SimpleNamespace

import pytest

from app.gc_watch import watch_garbage_collections


@pytest.fixture(autouse=True)
def _callbacks():
    """No test leaves a watcher behind."""
    before = list(gc.callbacks)
    yield
    assert gc.callbacks == before


def test_a_slow_collection_is_a_warning_with_its_generation_time_and_disk_reads(caplog):
    with caplog.at_level(logging.WARNING, logger="app.gc_watch"), watch_garbage_collections(slow_s=0.0):
        gc.collect()
    (message, *_) = [r.getMessage() for r in caplog.records if "generation 2" in r.getMessage()]
    # Any duration: under the gate's own load a full collection has taken 1.0 s.
    assert re.match(r"Garbage collection \(generation 2\) stopped everything for \d+\.\d s;", message)
    assert message.endswith(" pages read back from disk")


def test_the_pages_read_back_are_those_of_the_collection_alone(caplog, monkeypatch):
    faults = iter([1000, 5500])
    monkeypatch.setattr(resource, "getrusage", lambda who: SimpleNamespace(ru_majflt=next(faults)))
    gc.disable()  # no automatic collection may take a reading
    try:
        with caplog.at_level(logging.WARNING, logger="app.gc_watch"), watch_garbage_collections(slow_s=0.0):
            gc.collect()
    finally:
        gc.enable()
    assert [r.getMessage().rpartition("; ")[2] for r in caplog.records] == ["4500 pages read back from disk"]


def test_an_ordinary_collection_is_not_logged(caplog):
    with caplog.at_level(logging.DEBUG, logger="app.gc_watch"), watch_garbage_collections(slow_s=60.0):
        gc.collect()
    assert not caplog.records


def test_the_watch_ends_with_its_block(caplog):
    with watch_garbage_collections(slow_s=0.0):
        pass
    with caplog.at_level(logging.DEBUG, logger="app.gc_watch"):
        gc.collect()
    assert not caplog.records
