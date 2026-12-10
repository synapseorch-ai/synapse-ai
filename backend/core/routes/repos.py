"""
Repo management endpoints (CRUD + reindex).
"""
import os
import json
from fastapi import APIRouter, HTTPException, BackgroundTasks, Body
from pydantic import BaseModel
from core.models import Repo
from core.config import load_settings
from core.loop_lock import LoopLock


class ReindexOptions(BaseModel):
    full_reindex: bool = False

router = APIRouter()

async def load_repos() -> list[dict]:
    from core.store import collections
    return await collections.load("repos")


#: One repo write at a time among this process's coroutines (F1847). Each write is of one repo's row, which is keyed by
#: its path: a write of the whole list put back every repo as the writer had read it, and the list is written by the
#: screen's own read (GET /api/repos settles index statuses) and by the indexer as it runs, so a repo added, deleted
#: or re-indexed meanwhile was undone. Across processes only Postgres's row lock holds an edit's read and write.
_lock = LoopLock()


async def save_repos(repos: list[dict]):
    """Replace every repo with `repos`: for a seed or an import, never a door (it undoes whatever was saved since a
    list read earlier); a door writes one repo (`put_repo`, `change_repo`, `remove_repo`)."""
    from core.store import collections
    await collections.save("repos", repos, key_field="path")


async def _keys_of(repo_id: str) -> list[str]:
    from core.store import collections
    return [key for key, r in await collections.load_keyed("repos") if r.get("id") == repo_id]


async def put_repo(repo: dict) -> None:
    """Write one repo under its path, and no other; a row it had under another path is deleted in the same step."""
    from core.store import collections

    async with _lock():
        stale = [k for k in await _keys_of(repo["id"]) if k != str(repo.get("path"))]
        await collections.write_items("repos", {str(repo.get("path")): repo}, stale)


async def change_repo(repo_id: str, change) -> dict | None:
    """`change(stored)` over one repo, read and written in one step; None (nothing written) when it is gone."""
    from core.store import collections

    async with _lock():
        keys = await _keys_of(repo_id)
        return await collections.update_item("repos", keys[0], change) if keys else None


async def clear_repos(before_each) -> int:
    """Every repo read now deleted, `before_each(repo)` called first for each (its code index dropped), and no other
    (F1847): a repo added between this read and the delete is kept, its index with it. How many were deleted."""
    from core.store import collections

    async with _lock():
        keyed = await collections.load_keyed("repos")
        for _key, repo in keyed:
            before_each(repo)
        if keyed:
            await collections.write_items("repos", delete_keys=[key for key, _repo in keyed])
    return len(keyed)


async def remove_repo(repo_id: str) -> bool:
    from core.store import collections

    async with _lock():
        keys = await _keys_of(repo_id)
        if keys:
            await collections.write_items("repos", delete_keys=keys)
        return bool(keys)

@router.get("/api/repos")
async def get_repos():
    repos = await load_repos()

    # What this read settles is written back field by field, each repo on its own (F1847): never the list as read.
    # Each repo's settled fields, and the status they were settled from.
    settled: dict[str, tuple[object, dict]] = {}

    def note(repo: dict, **fields) -> None:
        settled.setdefault(repo["id"], (repo.get("status"), {}))[1].update(fields)
        repo.update(fields)

    if load_settings().get("embed_code", False):
        try:
            from services.code_indexer import get_index_status, _active_threads
            for r in repos:
                if r.get("status") in ("indexing", "stopping"):
                    # Check whether the background thread is still alive.
                    # After a backend restart _active_threads is empty, so any
                    # repo left in "indexing" / "stopping" is a stale artifact.
                    thread = _active_threads.get(r["id"])
                    if not thread or not thread.is_alive():
                        note(r, status="stopped")
                    else:
                        # Thread alive — just refresh the live chunk count
                        stats = get_index_status(r["id"])
                        if stats["count"] != r.get("file_count", 0):
                            note(r, file_count=stats["count"])
                    continue

                stats = get_index_status(r["id"])
                if stats["status"] == "indexed":
                    if r.get("status") != "indexed" or r.get("file_count") != stats["count"]:
                        note(r, status="indexed", file_count=stats["count"])
                elif stats["status"] == "error":
                    msg = stats.get("message", "")
                    # Preserve "indexed" status only through transient connection
                    # exhaustion ("too many clients"). Genuine errors (missing table,
                    # schema mismatch) still flip the status so they stay visible.
                    is_connection_exhaustion = "too many clients" in msg or "remaining connection slots" in msg
                    if r.get("status") not in ("error",) and not (
                        r.get("status") == "indexed" and is_connection_exhaustion
                    ):
                        note(r, status="error", error_message=msg)
        except ImportError:
            pass
    else:
        # embed_code is off — reset any repos previously poisoned with "error"
        # (from a failed DB connection) back to "pending".
        for r in repos:
            if r.get("status") == "error":
                note(r, status="pending")

    for repo_id, (read, fields) in settled.items():
        # Only over the status this read settled from (F1847): one the indexer or a door set since ("indexed" as a
        # pass ends, "indexing" as one starts) is newer than this read, and stands; the list then says what is stored.
        def settle(stored: dict, read=read, fields=fields) -> dict:
            return {**stored, **fields} if stored.get("status") == read else stored

        now = await change_repo(repo_id, settle)
        if now is not None:
            for repo in repos:
                if repo.get("id") == repo_id:
                    repo.clear()
                    repo.update(now)
    return repos

