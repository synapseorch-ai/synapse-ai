"""A build stopped by the workspace's workflow limit says so (F1886).

A host that limits workflows gives the builder a sentence saying what the plan holds and the ways out. The step that
stops the build put it in a key nothing showed, and the closing step printed the run's own record instead, which starts
as "I didn't find something to build or change in what you asked". So a person who asked plainly for a workflow was told
their words were the problem, and asking again in other words ended the same way.
"""
from __future__ import annotations

import json

import pytest

from core.native_builder.seed import bundled_definitions
from core.orchestration import run_writes
from test_an_exhausted_route_fails_the_run import driver, worker  # noqa: F401 — fixtures

REASON = "The Free plan includes 3 workflows. Delete one, or upgrade."


def _steps() -> dict[str, dict]:
    return {s["id"]: s for s in bundled_definitions()["orchestration"]["steps"]}


def _next(step: dict) -> set[str]:
    out = {step.get(k) for k in ("next_step_id", "if_true_step_id", "if_false_step_id", "switch_default_step_id",
                                 "on_exhausted_step_id")}
    return {s for s in out | set((step.get("switch_cases") or {}).values()) | set((step.get("route_map") or {}).values())
            if s}


async def _ends(driver, run_id: str, room: dict) -> tuple[list[str], str]:
    """The builder's own room check and what follows a full plan, run by the engine."""
    from core.orchestration.state import SharedState

    steps = _steps()
    keep, todo = {"step_plan_room"}, [steps["step_plan_room"]["if_false_step_id"]]
    while todo:
        if (sid := todo.pop()) in steps and sid not in keep:
            keep.add(sid)
            todo += _next(steps[sid])
    going_on = steps["step_plan_room"]["if_true_step_id"]
    graph = {**bundled_definitions()["orchestration"], "id": "orch_f1886", "entry_step_id": "step_plan_room",
             "steps": [steps[s] for s in sorted(keep)] + [
                 {"id": going_on, "name": "Goes On", "type": "print", "print_content": "planning",
                  "output_key": "summary", "next_step_id": "step_end"}]}
    assert await driver.start(graph, run_id, initial_state={"plan_room": room}) == "completed"
    run = (await SharedState.restore(run_id)).run
    return [h["step_id"] for h in run.step_history], str(run.shared_state.get("summary"))


async def test_the_last_words_are_the_hosts_reason(driver):
    ran, said = await _ends(driver, "run_f1886_full", {"orchestrations_left": 0, "reason": REASON})
    assert "step_plan_full" in ran
    assert said == f"Nothing was built. {REASON}"
    assert run_writes.NOTHING_DONE_WHY not in said and "STOPPED" not in said


@pytest.mark.parametrize("room", [{"orchestrations_left": 1, "reason": ""}, {"orchestrations_left": -1, "reason": ""}])
async def test_a_plan_with_room_goes_on(driver, room):
    ran, said = await _ends(driver, f"run_f1886_{room['orchestrations_left']}", room)
    assert "step_plan_full" not in ran and said == "planning"


def test_no_route_ends_on_the_runs_record_without_a_step_that_can_say_why():
    """The record says why nothing changed only when a builder tool failed, or stopped, on the way to it: so what leads
    to a step that prints it is such a tool, never a check in the graph that stops the build itself."""
    from core import builder_tools
    from core.native_builder import build_plan, change_tools  # noqa: F401 — register their tools

    steps = _steps()
    into: dict[str, set[str]] = {}
    for sid, step in steps.items():
        for target in _next(step):
            into.setdefault(target, set()).add(sid)
    prints = [s for s, step in steps.items() if step["type"] == "print" and "run_changes" in json.dumps(step)]
    assert prints
    wrong = []
    for start in prints:
        seen, todo = set(), [start]
        while todo:
            for sid in into.get(todo.pop(), ()):
                if sid in seen:
                    continue
                seen.add(sid)
                if steps[sid]["type"] == "tool":
                    if steps[sid]["forced_tool"] not in builder_tools.BUILDER_TOOL_NAMES:
                        wrong.append(f"{start}: {sid} runs {steps[sid]['forced_tool']}")
                elif steps[sid]["type"] in ("switch", "if_else"):
                    todo.append(sid)
                else:
                    wrong.append(f"{start}: reached from {sid} ({steps[sid]['type']})")
    assert not wrong, wrong


def test_every_step_of_the_builder_can_be_reached():
    orch = bundled_definitions()["orchestration"]
    steps, seen, todo = _steps(), set(), [orch["entry_step_id"]]
    while todo:
        sid = todo.pop()
        if sid in steps and sid not in seen:
            seen.add(sid)
            todo += [t for t in steps if f'"{t}"' in json.dumps({k: v for k, v in steps[sid].items() if k != "id"})]
    assert set(steps) - seen == set()
