"""A workflow's steps are changed with a plan, and the planner is told so when it goes the other way (F1806).

Changing a saved workflow's steps takes two moves: `edit_steps` hands the request over with the workflow's id, then
the workflow is read and the planner writes its update. The planner could get both wrong with nothing to correct it.
An update sent before the hand-over was told to plan a new workflow. `edit_steps` sent again once the workflow was
read handed it over once more, with no word of why, until the run stopped with "Nothing was built or changed".

Now an update with no workflow open is told how to open one, and `edit_steps` on the workflow already open goes back
to the planner, which is told to send the update.
"""
from __future__ import annotations

import json

import pytest

from core import builder_access
from core.builder_tools import execute_builder_tool_with_events
from core.models_orchestration import OrchestrationRun
from core.orchestration.engine import live
from core.orchestration.state import SharedState

SEND = {"name": "send_email", "description": "Send one email.", "tool_type": "http", "method": "POST",
        "url": "https://mail.example.com/send", "headers": {},
        "inputSchema": {"type": "object", "properties": {"to": {"type": "string"}, "text": {"type": "string"}}}}
LIST = {"name": "list_quotes", "description": "Every open quote.", "tool_type": "http", "method": "GET",
        "url": "https://quotes.example.com/open", "headers": {}, "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "properties": {}}}

#: Quotes read, a person's yes, then a Loop whose body is a Tool step: the shape the change was refused on.
FLOW = {"id": "orch_quotes", "name": "Quote follow-up", "description": "", "entry_step_id": "quotes", "steps": [
    {"id": "quotes", "name": "Read the quotes", "type": "tool", "forced_tool": "list_quotes", "output_key": "quotes",
     "next_step_id": "approve"},
    {"id": "approve", "name": "Approve the emails", "type": "human", "human_prompt": "Send these?",
     "output_key": "approve", "next_step_id": "each"},
    {"id": "each", "name": "Each email", "type": "loop", "loop_over": "state.quotes", "loop_step_ids": ["send"],
     "next_step_id": "done"},
    {"id": "send", "name": "Send the email", "type": "tool", "forced_tool": "send_email", "output_key": "send"},
    {"id": "done", "name": "End", "type": "end"}]}

EDIT_STEPS = {"op": "edit_steps", "target": {"kind": "workflow", "id": "orch_quotes", "name": "Quote follow-up"},
              "fields": {"what": "send exactly the text that was approved"}}
UPDATE = {"kind": "update", "title": "Quote follow-up", "summary": "Sends the text that was approved.", "edits": [
    {"op": "update_step", "step_id": "send", "fields": {"config": {"tool_arguments": {
        "to": "{{ state.loop_item.to }}", "text": "{{ state.loop_item.text }}"}}}}]}


class _Server:
    agent_sessions: dict = {}
    tool_router: dict = {}


@pytest.fixture(autouse=True)
async def workspace():
    from core.store.resources import save_orchestration, save_tool

    builder_access.forget_runs()
    await save_tool(dict(SEND))
    await save_tool(dict(LIST))
    await save_orchestration(json.loads(json.dumps(FLOW)))
    yield
    builder_access.forget_runs()


async def _run(**state):
    run = OrchestrationRun(run_id="builder_f1806", orchestration_id="orch_native_builder",
                           shared_state={builder_access.CALLER_KEY: {"user_id": "u1"}, **state})
    await SharedState(run).checkpoint()
    return run


async def _call(tool, args, run):
    with live(run):
        raw, _ = await execute_builder_tool_with_events(tool, args, _Server(), run_id=run.run_id)
    return json.loads(raw)


async def _handed_over(run):
    """The hand-over as the builder's own steps make it: the change checked, then the workflow read into state."""
    sent = await _call("submit_change", {"ops": [EDIT_STEPS]}, run)
    assert "error" not in sent, sent
    out = await _call("check_change", {"draft": sent}, run)
    assert out["outcome"] == "steps", out
    read = await _call("get_orchestration", {"orch_id": run.shared_state["current_orchestration_id"]}, run)
    run.shared_state["existing_orch"] = json.dumps(read)
    return run


async def test_a_handed_over_workflow_is_there_for_the_planner_and_its_update_is_taken(client):
    run = await _handed_over(await _run(intent="manage"))
    context = await _call("read_plan_context", {}, run)
    assert [s["id"] for s in context["workflow"]["plan"]["steps"]][:4] == ["quotes", "approve", "each", "send"]
    sent = await _call("submit_plan", UPDATE, run)
    assert "error" not in sent, sent


async def test_edit_steps_on_the_workflow_already_open_goes_back_to_the_planner(client):
    run = await _handed_over(await _run(intent="manage"))
    again = await _call("submit_change", {"ops": [EDIT_STEPS]}, run)
    assert "finish" not in again, "it would hand the same workflow over again"
    assert "submit_plan" in again["error"] and "kind update" in again["error"]
    assert "Quote follow-up" in again["error"]


async def test_the_open_workflow_is_known_by_its_name_too(client):
    run = await _handed_over(await _run(intent="manage"))
    again = await _call("submit_change", {"ops": [{**EDIT_STEPS, "target": {"kind": "workflow",
                                                                           "name": "quote follow-up"}}]}, run)
    assert "kind update" in again.get("error", ""), again


async def test_another_workflow_is_still_handed_over(client):
    from core.store.resources import save_orchestration

    await save_orchestration({**json.loads(json.dumps(FLOW)), "id": "orch_late", "name": "Late invoices"})
    run = await _handed_over(await _run(intent="manage"))
    sent = await _call("submit_change", {"ops": [{**EDIT_STEPS, "target": {
        "kind": "workflow", "id": "orch_late", "name": "Late invoices"}}]}, run)
    assert sent.get("finish") == "submit_change", sent
    out = await _call("check_change", {"draft": sent}, run)
    assert out["outcome"] == "steps" and out["workflow"]["id"] == "orch_late"


async def test_an_update_with_no_workflow_open_is_told_how_to_open_it(client):
    run = await _run(intent="manage")
    sent = await _call("submit_plan", UPDATE, run)
    assert "edit_steps" in sent["error"] and "submit_change" in sent["error"], sent
    assert "kind create" in sent["error"], "something new is still planned as new"


async def test_an_open_workflow_with_no_steps_is_planned_as_new_not_opened_again(client):
    """Its update and its hand-over are told the same thing, so the planner is never sent from one to the other."""
    from core.store.resources import save_orchestration

    empty = {"id": "orch_empty", "name": "Empty one", "description": "", "entry_step_id": "", "steps": []}
    await save_orchestration(dict(empty))
    run = await _run(intent="update", existing_orch=json.dumps(empty), current_orchestration_id="orch_empty")
    again = await _call("submit_change", {"ops": [{**EDIT_STEPS, "target": {"kind": "workflow",
                                                                           "id": "orch_empty"}}]}, run)
    sent = await _call("submit_plan", {**UPDATE, "title": "Empty one"}, run)
    for said in (again, sent):
        assert "kind create" in said["error"], said
        assert "submit_change" not in said["error"], said


async def test_the_open_workflow_beside_another_change_goes_back_too(client):
    run = await _handed_over(await _run(intent="manage"))
    again = await _call("submit_change", {"ops": [EDIT_STEPS, {
        "op": "run_workflow", "target": {"kind": "workflow", "id": "orch_quotes"}, "fields": {"message": "go"}}]}, run)
    assert "kind update" in again.get("error", ""), again


async def test_any_other_change_to_the_open_workflow_is_still_a_change(client):
    run = await _handed_over(await _run(intent="manage"))
    sent = await _call("submit_change", {"ops": [{
        "op": "run_workflow", "target": {"kind": "workflow", "id": "orch_quotes"}, "fields": {"message": "go"}}]}, run)
    assert sent.get("finish") == "submit_change", sent
