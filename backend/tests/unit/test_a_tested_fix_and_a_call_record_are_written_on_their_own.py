"""A fix's passing test and a call record are written on their own rows (F1847).

Both were saved by reading the whole list and writing it back with the newest kept: a pass kept meanwhile was
forgotten (the fix was asked to be tested again), and a call written by another process was lost or put back as it
was read. The oldest beyond the limit are now deleted by key. In one process the voice host already took its call
writes one at a time, so there only another process's write was lost.

The other writer starts just before the act's first write reaches the store, after every read the act makes
(`tests/_fakes/meanwhile.py`): one in this process, through the store's own doors, and one in another process,
writing rows directly (a second backend on Postgres; on Cloud, its API or another worker).
"""
from __future__ import annotations

import pytest

from tests._fakes.meanwhile import BY, finished, lands_before_the_first_write, written_elsewhere

# ── a fix's passing test ─────────────────────────────────────────────────────


@pytest.mark.parametrize("by", BY)
async def test_two_fixes_passing_at_once_are_both_remembered(monkeypatch, by):
    from core import python_edits

    samples = [{"order": 1042}]
    one, two = "result = order", "result = order + 1"

    async def two_passes():
        if by == "this-process":
            await python_edits.keep_pass(two, samples)
        else:
            key = python_edits.digest(two, samples)
            await written_elsewhere(python_edits.PASSES, key, {"id": key, "digest": key, "passed": True})

    landed = lands_before_the_first_write(monkeypatch, two_passes)
    await python_edits.keep_pass(one, samples)
    await finished(landed)

    assert await python_edits.passed(one, samples)
    assert await python_edits.passed(two, samples)


# ── call records ─────────────────────────────────────────────────────────────


def _call(sid: str, started: str) -> dict:
    return {"id": sid, "channel_id": "chn_phone", "started_at": started, "segments": [], "seconds": 0}


@pytest.mark.parametrize("by", BY)
async def test_a_call_recorded_while_another_is_saved_is_kept(monkeypatch, by):
    """In one process the host already took call writes one at a time; another process's call was lost."""
    from core.messaging.voice.hooks import VoiceHost

    host = VoiceHost()

    async def another_call():
        if by == "this-process":
            await host.save_call(_call("CA_pine", "2026-01-01T10:00:01Z"))
        else:
            await written_elsewhere("voice_calls", "CA_pine", _call("CA_pine", "2026-01-01T10:00:01Z"))

    landed = lands_before_the_first_write(monkeypatch, another_call)
    await host.save_call(_call("CA_harbor", "2026-01-01T10:00:00Z"))
    await finished(landed)

    assert await host.get_call("CA_harbor") is not None
    assert await host.get_call("CA_pine") is not None


@pytest.mark.parametrize("by", BY)
async def test_a_call_ended_while_another_is_updated_stays_as_it_ended(monkeypatch, by):
    from core.messaging.voice.hooks import VoiceHost

    host = VoiceHost()
    await host.save_call(_call("CA_harbor", "2026-01-01T10:00:00Z"))
    await host.save_call(_call("CA_pine", "2026-01-01T10:00:01Z"))

    async def pine_ends():
        if by == "this-process":
            await host.update_call("CA_pine", {"status": "completed", "segments": [{"seconds": 42}]})
        else:
            await written_elsewhere("voice_calls", "CA_pine", {**_call("CA_pine", "2026-01-01T10:00:01Z"),
                                                               "status": "completed", "segments": [{"seconds": 42}],
                                                               "seconds": 42})

    landed = lands_before_the_first_write(monkeypatch, pine_ends)
    await host.update_call("CA_harbor", {"segments": [{"seconds": 7}]})
    await finished(landed)

    assert (await host.get_call("CA_harbor"))["seconds"] == 7
    pine = await host.get_call("CA_pine")
    assert pine["status"] == "completed" and pine["seconds"] == 42
