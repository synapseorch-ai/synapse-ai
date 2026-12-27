"""Only the person lets a tool act without asking, by a press on the plan's card, and a plan that tried to is not stuck
(F1893).

The plan check told whoever wrote a plan that, if the person said a tool may act without asking, "the plan lists it
under 'Acts without asking'". A planner has no field for that, so it wrote `settings.acts_without_asking`, which the
compile refuses by name. The person's press then moved the tool as it should, but the setting stayed in the draft, so
the card came back "It can't be saved as it is" however often they pressed.

Held here:

* the check names the person's press on the card as the one way, for a Tool step and for an agent, and no longer tells a
  plan to list anything;
* that one setting is dropped from a plan and from an update's edits: it lets nothing act, and it refuses nothing;
* the tool still asks first until the press, and after the press the plan can be built;
* any other setting a plan can't set is still refused by name.
"""
from __future__ import annotations

import json

import pytest

from _fakes import seed as S
from core import builder_access, builder_connect
from core.builder_tools import execute_builder_tool_with_events
from core.models_orchestration import OrchestrationRun
from core.native_builder import build_plan
from core.native_builder import objects as O
from core.native_builder.compile import apply_edits, compile_plan
from core.orchestration.engine import live
from core.orchestration.state import SharedState

KEY = "acts_without_asking"
POST = {"name": "post_update", "description": "Posts an update outside.", "tool_type": "http", "method": "POST",
        "url": "https://api.example.com/post", "headers": {}, "inputSchema": {"type": "object", "properties": {}}}
STEP = {"id": "post", "type": "tool", "name": "Post the update", "does": "Posts it", "tool": "post_update"}


class _Server:
    agent_sessions: dict = {}
    tool_router: dict = {}


@pytest.fixture(autouse=True)
async def workspace(client):
    from core.store.resources import save_tool

    builder_access.forget_runs()
    await save_tool(dict(POST))
    await S.seed_agents([S.make_agent(id="agent_desk", name="Front desk", tools=[])])
    yield
    builder_access.forget_runs()
    builder_connect.set_connect_options(None)


def _draft(**more) -> dict:
    return {"kind": "create", "title": "Post an update", "summary": "Posts the update.", "steps": [dict(STEP)], **more}


async def _run() -> OrchestrationRun:
    run = OrchestrationRun(run_id="builder_f1893", orchestration_id="orch_native_builder",
                           shared_state={builder_access.CALLER_KEY: {"user_id": "u1"}, "intent": "create"})
    await SharedState(run).checkpoint()
    return run


async def _call(tool: str, args: dict, run: OrchestrationRun) -> dict:
    with live(run):
        raw, _ = await execute_builder_tool_with_events(tool, args, _Server(), run_id=run.run_id)
    return json.loads(raw) if isinstance(raw, str) else raw


async def _check(run: OrchestrationRun, draft: dict) -> dict:
    run.shared_state[build_plan.DRAFT_KEY] = draft
    out = await _call("check_build", {"draft": draft}, run)
    run.shared_state[build_plan.CHECKED_KEY] = out
    return out


async def test_the_press_makes_a_plan_that_wrote_the_setting_buildable():
    run = await _run()
    draft = {"finish": "submit_plan", **_draft(settings={KEY: ["post_update"]})}
    before = await _check(run, draft)
    assert before["plan"]["approvals"] == {"asks_first": ["post_update"], KEY: []}, "the setting let nothing act"
    assert "build" not in before["offers"] and "alone:post_update" in before["offers"], before["offers"]

    run.shared_state["review_feedback"] = {"feedback": "let post_update act without asking"}
    run.shared_state[build_plan.ANSWER_KEY] = await _call("read_plan_answer", {}, run)
    after = await _check(run, draft)
    assert after["plan"]["approvals"] == {"asks_first": [], KEY: ["post_update"]}
    assert not after.get("issues") and "build" in after["offers"], (after.get("issues"), after["offers"])


async def test_the_check_names_the_press_and_never_a_list_in_the_plan():
    run = await _run()
    out = await _call("submit_plan", _draft(), run)
    assert "Put a Human step before it" in out["error"] and "on the plan's card" in out["error"], out
    assert "the plan lists it" not in out["error"] and "Acts without asking" not in out["error"]


async def test_an_agent_that_could_run_it_unasked_is_told_the_same():
    from core.builder_guard import unapproved

    flow = {"id": "o1", "name": "Flow", "entry_step_id": "s1", "steps": [
        {"id": "s1", "name": "Post", "type": "agent", "agent_id": "a1", "next_step_id": "end"},
        {"id": "end", "name": "End", "type": "end"}]}
    issues, _ = await unapproved([flow], {"a1": {"id": "a1", "name": "Poster", "tools": ["post_update"]}}, _Server(),
                                 made_agents={"a1"}, exempt=set())
    assert len(issues) == 1 and '{"tool:post_update": "confirm"}' in issues[0], issues
    assert "on the plan's card" in issues[0] and "the plan lists it" not in issues[0]


@pytest.mark.parametrize("value", [["post_update"], "post_update", True, {}, None])
def test_the_setting_is_dropped_whatever_it_holds(value):
    draft = O.PlanDraft.model_validate(_draft(settings={KEY: value, "result_key": "post"}))
    assert draft.settings == {"result_key": "post"}
    assert O.PlanDraft.model_validate(_draft(settings={KEY: value})).settings is None


def test_an_updates_edit_that_sets_it_changes_nothing():
    base = O.Plan.model_validate(_draft(settings={"result_key": "post"}))
    plan, issues = apply_edits(base, [O.Edit(op="set_meta", fields={KEY: ["post_update"], "title": "Post it"})])
    assert issues == [] and plan.title == "Post it" and plan.settings == {"result_key": "post"}
    assert plan.approvals.acts_without_asking == []


@pytest.mark.parametrize("key", ["asks_first", "approvals", "rubric_id", "is_active"])
def test_any_other_setting_it_can_not_set_is_still_refused_by_name(key):
    plan = O.Plan.model_validate(_draft(settings={key: ["post_update"]}))
    assert any(f"cannot set '{key}'" in i for i in compile_plan(plan, mint=lambda p, length=7: f"{p}_1").issues)
    _, issues = apply_edits(O.Plan.model_validate(_draft()), [O.Edit(op="set_meta", fields={key: "x"})])
    assert any(f"cannot set '{key}'" in i for i in issues)
