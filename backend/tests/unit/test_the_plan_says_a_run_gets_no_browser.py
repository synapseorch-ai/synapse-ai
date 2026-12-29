"""Synapse AI says before it builds that a run here gets no browser (F1908).

A host can have the browser in chat only on a plan. The builder asked only whether the plan has a browser at all, so it
planned, built and ran a workflow whose browser step could never open a page, and nobody was told until the run failed.
The plan's card, the build's last message and the words for a saved workflow now say so, first, with the ways on.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from core import builder_tools
from core.native_builder import objects as O
from core.native_builder import parts_words as PW

WHY = "On the Starter plan the browser works in chat, not in workflow runs. Upgrade to Pro."
SHOP = {"kind": "create", "title": "Cheapest books", "summary": "Finds the cheapest books.", "steps": [
    {"id": "find", "type": "agent", "name": "Find books", "agent": "Book reader", "does": "Reads the shop's pages."},
    {"id": "tell", "type": "agent", "name": "Write it up", "agent": "Writer", "does": "Writes the list."}],
    "agents": [{"name": "Book reader", "type": "browser", "purpose": "Reads a shop.", "tools": []},
               {"name": "Writer", "purpose": "Writes.", "tools": ["vault_read"]}]}


def _off(raw=SHOP, agents=None, **kw) -> list[str]:
    return PW.describe(O.Plan.from_draft(raw), titles={}, agents=agents, **kw)[2]


class TestTheCard:
    def test_it_names_the_step_says_why_and_gives_the_ways_on(self):
        first = _off(no_runs=WHY)[0]
        assert first.startswith('"Find books" works in a browser, so a run stops there. ' + WHY)
        assert 'open "Book reader" in Chat' in first and "web reader" in first

    def test_only_the_steps_that_use_one_are_named(self):
        assert not [line for line in _off(no_runs=WHY) if '"Write it up"' in line]

    def test_a_browser_step_and_a_saved_browser_agent_are_named_too(self):
        raw = {**SHOP, "agents": [], "reuse_agents": ["agent_b"], "steps": [
            {"id": "a", "type": "agent", "name": "Check stock", "agent": "agent_b", "does": "Checks."},
            {"id": "b", "type": "browser", "name": "Replay it", "does": "Replays a recording.",
             "config": {"recording_id": "rec_1"}}]}
        said = _off(raw, {"agent_b": {"id": "agent_b", "name": "Stock", "type": "browser", "tools": []}}, no_runs=WHY)
        assert [line.split('"')[1] for line in said if "works in a browser" in line] == ["Check stock", "Replay it"]

    def test_an_agent_that_only_also_holds_the_browser_goes_on_without_it(self):
        raw = {**SHOP, "agents": [{"name": "Book reader", "purpose": "Reads.", "tools": ["browser_navigate", "scrape_url"]},
                                  SHOP["agents"][1]]}
        assert "so it can only use its other tools" in _off(raw, no_runs=WHY)[0]

    def test_it_is_in_the_builds_last_message(self):
        plan = O.Plan.from_draft(SHOP)
        plan.step_words, plan.part_words, plan.off = PW.describe(plan, titles={}, no_runs=WHY)
        assert "**Missing or off**\n- \"Find books\" works in a browser" in PW.summary(plan)

    def test_where_runs_have_a_browser_nothing_is_said(self):
        assert not [line for line in _off() if "works in a browser" in line]


class TestTheHostIsAsked:
    @pytest.fixture(autouse=True)
    def _put_back(self):
        yield
        builder_tools.set_browser_check(None)

    async def test_no_host_says_nothing(self):
        assert await PW.no_browser_runs() == ""

    async def test_it_asks_about_runs(self):
        async def check(kind):
            return WHY if kind == "run" else None

        builder_tools.set_browser_check(check)
        assert await PW.no_browser_runs() == WHY

    @pytest.mark.parametrize("slow", [False, True])
    async def test_a_check_that_fails_or_hangs_never_stops_a_plan(self, monkeypatch, slow):
        monkeypatch.setattr("core.native_builder.lookup.BROWSER_CHECK_SECONDS", 0.05)

        async def check(kind):
            await asyncio.sleep(2 if slow else 0)
            raise RuntimeError("the plan service did not answer")

        builder_tools.set_browser_check(check)
        assert await PW.no_browser_runs() == ""

    async def test_the_plans_check_puts_it_on_the_card_and_still_builds_it(self, monkeypatch):
        """Through the plan's own check, as the builder calls it before the card is shown: said, never refused."""
        import core.routes.agents as routes_agents
        import core.routes.tools as routes_tools
        import core.tools as tools_mod
        from core.native_builder.render import render

        async def nothing(*a, **k):
            return None

        async def none(*a, **k):
            return []

        async def check(kind):
            return WHY if kind == "run" else None

        monkeypatch.setattr(tools_mod, "resolve_one_tool", nothing)
        monkeypatch.setattr(routes_tools, "load_custom_tools", none)
        monkeypatch.setattr(routes_agents, "load_user_agents", none)
        builder_tools.set_browser_check(check)
        plan = await O.fill(O.Plan.from_draft(SHOP), SimpleNamespace(agent_sessions={}, tool_router={}))
        assert plan.off[0].startswith('"Find books" works in a browser') and plan.room is None
        assert WHY in render(plan)
