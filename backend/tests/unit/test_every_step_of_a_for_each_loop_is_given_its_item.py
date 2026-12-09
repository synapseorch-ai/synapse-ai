"""A for-each loop's body step is given the loop's item on every iteration, the first included (F1805).

The item reached a body step only where its prompt or its input keys named it, or, from the second iteration on, in one
line cut at 500 characters. A Tool step with neither has a model write its call from nothing but the run's own input: a
loop over the approved emails could not write its first send, and a later one would have sent the start of its text.

So a body step that reads none of the item is given it in full. A step that names the item, or a part of it, has chosen
what it reads and gets no second copy; one that works from another step's answer gets a short copy, so a loop over long
documents does not pay for each document twice.
"""
from __future__ import annotations

import json
import types

import httpx
import pytest

from _fakes import seed as S
from _fakes.fake_llm import tool_call

HEADING = "## THIS ITERATION'S ITEM"
LONG_BODY = "Dear Marta, " + "the Thursday roast leaves on Friday morning. " * 40 + "Kind regards, Harbor & Pine"
EMAILS = [
    {"to": "marta@vellamar.example", "subject": "Your quote Q-1041", "text": LONG_BODY},
    {"to": "ivo@northquay.example", "subject": "Your quote Q-1042", "text": "Hello Ivo, " + LONG_BODY},
]


@pytest.fixture
def sent(monkeypatch):
    """What an HTTP tool was called with, in order."""
    import core.http_tool as http_tool

    calls: list[dict] = []

    async def send(client, tool, args, variables, **kw):
        calls.append(args)
        return httpx.Response(200, text="{}", request=httpx.Request("POST", tool["url"]))

    monkeypatch.setattr(http_tool, "send", send)
    return calls


async def _send_tool():
    from core.routes.tools import _upsert_custom_tools

    await _upsert_custom_tools([{
        "name": "send_email", "description": "Sends an email.", "tool_type": "http", "method": "POST",
        "url": "https://relay.harborpine.example/send",
        "inputSchema": {"type": "object", "required": ["to", "subject", "text"], "properties": {
            "to": {"type": "string"}, "subject": {"type": "string"}, "text": {"type": "string"}}}}])


async def _run(items: list, *body: dict, loop: dict | None = None) -> None:
    from core.models_orchestration import Orchestration
    from core.orchestration.engine import OrchestrationEngine

    orch = {
        "id": "orch_f1805", "name": "Quote follow-ups", "entry_step_id": "each",
        "state_schema": {"emails": {"type": "list", "default": items}},
        "steps": [{"id": "each", "name": "Each email", "type": "loop", "loop_over": "state.emails",
                   "loop_step_ids": [s["id"] for s in body], "next_step_id": None, **(loop or {})},
                  *({"next_step_id": None, **s} for s in body)],
    }
    server = types.SimpleNamespace(agent_sessions={}, memory_store=None, tool_router={})
    engine = OrchestrationEngine(Orchestration.model_validate(orch), server)
    [ev async for ev in engine.run("Follow up on the open quotes", run_id="run_f1805")]


def _llm(step_id: str, prompt: str = "", **extra) -> dict:
    return {"id": step_id, "name": step_id.title(), "type": "llm", "model": "claude-x", "prompt_template": prompt,
            "output_key": step_id, **extra}


def _prompts(fake_llm) -> list[str]:
    return [str(c.get("prompt_msg") or "") for c in fake_llm.calls]


SEND = {"id": "send", "name": "Send", "type": "tool", "forced_tool": "send_email", "model": "claude-x",
        "input_keys": ["user_input"], "output_key": "send"}


async def test_a_tool_step_with_no_prompt_is_given_each_email_in_full(fake_llm, sent):
    await _send_tool()
    fake_llm.script([tool_call("send_email", **e) for e in EMAILS])
    await _run(EMAILS, SEND)
    assert [c["to"] for c in sent] == [e["to"] for e in EMAILS]
    for email, prompt in zip(EMAILS, _prompts(fake_llm), strict=True):
        assert HEADING in prompt
        assert json.dumps(email, ensure_ascii=False) in prompt, "the item is not there in full"


async def test_a_loops_own_item_key_is_followed(fake_llm, sent):
    await _send_tool()
    fake_llm.script([tool_call("send_email", **EMAILS[0])])
    await _run(EMAILS[:1], SEND, loop={"loop_item_key": "email"})
    assert EMAILS[0]["to"] in _prompts(fake_llm)[0]


async def test_a_model_step_with_no_prompt_is_given_its_item_the_first_time_too(fake_llm):
    fake_llm.script(["one", "two"])
    await _run(["A-1042", "A-2001"], _llm("note"))
    first, second = _prompts(fake_llm)
    assert f"{HEADING}\nA-1042" in first
    assert f"{HEADING}\nA-2001" in second


async def test_a_tool_step_reading_the_step_before_it_still_gets_the_whole_item(fake_llm, sent):
    await _send_tool()
    fake_llm.script(["Friendly.", tool_call("send_email", **EMAILS[0])])
    await _run(EMAILS[:1], _llm("tone", "Tone for {{ state.loop_item.subject }}"),
               {**SEND, "input_keys": ["user_input", "tone"]})
    assert json.dumps(EMAILS[0], ensure_ascii=False) in _prompts(fake_llm)[1]


@pytest.mark.parametrize("step", [
    _llm("note", "Summarise {{ state.loop_item }}"),
    _llm("note", "A title for {{ state.loop_item.subject }}"),
    _llm("note", "Summarise it", input_keys=["loop_item"]),
], ids=["whole", "a field", "an input key"])
async def test_a_step_that_names_its_item_is_not_given_a_second_copy(fake_llm, step):
    fake_llm.script(["ok"])
    await _run(EMAILS[:1], step)
    assert HEADING not in _prompts(fake_llm)[0]


async def test_a_step_working_from_another_steps_answer_gets_a_short_copy(fake_llm):
    document = "START " + "a long page of text " * 3_000 + "END"
    fake_llm.script(["A summary.", "A headline."])
    await _run([document], _llm("summary", "Summarise {{ state.loop_item }}"),
               _llm("headline", "A headline for {{ state.summary }}"))
    prompt = _prompts(fake_llm)[1]
    assert f"{HEADING}\nSTART" in prompt
    assert len(prompt) < 9_000


async def test_a_count_loop_has_no_item_to_give(fake_llm):
    fake_llm.script(["one", "two"])
    await _run(["x"], _llm("note", "Go on"), loop={"loop_over": None, "loop_count": 2})
    assert all(HEADING not in p for p in _prompts(fake_llm))
