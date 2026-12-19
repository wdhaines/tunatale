"""Small containers for the Wolff lexicon, and the child process that fills them (tunatale-ote1).

Parsed whole, the dictionary and its indexes are ~300 MiB of small dicts and frozensets, of which
the app reads a few hundred entries. Shrinking them in the API's own process does not help: the
memory the parse took is not returned to the system (measured: +182 MiB kept for 23 MiB live). So
a child process parses, indexes and shrinks, and only the small form reaches the API.
"""

from __future__ import annotations

import json
import os
import pickle
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from typing import Any


class LazyEntries(Sequence):
    """The dictionary's entries, each kept as JSON bytes until it is first read.

    A read entry stays parsed, so reading it twice gives the same object, as a list would.
    """

    def __init__(self, raw: Sequence[bytes]):
        self._raw = raw
        self._read: dict[int, dict] = {}

    @classmethod
    def of(cls, entries: Iterable[dict]) -> LazyEntries:
        return cls(tuple(json.dumps(e, ensure_ascii=False, separators=(",", ":")).encode() for e in entries))

    @property
    def raw(self) -> Sequence[bytes]:
        return self._raw

    @property
    def parsed(self) -> int:
        """How many entries have been read."""
        return len(self._read)

    def __len__(self) -> int:
        return len(self._raw)

    def __getitem__(self, i: int) -> dict:
        found = self._read.get(i)
        if found is None:
            if i < 0:
                raise IndexError(i)
            # setdefault: two threads reading one entry at once both get the first one's object
            found = self._read.setdefault(i, json.loads(self._raw[i]))
        return found


def shared(value: Any, pool: dict | None = None) -> Any:
    """*value* with its lists made tuples and every equal string, tuple and frozenset made one object.

    Pickle keeps shared objects shared, so the reader of the pickle gets one of each too.
    """
    pool = {} if pool is None else pool
    if isinstance(value, str):
        return pool.setdefault(value, value)
    if isinstance(value, Mapping):
        return {shared(k, pool): shared(v, pool) for k, v in value.items()}
    if isinstance(value, frozenset):
        out: Any = frozenset(shared(v, pool) for v in value)
    elif isinstance(value, tuple) and hasattr(value, "_make"):
        out = value._make(shared(v, pool) for v in value)
    elif isinstance(value, (list, tuple)):
        out = tuple(shared(v, pool) for v in value)
    else:
        return value
    try:
        return pool.setdefault((type(out), out), out)
    except TypeError:  # it holds a dict, which cannot be a key: one of a kind
        return out


def unpickled_from_child(code: str, *args: str) -> Any:
    """The one pickle that *code* writes to stdout, run in a child Python with this one's import path.

    ``-P`` keeps the current folder off the front of that path, where another checkout's ``app``
    could be. A child that fails raises RuntimeError with its stderr. There is no in-process fallback: it
    would quietly bring back the memory the child exists to avoid. The pickle comes from our own
    child's pipe, never from a file or the network.
    """
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p or os.getcwd() for p in sys.path)}
    with tempfile.TemporaryFile() as err:
        with subprocess.Popen(  # noqa: S603
            [sys.executable, "-P", "-c", code, *args], stdout=subprocess.PIPE, stderr=err, env=env
        ) as child:
            problem = None
            try:
                loaded = pickle.load(child.stdout)  # noqa: S301
            except Exception as exc:  # noqa: BLE001 — a cut-off pickle raises many types; all mean a failed child
                problem = exc
        if problem is not None or child.returncode:
            err.seek(0)
            said = err.read().decode(errors="replace").strip()
            raise RuntimeError(f"the lexicon's child process failed (exit {child.returncode}): {said}") from problem
    return loaded
