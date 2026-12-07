"""The Scale tab's Cost today counts what open runs have spent so far, and no run twice — F1779.

It summed the figure on every run started today. A run's figure is written at its end, so one still open (running,
waiting on a person, queued) counted as $0 whatever its calls had cost. A run started by another run's step has a
record of its own while its parent's figure already holds its calls, so a finished pair was counted twice.

These hold:
  - an open run counts what its calls have spent so far, the runs nested under it included;
  - a run nested under another is counted in its parent's figure and nowhere else, open or finished;
  - a finished run counts as its end wrote it, and a run started before today does not count;
  - an open run's spend that cannot be read leaves the finished runs' sum, not an error.

The runs and calls here are made up.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.models_orchestration import OrchestrationRun
from core.orchestration.state import SharedState


async def a_run(run_id: str, status: str, cost: float = 0.0, *, days_ago: int = 0) -> None:
    from sqlalchemy import update

    from core.store import session
    from core.store.models import OrchestrationRunDB

    await SharedState(OrchestrationRun(run_id=run_id, orchestration_id="orch_harbor_pine", status=status,
                                       shared_state={}, total_cost_usd=cost)).checkpoint()
    if days_ago:
        async with session() as s:
            await s.execute(update(OrchestrationRunDB).where(OrchestrationRunDB.run_id == run_id)
                            .values(created_at=datetime.now(UTC) - timedelta(days=days_ago)))


async def a_call(run_id: str, cost: float) -> None:
    from core.store import usage as usage_store

    await usage_store.append({
        "timestamp": datetime.now(UTC), "model": "claude-haiku-5-5", "provider": "anthropic", "source": "orchestration",
        "run_id": run_id, "agent_id": "agent_desk", "input_tokens": 100, "output_tokens": 10, "total_tokens": 110,
        "estimated_cost": cost})


@pytest.fixture
async def cost_today(client, scale_app):
    """The tile's figure, from the route the Scale tab reads, over this test's own store."""
    from core.store.engine import get_store

    scale_app.state.pg_session_factory = await get_store()

    async def read() -> float:
        body = (await client.get("/api/scale/analytics")).json()
        assert body["available"], body
        return body["total_cost_usd_today"]
    return read


@pytest.mark.parametrize("status", ["running", "paused", "queued"])
async def test_an_open_run_counts_what_it_has_spent_so_far(cost_today, status):
    await a_run("run_done", "completed", 0.01)
    await a_run("run_open", status)
    await a_call("run_open", 0.002)
    await a_call("run_open", 0.003)
    assert await cost_today() == pytest.approx(0.015)


async def test_a_finished_run_and_the_run_nested_under_it_count_once(cost_today):
    await a_run("run_parent", "completed", 0.01)           # its figure holds the nested run's calls
    await a_run("run_parent__s1_d1_0a1b2c", "completed", 0.004)
    assert await cost_today() == pytest.approx(0.01)


@pytest.mark.parametrize("nested", ["running", "completed"])
async def test_an_open_run_counts_its_nested_runs_calls_once(cost_today, nested):
    await a_run("run_parent", "running")
    await a_run("run_parent__s1_d1_0a1b2c", nested, 0.004 if nested == "completed" else 0.0)
    await a_call("run_parent", 0.001)
    await a_call("run_parent__s1_d1_0a1b2c", 0.004)
    assert await cost_today() == pytest.approx(0.005)


async def test_a_finished_run_counts_as_its_end_wrote_it(cost_today):
    await a_run("run_done", "completed", 0.01)
    await a_run("run_failed", "failed", 0.02)
    await a_call("run_done", 5.0)
    assert await cost_today() == pytest.approx(0.03)


async def test_a_run_started_before_today_does_not_count(cost_today):
    await a_run("run_old", "completed", 1.0, days_ago=2)
    await a_run("run_old_open", "paused", days_ago=2)
    await a_call("run_old_open", 1.0)
    await a_run("run_new", "completed", 0.01)
    assert await cost_today() == pytest.approx(0.01)


async def test_nothing_started_today_is_nothing_spent(cost_today):
    assert await cost_today() == 0


async def test_an_open_runs_spend_that_cannot_be_read_leaves_the_rest(cost_today, monkeypatch):
    from core.store import usage as usage_store

    async def down(_ids):
        raise RuntimeError("the usage log is busy")

    await a_run("run_done", "completed", 0.01)
    await a_run("run_open", "running")
    monkeypatch.setattr(usage_store, "spent_by_run", down)
    assert await cost_today() == pytest.approx(0.01)