@router.post("/api/repos")
async def create_repo(repo: Repo, background_tasks: BackgroundTasks):
    repos = await load_repos()
    for i, r in enumerate(repos):
        if r["id"] == repo.id:
            await put_repo(repo.dict())
            try:
                import core.server as _server
                await _server.restart_filesystem_mcp()
            except Exception as e:
                print(f"Warning: Failed to restart filesystem MCP after repo update: {e}")
            return repo

    await put_repo(repo.dict())

    try:
        import core.server as _server
        await _server.restart_filesystem_mcp()
    except Exception as e:
        print(f"Warning: Failed to restart filesystem MCP after adding repo: {e}")

    # Auto-index new repos if path exists and embed_code is enabled
    real_path = os.path.realpath(repo.path)
    if os.path.isdir(real_path) and load_settings().get("embed_code", False):
        try:
            from services.code_indexer import run_index
            await change_repo(repo.id, lambda stored: {**stored, "status": "indexing"})
            background_tasks.add_task(run_index, repo.id, real_path, repo.included_patterns, repo.excluded_patterns)
        except ImportError:
            pass

    return repo

@router.delete("/api/repos/{repo_id}")
async def delete_repo(repo_id: str):
    # Only a repo that is there is removed, and only its index dropped (F1480); only its row (F1847).
    if not await remove_repo(repo_id):
        raise HTTPException(status_code=404, detail="Repo not found")

    # Remove deleted repo from all agents' repos list
    try:
        from core.routes.agents import load_user_agents, save_user_agents
        agents = await load_user_agents()
        modified = False
        for agent in agents:
            if repo_id in agent.get("repos", []):
                agent["repos"] = [r for r in agent["repos"] if r != repo_id]
                modified = True
        if modified:
            await save_user_agents(agents)
            print(f"Removed repo {repo_id} from agents.")
    except Exception as e:
        print(f"Warning: Failed to remove repo {repo_id} from agents: {e}")

    # Restart filesystem MCP to drop the deleted repo path
    try:
        import core.server as _server
        await _server.restart_filesystem_mcp()
    except Exception as e:
        print(f"Warning: Failed to restart filesystem MCP after deleting repo: {e}")

    try:
        from services.code_indexer import drop_index
        drop_index(repo_id)
    except Exception as e:
        print(f"Error dropping index for repo {repo_id}: {e}")
    return {"status": "success"}

@router.post("/api/repos/{repo_id}/reindex")
async def reindex_repo(repo_id: str, background_tasks: BackgroundTasks,
                       opts: ReindexOptions = Body(default=ReindexOptions())):
    repos = await load_repos()
    repo = next((r for r in repos if r["id"] == repo_id), None)
    if not repo:
        raise HTTPException(status_code=404, detail="Repo not found")

    if not load_settings().get("embed_code", False):
        raise HTTPException(status_code=400, detail="Code indexing is disabled (embed_code=false)")

    if repo.get("status") == "indexing":
        raise HTTPException(status_code=409, detail="Repo is already being indexed")

    real_path = os.path.realpath(repo.get("path", ""))
    if not os.path.isdir(real_path):
        raise HTTPException(status_code=400, detail=f"Repo path does not exist: {repo.get('path')}")

    # Set status, on this repo's row only (F1847)
    repo["status"] = "indexing"
    repo["error_message"] = None  # Clear any previous error
    await change_repo(repo_id, lambda stored: {**stored, "status": "indexing", "error_message": None})

    # Run in background
    try:
        from services.code_indexer import run_index, COCOINDEX_AVAILABLE, _coco_import_error
        if not COCOINDEX_AVAILABLE:
            detail = _coco_import_error or "unknown import error"
            repo["status"] = "error"
            repo["error_message"] = (
                f"CocoIndex dependency error: {detail}. "
                f"Install the correct version into the backend venv: "
                f"pip install 'cocoindex>=0.3.30,<1.0' psycopg, then restart Synapse."
            )
            await change_repo(repo_id, lambda stored: {**stored, "status": "error",
                                                       "error_message": repo["error_message"]})
            raise HTTPException(
                status_code=500,
                detail=f"CocoIndex not available: {detail}. "
                       f"Install 'cocoindex>=0.3.30,<1.0' and psycopg into the backend venv, then restart."
            )
        background_tasks.add_task(run_index, repo_id, real_path,
                                  repo["included_patterns"], repo["excluded_patterns"],
                                  opts.full_reindex)
    except HTTPException:
        raise
    except ImportError as e:
        print("Indexer unavailable:", e)
        repo["status"] = "error"
        repo["error_message"] = f"Indexer import failed: {e}"
        await change_repo(repo_id, lambda stored: {**stored, "status": "error", "error_message": repo["error_message"]})
        raise HTTPException(status_code=500, detail=f"Indexer service not available: {e}")

    return {"status": "indexing_started", "full_reindex": opts.full_reindex}


@router.post("/api/repos/{repo_id}/stop-index")
async def stop_index_repo(repo_id: str):
    repos = await load_repos()
    repo = next((r for r in repos if r["id"] == repo_id), None)
    if not repo:
        raise HTTPException(status_code=404, detail="Repo not found")

    if repo.get("status") not in ("indexing", "stopping"):
        raise HTTPException(status_code=409, detail="Repo is not currently indexing")

    try:
        from services.code_indexer import stop_index
        was_running = stop_index(repo_id)
    except ImportError:
        raise HTTPException(status_code=500, detail="Indexer service not available")

    # If a live thread was signalled, mark "stopping" (thread will set "stopped" when done).
    # If no thread is alive (e.g. after a backend restart), mark "stopped" immediately.
    new_status = "stopping" if was_running else "stopped"
    await change_repo(repo_id, lambda stored: {**stored, "status": new_status})

    return {"status": new_status, "was_running": was_running}
