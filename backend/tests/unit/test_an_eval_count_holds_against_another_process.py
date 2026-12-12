"""A workflow's finished-run count is never lost to a count written by another process (F1844).

The judge samples a workflow's first finished run, then one in N, by this count. A second backend on the same
database (Postgres) counts its own runs' finishes without this process's lock, so only the database can keep the two
from both reading the same count: the count is read and written in one step that holds the row
(`collections.update_item`, `SELECT … FOR UPDATE` on Postgres).

* Another process's count lands after every read this count makes and before its write: both are kept, on SQLite and
  on Postgres.
* On Postgres, another process starts its count while this one holds the row, between its read and its write: it
  waits for this one's write and counts on from it, rather than reading the count this one is about to replace.

Postgres runs only with `SYNAPSE_TEST_POSTGRES_URL` (a throwaway database of your own: `collections` is emptied).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.evals import store as evals_store

PG_URL = os.environ.get("SYNAPSE_TEST_POSTGRES_URL", "")
DIALECTS = ["sqlite"] + (["postgres"] if PG_URL else [])
BACKEND = Path(__file__).resolve().parents[2]
WRITES = ("save", "put_item", "update_item", "add_item", "delete_item")


@pytest.fixture(params=DIALECTS)
async def store_on(request, monkeypatch):
    """The dialect's name. SQLite is the per-test file the autouse fixture set up; Postgres is emptied first."""
    if request.param == "sqlite":
        yield "sqlite"
        return
    from sqlalchemy import text

    import core.store.engine as store_mod
    from core.store import session
    from core.store.engine import normalise_db_url

    monkeypatch.setenv("SYNAPSE_DB_URL", normalise_db_url(PG_URL))
    monkeypatch.setattr(store_mod, "_engine", None)
    monkeypatch.setattr(store_mod, "_session_factory", None)
    async with session() as s:
        await s.execute(text("DELETE FROM collections"))
    yield "postgres"
    await store_mod.reset_store()


async def _counted() -> dict:
    from core.store import collections

    return {r["id"]: r["count"] for r in await collections.load(evals_store.JUDGE_COUNTS)}


def _another_process_counts(stored: dict) -> dict:
    return {**stored, "count": int(stored.get("count") or 0) + 1}


async def test_a_count_another_process_writes_before_this_ones_write_is_kept(monkeypatch, store_on):
    from core.store import collections

    assert await evals_store.next_run_number("orch_harbor") == 1
    landed: list = []

    async def another_process_counts() -> None:
        # Straight to the store, as another backend would: never through this process's lock.
        landed.append(await collections.update_item(evals_store.JUDGE_COUNTS, "orch_harbor", _another_process_counts))

    for name in WRITES:
        real = getattr(collections, name, None)
        if real is None:
            continue

        async def write(*args, _real=real, **kwargs):
            if not landed:
                landed.append(None)
                await another_process_counts()
            return await _real(*args, **kwargs)

        monkeypatch.setattr(collections, name, write)

    mine = await evals_store.next_run_number("orch_harbor")
    assert len(landed) == 2 and landed[1] is not None, "the other process's count never landed"
    theirs = landed[1]["count"]
    assert (theirs, mine) == (2, 3), (theirs, mine)
    assert await _counted() == {"orch_harbor": 3}


#: Another backend: connected and read once (so its write is quick when told to go), then counts one finished run.
_OTHER = r"""
import asyncio, sys
from core.evals import store
from core.store import collections

async def main():
    await collections.get_item(store.JUDGE_COUNTS, "orch_harbor")
    print("ready", flush=True)
    sys.stdin.readline()
    print(await store.next_run_number("orch_harbor"), flush=True)

asyncio.run(main())
"""


@pytest.mark.skipif(not PG_URL, reason="Postgres only: set SYNAPSE_TEST_POSTGRES_URL to a throwaway database")
async def test_on_postgres_another_process_waits_for_the_row_this_count_holds(monkeypatch):
    from sqlalchemy import text

    import core.store.engine as store_mod
    from core.store import collections, session
    from core.store.engine import normalise_db_url

    url = normalise_db_url(PG_URL)
    monkeypatch.setenv("SYNAPSE_DB_URL", url)
    monkeypatch.setattr(store_mod, "_engine", None)
    monkeypatch.setattr(store_mod, "_session_factory", None)
    async with session() as s:
        await s.execute(text("DELETE FROM collections"))
    other = None
    try:
        assert await evals_store.next_run_number("orch_harbor") == 1
        other = subprocess.Popen([sys.executable, "-c", _OTHER], cwd=BACKEND, env={**os.environ, "SYNAPSE_DB_URL": url},
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert other.stdout.readline().strip() == "ready", other.stderr.read()[-2000:]
        finished_meanwhile: list[bool] = []

        def counted(stored: dict) -> dict:
            # Between this count's read and its write: the other process starts its own count now.
            other.stdin.write("go\n")
            other.stdin.flush()
            try:
                other.wait(timeout=1.5)
                finished_meanwhile.append(True)
            except subprocess.TimeoutExpired:
                finished_meanwhile.append(False)
            return {**stored, "count": int(stored.get("count") or 0) + 1}

        mine = (await collections.update_item(evals_store.JUDGE_COUNTS, "orch_harbor", counted))["count"]
        out, err = other.communicate(timeout=60)
        assert other.returncode == 0, err[-2000:]
        theirs = int(out.split()[-1])
        assert finished_meanwhile == [False], "the other process counted while this count held the row"
        assert (mine, theirs) == (2, 3), (mine, theirs)
        assert await _counted() == {"orch_harbor": 3}
    finally:
        if other is not None and other.poll() is None:
            other.kill()
        await store_mod.reset_store()
