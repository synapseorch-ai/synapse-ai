"""A run that ends outside the engine's own end keeps what its calls spent (F1775).

A run's tokens and model cost are summed at its end, by the engine as it finishes. A run can also end where the
engine's end never runs: cancelled while it waits on a person (its loop ended at the pause) or while a call is in
flight (the cancel leaves the loop before its end), stopped with the parent it is nested under, failed by the
startup sweep after a restart, or failed by a worker outside any step. Each wrote its ending on the record and kept
the 0 it held while open. So a run that read "$0.0039 so far" while it waited read "$0" once cancelled: its figure
went back to nothing, though nothing it spent was given back.

These hold, for each of those ends: the run keeps what its calls spent, the runs nested under it included, as the
engine's end would have counted them; never less than what its record already held; a run that called nothing
stays at nothing; and every read of the run says the same figure after its end as it said just before.

The runs and calls here are made up.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.models_orchestration import OrchestrationRun
from core.orchestration.state import SharedState

T0 = datetime(2026, 3, 9, 10, 0, 0, tzinfo=UTC)


async def call(run_id: str, seconds: float, *, tokens: int, cost: float, agent: str = "agent_desk") -> None:
    """One model call of `run_id`, as the usage log records it."""
    from core.store import usage as usage_store

    await usage_store.append({
        "timestamp": T0 + timedelta(seconds=seconds), "model": "claude-haiku-5-5", "provider": "anthropic",
        "session_id": None, "agent_id": agent, "source": "orchestration", "run_id": run_id, "tool_name": None,
        "input_tokens": tokens // 2, "output_tokens": tokens - tokens // 2, "total_tokens": tokens,
        "context_chars": 0, "estimated_cost": cost, "latency_seconds": 0.4, "cache_read_tokens": 0,
        "cache_write_tokens": 0, "estimated_savings": 0.0, "response_cache_hit": False,
    })


async def save(run_id: str, status: str, **fields) -> None:
    await SharedState(OrchestrationRun(run_id=run_id, orchestration_id="orch_harbor_pine", status=status,
                                       shared_state={}, current_step_id="s1", **fields)).checkpoint()


async def record(run_id: str) -> OrchestrationRun:
    return (await SharedState.restore(run_id)).run


async def listed(run_id: str) -> dict:
    return next(r for r in await SharedState.list_runs(limit=200) if r["run_id"] == run_id)


async def a_team_run(run_id: str, status: str, **fields) -> None:
    """A run whose team step's lead and members called their models: 98450 tokens, $0.00624."""
    await save(run_id, status, **fields)
    await call(run_id, 2, tokens=52000, cost=0.0033, agent="agent_lead")
    await call(run_id, 12, tokens=46450, cost=0.00294, agent="agent_writer")


class TestACancel:
    async def test_a_run_waiting_on_a_person_keeps_what_it_spent(self):
        from core.orchestration.cancel import cancel_run

        await a_team_run("run_cancel_waiting", "paused", waiting_for_human=True, human_prompt="Approve?")
        before = (await listed("run_cancel_waiting"))["total_cost_usd"]
        assert (await cancel_run("run_cancel_waiting")).status == "cancelled"

        run = await record("run_cancel_waiting")
        assert (run.status, run.total_tokens_used, run.total_cost_usd) == ("cancelled", 98450, pytest.approx(0.00624))
        assert (await listed("run_cancel_waiting"))["total_cost_usd"] == pytest.approx(before)

    async def test_a_run_recorded_running_keeps_what_it_spent(self):
        # Its process is gone (no task here): the cancel writes its ending on the record itself.
        from core.orchestration.cancel import cancel_run

        await a_team_run("run_cancel_running", "running")
        await cancel_run("run_cancel_running")
        run = await record("run_cancel_running")
        assert (run.status, run.total_tokens_used, run.total_cost_usd) == ("cancelled", 98450, pytest.approx(0.00624))

    async def test_a_run_that_called_nothing_stays_at_nothing(self):
        from core.orchestration.cancel import cancel_run

        await save("run_cancel_idle", "paused", waiting_for_human=True)
        await cancel_run("run_cancel_idle")
        run = await record("run_cancel_idle")
        assert (run.total_tokens_used, run.total_cost_usd) == (0, 0.0)

    async def test_never_less_than_its_record_held(self):
        from core.orchestration.cancel import cancel_run

        await save("run_cancel_held", "paused", waiting_for_human=True, total_tokens_used=1500, total_cost_usd=0.0125)
        await call("run_cancel_held", 1, tokens=200, cost=0.0002)
        await cancel_run("run_cancel_held")
        run = await record("run_cancel_held")
        assert (run.total_tokens_used, run.total_cost_usd) == (1500, 0.0125)


