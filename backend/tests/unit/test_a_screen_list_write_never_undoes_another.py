"""A skill, repo, database connection or tool group write touches only its own row (F1847).

Each was saved by reading the whole list, changing one item and writing the list back, deleting every row the read
lacked: one made meanwhile (on another screen, by Synapse AI, by the indexer) was deleted, one deleted came back. The
repos list is even written by its own read, which settles stale index statuses, and by the indexer as it runs; a
database connection's schema read takes seconds before it writes.

The other writer starts just before the act's first write reaches the store, after every read the act makes
(`tests/_fakes/meanwhile.py`): one in this process, through the store's own doors, and one in another process,
writing rows directly (a second backend on Postgres; on Cloud, its API or another worker).
"""
from __future__ import annotations

import sqlite3

import pytest

from tests._fakes.meanwhile import BY, finished, lands_before_the_first_write, written_elsewhere

# ── skills ───────────────────────────────────────────────────────────────────


def _skill(name: str, description: str = "How Harbor & Pine answers.") -> dict:
    return {"name": name, "description": description, "body": f"# {name}\nBe brief."}


async def _library() -> dict:
    from core import skills

    return {s.get("name"): s for s in await skills.load_library()}


@pytest.mark.parametrize("by", BY)
async def test_a_skill_made_while_another_is_saved_is_kept(client, monkeypatch, by):
    assert (await client.post("/api/skills", json=_skill("returns"))).status_code == 200

    async def made_meanwhile():
        if by == "this-process":
            assert (await client.post("/api/skills", json=_skill("exchanges"))).status_code == 200
        else:
            await written_elsewhere("skills", "exchanges", {"id": "exchanges", **_skill("exchanges")})

    landed = lands_before_the_first_write(monkeypatch, made_meanwhile)
    saved = await client.put("/api/skills/returns", json=_skill("returns", "How returns are answered."))
    await finished(landed)

    assert saved.status_code == 200, saved.text
    library = await _library()
    assert library["returns"]["description"] == "How returns are answered."
    assert "exchanges" in library


@pytest.mark.parametrize("by", BY)
async def test_a_skill_deleted_while_another_is_saved_stays_deleted(client, monkeypatch, by):
    for name in ("returns", "exchanges"):
        assert (await client.post("/api/skills", json=_skill(name))).status_code == 200

    async def deleted_meanwhile():
        if by == "this-process":
            assert (await client.delete("/api/skills/exchanges")).status_code == 200
        else:
            await written_elsewhere("skills", "exchanges", None)

    landed = lands_before_the_first_write(monkeypatch, deleted_meanwhile)
    saved = await client.put("/api/skills/returns", json=_skill("returns", "How returns are answered."))
    await finished(landed)

    assert saved.status_code == 200, saved.text
    assert set(await _library()) == {"returns"}


# ── repos ────────────────────────────────────────────────────────────────────


def _repo(repo_id: str, path, **extra) -> dict:
    return {"id": repo_id, "name": repo_id, "path": str(path), **extra}


async def _repos() -> dict:
    from core.routes.repos import load_repos

    return {r["id"]: r for r in await load_repos()}


@pytest.mark.parametrize("by", BY)
async def test_a_repo_added_while_the_list_is_read_is_kept(client, monkeypatch, tmp_path, by):
    """The screen's own read of the repos settles stale statuses and writes them back."""
    from core.routes import repos

    (tmp_path / "shop").mkdir()
    (tmp_path / "docs").mkdir()
    await repos.save_repos([_repo("repo_shop", tmp_path / "shop", status="error", error_message="was down")])

    async def added_meanwhile():
        if by == "this-process":
            assert (await client.post("/api/repos", json=_repo("repo_docs", tmp_path / "docs"))).status_code == 200
        else:
            await written_elsewhere("repos", str(tmp_path / "docs"), _repo("repo_docs", tmp_path / "docs"))

    landed = lands_before_the_first_write(monkeypatch, added_meanwhile)
    read = await client.get("/api/repos")
    await finished(landed)

    assert read.status_code == 200, read.text
    stored = await _repos()
    assert stored["repo_shop"]["status"] == "pending"
    assert "repo_docs" in stored


