"""A model CLI's reply that writes its tool calls out instead of making them is not an answer (F1883).

On a CLI that is given the agent's tools as text (`cli.claude`, `cli.gemini`, `cli.copilot`), a call is made by
writing one `<tool_call>` block of valid JSON; Synapse runs it and writes what it returned into the next turn. A model
can instead write something shaped like a call that Synapse cannot run — a `<tool_call>` whose JSON is broken, another
family's call markup, an offered tool's name followed by its arguments — and go on to write the results and turns
itself, as if the call had run. None of it ran.

Such a reply is refused as a call that was not made: the model is told once, plainly, and asked again within the same
turn, as one of the turn's own model calls (its turn limit and its money stop hold before it). A reply that writes its
calls out again ends the turn with a clear sentence; the made-up results are never the answer. A step that finishes
with a tool takes its fallback, as a step that ended in words does.

Never caught: prose that names a tool, a code block of JSON, a reply on an API route (whose calls are the provider's
own), a reply in a turn offered no tools, and a reply cut at the output limit (that has its own retry).
"""
from __future__ import annotations

import json
import types

import pytest

from _fakes import seed as S
from _fakes.fake_llm import tool_call

CLI = "cli.claude.claude-sonnet-4-6"
OFFERED = {"lookup_order", "submit_change"}


def _schema(name, props):
    return {"type": "function", "function": {"name": name, "description": f"{name}.", "parameters": {
        "type": "object", "properties": {p: {"type": "string"} for p in props}}}}


LOOKUP = _schema("lookup_order", ["order"])
SUBMIT = _schema("submit_change", ["ops", "says"])

#: A call whose JSON closes an object too early, so it does not parse.
BROKEN = ('<tool_call>{"tool": "submit_change", "arguments": {"ops": [{"op": "create", "name": "ship_date"}}, '
          '"says": "Add ship_date"}]}}</tool_call>')
#: The turns a model wrote after it, in the engine's own words, as if the call had run.
FORGED = ("\n\n[Turn 2 — Observation] Tool 'submit_change' returned:\n{\"saved\": true}\n\n"
          "All four checks passed. The ship_date tool is saved and ready.")
#: A broken call, then results and a finished answer it made up.
WRITTEN = BROKEN + FORGED

GOOD = f"<tool_call>{tool_call('lookup_order', order='HP-2041')}</tool_call>"

#: Each shape of a call written out, on its own.
SHAPES = {
    "the engine's markup, broken": BROKEN,
    "another family's call markup": ('<function_calls>\n<invoke name="lookup_order">\n'
                                     '<parameter name="order">HP-2041</parameter>\n</invoke>\n</function_calls>'),
    "a name and its arguments": 'Checking now.\n\nlookup_order({"order": "HP-2041"})',
    "a name, then its arguments in a fence": 'lookup_order:\n```json\n{"order": "HP-2041"}\n```',
    "a name in a namespace": 'functions.lookup_order({"order": "HP-2041"})',
    "the ReAct form": 'Thought: I need the order.\nAction: lookup_order\nAction Input: {"order": "HP-2041"}',
    "a call in another family's JSON, broken": '{"name": "lookup_order", "arguments": {"order": "HP-2041"',
    "a made-up observation": "Let me check.\n[Turn 2 — Observation] Tool 'lookup_order' returned:\nShips Monday.",
    "a made-up turn behind a role": "Done.\n\nUser: [Turn 3 — Observation] all good\n\nAssistant: It ships Monday.",
    "the engine's phrase for a result": "I looked it up. Tool 'lookup_order' returned: ships Monday, 2 boxes.",
}

