"""
Scale settings management routes (UI-facing, internal auth).
Provides connection testing, worker management, and DLQ access.
"""
import json
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from core.scale.config import QUEUE_NAME
from core.tenancy import get_tenant

router = APIRouter()


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

#: Settings the Scale screen shows that only the environment sets, and the
#: variable that does. Saving one used to change nothing while the screen showed
#: the saved value as the one in effect (F58).
ENV_ONLY = {
    "worker_concurrency": "WORKER_CONCURRENCY",
    "pgbouncer_mode": "PGBOUNCER_MODE",
    "max_global_queue_depth": "MAX_GLOBAL_QUEUE_DEPTH",
    "rate_limit_per_tenant_rps": "RATE_LIMIT_PER_TENANT_RPS",
    "metrics_token": "METRICS_TOKEN",
}


class ScaleConfigUpdate(BaseModel):
    """What the screen may save. Fields in `ENV_ONLY` are still accepted — the
    screen posts its whole form — and not saved."""
    redis_url: str = ""
    scale_postgres_url: str = ""
    scale_mode_enabled: bool = False
    otlp_endpoint: str = ""
    # S3 storage
    s3_bucket: str = ""
    s3_region: str = "us-east-1"
    s3_prefix: str = "synapse"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_endpoint_url: str = ""


@router.get("/scale/config")
async def get_scale_config_route():
    from core.config import load_settings
    from core.scale.config import get_scale_config
    settings = load_settings()
    cfg = get_scale_config()
    return {
        "redis_url": settings.get("redis_url", ""),
        "scale_postgres_url": settings.get("scale_postgres_url", ""),
        "scale_mode_enabled": settings.get("scale_mode_enabled", False),
        "otlp_endpoint": settings.get("otlp_endpoint", ""),
        # In effect, from the environment — see ENV_ONLY.
        "worker_concurrency": cfg.worker_concurrency,
        "pgbouncer_mode": cfg.pgbouncer_mode,
        "max_global_queue_depth": cfg.max_global_queue_depth,
        "rate_limit_per_tenant_rps": cfg.rate_limit_per_tenant_rps,
        "metrics_token": "",
        "metrics_token_set": bool(cfg.metrics_token),
        "env_only": ENV_ONLY,
        "s3_bucket": settings.get("s3_bucket", ""),
        "s3_region": settings.get("s3_region", "us-east-1"),
        "s3_prefix": settings.get("s3_prefix", "synapse"),
        "s3_access_key_id": settings.get("s3_access_key_id", ""),
        # Write-only, like the metrics token: reported as set or not, never
        # echoed. The screen posts its whole form back, so the POST treats an
        # empty secret as "unchanged" (F95).
        "s3_secret_access_key": "",
        "s3_secret_access_key_set": bool(settings.get("s3_secret_access_key")),
        "s3_endpoint_url": settings.get("s3_endpoint_url", ""),
    }


def _s3_secret(key_id: str, sent: str) -> str:
    """The secret to keep, given what a form sent. The secret is never read back
    to the screen, so an empty one means "unchanged" — except with no key id,
    where it is cleared: `SynapseS3` uses a secret only beside a key id, and a
    secret left behind after switching to role credentials is a liability."""
    from core.config import load_settings
    if not key_id:
        return ""
    return sent or load_settings().get("s3_secret_access_key", "")


@router.post("/scale/config")
async def update_scale_config_route(body: ScaleConfigUpdate):
    from core.routes.settings import save_settings

    await save_settings({
        "redis_url": body.redis_url,
        "scale_postgres_url": body.scale_postgres_url,
        "scale_mode_enabled": body.scale_mode_enabled,
        "otlp_endpoint": body.otlp_endpoint,
        "s3_bucket": body.s3_bucket,
        "s3_region": body.s3_region,
        "s3_prefix": body.s3_prefix,
        "s3_access_key_id": body.s3_access_key_id,
        "s3_secret_access_key": _s3_secret(body.s3_access_key_id, body.s3_secret_access_key),
        "s3_endpoint_url": body.s3_endpoint_url,
    })
    # Invalidate the S3 singleton so the new config is picked up immediately
    from core.s3_storage import invalidate_s3_singleton
    invalidate_s3_singleton()
    return {"status": "saved"}


# ---------------------------------------------------------------------------
# Connection testing
# ---------------------------------------------------------------------------

class S3TestRequest(BaseModel):
    s3_bucket: str
    s3_region: str = "us-east-1"
    s3_prefix: str = "synapse"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_endpoint_url: str = ""


