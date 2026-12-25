"""A plan with no steps, when nothing in it needs a workflow, is told to finish with submit_change (F1882).

A plan with no steps is refused: a new workflow needs at least one. When the ask was one new tool, or a change to an
agent already here, the planner sometimes sends it as a plan with no steps, and that refusal alone left it with
nothing to do but write the same plan again or guess. Now, when nothing in the plan needs a workflow, the refusal
says what to send instead: the change, through submit_change, with the real op shapes (a new Python tool is one
`create` op whose `what` says what it works out; a change to an agent names it by id).

A plan that does need a workflow keeps the refusal as it was: one with a schedule, a start, inner workflows, run
caps, an eval, workflow settings, an MCP server to plan on, a part to run once after the build, or a new agent with
other new things (the change route sends that back to submit_plan as one build, F1876, so pointing it to
submit_change would send the planner round in a circle). So does a team or a workflow-running agent of its own.
"""
from __future__ import annotations

import json
import re

import pytest

from core.native_builder import change_ops as C
from core.native_builder import objects as O

NO_STEPS = "steps: a new workflow needs at least one step"
INVENTORY = O.Inventory(agents={"agent_harbor": "Harbor & Pine shop assistant"}, tools={"get_datetime"})


def _plan(**parts) -> dict:
    return {"kind": "create", "title": "order_arrival", "summary": "Works out when an order arrives.",
            "steps": [], **parts}


def _said(**parts) -> str:
    plan, errors = O.read(_plan(**parts))
    assert plan is not None, errors
    errors, _ = O.check_structure(plan, INVENTORY)
    [said] = [e for e in errors if e.startswith("steps:")]
    return said


def _ops_in(text: str) -> list[dict]:
    """Each op the words show, written out as JSON between backticks."""
    out = []
    for chunk in re.findall(r"`(\{.*?\})`", text):
        value = json.loads(chunk)
        if isinstance(value, dict) and "op" in value:
            out.append(value)
    return out


AGENT = {"name": "Arrival helper", "purpose": "Says when an order arrives."}


class TestNothingNeedsAWorkflow:
    @pytest.mark.parametrize("parts", [
        {},
        {"asked": [{"part": "a Python tool that says when an order arrives", "how": "plan"}]},
        {"reuse_agents": ["agent_harbor"]},
        {"agents": [AGENT]},
        {"agents": [{**AGENT, "type": "browser"}]},
        {"apis": [{"name": "Harbor & Pine orders", "spec": "specs/orders.json"}]},
    ], ids=["empty", "asked-only", "an-agent-here", "one-new-agent", "one-browser-agent", "an-api"])
    def test_the_refusal_says_to_send_it_with_submit_change(self, parts):
        said = _said(**parts)
        assert said.startswith(NO_STEPS)
        assert "submit_change" in said and "python_tool" in said

    def test_the_ops_it_shows_are_ones_the_change_check_takes(self):
        ops = _ops_in(_said())
        assert {o["op"] for o in ops} >= {"create", "set_agent_tools"}
        for op in ops:
            assert C.issues(op["op"], op.get("target") or {}, op.get("fields") or {}) == [], op

    def test_it_names_a_new_python_tool_by_its_kind_and_what_it_does(self):
        [create] = [o for o in _ops_in(_said()) if o["op"] == "create"]
        assert create["target"]["kind"] == "python_tool" and "python_tool" in C.TARGET_KINDS
        assert set(create["fields"]) == {"what"}

    def test_it_names_the_asked_list_the_change_needs(self):
        said = _said()
        assert "`asked`" in said
        [shape] = [json.loads(c) for c in re.findall(r"`(\{.*?\})`", said) if '"part"' in c]
        assert set(shape) == {"part", "ops"}

    def test_submit_change_is_a_tool_the_planner_has(self):
        from pathlib import Path

        planner = Path(O.__file__).with_name("agents") / "planner.json"
        assert "submit_change" in json.loads(planner.read_text())["tools"]


class TestAWorkflowIsStillRefusedAsBefore:
    @pytest.mark.parametrize("parts", [
        {"schedule": {"cron": "0 9 * * 1", "says": "Mondays at 9"}},
        {"asked_start": {"said": "every Monday at 9", "made": "schedule"}},
        {"inner_workflows": [{"title": "Inner", "does": "x", "steps": [
            {"id": "i", "type": "print", "name": "I", "does": "x"}]}]},
        {"caps": {"dollars": 1}},
        {"eval": {"name": "Right date", "criteria": [{"name": "Right date", "weight": 1, "guidance": "the date is right"}]}},
        {"settings": {"result_key": "arrival"}},
        {"mcp_servers": [{"name": "Orders", "url": "https://mcp.example.com/orders"}]},
        {"asked": [{"part": "run it once on today's orders", "how": "run_once", "message": "today's orders"}]},
        {"agents": [AGENT, {**AGENT, "name": "Second helper"}]},
        {"agents": [AGENT], "apis": [{"name": "Harbor & Pine orders", "spec": "specs/orders.json"}]},
        {"agents": [{**AGENT, "knowledge": ["Shipping FAQ"]}], "knowledge": [{"name": "Shipping FAQ"}]},
        {"agents": [AGENT], "boards": [{"name": "Orders"}]},
        {"agents": [{**AGENT, "type": "team", "members": ["agent_harbor"]}]},
        {"agents": [{**AGENT, "type": "orchestrator"}]},
    ], ids=["schedule", "a-start", "inner-workflows", "caps", "eval", "settings", "mcp-server", "run-once",
            "two-new-agents", "agent-and-api", "agent-and-knowledge", "agent-and-board", "team", "orchestrator"])
    def test_the_refusal_is_the_one_it_was(self, parts):
        plan, errors = O.read(_plan(**parts))
        assert plan is not None, errors
        errors, _ = O.check_structure(plan, INVENTORY)
        assert NO_STEPS in errors, errors
        assert not any("submit_change" in e for e in errors), errors

    def test_a_plan_with_steps_never_hears_it(self):
        plan, _ = O.read(_plan(steps=[{"id": "a", "type": "print", "name": "A", "does": "x"}]))
        errors, _ = O.check_structure(plan, INVENTORY)
        assert not any(e.startswith("steps:") or "submit_change" in e for e in errors), errors

    def test_an_update_with_no_changes_is_said_as_before(self):
        plan, _ = O.read(_plan(kind="update"))
        errors, _ = O.check_structure(plan, INVENTORY)
        assert "edits: an update names at least one change" in errors
        assert not any("submit_change" in e for e in errors), errors
