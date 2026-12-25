"""D340 D3 (BLD1; TRI1's spec §3.7): a plan's card says about what one run costs in model calls.

From the workflow the plan makes and the model menu's own prices (the effort check's source), by the calculation the Run
box uses (F1889): a range, a loop at one item, an inner workflow each time a step runs it, a plan's eval's judge on its
sample, and nothing for a Tool step. A note: never a reason a plan cannot be built.
"""
from __future__ import annotations

import pytest

from core import builder_access, builder_tools  # noqa: F401 — the builder's modules, loaded as at boot
from core.models_orchestration import OrchestrationRun
from core.native_builder import build_plan, estimate, models_menu as MM, objects as O
from core.native_builder.render import render
from core.orchestration import estimate as walk
from core.orchestration.engine import live
from core.orchestration.state import SharedState

A, B = "model-a", "model-b"


def _entry(model, price_in, price_out):
    return MM.ModelEntry(id=model, name=model, provider="anthropic", source="key", tools="native", vision=False,
                         reasoning=False, price_in=price_in, price_out=price_out, can_pay=True)


@pytest.fixture(autouse=True)
def menu(monkeypatch):
    async def listed():
        return [_entry(A, 1.0, 5.0), _entry(B, 3.0, 15.0), _entry("model-free", None, None)]

    monkeypatch.setattr(MM, "menu", listed)
    monkeypatch.setattr(MM, "workspace_model", lambda: A)


def _ws(**agents):
    return build_plan.Workspace(agents=agents)


def _plan(steps, agents=(), models=None, **more) -> O.Plan:
    plan = O.Plan.from_draft({"kind": "create", "title": "T", "summary": "S", "steps": list(steps),
                              "agents": list(agents), **more})
    plan.models = {k: O.ModelPick(model=v, name=v, reason="test") for k, v in (models or {}).items()}
    return plan


LLM = {"id": "write", "type": "llm", "name": "Write", "does": "Writes", "prompt": "Write.", "next": "end"}
TOOL = {"id": "read", "type": "tool", "name": "Read", "does": "Reads", "tool": "read_orders",
        "config": {"tool_arguments": {"status": "open"}}, "next": "write"}


def _cost(kind: str, model: str, **more) -> tuple[float, float]:
    price = {A: (1.0, 5.0), B: (3.0, 15.0)}[model]
    return walk.model_cost(kind, walk.ModelRate("menu", *price), **more)


def _is(got: estimate.Estimate, *steps: tuple[float, float]) -> bool:
    return (got.low, got.high) == pytest.approx((sum(s[0] for s in steps), sum(s[1] for s in steps)))


class TestTheFigure:
    async def test_a_model_step_at_its_price_and_a_tool_step_at_none(self):
        got = await estimate.of(_plan([TOOL, LLM]), _ws())
        assert _is(got, _cost("llm", A)) and not got.per_item

    async def test_a_tool_step_whose_inputs_a_model_fills_is_counted(self):
        unset = {k: v for k, v in TOOL.items() if k != "config"}
        assert _is(await estimate.of(_plan([unset, LLM]), _ws()), _cost("tool", A), _cost("llm", A))

    async def test_an_agent_runs_on_its_picked_model(self):
        step = {"id": "triage", "type": "agent", "name": "Triage", "does": "Triages", "agent": "Triager",
                "prompt": "Triage.", "next": "end"}
        plan = _plan([step], [{"name": "Triager", "purpose": "Triages", "tools": ["read_orders"]}],
                     models={"Triager": B})
        assert _is(await estimate.of(plan, _ws()), _cost("agent", B))

    async def test_an_agent_already_here_runs_on_its_own_model(self):
        step = {"id": "lead", "type": "agent", "name": "Lead", "does": "Leads", "agent": "agent_lead",
                "prompt": "Lead.", "next": "end"}
        ws = _ws(agent_lead={"id": "agent_lead", "model": B, "tools": []})
        assert _is(await estimate.of(_plan([step], reuse_agents=["agent_lead"]), ws), _cost("agent", B))

    async def test_a_loop_is_counted_at_one_item_and_says_so(self):
        loop = {"id": "each", "type": "loop", "name": "Each", "does": "For each", "loop_over": "{{ state.read }}",
                "body": ["write"], "next": "end"}
        got = await estimate.of(_plan([loop, LLM]), _ws())
        assert _is(got, _cost("llm", A)) and got.per_item
        assert "counting one item of each loop: more items cost more" in got.words()

    async def test_an_inner_workflow_is_counted_each_time_a_step_runs_it(self):
        inner = {"title": "Reply", "does": "Replies", "steps": [LLM]}
        calls = [{"id": f"run{i}", "type": "workflow", "name": f"Run {i}", "does": "Runs it", "workflow": "Reply",
                  "prompt": "Reply.", "next": after} for i, after in ((1, "run2"), (2, "end"))]
        got = await estimate.of(_plan(calls, inner_workflows=[inner]), _ws())
        assert _is(got, _cost("llm", A), _cost("llm", A))

    async def test_an_eval_adds_its_judge_on_its_sample(self):
        plan = _plan([LLM], eval={"name": "Q", "criteria": [{"name": "Clear"}], "judge_every": 10})
        plan.eval.judge = B
        judged = (3.0 * build_plan.JUDGE_TOKENS_IN + 15.0 * build_plan.JUDGE_TOKENS_OUT) / 1e6 / 10
        assert _is(await estimate.of(plan, _ws()), _cost("llm", A), (judged, judged))

    async def test_a_plan_no_model_answers_costs_nothing(self):
        got = await estimate.of(_plan([{**TOOL, "next": "end"}]), _ws())
        assert (got.low, got.high) == (0, 0) and got.words().startswith("About $0 a run")

    async def test_a_model_with_no_price_is_said_not_guessed(self):
        got = await estimate.of(_plan([{**LLM, "config": {"model": "model-free"}}]), _ws())
        assert got.low is None and got.words() == ""
        mixed = await estimate.of(_plan([{**LLM, "config": {"model": "model-free"}, "next": "two"},
                                         {**LLM, "id": "two"}]), _ws())
        assert "(not counted, no price here: model-free)" in mixed.words()


class TestTheCard:
    async def test_it_is_said_on_the_card_and_by_check_draft_and_never_blocks(self, client):
        from core.store import get_store

        await get_store()
        run = OrchestrationRun(run_id="builder_cost", orchestration_id="orch_native_builder",
                               shared_state={builder_access.CALLER_KEY: {"user_id": None}, "intent": "create"})
        await SharedState(run).checkpoint()

        class _Server:
            agent_sessions: dict = {}
            tool_router: dict = {}

        draft = {"kind": "create", "title": "Digest", "summary": "Writes a digest.", "steps": [LLM]}
        with live(run):
            found = await build_plan.examine(draft, _Server(), state=run.shared_state)
        assert found.errors == []
        low, high = _cost("llm", A)
        assert (f"## Each run\nAbout ${low:.4f} to ${high:.4f} a run in model calls; code steps, and Tool steps "
                "with their inputs set, call no model." in render(found.plan))
