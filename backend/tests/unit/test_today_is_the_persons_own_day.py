""""Today" in what Synapse AI reads is the person's own day, said in their time; a rolling day is said as one (F1770).

A read of what happened, or of what was spent, over the last day counts back from a start. When that start is a
rolling 24 hours in UTC and the read calls it "today", the answer names a day the person may not be in, while the
app's own pages read the person's day in their own time zone.

A window that knows the person's time zone (Synapse AI's run keeps the one their browser gave, as schedules read it)
starts at their own midnight and says so in the Schedules screen's words for a zone: "today, Wednesday 12 March
(Kolkata time, since 00:00)"; N days are today and the N-1 days before it. A read with no zone (an MCP client, the
API) says what it read: "the last 24 hours (since … UTC)", "the last 7 days (since … UTC)". A run counts on the day it
started, as the Runs list groups it. A zone a read cannot place is refused in words. The moments here are made up.
"""
from __future__ import annotations

import datetime as dt
import json

import pytest

from core.builder_tools import execute_builder_tool_with_events
from core.models_orchestration import OrchestrationRun
from core.orchestration.state import SharedState
from core.product_tools.errors import ToolRefusal

UTC = dt.timezone.utc


def _windows():
    from core.product_tools import windows

    return windows


def _at(y, mo, d, h, mi=0) -> dt.datetime:
    return dt.datetime(y, mo, d, h, mi, tzinfo=UTC)


class TestTheWindow:
    def test_a_half_hour_zone_starts_at_its_own_midnight(self):
        since, words = _windows().window(1, "Asia/Kolkata", now=_at(2031, 3, 12, 1, 0))  # 06:30 in Kolkata
        assert since == _at(2031, 3, 11, 18, 30)
        assert words == "today, Wednesday 12 March (Kolkata time, since 00:00)"

    def test_a_zone_across_the_date_line_is_already_tomorrow(self):
        since, words = _windows().window(1, "Pacific/Kiritimati", now=_at(2031, 3, 12, 11, 0))  # 01:00 on 13 March
        assert since == _at(2031, 3, 12, 10, 0)
        assert words == "today, Thursday 13 March (Kiritimati time, since 00:00)"

    def test_a_zone_behind_utc_is_still_yesterday(self):
        since, words = _windows().window(1, "Pacific/Pago_Pago", now=_at(2031, 3, 12, 5, 0))  # 18:00 on 11 March
        assert since == _at(2031, 3, 11, 11, 0)
        assert words == "today, Tuesday 11 March (Pago Pago time, since 00:00)"

    def test_n_days_are_today_and_the_days_before_it(self):
        since, words = _windows().window(3, "Asia/Kolkata", now=_at(2031, 3, 12, 1, 0))
        assert since == _at(2031, 3, 9, 18, 30)
        assert words == "the last 3 days, today included (Kolkata time, since 00:00 on Monday 10 March)"

    def test_with_no_zone_a_day_is_the_last_24_hours_and_said_so(self):
        since, words = _windows().window(1, None, now=_at(2031, 3, 12, 1, 13))
        assert since == _at(2031, 3, 11, 1, 13)
        assert words == "the last 24 hours (since 2031-03-11 01:13 UTC)"
        _, week = _windows().window(7, None, now=_at(2031, 3, 12, 1, 13))
        assert week == "the last 7 days (since 2031-03-05 01:13 UTC)"

    def test_utc_named_is_utcs_own_day(self):
        since, words = _windows().window(1, "UTC", now=_at(2031, 3, 12, 1, 13))
        assert since == _at(2031, 3, 12, 0, 0)
        assert words == "today, Wednesday 12 March (UTC, since 00:00)"

    @pytest.mark.parametrize("zone", ["Mars/Olympus", "IST", "+05:30", "../etc"])
    def test_a_zone_it_cannot_place_is_refused_in_words(self, zone):
        with pytest.raises(ToolRefusal, match="not a place's time zone"):
            _windows().zone_of({"timezone": zone})


class TestTheReads:
    async def test_the_activity_tool_with_a_zone_reads_the_persons_day(self):
        from core.product_tools.activity import summarise_activity

        now = dt.datetime.now(UTC)
        midnight = dt.datetime.combine(now.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30))).date(),
                                       dt.time(0), tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
        before, after = midnight - dt.timedelta(minutes=5), midnight + dt.timedelta(minutes=5)
        from core.store.resources import save_orchestration
        from tests._fakes.seed import make_orchestration

        await save_orchestration(make_orchestration(id="orch_x", name="Courier chaser"))
        for run_id, started in (("run_before_midnight", before), ("run_after_midnight", after)):
            stamp = started.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            await SharedState(OrchestrationRun(
                run_id=run_id, orchestration_id="orch_x", status="failed", started_at=stamp, ended_at=stamp,
                step_history=[{"step_id": "s1", "step_name": "Send", "status": "failed",
                               "error": "the courier's API answered 503"}])).checkpoint()

        got = await summarise_activity(None, {"days": 1, "timezone": "Asia/Kolkata"})

        assert got["window"].startswith("today, ") and "(Kolkata time, since 00:00)" in got["window"]
        failed = [f["run_id"] for f in got["failed"]]
        assert "run_after_midnight" in failed
        assert "run_before_midnight" not in failed, "a run that started before the person's midnight is yesterday's"

    async def test_the_activity_tool_with_no_zone_says_the_last_24_hours(self):
        from core.product_tools.activity import summarise_activity

        got = await summarise_activity(None, {"days": 1})
        assert got["window"].startswith("the last 24 hours (since ") and got["window"].endswith(" UTC)")

    async def test_the_usage_tool_says_its_window_the_same_way(self):
        from core.product_tools.usage import _usage as get_usage

        zoned = await get_usage(None, {"days": 1, "timezone": "Asia/Kolkata"})
        assert zoned["window"].startswith("today, ") and zoned["window"].endswith("(Kolkata time, since 00:00)")
        plain = await get_usage(None, {"days": 7})
        assert plain["window"].startswith("the last 7 days (since ") and plain["window"].endswith(" UTC)")

    async def test_synapse_ais_today_and_usage_read_the_persons_own_day(self):
        await SharedState(OrchestrationRun(run_id="builder_tz", orchestration_id="orch_native_builder",
                                           shared_state={"person_timezone": "Asia/Kolkata"})).checkpoint()

        class _Server:
            agent_sessions: dict = {}
            tool_router: dict = {}

        async def read(**args) -> dict:
            raw, _ = await execute_builder_tool_with_events("read_workspace", args, _Server(), run_id="builder_tz")
            return json.loads(raw)

        today = await read(topic="today")
        assert today["window"].startswith("today, ") and "(Kolkata time, since 00:00)" in today["window"], today
        usage = await read(topic="usage", days=7)
        assert usage["window"].startswith("the last 7 days, today included (Kolkata time, since 00:00 on "), usage

    def test_no_read_offers_a_rolling_window_as_today(self):
        from core import builder_readers
        from core.product_tools import areas, registry

        areas.ensure_loaded()
        said = [builder_readers.TOPICS["today"], json.dumps(builder_readers.SCHEMA)]
        said += [registry.get(name).description for name in ("summarise_activity", "get_usage")]
        for text in said:
            assert "(default 1, today)" not in text, text
