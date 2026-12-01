"""A task added to a heartbeat's board starts its run at once, not at the scheduler's next tick (F1768).

A new task brought a woken heartbeat's next check to now, but nothing started it: the run began on the scheduler's
next 30-second tick, so a person who added a task waited up to half a minute for anything to happen. Now the wake
wakes the scheduler's loop as well, and the run starts through the tick's own path within a second or two.

What holds around it:
- a burst of cards starts one run, never one each;
- a card added while a run goes starts exactly one more run after it, and only if a task is still open then;
- a card the heartbeat's own run adds never wakes that same heartbeat, while another adder's card on the board does;
- a turned-off schedule, Boards off and a daily limit already reached start nothing;
- two wakes racing a tick start one run: a schedule never fires twice at once.

The tick is set to an hour in these tests, so a run that starts at all started from the wake.
"""
from __future__ import annotations

import asyncio
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

from _fakes import seed as S
from _fakes.knowledge_env import use_saved_settings
from core.store import boards as board_store
from core.store import schedules as schedule_store

PERSON = board_store.Actor(person="owner@example.com", source="person")
AGENT = "agent_hb"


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
async def manager(monkeypatch, boards_on):
    """The scheduler as the server starts it, its tick an hour away: only a wake can start a run in time."""
    from core import scheduler
    from core.scheduler import ScheduleManager

    monkeypatch.setattr(scheduler, "_TICK_INTERVAL", 3600)
    m = ScheduleManager()
    m.started = []
    m.hold = asyncio.Event()
    m.hold.set()
    m.close_at_end = False

    async def _run(s, sched_log):
        m.started.append(s["id"])
        await m.hold.wait()
        if m.close_at_end:
            await _close_open(s["id"])
        sched_log.run_end("completed")
        sched_log.close()

    monkeypatch.setattr(m, "_run", _run)
    await S.seed_agents([S.make_agent(id=AGENT, name="Inbox clerk")])
    await m.start(server_module=types.SimpleNamespace(agent_sessions={}, memory_store=None, tool_router={}))
    try:
        yield m
    finally:
        m.hold.set()
        await m.stop()
        if m._fires:  # an occurrence still writing its end, so the store is not closed under it
            await asyncio.wait(set(m._fires), timeout=10)


async def _schedule(sid: str, **extra) -> dict:
    item = {"id": sid, "name": "Inbox", "target_type": "agent", "target_id": AGENT,
            "prompt": "Work the open tasks on your board.", "enabled": True, "schedule_type": "interval",
            "interval_value": 15, "interval_unit": "minutes", "run_when": "has_work", **extra}
    await schedule_store.save(item)
    # Its next check is ahead, as a schedule that has run before: only a wake brings it to now.
    await schedule_store.set_next_run(sid, datetime.now(timezone.utc) + timedelta(minutes=15))
    return item


async def _add(sid: str, title: str = "Reply to the Harbor & Pine enquiry", by=PERSON):
    board = await board_store.get_or_create_scoped_board("schedule", sid, by=PERSON)
    card, _ = await board_store.add_card(board.id, title=title, by=by)
    return card


async def _close_open(sid: str) -> None:
    board = await board_store.get_or_create_scoped_board("schedule", sid, by=PERSON)
    holder = board_store.Holder(agent=AGENT, key="run_close", label="Inbox clerk")
    for card in await board_store.list_cards([board.id]):
        if card.kind == "task" and card.status == "open":
            claimed, _ = await board_store.claim(card.id, holder, by=PERSON)
            await board_store.update_card(card.id, version=claimed.version, by=PERSON, holder=holder,
                                          status="done", result="answered")


