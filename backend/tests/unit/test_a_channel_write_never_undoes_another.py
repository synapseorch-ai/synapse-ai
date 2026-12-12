"""A channel's or an assignment's write touches only its own rows, never another's written meanwhile (F1847).

Channels and the channel-to-agent join were saved by reading the whole list, changing it and writing it all back,
deleting every row the read lacked. A channel made while another reported its status was deleted; an agent
assigned on one channel while another was assigned was lost; a channel deleted while another got its agents had its
assignment come back.

The other writer starts just before the act's first write reaches the store, after every read the act makes
(`tests/_fakes/meanwhile.py`): one in this process, through the store's own doors, and one in another process,
writing rows directly (a second backend on Postgres; on Cloud, its API or another worker).
"""
from __future__ import annotations

import pytest

from tests._fakes.meanwhile import BY, finished, lands_before_the_first_write, written_elsewhere

# ── channels and their agents ────────────────────────────────────────────────


def _channel(channel_id: str, name: str) -> dict:
    return {"id": channel_id, "name": name, "platform": "telegram", "enabled": False,
            "credentials": {"bot_token": "123:fake"}}


@pytest.mark.parametrize("by", BY)
async def test_a_channel_made_while_another_reports_its_status_is_kept(monkeypatch, by):
    from core.messaging import store

    await store.save_channel(_channel("chn_harbor", "Harbor & Pine help"), create=True)

    async def another_made():
        if by == "this-process":
            await store.save_channel(_channel("chn_pine", "Harbor & Pine orders"), create=True)
        else:
            await written_elsewhere("messaging_channels", "chn_pine", _channel("chn_pine", "Harbor & Pine orders"))

    landed = lands_before_the_first_write(monkeypatch, another_made)
    await store.update_channel_status("chn_harbor", "running")
    await finished(landed)

    assert (await store.get_channel("chn_harbor"))["status"] == "running"
    assert await store.get_channel("chn_pine") is not None


@pytest.mark.parametrize("by", BY)
async def test_an_agent_assigned_on_one_channel_while_another_is_assigned_is_kept(monkeypatch, by):
    from core.messaging import store

    await store.save_channel(_channel("chn_harbor", "Harbor & Pine help"), create=True)
    await store.save_channel(_channel("chn_pine", "Harbor & Pine orders"), create=True)

    async def assigned_elsewhere():
        if by == "this-process":
            await store.assign_channel("chn_pine", "agent_orders")
        else:
            await written_elsewhere("channel_assignments", "asg_else", {
                "id": "asg_else", "channel_id": "chn_pine", "target_type": "agent", "target_id": "agent_orders",
                "is_default": True, "created_at": "2026-01-01T00:00:00Z"})

    landed = lands_before_the_first_write(monkeypatch, assigned_elsewhere)
    await store.assign_channel("chn_harbor", "agent_help")
    await finished(landed)

    assert await store.get_agent_ids_for_channel("chn_harbor") == ["agent_help"]
    assert await store.get_agent_ids_for_channel("chn_pine") == ["agent_orders"]


@pytest.mark.parametrize("by", BY)
async def test_a_channel_deleted_while_another_gets_its_agents_keeps_no_assignment(monkeypatch, by):
    from core.messaging import store

    await store.save_channel(_channel("chn_harbor", "Harbor & Pine help"), create=True)
    await store.save_channel(_channel("chn_pine", "Harbor & Pine orders"), create=True)
    pine = await store.assign_channel("chn_pine", "agent_orders")

    async def pine_deleted():
        if by == "this-process":
            await store.delete_channel("chn_pine")
        else:
            await written_elsewhere("messaging_channels", "chn_pine", None)
            await written_elsewhere("channel_assignments", pine["id"], None)

    landed = lands_before_the_first_write(monkeypatch, pine_deleted)
    await store.set_assignments("chn_harbor", ["agent_help", "agent_returns"], default_agent_id="agent_help")
    await finished(landed)

    assert await store.get_channel("chn_pine") is None
    assert await store.list_assignments("chn_pine") == []
    assert await store.get_agent_ids_for_channel("chn_harbor") == ["agent_help", "agent_returns"]
