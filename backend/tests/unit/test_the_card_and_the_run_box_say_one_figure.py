"""The plan card's cost and the Run box's come from one calculation, which reads the prompts (F1889).

The card took a "typical turn" for every step and the Run box a range measured on short prompts, so one workflow was said
to cost about $0.03 on one screen and $0.003 to $0.01 on the next, and neither moved when its prompt held a page of
data. A run cost more than twice the box's top figure. Now both walk the workflow the same way and price each step from
its own prompt on top of the measured range.
"""
from __future__ import annotations

import pytest

import core.builder_tools  # noqa: F401 — loads the builder's modules in the product's order
from core.native_builder import build_plan, estimate
from core.native_builder import models_menu as MM
from core.native_builder import objects as O
from core.native_builder.build_plan import placeholder_mint
from core.native_builder.compile import compile_plan
from core.orchestration import estimate as walk

RATE = walk.ModelRate("m", 3.0, 15.0)
MODEL = "model-a"


@pytest.fixture(autouse=True)
def menu(monkeypatch):
    async def listed():
        return [MM.ModelEntry(id=MODEL, name=MODEL, provider="x", source="key", tools="native", vision=False,
                              reasoning=False, price_in=3.0, price_out=15.0, can_pay=True)]

    monkeypatch.setattr(MM, "menu", listed)
    monkeypatch.setattr(MM, "workspace_model", lambda: MODEL)


def _llm(prompt: str) -> dict:
    return {"id": "s", "type": "llm", "prompt_template": prompt, "next_step_id": None}


def _box(definition: dict, agents: dict | None = None) -> walk.Span:
    return walk.models(definition, agents=agents or {}, workspace_model=MODEL, price_model=lambda _m: RATE).sides["m"]


class TestTheStepsOwnPrompt:
    def test_a_long_prompt_costs_what_its_words_add_to_the_measured_input(self):
        short, long = _box({"steps": [_llm("Write.")]}), _box({"steps": [_llm("word " * 4_000)]})
        added = (20_000 / walk.CHARS_PER_TOKEN - walk.TOKEN_PRIOR["llm"].input[0]) * 3.0 / 1e6
        assert long.low - short.low == pytest.approx(added) and long.high - short.high == pytest.approx(added)

    def test_a_prompt_no_longer_than_those_measured_adds_nothing(self):
        low, high = walk.model_cost("llm", RATE)
        got = _box({"steps": [_llm("Draft a short reply to {{ state.user_input }}.")]})
        assert (got.low, got.high) == pytest.approx((low, high))

    def test_an_agents_instructions_are_read_on_each_of_its_calls(self):
        step = {"id": "s", "type": "agent", "agent_id": "a", "prompt_template": "Go."}
        agent = {"a": {"id": "a", "system_prompt": "x" * 40_000}}
        plain, held = _box({"steps": [step]}, {"a": {"id": "a"}}), _box({"steps": [step]}, agent)
        extra = (40_000 / 4 - walk.TOKEN_PRIOR["agent"].input[0]) * 3.0 / 1e6
        assert held.low - plain.low == pytest.approx(extra, rel=0.01)
        assert held.high - plain.high == pytest.approx(extra * walk.AGENT_CALLS, rel=0.01)

    def test_a_drafted_answer_longer_than_a_short_one_is_inside_the_range(self):
        # 1,200 tokens in and 1,200 out: an ordinary draft over a page of data.
        cost = (1_200 * 3.0 + 1_200 * 15.0) / 1e6
        got = _box({"steps": [_llm("word " * 960)]})
        assert got.low < cost < got.high

    def test_a_model_that_thinks_is_dearer_at_the_top_only(self):
        low, high = walk.model_cost("llm", RATE)
        thinks = walk.model_cost("llm", RATE, thinks=True)
        assert thinks[0] == low and thinks[1] == pytest.approx(high + walk.THINKING_OUT * 15.0 / 1e6)


class TestOneFigure:
    @pytest.mark.parametrize("steps, agents", [
        ([{"id": "w", "type": "llm", "name": "W", "does": "W", "prompt": "Write from: " + "fact " * 2_000,
           "next": "end"}], []),
        ([{"id": "w", "type": "agent", "name": "W", "does": "W", "agent": "Writer", "prompt": "Write.",
           "next": "end"}], [{"name": "Writer", "purpose": "Writes", "tools": []}]),
    ])
    async def test_the_card_says_what_the_run_box_will(self, steps, agents):
        plan = O.Plan.from_draft({"kind": "create", "title": "T", "summary": "S", "steps": steps, "agents": agents})
        card = await estimate.of(plan, build_plan.Workspace())
        built = compile_plan(plan, existing_agents={}, mint=placeholder_mint(), orch_id="orch_x")
        box = _box(built.orchestration, {a["id"]: a for a in built.agents})
        assert (card.low, card.high) == pytest.approx((box.low, box.high))
        assert card.words().startswith("About $") and " to $" in card.words()
