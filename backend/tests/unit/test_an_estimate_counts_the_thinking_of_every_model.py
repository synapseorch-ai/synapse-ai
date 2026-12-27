"""An estimate's top figure holds the thinking of every model that thinks (F1890).

The estimate asked a model's name whether it reasons. A host's own model says nothing by its name (`synapse.…`), so
its thinking was left out and the top of the range was too low; so was the thinking of a delegate's members, on any
model. Whoever prices a model now says whether it thinks, a name nobody spoke for is read as before, and a member's
task is priced as its lead's step is.
"""
from __future__ import annotations

import pytest

import core.builder_tools  # noqa: F401 — loads the builder's modules in the product's order
from core.native_builder import build_plan, estimate
from core.native_builder import models_menu as MM
from core.native_builder import objects as O
from core.orchestration import estimate as walk

HOSTED = "synapse.model-a"
KNOWN = "claude-sonnet-4-6"
THOUGHT = walk.THINKING_OUT * 15.0 / 1e6


def _models(definition: dict, model: str, thinks: bool | None, agents: dict | None = None) -> walk.Span:
    rate = walk.ModelRate("m", 3.0, 15.0) if thinks is None else walk.ModelRate("m", 3.0, 15.0, thinks=thinks)
    return walk.models(definition, agents=agents or {}, workspace_model=model, price_model=lambda _m: rate).sides["m"]


STEP = {"steps": [{"id": "s", "type": "llm", "prompt_template": "Write.", "next_step_id": None}]}


class TestAStep:
    def test_a_model_its_host_says_thinks_is_dearer_at_the_top_only(self):
        quiet, thinks = _models(STEP, HOSTED, False), _models(STEP, HOSTED, True)
        assert thinks.low == quiet.low and thinks.high == pytest.approx(quiet.high + THOUGHT)

    def test_a_model_nobody_spoke_for_is_read_by_its_name(self):
        assert _models(STEP, KNOWN, None) == _models(STEP, KNOWN, True)
        assert _models(STEP, HOSTED, None) == _models(STEP, HOSTED, False)

    def test_a_host_that_says_a_model_does_not_think_is_believed_over_its_name(self):
        assert _models(STEP, KNOWN, False).high < _models(STEP, KNOWN, None).high


class TestADelegatesMembers:
    @pytest.mark.parametrize("model, thinks", [(HOSTED, True), (KNOWN, None)])
    def test_each_task_a_member_runs_may_think_too(self, model, thinks):
        agents = {"lead": {"id": "lead", "type": "delegate", "delegate_agent_ids": ["a", "b"],
                           "team": {"mode": "team", "task_budget": 4}}, "a": {"id": "a"}, "b": {"id": "b"}}
        team = {"steps": [{"id": "s", "type": "agent", "agent_id": "lead", "next_step_id": None}]}
        quiet, dear = _models(team, model, False, agents), _models(team, model, thinks, agents)
        assert dear.low == quiet.low
        assert dear.high == pytest.approx(quiet.high + THOUGHT * (1 + 4))  # its lead's step, and its budget of tasks


class TestThePlansCard:
    @pytest.fixture
    def menu(self, monkeypatch):
        said: dict = {}

        async def listed():
            entry = MM.ModelEntry(id=HOSTED, name=HOSTED, provider="x", source="managed", tools="native", vision=False,
                                  reasoning=False, price_in=3.0, price_out=15.0, can_pay=True)
            return await MM.with_host_facts([entry])

        async def facts(ids):
            return {i: dict(said) for i in ids}

        monkeypatch.setattr(MM, "_facts", facts)
        monkeypatch.setattr(MM, "menu", listed)
        monkeypatch.setattr(MM, "workspace_model", lambda: HOSTED)
        return said

    async def test_the_card_counts_the_thinking_a_host_says_its_model_does(self, menu):
        plan = O.Plan.from_draft({"kind": "create", "title": "T", "summary": "S", "agents": [], "steps": [
            {"id": "w", "type": "llm", "name": "W", "does": "W", "prompt": "Write.", "next": "end"}]})
        quiet = await estimate.of(plan, build_plan.Workspace())
        menu["thinks"] = True
        dear = await estimate.of(plan, build_plan.Workspace())
        assert dear.low == quiet.low and dear.high == pytest.approx(quiet.high + THOUGHT)

    async def test_saying_so_changes_no_automatic_pick(self, menu):
        """`reasoning` orders the models a pick is made from; that a model thinks only prices it."""
        before = [(e.id, e.reasoning) for e in await MM.menu()]
        menu["thinks"] = True
        assert [(e.id, e.reasoning) for e in await MM.menu()] == before
