"""Each per-row write holds when it is the act and another writer lands just before it (F1847).

Every one of these read a whole list, changed one item and wrote the list back, so what another writer did between
that read and the write was undone: the indexer's status put back a repo renamed meanwhile, or made one deleted
meanwhile again; a channel's learned default conversation, an unassigned agent and a deleted channel put back or
deleted another channel's rows; a tool group's rename made a group deleted meanwhile again, or deleted one made
meanwhile; and Synapse AI's create_skill and update_skill wrote over a skill made meanwhile, or made a deleted one
again. Each now writes only its own rows, and says so when its row went or came meanwhile.

The other writer starts just before the act's first write reaches the store (`tests/_fakes/meanwhile.py`): one in this
process, through the store's own doors (they wait for the act's write and land after it), and one in another process,
writing rows directly.
"""
from __future__ import annotations

import json
import types

import pytest

from tests._fakes.meanwhile import BY, finished, lands_before_the_first_write, written_elsewhere

REPO = {"id": "repo_harbor", "name": "Harbor & Pine site", "path": "/srv/harbor-pine", "status": "indexing",
        "file_count": 0}


def _channel(channel_id: str, name: str) -> dict:
    return {"id": channel_id, "name": name, "platform": "telegram", "enabled": False,
            "credentials": {"bot_token": "123:fake"}}


async def _planted(collection: str, key: str, row: dict) -> None:
    """A row as a person's earlier save left it: planted straight in the store, before the act."""
    from core.store import collections

    await collections.put_item(collection, key, dict(row))


# ── the indexer's status ─────────────────────────────────────────────────────

async def _repo() -> dict | None:
    from core.routes import repos

    return next((r for r in await repos.load_repos() if r["id"] == REPO["id"]), None)


@pytest.mark.parametrize("by", BY)
async def test_the_indexers_status_keeps_a_rename_made_meanwhile(monkeypatch, by):
    import services.code_indexer as indexer
    from core.routes import repos

    await _planted("repos", REPO["path"], REPO)

    async def renamed():
        if by == "this-process":
            await repos.change_repo(REPO["id"], lambda r: {**r, "name": "Harbor & Pine storefront"})
        else:
            await written_elsewhere("repos", REPO["path"], {**await _repo(), "name": "Harbor & Pine storefront"})

    landed = lands_before_the_first_write(monkeypatch, renamed)
    await indexer._write_repo_status(REPO["id"], {"status": "indexed", "file_count": 12})
    await finished(landed)
    stored = await _repo()
    assert (stored["name"], stored["status"], stored["file_count"]) == ("Harbor & Pine storefront", "indexed", 12)


@pytest.mark.parametrize("by", BY)
async def test_the_indexers_status_for_a_repo_deleted_meanwhile_makes_nothing(monkeypatch, by):
    import services.code_indexer as indexer
    from core.routes import repos

    await _planted("repos", REPO["path"], REPO)

    async def deleted():
        if by == "this-process":
            await repos.remove_repo(REPO["id"])
        else:
            await written_elsewhere("repos", REPO["path"], None)

    landed = lands_before_the_first_write(monkeypatch, deleted)
    await indexer._write_repo_status(REPO["id"], {"status": "indexed", "file_count": 12})
    await finished(landed)
    assert await repos.load_repos() == []


# ── a channel's own rows ─────────────────────────────────────────────────────

@pytest.mark.parametrize("by", BY)
async def test_a_learned_default_conversation_keeps_a_rename_made_meanwhile(monkeypatch, by):
    from core.messaging import store

    await _planted("messaging_channels", "chn_harbor", _channel("chn_harbor", "Harbor & Pine help"))

    async def renamed():
        if by == "this-process":
            await store.set_channel_fields("chn_harbor", {"name": "Harbor & Pine help desk"})
        else:
            stored = await store.get_channel("chn_harbor")
            await written_elsewhere("messaging_channels", "chn_harbor", {**stored, "name": "Harbor & Pine help desk"})

    landed = lands_before_the_first_write(monkeypatch, renamed)
    await store.set_default_conversation("chn_harbor", "tg_chat_1001")
    await finished(landed)
    stored = await store.get_channel("chn_harbor")
    assert (stored["name"], stored["default_conversation_id"]) == ("Harbor & Pine help desk", "tg_chat_1001")


