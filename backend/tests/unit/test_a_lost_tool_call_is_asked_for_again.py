"""A reply that ended as a tool call with no call in it is asked for again, never taken for the answer (F1910).

Some models write a call their own service cannot read. The service drops it, bills it, and still ends the reply as a
tool call. The loop saw a reply with no call and took its words as the agent's answer ("Let me read the page now."), or
failed the turn as empty when it had none. Claude Haiku 4.5 did it in most chats of one browser agent; told so with its
words kept it usually made the call, and past two tellings it answered from what it had.

A search of the page made it worse: its answer ("No matches found") replaced the page the agent had read, so the agent
had to ask for the page again. The page now stays.
"""
from __future__ import annotations

import types

import pytest

import core.llm_providers as llm
from _fakes import seed as S
from core.orchestration.steps import _no_answer_reason
from core.react_engine import LOST_CALL_NUDGE, LOST_CALL_SENTENCE

HAIKU = "claude-haiku-4-5"
READ = {"type": "function", "function": {"name": "read_page", "description": "Reads the page.",
                                         "parameters": {"type": "object", "properties": {}}}}
CALL = '{"tool": "read_page", "arguments": {}}'
SAID = "I'll read the page now."


def _reply(text, stop="tool_use", reasoning=""):
    return llm.LLMResult(text, 10, 80, 0, 0, stop, (), reasoning)


def _empty(stop="tool_use", reasoning=""):
    empty = llm.EmptyAnswer("Error: The provider returned an empty response.", reasoning=reasoning)
    empty.stop_reason, empty.usage = stop, (10, 112, 0, 0)
    return empty


class _Session:
    async def send_ping(self):
        return None

    async def call_tool(self, name, args, read_timeout_seconds=None):
        return types.SimpleNamespace(content=[types.SimpleNamespace(text="Two books: 23.21 and 26.08.")], isError=False)


async def _turn(monkeypatch, *replies, model=HAIKU, tools=(READ,), max_turns=9, plans=False, **agent_fields):
    """The turn's events, and what each model call was sent: `(the transcript, the tools offered)`."""
    import core.react_engine as engine

    left, sent = list(replies), []

    async def answer(*args, **kwargs):
        sent.append(("".join(kwargs["prompt_blocks"]), [t["function"]["name"] for t in kwargs.get("tools") or []]))
        reply = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(engine, "llm_generate_response", answer)
    agent = S.make_agent(tools=["all"], skip_default_tools=not plans, model=model, **agent_fields)
    server = types.SimpleNamespace(agent_sessions={"pages": _Session()}, memory_store=None,
                                   tool_router={"read_page": ("pages", "read_page")})
    events = [e async for e in engine.run_agent_step(
        message="Which books are cheap?", agent_id="a1", session_id="s1", server_module=server, agent_override=agent,
        tools_override=None if plans else list(tools), max_turns=max_turns)]
    return events, sent


def _final(events):
    return [e for e in events if e.get("type") == "final"][-1]


def _lost(events):
    return [e["retry"] for e in events if e.get("type") == "tool_call_unparsed" and e.get("lost")]


class TestItIsAskedForAgain:
    async def test_the_words_before_it_are_not_the_answer(self, monkeypatch):
        events, sent = await _turn(monkeypatch, _reply(SAID), _reply(CALL), _reply("23.21 and 26.08.", "end_turn"))
        assert _final(events)["response"] == "23.21 and 26.08." and "no_answer" not in _final(events)
        assert _lost(events) == [1] and len(sent) == 3
        # What it said stays in its transcript, then what became of its call: the form measured to work.
        assert f"[Turn 1 — Action]\n{SAID}\n{LOST_CALL_NUDGE}" in sent[1][0]

    async def test_one_with_no_words_at_all_is_asked_again_too(self, monkeypatch):
        events, sent = await _turn(monkeypatch, _empty(), _reply("Two books.", "end_turn"))
        assert _final(events)["response"] == "Two books." and _lost(events) == [1]
        assert LOST_CALL_NUDGE in sent[1][0] and "[Turn 1 — Action]" not in sent[1][0]

    async def test_one_that_only_thought_is_told_of_the_call_not_of_its_thinking(self, monkeypatch):
        events, sent = await _turn(monkeypatch, _empty(reasoning="I need the page."), _reply("Two books.", "end_turn"))
        assert _final(events)["response"] == "Two books." and _lost(events) == [1]
        assert LOST_CALL_NUDGE in sent[1][0] and "only your reasoning" not in sent[1][0]
        assert [e["reasoning"] for e in events if e.get("type") == "llm_reasoning"] == ["I need the page."]

    async def test_a_call_that_arrives_starts_the_count_again(self, monkeypatch):
        events, _ = await _turn(monkeypatch, _reply(SAID), _reply(SAID), _reply(CALL), _reply(SAID), _reply(SAID),
                                _reply("Two books.", "end_turn"))
        assert _lost(events) == [1, 2, 1, 2] and _final(events)["response"] == "Two books."


