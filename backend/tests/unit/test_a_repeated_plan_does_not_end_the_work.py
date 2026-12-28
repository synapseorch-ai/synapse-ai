"""Writing the same plan again is no work, and no reason to end the work (F1907).

An agent keeps its plan with `update_tasks`. A model that wrote the same list again and again met the repeat guard like
any other call: at the third, every tool was taken away and it was asked for its answer, in the middle of the job; one
more `update_tasks` in that reply and the step failed, with whatever the reply said beside the call thrown away.

Now:

- the third identical list sets the list aside: it is not offered again, and the agent goes on with its other tools;
- asked for its answer, a reply that also ticks the list off is the answer when the list it wrote is finished, and is
  asked once more, in words, when it is not;
- it stays bounded: replies that hold nothing but the list are asked for the answer, and then end as the guard ends.

Any other call is as it was (`test_a_repeated_call_is_noticed.py`, `test_a_repeat_ends_in_an_answer.py`).
"""
import json
import types

import pytest

from _fakes import seed as S
from _fakes.fake_llm import Streamed, tool_call

OPEN = [{"content": "Read the price page", "status": "in_progress"}, {"content": "Write it up", "status": "pending"}]
DONE = [{**t, "status": "completed"} for t in OPEN]
PLAN, CLOSED = tool_call("update_tasks", tasks=OPEN), tool_call("update_tasks", tasks=DONE)
ANSWER = "Harbor & Pine sells the oak desk for $420, delivery included."


def _look(where):
    return tool_call("look", where=where)


async def _drive(fake_llm, script, *, max_turns=12, finish=None, stream=False):
    from core.react_engine import run_agent_step
    from core.tools import VirtualTool

    made = []

    def tool(name, field, answer):
        async def call(args):
            made.append((name, args))
            return answer(args)
        return VirtualTool(name=name, description=f"{name}.", inputSchema={
            "type": "object", "properties": {field: {"type": "string"}}}), call

    async def nothing(name, args):
        raise AssertionError(f"{name} is not one of this agent's")

    offered = [tool("look", "where", lambda a: json.dumps({"where": a.get("where"), "found": "a page"}))]
    kwargs = {"stream_answer": True} if stream else {}
    if finish:
        offered.append(tool(finish, "text", lambda _a: json.dumps({"status": "accepted"})))
        kwargs.update(finish_tools=[finish], source="orchestration_step")
    agent = S.make_agent(tools=[])
    fake_llm.script(script)
    events = [e async for e in run_agent_step(
        message="What does the oak desk cost?", agent_id=agent["id"], session_id="s_f1907",
        server_module=types.SimpleNamespace(agent_sessions={}, memory_store=None, tool_router={}),
        agent_override=agent, tool_executor=nothing, max_turns=max_turns, extra_tools=offered, **kwargs)]
    return events, made


def _final(events):
    return next(e for e in reversed(events) if e.get("type") == "final")


def _offered(call):
    return [(t.get("function") or {}).get("name") or t.get("name") for t in call.get("tools") or []]


class TestTheWorkGoesOn:
    async def test_the_same_plan_three_times_sets_it_aside_and_the_tools_stay(self, fake_llm):
        events, made = await _drive(fake_llm, [PLAN] * 4 + [_look("prices"), ANSWER])
        final = _final(events)
        assert final["response"] == ANSWER and "no_answer" not in final
        assert made == [("look", {"where": "prices"})], "the work after the repeats was done"
        assert not [e for e in events if e.get("type") == "repeat_stopped"]
        before, after = fake_llm.calls[3], fake_llm.calls[4]
        assert "update_tasks" in _offered(before) and "look" in _offered(before)
        assert "update_tasks" not in _offered(after) and "look" in _offered(after)
        assert "Give your final response now" not in after["prompt_msg"], "it is not hurried to an answer"

    async def test_three_in_one_reply_do_not_stop_the_calls_after_them(self, fake_llm):
        reply = "\n".join([PLAN] * 4 + [_look("prices")])
        events, made = await _drive(fake_llm, [reply, ANSWER])
        assert made == [("look", {"where": "prices"})]
        assert _final(events)["response"] == ANSWER

    async def test_the_open_tasks_it_can_no_longer_close_do_not_hold_its_answer(self, fake_llm):
        """An answer with tasks open is sent back twice to close them. With the list set aside it could not."""
        events, _ = await _drive(fake_llm, [PLAN] * 4 + [ANSWER])
        assert _final(events)["response"] == ANSWER and fake_llm.call_count == 5
        assert [e for e in events if e.get("type") == "tasks_incomplete"], "and the record still says they were open"

    async def test_a_plan_that_changes_is_never_set_aside(self, fake_llm):
        plans = [tool_call("update_tasks", tasks=[{"content": f"Part {n}", "status": "completed"}]) for n in range(6)]
        events, _ = await _drive(fake_llm, [*plans, ANSWER])
        assert _final(events)["response"] == ANSWER
        assert "update_tasks" in _offered(fake_llm.calls[6])


