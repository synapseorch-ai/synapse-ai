"""In scale mode, a task an agent adds on a worker wakes its heartbeat, and the API server starts it at once (F1769).

Only the process that runs the scheduler installed the board wake. In scale mode that is the API server, while agent
turns run on the workers, so a task card an agent added on a worker never brought its heartbeat forward: it waited
for its next interval, however short the wait F1768 made in one process.

A worker now installs the wake at startup, as it shares its notifications and leases: a new task brings each
heartbeat it wakes to now in the shared store, and the worker publishes the ids over Redis. The API server listens and
starts them through its scheduler's tick, as a wake in its own process does.

The worker's startup runs here as it is, with its infrastructure (Postgres, the shared tool servers, the worker
registry, its heartbeat) stood in for; Redis is a fake one.
"""
from __future__ import annotations

import asyncio
import json
import time
import types
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest

from _fakes import seed as S
from _fakes.fake_redis_stream import new_fake_redis
from _fakes.knowledge_env import use_saved_settings
from core.store import boards as board_store
from core.store import schedules as schedule_store

PERSON = board_store.Actor(person="owner@example.com", source="person")
AGENT = "agent_hb"
WORKER_TURN = board_store.Actor(agent="agent_intake", agent_name="Intake", run="run_intake", session="chat_intake",
                                source="chat")


@pytest.fixture(autouse=True)
async def _store_ready():
    from core.store import get_store
    await get_store()


@pytest.fixture
async def boards_on(monkeypatch):
    use_saved_settings(monkeypatch)
    from core.routes.settings import save_settings
    await save_settings({"boards_enabled": True})


@pytest.fixture
def worker_started(monkeypatch, boards_on):
    """`worker_startup` as a scale worker runs it, on this test's store and a fake Redis."""
    import core.store as store_pkg
    from core.boards import heartbeat
    from core.scale import drain, run_lease, worker
    from core.scale.worker_server_module import WorkerServerModule

    @asynccontextmanager
    async def _registry():
        yield types.SimpleNamespace(execute=_noop, commit=_noop)

    async def _noop(*_a, **_kw):
        return None

    async def _quiet_heartbeat(**_kw):
        return None

    async def _shared_tools():
        return types.SimpleNamespace(mcp_disabled=True)

    monkeypatch.setattr(store_pkg, "build_engine", lambda *a, **kw: object())
    monkeypatch.setattr(store_pkg, "init_db", _noop)
    monkeypatch.setattr(store_pkg, "build_session_factory", lambda engine: _registry)
    monkeypatch.setattr(store_pkg, "set_store", lambda factory: None)  # this test's store stays
    monkeypatch.setattr(drain, "install", lambda: None)
    monkeypatch.setattr(run_lease, "install", lambda redis, holder: None)
    monkeypatch.setattr(worker.settings_runtime, "install_provider", lambda: None)
    monkeypatch.setattr(WorkerServerModule, "build_shared", staticmethod(_shared_tools))
    monkeypatch.setattr(worker.mcp_pool, "set_shared", lambda module: None)
    monkeypatch.setattr(worker._tqueue, "watch_depth", lambda redis, queue: None)
    monkeypatch.setattr("core.scale.heartbeat.run_heartbeat", _quiet_heartbeat)
    monkeypatch.setattr("core.notifications.hub.share", lambda redis, listen: None)
    monkeypatch.setattr("core.storage.install_configured_blob_store", lambda: None)

    async def _start():
        redis = new_fake_redis()
        ctx = {"redis": redis}
        heartbeat.uninstall()  # a worker process: no scheduler installed anything
        await worker.worker_startup(ctx)
        return ctx

    yield _start
    heartbeat.uninstall()


async def _schedule(sid: str) -> None:
    await S.seed_agents([S.make_agent(id=AGENT, name="Inbox clerk")])
    await schedule_store.save({"id": sid, "name": "Inbox", "target_type": "agent", "target_id": AGENT,
                               "prompt": "Work the open tasks on your board.", "enabled": True,
                               "schedule_type": "interval", "interval_value": 15, "interval_unit": "minutes",
                               "run_when": "has_work"})
    await schedule_store.set_next_run(sid, datetime.now(timezone.utc) + timedelta(minutes=15))


def _when(row) -> datetime:
    return datetime.fromisoformat(row["next_run_at"].replace("Z", "+00:00"))


class TestOnAWorker:
    async def test_a_task_an_agent_adds_on_a_worker_brings_its_heartbeat_forward(self, worker_started):
        await worker_started()
        await _schedule("sched_worker")
        board = await board_store.get_or_create_scoped_board("schedule", "sched_worker", by=PERSON)
        await board_store.add_card(board.id, title="Chase the courier for HP-20511", by=WORKER_TURN)

        assert _when(await schedule_store.get("sched_worker")) <= datetime.now(timezone.utc), \
            "the task added on a worker left its heartbeat waiting for its interval"

    async def test_the_worker_publishes_the_heartbeats_it_woke(self, worker_started):
        from core.scale import schedule_wake

        ctx = await worker_started()
        await _schedule("sched_fleet")
        listener = ctx["redis"].pubsub()
        await listener.subscribe(schedule_wake.CHANNEL)
        await listener.get_message(timeout=1.0)  # the subscribe's own answer

        board = await board_store.get_or_create_scoped_board("schedule", "sched_fleet", by=PERSON)
        await board_store.add_card(board.id, title="Chase the courier for HP-20511", by=WORKER_TURN)

        assert _when(await schedule_store.get("sched_fleet")) <= datetime.now(timezone.utc), \
            "the task added on a worker left its heartbeat waiting for its interval"
        said = None
        for _ in range(50):
            said = await listener.get_message(timeout=0.1)
            if said:
                break
        assert said and json.loads(said["data"])["ids"] == ["sched_fleet"], said
        await listener.aclose()


class TestOnTheAPIServer:
    async def test_a_wake_a_worker_publishes_starts_the_heartbeat_at_once(self, monkeypatch, boards_on):
        from core import scheduler
        from core.boards import heartbeat
        from core.scale import schedule_wake

        monkeypatch.setattr(scheduler, "_TICK_INTERVAL", 3600)
        m = scheduler.ScheduleManager()
        started: list[str] = []

        async def _run(s, sched_log):
            started.append(s["id"])
            sched_log.run_end("completed")
            sched_log.close()

        monkeypatch.setattr(m, "_run", _run)
        redis = new_fake_redis()
        await m.start(server_module=types.SimpleNamespace(agent_sessions={}, memory_store=None, tool_router={}))
        listening = schedule_wake.listen(redis, m.wake)
        try:
            await _schedule("sched_api")
            board = await board_store.get_or_create_scoped_board("schedule", "sched_api", by=PERSON)
            heartbeat.uninstall()  # the card is added on a worker: this process's own wake hears nothing
            await board_store.add_card(board.id, title="Chase the courier for HP-20511", by=WORKER_TURN)
            await schedule_store.bring_forward(await schedule_store.get("sched_api"), datetime.now(timezone.utc))
            await asyncio.sleep(0.2)  # the listener is subscribed
            t0 = time.monotonic()
            await schedule_wake.publish(redis, ["sched_api"])
            deadline = t0 + 2.0
            while not started and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert started == ["sched_api"], "a wake published by a worker started nothing on the API server"
        finally:
            listening.cancel()
            await m.stop()
            if m._fires:
                await asyncio.wait(set(m._fires), timeout=10)
