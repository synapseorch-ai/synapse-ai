"""A read's window over the last days, and its words (F1770).

"Today" is the person's own day: with their time zone (Synapse AI's run keeps the one their browser gave; an MCP client
or a script may pass one), a window of one day starts at their midnight, and N days are today and the N-1 days before
it, said in the Schedules screen's words for a zone ("Kolkata time", `render.zone_words`). With no zone, what is read
is a rolling window counted back from now, and it is said as one: "the last 24 hours", "the last 7 days", since a time
in UTC. A run counts on the day it started, as the Runs list groups it.
"""
from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from core.product_tools.errors import ToolRefusal

UTC = dt.timezone.utc

#: What a read's `timezone` input says, wherever one is taken.
TIMEZONE_INPUT = {"type": "string", "description": (
    "The person's time zone, as a place: Asia/Kolkata, America/New_York, UTC. With it, 1 day is their own day from "
    "midnight, and N days are today and the N-1 days before it. Without it, the window is the last N×24 hours.")}


def zone_of(args: dict[str, Any]) -> str | None:
    """The `timezone` a read was given, checked; None when it was given none."""
    name = str(args.get("timezone") or "").strip()
    if not name:
        return None
    if name.upper() == "UTC":
        return "UTC"
    try:
        if "/" not in name or name.startswith(("/", ".")) or ".." in name:
            raise ZoneInfoNotFoundError(name)
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ToolRefusal(f"{name!r} is not a place's time zone: write the place, like Asia/Kolkata or "
                          "America/New_York, or UTC, or leave it out for the last 24 hours.") from None
    return name


def _zone_words(zone: str) -> str:
    from core.native_builder.render import zone_words

    return zone_words(zone)


def _day(d: dt.date) -> str:
    return f"{d:%A} {d.day} {d:%B}"


def window(days: int, zone: str | None, *, now: dt.datetime | None = None) -> tuple[dt.datetime, str]:
    """When a window of `days` starts (UTC), and how to say it."""
    now = now or dt.datetime.now(UTC)
    if zone:
        tz = UTC if zone == "UTC" else ZoneInfo(zone)
        today = now.astimezone(tz).date()
        first = today - dt.timedelta(days=days - 1)
        since = dt.datetime.combine(first, dt.time(0), tzinfo=tz).astimezone(UTC)
        place = _zone_words(zone)
        if days == 1:
            return since, f"today, {_day(today)} ({place}, since 00:00)"
        return since, f"the last {days} days, today included ({place}, since 00:00 on {_day(first)})"
    since = now - dt.timedelta(days=days)
    span = "the last 24 hours" if days == 1 else f"the last {days} days"
    return since, f"{span} (since {since:%Y-%m-%d %H:%M} UTC)"
