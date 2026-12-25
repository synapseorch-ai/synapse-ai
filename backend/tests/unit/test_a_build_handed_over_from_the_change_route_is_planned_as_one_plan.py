"""A build the change route hands over is planned as a plan the next time, not written as a change again (F1876).

F1865 hands an agent and the tools it uses, asked for as a change, to the build route. The planner's next pass is the
same planner, told only what the check said of a change. Nothing there said why it came back, so it could write the
same change again: three times in one run, and the builder gave up ("we went back and forth"). The check now says
what to send instead, a plan with `submit_plan`, naming what the change would have made, beside anything else it said.
"""
from __future__ import annotations

import json

from core import builder_tools  # noqa: F401 — the builder's tool modules load in their own order first
from tests.unit.test_an_agent_and_its_tools_asked_as_a_change_go_to_the_build import AGENT, IMPORT, POLICY, _checked


async def test_the_hand_over_says_to_send_it_as_a_plan_naming_what_it_makes(client):
    out, _ = await _checked("builder_f1876_a", [IMPORT, AGENT, POLICY])
    assert out["outcome"] == "steps", out
    said = out["say"]
    assert "submit_plan" in said and "not as a change" in said, said
    assert "Harbor Shop Assistant" in said and "Harbor Shop API" in said, said


async def test_the_planners_next_pass_reads_it(client):
    """What the check says of a change is in the planner's prompt on its next pass."""
    from pathlib import Path

    import core.native_builder as nb

    doc = json.loads((Path(nb.__file__).parent / "orchestration.json").read_text())
    [plan] = [s for s in doc["steps"] if s["id"] == "step_plan"]
    assert "{{ state.change_checked.say }}" in plan["prompt_template"]


async def test_a_change_that_is_not_a_build_says_nothing_of_a_plan(client):
    out, _ = await _checked("builder_f1876_b", [AGENT])
    assert "submit_plan" not in (out.get("say") or ""), out