@router.post("/scale/test-s3")
async def test_s3_connection(body: S3TestRequest):
    from core.s3_storage import SynapseS3
    if not body.s3_bucket:
        raise HTTPException(400, detail="s3_bucket is required")
    client = SynapseS3(
        bucket=body.s3_bucket,
        region=body.s3_region,
        prefix=body.s3_prefix,
        access_key_id=body.s3_access_key_id,
        # The screen no longer holds the stored secret, so it tests with that one.
        secret_access_key=_s3_secret(body.s3_access_key_id, body.s3_secret_access_key),
        endpoint_url=body.s3_endpoint_url,
    )
    return client.test_connection()


@router.post("/scale/test-redis")
async def test_redis_connection(request: Request):
    body = await request.json()
    redis_url = body.get("redis_url", "")
    if not redis_url:
        raise HTTPException(400, detail="redis_url is required")
    try:
        from core.scale.pubsub import get_redis_client
        client = get_redis_client(redis_url)
        await client.ping()
        await client.aclose()
        return {"status": "ok", "message": "Redis connection successful"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.post("/scale/test-postgres")
async def test_postgres_connection(request: Request):
    body = await request.json()
    pg_url = body.get("postgres_url", "")
    if not pg_url:
        raise HTTPException(400, detail="postgres_url is required")
    try:
        from core.scale.db import build_engine
        from core.store.engine import normalise_db_url
        engine = build_engine(normalise_db_url(pg_url))
        async with engine.connect() as conn:
            from sqlalchemy import text
            await conn.execute(text("SELECT 1"))
        await engine.dispose()
        return {"status": "ok", "message": "Postgres connection successful"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


# ---------------------------------------------------------------------------
# Workers
# ---------------------------------------------------------------------------

@router.get("/scale/workers")
async def list_workers(request: Request):
    session_factory = getattr(request.app.state, "pg_session_factory", None)
    if not session_factory:
        return []

    from sqlalchemy import select
    from core.scale.models_db import WorkerDB

    async with session_factory() as session:
        result = await session.execute(select(WorkerDB))
        rows = result.scalars().all()

    return [
        {
            "worker_id": r.worker_id,
            "hostname": r.hostname,
            "address": r.address,
            "status": r.status,
            "active_jobs": r.active_jobs,
            "max_jobs": r.max_jobs,
            "last_heartbeat": str(r.last_heartbeat) if r.last_heartbeat else None,
            "mcp_disabled": r.mcp_disabled or [],
        }
        for r in rows
    ]


@router.delete("/scale/workers/{worker_id}")
async def remove_worker(worker_id: str, request: Request):
    session_factory = getattr(request.app.state, "pg_session_factory", None)
    if not session_factory:
        raise HTTPException(503, detail="Postgres not configured")

    from sqlalchemy import delete
    from core.scale.models_db import WorkerDB

    async with session_factory() as session:
        await session.execute(delete(WorkerDB).where(WorkerDB.worker_id == worker_id))
        await session.commit()

    return {"status": "removed", "worker_id": worker_id}


@router.get("/scale/workers/{worker_id}/health")
async def worker_health(worker_id: str, request: Request):
    """Proxy health check request to the worker's /health endpoint."""
    session_factory = getattr(request.app.state, "pg_session_factory", None)
    if not session_factory:
        raise HTTPException(503, detail="Postgres not configured")

    from sqlalchemy import select
    from core.scale.models_db import WorkerDB

    async with session_factory() as session:
        result = await session.execute(
            select(WorkerDB).where(WorkerDB.worker_id == worker_id)
        )
        row = result.scalar_one_or_none()

    if not row:
        raise HTTPException(404, detail=f"Worker '{worker_id}' not found")
    if not row.address:
        raise HTTPException(400, detail="Worker has no address configured")

    import time
    import httpx
    start = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{row.address}/health")
            latency_ms = round((time.monotonic() - start) * 1000)
            return {"status": "ok", "latency_ms": latency_ms, "data": resp.json()}
    except Exception as e:
        latency_ms = round((time.monotonic() - start) * 1000)
        return {"status": "error", "latency_ms": latency_ms, "message": str(e)}


# ---------------------------------------------------------------------------
# Queue stats
# ---------------------------------------------------------------------------

@router.get("/scale/queue")
async def queue_stats(request: Request):
    redis = getattr(request.app.state, "redis", None)
    if not redis:
        return {"available": False}

    from core.scale.config import get_scale_config
    cfg = get_scale_config()

    # ARQ stores pending jobs in a Redis sorted set (ZSET), not a list.
    queued = 0
    try:
        queued = await redis.zcard(QUEUE_NAME) or 0
    except Exception:
        queued = 0

    session_factory = getattr(request.app.state, "pg_session_factory", None)
    active = 0
    failed = 0
    if session_factory:
        try:
            from sqlalchemy import select, func
            from core.scale.models_db import OrchestrationRunDB
            async with session_factory() as session:
                r = await session.execute(
                    select(
                        OrchestrationRunDB.status,
                        func.count().label("cnt"),
                    ).group_by(OrchestrationRunDB.status)
                )
                for row in r.all():
                    if row.status == "running":
                        active = row.cnt
                    elif row.status == "failed":
                        failed = row.cnt
        except Exception:
            pass

    dlq_count = 0
    if session_factory:
        try:
            from sqlalchemy import select, func
            from core.scale.models_db import DeadLetterQueueDB
            async with session_factory() as session:
                r = await session.execute(
                    select(func.count()).select_from(DeadLetterQueueDB).where(
                        DeadLetterQueueDB.tenant_id == get_tenant(),
                        DeadLetterQueueDB.resolved == False,  # noqa: E712
                    )
                )
                dlq_count = r.scalar() or 0
        except Exception:
            pass

    return {
        "available": True,
        "queued": queued,
        "active": active,
        "failed": failed,
        "dlq_count": dlq_count,
    }


# ---------------------------------------------------------------------------
# Dead Letter Queue
# ---------------------------------------------------------------------------

@router.get("/scale/dlq")
async def list_dlq(request: Request):
    session_factory = getattr(request.app.state, "pg_session_factory", None)
    if not session_factory:
        return []

    from sqlalchemy import select
    from core.scale.models_db import DeadLetterQueueDB

    async with session_factory() as session:
        result = await session.execute(
            select(DeadLetterQueueDB)
            .where(DeadLetterQueueDB.tenant_id == get_tenant())
            .where(DeadLetterQueueDB.resolved == False)  # noqa: E712
            .order_by(DeadLetterQueueDB.last_failed_at.desc())
            .limit(50)
        )
        rows = result.scalars().all()

    return [
        {
            "id": str(r.id),
            "run_id": r.run_id,
            "orchestration_id": r.orchestration_id,
            "job_function": r.job_function,
            "error_message": r.error_message,
            "attempt_count": r.attempt_count,
            "last_failed_at": str(r.last_failed_at) if r.last_failed_at else None,
        }
        for r in rows
    ]


@router.post("/scale/dlq/{dlq_id}/retry")
async def retry_dlq_job(dlq_id: str, request: Request):
    """Resume a dead job's run, and mark the dead letter resolved once it is queued.

    A dead letter is a job that died outside the engine (see `_dead_job`), and
    the run it left is `failed` at the step it had reached. Retrying resumes
    it there with `resume_failed_job`. It used to re-enqueue the original job
    with the run id, orchestration id and input, which started the run again
    from its entry step over its own checkpoint.
    """
    session_factory = getattr(request.app.state, "pg_session_factory", None)
    arq_redis = getattr(request.app.state, "arq_redis", None)
    if not session_factory or not arq_redis:
        raise HTTPException(503, detail="Scale mode not available")

    import time
    import uuid as _uuid
    from sqlalchemy import select, update
    from core.scale.models_db import DeadLetterQueueDB, OrchestrationRunDB

    try:
        entry_id = _uuid.UUID(dlq_id)
    except ValueError:
        raise HTTPException(404, detail="DLQ entry not found")

    async with session_factory() as session:
        row = (await session.execute(
            select(DeadLetterQueueDB).where(
                DeadLetterQueueDB.id == entry_id,
                DeadLetterQueueDB.tenant_id == get_tenant(),
            )
        )).scalar_one_or_none()
        run = None
        if row and row.run_id:
            run = (await session.execute(
                select(OrchestrationRunDB).where(
                    OrchestrationRunDB.run_id == row.run_id,
                    OrchestrationRunDB.tenant_id == get_tenant(),
                )
            )).scalar_one_or_none()

    if not row:
        raise HTTPException(404, detail="DLQ entry not found")

    if run is None or not run.current_step_id:
        raise HTTPException(
            409,
            detail="This run never reached a step, so there is nothing to resume — start it again.",
        )
    if run.status not in ("failed", "cancelled"):
        raise HTTPException(409, detail=f"The run is {run.status}; only a failed or cancelled run can be resumed.")

    from core.scale.replay import queue_replay
    job = await queue_replay(getattr(request.app.state, "redis", None) or arq_redis, arq_redis, run.run_id)
    if job is None:
        raise HTTPException(409, detail="A retry of this run is already queued.")

    async with session_factory() as session:
        await session.execute(
            update(DeadLetterQueueDB)
            .where(DeadLetterQueueDB.id == entry_id)
            .values(resolved=True)
        )
        await session.commit()

    return {"status": "re-enqueued", "dlq_id": dlq_id, "run_id": run.run_id}


# ---------------------------------------------------------------------------
# Tenants
# ---------------------------------------------------------------------------
#
# There is no tenant CRUD here any more. `GET`/`POST`/`DELETE /scale/tenants`
# let an operator create tenants from the settings UI, which made tenancy a
# feature of the shipped product rather than a capability of the engine.
#
# This build is single-tenant and offers no way to become otherwise. The engine
# resolves everything through `core.tenancy.get_tenant()`, and `tenant_scope()`
# refuses to open unless an embedder has registered a resource provider. See
# core/tenancy.py for why that boundary sits where it does.



# ---------------------------------------------------------------------------
# Analytics & Run Dashboard
# ---------------------------------------------------------------------------

async def _cost_rows(session, since) -> list[dict]:
    """What the runs started since `since` cost, for Cost today: each open run a row of its own (its record holds 0
    until its end, so its calls are read for it, `run_spend.so_far`), every finished one in one sum.

    Runs at the top only: a run nested under another is in its parent's figure, open or finished (F251), and its own
    record beside it counted the same calls twice (F1779). One statement, so a run that ends as this is read is
    counted once, open or finished.
    """
    from sqlalchemy import case, func, select

    from core.orchestration.run_spend import OPEN
    from core.scale.models_db import OrchestrationRunDB

    today = (
        select(case((OrchestrationRunDB.status.in_(sorted(OPEN)), OrchestrationRunDB.run_id)).label("open_run"),
               OrchestrationRunDB.tenant_id, OrchestrationRunDB.total_cost_usd)
        .where(OrchestrationRunDB.created_at >= since, ~OrchestrationRunDB.run_id.contains("__", autoescape=True))
        .subquery()
    )
    rows = await session.execute(
        select(today.c.open_run, today.c.tenant_id, func.sum(today.c.total_cost_usd))
        .group_by(today.c.open_run, today.c.tenant_id)
    )
    return [{"run_id": run_id, "status": "running" if run_id else "ended", "tenant_id": tenant, "total_cost_usd": cost}
            for run_id, tenant, cost in rows.all()]


@router.get("/scale/analytics")
async def scale_analytics(request: Request):
    """Aggregated run analytics for the scale dashboard."""
    session_factory = getattr(request.app.state, "pg_session_factory", None)
    if not session_factory:
        return {"available": False}

    try:
        from sqlalchemy import select, func
        from core.scale.models_db import OrchestrationRunDB, WorkerDB
        from datetime import datetime

        today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)

        async with session_factory() as session:
            # Status breakdown
            r = await session.execute(
                select(OrchestrationRunDB.status, func.count().label("cnt"))
                .group_by(OrchestrationRunDB.status)
            )
            status_counts: dict = {row.status: row.cnt for row in r.all()}
            total_runs = sum(status_counts.values())
            completed = status_counts.get("completed", 0)
            success_rate = round(completed / total_runs * 100, 1) if total_runs else 0.0

            # Runs today
            r = await session.execute(
                select(func.count()).select_from(OrchestrationRunDB).where(
                    OrchestrationRunDB.created_at >= today_start
                )
            )
            runs_today = r.scalar() or 0

            # Avg cost, all time, over whole finished runs (F1789): an open run's record holds 0 until its end, and a
            # nested run's calls are in its parent's figure already.
            from core.orchestration.run_spend import OPEN
            r = await session.execute(
                select(func.avg(OrchestrationRunDB.total_cost_usd)).where(
                    OrchestrationRunDB.total_cost_usd.isnot(None),
                    OrchestrationRunDB.status.notin_(sorted(OPEN)),
                    ~OrchestrationRunDB.run_id.contains("__", autoescape=True),
                )
            )
            avg_cost_usd = round(float(r.scalar() or 0), 6)

            cost_rows = await _cost_rows(session, today_start)

            # Avg duration for completed runs (seconds)
            r = await session.execute(
                select(
                    func.avg(
                        func.extract("epoch", OrchestrationRunDB.ended_at)
                        - func.extract("epoch", OrchestrationRunDB.started_at)
                    )
                ).where(
                    OrchestrationRunDB.status == "completed",
                    OrchestrationRunDB.ended_at.isnot(None),
                    OrchestrationRunDB.started_at.isnot(None),
                )
            )
            avg_duration_seconds = round(float(r.scalar() or 0), 1)

            # Cache hit rate: cache_read_tokens / total_tokens_used
            r = await session.execute(
                select(
                    func.sum(OrchestrationRunDB.cache_read_tokens).label("cache_reads"),
                    func.sum(OrchestrationRunDB.total_tokens_used).label("total_tokens"),
                ).where(OrchestrationRunDB.total_tokens_used.isnot(None))
            )
            row = r.one()
            cache_reads = int(row.cache_reads or 0)
            total_tokens = int(row.total_tokens or 0)
            cache_hit_rate = round(cache_reads / total_tokens * 100, 1) if total_tokens else 0.0

            # Workers online
            r = await session.execute(
                select(func.count()).select_from(WorkerDB).where(WorkerDB.status == "online")
            )
            workers_online = r.scalar() or 0

        # An open run counts what its calls have spent so far (F1779); read once the session above is given back.
        from core.orchestration.run_spend import so_far
        total_cost_usd_today = round(sum(float(row["total_cost_usd"] or 0) for row in await so_far(cost_rows)), 6)

        return {
            "available": True,
            "total_runs": total_runs,
            "runs_today": runs_today,
            "status_counts": status_counts,
            "success_rate": success_rate,
            "avg_cost_usd": avg_cost_usd,
            "total_cost_usd_today": total_cost_usd_today,
            "avg_duration_seconds": avg_duration_seconds,
            "cache_hit_rate": cache_hit_rate,
            "workers_online": workers_online,
        }
    except Exception as e:
        return {"available": False, "error": str(e)}


@router.get("/scale/runs")
async def list_scale_runs(request: Request, limit: int = 20, session_id: str = None):
    """List recent orchestration runs from Postgres for the scale dashboard."""
    session_factory = getattr(request.app.state, "pg_session_factory", None)
    if not session_factory:
        return []

    try:
        from sqlalchemy import select
        from sqlalchemy.orm import defer
        from core.scale.models_db import OrchestrationRunDB

        async with session_factory() as session:
            q = (
                select(OrchestrationRunDB)
                # A list never reads the run's copy of its workflow (F443).
                .options(defer(OrchestrationRunDB.definition))
                .order_by(OrchestrationRunDB.created_at.desc())
                .limit(min(limit, 100))
            )
            if session_id:
                q = q.where(OrchestrationRunDB.session_id == session_id)
            result = await session.execute(q)
            rows = result.scalars().all()

        listed = [
            {
                "run_id": r.run_id,
                "orchestration_id": r.orchestration_id,
                "session_id": r.session_id,
                "tenant_id": r.tenant_id,
                "status": r.status,
                "started_at": str(r.started_at) if r.started_at else None,
                "ended_at": str(r.ended_at) if r.ended_at else None,
                "total_cost_usd": r.total_cost_usd,
                "total_tokens_used": r.total_tokens_used,
                "worker_id": r.worker_id,
            }
            for r in rows
        ]
    except Exception:
        return []
    # A run still open: what its calls have spent so far; its own totals come at its end (F1775).
    from core.orchestration.run_spend import so_far
    return await so_far(listed)


@router.get("/scale/runs/{run_id}")
async def get_scale_run(run_id: str, request: Request):
    """Fetch a single orchestration run by run_id (for the search feature)."""
    session_factory = getattr(request.app.state, "pg_session_factory", None)
    if not session_factory:
        raise HTTPException(503, detail="Postgres not configured")

    try:
        from sqlalchemy import select
        from core.scale.models_db import OrchestrationRunDB

        async with session_factory() as session:
            result = await session.execute(
                select(OrchestrationRunDB).where(OrchestrationRunDB.run_id == run_id)
            )
            row = result.scalar_one_or_none()

        if not row:
            raise HTTPException(404, detail=f"Run '{run_id}' not found")

        found = {
            "run_id": row.run_id,
            "orchestration_id": row.orchestration_id,
            "session_id": row.session_id,
            "tenant_id": row.tenant_id,
            "status": row.status,
            "started_at": str(row.started_at) if row.started_at else None,
            "ended_at": str(row.ended_at) if row.ended_at else None,
            "total_cost_usd": row.total_cost_usd,
            "total_tokens_used": row.total_tokens_used,
            "worker_id": row.worker_id,
            "current_step_id": row.current_step_id,
            "waiting_for_human": row.waiting_for_human,
            "human_prompt": row.human_prompt,
            "cache_hit_count": row.cache_hit_count,
            "estimated_savings_usd": row.estimated_savings_usd,
        }
        # A run still open: what its calls have spent so far (F1775).
        from core.orchestration.run_spend import so_far
        return (await so_far([found]))[0]
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, detail=str(e))
