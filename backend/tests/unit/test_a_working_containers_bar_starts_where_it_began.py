"""A Parallel or Loop still working is drawn from where it began, not from what finished inside it — F1790.

The step a live run is in has no history entry until it ends, so the timeline draws it from the newest end so far. A
branch that had finished inside a working Parallel is such an end, so the Parallel's bar began there: after the branches
it holds, and shorter than the time it had been working.

These hold:
  - a working Parallel, or Loop, starts where the step before it ended, at any depth of what it holds;
  - with no step before it, it starts where the run did;
  - a step that holds nothing is drawn as it was, from the newest end;
  - one that has already run once starts after its own last pass.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from tests.unit.test_an_open_run_says_what_it_has_spent import node  # noqa: F401 — the fixture

T0 = datetime(2026, 3, 9, 10, 0, 0, tzinfo=UTC)


def at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat()


def entry(step_id: str, start: float, end: float) -> dict:
    return {"step_id": step_id, "step_name": step_id.title(), "status": "completed", "started_at": at(start), "ended_at": at(end)}


AGENT = {"type": "agent"}
WORKFLOW = {"id": "w", "name": "W", "entry_step_id": "triage", "steps": [
    {"id": "triage", "name": "Triage", **AGENT},
    {"id": "par", "name": "Par", "type": "parallel", "parallel_branches": [["north"], ["again"]]},
    {"id": "north", "name": "North", **AGENT},
    {"id": "again", "name": "Again", "type": "loop", "loop_count": 3, "loop_step_ids": ["south"]},
    {"id": "south", "name": "South", **AGENT},
    {"id": "send", "name": "Send", **AGENT},
]}


def starts(node, current: str, history: list[dict]) -> dict:
    run = {"id": "run_desk", "status": "running", "currentStepId": current, "startedAt": at(0), "endedAt": None, "history": history}
    rows = node(f"return M.timelineRows({json.dumps(run)}, {json.dumps(WORKFLOW)}, [], Date.parse({json.dumps(at(60))}))"
                ".rows.map((row) => [row.key === 'current' ? 'now:' + row.stepId : row.stepId, row.start]);")
    return dict(rows) | {"order": [name for name, _ in rows]}


def test_a_working_parallel_starts_where_the_step_before_it_ended(node):
    seen = starts(node, "par", [entry("triage", 0, 4), entry("north", 4, 20)])
    assert seen["now:par"] == 4
    assert seen["order"] == ["triage", "now:par", "north"], "a container comes before what ran inside it"


def test_what_a_loop_inside_it_has_finished_does_not_move_it(node):
    assert starts(node, "par", [entry("triage", 0, 4), entry("south", 4, 9), entry("south", 9, 15)])["now:par"] == 4


def test_a_working_loop_starts_where_it_began(node):
    assert starts(node, "again", [entry("triage", 0, 4), entry("south", 4, 9)])["now:again"] == 4


def test_with_no_step_before_it_it_starts_with_the_run(node):
    assert starts(node, "par", [entry("north", 1, 20)])["now:par"] == 0


def test_a_step_that_holds_nothing_starts_at_the_newest_end(node):
    assert starts(node, "send", [entry("triage", 0, 4), entry("north", 4, 20)])["now:send"] == 20


def test_its_second_time_round_starts_after_its_first(node):
    history = [entry("triage", 0, 4), entry("north", 4, 20), entry("par", 4, 21), entry("north", 21, 30)]
    assert starts(node, "par", history)["now:par"] == 21
