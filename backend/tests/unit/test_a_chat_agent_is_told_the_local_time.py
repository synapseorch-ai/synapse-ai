"""A chat or phone agent is told the day of the week and the server's own time, as a workflow's steps are (F1804).

It read the date and time in UTC with no weekday, so on a Monday afternoon in New York an agent that knew the opening
hours told a caller the shop was closed.
"""
from __future__ import annotations

import time

import pytest

from core.orchestration.context import datetime_context
from core.tools import build_volatile_tail


@pytest.fixture
def in_new_york(monkeypatch):
    # Only TZ is put back here: the other fixtures' patches stay until their own teardowns (F1850).
    with monkeypatch.context() as patched:
        patched.setenv("TZ", "America/New_York")
        time.tzset()
        yield
    time.tzset()


def test_it_is_the_same_block_a_workflow_step_reads(in_new_york):
    for _ in range(3):  # the minute can turn between the two reads
        step, tail = datetime_context().strip(), build_volatile_tail("s", None, 5, 10)
        if step in tail:
            break
    assert step in tail
    assert "**Timezone:** E" in tail and "UTC" not in tail


def test_the_turn_budget_still_follows_it():
    tail = build_volatile_tail("s", None, 5, 10)
    assert tail.startswith("### CURRENT DATE & TIME CONTEXT") and "### TURN BUDGET" in tail
