"""A channel keeps exactly one default agent when two processes change its agents at once (F1847).

Assigning an agent, and replacing a channel's agents, decide the default from the channel's assignment rows: the first
agent becomes the default, a moved default is taken off the others, and a replaced set drops the agents it no longer
names. That read was made outside the write's transaction, so a second process (another backend on Postgres) changing
the same channel's agents between the read and the write left two defaults, or an agent the set no longer named. Now
the rows are read and written in one transaction that holds a per-channel guard: on Postgres a transaction-scoped
advisory lock, so another process changing that channel's agents waits for the write and reads after it. SQLite keeps
its documented limit: one process, whose own lock holds it.

* Another process's assignment lands after every read the act makes and before its write: the act sees it.
* On Postgres, another process assigns while the act is inside its read and write: it waits, then sees the act's row.

Postgres runs only with `SYNAPSE_TEST_POSTGRES_URL` (a throwaway database of your own: `collections` is emptied).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests._fakes.meanwhile import finished, lands_before_the_first_write, written_elsewhere

PG_URL = os.environ.get("SYNAPSE_TEST_POSTGRES_URL", "")
DIALECTS = ["sqlite"] + (["postgres"] if PG_URL else [])
BACKEND = Path(__file__).resolve().parents[2]
CHANNEL = {"id": "chn_harbor", "name": "Harbor & Pine help", "platform": "telegram", "enabled": False,
           "credentials": {"bot_token": "123:fake"}}


async def _on_postgres(monkeypatch) -> str:
    from sqlalchemy import text

    import core.store.engine as store_mod
    from core.store import session
    from core.store.engine import normalise_db_url

    url = normalise_db_url(PG_URL)
    monkeypatch.setenv("SYNAPSE_DB_URL", url)
    monkeypatch.setattr(store_mod, "_engine", None)
    monkeypatch.setattr(store_mod, "_session_factory", None)
    async with session() as s:
        await s.execute(text("DELETE FROM collections"))
    return url


@pytest.fixture(params=DIALECTS)
async def store_on(request, monkeypatch):
    if request.param == "sqlite":
        yield "sqlite"
        return
    import core.store.engine as store_mod

    await _on_postgres(monkeypatch)
    yield "postgres"
    await store_mod.reset_store()


async def _defaults() -> tuple[list[str], list[str]]:
    from core.messaging import store

    rows = await store.list_assignments(CHANNEL["id"])
    return sorted(a["target_id"] for a in rows), [a["target_id"] for a in rows if a.get("is_default")]


@pytest.mark.parametrize("act", ["assign", "replace-the-set"])
async def test_another_processes_assignment_before_the_write_is_seen(monkeypatch, store_on, act):
    from core.messaging import store

    await store.save_channel(dict(CHANNEL), create=True)

    async def another_process_assigns():
        await written_elsewhere("channel_assignments", "asg_else", {
            "id": "asg_else", "channel_id": CHANNEL["id"], "target_type": "agent", "target_id": "agent_orders",
            "is_default": True, "created_at": "2026-01-01T00:00:00Z"})

    landed = lands_before_the_first_write(monkeypatch, another_process_assigns)
    if act == "assign":
        await store.assign_channel(CHANNEL["id"], "agent_help")
    else:
        await store.set_assignments(CHANNEL["id"], ["agent_help"])
    await finished(landed)

    agents, defaults = await _defaults()
    if act == "assign":
        # The other's agent came first, so it is the default; this one joins beside it.
        assert (agents, defaults) == (["agent_help", "agent_orders"], ["agent_orders"])
    else:
        # The set names one agent: the other's, not named, goes, and this one is the default.
        assert (agents, defaults) == (["agent_help"], ["agent_help"])


#: Another backend: connected and read once (so its write is quick when told to go), then assigns its agent.
_OTHER = r"""
import asyncio, sys
from core.messaging import store

async def main():
    await store.list_assignments("chn_harbor")
    print("ready", flush=True)
    sys.stdin.readline()
    await store.assign_channel("chn_harbor", "agent_orders")
    print("done", flush=True)

asyncio.run(main())
"""


@pytest.mark.skipif(not PG_URL, reason="Postgres only: set SYNAPSE_TEST_POSTGRES_URL to a throwaway database")
async def test_on_postgres_another_process_assigning_mid_step_waits_and_one_default_stays(monkeypatch):
    import core.store.engine as store_mod
    from core.messaging import store
    from core.store import collections

    url = await _on_postgres(monkeypatch)
    other = None
    try:
        await store.save_channel(dict(CHANNEL), create=True)
        other = subprocess.Popen([sys.executable, "-c", _OTHER], cwd=BACKEND, env={**os.environ, "SYNAPSE_DB_URL": url},
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert other.stdout.readline().strip() == "ready", other.stderr.read()[-2000:]
        finished_meanwhile: list[bool] = []
        real = collections.change_items

        async def held(name, guard, change):
            def inside(rows):
                # Between this act's read and its write: the other process assigns now.
                other.stdin.write("go\n")
                other.stdin.flush()
                try:
                    other.wait(timeout=1.5)
                    finished_meanwhile.append(True)
                except subprocess.TimeoutExpired:
                    finished_meanwhile.append(False)
                return change(rows)
            return await real(name, guard, inside)

        monkeypatch.setattr(collections, "change_items", held)
        await store.assign_channel(CHANNEL["id"], "agent_help")
        out, err = other.communicate(timeout=60)
        assert other.returncode == 0, err[-2000:]
        assert finished_meanwhile == [False], "the other process assigned while this act held the channel"
        assert await _defaults() == (["agent_help", "agent_orders"], ["agent_help"])
    finally:
        if other is not None and other.poll() is None:
            other.kill()
        await store_mod.reset_store()
