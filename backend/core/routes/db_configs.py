"""
DB configuration management endpoints (CRUD + schema refresh).
"""
import asyncio
import os
from datetime import datetime
from fastapi import APIRouter, HTTPException
from core.loop_lock import LoopLock
from core.models import DBConfig

router = APIRouter()

#: The drivers that take `connect_timeout` (psycopg2, psycopg, pymysql). SQLite's
#: has no such argument and refused every refresh (F208); the rest name theirs
#: differently, so they get none rather than a wrong one.
_TIMEOUT_BACKENDS = {"postgresql", "mysql", "mariadb"}


def _connect_args(connection_string: str) -> dict:
    from sqlalchemy.engine import make_url
    if make_url(connection_string).get_backend_name() in _TIMEOUT_BACKENDS:
        return {"connect_timeout": 10}
    return {}


def _read_schema(connection_string: str) -> str:
    """The database's tables and columns, as agents are shown them. Blocking."""
    from sqlalchemy import create_engine, inspect

    from core.db_drivers import with_installed_driver

    url = with_installed_driver(connection_string)
    engine = create_engine(url, connect_args=_connect_args(connection_string))
    try:
        inspector = inspect(engine)
        schema_lines = []
        for table_name in inspector.get_table_names():
            columns = inspector.get_columns(table_name)
            col_defs = ", ".join(
                f"{col['name']} ({str(col['type'])})" for col in columns
            )
            schema_lines.append(f"  {table_name}({col_defs})")
    finally:
        engine.dispose()
    return "Tables:\n" + "\n".join(schema_lines) if schema_lines else "No tables found."


async def load_db_configs() -> list[dict]:
    from core.store import collections
    return await collections.load("db_configs")


#: One write at a time to the database connections among this process's coroutines (F1847). Each write is of one
#: connection's row: a write of the whole list put back every connection as the writer had read it, so a connection
#: added, changed or deleted while another was saved, or while a schema read took its seconds, was undone.
_lock = LoopLock()


async def save_db_configs(configs: list[dict]):
    """Replace every connection with `configs`: for a seed or an import, never a door (it undoes whatever was saved
    since a list read earlier); a door writes one connection's row."""
    from core.store import collections
    await collections.save("db_configs", configs)


async def clear_db_configs() -> int:
    """Every connection read now deleted, and no other (F1847): one added between this read and the delete is kept.
    How many were deleted."""
    from core.store import collections

    async with _lock():
        keys = [key for key, _config in await collections.load_keyed("db_configs")]
        if keys:
            await collections.write_items("db_configs", delete_keys=keys)
    return len(keys)


@router.get("/api/db-configs")
async def get_db_configs():
    return await load_db_configs()


@router.post("/api/db-configs")
async def create_db_config(config: DBConfig):
    """Make a connection, or save one over the one with its id: only its row (F1847)."""
    from core.store import collections

    async with _lock():
        await collections.put_item("db_configs", config.id, config.dict())
    return config


@router.delete("/api/db-configs/{config_id}")
async def delete_db_config(config_id: str):
    from core.store import collections

    async with _lock():
        await collections.delete_item("db_configs", config_id)
    return {"status": "success"}


async def _settle(config_id: str, fields: dict) -> None:
    """A schema read's outcome over the connection as stored now, its row only (F1847): the read takes seconds, and a
    save or a delete of the connection meanwhile is kept (a deleted one is not brought back)."""
    from core.store import collections

    async with _lock():
        await collections.update_item("db_configs", config_id, lambda stored: {**stored, **fields})


@router.post("/api/db-configs/{config_id}/refresh-schema")
async def refresh_db_schema(config_id: str):
    configs = await load_db_configs()
    config = next((c for c in configs if c["id"] == config_id), None)
    if not config:
        raise HTTPException(status_code=404, detail="DB config not found")

    connection_string = config.get("connection_string", "")
    if not connection_string:
        raise HTTPException(status_code=400, detail="No connection string configured")

    try:
        # In a worker thread: the driver's connect blocks, and on the event
        # loop it froze every other request for as long as the database took
        # to answer — 9 s behind an unreachable host (F234).
        schema_info = await asyncio.to_thread(_read_schema, connection_string)

        config["schema_info"] = schema_info
        config["status"] = "connected"
        config["error_message"] = None
        config["last_tested"] = datetime.utcnow().isoformat()
        await _settle(config_id, {k: config[k] for k in ("schema_info", "status", "error_message", "last_tested")})

        return {"status": "connected", "schema_info": schema_info}

    except Exception as e:
        config["status"] = "error"
        config["error_message"] = str(e)
        config["last_tested"] = datetime.utcnow().isoformat()
        await _settle(config_id, {k: config[k] for k in ("status", "error_message", "last_tested")})

        raise HTTPException(status_code=400, detail=str(e))
