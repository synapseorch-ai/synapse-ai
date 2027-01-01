"""A browser its host will not give ends the work there, in the host's words (F1909).

A host can have the browser in chat only on a plan, so every browser call of a workflow's run is refused, and always
will be. The agent read "Synapse's browser is not available: …" as something that might pass: it tried the page, a
snapshot, a search and the page again, each a paid model call, and could end by reporting that it found nothing. An
agent with other tools still goes on with those, and is told never to answer as if it had seen the page.
"""
from __future__ import annotations

import types

import pytest

from _fakes import seed as S
from _fakes.fake_llm import tool_call
from core import try_stronger
from core.browser import client
from core.orchestration.steps import _no_answer_reason

WHY = "On the Starter plan the browser works in chat, not in workflow runs. Upgrade to Pro."
NAMES = ("browser_navigate", "browser_snapshot", "read_note")


class _Hosts:
    """A host that opens no browser, and how often it was asked."""

    def __init__(self, error):
        self.error, self.asked = error, 0

    async def ping(self):
        return None

    async def host_for(self, owner, *, opening):
        if not opening:
            return None
        self.asked += 1
        raise self.error


class _Notes:
    async def send_ping(self):
        return None

    async def call_tool(self, name, args, read_timeout_seconds=None):
        return types.SimpleNamespace(content=[types.SimpleNamespace(text="The note says 26.08.")], isError=False)


async def _run(fake_llm, error, script, **agent_fields):
    from core.react_engine import run_agent_step

    hosts = _Hosts(error)
    server = types.SimpleNamespace(
        agent_sessions={client.SERVER_NAME: client.BrowserTools(hosts=hosts), "notes": _Notes()}, memory_store=None,
        tool_router={n: ("notes" if n == "read_note" else client.SERVER_NAME, n) for n in NAMES})
    fake_llm.script(script)
    agent = S.make_agent(**{"tools": ["browser_navigate", "browser_snapshot"], "skip_default_tools": True, **agent_fields})
    events = [e async for e in run_agent_step(
        message="Find the price.", agent_id="a1", session_id="s1", run_id="r1", server_module=server, max_turns=9,
        agent_override=agent, tools_override=[{"type": "function", "function": {
            "name": n, "description": n, "parameters": {"type": "object", "properties": {}}}}
            for n in NAMES if n in agent["tools"]])]
    return events, hosts, [e for e in events if e.get("type") == "final"][-1]


GO = tool_call("browser_navigate", url="https://shop.example.com")
LOOK = tool_call("browser_snapshot")


class TestItEndsThere:
    @pytest.mark.parametrize("kind", ["conversational", "browser"])
    async def test_an_agent_with_only_the_browser_stops_at_the_first(self, fake_llm, kind):
        events, hosts, final = await _run(fake_llm, client.BrowserNotAllowed(WHY), [GO, LOOK, GO, "Nothing found."],
                                          type=kind)
        assert final["response"] == WHY and final["no_answer"] == {"why": "no_browser", "said": WHY}
        assert hosts.asked == 1 and len(fake_llm.calls) == 1

    async def test_its_step_fails_in_the_hosts_words(self):
        assert _no_answer_reason("Read the shop", {"why": "no_browser", "said": WHY}) == (
            f"Agent step 'Read the shop' stopped: {WHY}")

    def test_and_no_stronger_model_is_offered_for_it(self):
        assert "no_browser" in try_stronger.CAPPED


class TestAnAgentWithOtherTools:
    async def test_goes_on_with_those_and_is_told(self, fake_llm):
        _, hosts, final = await _run(fake_llm, client.BrowserNotAllowed(WHY), [GO, tool_call("read_note"), "26.08"],
                                     tools=["browser_navigate", "browser_snapshot", "read_note"])
        assert final["response"] == "26.08" and "no_answer" not in final and hosts.asked == 1
        after = fake_llm.calls[1]
        assert [t["function"]["name"] for t in after["tools"]] == ["read_note"]
        said = "".join(after["prompt_blocks"])
        assert WHY in said and "never answer as if you had seen a page you did not open" in said

    async def test_one_that_asks_for_a_browser_again_stops(self, fake_llm):
        _, hosts, final = await _run(fake_llm, client.BrowserNotAllowed(WHY), [GO, LOOK, "Nothing found."],
                                     tools=["browser_navigate", "browser_snapshot", "read_note"])
        assert final["response"] == WHY and len(fake_llm.calls) == 2


class TestWhatMayPassIsTriedAgain:
    @pytest.mark.parametrize("error", [client.BrowserUnavailable("2 of 2 browsers are already open."),
                                       RuntimeError("the browser did not start")])
    async def test_any_other_refusal_reads_as_before(self, fake_llm, error):
        _, hosts, final = await _run(fake_llm, error, [GO, LOOK, "I could not open it."])
        assert final["response"] == "I could not open it." and "no_answer" not in final
        assert hosts.asked == 2 and f"Synapse's browser is not available: {error}" in "".join(
            fake_llm.calls[1]["prompt_blocks"])


async def test_a_browser_step_fails_in_the_hosts_words_too():
    """Its replay opens the browser itself: the refusal is raised, and the step fails with it."""
    tools = client.BrowserTools(hosts=_Hosts(client.BrowserNotAllowed(WHY)))
    with pytest.raises(client.BrowserNotAllowed, match="works in chat"):
        await tools.replay_for_step("run:r1", {"id": "rec1"}, [], {})