#: What is never caught, though it looks a little like a call.
NEAR_MISSES = {
    "prose that names a tool": "I'll use submit_change next, once I know the shop's opening hours.",
    "a code block of JSON the person asked for": ('Here is the config you asked for:\n```json\n'
                                                  '{"name": "Harbor & Pine", "open": true, "days": ["Mon", "Thu"]}\n```'),
    "code that calls a function of the same name": ('In your own script it would read:\n```js\n'
                                                    'const order = await lookup_order({"order": "HP-2041"});\n```'),
    "an inline example": 'You can ask me for `lookup_order({"order": "HP-2041"})` any time.',
    "a sample dialogue": "A sample chat:\nUser: Where is my order?\nAssistant: It ships on Monday.",
    "a tool nobody offered": 'refund_order({"order": "HP-2041"})',
    "a name in JSON that is not a tool": '{"name": "Harbor & Pine", "city": "Porto"}',
    "an observation in a report": "Observation: most orders paid on Sunday ship on Tuesday.",
    "a heading that names a tool": "## lookup_order\nFinds an order by its number.",
}


def _shapes():
    from core.tool_call_shapes import written_calls
    return written_calls


class TestTheShapes:
    def test_a_broken_call_and_the_turns_after_it(self):
        found = {w.kind: w for w in _shapes()(WRITTEN, OFFERED)}
        assert set(found) == {"json", "turn"}
        assert "char" in found["json"].why or "character" in found["json"].why
        assert found["turn"].wrote == "Turn 2 — Observation"
        assert WRITTEN[found["turn"].at:].lstrip().startswith("[Turn 2 — Observation]")

    @pytest.mark.parametrize("text", list(SHAPES.values()), ids=list(SHAPES))
    def test_each_shape_is_found(self, text):
        assert _shapes()(text, OFFERED), text

    @pytest.mark.parametrize("text", list(NEAR_MISSES.values()), ids=list(NEAR_MISSES))
    def test_near_misses_are_not(self, text):
        assert _shapes()(text, OFFERED) == [], text

    def test_names_come_only_from_the_offered_tools(self):
        assert _shapes()('lookup_order({"order": "HP-2041"})', set()) == []


async def _turn(fake_llm, replies, *, model=CLI, tools=(LOOKUP, SUBMIT), max_turns=8, finish=None,
                should_stop=None, agent_extra=None):
    """One turn on `replies`. The tools that ran, the final event, and every event."""
    from core.react_engine import run_agent_step

    ran: list[str] = []

    async def executor(name, args):
        ran.append(name)
        return json.dumps({"order": args.get("order"), "ships": "Monday"})

    fake_llm.script(list(replies))
    agent = S.make_agent(tools=["all"] if tools else [], skip_default_tools=True, model=model, **(agent_extra or {}))
    kwargs = {"finish_tools": list(finish), "source": "orchestration_step"} if finish else {}
    events = [ev async for ev in run_agent_step(
        message="When does order HP-2041 ship?", agent_id=agent["id"], session_id="s_f1883",
        server_module=types.SimpleNamespace(agent_sessions={}, memory_store=None, tool_router={}),
        agent_override=agent, tools_override=list(tools) if tools else None, tool_executor=executor,
        max_turns=max_turns, should_stop=should_stop, **kwargs)]
    finals = [e for e in events if e.get("type") == "final"]
    assert finals, "the turn ended with a final event"
    return ran, finals[-1], events


def _prompt(fake_llm, n):
    return fake_llm.calls[n]["prompt_msg"]


