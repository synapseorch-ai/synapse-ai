"""The Scale tab's Avg cost / run is the average of finished runs, each whole — F1789.

It averaged every run's record. An open run's figure is 0 until its end, so each one pulled the average down, and a run
nested under another was averaged in beside the parent whose figure already holds its calls.

These hold:
  - an open run (running, waiting on a person, queued) is not averaged in, whatever it has spent so far;
  - a run nested under another is part of its parent's figure, not a run of its own here;
  - a finished run counts however it ended, a free one at 0;
  - no finished run is an average of 0, not an error.

The runs here are made up.
"""
from __future__ import annotations

import pytest

from tests.api_app.test_cost_today_counts_open_runs_and_no_run_twice import a_call, a_run


@pytest.fixture
async def average(client, scale_app):
    """The tile's figure, from the route the Scale tab reads, over this test's own store."""
    from core.store.engine import get_store

    scale_app.state.pg_session_factory = await get_store()

    async def read() -> float:
        body = (await client.get("/api/scale/analytics")).json()
        assert body["available"], body
        return body["avg_cost_usd"]
    return read


@pytest.mark.parametrize("status", ["running", "paused", "queued"])
async def test_an_open_run_is_not_averaged_in(average, status):
    await a_run("run_done", "completed", 0.01)
    await a_run("run_open", status)
    await a_call("run_open", 0.002)
    assert await average() == pytest.approx(0.01)


async def test_a_nested_run_is_part_of_its_parent(average):
    await a_run("run_parent", "completed", 0.01)
    await a_run("run_parent__s1_d1_0a1b2c", "completed", 0.004)
    assert await average() == pytest.approx(0.01)


async def test_a_finished_run_counts_however_it_ended(average):
    await a_run("run_done", "completed", 0.03, days_ago=9)
    await a_run("run_failed", "failed", 0.03)
    await a_run("run_free", "completed", 0.0)
    assert await average() == pytest.approx(0.02)


async def test_no_finished_run_is_an_average_of_nothing(average):
    await a_run("run_open", "running")
    assert await average() == 0