@pytest.mark.parametrize("by", BY)
async def test_a_default_conversation_learned_for_a_channel_deleted_meanwhile_makes_nothing(monkeypatch, by):
    from core.messaging import store

    await _planted("messaging_channels", "chn_harbor", _channel("chn_harbor", "Harbor & Pine help"))

    async def deleted():
        if by == "this-process":
            await store.delete_channel("chn_harbor")
        else:
            await written_elsewhere("messaging_channels", "chn_harbor", None)

    landed = lands_before_the_first_write(monkeypatch, deleted)
    await store.set_default_conversation("chn_harbor", "tg_chat_1001")
    await finished(landed)
    assert await store.get_channel("chn_harbor") is None


@pytest.mark.parametrize("by", BY)
async def test_unassigning_keeps_an_agent_assigned_meanwhile_and_one_default(monkeypatch, by):
    from core.messaging import store

    await _planted("messaging_channels", "chn_harbor", _channel("chn_harbor", "Harbor & Pine help"))
    await store.assign_channel("chn_harbor", "agent_help")      # the default
    await store.assign_channel("chn_harbor", "agent_billing")

    async def assigned():
        if by == "this-process":
            await store.assign_channel("chn_harbor", "agent_orders")
        else:
            await written_elsewhere("channel_assignments", "asg_else", {
                "id": "asg_else", "channel_id": "chn_harbor", "target_type": "agent", "target_id": "agent_orders",
                "is_default": False, "created_at": "2026-01-01T00:00:00Z"})

    landed = lands_before_the_first_write(monkeypatch, assigned)
    assert await store.unassign_channel("chn_harbor", "agent_help")
    await finished(landed)
    rows = await store.list_assignments("chn_harbor")
    assert sorted(a["target_id"] for a in rows) == ["agent_billing", "agent_orders"]
    assert len([a for a in rows if a.get("is_default")]) == 1


@pytest.mark.parametrize("by", BY)
async def test_deleting_a_channel_keeps_one_made_meanwhile_and_its_agents(monkeypatch, by):
    from core.messaging import store

    await _planted("messaging_channels", "chn_harbor", _channel("chn_harbor", "Harbor & Pine help"))
    await store.assign_channel("chn_harbor", "agent_help")

    async def made():
        if by == "this-process":
            await store.save_channel(_channel("chn_pine", "Harbor & Pine orders"), create=True)
            await store.assign_channel("chn_pine", "agent_orders")
        else:
            await written_elsewhere("messaging_channels", "chn_pine", _channel("chn_pine", "Harbor & Pine orders"))
            await written_elsewhere("channel_assignments", "asg_pine", {
                "id": "asg_pine", "channel_id": "chn_pine", "target_type": "agent", "target_id": "agent_orders",
                "is_default": True, "created_at": "2026-01-01T00:00:00Z"})

    landed = lands_before_the_first_write(monkeypatch, made)
    assert await store.delete_channel("chn_harbor")
    await finished(landed)
    assert await store.get_channel("chn_harbor") is None and await store.list_assignments("chn_harbor") == []
    assert (await store.get_channel("chn_pine"))["name"] == "Harbor & Pine orders"
    assert [a["target_id"] for a in await store.list_assignments("chn_pine")] == ["agent_orders"]


# ── tool groups ──────────────────────────────────────────────────────────────

async def _groups() -> dict[str, dict]:
    from core.store import collections

    return {g["id"]: g for g in await collections.load("tool_groups")}


