"""One word, "tokens", means one thing on every screen — F1778.

A run's tokens count everything its calls read and wrote: input, output, and what the prompt cache served or stored
(`usage_tracker.log_usage` puts that sum on each call's row). The usage summary added input and output alone, so with
prompt caching on, Home's Tokens tile and the Usage page's models and sessions said a fraction of what the runs under
them said: one run of 9,020 tokens, and a workspace total of 599.

These hold:
  - the summary's total, and each model's, session's, run's and schedule's, are the sums of their calls' own totals;
  - a run says the same tokens in the Usage page's list as on its own page;
  - a call kept from before a row carried its total counts its parts;
  - `get_usage` (MCP, the CLI, Synapse AI) says that total too, beside tokens in and out, and only where the host's
    rows carry it;
  - nothing else moves: cost, savings, tokens in and out, calls, and what a run's cap counts.
"""
from __future__ import annotations

import pytest

from core import usage_tracker
from core.product_tools import areas, usage as usage_tool
from core.product_tools.caller import Caller
from core.product_tools.registry import invoke
from core.product_tools.roles import Role
from core.store import usage as store

HAIKU, MINI = "claude-haiku-4-5", "gpt-4.1-mini"


async def _call(model=HAIKU, tin=412, tout=187, read=8421, write=0, **kw):
    await usage_tracker.log_usage(model=model, provider="anthropic", input_tokens=tin, output_tokens=tout,
                                  cache_read_tokens=read, cache_write_tokens=write, context_chars=0,
                                  **{"agent_id": "agent_desk", "source": "chat", "session_id": "s_chat", **kw})


@pytest.fixture
async def calls():
    """A chat, a run with a run nested under it, a scheduled run, an embedding and a compaction event."""
    await _call()
    await _call(read=0, write=3000)
    await _call(source="orchestration", session_id="s_run", run_id="run_desk", read=8000, write=500)
    await _call(source="orchestration", session_id="s_run", run_id="run_desk__s1_child", model=MINI, read=64)
    await _call(source="schedule", session_id="s_sched", run_id="schedulerun_nightly_1", read=1000)
    await usage_tracker.log_embedding(model="text-embedding-3-small", provider="openai", input_tokens=50,
                                      source="cache")
    await usage_tracker.log_compaction_event(stage="trim", chars_before=10, chars_after=5, session_id="s_chat")
    return [r for r in await store.all_records() if r.get("event_type") != "compaction"]


def _sum(rows, key="total_tokens"):
    return sum(r[key] for r in rows)


class TestTheSummaryCountsWhatARunCounts:
    async def test_the_workspaces_total(self, calls):
        got = await usage_tracker.get_usage_summary()
        assert got["total_tokens"] == _sum(calls)
        assert got["total_tokens"] == (got["total_input_tokens"] + got["total_output_tokens"]
                                       + got["total_cache_read_tokens"] + got["total_cache_write_tokens"])

    async def test_each_models(self, calls):
        got = {m["model"]: m["total_tokens"] for m in (await usage_tracker.get_usage_summary())["by_model"]}
        assert got == {m: _sum(r for r in calls if r["model"] == m) for m in {r["model"] for r in calls}}

    async def test_each_sessions_and_each_schedules(self, calls):
        got = await usage_tracker.get_usage_summary()
        chat = next(s for s in got["by_session"] if s["session_id"] == "s_chat")
        assert chat["total_tokens"] == _sum(r for r in calls if r["session_id"] == "s_chat")
        [nightly] = got["by_schedule"]
        assert nightly["total_tokens"] == _sum(r for r in calls if r["session_id"] == "s_sched")

    async def test_a_run_says_the_same_tokens_in_the_list_as_on_its_page(self, calls):
        row = next(s for s in (await usage_tracker.get_usage_summary())["by_session"] if s["run_id"] == "run_desk")
        assert row["total_tokens"] == (await store.spent_by_run(["run_desk"]))["run_desk"]["tokens"]

    async def test_an_agents_own_total_is_the_summarys(self, calls):
        agent = await usage_tracker.get_agent_summary("agent_desk")
        embedding = _sum(r for r in calls if r["agent_id"] != "agent_desk")
        assert agent["total_tokens"] + embedding == (await usage_tracker.get_usage_summary())["total_tokens"]

    async def test_a_call_kept_with_no_total_of_its_own_counts_its_parts(self):
        await store.append(store.record_values({
            "timestamp": "2026-01-05T10:00:00Z", "model": MINI, "provider": "openai", "session_id": "s_old",
            "agent_id": "agent_desk", "source": "chat", "input_tokens": 1000, "output_tokens": 100,
            "estimated_cost": 0.001, "context_chars": 0}))
        got = await usage_tracker.get_usage_summary()
        assert got["total_tokens"] == got["by_model"][0]["total_tokens"] == got["by_session"][0]["total_tokens"] == 1100


class TestNothingElseMoves:
    async def test_money_calls_and_tokens_in_and_out_are_the_calls_own(self, calls):
        got = await usage_tracker.get_usage_summary()
        assert got["total_cost"] == pytest.approx(_sum(calls, "estimated_cost"))
        assert got["total_estimated_savings"] == pytest.approx(_sum(calls, "estimated_savings"))
        assert (got["total_input_tokens"], got["total_output_tokens"]) == (
            _sum(calls, "input_tokens"), _sum(calls, "output_tokens"))
        assert got["total_requests"] == len(calls)

    async def test_what_a_runs_cap_counts_is_its_calls_cost(self, calls):
        mine = [r for r in calls if (r["run_id"] or "").startswith("run_desk")]
        assert await store.spent_usd("run_desk") == pytest.approx(_sum(mine, "estimated_cost"))


class TestTheProductToolSaysItToo:
    @pytest.fixture(autouse=True)
    def _own_log(self):
        areas.ensure_loaded()
        usage_tool.set_usage_source(None)
        yield
        usage_tool.set_usage_source(None)

    async def _get(self, by):
        return await invoke("get_usage", Caller(role=Role.VIEWER, via="mcp"), {"by": by, "days": 7})

    @pytest.mark.parametrize("by", ["day", "agent", "model"])
    async def test_its_tokens_are_the_screens(self, calls, by):
        got, screen = await self._get(by), await usage_tracker.get_usage_summary()
        assert got["total"]["total_tokens"] == screen["total_tokens"] == sum(r["total_tokens"] for r in got["rows"])
        assert got["total"]["input_tokens"] == screen["total_input_tokens"], "tokens in and out are as they were"
        if by == "model":
            assert {r["key"]: r["total_tokens"] for r in got["rows"]} == {
                m["model"]: m["total_tokens"] for m in screen["by_model"]}

    async def test_a_call_kept_with_no_total_of_its_own_counts_its_parts(self):
        from datetime import datetime, timezone

        await store.append({"timestamp": datetime.now(timezone.utc), "model": MINI, "provider": "openai",
                            "session_id": "s_old", "agent_id": "agent_desk", "source": "chat",
                            "input_tokens": 1000, "output_tokens": 100, "estimated_cost": 0.001})
        assert (await self._get("model"))["total"]["total_tokens"] == 1100

    async def test_a_hosts_rows_without_it_say_none_rather_than_a_part(self):
        async def host(since, by):
            return [{"key": "a", "cost_usd": 1.0, "input_tokens": 1, "output_tokens": 2, "calls": 1,
                     "total_tokens": 9},
                    {"key": "b", "cost_usd": 1.0, "input_tokens": 1, "output_tokens": 2, "calls": 1}]
        usage_tool.set_usage_source(host)
        assert "total_tokens" not in (await self._get("model"))["total"]
