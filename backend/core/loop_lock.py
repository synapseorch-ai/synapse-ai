"""One asyncio lock per running event loop, for a store that takes its writes one at a time.

An asyncio lock belongs to the event loop it is first waited on in: another loop waiting on it is refused ("is bound
to a different event loop"). A process can run more than one loop (a second `asyncio.run` in a script, a thread with
its own loop), so a store keeps a lock for each, looked up by the loop that asks. Kept as one slot swapped for a new
lock whenever a different loop asked, a write on another loop in the middle handed the first loop a fresh lock while
one of its writers still held the old one, and two writers were in at once (F1844).

What it holds: one writer at a time among the coroutines of one loop. Two loops each have their own lock, so they do
not exclude each other, and nothing here reaches another process: a store that needs a read and its write to be one
step across processes needs the database to hold it (a row lock on Postgres; SQLite has none).

A lock that was ever waited on keeps its loop (`_loop`), so the map's weak key alone never let a finished loop go: its
own lock, held by the map, kept it alive for the life of the process. A loop that has closed runs nothing again, so it
is dropped from the map when the next loop asks for its lock.
"""
from __future__ import annotations

import asyncio
import threading
import weakref


class LoopLock:
    """`lock()` is the running loop's own `asyncio.Lock`, the same one every time that loop asks."""

    def __init__(self) -> None:
        self._locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
        # Two loops in two threads may ask at once; the lookup and the first store must not interleave.
        self._guard = threading.Lock()

    def __call__(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._guard:
            lock = self._locks.get(loop)
            if lock is None:
                for closed in [other for other in self._locks if other.is_closed()]:
                    del self._locks[closed]
                lock = self._locks[loop] = asyncio.Lock()
        return lock