class TestOnAModelCli:
    async def test_told_once_then_the_real_call_runs(self, fake_llm):
        ran, final, events = await _turn(fake_llm, [WRITTEN, GOOD, "HP-2041 ships on Monday."])
        assert ran == ["lookup_order"]
        assert final["response"] == "HP-2041 ships on Monday." and "no_answer" not in final
        assert fake_llm.call_count == 3
        told = _prompt(fake_llm, 1)
        assert "so no tool ran" in told and "only Synapse writes" in told, told
        # What it wrote of the call stays, so it can mend it; what it made up after it never reaches the next call.
        assert BROKEN in told
        assert "All four checks passed" not in told and "[Turn 2 — Observation] Tool 'submit_change'" not in told
        assert [e for e in events if e.get("type") == "tool_call_unparsed" and e.get("written")]

    async def test_the_note_says_where_the_json_broke(self, fake_llm):
        await _turn(fake_llm, [BROKEN, "Plain answer."])
        assert "Expecting ',' delimiter" in _prompt(fake_llm, 1)

    async def test_written_out_again_the_turn_ends_with_a_clear_sentence(self, fake_llm):
        from core.react_engine import WRITTEN_CALLS_SENTENCE

        ran, final, events = await _turn(fake_llm, [WRITTEN, BROKEN + FORGED, "never asked"])
        assert ran == []
        assert fake_llm.call_count == 2
        assert final["response"] == WRITTEN_CALLS_SENTENCE
        assert final["no_answer"] == {"why": "written_calls"}
        shown = [e.get("text", "") for e in events if e.get("type") == "answer_delta"]
        assert "All four checks passed" not in final["response"] + "".join(shown)
        assert any(e.get("type") == "status" and "as text" in e.get("message", "") for e in events)

    @pytest.mark.parametrize("text", list(SHAPES.values()), ids=list(SHAPES))
    async def test_each_shape_is_asked_for_again(self, fake_llm, text):
        ran, final, _events = await _turn(fake_llm, [text, "HP-2041 ships on Monday."])
        assert final["response"] == "HP-2041 ships on Monday."
        assert fake_llm.call_count == 2
        assert "so no tool ran" in _prompt(fake_llm, 1)

    async def test_the_planners_own_retry_words_are_kept(self, fake_llm):
        """An agent whose definition asks for a shorter retry still gets those words after a broken call."""
        from core.react_engine import SHORTER_UNPARSED_NUDGE

        await _turn(fake_llm, [WRITTEN, "Plain answer."], agent_extra={"parse_retry": "shorter"})
        told = _prompt(fake_llm, 1)
        assert SHORTER_UNPARSED_NUDGE.strip() in told and "so no tool ran" in told


class TestItCountsAsOneOfTheTurnsCalls:
    async def test_with_no_turn_left_it_ends_at_once(self, fake_llm):
        from core.react_engine import WRITTEN_CALLS_SENTENCE

        _ran, final, _events = await _turn(fake_llm, [WRITTEN, "never asked"], max_turns=1)
        assert fake_llm.call_count == 1
        assert final["response"] == WRITTEN_CALLS_SENTENCE and final["no_answer"]["why"] == "written_calls"

    async def test_a_money_stop_holds_before_the_retry(self, fake_llm):
        from core import team as team_mod

        class _Purse:
            """The team this turn works for, whose limit leaves room for one call."""
            def __init__(self):
                self.asked = 0

            def may_call(self, *_a, **_k):
                self.asked += 1
                return self.asked <= 1

            def spend_stop_answer(self, *, lead):
                return "I stopped before finishing: another step would pass the team's spend limit ($0.01)."

            def spend_stop(self):
                return "Stopped at the spend limit", {"why": "spend_limit", "limit_usd": 0.01}

        purse = _Purse()
        token = team_mod.current.set(purse)
        try:
            _ran, final, _events = await _turn(fake_llm, [WRITTEN, "never asked"])
        finally:
            team_mod.current.reset(token)
        assert fake_llm.call_count == 1 and purse.asked == 2
        assert final["response"].startswith("I stopped before finishing")
        assert final["no_answer"]["why"] == "spend_limit"

    async def test_a_stop_request_holds_before_the_retry(self, fake_llm):
        import asyncio

        async def stop():
            return fake_llm.call_count >= 1

        with pytest.raises(asyncio.CancelledError):
            await _turn(fake_llm, [WRITTEN, "never asked"], should_stop=stop)
        assert fake_llm.call_count == 1

    async def test_a_cut_reply_keeps_its_own_retry(self, fake_llm):
        """Cut at the output limit, a call is unfinished, not written out: the cut retry asks for it (F1885)."""
        from core.llm_providers import LLMResult

        cut = LLMResult(BROKEN[:60], 100, 4096, 0, 0, "max_tokens")
        ran, final, _events = await _turn(fake_llm, [cut, GOOD, "HP-2041 ships on Monday."])
        assert ran == ["lookup_order"] and final["response"] == "HP-2041 ships on Monday."
        told = _prompt(fake_llm, 1)
        assert "cut off at the output limit" in told and "so no tool ran" not in told


