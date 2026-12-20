"""Log a garbage collection that held every request, with how much it read back from disk.

A collection holds the interpreter until it ends, so no request is answered meanwhile. On the
1 GB production box part of the app's memory sits in swap, and a collection that walks it waits
for the disk at every page. The log line carries the major page faults, the pages the process had
to read from disk, so a long stop tells whether memory or the processor was the reason
(tunatale-xnv9.8).
"""

import gc
import logging
import resource
import time
from collections.abc import Iterator
from contextlib import contextmanager

logger = logging.getLogger(__name__)

#: What a learner notices. An ordinary collection takes a few milliseconds.
SLOW_S = 0.5


def _major_faults() -> int:
    return resource.getrusage(resource.RUSAGE_SELF).ru_majflt


@contextmanager
def watch_garbage_collections(slow_s: float = SLOW_S) -> Iterator[None]:
    """Within the block, warn of every collection that takes *slow_s* or longer.

    The warning reaches the durable log, timed at the collection's end.
    """
    started, faults = 0.0, 0

    def watch(phase: str, info: dict[str, int]) -> None:
        nonlocal started, faults
        if phase == "start":
            started, faults = time.perf_counter(), _major_faults()
            return
        took = time.perf_counter() - started
        if took >= slow_s:
            logger.warning(
                "Garbage collection (generation %d) stopped everything for %.1f s; %d pages read back from disk",
                info["generation"],
                took,
                _major_faults() - faults,
            )

    gc.callbacks.append(watch)
    try:
        yield
    finally:
        gc.callbacks.remove(watch)
