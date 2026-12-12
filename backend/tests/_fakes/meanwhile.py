"""Another writer lands between a store's read and its write (F1844, F1847).

`lands_before_the_first_write(monkeypatch, meanwhile)` starts `meanwhile` just before the act's first write reaches
the collections store, after every read the act makes: the widest a gap between a read and its write can be. The act
waits until `meanwhile` is done, or until it has waited `HELD` seconds (it is then waiting for a lock the act holds,
and lands after the act). `meanwhile`'s own writes pass straight on. `await finished(landed)` before reading what was
stored.

Two kinds of other writer are worth a test: one in this process, through the store's own functions (a store that
takes one write at a time makes it wait, so it lands after the act), and one in another process, which writes rows
directly (a second backend on Postgres; on Cloud, its API or another worker).
"""
from __future__ import annotations

import asyncio

#: The collections writes an act may make first.
WRITES = ("save", "put_item", "update_item", "change_item", "add_item", "write_items", "change_items", "delete_item",
          "save_one")
#: How long the act waits for the other writer before it goes on (the other writer is then held by the act's lock).
HELD = 1.5
BY = ["this-process", "another-process"]


def lands_before_the_first_write(monkeypatch, meanwhile) -> list:
    from core.store import collections

    landed: list = []
    for name in WRITES:
        real = getattr(collections, name, None)
        if real is None:
            continue

        async def write(*args, _real=real, **kwargs):
            if not landed:
                landed.append(asyncio.ensure_future(meanwhile()))
                await asyncio.wait({landed[0]}, timeout=HELD)
                if landed[0].done():
                    landed[0].result()
            return await _real(*args, **kwargs)

        monkeypatch.setattr(collections, name, write)
    return landed


async def finished(landed: list):
    assert landed, "the other writer never started: the act wrote nothing"
    return await landed[0]


async def written_elsewhere(collection: str, key: str, item: dict | None) -> None:
    """A row written, or deleted (`item` None), by another process: straight to the store, past every lock here."""
    from core.store import collections

    if item is None:
        await collections.delete_item(collection, key)
    else:
        await collections.put_item(collection, key, item)
