"""
V2 External API Endpoints
--------------------------
Scalable async API that enqueues jobs to Redis ARQ workers instead of
running orchestrations in-process. All routes are protected by API key auth.

Differences from V1:
  - Orchestration runs return 202 immediately with run_id
  - Events delivered via Redis Streams (SSE with Last-Event-ID reconnect)
  - Webhooks supported for fire-and-forget patterns
  - Agent chat sessions backed by Postgres (persistent across server restarts)
  - Cancellation is distributed (works across multiple API servers + workers)

V1 API is completely unchanged.
"""
import json
import time
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, field_validator

from core.images import checked_images
from core.routes.api_v1 import refuse_engine_keys

from core.api_key_middleware import require_api_key
from core.scale.config import QUEUE_NAME
from core.tenancy import get_tenant

router = APIRouter()


# ---------------------------------------------------------------------------
# Request / Response Models
# ---------------------------------------------------------------------------

class V2OrchestrationRunRequest(BaseModel):
    # A field it does not know is refused by name, as v1 and cloud's v2 refuse it
    # (F434): `initial_state` used to be dropped here without a word, the run
    # starting with none of the caller's inputs.
    model_config = ConfigDict(extra="forbid")

    message: str = ""
    session_id: str | None = None
    # The run's inputs, merged into its shared state — v1's field and rule (D126).
    initial_state: dict = {}
    webhook_url: str | None = None
    webhook_secret: str | None = None

    @field_validator("initial_state")
    @classmethod
    def _no_engine_keys(cls, value: dict) -> dict:
        return refuse_engine_keys(value)
    # No `tenant_id`. It was accepted from the request body and written onto
    # the run row, so any caller who could reach this endpoint could label its
    # run with any tenant. The tenant comes from the execution context now —
    # see core/tenancy.py.


class V2ResumeRequest(BaseModel):
    # v1's rules (F232): a misspelt field is refused by name rather than
    # answering the question with `{}`, and an empty answer is refused.
    model_config = ConfigDict(extra="forbid")

    response: dict | str
    webhook_url: str | None = None
    webhook_secret: str | None = None
    # Which of a team step's questions (TEAM1e): the pause's `questions[].question_id`.
    question_id: str | None = None


class V2ChatRequest(BaseModel):
    # A misspelt field is refused by name, not dropped (F434), as v1's chat does.
    model_config = ConfigDict(extra="forbid")

    message: str
    agent: str | None = None
    session_id: str | None = None
    images: list[str] = []
    webhook_url: str | None = None
    webhook_secret: str | None = None

    # Refused here with a 422, not inside the worker's ChatRequest (F69).
    _check_images = checked_images()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require_scale_mode(request: Request):
    redis = getattr(request.app.state, "redis", None)
    if not redis:
        raise HTTPException(
            status_code=503,
            detail="Scale mode is not enabled. Set redis_url in Settings > Scale to use V2 API.",
        )
    return redis


def _get_arq_redis(request: Request):
    arq = getattr(request.app.state, "arq_redis", None)
    if not arq:
        raise HTTPException(503, detail="ARQ Redis connection not available.")
    return arq


def _get_pg_session_factory(request: Request):
    sf = getattr(request.app.state, "pg_session_factory", None)
    if not sf:
        raise HTTPException(503, detail="Postgres connection not available.")
    return sf


def _new_run_id(orch_id: str) -> str:
    from core.run_ids import new_run_id
    return new_run_id(orch_id)


def _new_session_id() -> str:
    return f"sess_{uuid.uuid4().hex[:16]}"


async def _check_tenant_quota(session_factory, tenant_id: str, redis) -> None:
    """Raise 429 if the tenant has exceeded their queued run limit."""
    try:
        from sqlalchemy import select, func
        from core.scale.models_db import OrchestrationRunDB, TenantDB

        async with session_factory() as session:
            # Get tenant limits (use defaults if tenant not found)
            t_result = await session.execute(
                select(TenantDB).where(TenantDB.tenant_id == tenant_id)
            )
            tenant = t_result.scalar_one_or_none()
            max_queued = tenant.max_queued_runs if tenant else 1000

            # Count active + queued runs for this tenant — runs, not their
            # nested children (`{run}__…`), which run inside their parent: one
            # run with nested steps used to count once per live child (F292),
            # as cloud's admission did (F283). `autoescape`: `_` is a LIKE
            # wildcard, and run ids are full of it (state_store.list_runs).
            count_result = await session.execute(
                select(func.count()).select_from(OrchestrationRunDB).where(
                    OrchestrationRunDB.tenant_id == tenant_id,
                    OrchestrationRunDB.status.in_(["running", "queued", "paused"]),
                    ~OrchestrationRunDB.run_id.contains("__", autoescape=True),
                )
            )
            active_count = count_result.scalar() or 0

        if active_count >= max_queued:
            raise HTTPException(
                status_code=429,
                detail=f"Tenant '{tenant_id}' queue limit ({max_queued}) exceeded.",
                headers={"Retry-After": "30"},
            )
    except HTTPException:
        raise
    except Exception:
        pass  # Don't block runs due to quota check failures