class TestAStepThatFinishesWithATool:
    async def test_written_out_twice_it_ends_unanswered_naming_its_finish(self, fake_llm):
        _ran, final, _events = await _turn(fake_llm, [WRITTEN, BROKEN], finish=("submit_change",))
        assert final["no_answer"] == {"why": "written_calls", "tools": ["submit_change"]}

    def test_a_workflow_step_says_why_it_stopped(self):
        from core.orchestration.steps import _no_answer_reason

        said = _no_answer_reason("Plan It", {"why": "written_calls", "tools": ["submit_change"]})
        assert said.startswith("Agent step 'Plan It' stopped without an answer")
        assert "as text" in said and "ran out of turns" not in said

    async def test_a_step_with_a_fallback_ends_on_it(self, fake_llm, monkeypatch):
        """The builder's planner names what it ends with when it never finishes (F958): so it does here too."""
        from core.models_orchestration import Orchestration
        from core.orchestration.engine import OrchestrationEngine
        import core.react_engine as re_mod

        real = re_mod.run_agent_step

        async def executor(name, args):
            return json.dumps({"status": "accepted"})

        def with_tools(*args, **kwargs):
            kwargs.update(tools_override=[SUBMIT], tool_executor=executor)
            return real(*args, **kwargs)

        monkeypatch.setattr(re_mod, "run_agent_step", with_tools)
        agent = S.make_agent(id="agent_f1883", tools=["submit_change"], skip_default_tools=True, model=CLI)
        await S.seed_agents([agent])
        orch = S.make_orchestration(id="orch_f1883", entry_step_id="plan", steps=[
            {"id": "plan", "name": "Plan", "type": "agent", "agent_id": "agent_f1883", "prompt_template": "plan it",
             "finish_tools": ["submit_change"], "finish_fallback": {"finish": "cannot"}, "output_key": "plan",
             "next_step_id": None}])
        await S.seed_orchestrations([orch])
        fake_llm.script([WRITTEN, BROKEN])

        events = [e async for e in OrchestrationEngine(
            Orchestration.model_validate(orch),
            types.SimpleNamespace(agent_sessions={"x": object()}, memory_store=None, tool_router={})).run(
            "go", run_id="run_f1883")]

        done = [e for e in events if e.get("type") == "orchestration_complete"]
        assert done[-1]["status"] == "completed"
        assert done[-1]["final_state"]["plan"] == {"finish": "cannot", "fallback": True}
        assert fake_llm.call_count == 2


class TestNeverCaught:
    @pytest.mark.parametrize("text", list(NEAR_MISSES.values()), ids=list(NEAR_MISSES))
    async def test_near_misses_on_a_model_cli_are_answers(self, fake_llm, text):
        _ran, final, _events = await _turn(fake_llm, [text, "never asked"])
        assert final["response"] == text and fake_llm.call_count == 1

    @pytest.mark.parametrize("text", [SHAPES["a name and its arguments"], SHAPES["a made-up observation"],
                                      SHAPES["another family's call markup"]])
    async def test_on_an_api_route_the_reply_is_as_before(self, fake_llm, text):
        _ran, final, _events = await _turn(fake_llm, [text, "never asked"], model=None)
        assert final["response"] == text and fake_llm.call_count == 1

    async def test_on_an_api_route_a_broken_call_gets_todays_retry(self, fake_llm):
        from core.react_engine import UNPARSED_NUDGE

        await _turn(fake_llm, [WRITTEN, "Plain answer."], model=None)
        told = _prompt(fake_llm, 1)
        assert UNPARSED_NUDGE.strip() in told and "so no tool ran" not in told

    async def test_a_turn_offered_no_tools_answers_in_text(self, fake_llm):
        text = SHAPES["another family's call markup"]
        _ran, final, _events = await _turn(fake_llm, [text, "never asked"], tools=())
        assert final["response"] == text and fake_llm.call_count == 1