@pytest.mark.parametrize("by", BY)
async def test_a_repo_deleted_while_the_list_is_read_stays_deleted(client, monkeypatch, tmp_path, by):
    from core.routes import repos

    (tmp_path / "shop").mkdir()
    (tmp_path / "docs").mkdir()
    await repos.save_repos([_repo("repo_shop", tmp_path / "shop", status="error"),
                            _repo("repo_docs", tmp_path / "docs", status="error")])

    async def deleted_meanwhile():
        if by == "this-process":
            assert (await client.delete("/api/repos/repo_docs")).status_code == 200
        else:
            await written_elsewhere("repos", str(tmp_path / "docs"), None)

    landed = lands_before_the_first_write(monkeypatch, deleted_meanwhile)
    assert (await client.get("/api/repos")).status_code == 200
    await finished(landed)

    assert set(await _repos()) == {"repo_shop"}


# ── database connections ─────────────────────────────────────────────────────


def _connection(config_id: str, path) -> dict:
    return {"id": config_id, "name": config_id, "db_type": "sqlite", "connection_string": f"sqlite:///{path}"}


async def _connections() -> dict:
    from core.routes.db_configs import load_db_configs

    return {c["id"]: c for c in await load_db_configs()}


@pytest.mark.parametrize("by", BY)
async def test_a_connection_deleted_while_another_is_added_stays_deleted(client, monkeypatch, tmp_path, by):
    assert (await client.post("/api/db-configs", json=_connection("db_orders", tmp_path / "o.db"))).status_code == 200

    async def deleted_meanwhile():
        if by == "this-process":
            assert (await client.delete("/api/db-configs/db_orders")).status_code == 200
        else:
            await written_elsewhere("db_configs", "db_orders", None)

    landed = lands_before_the_first_write(monkeypatch, deleted_meanwhile)
    added = await client.post("/api/db-configs", json=_connection("db_stock", tmp_path / "s.db"))
    await finished(landed)

    assert added.status_code == 200, added.text
    assert set(await _connections()) == {"db_stock"}


@pytest.mark.parametrize("by", BY)
async def test_a_schema_read_keeps_a_connection_added_meanwhile(client, monkeypatch, tmp_path, by):
    with sqlite3.connect(tmp_path / "o.db") as db:
        db.execute("create table orders (id integer primary key, item text)")
    assert (await client.post("/api/db-configs", json=_connection("db_orders", tmp_path / "o.db"))).status_code == 200

    async def added_meanwhile():
        if by == "this-process":
            added = await client.post("/api/db-configs", json=_connection("db_stock", tmp_path / "s.db"))
            assert added.status_code == 200
        else:
            await written_elsewhere("db_configs", "db_stock", _connection("db_stock", tmp_path / "s.db"))

    landed = lands_before_the_first_write(monkeypatch, added_meanwhile)
    read = await client.post("/api/db-configs/db_orders/refresh-schema")
    await finished(landed)

    assert read.status_code == 200, read.text
    stored = await _connections()
    assert stored["db_orders"]["status"] == "connected" and "orders" in stored["db_orders"]["schema_info"]
    assert "db_stock" in stored


# ── tool groups ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("by", BY)
async def test_a_tool_group_made_while_another_is_made_is_kept(client, monkeypatch, by):
    from core.routes.tools import TOOL_GROUPS

    async def made_meanwhile():
        if by == "this-process":
            assert (await client.post("/api/tools/groups", json={"name": "Pine"})).status_code == 200
        else:
            await written_elsewhere(TOOL_GROUPS, "grp_pine", {"id": "grp_pine", "name": "Pine", "description": ""})

    landed = lands_before_the_first_write(monkeypatch, made_meanwhile)
    made = await client.post("/api/tools/groups", json={"name": "Harbor"})
    await finished(landed)

    assert made.status_code == 200, made.text
    names = {g["name"] for g in (await client.get("/api/tools/groups")).json()}
    assert names == {"Harbor", "Pine"}


@pytest.mark.parametrize("by", BY)
async def test_a_tool_group_deleted_while_another_is_made_stays_deleted(client, monkeypatch, by):
    from core.routes.tools import TOOL_GROUPS

    pine = (await client.post("/api/tools/groups", json={"name": "Pine"})).json()

    async def deleted_meanwhile():
        if by == "this-process":
            assert (await client.delete(f"/api/tools/groups/{pine['id']}")).status_code == 200
        else:
            await written_elsewhere(TOOL_GROUPS, pine["id"], None)

    landed = lands_before_the_first_write(monkeypatch, deleted_meanwhile)
    assert (await client.post("/api/tools/groups", json={"name": "Harbor"})).status_code == 200
    await finished(landed)

    assert {g["name"] for g in (await client.get("/api/tools/groups")).json()} == {"Harbor"}
