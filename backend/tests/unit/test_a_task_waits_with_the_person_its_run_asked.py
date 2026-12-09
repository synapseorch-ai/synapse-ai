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


# ── the run keeps it, and only that run ─────────────────────────────────────────

OTHER = store.Holder(agent="other", key="run_other/draft", label="Other desk", runs=("run_other",))


def _step(run_id: str, step: str) -> store.Holder:
    from core.boards.resolve import BoardScope, _holder
    return _holder(BoardScope(kind="workflow", id="wf_desk", holder=f"{run_id}/{step}"), agent_id="desk",
                   agent_name="Support desk", run_id=run_id, session_id="s")


async def _answer(answer) -> list[dict]:
    from core.orchestration.engine import OrchestrationEngine
    return [e async for e in OrchestrationEngine.resume("run_desk", answer, _server())]


async def test_another_run_cannot_take_it_and_is_told_until_when(boards_on, fake_llm):
    card = await _paused_desk(fake_llm)
    with pytest.raises(store.CardHeld, match="Support desk .* until its run ends"):
        await store.claim(card.id, OTHER, by=store.Actor(agent="other"))
    with pytest.raises(store.CardHeld):
        await store.update_card(card.id, version=card.version, by=store.Actor(agent="other"), holder=OTHER,
                                status="done", result="x")
    held = await store.get_card(card.id)
    assert (held.status, held.holder_agent, held.for_run) == ("claimed", "desk", True)
    assert held.to_dict()["for_run"] is True


async def test_a_person_can_close_it_all_the_same(boards_on, fake_llm):
    card = await _paused_desk(fake_llm)
    done = await store.update_card(card.id, version=card.version, by=PERSON, holder=None, status="done")
    assert done.status == "done" and done.holder_key is None


async def test_the_runs_own_later_steps_read_it_as_open_and_can_take_it(boards_on, fake_llm):
    card = await _paused_desk(fake_llm)
    mine = _step("run_desk", "send")
    assert (await store.get_card(card.id, holder=mine)).status == "open"
    assert [c.id for c in await store.list_cards([card.board_id], statuses=("open",), holder=mine)] == [card.id]
    assert await store.list_cards([card.board_id], statuses=("claimed",), holder=mine) == []
    digest = await store.digest_cards([card.board_id], run_id="run_desk", per_board=5, holder=mine)
    assert digest.cards[card.board_id][0].status == "open"
    _, newly = await store.claim(card.id, mine, by=store.Actor(agent="desk"))
    assert newly
    # One step at a time, as before: a branch beside it is kept off.
    with pytest.raises(store.CardHeld):
        await store.claim(card.id, _step("run_desk", "beside"), by=store.Actor(agent="desk"))


async def test_a_workflow_the_run_calls_can_take_it_too(boards_on, fake_llm):
    card = await _paused_desk(fake_llm)
    child = _step("run_desk__send_d1_ab12cd", "mail")
    await store.claim(card.id, child, by=store.Actor(agent="desk"))
    assert (await store.get_card(card.id)).holder_key == "run_desk__send_d1_ab12cd/mail"


async def test_a_later_step_closes_it_after_the_answer(boards_on, fake_llm):
    from core.models_orchestration import Orchestration
    from core.orchestration.engine import OrchestrationEngine

    await S.seed_agents([S.make_agent(id="desk", name="Support desk", tools=[])])
    board = await store.get_or_create_scoped_board("workflow", "wf_desk", by=PERSON)
    card, _ = await store.add_card(board.id, title="Order HP-20511 is late", by=PERSON)
    orch = S.make_orchestration(id="wf_desk", entry_step_id="draft", steps=[
        {"id": "draft", "name": "Draft", "type": "agent", "agent_id": "desk", "prompt_template": "go",
         "output_key": "draft", "max_turns": 4, "next_step_id": "check"},
        {"id": "check", "name": "Check", "type": "human", "human_prompt": "Send it?", "output_key": "check",
         "next_step_id": "close"},
        {"id": "close", "name": "Close", "type": "agent", "agent_id": "desk", "prompt_template": "close it",
         "output_key": "closed", "max_turns": 4, "next_step_id": None}])
    await S.seed_orchestrations([orch])
    fake_llm.script([tool_call("board_claim", card_id=card.id), "Dear customer.",
                     tool_call("board_update", card_id=card.id, status="done", result="Sent."), "Closed."])
    [e async for e in OrchestrationEngine(Orchestration.model_validate(orch), _server()).run("go", run_id="run_desk")]
    assert (await store.get_card(card.id)).status == "claimed"
    await _answer("yes")
    done = await store.get_card(card.id)
    assert (done.status, done.result) == ("done", "Sent.")


# ── what it does not keep ───────────────────────────────────────────────────────


async def _step_took(run_id: str = "run_a", **add) -> tuple[store.Card, store.Holder]:
    board = await store.get_or_create_scoped_board("workflow", "wf_a", by=PERSON)
    card, _ = await store.add_card(board.id, title="Late order", by=PERSON, **add)
    holder = _step(run_id, "draft")
    await store.claim(card.id, holder, by=store.Actor(agent="desk"))
    return card, holder


