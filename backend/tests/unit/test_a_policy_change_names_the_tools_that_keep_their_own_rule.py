"""
A tool-policy change says which tools keep their own rule (F1862).

`tool_policy.decide` reads a tool's own `tool:<name>` rule before its category's. So a change that sets every
category to "allow" still leaves a tool whose own rule is "confirm" asking first. The planner's words for that change
("use all its tools without asking") read as covering every tool, and the card listed only the categories. Now the
check names each tool whose own rule stays ahead of the change, on the review line and for the card, and a change
that names those tools itself says nothing extra.
"""
from __future__ import annotations

import json

import pytest

from core import builder_access
from core.builder_tools import execute_builder_tool_with_events
from core.models_orchestration import OrchestrationRun
from core.native_builder import change_ops as C
from core.orchestration.engine import live
from core.orchestration.state import SharedState
from core.product_tools import confirm, hooks
from core.product_tools.roles import Role

ALL_ALLOWED = {"destructive": "allow", "open_world": "allow", "undeclared": "allow"}


def test_a_category_change_lists_each_own_rule_that_decides_otherwise():
    policy = {**ALL_ALLOWED, "tool:create_order": "confirm", "tool:get_order": "check", "tool:wipe": "deny",
              "tool:search": "allow", "tool:refund": "check_deny"}
    assert C.kept_own_rules(ALL_ALLOWED, policy) == {
        "create_order": "confirm", "get_order": "confirm", "refund": "deny", "wipe": "deny"}


def test_a_stricter_category_lists_a_tool_left_acting_on_its_own():
    policy = {"destructive": "confirm", "tool:delete_rows": "allow", "tool:send": "confirm"}
    assert C.kept_own_rules({"destructive": "confirm"}, policy) == {"delete_rows": "allow"}


def test_rules_the_change_names_itself_or_no_category_change_say_nothing():
    policy = {**ALL_ALLOWED, "tool:create_order": "allow"}
    assert C.kept_own_rules({"open_world": "allow", "tools": {"create_order": "allow"}}, policy) == {}
    assert C.kept_own_rules({"tools": {"send": "confirm"}}, {"tool:send": "confirm", "tool:x": "confirm"}) == {}


def test_the_words_name_every_kept_tool_by_what_it_still_does():
    assert C.kept_own_words({"a": "confirm", "b": "confirm", "c": "deny", "d": "allow"}) == (
        "still asks first before `a`, `b`; still never uses `c`; still uses `d` without asking "
        "(each tool's own rule comes first)")
    assert C.kept_own_words({}) == ""


class _Server:
    agent_sessions: dict = {}
    tool_router: dict = {}


@pytest.fixture(autouse=True)
def fresh():
    confirm.set_claim_store(None)
    builder_access.forget_runs()

    async def source(user_id):
        return Role.OWNER

    hooks.set_role_source(source)
    yield
    hooks.set_role_source(None)
    builder_access.forget_runs()


async def _checked(ops):
    run = OrchestrationRun(run_id="builder_policy", orchestration_id="orch_native_builder",
                           shared_state={builder_access.CALLER_KEY: {"user_id": "u1"}})
    await SharedState(run).checkpoint()
    with live(run):
        raw, _ = await execute_builder_tool_with_events(
            "check_change", {"draft": {"finish": "submit_change", "ops": ops}}, _Server(), run_id=run.run_id)
    out = json.loads(raw)
    assert out["outcome"] == "review", out
    return out["ops"]


async def _agent(**kw):
    from core.store.resources import save_agent
    from tests._fakes.seed import make_agent

    agent = make_agent(**kw)
    await save_agent(agent)
    return agent


async def test_the_review_names_the_tools_that_still_ask_first(client):
    agent = await _agent(name="Shop desk", tools=["create_order", "get_order"],
                         tool_policy={"tool:create_order": "confirm", "tool:get_order": "check"})
    [op] = await _checked([{"op": "set_tool_policy", "target": {"kind": "agent", "id": agent["id"]},
                            "fields": dict(ALL_ALLOWED)}])
    assert op["status"] == "ready", op
    assert op["kept_own"] == {"create_order": "confirm", "get_order": "confirm"}
    assert "still asks first before `create_order`, `get_order` (each tool's own rule comes first)" in op["line"]


async def test_a_change_that_frees_each_tool_by_name_says_nothing_kept(client):
    agent = await _agent(name="Shop desk", tools=["create_order", "get_order"],
                         tool_policy={"tool:create_order": "confirm", "tool:get_order": "check"})
    [op] = await _checked([{"op": "set_tool_policy", "target": {"kind": "agent", "id": agent["id"]},
                            "fields": {**ALL_ALLOWED, "tools": {"create_order": "allow", "get_order": "inherit"}}}])
    assert op["status"] == "ready", op
    assert "kept_own" not in op and "still" not in op["line"], op