async def _check_global_queue_depth(redis, queue_name: str, max_depth: int) -> None:
    """Raise 503 if the global queue depth exceeds the configured maximum."""
    try:
        depth = await redis.zcard(queue_name)
        if depth >= max_depth:
            raise HTTPException(
                status_code=503,
                detail="System at capacity. Please retry later.",
                headers={"Retry-After": "60"},
            )
    except HTTPException:
        raise
    except Exception:
        pass


async def _check_rate_limit(redis, tenant_id: str, max_rps: int) -> None:
    """Sliding-window rate limit per tenant using Redis INCR + EXPIRE.
    Raises 429 when tenant exceeds max_rps requests per second."""
    if max_rps <= 0:
        return
    try:
        import time as _time
        window_key = f"synapse:ratelimit:{tenant_id}:{int(_time.time())}"
        count = await redis.incr(window_key)
        if count == 1:
            await redis.expire(window_key, 2)  # 2s TTL covers the 1s window + lag
        if count > max_rps:
            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded.",
                headers={
                    "X-RateLimit-Limit": str(max_rps),
                    "X-RateLimit-Remaining": "0",
                    "Retry-After": "1",
                },
            )
    except HTTPException:
        raise
    except Exception:
        pass


async def _create_run_row(session_factory, run_id: str, orch_id: str, tenant_id: str) -> None:
    """Pre-create the orchestration_runs row so status polling works immediately."""
    from core.store.models import OrchestrationRunDB

    async with session_factory() as session:
        session.add(OrchestrationRunDB(
            run_id=run_id,
            orchestration_id=orch_id,
            tenant_id=tenant_id,
            status="queued",
            shared_state={},
            step_history=[],
            started_at=datetime.now(timezone.utc),
        ))
        await session.commit()


# ---------------------------------------------------------------------------
# Orchestration endpoints
# ---------------------------------------------------------------------------

def _workspace_row(row) -> bool:
    """Whether an orchestrations row is workspace content — never the AI
    builder's own machinery, nor one cloud soft-deleted (F96, as v1 and MCP
    read it: `builder_tools._is_visible`)."""
    from core.builder_tools import _is_visible
    return _is_visible({**(row.definition or {}), "is_active": row.is_active})


async def _refuse_hidden_orchestration(sf, orch_id: str | None, not_found: str) -> None:
    """404 when `orch_id` names a stored orchestration that is not workspace
    content. One the table does not hold is left to the caller, as before."""
    if not orch_id:
        return
    from sqlalchemy import select
    from core.scale.models_db import OrchestrationDB

    async with sf() as session:
        row = (await session.execute(
            select(OrchestrationDB).where(OrchestrationDB.id == orch_id))).scalar_one_or_none()
    if row is not None and not _workspace_row(row):
        raise HTTPException(404, detail=not_found)


async def _refuse_builder_run(request: Request, run_id: str) -> None:
    """404 a run of the AI builder's own orchestration (F96), as v1 does: their
    ids (`run_orch_native_builder_<ms>_…`) are guessable."""
    from core.run_ids import orchestration_of
    await _refuse_hidden_orchestration(_get_pg_session_factory(request), orchestration_of(run_id),
                                       f"Run '{run_id}' not found.")


