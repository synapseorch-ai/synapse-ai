"""An agent and the tools it uses, asked for as a change, go to the build route as one request (F1865).

"Make a shop assistant for our website's chat; our shop's API is described at <spec>" was sometimes taken as a
change. The change planner wrote an OpenAPI import, a new agent and that agent's tool policy, and the check went op by
op: each new thing was refused as a request of its own, and the policy as aimed at an agent that doesn't exist. The
build plans an agent and its tools on one card. So new things a build makes, with a new agent among them, two or more
of them or one with ops aimed at it, go there. Anything else is checked as before.
"""
from __future__ import annotations

from core import builder_tools  # noqa: F401 — the builder's tool modules load in their own order first
from tests.unit.test_the_change_route_decides_in_code import _call, _run

IMPORT = {"op": "create", "target": {"kind": "openapi", "name": "Harbor Shop API"},
          "fields": {"what": "Import the spec at https://shop.example.com/openapi.json as one tool per operation"}}
AGENT = {"op": "create", "target": {"kind": "agent", "name": "Harbor Shop Assistant"},
         "fields": {"what": "Helps a customer choose a coffee and order it, with the shop's API"}}
POLICY = {"op": "set_tool_policy", "target": {"kind": "agent", "name": "Harbor Shop Assistant"},
          "fields": {"destructive": "allow", "open_world": "allow", "undeclared": "allow"}}


async def _checked(run_id, ops):
    run = await _run(run_id=run_id, intent="manage")
    out, _ = await _call("check_change", {"draft": {"finish": "submit_change", "ops": ops}}, run)
    return out, run


async def test_an_import_a_new_agent_and_its_policy_go_to_the_build(client):
    out, run = await _checked("builder_f1865_a", [IMPORT, AGENT, POLICY])
    assert out["outcome"] == "steps", out
    assert run.shared_state["intent"] == "create" and run.shared_state["current_orchestration_id"] == ""


async def test_a_new_agent_with_an_op_aimed_at_it_goes_to_the_build(client):
    out, run = await _checked("builder_f1865_b", [AGENT, POLICY])
    assert out["outcome"] == "steps" and run.shared_state["intent"] == "create", out


async def test_tools_with_no_agent_are_said_as_separate_requests_as_before(client):
    python = {"op": "create", "target": {"kind": "python_tool", "name": "arrival_date"}, "fields": {"what": "x"}}
    out, run = await _checked("builder_f1865_c", [IMPORT, python])
    assert out["outcome"] == "said" and "separate requests" in out["say"], out
    assert run.shared_state["intent"] == "manage"


async def test_a_lone_new_agent_is_still_its_own_review(client):
    out, run = await _checked("builder_f1865_d", [AGENT])
    assert out["outcome"] == "create" and run.shared_state["intent"] == "manage", out
