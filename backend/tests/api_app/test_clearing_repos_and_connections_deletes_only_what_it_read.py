"""Clearing the repos or the database connections deletes only those it read (F1847).

Settings' "Clear data" read the repos, dropped each one's code index, then wrote an empty list, and read the database
connections and wrote an empty list; neither took the store's own write lock. A repo added between that read and
the write was deleted with its index left behind (never dropped), and a connection added meanwhile was deleted too.
Now each takes its store's lock and deletes only the rows it read, each repo's index dropped first.

The other writer starts just before the clear's first write reaches the store (`tests/_fakes/meanwhile.py`): one in this
process, through the store's own door (it waits for the clear's write and lands after it), and one in another process,
writing the row directly.
"""
from __future__ import annotations

import pytest

from tests._fakes.meanwhile import BY, finished, lands_before_the_first_write, written_elsewhere

HARBOR = {"id": "repo_harbor", "name": "Harbor & Pine site", "path": "/srv/harbor-pine", "status": "indexed"}
PINE = {"id": "repo_pine", "name": "Harbor & Pine app", "path": "/srv/pine-app", "status": "pending"}


def _connection(config_id: str, name: str) -> dict:
    return {"id": config_id, "name": name, "db_type": "postgres",
            "connection_string": "postgresql://reader@db.example.com/orders", "description": "", "schema_info": "",
            "last_tested": None, "status": "untested", "error_message": None}


@pytest.mark.parametrize("by", BY)
async def test_a_repo_added_while_the_repos_are_cleared_is_kept_with_its_index(monkeypatch, client, by):
    import services.code_indexer as indexer
    from core.routes import repos

    dropped: list[str] = []
    monkeypatch.setattr(indexer, "drop_index", lambda repo_id: dropped.append(repo_id))
    await repos.put_repo(HARBOR)

    async def added():
        if by == "this-process":
            await repos.put_repo(PINE)
        else:
            await written_elsewhere("repos", PINE["path"], PINE)

    landed = lands_before_the_first_write(monkeypatch, added)
    resp = await client.post("/api/memory/clear", json={"items": ["repos"]})
    await finished(landed)
    assert resp.status_code == 200, resp.text
    assert resp.json()["cleared"]["repos"] == "Cleared 1 repo(s)"
    assert [r["id"] for r in await repos.load_repos()] == ["repo_pine"]
    assert dropped == ["repo_harbor"]


@pytest.mark.parametrize("by", BY)
async def test_a_connection_added_while_the_connections_are_cleared_is_kept(monkeypatch, client, by):
    from core.models import DBConfig
    from core.routes import db_configs

    await db_configs.create_db_config(DBConfig(**_connection("db_harbor", "Harbor & Pine orders")))

    async def added():
        if by == "this-process":
            await db_configs.create_db_config(DBConfig(**_connection("db_pine", "Harbor & Pine stock")))
        else:
            await written_elsewhere("db_configs", "db_pine", _connection("db_pine", "Harbor & Pine stock"))

    landed = lands_before_the_first_write(monkeypatch, added)
    resp = await client.post("/api/memory/clear", json={"items": ["db_configs"]})
    await finished(landed)
    assert resp.status_code == 200, resp.text
    assert resp.json()["cleared"]["db_configs"] == "Cleared 1 config(s)"
    assert [c["id"] for c in await db_configs.load_db_configs()] == ["db_pine"]


async def test_with_nothing_added_meanwhile_every_one_is_cleared(monkeypatch, client):
    import services.code_indexer as indexer
    from core.models import DBConfig
    from core.routes import db_configs, repos

    dropped: list[str] = []
    monkeypatch.setattr(indexer, "drop_index", lambda repo_id: dropped.append(repo_id))
    await repos.put_repo(HARBOR)
    await repos.put_repo(PINE)
    await db_configs.create_db_config(DBConfig(**_connection("db_harbor", "Harbor & Pine orders")))
    resp = await client.post("/api/memory/clear", json={"items": ["repos", "db_configs"]})
    assert resp.status_code == 200, resp.text
    assert await repos.load_repos() == [] and await db_configs.load_db_configs() == []
    assert sorted(dropped) == ["repo_harbor", "repo_pine"]