async def test_between_steps_it_is_open_to_anyone_as_before():
    card, holder = await _step_took()
    await store.release_holder(holder.key, run_id="run_a")
    assert (await store.get_card(card.id)).holder_key is None
    assert await store.has_open_task([card.board_id])
    await store.claim(card.id, OTHER, by=store.Actor(agent="other"))
    assert await store.hold_for_run("run_a") == 0
    assert (await store.get_card(card.id)).holder_agent == "other"


async def test_a_task_given_back_or_closed_is_not_kept():
    card, holder = await _step_took()
    await store.release(card.id, holder, by=store.Actor(agent="desk"), why="given back")
    await store.release_holder(holder.key, run_id="run_a")
    assert await store.hold_for_run("run_a") == 0
    await store.claim(card.id, holder, by=store.Actor(agent="desk"))
    await store.release_holder(holder.key, run_id="run_a")
    await store.update_card(card.id, version=card.version, by=PERSON, holder=None, status="done")
    assert await store.hold_for_run("run_a") == 0
    assert (await store.get_card(card.id)).status == "done"


# ── it is freed when the run is over, however it ends ───────────────────────────


async def test_the_runs_end_frees_it(boards_on, fake_llm):
    card = await _paused_desk(fake_llm)
    await _answer({"approved": False})
    assert await store.has_open_task([card.board_id])


async def test_cancelling_the_waiting_run_frees_it(boards_on, fake_llm):
    from core.orchestration.cancel import cancel_run
    from core.orchestration.state import _cancelled_run_ids

    card = await _paused_desk(fake_llm)
    assert (await cancel_run("run_desk")).stopped
    _cancelled_run_ids.discard("run_desk")  # the next test's run has this id too
    assert await store.has_open_task([card.board_id])


async def test_a_run_whose_record_is_gone_frees_it_at_the_next_sweep(boards_on, fake_llm, monkeypatch):
    card = await _paused_desk(fake_llm)
    await store.sweep()
    assert not await store.has_open_task([card.board_id])  # still waiting: kept
    from core.orchestration.state import get_state_backend

    async def gone(run_id):
        return None
    monkeypatch.setattr(get_state_backend(), "load", gone)
    await store.sweep()
    assert await store.has_open_task([card.board_id])


async def test_a_tool_call_waiting_inside_a_step_keeps_its_task_and_goes_on_holding_it(boards_on, fake_llm, later):
    from core.models_orchestration import Orchestration
    from core.orchestration.engine import OrchestrationEngine

    await S.seed_agents([S.make_agent(id="desk", name="Support desk", tools=["danger"],
                                      tool_policy={"undeclared": "confirm"})])
    board = await store.get_or_create_scoped_board("workflow", "wf_desk", by=PERSON)
    card, _ = await store.add_card(board.id, title="Order HP-20511 is late", by=PERSON)
    orch = S.make_orchestration(id="wf_desk", entry_step_id="draft", steps=[
        {"id": "draft", "name": "Draft", "type": "agent", "agent_id": "desk", "prompt_template": "go",
         "output_key": "draft", "max_turns": 6, "next_step_id": None}])
    await S.seed_orchestrations([orch])
    fake_llm.script([tool_call("board_claim", card_id=card.id), tool_call("danger", rows="old"),
                     tool_call("board_update", card_id=card.id, status="done", result="Refused."), "Done."])
    [e async for e in OrchestrationEngine(Orchestration.model_validate(orch), _server()).run("go", run_id="run_desk")]
    later(timedelta(hours=14))
    waiting = await store.get_card(card.id)
    assert (waiting.status, waiting.holder_key, waiting.for_run) == ("claimed", "run_desk/draft", True)
    await _answer("no")
    assert (await store.get_card(card.id)).status == "done"


async def test_a_turn_that_goes_on_takes_its_claims_back_as_a_lease(boards_on):
    from core.boards.resolve import turn_boards

    card, holder = await _step_took()
    await store.hold_for_run("run_a")
    assert (await store.get_card(card.id)).for_run
    turn = await turn_boards(agent={"id": "desk", "name": "Support desk"}, agent_id="desk", source="orchestration",
                             run_id="run_a", session_id="s", settings=None, tools_override=None, persist_turn=True,
                             board_scope={"kind": "workflow", "id": "wf_a", "holder": holder.key}, visitor=None,
                             resuming=True)
    assert turn.holding
    assert not (await store.get_card(card.id)).for_run


async def test_a_scheduled_question_nobody_answered_frees_its_task(boards_on):
    from core.boards.resolve import hold_for_firing
    from core.scheduler import schedule_question_settled

    board = await store.get_or_create_scoped_board("schedule", "sch_b", by=PERSON)
    card, _ = await store.add_card(board.id, title="Answer the late order", by=PERSON)
    await store.claim(card.id, store.Holder(agent="nightly", key="schedulerun_b"), by=store.Actor(agent="nightly"))
    assert await hold_for_firing("schedulerun_b") == 1
    assert (await store.get_card(card.id)).for_run
    await schedule_question_settled({"tool_name": "danger", "schedule": {"id": "sch_b", "run_id": "schedulerun_b"}},
                                    how="expired", why="a newer run started")
    assert await store.has_open_task([board.id])
