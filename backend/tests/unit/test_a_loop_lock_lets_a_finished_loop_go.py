"""A store's per-loop lock never keeps a finished event loop alive.

An asyncio lock that was ever waited on keeps the loop it was waited on (its `_loop`), so a lock held strongly as the
value of a map keyed weakly by that loop kept its own key alive: every loop that ever contended a store's lock (each
`asyncio.run` of a script, each thread with its own loop) stayed in memory, with everything it held, for the life of
the process. A loop that has closed runs nothing again, so it is dropped from the map when the next loop asks for its
lock.

Near misses that must still hold: one loop's coroutines get one lock while any of them holds or waits on it, so two
writers are never in at once; two loops each get their own.
"""
from __future__ import annotations

import asyncio
import gc
import threading
import weakref

from core.loop_lock import LoopLock


async def _contend(lock_of: LoopLock) -> None:
    """Take the loop's lock, and have a second coroutine wait on it while it is held: the wait binds it to the loop."""
    order: list[str] = []

    async def second() -> None:
        async with lock_of():
            order.append("second")

    async with lock_of():
        waiter = asyncio.ensure_future(second())
        await asyncio.sleep(0.01)
        order.append("first")
    await waiter
    assert order == ["first", "second"]


def test_a_loop_that_contended_the_lock_is_let_go_when_it_is_done():
    lock_of = LoopLock()
    loop = asyncio.new_event_loop()
    loop.run_until_complete(_contend(lock_of))
    loop.close()
    gone = weakref.ref(loop)
    del loop

    async def next_loop_asks() -> None:
        async with lock_of():
            pass

    asyncio.run(next_loop_asks())
    gc.collect()
    assert gone() is None, "the finished loop is still held: by its own lock, through the lock map"


def test_one_loop_has_one_lock_while_it_is_held_or_waited_on():
    lock_of = LoopLock()

    async def same_while_held() -> None:
        first = lock_of()
        async with first:
            assert lock_of() is first
            inside: list[int] = []

            async def other() -> None:
                async with lock_of():
                    inside.append(1)

            task = asyncio.ensure_future(other())
            await asyncio.sleep(0.01)
            assert inside == [], "a second writer got in while the first held the loop's lock"
        await task
        assert inside == [1]

    asyncio.run(same_while_held())


def test_two_loops_in_two_threads_each_have_their_own():
    lock_of = LoopLock()
    seen: dict[str, asyncio.Lock] = {}
    held = threading.Event()
    release = threading.Event()

    async def holder() -> None:
        lock = lock_of()
        seen["a"] = lock
        async with lock:
            held.set()
            while not release.is_set():
                await asyncio.sleep(0.005)

    thread = threading.Thread(target=lambda: asyncio.run(holder()))
    thread.start()
    assert held.wait(5)

    async def other_loop() -> None:
        lock = lock_of()
        seen["b"] = lock
        # Not refused as bound to another loop, and not held by the other loop's writer.
        await asyncio.wait_for(lock.acquire(), 1)
        lock.release()

    try:
        asyncio.run(other_loop())
    finally:
        release.set()
        thread.join(5)
    assert seen["a"] is not seen["b"]