@router.get("/orchestrations")
async def v2_list_orchestrations(
    request: Request,
    _: dict = Depends(require_api_key),
):
    """List all orchestration definitions from Postgres."""
    _require_scale_mode(request)
    sf = _get_pg_session_factory(request)

    from sqlalchemy import select
    from core.scale.models_db import OrchestrationDB

    async with sf() as session:
        result = await session.execute(
            select(OrchestrationDB.id, OrchestrationDB.name, OrchestrationDB.description, OrchestrationDB.updated_at,
                   OrchestrationDB.definition, OrchestrationDB.is_active)
        )
        rows = [r for r in result.all() if _workspace_row(r)]

    return [
        {
            "id": r.id,
            "name": r.name,
            "description": r.description,
            "updated_at": str(r.updated_at) if r.updated_at else None,
        }
        for r in rows
    ]


@router.get("/orchestrations/{orch_id}")
async def v2_get_orchestration(
    orch_id: str,
    request: Request,
    _: dict = Depends(require_api_key),
):
    """Get a single orchestration definition from Postgres."""
    _require_scale_mode(request)
    sf = _get_pg_session_factory(request)

    from sqlalchemy import select
    from core.scale.models_db import OrchestrationDB

    async with sf() as session:
        result = await session.execute(
            select(OrchestrationDB).where(OrchestrationDB.id == orch_id)
        )
        row = result.scalar_one_or_none()

    if not row or not _workspace_row(row):
        raise HTTPException(404, detail=f"Orchestration '{orch_id}' not found.")
    return row.definition


@router.post("/orchestrations/{orch_id}/run", status_code=202)
async def v2_run_orchestration(
    orch_id: str,
    body: V2OrchestrationRunRequest,
    request: Request,
    _: dict = Depends(require_api_key),
):
    """
    Enqueue an orchestration run. Returns immediately with run_id.
    Worker picks up the job from Redis ARQ queue.
    """
    redis = _require_scale_mode(request)
    arq_redis = _get_arq_redis(request)
    sf = _get_pg_session_factory(request)

    from core.scale.config import get_scale_config
    cfg = get_scale_config()

    tenant_id = get_tenant()
    queue_name = QUEUE_NAME

    # Never the AI builder's own (F96): the worker would run it.
    await _refuse_hidden_orchestration(sf, orch_id, f"Orchestration '{orch_id}' not found.")

    # Rate limit + quota + backpressure checks
    await _check_rate_limit(redis, tenant_id, cfg.rate_limit_per_tenant_rps)
    await _check_tenant_quota(sf, tenant_id, redis)
    await _check_global_queue_depth(redis, queue_name, cfg.max_global_queue_depth)

    run_id = _new_run_id(orch_id)

    # Pre-create run row so status polling works immediately
    await _create_run_row(sf, run_id, orch_id, tenant_id)

    # Enqueue to ARQ
    await arq_redis.enqueue_job(
        "run_orchestration_job",
        run_id=run_id,
        orch_id=orch_id,
        initial_input=body.message,
        session_id=body.session_id,
        initial_state=body.initial_state or None,
        webhook_url=body.webhook_url,
        webhook_secret=body.webhook_secret,
        _queue_name=queue_name,
        _job_id=run_id,
    )

    # Record metric
    from core.scale.metrics import record_run_enqueued
    record_run_enqueued(tenant_id=tenant_id, orch_id=orch_id)

    return {
        "run_id": run_id,
        "status": "queued",
        "stream_url": f"/api/v2/orchestrations/runs/{run_id}/stream",
        "status_url": f"/api/v2/orchestrations/runs/{run_id}/status",
    }


@router.get("/orchestrations/runs/{run_id}/status")
async def v2_run_status(
    run_id: str,
    request: Request,
    _: dict = Depends(require_api_key),
):
    """Poll run status from Postgres."""
    _require_scale_mode(request)
    await _refuse_builder_run(request, run_id)  # F96
    sf = _get_pg_session_factory(request)

    from sqlalchemy import select
    from core.scale.models_db import OrchestrationRunDB

    async with sf() as session:
        result = await session.execute(
            select(OrchestrationRunDB).where(OrchestrationRunDB.run_id == run_id)
        )
        row = result.scalar_one_or_none()

    if not row:
        raise HTTPException(404, detail=f"Run '{run_id}' not found.")

    body = {
        "run_id": row.run_id,
        "orchestration_id": row.orchestration_id,
        "status": row.status,
        "current_step_id": row.current_step_id,
        "waiting_for_human": row.waiting_for_human,
        "worker_id": row.worker_id,
        "total_cost_usd": float(row.total_cost_usd or 0),
        "total_tokens_used": row.total_tokens_used or 0,
        "started_at": str(row.started_at) if row.started_at else None,
        "ended_at": str(row.ended_at) if row.ended_at else None,
    }
    # A run a worker is still working: what its calls have spent so far; its own totals come at its end (F1775).
    from core.orchestration.run_spend import so_far
    return (await so_far([body]))[0]