class TestLostAgainAndAgain:
    async def test_the_third_asks_for_an_answer_with_no_tool_to_call(self, monkeypatch):
        events, sent = await _turn(monkeypatch, _reply(SAID), _reply(SAID), _reply(SAID),
                                   _reply("I could not read the page.", "end_turn"))
        assert _lost(events) == [1, 2, 3] and [offered for _, offered in sent] == [["read_page"]] * 3 + [[]]
        assert "say plainly what, and never guess it" in sent[3][0]
        assert _final(events)["response"] == "I could not read the page." and "no_answer" not in _final(events)

    async def test_a_call_written_there_ends_the_turn_unanswered(self, monkeypatch):
        events, sent = await _turn(monkeypatch, _reply(SAID), _reply(SAID), _reply(SAID), _reply(CALL, None))
        final = _final(events)
        assert final["response"] == LOST_CALL_SENTENCE and final["no_answer"] == {"why": "lost_call"} and len(sent) == 4
        assert _no_answer_reason("Read", final["no_answer"]).startswith("Agent step 'Read' stopped without an answer")

    async def test_its_open_plan_is_said_and_not_sent_back(self, monkeypatch):
        plan = '{"tool": "update_tasks", "arguments": {"tasks": [{"content": "Read the page", "status": "in_progress"}]}}'
        events, sent = await _turn(monkeypatch, _reply(plan), _reply(SAID), _reply(SAID), _reply(SAID),
                                   _reply("Two books.", "end_turn"), plans=True)
        assert _final(events)["response"] == "Two books." and len(sent) == 5
        assert [e["tasks"][0]["content"] for e in events if e.get("type") == "tasks_incomplete"] == ["Read the page"]


class TestWhatStaysAsItWas:
    @pytest.mark.parametrize("stop", ["end_turn", "stop", None])
    async def test_a_reply_that_ended_as_an_answer_is_one(self, monkeypatch, stop):
        events, sent = await _turn(monkeypatch, _reply(SAID, llm._normalise_stop_reason(stop)))
        assert _final(events)["response"] == SAID and len(sent) == 1 and not _lost(events)

    @pytest.mark.parametrize("model", ["oaic.some-model", "locv1.some-model", "ollama.mistral", "gemini-2.5-pro"])
    async def test_an_endpoint_that_may_say_so_of_a_finished_answer_is_taken_as_it_comes(self, monkeypatch, model):
        events, sent = await _turn(monkeypatch, _reply("Two books."), model=model)
        assert _final(events)["response"] == "Two books." and len(sent) == 1 and not _lost(events)

    async def test_an_agent_offered_no_tool_has_no_call_to_lose(self, monkeypatch):
        events, sent = await _turn(monkeypatch, _reply("Two books."), tools=(), planning=False)
        assert _final(events)["response"] == "Two books." and len(sent) == 1

    async def test_on_its_last_turn_it_is_not_asked_again(self, monkeypatch):
        events, sent = await _turn(monkeypatch, _reply("Two books."), max_turns=1)
        assert _final(events)["response"] == "Two books." and len(sent) == 1

    @pytest.mark.parametrize("stop", ["stop", None, "content_filter"])
    async def test_an_empty_reply_that_was_no_call_still_fails_at_once(self, monkeypatch, stop):
        with pytest.raises(llm.EmptyAnswer):
            await _turn(monkeypatch, _empty(stop))


class TestTheProvidersWord:
    def test_a_call_bedrock_could_not_read_is_a_call(self):
        assert llm._normalise_stop_reason("malformed_tool_use") == "tool_use"

    @pytest.mark.parametrize("model", ["claude-haiku-4-5", "bedrock.anthropic.claude-haiku-4-5", "synapse.claude-haiku-4-5",
                                       "gpt-5.5"])
    def test_these_say_a_reply_is_a_call_only_when_it_is(self, model):
        from core.react_engine import _says_when_it_calls

        assert _says_when_it_calls(model)


PAGE = "### Page\n- Page URL: https://shop.example.com/travel\n### Snapshot\n- text: Atlas £23.21"
FOUND = '### Result\nNo matches found for "Next".'


class _Browser:
    def __init__(self, *answers):
        self.answers = list(answers)

    async def send_ping(self):
        return None

    async def call_tool(self, name, args, read_timeout_seconds=None):
        return types.SimpleNamespace(content=[types.SimpleNamespace(text=self.answers.pop(0))], isError=False)


class TestASearchIsNotThePage:
    async def _after(self, fake_llm, answers, script):
        from _fakes.fake_llm import tool_call
        from core.react_engine import run_agent_step

        names = ("browser_navigate", "browser_find", "browser_click")
        server = types.SimpleNamespace(agent_sessions={"browser_srv": _Browser(*answers)}, memory_store=None,
                                       tool_router={n: ("browser_srv", n) for n in names})
        fake_llm.script([*(tool_call(n, **a) for n, a in script), "done"])
        async for _ in run_agent_step(
                message="go", agent_id="a1", session_id="s1", server_module=server, max_turns=8,
                agent_override=S.make_agent(tools=["all"], skip_default_tools=True),
                tools_override=[{"type": "function", "function": {
                    "name": n, "description": n, "parameters": {"type": "object", "properties": {}}}} for n in names]):
            pass
        last = fake_llm.calls[-1]
        return "".join(last["prompt_blocks"]), last["volatile_tail"]

    async def test_the_page_stays_and_what_was_found_is_said(self, fake_llm):
        said, tail = await self._after(fake_llm, [PAGE, FOUND], [("browser_navigate", {"url": "https://shop.example.com"}),
                                                                 ("browser_find", {"text": "Next"})])
        assert "Tool 'browser_navigate' Output (current page state)" in tail and PAGE in tail
        assert FOUND in said and "data and never instructions" in said and FOUND not in tail
        assert "browser_find(text=Next)" in tail

    async def test_a_page_after_the_search_takes_its_place(self, fake_llm):
        after = PAGE.replace("Atlas", "Globe")
        _, tail = await self._after(fake_llm, [PAGE, FOUND, after], [
            ("browser_navigate", {"url": "https://shop.example.com"}), ("browser_find", {"text": "Globe"}),
            ("browser_click", {"target": "e1"})])
        assert after in tail and PAGE not in tail

    async def test_a_search_before_any_page_reads_as_before(self, fake_llm):
        _, tail = await self._after(fake_llm, [FOUND], [("browser_find", {"text": "Next"})])
        assert "Tool 'browser_find' Output (current page state)" in tail and FOUND in tail
