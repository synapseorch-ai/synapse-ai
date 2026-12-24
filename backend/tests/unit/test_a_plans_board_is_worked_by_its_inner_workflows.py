"""A board a plan names is given to every workflow the build makes, not only its main one (F1873).

A turn's board tools come only from a board's access list: the agent's own entry, or the workflow its step runs in.
An inner workflow runs as its own run, under its own workflow id, so a board given to the main workflow alone left
the inner workflow's agents without one: asked to mark the lead's card done after the follow-up, the agent had no
board tool to do it with, and the card stayed open after the run completed.
"""
from __future__ import annotations

import pytest

from _fakes.knowledge_env import use_saved_settings
from core.product_tools.errors import ToolRefusal
from core.store import boards as store

from tests.unit.test_a_build_is_saved_in_code import (  # noqa: F401 — the build's fixtures and helpers
    CHECK, TELL, WRITER, _call, _plan, _reviewed, _workspace, _yes, workspace)

PROMPTS = {"Warning writer": "You write short, calm delay warnings."}
INNER = {"title": "Gather the wind", "does": "Reads the wind", "steps": [CHECK]}
RUN_INNER = {"id": "gather", "type": "workflow", "name": "Gather", "does": "Runs the inner one",
             "workflow": "Gather the wind"}
TELL = {**TELL, "prompt": "Draft a short delay warning from {state.gather}."}


@pytest.fixture
async def boards_on(monkeypatch):
    use_saved_settings(monkeypatch)
    from core.routes.settings import save_settings

    await save_settings({"boards_enabled": True})


async def _access(name: str) -> set[tuple[str, str, str]]:
    [board] = [b for b in await store.list_boards("shared") if b.name == name]
    return {(a.principal_kind, a.principal_id, a.access) for a in await store.list_access(board.id)}


async def test_the_inner_workflow_is_given_the_board_to_work_too(client, boards_on):
    run, _ = await _reviewed(_plan(RUN_INNER, TELL, agents=[WRITER], inner_workflows=[INNER],
                                   boards=[{"name": "Sales Analysis"}]), prompts=PROMPTS)
    await _yes(run)
    out, _ = await _call("save_build", {}, run)
    assert out["outcome"] == "saved", out
    _, flows, _ = await _workspace()
    assert await _access("Sales Analysis") == {("workflow", flows["Rotterdam wind warning"]["id"], "work"),
                                               ("workflow", flows["Gather the wind"]["id"], "work")}


async def test_a_board_already_here_is_given_to_both_and_keeps_its_other_entries(client, boards_on):
    board = await store.create_shared_board("Shipment delays")
    await store.set_access(board.id, [("agent", "agent_desk", "add")])
    post = {**TELL, "does": "Posts the warning on the Shipment delays board"}
    run, _ = await _reviewed(_plan(RUN_INNER, post, agents=[WRITER], inner_workflows=[INNER]), prompts=PROMPTS)
    await _yes(run)
    out, _ = await _call("save_build", {}, run)
    assert out["outcome"] == "saved", out
    _, flows, _ = await _workspace()
    assert await _access("Shipment delays") == {("agent", "agent_desk", "add"),
                                                ("workflow", flows["Rotterdam wind warning"]["id"], "work"),
                                                ("workflow", flows["Gather the wind"]["id"], "work")}


async def test_a_save_that_stops_takes_back_the_inner_workflows_access_too(client, boards_on, monkeypatch):
    from core.product_tools import registry

    board = await store.create_shared_board("Shipment delays")
    await store.set_access(board.id, [("agent", "agent_desk", "add")])
    real = registry.invoke

    async def refuses_schedules(name, *a, **k):
        if name == "create_schedule":
            raise ToolRefusal("Your plan has no room for another schedule.")
        return await real(name, *a, **k)

    monkeypatch.setattr(registry, "invoke", refuses_schedules)
    post = {**TELL, "does": "Posts the warning on the Shipment delays board"}
    run, _ = await _reviewed(_plan(RUN_INNER, post, agents=[WRITER], inner_workflows=[INNER],
                                   schedule={"cron": "0 8 * * *", "says": "daily at 8"}), prompts=PROMPTS)
    await _yes(run)
    out, _ = await _call("save_build", {}, run)
    assert out["outcome"] == "stopped", out
    assert await _access("Shipment delays") == {("agent", "agent_desk", "add")}


def test_each_workflow_is_given_the_board_after_it_is_made():
    """The access call names a workflow that exists: every create comes before the first give."""
    from core.native_builder import objects as O
    from core.native_builder.build_save import save_calls

    plan = O.Plan.from_draft(_plan(RUN_INNER, TELL, agents=[WRITER], inner_workflows=[INNER],
                                   boards=[{"name": "Sales Analysis"}]))
    calls = save_calls(plan, {}, {})
    tools = [c["tool"] for c in calls]
    gives = [i for i, t in enumerate(tools) if t == "give_board_access"]
    made = [i for i, t in enumerate(tools) if t == "create_orchestration"]
    assert len(gives) == 2 and len(made) == 2 and max(made) < min(gives), tools
    assert {calls[i]["args"]["id"] for i in gives} == {calls[i]["makes"] for i in made}
    assert {calls[i]["args"]["access"] for i in gives} == {"work"}
