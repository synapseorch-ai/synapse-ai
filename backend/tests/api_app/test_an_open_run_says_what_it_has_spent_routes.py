"""Every read of an open run gives it what its calls have spent so far — F1775.

A run's own tokens and model cost (`total_tokens_used`, `total_cost_usd`) are summed once, at its end: by the engine
as it finishes, by a worker's final sync on the scale host. Every read of a run still open (running, waiting on a
person, queued) gave it that column, 0. So the run page said "0 tokens · $0 model cost" while an agent step was
working and had called its model (a step still working has no history entry, so even the sweep of its steps' spend
had nothing for it), and Home's Active now said "$0" for a run waiting at a Human step after its team step had spent.

These hold the class, on the reads every screen and client takes:
  - an open run's figures are what its calls have spent so far, from its first call: a step still working, a team
    step's lead and members, and the runs nested under it, as its end will count them;
  - on the run's own read, on the runs list (Home, Runs, a workflow's last run, Logs; MCP's, v1's and Synapse AI's
    lists read the same store), on its parent's list of nested runs, and on the scale host's poll of a run a worker is
    working;
  - the figure is the one its cap is checked against;
  - a run that has made no call yet has spent nothing so far;
  - a finished run keeps the figures its end wrote.

The runs and calls here are made up.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.models_orchestration import OrchestrationRun
from core.orchestration.state import SharedState

T0 = datetime(2026, 3, 9, 10, 0, 0, tzinfo=UTC)


def ms(seconds: float) -> int:
    return int((T0 + timedelta(seconds=seconds)).timestamp() * 1000)


def stamp(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


async def call(run_id: str, seconds: float, *, tokens: int, cost: float, agent: str = "agent_desk",
               step: str | None = None) -> None:
    """One model call of `run_id`, as the usage log records it (stamped with its step when one is given)."""
    from core.store import usage as usage_store

    row = {
        "timestamp": T0 + timedelta(seconds=seconds), "model": "claude-haiku-5-5", "provider": "anthropic",
        "session_id": None, "agent_id": agent, "source": "orchestration", "run_id": run_id, "tool_name": None,
        "input_tokens": tokens // 2, "output_tokens": tokens - tokens // 2, "total_tokens": tokens,
        "context_chars": 0, "estimated_cost": cost, "latency_seconds": 0.4, "cache_read_tokens": 0,
        "cache_write_tokens": 0, "estimated_savings": 0.0, "response_cache_hit": False,
    }
    if step:
        row["details"] = {"step": {"run_id": run_id, "step_id": step}}
    await usage_store.append(row)


async def save(run_id: str, status: str, **fields) -> None:
    await SharedState(OrchestrationRun(run_id=run_id, orchestration_id="orch_harbor_pine", status=status,
                                       shared_state={}, **fields)).checkpoint()


async def listed(client, run_id: str) -> dict:
    rows = (await client.get("/api/orchestrations/runs", params={"limit": 200})).json()
    return next(r for r in rows if r["run_id"] == run_id)


class TestAStepStillWorking:
    async def test_the_run_page_counts_it_from_its_first_call(self, client):
        # The sales desk's first step is working: no history entry yet, two calls made.
        await save("run_desk_working", "running", current_step_id="draft_reply")
        await call("run_desk_working", 1, tokens=3100, cost=0.0021, step="draft_reply")
        await call("run_desk_working", 4, tokens=1110, cost=0.0010, step="draft_reply")

        body = (await client.get("/api/orchestrations/runs/run_desk_working")).json()
        assert body["total_tokens_used"] == 4210
        assert body["total_cost_usd"] == pytest.approx(0.0031)

    async def test_the_runs_list_says_it_too(self, client):
        await save("run_desk_listed", "running", current_step_id="draft_reply")
        await call("run_desk_listed", 1, tokens=3100, cost=0.0021, step="draft_reply")
        assert (await listed(client, "run_desk_listed"))["total_cost_usd"] == pytest.approx(0.0021)


class TestATeamStep:
    async def test_its_lead_and_members_count_while_it_works(self, client):
        await save("run_team_working", "running", current_step_id="run_team")
        await call("run_team_working", 1, tokens=9000, cost=0.0006, agent="agent_lead", step="run_team")
        await call("run_team_working", 6, tokens=21000, cost=0.0014, agent="agent_writer")
        await call("run_team_working", 7, tokens=18000, cost=0.0012, agent="agent_planner")

        body = (await client.get("/api/orchestrations/runs/run_team_working")).json()
        assert body["total_tokens_used"] == 48000
        assert body["total_cost_usd"] == pytest.approx(0.0032)
        # The Runs list's row and Home's Active now read the list.
        assert (await listed(client, "run_team_working"))["total_cost_usd"] == pytest.approx(0.0032)

    async def test_a_run_waiting_at_a_human_step_after_it_says_what_it_spent(self, client):
        history = [
            {"step_id": "run_team", "step_name": "Onboarding Team", "step_type": "agent", "status": "completed",
             "started_at": stamp(0), "ended_at": stamp(29), "started_ms": ms(0), "ended_ms": ms(29)},
            {"step_id": "approve_welcome", "step_name": "Approve Welcome Email", "step_type": "human",
             "status": "paused", "started_at": stamp(29), "started_ms": ms(29)},
        ]
        await save("run_team_waiting", "paused", current_step_id="approve_welcome", step_history=history,
                   waiting_for_human=True, human_prompt="Review the welcome email before it goes out.")
        await call("run_team_waiting", 2, tokens=52000, cost=0.0033, agent="agent_lead", step="run_team")
        await call("run_team_waiting", 12, tokens=46450, cost=0.00294, agent="agent_writer")

        row = await listed(client, "run_team_waiting")
        assert row["status"] == "paused"
        assert row["total_cost_usd"] == pytest.approx(0.00624)
        body = (await client.get("/api/orchestrations/runs/run_team_waiting")).json()
        assert body["total_tokens_used"] == 98450
        assert body["total_cost_usd"] == pytest.approx(0.00624)


class TestNestedRuns:
    async def test_a_parent_counts_the_runs_nested_under_it_as_its_end_does(self, client):
        await save("run_parent_open", "running", current_step_id="call_child")
        await call("run_parent_open", 1, tokens=1000, cost=0.001)
        await call("run_parent_open__call_child_d1", 3, tokens=2000, cost=0.002)
        await save("run_parent_open__call_child_d1", "running", current_step_id="inner")

        body = (await client.get("/api/orchestrations/runs/run_parent_open")).json()
        assert body["total_cost_usd"] == pytest.approx(0.003)
        children = (await client.get("/api/orchestrations/runs/run_parent_open/children")).json()
        assert [c["total_cost_usd"] for c in children] == [pytest.approx(0.002)]

    async def test_a_run_whose_id_only_begins_like_another_is_not_counted(self, client):
        await save("run_alpha", "running", current_step_id="s")
        await call("run_alpha", 1, tokens=100, cost=0.0001)
        await call("run_alphabet", 1, tokens=900, cost=0.0009)
        assert (await client.get("/api/orchestrations/runs/run_alpha")).json()["total_cost_usd"] == \
            pytest.approx(0.0001)


class TestTheFigure:
    async def test_it_is_what_the_cap_counts_and_what_the_end_sums(self, client):
        from core.store import usage as usage_store
        from core.usage_tracker import get_usage_logs

        await save("run_capped_open", "running", current_step_id="draft")
        await call("run_capped_open", 1, tokens=500, cost=0.00041)
        await call("run_capped_open", 2, tokens=700, cost=0.00057)
        body = (await client.get("/api/orchestrations/runs/run_capped_open")).json()
        assert body["total_cost_usd"] == pytest.approx(await usage_store.spent_usd("run_capped_open"))
        rows = await get_usage_logs(run_id="run_capped_open", limit=100_000)
        assert body["total_tokens_used"] == sum(int(r.get("total_tokens") or 0) for r in rows)

    async def test_a_run_that_has_called_nothing_has_spent_nothing_so_far(self, client):
        await save("run_just_started", "queued")
        body = (await client.get("/api/orchestrations/runs/run_just_started")).json()
        assert (body["total_tokens_used"], body["total_cost_usd"]) == (0, 0.0)
        assert (await listed(client, "run_just_started"))["total_cost_usd"] == 0.0

    @pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
    async def test_a_finished_run_keeps_what_its_end_wrote(self, client, status):
        run_id = f"run_ended_{status}"
        await save(run_id, status, total_tokens_used=500, total_cost_usd=0.05)
        await call(run_id, 1, tokens=900, cost=0.09)  # a row its end did not count: the end's figure stands
        body = (await client.get(f"/api/orchestrations/runs/{run_id}")).json()
        assert (body["total_tokens_used"], body["total_cost_usd"]) == (500, 0.05)
        assert (await listed(client, run_id))["total_cost_usd"] == 0.05

    async def test_an_open_run_never_reads_less_than_its_own_record(self, client):
        # A record can already hold figures for a run still open; a read adds to them, never takes them back.
        await save("run_held_open", "paused", waiting_for_human=True, total_tokens_used=1500, total_cost_usd=0.0125)
        await call("run_held_open", 1, tokens=200, cost=0.0002)
        body = (await client.get("/api/orchestrations/runs/run_held_open")).json()
        assert (body["total_tokens_used"], body["total_cost_usd"]) == (1500, 0.0125)
        assert (await listed(client, "run_held_open"))["total_cost_usd"] == 0.0125
        await call("run_held_open", 2, tokens=9000, cost=0.02)
        body = (await client.get("/api/orchestrations/runs/run_held_open")).json()
        assert (body["total_tokens_used"], body["total_cost_usd"]) == (9200, pytest.approx(0.0202))

    async def test_a_list_of_more_open_runs_than_one_query_holds_still_reads_each(self, client):
        # Every run waiting on a person can be one list; one OR over all of them would be past SQLite's limit.
        from core.store import usage as usage_store

        per = usage_store.SPENT_BY_RUN_PER_QUERY
        ids = [f"run_waiting_{n:04d}" for n in range(3 * per + 50)]
        for n in (0, per, len(ids) - 1):
            await call(ids[n], 1, tokens=100 + n, cost=0.0001)
        await call(f"{ids[-1]}__ask_d1", 2, tokens=10, cost=0.0002)
        spent = await usage_store.spent_by_run(ids)
        assert sorted(spent) == [ids[0], ids[per], ids[-1]]
        assert spent[ids[-1]] == {"tokens": 100 + len(ids) - 1 + 10, "cost_usd": pytest.approx(0.0003)}

    async def test_every_list_read_of_the_store_carries_it(self, client):
        # MCP's, v1's and Synapse AI's run lists read this (`run_view.list_runs`), as the app's does.
        await save("run_store_listed", "paused", waiting_for_human=True)
        await call("run_store_listed", 1, tokens=800, cost=0.0008)
        rows = await SharedState.list_runs(limit=200)
        assert next(r for r in rows if r["run_id"] == "run_store_listed")["total_cost_usd"] == pytest.approx(0.0008)


class TestAWorkersRun:
    async def test_the_scale_hosts_poll_says_what_it_has_spent_so_far(self, client, scale_app, api_key):
        from _fakes.fake_pg import fake_session_factory, run_row

        scale_app.state.pg_session_factory = fake_session_factory(run_row("workerrun_open", status="running"))
        await call("workerrun_open", 1, tokens=2400, cost=0.0017, step="s1")
        body = (await client.get("/api/v2/orchestrations/runs/workerrun_open/status",
                                 headers=api_key["headers"])).json()
        assert body["total_tokens_used"] == 2400
        assert body["total_cost_usd"] == pytest.approx(0.0017)

    async def test_a_finished_one_keeps_what_its_final_sync_wrote(self, client, scale_app, api_key):
        from _fakes.fake_pg import fake_session_factory, run_row

        scale_app.state.pg_session_factory = fake_session_factory(
            run_row("workerrun_done", status="completed", total_cost_usd=0.004, total_tokens_used=3000))
        await call("workerrun_done", 1, tokens=10, cost=0.5)
        body = (await client.get("/api/v2/orchestrations/runs/workerrun_done/status",
                                 headers=api_key["headers"])).json()
        assert (body["total_tokens_used"], body["total_cost_usd"]) == (3000, 0.004)
