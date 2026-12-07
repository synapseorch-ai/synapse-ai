"""A step still working says what it has spent so far — F1780.

A step's history entry is written when the step ends, so a step still working had nothing for its model calls to be
given to: its Cost cell on the run's timeline said "—" and its canvas pill said only "Working", over calls already
made. The run page's header had the run's whole figure, and no step to put it on.

Each call carries the step it was made for (F461), so an open run's read gives a working step its own calls. These
hold:
  - an agent step, a team step (its lead and its members) and each of a Parallel's branches say their own calls
    while they work, as the engine stamps them;
  - a branch that has finished keeps its own figure: a branch still working beside it adds nothing to it, where its
    calls were counted to whichever finished branch's window held them;
  - a step on its second pass says that pass's calls on the pass, not on the finished one before it;
  - what carries no stamp of this run's is never guessed onto a working step;
  - a run that has ended is swept as it was;
  - the timeline's cell and the canvas pill say the figure with "so far", and "—" or "Working" where there is none.
"""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from _fakes import seed as S
from _fakes.fake_llm import tool_call
from _fakes.routed_llm import RoutedLLM, install
from core.orchestration.step_usage import Call, Payment, sweep
from tests.unit.test_an_open_run_says_what_it_has_spent import SRC, node  # noqa: F401 — the fixture

T0 = datetime(2026, 3, 9, 10, 0, 0, tzinfo=UTC)
RUN = "run_desk"


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def entry(step_id: str, start: float, end: float | None, **fields) -> dict:
    out = {"step_id": step_id, "step_type": "agent", "status": "completed", "started_at": at(start).isoformat(),
           "started_ms": int(at(start).timestamp() * 1000), **fields}
    if end is not None:
        out |= {"ended_at": at(end).isoformat(), "ended_ms": int(at(end).timestamp() * 1000)}
    return out


def call(seconds: float, step: str | None, tokens: int = 100, cost: float = 0.001, run: str = RUN, **kw) -> Call:
    return Call(at=at(seconds), model="claude-haiku-5-5", tokens=tokens, cost=cost, step=(run, step) if step else None,
                **kw)


# ── whose a call is, while the run is open ───────────────────────────────────

class TestAnOpenRunsCalls:
    def test_a_step_with_no_entry_yet_has_its_own(self):
        by_step, per_entry = sweep([entry("triage", 0, 2)], [call(1, "triage"), call(5, "draft", 300, 0.004)],
                                   run_id=RUN, live=True)
        assert by_step["draft"]["tokens"] == 300 and by_step["draft"]["cost_usd"] == 0.004
        assert by_step["triage"]["tokens"] == 100 and [e["tokens"] for e in per_entry] == [100]

    def test_a_finished_branch_takes_none_of_a_working_ones(self):
        # "north" has finished; "south" is still working and called its model inside north's window.
        by_step, per_entry = sweep([entry("north", 0, 3)], [call(1, "north", 100), call(2, "south", 700)],
                                   run_id=RUN, live=True)
        assert (by_step["north"]["tokens"], by_step["south"]["tokens"]) == (100, 700)
        assert per_entry[0]["tokens"] == 100

    def test_a_second_pass_is_not_added_to_the_finished_first(self):
        by_step, per_entry = sweep([entry("draft", 0, 2), entry("check", 2, 3)],
                                   [call(1, "draft", 100), call(6, "draft", 40)], run_id=RUN, live=True)
        assert per_entry[0]["tokens"] == 100 and per_entry[1] is None
        assert by_step["draft"]["tokens"] == 140 and by_step["draft"]["turns"] == 2

    def test_a_step_waiting_on_a_person_keeps_its_calls_on_its_entry(self):
        by_step, per_entry = sweep([entry("send", 0, None, status="paused")], [call(1, "send"), call(9, "send")],
                                   run_id=RUN, live=True)
        assert per_entry[0]["turns"] == by_step["send"]["turns"] == 2

    def test_a_call_made_before_a_restart_stays_with_the_entry_written_after_it(self):
        by_step, per_entry = sweep([entry("draft", 10, 12)], [call(1, "draft"), call(11, "draft")],
                                   run_id=RUN, live=True)
        assert per_entry[0]["turns"] == 2

    def test_what_carries_no_stamp_of_this_runs_is_never_guessed_onto_a_working_step(self):
        by_step, _ = sweep([entry("triage", 0, 2)],
                           [call(5, None), call(6, "inner", run=f"{RUN}__nested"), call(7, "inner", run="run_other")],
                           run_id=RUN, live=True)
        assert by_step == {}

    def test_a_settle_follows_a_working_steps_call(self):
        made = call(5, "draft", cost=0.0, input_tokens=90, output_tokens=10)
        paid = Payment(at=at(4.98), usd=0.02, input_tokens=90, output_tokens=10)
        by_step, _ = sweep([entry("triage", 0, 2)], [made], [paid], run_id=RUN, live=True)
        assert by_step["draft"]["cost_usd"] == 0.02

    def test_a_working_step_on_a_model_nothing_prices_has_no_cost_rather_than_none_spent(self):
        by_step, _ = sweep([], [call(1, "draft", cost=0.0)], run_id=RUN, live=True, unpriced=lambda m: True)
        assert by_step["draft"]["cost_usd"] is None

    def test_a_run_that_has_ended_is_swept_as_it_was(self):
        history = [entry("north", 0, 3), entry("draft", 4, 5)]
        calls = [call(2, "cut_short"), call(9, "draft")]
        by_step, per_entry = sweep(history, calls, run_id=RUN)
        assert "cut_short" not in by_step and [e["turns"] for e in per_entry] == [1, 1]