@router.get("/orchestrations/runs/{run_id}/stream")
async def v2_stream_run(
    run_id: str,
    request: Request,
    last_event_id: str | None = Header(None, alias="Last-Event-ID"),
    _: dict = Depends(require_api_key),
):
    """
    SSE stream for a run. Subscribes to Redis Stream and forwards events.
    Supports reconnect via Last-Event-ID header — missed events are replayed.
    """
    redis = _require_scale_mode(request)
    await _refuse_builder_run(request, run_id)  # F96

    from core.scale.event_bridge import stream_run_events

    return StreamingResponse(
        stream_run_events(redis, run_id, last_event_id or "0"),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get("/orchestrations/runs/{run_id}/events")
async def v2_get_run_events(
    run_id: str,
    request: Request,
    start: str = "-",
    end: str = "+",
    _: dict = Depends(require_api_key),
):
    """
    Return all events stored in the Redis Stream for a run.
    Use `start` / `end` query params (Redis Stream IDs) to paginate.
    Pass `start="-"` and `end="+"` (defaults) to retrieve the full history.
    """
    redis = _require_scale_mode(request)
    await _refuse_builder_run(request, run_id)  # F96

    from core.scale.event_bridge import get_run_events

    events = await get_run_events(redis, run_id, start=start, end=end)
    return {"run_id": run_id, "count": len(events), "events": events}


@router.post("/orchestrations/runs/{run_id}/cancel")
async def v2_cancel_run(
    run_id: str,
    request: Request,
    _: dict = Depends(require_api_key),
):
    """Publish a distributed cancellation signal for the run."""
    redis = _require_scale_mode(request)
    await _refuse_builder_run(request, run_id)  # F96

    from core.scale.pubsub import publish_cancellation
    await publish_cancellation(redis, run_id)

    return {"status": "cancellation_requested", "run_id": run_id}


@router.post("/orchestrations/runs/{run_id}/resume", status_code=202)
async def v2_resume_run(
    run_id: str,
    body: V2ResumeRequest,
    request: Request,
    _: dict = Depends(require_api_key),
):
    """Enqueue a resume job for a paused run (after human input)."""
    _require_scale_mode(request)
    await _refuse_builder_run(request, run_id)  # F96
    from core.orchestration.answers import EmptyAnswer, refuse_empty
    try:
        refuse_empty(body.response)
    except EmptyAnswer as exc:
        raise HTTPException(422, detail=str(exc))
    arq_redis = _get_arq_redis(request)
    sf = _get_pg_session_factory(request)

    # Resolve the shard queue this run was originally enqueued to so the
    # resume job lands on the same worker that checkpointed the paused state.
    from sqlalchemy import select
    from core.store.models import OrchestrationRunDB

    async with sf() as session:
        result = await session.execute(
            select(
                OrchestrationRunDB.status,
                OrchestrationRunDB.waiting_for_human,
                OrchestrationRunDB.step_history,
                OrchestrationRunDB.human_fields,
                OrchestrationRunDB.step_progress,
                OrchestrationRunDB.current_step_id,
            )
            .where(OrchestrationRunDB.run_id == run_id)
        )
        run_row = result.first()
    if not run_row:
        raise HTTPException(404, detail=f"Run '{run_id}' not found.")
    if run_row.status in ("completed", "failed", "cancelled"):
        raise HTTPException(409, detail=f"Run '{run_id}' is already {run_row.status} and cannot be resumed.")
    if body.question_id and run_row.status in ("running", "pending", "queued"):
        # A team's question answered while its step works (TEAM1e): to its team, through the run's job.
        from core import team as _team
        from core.orchestration.answers import _verdict
        from core.scale.pubsub import publish_member_answer
        await publish_member_answer(request.app.state.redis, _team.run_mailbox(run_id),
                                    _verdict(body.response, body.question_id))
        return {"run_id": run_id, "status": "answered", "delivered": "sent"}
    # A run that is not paused on a question has nothing to answer. This used to
    # enqueue anyway, and a job for a running run carried no question to check
    # (F136) — as v1 already refused (D113).
    if not (run_row.status == "paused" and run_row.waiting_for_human):
        raise HTTPException(409, detail=f"Run '{run_id}' is {run_row.status} and is not waiting for an answer.")

    # The run's tenant no longer selects a queue: any worker can resume any
    # run, because the run's state is in the store rather than on the disk of
    # whichever process happened to start it.
    queue_name = QUEUE_NAME
    # An email, date, phone or dropdown answer that is not one (F455), refused
    # before anything is queued, as `answer_paused_run` refuses it for v1.
    # A Human form's text is read field by field, or refused saying how (F1561), as every other door reads it (F1564).
    from core.orchestration.answers import asks_a_form
    from core.orchestration.human_fields import BadAnswer, check_answer
    try:
        resp = check_answer(run_row.human_fields, body.response, form=asks_a_form(
            run_row.human_fields, getattr(run_row, "step_progress", None), run_row.step_history,
            run_row.current_step_id))
    except BadAnswer as exc:
        raise HTTPException(422, detail=str(exc))
    # The answer travels as the resume job's argument.
    if isinstance(resp, str):
        resp = {"response": resp}
    if body.question_id:
        from core.orchestration.answers import QuestionNotAsked, check_question
        try:
            check_question(run_row, body.question_id)
        except QuestionNotAsked as exc:
            raise HTTPException(409, detail=str(exc))
        resp = {**resp, "question_id": body.question_id}

    from core.orchestration.pauses import pause_ordinal

    job = await arq_redis.enqueue_job(
        "resume_orchestration_job",
        run_id=run_id,
        human_response=resp,
        webhook_url=body.webhook_url,
        webhook_secret=body.webhook_secret,
        # The question this answer is for (F111).
        pause_ordinal=pause_ordinal(run_row.step_history),
        _queue_name=queue_name,
        _job_id=f"resume_{run_id}_{int(time.time() * 1000)}",
    )
    if job is None:
        # ARQ drops a second job with the same id: another answer to this run
        # was queued this millisecond, and this one was not.
        raise HTTPException(409, detail=f"An answer to run '{run_id}' was queued at the same moment.")

    return {
        "run_id": run_id,
        "status": "resuming",
        "stream_url": f"/api/v2/orchestrations/runs/{run_id}/stream",
    }


# ---------------------------------------------------------------------------
# Agent / Chat endpoints
# ---------------------------------------------------------------------------

@router.get("/agents")
async def v2_list_agents(
    request: Request,
    _: dict = Depends(require_api_key),
):
    """List all agent definitions from Postgres."""
    _require_scale_mode(request)
    sf = _get_pg_session_factory(request)

    from sqlalchemy import select
    from core.scale.models_db import AgentDB

    async with sf() as session:
        result = await session.execute(
            select(AgentDB.id, AgentDB.name, AgentDB.updated_at)
        )
        rows = result.all()

    return [{"id": r.id, "name": r.name, "updated_at": str(r.updated_at) if r.updated_at else None} for r in rows]


@router.get("/agents/{agent_id}")
async def v2_get_agent(
    agent_id: str,
    request: Request,
    _: dict = Depends(require_api_key),
):
    """Get a single agent definition from Postgres."""
    _require_scale_mode(request)
    sf = _get_pg_session_factory(request)

    from sqlalchemy import select
    from core.scale.models_db import AgentDB

    async with sf() as session:
        result = await session.execute(
            select(AgentDB).where(AgentDB.id == agent_id)
        )
        row = result.scalar_one_or_none()

    if not row:
        raise HTTPException(404, detail=f"Agent '{agent_id}' not found.")
    return row.definition


@router.post("/chat", status_code=202)
async def v2_chat(
    body: V2ChatRequest,
    request: Request,
    _: dict = Depends(require_api_key),
):
    """
    Enqueue an agent chat turn. Returns immediately with session_id.
    Worker runs the ReAct loop and publishes events to a Redis Stream.
    """
    redis = _require_scale_mode(request)
    arq_redis = _get_arq_redis(request)

    # Resolved here, the way v1 resolves it, so an unknown agent is a 404 rather
    # than a queued job that fails — and a name reaches the worker as the id it
    # looks agents up by (F69).
    from core.routes.api_v1 import _agent_or_error, refuse_unread_images
    agent = await _agent_or_error(body.agent)
    await refuse_unread_images(agent, body.images)

    session_id = body.session_id or _new_session_id()

    await arq_redis.enqueue_job(
        "run_agent_chat_job",
        session_id=session_id,
        agent_id=agent["id"],
        message=body.message,
        images=body.images,
        webhook_url=body.webhook_url,
        webhook_secret=body.webhook_secret,
        expand_mentions=True,  # an API key is a member's: `@[path]` reads the vault
        _queue_name=QUEUE_NAME,
        _job_id=f"chat_{session_id}_{int(time.time())}",
    )

    return {
        "session_id": session_id,
        "status": "queued",
        "stream_url": f"/api/v2/chat/{session_id}/stream",
        "status_url": f"/api/v2/chat/{session_id}/status",
    }


def _for_an_api_caller(event: dict) -> dict:
    """A failed turn's own words stay with a member in the app (D118, F231, F295).

    The fleet's chat job publishes a failure's text onto the chat stream, beside
    what kind it was: F275's `code` for a model failure, `run_id` for a failed
    workflow. An API caller is told that, in v1's sentence, and not the words —
    a provider's refusal ("…prepayment credits are depleted…"), a key's, or a
    failed run's last line.
    """
    if event.get("type") != "error":
        return event
    from core.routes.api_v1 import _failed_workflow, _model_failure

    if event.get("code"):
        return {**event, "message": _model_failure(event["code"], reason=str(event.get("message") or ""))}
    if event.get("run_id"):
        return {**event, "message": _failed_workflow(event["run_id"])}
    return event


async def _frames_for_an_api_caller(frames):
    """`stream_chat_events`' SSE frames, each failure told as `_for_an_api_caller` tells it."""
    async for frame in frames:
        lines = frame.split("\n")
        for i, line in enumerate(lines):
            if line.startswith("data: "):
                try:
                    event = json.loads(line[6:])
                except ValueError:
                    break
                if isinstance(event, dict) and event.get("type") == "error":
                    lines[i] = "data: " + json.dumps(_for_an_api_caller(event))
                break
        yield "\n".join(lines)


@router.get("/chat/{session_id}/stream")
async def v2_chat_stream(
    session_id: str,
    request: Request,
    last_event_id: str | None = Header(None, alias="Last-Event-ID"),
    _: dict = Depends(require_api_key),
):
    """SSE stream for a chat session. Supports reconnect via Last-Event-ID."""
    redis = _require_scale_mode(request)

    from core.scale.event_bridge import stream_chat_events

    return StreamingResponse(
        _frames_for_an_api_caller(stream_chat_events(redis, session_id, last_event_id or "0")),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get("/chat/{session_id}/status")
async def v2_chat_status(
    session_id: str,
    request: Request,
    _: dict = Depends(require_api_key),
):
    """Poll chat session status and message history from Postgres."""
    _require_scale_mode(request)
    sf = _get_pg_session_factory(request)

    from sqlalchemy import select
    from core.store.models import ChatSessionDB
    from core.tenancy import get_tenant

    # A session id can name more than one conversation — the same id under a
    # different agent is a different one — so this returns the most recently
    # active. API clients mint a session id per conversation, so in practice
    # there is one row; the ordering is what makes the ambiguous case defined
    # rather than arbitrary.
    async with sf() as session:
        result = await session.execute(
            select(ChatSessionDB)
            .where(
                ChatSessionDB.tenant_id == get_tenant(),
                ChatSessionDB.session_id == session_id,
            )
            .order_by(ChatSessionDB.last_message_at.desc().nullslast())
            .limit(1)
        )
        row = result.scalar_one_or_none()

    if not row:
        return {"session_id": session_id, "status": "not_found", "messages": []}

    return {
        "session_id": row.session_id,
        "agent_id": row.agent_id,
        "status": row.status,
        "messages": row.messages or [],
        "last_message_at": str(row.last_message_at) if row.last_message_at else None,
        "worker_id": row.worker_id,
    }


@router.get("/chat/{session_id}/events")
async def v2_get_chat_events(
    session_id: str,
    request: Request,
    start: str = "-",
    end: str = "+",
    _: dict = Depends(require_api_key),
):
    """
    Return all events stored in the Redis Stream for a chat session.
    Use `start` / `end` query params (Redis Stream IDs) to paginate.
    """
    redis = _require_scale_mode(request)

    from core.scale.event_bridge import get_chat_events

    events = [{**e, "event": _for_an_api_caller(e.get("event") or {})}
              for e in await get_chat_events(redis, session_id, start=start, end=end)]
    return {"session_id": session_id, "count": len(events), "events": events}


@router.post("/chat/{session_id}/cancel")
async def v2_cancel_chat(
    session_id: str,
    request: Request,
    _: dict = Depends(require_api_key),
):
    """Publish a cancellation signal for a chat session."""
    redis = _require_scale_mode(request)

    # Through the helper, so the key this writes and the key the worker reads
    # are the same string by construction. They were the same string by
    # coincidence before, and nothing read it — this endpoint returned 200 and
    # did nothing at all.
    from core.scale.pubsub import publish_chat_cancellation
    await publish_chat_cancellation(redis, session_id)
    return {"status": "cancellation_requested", "session_id": session_id}


# ---------------------------------------------------------------------------
# Workers + Queue stats
# ---------------------------------------------------------------------------

@router.get("/workers")
async def v2_list_workers(
    request: Request,
    _: dict = Depends(require_api_key),
):
    """List all registered workers from Postgres."""
    _require_scale_mode(request)
    sf = _get_pg_session_factory(request)

    from sqlalchemy import select
    from core.scale.models_db import WorkerDB

    async with sf() as session:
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


@router.get("/queue/stats")
async def v2_queue_stats(
    request: Request,
    _: dict = Depends(require_api_key),
):
    """Return ARQ queue depth and active job counts from Redis."""
    redis = _require_scale_mode(request)

    try:
        queued = await redis.zcard(QUEUE_NAME) or 0
    except Exception:
        queued = 0

    # Count active runs in Postgres
    try:
        sf = _get_pg_session_factory(request)
        from sqlalchemy import select, func
        from core.scale.models_db import OrchestrationRunDB
        async with sf() as session:
            r = await session.execute(
                select(func.count()).select_from(OrchestrationRunDB).where(
                    OrchestrationRunDB.status == "running"
                )
            )
            active = r.scalar() or 0
    except Exception:
        active = 0

    return {
        "queue_name": QUEUE_NAME,
        "queued": queued,
        "active": active,
    }


import os


# ---------------------------------------------------------------------------
# Prometheus /metrics endpoint (enterprise observability)
# ---------------------------------------------------------------------------

#: What the metrics say to a caller without the right token (F1534).
_METRICS_NEED = ("The metrics need a token: send METRICS_TOKEN as `Authorization: Bearer <token>`. "
                 "Set METRICS_TOKEN in the backend's environment to scrape them.")


def metrics_refusal(headers) -> tuple[int, str] | None:
    """None when `headers` carry `Authorization: Bearer <METRICS_TOKEN>` or the frontend's internal token
    (X-Synapse-Internal); else (401 when none was sent, 403 when a wrong one was, the words)."""
    import hmac

    bearer = headers.get("Authorization", "")
    internal = headers.get("X-Synapse-Internal", "")
    metrics_token = os.getenv("METRICS_TOKEN", "")
    internal_token = os.getenv("SYNAPSE_INTERNAL_TOKEN", "")
    if metrics_token and hmac.compare_digest(bearer.encode(), f"Bearer {metrics_token}".encode()):
        return None
    if internal_token and hmac.compare_digest(internal.encode(), internal_token.encode()):
        return None
    return (403 if bearer or internal else 401), _METRICS_NEED


@router.get("/metrics", include_in_schema=False)
async def prometheus_metrics(request: Request):
    """Prometheus scrape endpoint: it answers `Authorization: Bearer <METRICS_TOKEN>` or the frontend's internal token
    only (F1534). /api/v<N> is skipped by the internal-token middleware (the versioned API checks its own keys), and
    this route used to check METRICS_TOKEN only when one was set, so on an install without one, which is every
    install, anyone who could reach the port read the process's metrics. 401 with no token, 403 with a wrong one."""
    from fastapi.responses import Response as FastAPIResponse

    refused = metrics_refusal(request.headers)
    if refused:
        raise HTTPException(refused[0], detail=refused[1])

    from core.scale.metrics import get_metrics_response
    content, content_type = get_metrics_response()
    if content is None:
        raise HTTPException(503, detail="prometheus_client not installed")
    return FastAPIResponse(content=content, media_type=content_type)