class TestARunNestedUnderOne:
    async def test_it_keeps_what_it_spent_when_its_parent_is_cancelled(self):
        from core.orchestration.cancel import cancel_run

        await save("run_nest_parent", "paused", waiting_for_human=True)
        await call("run_nest_parent", 1, tokens=1000, cost=0.001)
        await save("run_nest_parent__call_d1", "paused", waiting_for_human=True)
        await call("run_nest_parent__call_d1", 3, tokens=2000, cost=0.002)

        await cancel_run("run_nest_parent")

        child = await record("run_nest_parent__call_d1")
        assert (child.status, child.total_tokens_used, child.total_cost_usd) == ("cancelled", 2000, 0.002)
        parent = await record("run_nest_parent")
        assert (parent.total_tokens_used, parent.total_cost_usd) == (3000, pytest.approx(0.003))


class TestARunFailedOutsideAStep:
    async def test_the_startup_sweep_keeps_what_it_spent(self):
        from core.scale.heartbeat import sweep_interrupted_runs

        await a_team_run("run_swept_spent", "running")
        assert "run_swept_spent" in await sweep_interrupted_runs()
        run = await record("run_swept_spent")
        assert (run.status, run.total_tokens_used, run.total_cost_usd) == ("failed", 98450, pytest.approx(0.00624))

    async def test_a_worker_failing_it_keeps_what_it_spent(self):
        from core.scale.worker import _fail_outside_a_step

        await a_team_run("run_worker_spent", "running")
        assert await _fail_outside_a_step("run_worker_spent", "The worker stopped.", statuses=("running",))
        run = await record("run_worker_spent")
        assert (run.status, run.total_tokens_used, run.total_cost_usd) == ("failed", 98450, pytest.approx(0.00624))


class TestItChangesTheRecordsFiguresAlone:
    """Writing what a run spent at its end touches the run's own two figures and nothing a cap or a stop counts."""

    async def test_no_usage_row_is_written_and_the_cap_reads_the_same(self):
        from core.orchestration.cancel import cancel_run
        from core.orchestration.run_cap import RunCap, _own_keys
        from core.store import usage as usage_store

        await a_team_run("run_rows_kept", "paused", waiting_for_human=True)
        rows = len(await usage_store.all_records())
        cap = await _own_keys("run_rows_kept", "agent", RunCap(usd=1.0))
        await cancel_run("run_rows_kept")
        assert len(await usage_store.all_records()) == rows
        assert await _own_keys("run_rows_kept", "agent", RunCap(usd=1.0)) == cap
        assert await usage_store.spent_usd("run_rows_kept") == pytest.approx(0.00624)

    async def test_twice_is_once_and_the_engines_own_end_stands(self):
        from core.orchestration.run_spend import write_spent
        from core.usage_tracker import get_usage_logs

        await a_team_run("run_twice", "running")
        run = await record("run_twice")
        await write_spent(run)
        first = (run.total_tokens_used, run.total_cost_usd)
        await write_spent(run)
        assert (run.total_tokens_used, run.total_cost_usd) == first == (98450, pytest.approx(0.00624))

        # A cancel racing the engine's end: the end summed the same rows its own way; this changes nothing of it.
        spent = await get_usage_logs(run_id="run_twice", limit=100_000)
        run.total_tokens_used = sum(int(r.get("total_tokens") or 0) for r in spent)
        run.total_cost_usd = round(sum(float(r.get("estimated_cost") or 0.0) for r in spent), 8)
        ended = (run.total_tokens_used, run.total_cost_usd)
        await write_spent(run)
        assert (run.total_tokens_used, run.total_cost_usd) == ended

    async def test_a_finished_run_is_not_cancelled_again(self):
        # The engine's end came first: the cancel leaves the run as it finished, figures and all.
        from core.orchestration.cancel import cancel_run

        await save("run_already_ended", "completed", total_tokens_used=500, total_cost_usd=0.05)
        await call("run_already_ended", 1, tokens=900, cost=0.09)
        await cancel_run("run_already_ended")
        run = await record("run_already_ended")
        assert (run.status, run.total_tokens_used, run.total_cost_usd) == ("completed", 500, 0.05)
