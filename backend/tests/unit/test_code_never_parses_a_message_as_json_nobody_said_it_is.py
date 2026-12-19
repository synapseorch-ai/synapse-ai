"""Code that parses the run's message as JSON goes back to the planner unless the person said it is JSON (F1867).

A workflow the shop starts with each refund request was planned with a first step that did
`json.loads(state['user_input'])`; the person had described the message in words, and the card's "What I assumed"
said JSON. The run's first real message stopped it. The practice run gives the message as text, and filed the parse
failure under "depends on the made-up value". A run starts with its message in words, so parsing it as JSON is a guess
at its shape: it goes back, unless the person's words say the message is JSON. Code that reads the message as words,
or parses JSON some other step made, is not this.

Code here runs on this computer for the test (`_Here`); the product runs it only where no network is promised.
"""
from __future__ import annotations

import dataclasses

import pytest

from core.native_builder import build_plan, practice_run


class _Here:
    async def run(self, request):
        from core.execution import HostRunner, Network

        return await HostRunner().run(dataclasses.replace(request, network=Network.INTERNET))


@pytest.fixture(autouse=True)
def here():
    practice_run.set_runner(_Here())
    yield
    practice_run.set_runner(practice_run.OFF)


def _code(code: str, sid: str = "parse", nxt: str = "end") -> dict:
    return {"id": sid, "type": "transform", "name": "Read the request", "does": "Reads the request",
            "config": {"transform_code": code}, "next": nxt}


def _plan(*steps: dict) -> dict:
    return {"kind": "create", "title": "Refund review", "summary": "Checks each refund request.", "steps": list(steps)}


async def _back(plan: dict, said: str) -> list[str]:
    found = await build_plan.examine(plan, None, ws=build_plan.Workspace(), state={"user_message": said})
    return [line for line in found.practice if "parses the run's message as JSON" in line]


PARSES = ("import json\nd = state['user_input']\nif isinstance(d, str):\n    d = json.loads(d)\n"
          "result = {'request_id': d.get('request_id', '')}")
WORDS = "Our shop starts it with each refund request; the message has the request's id and what happened."


async def test_parsing_a_message_described_in_words_goes_back():
    [line] = await _back(_plan(_code(PARSES)), WORDS)
    assert line.startswith("step parse: its code parses the run's message as JSON") and "output_fields" in line


async def test_a_message_the_person_said_is_json_may_be_parsed():
    assert await _back(_plan(_code(PARSES)), "Our shop posts each refund request as a JSON object.") == []


async def test_code_reading_the_message_as_words_is_not_this():
    words = "lines = str(state['user_input']).splitlines()\nresult = {'first': lines[0] if lines else ''}"
    assert await _back(_plan(_code(words)), WORDS) == []


async def test_parsing_json_another_step_wrote_is_not_this():
    made = {"id": "made", "type": "transform", "name": "Make it", "does": "Makes it",
            "config": {"transform_code": "result = 'not json at all'"}, "next": "parse"}
    other = "import json\nresult = json.loads(state['made'])"
    assert await _back(_plan(made, _code(other)), WORDS) == []