# ── the engine, read while its steps work ────────────────────────────────────

LEAD, ANA, BEN, SOLO = "lead_f1780", "ana_f1780", "ben_f1780", "solo_f1780"


@pytest.fixture
def llm(monkeypatch):
    return install(monkeypatch, RoutedLLM())


@pytest.fixture
async def agents():
    await S.seed_agents([
        S.make_agent(id=ANA, name="Ana", tools=[], skip_default_tools=True, max_turns=4),
        S.make_agent(id=BEN, name="Ben", tools=[], skip_default_tools=True, max_turns=4),
        S.make_agent(id=SOLO, name="Solo", tools=[], skip_default_tools=True, max_turns=4),
        S.make_agent(id=LEAD, name="Lead", type="delegate", tools=[], skip_default_tools=True,
                     delegate_agent_ids=[ANA, BEN], team={"mode": "team"}),
    ])


async def spend(run_id: str, tokens: int) -> None:
    """One model call made here, logged as a provider's is: whoever is calling, its step is the engine's stamp."""
    from core.usage_tracker import log_usage

    await log_usage(model="claude-haiku-4-5", provider="anthropic", input_tokens=tokens, output_tokens=0,
                    context_chars=0, source="orchestration", run_id=run_id)


async def read(run_id: str) -> dict:
    from core.routes.orchestrations import get_run_status

    return await get_run_status(run_id)


def tokens_of(body: dict) -> dict:
    return {step: usage["tokens"] for step, usage in body["step_usage"].items()}


async def drive(orch: dict, run_id: str) -> None:
    import types

    from core.models_orchestration import Orchestration
    from core.orchestration.engine import OrchestrationEngine

    engine = OrchestrationEngine(Orchestration.model_validate(orch),
                                 types.SimpleNamespace(agent_sessions={}, memory_store=None, tool_router={}))
    async for _ in engine.run("go", run_id=run_id):
        pass


def step(sid: str, agent_id: str = SOLO, **kw) -> dict:
    return {"id": sid, "name": sid.title(), "type": "agent", "agent_id": agent_id, "prompt_template": f"WORK {sid}",
            "output_key": f"out_{sid}", "max_turns": 8, "next_step_id": None, **kw}


def by_task(llm, scripts: dict) -> None:
    """Each step's replies, by its task in the prompt."""
    async def route(kw):
        task = str(kw.get("prompt_msg") or "").split("## TASK\n", 1)[-1]   # a Loop says which pass it is first
        for sid, replies in scripts.items():
            if f"WORK {sid}" in task:
                reply = replies.pop(0) if len(replies) > 1 else replies[0]
                return await reply(kw) if callable(reply) else reply
        return "Task complete."
    llm.otherwise([route])