@pytest.mark.parametrize("by", BY)
async def test_a_tool_group_renamed_while_it_is_deleted_is_not_made_again(monkeypatch, client, by):
    made = (await client.post("/api/tools/groups", json={"name": "Harbor & Pine orders", "tools": []})).json()

    async def deleted():
        if by == "this-process":
            from core.routes import tools

            await tools.delete_tool_group(made["id"])
        else:
            await written_elsewhere("tool_groups", made["id"], None)

    landed = lands_before_the_first_write(monkeypatch, deleted)
    resp = await client.put(f"/api/tools/groups/{made['id']}", json={"name": "Harbor & Pine order tools", "tools": []})
    await finished(landed)
    assert made["id"] not in await _groups(), "a group deleted while it was renamed came back"
    if by == "another-process":
        assert resp.status_code == 404, resp.text


@pytest.mark.parametrize("by", BY)
async def test_a_tool_group_renamed_keeps_one_made_meanwhile(monkeypatch, client, by):
    made = (await client.post("/api/tools/groups", json={"name": "Harbor & Pine orders", "tools": []})).json()

    async def another_made():
        if by == "this-process":
            from core.routes import tools

            await tools.create_tool_group(tools.ToolGroupBody(name="Harbor & Pine stock", tools=[]))
        else:
            await written_elsewhere("tool_groups", "grp_stock", {"id": "grp_stock", "name": "Harbor & Pine stock",
                                                                 "tools": []})

    landed = lands_before_the_first_write(monkeypatch, another_made)
    resp = await client.put(f"/api/tools/groups/{made['id']}", json={"name": "Harbor & Pine order tools", "tools": []})
    await finished(landed)
    assert resp.status_code == 200, resp.text
    names = sorted(g["name"] for g in (await _groups()).values())
    assert names == ["Harbor & Pine order tools", "Harbor & Pine stock"]


# ── Synapse AI's skill tools ─────────────────────────────────────────────────

async def _skill_tool(name: str, args: dict) -> dict:
    from core.builder_tools import execute_builder_tool

    return json.loads(await execute_builder_tool(name, args, types.SimpleNamespace(agent_sessions={})))


async def _skills() -> dict[str, dict]:
    from core import skills

    return {s.get("name"): s for s in await skills.load_library()}


@pytest.mark.parametrize("by", BY)
async def test_create_skill_says_so_when_one_of_that_name_was_made_meanwhile(monkeypatch, by):
    from core import skills

    theirs = {"id": "polite-replies", "name": "polite-replies", "description": "Theirs", "body": "Be kind."}

    async def made():
        if by == "this-process":
            await skills.put_library_skill(dict(theirs), only_new=True)
        else:
            await written_elsewhere("skills", "polite-replies", dict(theirs))

    landed = lands_before_the_first_write(monkeypatch, made)
    out = await _skill_tool("create_skill", {"name": "polite-replies", "description": "Mine", "body": "Be brief."})
    await finished(landed)
    stored = (await _skills())["polite-replies"]
    if by == "another-process":
        assert "changed in the library meanwhile" in out.get("error", ""), out
        assert stored["description"] == "Theirs", "the skill made meanwhile was written over"
    else:
        # The library's own door waits for this write: this one is made, theirs is then refused as already there.
        assert out.get("status") == "created" and stored["description"] == "Mine"


@pytest.mark.parametrize("by", BY)
async def test_update_skill_says_so_when_the_skill_was_deleted_meanwhile(monkeypatch, by):
    from core import skills

    await _skill_tool("create_skill", {"name": "polite-replies", "description": "Short and kind", "body": "Be kind."})

    async def deleted():
        if by == "this-process":
            await skills.delete_from_library("polite-replies")
        else:
            await written_elsewhere("skills", "polite-replies", None)

    landed = lands_before_the_first_write(monkeypatch, deleted)
    out = await _skill_tool("update_skill", {"name": "polite-replies", "body": "Be brief."})
    await finished(landed)
    assert "polite-replies" not in await _skills(), "a skill deleted while it was edited came back"
    if by == "another-process":
        assert "changed in the library meanwhile" in out.get("error", ""), out
