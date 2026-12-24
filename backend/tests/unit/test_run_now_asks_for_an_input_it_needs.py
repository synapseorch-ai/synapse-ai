"""Run now opens the input box when the workflow reads its input and none is given (F1888).

The button runs at once with the input as it stands, and the box sits behind the chevron beside it. A person who pressed
Run now expecting to be asked started a run with nothing in it, and paid for its model calls. A workflow that reads no
input still runs at one press, as does one whose input is already written; and the box's own Run goes ahead either way.

OSS has no unit runner for its TypeScript, so the pattern is read from the source and tried here.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src" / "components" / "orchestration"


def _reads(steps: list[dict]) -> bool:
    text = (SRC / "graph.ts").read_text("utf-8")
    found = re.search(r"const RUN_INPUT = /(.+?)/;", text)
    assert found, "graph.ts names no RUN_INPUT pattern"
    assert "return RUN_INPUT.test(JSON.stringify(orch.steps ?? []));" in text, "readsRunInput is RUN_INPUT's test"
    return bool(re.search(found.group(1), json.dumps(steps)))


@pytest.mark.parametrize("step", [
    {"type": "llm", "prompt_template": "Draft a reply to {{ state.user_input }}"},
    {"type": "llm", "prompt_template": "Draft a reply to {state.user_query}"},
    {"type": "agent", "prompt_template": "Triage it.", "input_keys": ["user_input"]},
    {"type": "transform", "transform_code": 'rows = json.loads(state["user_input"])'},
    {"type": "tool", "tool_arguments": {"text": "{{ state.user_input }}"}},
])
def test_a_step_that_reads_the_runs_input_needs_it(step):
    assert _reads([step])


@pytest.mark.parametrize("steps", [
    [], [{"type": "llm", "prompt_template": "Write the weekly brief.", "input_keys": ["notes"]}],
    [{"type": "transform", "transform_code": "result = state['user_inputs_seen']"}],
])
def test_a_workflow_that_reads_none_does_not(steps):
    assert not _reads(steps)


def test_run_now_opens_the_box_only_when_the_input_is_needed_and_missing():
    bar = (SRC / "workbench" / "TopBar.tsx").read_text("utf-8")
    body = bar[bar.index("function RunNow("):]
    assert "const asks = blocked === 0 && !!runInput?.needed && !text;" in body
    assert "onClick={asks ? () => setOpen(true) : onRun}" in body
    assert re.search(r"onClick=\{run\}[^>]*>\s*<Play", body), "the box's own Run goes ahead, with input or without"


def test_the_canvas_says_whether_it_is_needed_on_every_host():
    canvas = (SRC / "CanvasWorkbench.tsx").read_text("utf-8")
    assert "needed: readsRunInput(orchestration)" in canvas