class TestCalledAgainAfterItIsSetAside:
    async def test_it_is_told_and_goes_on(self, fake_llm):
        events, made = await _drive(fake_llm, [PLAN] * 5 + [_look("prices"), ANSWER])
        assert made == [("look", {"where": "prices"})] and _final(events)["response"] == ANSWER

    async def test_an_answer_beside_a_finished_list_is_the_answer(self, fake_llm):
        events, _ = await _drive(fake_llm, [PLAN] * 4 + [f"{ANSWER}\n{CLOSED}", "never reached"])
        assert _final(events)["response"] == ANSWER and fake_llm.call_count == 5
        written = [e for e in events if e.get("type") == "tasks_updated"][-1]
        assert [t["status"] for t in written["tasks"]] == ["completed", "completed"], "the list it ticked off is kept"

    async def test_nothing_but_the_list_ends_as_the_guard_does(self, fake_llm):
        events, _ = await _drive(fake_llm, [PLAN] * 20, max_turns=20)
        final = _final(events)
        assert final["no_answer"]["why"] == "repeating" and final["no_answer"]["tool_name"] == "update_tasks"
        assert fake_llm.call_count <= 9, "bounded well inside the turn limit"


class TestAskedForItsAnswer:
    """The guard's answer turn, reached by another tool's repeats."""

    LOOKS = [_look("prices")] * 3

    async def test_an_answer_beside_a_finished_list_is_kept(self, fake_llm):
        events, _ = await _drive(fake_llm, [*self.LOOKS, f"{ANSWER}\n{CLOSED}", "never reached"])
        final = _final(events)
        assert final["response"] == ANSWER and "no_answer" not in final and fake_llm.call_count == 4

    @pytest.mark.parametrize("answer", [
        '{"price": 420, "currency": "USD"}',
        'Paste this:\n```json\n{"price": 420}\n```\nThen save.',
    ])
    async def test_an_answer_that_is_or_holds_an_object_is_kept_whole(self, fake_llm, answer):
        events, _ = await _drive(fake_llm, [*self.LOOKS, f"{answer}\n<tool_call>{CLOSED}</tool_call>", "never reached"])
        assert _final(events)["response"] == answer

    async def test_a_streamed_answer_is_said_once_and_whole(self, fake_llm):
        streamed = Streamed([ANSWER[:20], ANSWER[20:]], returns=f"{ANSWER}\n{CLOSED}")
        events, _ = await _drive(fake_llm, [*self.LOOKS, streamed, "never reached"], stream=True)
        assert _final(events)["response"] == ANSWER
        shown = ""
        for e in events:
            if e.get("type") == "answer_reset":
                shown = ""
            elif e.get("type") == "answer_delta":
                shown += e["text"]
        assert shown in ("", ANSWER), "never half an answer left on the page"

    async def test_an_emptied_list_has_nothing_open(self, fake_llm):
        empty = tool_call("update_tasks", tasks=[])
        events, _ = await _drive(fake_llm, [*self.LOOKS, f"{ANSWER}\n{empty}", "never reached"])
        assert _final(events)["response"] == ANSWER

    async def test_words_beside_an_open_list_are_asked_for_once_more(self, fake_llm):
        """"Let me update my plan first." is not an answer."""
        events, _ = await _drive(fake_llm, [*self.LOOKS, f"Let me update my plan first.\n{PLAN}", ANSWER])
        assert _final(events)["response"] == ANSWER and fake_llm.call_count == 5

    async def test_asked_twice_what_it_says_is_its_answer(self, fake_llm):
        events, _ = await _drive(fake_llm, [*self.LOOKS, PLAN, f"{ANSWER}\n{PLAN}", "never reached"])
        assert _final(events)["response"] == ANSWER and fake_llm.call_count == 5

    async def test_the_list_twice_and_no_words_ends_as_the_guard_does(self, fake_llm):
        events, _ = await _drive(fake_llm, [*self.LOOKS, PLAN, PLAN, "never reached"])
        final = _final(events)
        assert final["no_answer"]["why"] == "repeating" and final["no_answer"]["tool_name"] == "look"
        assert fake_llm.call_count == 5

    async def test_another_tool_called_there_ends_it_as_before(self, fake_llm):
        events, _ = await _drive(fake_llm, [*self.LOOKS, f"{ANSWER}\n{_look('prices')}", "never reached"])
        assert _final(events)["no_answer"]["why"] == "repeating" and fake_llm.call_count == 4

    async def test_on_its_last_turn_an_answer_beside_a_finished_list_is_kept(self, fake_llm):
        events, _ = await _drive(fake_llm, [_look("a"), _look("b"), f"{ANSWER}\n{CLOSED}", "never reached"],
                                 max_turns=3)
        final = _final(events)
        assert final["response"] == ANSWER and "no_answer" not in final and fake_llm.call_count == 3

    async def test_on_its_last_turn_an_open_list_is_out_of_turns_as_before(self, fake_llm):
        events, _ = await _drive(fake_llm, [_look("a"), _look("b"), f"One moment.\n{PLAN}", "never reached"],
                                 max_turns=3)
        assert _final(events)["no_answer"]["why"] == "turns" and fake_llm.call_count == 3


class TestAStepThatFinishesWithATool:
    async def test_words_are_still_not_its_answer(self, fake_llm):
        events, _ = await _drive(
            fake_llm, [_look("prices")] * 3 + [f"{ANSWER}\n{CLOSED}", tool_call("submit", text="done")],
            finish="submit")
        final = _final(events)
        assert final.get("finish", {}).get("tool") == "submit" and "no_answer" not in final


@pytest.mark.parametrize("name", ["update_tasks", "sequentialthinking"])
async def test_the_retired_name_is_the_same_list(fake_llm, name):
    plan = tool_call(name, tasks=OPEN)
    events, made = await _drive(fake_llm, [plan] * 4 + [_look("prices"), ANSWER])
    assert made == [("look", {"where": "prices"})] and _final(events)["response"] == ANSWER
