"""A store's write lock lets one writer in at a time on its event loop, whatever another loop does (F1844).

The widget and evals stores take one write at a time with an asyncio lock, which belongs to the event loop it is used
on, so each running loop needs its own. Kept as one slot, swapped for a new lock whenever a different loop asked, a
second loop's write in the middle handed the first loop a fresh lock while one of its writers still held the old one:
two writers in at once, and a read-then-write (a version check, a count) no longer one step.
"""
from __future__ import annotations

import asyncio
import importlib

import pytest

STORES = ["core.chat_widgets.store", "core.evals.store"]


@pytest.mark.parametrize("store", STORES)
def test_two_writers_on_one_loop_never_hold_it_at_once_while_another_loop_writes(store):
    lock_of = importlib.import_module(store)._lock
    loop_a, loop_b = asyncio.new_event_loop(), asyncio.new_event_loop()
    inside, most = 0, 0

    async def write(entered: asyncio.Future | None, until: asyncio.Future) -> None:
        nonlocal inside, most
        async with lock_of():
            inside += 1
            most = max(most, inside)
            if entered is not None:
                entered.set_result(True)
            await until
            inside -= 1

    async def a_write_on_another_loop() -> None:
        async with lock_of():
            pass

    try:
        first_in, first_done = loop_a.create_future(), loop_a.create_future()
        first = loop_a.create_task(write(first_in, first_done))
        loop_a.run_until_complete(first_in)                    # one writer on loop A holds it, and waits
        loop_b.run_until_complete(a_write_on_another_loop())   # another loop writes meanwhile
        nothing_to_wait_for = loop_a.create_future()
        nothing_to_wait_for.set_result(None)
        second = loop_a.create_task(write(None, nothing_to_wait_for))
        loop_a.run_until_complete(asyncio.sleep(0.05))         # the second writer on loop A: in, or waiting?
        assert most == 1, "two writers on one loop held the store's lock at once"
        first_done.set_result(None)
        loop_a.run_until_complete(asyncio.gather(first, second))
        assert most == 1
    finally:
        loop_a.close()
        loop_b.close()


@pytest.mark.parametrize("store", STORES)
def test_each_loop_writes_in_turn_on_its_own(store):
    """A lock is never handed to a loop it does not belong to ("is bound to a different event loop")."""
    lock_of = importlib.import_module(store)._lock
    order: list[str] = []

    async def two_writes(name: str) -> None:
        async def one(n: int) -> None:
            async with lock_of():
                order.append(f"{name}{n}+")
                await asyncio.sleep(0)
                order.append(f"{name}{n}-")

        await asyncio.gather(one(0), one(1))

    asyncio.run(two_writes("a"))
    asyncio.run(two_writes("b"))
    assert order == ["a0+", "a0-", "a1+", "a1-", "b0+", "b0-", "b1+", "b1-"], order
