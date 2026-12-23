"""A widget's "all of its tools" reads what the agent holds, however its list holds it (F1870).

"Visitors may use all of its tools" offers the agent's own tools a visitor can be given (F1866). An agent's list may
name its tools one by one, take a whole group (`group:<id>`, as an OpenAPI import is taken), or hold every tool in the
workspace (`all`, or no list at all). A group is its tools, so those are offered. Every tool in the workspace is not
"its tools" in any sense a person means for strangers on a website, so the person is asked to name them instead of
the widget offering nothing, or everything.
"""
from __future__ import annotations

import json

import pytest
from _fakes import seed as _seed

from core import builder_access
from core.builder_tools import execute_builder_tool_with_events
from core.chat_widgets import service
from core.models_orchestration import OrchestrationRun
from core.orchestration.engine import live
from core.orchestration.state import SharedState
from core.product_tools import confirm, hooks
from core.product_tools import widgets as W
from core.product_tools.roles import Role

OFFERED = {"search_products": "read_only", "create_order": "open_world", "send_email": "open_world",
           "read_file": "read_only"}
SAID = "Put the shop assistant on https://shop.example.com as a chat widget. Visitors may use all of its tools."


class _Server:
    agent_sessions: dict = {}
    tool_router: dict = {}


@pytest.fixture(autouse=True)
async def fresh():
    from core.store import get_store
    from core.store.resources import save_tools

    await get_store()
    confirm.set_claim_store(None)
    builder_access.forget_runs()

    async def owner(user_id):
        return Role.OWNER
    hooks.set_role_source(owner)

    async def choices(agent_id: str) -> list[dict]:
        return [{"name": n, "category": c} for n, c in OFFERED.items()]
    W.set_widget_host(W.WidgetHost(load=service.list_widgets, choices=choices))
    # The shop's API, imported whole: one group, its two operations.
    await save_tools([{"name": n, "description": n, "tool_type": "http", "url": f"https://shop.example.com/{n}",
                       "method": "POST", "group": "grp_shop"} for n in ("search_products", "create_order")])
    yield
    hooks.set_role_source(None)
    W.set_widget_host(None)
    builder_access.forget_runs()


async def _check(tools) -> tuple[dict, list[dict]]:
    agent = _seed.make_agent(name="Shop assistant", tools=tools)
    if tools is None:
        del agent["tools"]  # no list at all: the engine reads it as `all`
    await _seed.seed_agents([agent])
    run = OrchestrationRun(run_id="builder_all_held", orchestration_id="orch_native_builder",
                           shared_state={builder_access.CALLER_KEY: {"user_id": "u1"}, "user_message": SAID})
    await SharedState(run).checkpoint()
    ops = [{"op": "widget_create", "target": {"name": "Shop"},
            "fields": {"agent": "Shop assistant", "sites": ["https://shop.example.com"], "visitor_tools": ["all"]}}]
    with live(run):
        raw, events = await execute_builder_tool_with_events(
            "check_change", {"draft": {"finish": "submit_change", "ops": ops}}, _Server(), run_id=run.run_id)
    return json.loads(raw), [e for e in events if e.get("type") == "action_needed"]


def _visitors(card: dict) -> str:
    return next(r for r in card["rows"] if r["label"] == "Visitors may use")["after"]


async def test_a_group_the_agent_holds_whole_is_its_tools():
    _, [card] = await _check(["group:grp_shop"])
    assert _visitors(card) == "create_order, search_products"


async def test_a_group_and_a_tool_named_beside_it_are_both_its_own():
    _, [card] = await _check(["group:grp_shop", "send_email"])
    assert _visitors(card) == "create_order, search_products, send_email"


@pytest.mark.parametrize("tools", [["all"], None], ids=["all", "no-list"])
async def test_an_agent_holding_every_tool_is_asked_about_not_given_every_tool(tools):
    out, cards = await _check(tools)
    said = json.dumps(out)
    assert cards == []
    assert "may use every tool in this workspace" in said and "Say which tools visitors may use" in said


async def test_tools_named_one_by_one_are_read_as_before():
    _, [card] = await _check(["search_products", "create_order"])
    assert _visitors(card) == "create_order, search_products"