class TestReadWhileItWorks:
    async def test_a_team_steps_lead_and_members_are_its_own(self, llm, agents):
        seen: dict = {}
        both_in = asyncio.Barrier(2)

        async def lead(_kw):
            await spend("run_team", 1000)
            return "\n".join([tool_call("assign", member="Ana", task="CHECK A"),
                              tool_call("assign", member="Ben", task="CHECK B")])

        async def member(tokens):
            await spend("run_team", tokens)
            if await asyncio.wait_for(both_in.wait(), timeout=5) == 0:
                seen.update(await read("run_team"))
            return "fine"

        by_task(llm, {"triage": ["sorted"], "team": [lead, tool_call("wait", seconds=10),
                                                     tool_call("wait", seconds=10), "both checked"]})
        llm.on("CHECK A", [lambda _kw: member(20)]).on("CHECK B", [lambda _kw: member(3)])
        await drive(S.make_orchestration(id="orch_team_f1780", entry_step_id="triage", steps=[
            step("triage", next_step_id="team"), step("team", LEAD)]), "run_team")
        assert seen["current_step_id"] == "team" and [h["step_id"] for h in seen["step_history"]] == ["triage"]
        assert tokens_of(seen) == {"team": 1023}
        after = await read("run_team")
        assert tokens_of(after)["team"] == 1023, "its end says the same"

    async def test_each_of_a_parallels_branches_has_its_own(self, llm, agents):
        seen: dict = {}
        south_called = asyncio.Event()

        async def north(_kw):
            await asyncio.wait_for(south_called.wait(), timeout=5)     # south's call is inside north's window
            await spend("run_par", 100)
            return "north done"

        async def south(_kw):
            await spend("run_par", 7)
            south_called.set()
            for _ in range(200):
                body = await read("run_par")
                if [h["step_id"] for h in body.get("step_history", [])] == ["north"]:
                    seen.update(body)
                    break
                await asyncio.sleep(0.02)
            return "south done"

        by_task(llm, {"north": [north], "south": [south]})
        steps = [{"id": "par", "name": "Par", "type": "parallel", "parallel_branches": [["north"], ["south"]],
                  "next_step_id": None}, step("north"), step("south")]
        await drive(S.make_orchestration(id="orch_par_f1780", entry_step_id="par", steps=steps), "run_par")
        assert seen, "south read the run after north had finished"
        assert tokens_of(seen) == {"north": 100, "south": 7}
        assert [e and e["tokens"] for e in seen["entry_usage"]] == [100]
        assert tokens_of(await read("run_par")) == {"north": 100, "south": 7}

    async def test_a_loops_second_pass_is_not_on_its_first(self, llm, agents):
        seen: dict = {}

        async def first(_kw):
            await spend("run_loop", 100)
            return "one"

        async def second(_kw):
            await asyncio.sleep(0.6)                                   # past what a finished pass's window allows
            await spend("run_loop", 7)
            seen.update(await read("run_loop"))
            return "two"

        by_task(llm, {"body": [first, second]})
        steps = [{"id": "loop", "name": "Loop", "type": "loop", "loop_count": 2, "loop_step_ids": ["body"],
                  "next_step_id": None}, step("body")]
        await drive(S.make_orchestration(id="orch_loop_f1780", entry_step_id="loop", steps=steps), "run_loop")
        assert [e and e["tokens"] for e in seen["entry_usage"]] == [100]
        assert tokens_of(seen) == {"body": 107}


# ── the timeline's cell and the canvas pill ──────────────────────────────────

def spent(turns: int, cost, tokens: int = 100) -> dict:
    return {"turns": turns, "models": ["claude-haiku-5-5"], "tools": [], "tokens": tokens, "cost_usd": cost,
            "context_peak_chars": 0, "latency_seconds": 0}


DRAFT = {"step_id": "draft", "step_name": "Draft", "status": "completed", "started_at": at(0).isoformat(),
         "ended_at": at(2).isoformat()}
