"""A fix's kept passes and the phone line's call records stop at their limit, the oldest going first (F1847).

Each is written on its own row, then the oldest beyond the limit is deleted by key: `KEEP_PASSES` (50) passes of "Test
this fix", oldest by when they were kept, and `KEEP_CALLS` (500) call records, oldest by when the call started. At the
limit nothing goes; one past it, only the oldest does, and the newest is kept.
"""
from __future__ import annotations

from core import python_edits
from core.messaging.voice import hooks

SAMPLES = [{"input": "Where is order 1001?"}]


def _codes(n: int) -> list[str]:
    return [f"result = 'Harbor & Pine order {i}'" for i in range(n)]


async def _kept() -> int:
    from core.store import collections

    return len(await collections.load_keyed(python_edits.PASSES))


async def test_at_the_limit_every_pass_is_kept():
    codes = _codes(python_edits.KEEP_PASSES)
    for code in codes:
        await python_edits.keep_pass(code, SAMPLES)
    assert await _kept() == python_edits.KEEP_PASSES
    assert await python_edits.passed(codes[0], SAMPLES) and await python_edits.passed(codes[-1], SAMPLES)


async def test_one_pass_past_the_limit_forgets_only_the_oldest():
    codes = _codes(python_edits.KEEP_PASSES + 1)
    for code in codes:
        await python_edits.keep_pass(code, SAMPLES)
    assert await _kept() == python_edits.KEEP_PASSES
    assert not await python_edits.passed(codes[0], SAMPLES), "the oldest pass is still kept past the limit"
    assert await python_edits.passed(codes[1], SAMPLES) and await python_edits.passed(codes[-1], SAMPLES)


def _call(n: int) -> dict:
    return {"id": f"CA{n:06d}", "channel_id": "chn_phone", "started_at": f"2026-03-01T{n // 3600:02d}:"
            f"{n // 60 % 60:02d}:{n % 60:02d}Z", "segments": [], "seconds": 0}


async def _calls_held(limit: int) -> list[str]:
    """`limit` calls written at once, the oldest first (as a busy line would have left them)."""
    from core.store import collections

    await collections.write_items("voice_calls", {c["id"]: c for c in map(_call, range(limit))})
    return [c["id"] for c in map(_call, range(limit))]


async def test_at_the_call_limit_every_record_is_kept():
    from core.store import collections

    held = await _calls_held(hooks.KEEP_CALLS - 1)
    await hooks.VoiceHost().save_call(_call(hooks.KEEP_CALLS - 1))
    stored = {k for k, _c in await collections.load_keyed("voice_calls")}
    assert stored == {*held, _call(hooks.KEEP_CALLS - 1)["id"]} and len(stored) == hooks.KEEP_CALLS


async def test_one_call_past_the_limit_drops_only_the_oldest_record():
    from core.store import collections

    held = await _calls_held(hooks.KEEP_CALLS)
    newest = _call(hooks.KEEP_CALLS)
    await hooks.VoiceHost().save_call(newest)
    stored = {k for k, _c in await collections.load_keyed("voice_calls")}
    assert len(stored) == hooks.KEEP_CALLS
    assert held[0] not in stored, "the oldest call record is still kept past the limit"
    assert newest["id"] in stored and set(held[1:]) <= stored
