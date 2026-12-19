"""A widget's "all of its tools" is read from the person's own words (F1866).

Asked to "put the shop assistant on our website as a chat widget; visitors may use all of its tools", the planner
wrote the list of names itself, with tools the agent's visitors can't reach (send_email, get_datetime), and the whole
widget was refused. Told it may write `all`, it still wrote names now and then. The person's words come before the
model's retelling: when they say all of its tools, the widget offers the agent's own tools its visitors can be given,
whatever names the planner wrote. Without those words, the planner's names are checked as before.
"""
from __future__ import annotations

import json

import pytest

from core import builder_access
from core.builder_tools import execute_builder_tool_with_events
from core.chat_widgets import service
from core.models_orchestration import OrchestrationRun
from core.orchestration.engine import live
from core.orchestration.state import SharedState
from core.product_tools import confirm, hooks
from core.product_tools import widgets as W
from core.product_tools.roles import Role

OFFERED = {"search_products": "read_only", "create_order": "open_world", "read_file": "read_only"}


class _Server:
    agent_sessions: dict = {}
    tool_router: dict = {}


@pytest.fixture(autouse=True)
async def fresh():
    from core.store import get_store

    await get_store()
    confirm.set_claim_store(None)
    builder_access.forget_runs()

    async def owner(user_id):
        return Role.OWNER
    hooks.set_role_source(owner)

    async def choices(agent_id: str) -> list[dict]:
        return [{"name": n, "category": c} for n, c in OFFERED.items()]
    W.set_widget_host(W.WidgetHost(load=service.list_widgets, choices=choices))
    yield
    hooks.set_role_source(None)
    W.set_widget_host(None)
    builder_access.forget_runs()


async def _check(said: str, names: list[str], seed_agent) -> tuple[dict, list[dict]]:
    await seed_agent(name="Shop assistant", tools=["search_products", "create_order"])
    run = OrchestrationRun(run_id="builder_all", orchestration_id="orch_native_builder",
                           shared_state={builder_access.CALLER_KEY: {"user_id": "u1"}, "user_message": said})
    await SharedState(run).checkpoint()
    ops = [{"op": "widget_create", "target": {"name": "Shop"},
            "fields": {"agent": "Shop assistant", "sites": ["https://shop.example.com"], "visitor_tools": names}}]
    with live(run):
        raw, events = await execute_builder_tool_with_events(
            "check_change", {"draft": {"finish": "submit_change", "ops": ops}}, _Server(), run_id=run.run_id)
    return json.loads(raw), [e for e in events if e.get("type") == "action_needed"]


@pytest.mark.parametrize("said", [
    "Put the shop assistant on https://shop.example.com as a chat widget. Visitors may use all of its tools.",
    "Put it on https://shop.example.com; let visitors use all its tools."])
async def test_the_person_s_all_of_its_tools_wins_over_the_planner_s_names(seed_agent, said):
    _, [card] = await _check(said, ["search_products", "send_email", "get_datetime"], seed_agent)
    assert next(r for r in card["rows"] if r["label"] == "Visitors may use")["after"] == "create_order, search_products"


async def test_without_those_words_the_planner_s_names_are_checked_as_before(seed_agent):
    out, cards = await _check("Put it on https://shop.example.com; visitors may search products and send email.",
                              ["search_products", "send_email"], seed_agent)
    assert cards == [] and "can't reach send_email" in json.dumps(out)