async def _until(predicate, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return predicate()


def _when(row) -> datetime:
    return datetime.fromisoformat(row["next_run_at"].replace("Z", "+00:00"))


class TestATaskStartsItAtOnce:
    async def test_a_task_added_starts_its_run_from_the_wake_in_under_two_seconds(self, manager):
        await _schedule("sched_now")
        t0 = time.monotonic()
        await _add("sched_now")

        assert await _until(lambda: manager.started == ["sched_now"], 2.0), \
            f"no run within 2 s of the card (tick is an hour away): {manager.started}"
        assert time.monotonic() - t0 < 2.0

    async def test_a_person_adding_a_task_on_a_shared_board_it_works_starts_it(self, manager):
        await _schedule("sched_shared")
        board = await board_store.create_shared_board("Inbox requests", by=PERSON)
        await board_store.set_access(board.id, [("agent", AGENT, "work")], by=PERSON)
        await board_store.add_card(board.id, title="Call the courier back", by=PERSON)

        assert await _until(lambda: manager.started == ["sched_shared"], 2.0), manager.started


class TestABurst:
    async def test_ten_cards_in_a_second_start_one_run(self, manager):
        await _schedule("sched_burst")
        manager.hold.clear()
        manager.close_at_end = True
        for i in range(10):
            await _add("sched_burst", title=f"Enquiry {i} from Harbor & Pine")

        assert await _until(lambda: manager.started, 2.0), "the burst started nothing"
        await asyncio.sleep(1.0)
        assert manager.started == ["sched_burst"], "a burst of cards started more than one run"
        manager.hold.set()
        await asyncio.sleep(1.0)
        assert manager.started == ["sched_burst"], "the run did every card: nothing is open, so nothing more starts"


class TestACardDuringARun:
    async def test_it_starts_exactly_one_more_run_after_this_one(self, manager):
        await _schedule("sched_during")
        manager.hold.clear()
        await _add("sched_during", title="The first enquiry")
        assert await _until(lambda: manager.started == ["sched_during"], 2.0), manager.started

        await _add("sched_during", title="A second enquiry, while the first run goes")
        await asyncio.sleep(0.5)
        assert manager.started == ["sched_during"], "never two at once"

        manager.hold.set()
        assert await _until(lambda: len(manager.started) == 2, 2.0), \
            f"the card that came during the run started nothing after it: {manager.started}"
        await asyncio.sleep(1.0)
        assert manager.started == ["sched_during", "sched_during"], "exactly one more, not one per card"

    async def test_none_more_when_the_run_left_nothing_open(self, manager):
        await _schedule("sched_done")
        manager.hold.clear()
        manager.close_at_end = True
        await _add("sched_done", title="The first enquiry")
        assert await _until(lambda: manager.started == ["sched_done"], 2.0), manager.started

        await _add("sched_done", title="A second enquiry, done by the same run")
        manager.hold.set()
        await asyncio.sleep(1.5)
        assert manager.started == ["sched_done"], "nothing was open after the run, yet another started"


class TestItsOwnCard:
    async def test_a_card_its_own_run_adds_never_wakes_it(self, manager):
        await _schedule("sched_self")
        before = _when(await schedule_store.get("sched_self"))
        own = board_store.Actor(agent=AGENT, agent_name="Inbox clerk", run="run_self",
                                session="schedule_sched_self", source="schedule")
        await _add("sched_self", title="Follow up tomorrow", by=own)

        await asyncio.sleep(1.0)
        assert manager.started == []
        assert _when(await schedule_store.get("sched_self")) == before, "its own card brought it forward"

    async def test_another_adders_card_on_the_same_board_wakes_it(self, manager):
        await _schedule("sched_other")
        other = board_store.Actor(agent="agent_intake", agent_name="Intake", run="run_intake",
                                  session="schedule_sched_intake", source="schedule")
        await _add("sched_other", title="A new order to chase", by=other)

        assert await _until(lambda: manager.started == ["sched_other"], 2.0), manager.started


class TestWhatStartsNothing:
    async def test_a_turned_off_schedule(self, manager):
        await _schedule("sched_off", enabled=False)
        await _add("sched_off")
        await asyncio.sleep(1.0)
        assert manager.started == []

    async def test_boards_off(self, manager):
        from core.routes.settings import save_settings

        await _schedule("sched_noboards")
        await save_settings({"boards_enabled": False})
        await _add("sched_noboards")
        await asyncio.sleep(1.0)
        assert manager.started == []

    async def test_a_daily_limit_already_reached(self, manager):
        from core.scheduler import day_of

        item = await _schedule("sched_cap", max_runs_per_day=1)
        assert await schedule_store.take_run_slot("sched_cap", day_of(item, datetime.now(timezone.utc)), 1)
        await _add("sched_cap")
        await asyncio.sleep(1.0)
        assert manager.started == []


class TestNeverTwiceAtOnce:
    async def test_two_wakes_racing_a_tick_start_one_run(self, manager):
        await _schedule("sched_race")
        manager.hold.clear()
        await _add("sched_race")
        # The tick comes as the wakes do: each sees the schedule due before the first start has moved it.
        await asyncio.gather(manager._tick(), manager._tick(), _add("sched_race", title="Another enquiry"))
        assert await _until(lambda: manager.started, 2.0)
        await asyncio.sleep(1.0)
        assert manager.started == ["sched_race"], f"a schedule fired twice at once: {manager.started}"