OPEN = {"id": RUN, "status": "running", "currentStepId": "draft", "waitingForHuman": False, "startedAt": at(0).isoformat(),
        "endedAt": None}


class TestWhatAWorkingPassHasSpent:
    def cost(self, node, run):
        return node(f"const v = M.workingCost({json.dumps(run)}, 'draft'); return v === undefined ? 'none' : v;")

    def test_a_steps_first_pass_is_all_its_step_has_spent(self, node):
        assert self.cost(node, {"history": [], "entryUsage": [], "stepUsage": {"draft": spent(2, 0.0031)}}) == 0.0031

    def test_a_later_pass_is_what_the_finished_ones_do_not_hold(self, node):
        run = {"history": [DRAFT], "entryUsage": [spent(1, 0.002)], "stepUsage": {"draft": spent(3, 0.0071)}}
        assert self.cost(node, run) == 0.0051

    @pytest.mark.parametrize("run", [
        {"history": [], "stepUsage": {}}, {"history": []},                              # no call yet, or no breakdown
        {"history": [DRAFT], "entryUsage": [spent(1, 0.002)], "stepUsage": {"draft": spent(1, 0.002)}},
        {"history": [DRAFT], "stepUsage": {"draft": spent(3, 0.0071)}},                 # a record with none per pass
    ])
    def test_nothing_known_of_this_pass_is_no_figure(self, node, run):
        assert self.cost(node, run) == "none"

    def test_a_model_nothing_prices_is_unknown_never_free(self, node):
        assert self.cost(node, {"history": [], "entryUsage": [], "stepUsage": {"draft": spent(1, None)}}) is None
        # The finished pass was priced; this one added calls and no cost.
        run = {"history": [DRAFT], "entryUsage": [spent(1, 0.002)], "stepUsage": {"draft": spent(2, 0.002)}}
        assert self.cost(node, run) is None


class TestTheCanvasPill:
    WORKFLOW = {"id": "w", "name": "W", "entry_step_id": "draft",
                "steps": [{"id": "draft", "name": "Draft", "type": "agent"}]}

    def pill(self, node, run):
        return node(f"const t = M.stepTimes({json.dumps(run)}, {json.dumps(self.WORKFLOW)}).draft; "
                    "return [t.state, M.pillText(t).short, M.pillText(t).full];")

    def test_a_working_steps_cost_is_so_far(self, node):
        run = {**OPEN, "history": [], "stepUsage": {"draft": spent(2, 0.0031)}}
        assert self.pill(node, run) == ["running", "$0.0031 so far", "$0.0031 so far"]

    def test_one_waiting_on_a_person_is_so_far_too(self, node):
        run = {**OPEN, "status": "paused", "waitingForHuman": True,
               "history": [{**DRAFT, "status": "paused", "ended_at": None}], "stepUsage": {"draft": spent(2, 0.0031)}}
        assert self.pill(node, run) == ["waiting", "$0.0031 so far", "$0.0031 so far"]

    def test_a_finished_steps_is_said_as_it_was(self, node):
        run = {**OPEN, "currentStepId": None, "history": [DRAFT], "stepUsage": {"draft": spent(2, 0.0031)}}
        assert self.pill(node, run) == ["done", "2s · $0.0031", "2 s · $0.0031"]

    def test_one_that_has_called_nothing_says_no_cost(self, node):
        assert self.pill(node, {**OPEN, "history": [], "stepUsage": {}}) == ["running", "", ""]


class TestTheScreensSayIt:
    def test_the_timelines_cell_is_said_by_the_one_rule(self):
        timeline = (SRC / "components/run/RunTimeline.tsx").read_text()
        assert "workingCost(run, row.stepId)" in timeline
        assert "money(" not in timeline, "every figure in the Cost column goes through RunCost"

    def test_the_canvas_pill_says_it_beside_working(self):
        pill = (SRC / "components/orchestration/StepNode.tsx").read_text()
        assert "Working{" in pill and "so far" in pill

    def test_the_canvas_reads_it_again_while_a_step_works(self):
        tab = (SRC / "components/settings/OrchestrationTab.tsx").read_text()
        assert "SPEND_EVERY_MS" in tab
