"""A task an agent took up is not open work while its run waits for a person (F1817).

A workflow reads a ticket, drafts the reply and asks its owner to approve it. The owner may answer tomorrow. Until
then the ticket is being handled: were it open again, the schedule's next check would start a second run on it, and
the owner would be asked to approve a second reply to the same customer.
"""
from __future__ import annotations

import types
from datetime import timedelta

import pytest

from _fakes import seed as S
from _fakes.fake_llm import tool_call
from _fakes.knowledge_env import use_saved_settings
from core.store import boards as store

PERSON = store.Actor(person="owner@example.com", source="person")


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
def later(monkeypatch):
    """Move the boards' clock on."""
    real = store._now

    def move(by: timedelta) -> None:
        monkeypatch.setattr(store, "_now", lambda: real() + by)
    return move


def _server():
    return types.SimpleNamespace(agent_sessions={}, memory_store=None, tool_router={})


async def _paused_desk(fake_llm) -> store.Card:
    """A support desk that took a ticket, drafted its reply and is waiting at its approval."""
    from core.models_orchestration import Orchestration
    from core.orchestration.engine import OrchestrationEngine

    await S.seed_agents([S.make_agent(id="desk", name="Support desk", tools=[])])
    board = await store.get_or_create_scoped_board("workflow", "wf_desk", by=PERSON)
    card, _ = await store.add_card(board.id, title="Order HP-20511 is late", by=PERSON)
    orch = S.make_orchestration(id="wf_desk", entry_step_id="draft", steps=[
        {"id": "draft", "name": "Draft", "type": "agent", "agent_id": "desk", "prompt_template": "go",
         "output_key": "draft", "max_turns": 4, "next_step_id": "check"},
        {"id": "check", "name": "Check", "type": "human", "human_prompt": "Send {{ state.draft }}?",
         "human_fields": [{"name": "approved", "type": "boolean", "label": "Send it?"}],
         "output_key": "check", "next_step_id": None}])
    await S.seed_orchestrations([orch])
    fake_llm.script([tool_call("board_claim", card_id=card.id), "Dear customer, your order is on its way."])
    events = [e async for e in OrchestrationEngine(Orchestration.model_validate(orch), _server()).run(
        "go", run_id="run_desk")]
    assert any(e["type"] == "human_input_required" for e in events)
    return card


async def test_a_ticket_is_not_open_work_while_its_workflow_waits_for_an_approval(boards_on, fake_llm):
    card = await _paused_desk(fake_llm)
    assert not await store.has_open_task([card.board_id])


async def test_it_is_still_not_open_work_the_next_morning(boards_on, fake_llm, later):
    card = await _paused_desk(fake_llm)
    later(timedelta(hours=14))
    assert not await store.has_open_task([card.board_id])


async def test_a_scheduled_agents_task_is_not_open_work_the_next_morning(boards_on, fake_llm, later):
    from core.scheduler import ScheduleManager

    await S.seed_agents([S.make_agent(id="nightly", tools=["danger"], tool_policy={"undeclared": "confirm"})])
    board = await store.get_or_create_scoped_board("schedule", "sch_wait", by=PERSON)
    card, _ = await store.add_card(board.id, title="Answer the late order", by=PERSON)
    manager = ScheduleManager()
    manager._server_module = _server()
    fake_llm.script([tool_call("board_claim", card_id=card.id), tool_call("danger", rows="old")])
    s = {"id": "sch_wait", "name": "Desk", "target_type": "agent", "target_id": "nightly"}
    events = [e async for e in manager._agent_turn_events(s, "schedulerun_wait", message="go")]
    assert any(e["type"] == "human_input_required" for e in events)
    assert not await store.has_open_task([card.board_id])
    later(timedelta(hours=14))
    assert not await store.has_open_task([card.board_id])
