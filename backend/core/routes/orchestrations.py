"""
Orchestration management endpoints: CRUD, run, human-input, cancel.
"""
import asyncio
import os
import json
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from typing import Annotated

from pydantic import BaseModel, Field
from fastapi.responses import JSONResponse, StreamingResponse

from core.models_orchestration import Orchestration, OrchestrationIn
from core.react_engine import drain_queue_with_heartbeat
from core.run_ids import new_run_id
# Registry of active run tasks (for mid-step cancellation), owned by the runner
# so non-route callers can register runs too.
from core.orchestration.runner import SENTINEL, _active_tasks, spawn_engine_run

router = APIRouter()

async def load_orchestrations() -> list[dict]:
    from core.store.resources import load_orchestrations as _load
    return await _load()


async def save_orchestrations(data: list[dict]):
    """Replace this tenant's orchestrations with `data`.

    Bulk replace, for import and seeding. CRUD routes use save_orchestration /
    delete_orchestration instead: read-list, mutate, write-list loses a
    concurrent edit, and passing an empty list here deletes everything.
    """
    from core.store.resources import replace_orchestrations
    await replace_orchestrations(data)


# ── CRUD ──────────────────────────────────────────────────────────

@router.get("/api/orchestrations")
async def list_orchestrations():
    """This workspace's orchestrations.

    The AI builder is itself a seeded orchestration living in the same table.
    It is filtered out here rather than by each caller: four screens used to
    each carry their own `id != "orch_native_builder"` check, and the ones that
    forgot (the schedule target picker, for one) offered it as something to run.
    """
    return [o for o in await load_orchestrations() if not o.get("system")]


@router.get("/api/orchestrations/runs")
async def list_runs(limit: int = 20, workflow: str | None = None, before: str | None = None):
    """List recent orchestration runs (newest first).

    A run whose workflow has since been deleted is listed too: its page opens it from the definition it kept (F443),
    named "Deleted workflow", and a history left out after an upgrade looked lost (F1337). Synapse AI's own runs and
    nested runs are the store's to leave out, by their ids.

    Every run is reachable (F1639): `before`, the last row's `created_at` and `run_id` joined by a comma as the list
    gives them, answers the runs strictly older; `workflow`, one workflow's runs, paged the same way.
    """
    from core.orchestration.state import SharedState
    runs = await SharedState.list_runs(limit=max(1, min(limit, 200)),
                                       orchestration_ids={workflow} if workflow else None,
                                       before=_run_cursor(before) if before else None)
    return await _with_names(await _with_scores(runs))


def _run_cursor(before: str) -> tuple[datetime, str]:
    """The run a page of the list ends at, from `<created_at>,<run_id>`: refused with what it takes otherwise."""
    made, _, run_id = before.partition(",")
    try:
        at = datetime.fromisoformat(made.strip().replace("Z", "+00:00"))
    except ValueError:
        at = None
    if at is None or not run_id.strip():
        raise HTTPException(status_code=422, detail="before is a run's created_at and run_id, joined by a comma, as "
                                                    "the list gives them.")
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(timezone.utc), run_id.strip()


class _RunTabs(BaseModel):
    #: The most tabs a person keeps open (TABS1).
    run_ids: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(max_length=10)


@router.post("/api/orchestrations/runs/status")
async def runs_status(body: _RunTabs):
    """How each open tab's run stands, in one request (TABS1 v2).

    Only the editor in front streams its run; a tab behind asks here for its
    spinner or its "needs you". By the runs' own ids, so a live run is never
    missed past the newest twenty `list_runs` returns. A run with no record yet
    (or any more) is left out.
    """
    rows = []
    for run_id in dict.fromkeys(body.run_ids):
        summary = await _run_summary(run_id)
        if summary is not None:
            rows.append(summary)
    return {"runs": rows}


async def _with_names(runs: list[dict]) -> list[dict]:
    """Each run with its workflow's name, `None` once the workflow is deleted (F1784).

    A screen that took the name from its own read of the workflows called every run's workflow deleted until that
    read answered, or when it failed.
    """
    from core.store.resources import orchestration_names

    names = await orchestration_names() if runs else {}
    for run in runs:
        run["orchestration_name"] = names.get(run.get("orchestration_id"))
    return runs


async def _with_scores(runs: list[dict]) -> list[dict]:
    """Graft each run's latest judge score onto its summary.

    Done here rather than in `state_store.list_runs` because a score is not run
    state: it is an opinion about a finished run, kept in its own table, and
    written long after the checkpoint the summary comes from. One query for the
    whole page, not one per row.

    Best-effort. A runs list that failed to load because the eval tables were
    unreachable would be a regression dashboard breaking the screen it is meant
    to inform.
    """
    if not runs:
        return runs
    try:
        from core.store import evals as evals_store
        scores = await evals_store.scores_for_runs([r["run_id"] for r in runs if r.get("run_id")])
    except Exception:
        return runs
    for run in runs:
        verdict = scores.get(run.get("run_id"))
        run["score"] = verdict["score"] if verdict else None
        run["score_regression"] = bool(verdict["regression"]) if verdict else False
    return runs


async def _run_summary(run_id: str) -> dict | None:
    """Small status snapshot from the checkpoint (None if no checkpoint yet)."""
    from core.orchestration.state import SharedState
    try:
        run = (await SharedState.restore(run_id)).run
        return {
            "run_id": run.run_id,
            "orchestration_id": run.orchestration_id,
            "status": run.status,
            "current_step_id": run.current_step_id,
            "waiting_for_human": run.waiting_for_human,
            "started_at": run.started_at,
            "ended_at": run.ended_at,
        }
    except FileNotFoundError:
        return None


async def _run_is_terminal(run_id: str) -> bool:
    summary = await _run_summary(run_id)
    return summary is not None and summary["status"] in ("completed", "failed", "cancelled")


# Seconds between keepalive comments while tailing an idle run (patchable in tests).
_TAIL_KEEPALIVE_SECONDS = 15


@router.get("/api/orchestrations/runs/{run_id}/events")
async def get_run_events(run_id: str, request: Request, after: int = 0, limit: int = 5000):
    """Replay a run's journaled events (id > `after`), oldest first.

    Standalone runs read the JSONL journal; V2/worker runs (no journal file)
    fall back to the Redis Stream the scale workers publish to.
    """
    from core.orchestration.journal import FileRunJournal, open_journal

    # A run still being pumped may have lines queued for the writer thread;
    # wait for them so the replay is complete up to the moment of the request.
    live = open_journal(run_id)
    if live is not None:
        await live.drain()

    if FileRunJournal.exists(run_id) or run_id in _active_tasks:
        # Throwaway reader — only the pump registers journals (get_journal),
        # so finished runs don't accumulate in the registry.
        events = FileRunJournal(run_id).read(after_id=after, limit=limit)
        return {
            "events": events,
            "last_id": events[-1]["id"] if events else after,
            "run": await _run_summary(run_id),
        }

    redis = getattr(request.app.state, "redis", None)
    if redis is not None:
        from core.scale.event_bridge import get_run_events as redis_run_events
        events = await redis_run_events(redis, run_id)
        if events:
            return {
                "events": events,
                "last_id": events[-1]["id"],
                "run": await _run_summary(run_id),
            }

    if await _run_summary(run_id) is not None:
        # Pre-journal run: checkpoint exists but no events were recorded.
        return {"events": [], "last_id": after, "run": await _run_summary(run_id)}
    raise HTTPException(status_code=404, detail="Run not found")


async def _stream_journal_sse(run_id: str, after_id: int):
    """SSE generator: journal replay from `after_id`, then live tail.

    Subscribes to the broker BEFORE reading the file so no event can fall
    between replay and tail; duplicates delivered during the replay window are
    dropped by the monotonic-id check. A `run_stream_end` from the pump closes
    the stream when terminal and keeps it open when paused (the resume pump
    appends to the same journal/broker, so the tail just continues).
    """
    from core.orchestration.journal import FileRunJournal, broker, open_journal

    journal = FileRunJournal(run_id)  # throwaway reader; pump owns the registry
    queue = broker.subscribe(run_id)
    try:
        live = open_journal(run_id)
        if live is not None:
            await live.drain()  # subscribed already, so nothing falls between replay and tail
        last = after_id
        saw_terminal_end = False
        for entry in journal.read(after_id=last):
            last = entry["id"]
            event = entry["event"]
            if event.get("type") == "run_stream_end":
                # Internal pump marker — handled, never forwarded. A non-paused
                # one means the run's last pump finished for good, which also
                # covers runs that died before writing any checkpoint.
                saw_terminal_end = not event.get("paused")
                continue
            saw_terminal_end = False
            yield f"id: {entry['id']}\ndata: {json.dumps(event, default=str)}\n\n"

        # Replay finished. If nothing is running and the run ended (journal
        # terminator or terminal checkpoint), there is nothing to tail.
        if run_id not in _active_tasks and (saw_terminal_end or await _run_is_terminal(run_id)):
            yield f"data: {json.dumps({'type': 'stream_complete'})}\n\n"
            return

        while True:
            try:
                entry = await asyncio.wait_for(queue.get(), timeout=_TAIL_KEEPALIVE_SECONDS)
            except asyncio.TimeoutError:
                # Pump died without a run_stream_end (crash) — close once the
                # checkpoint says the run is over instead of idling forever.
                if run_id not in _active_tasks and await _run_is_terminal(run_id):
                    yield f"data: {json.dumps({'type': 'stream_complete'})}\n\n"
                    return
                yield ": keepalive\n\n"
                continue
            if entry["id"] != 0 and entry["id"] <= last:
                continue  # duplicate from the replay window
            event = entry["event"]
            if event.get("type") == "run_stream_end":
                if not event.get("paused"):
                    yield f"data: {json.dumps({'type': 'stream_complete'})}\n\n"
                    return
                continue  # paused: stay subscribed for the resume pump
            if entry["id"] != 0:
                last = entry["id"]
                yield f"id: {entry['id']}\ndata: {json.dumps(event, default=str)}\n\n"
            else:
                # Cap-skipped event (not journaled): deliver live but without an
                # id line, so it can't regress the client's Last-Event-ID.
                yield f"data: {json.dumps(event, default=str)}\n\n"
    finally:
        broker.unsubscribe(run_id, queue)


@router.get("/api/orchestrations/runs/{run_id}/events/stream")
async def stream_run_events_sse(run_id: str, request: Request, after: int = 0):
    """SSE: replay journaled events after `after` (or Last-Event-ID), then tail live.

    This is the reattach stream — safe to open, close, and reopen at any point
    in a run's life; pass the last seen event id to resume where you left off.
    """
    last_event_id = request.headers.get("last-event-id")
    if last_event_id:
        try:
            after = int(last_event_id)
        except ValueError:
            pass

    from core.orchestration.journal import FileRunJournal

    if not FileRunJournal.exists(run_id) and run_id not in _active_tasks:
        redis = getattr(request.app.state, "redis", None)
        if redis is not None:
            # V2/worker run: bridge the Redis Stream (its ids are Redis msg ids).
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
        if await _run_summary(run_id) is None:
            raise HTTPException(status_code=404, detail="Run not found")

    return StreamingResponse(
        _stream_journal_sse(run_id, after),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get("/api/orchestrations/{orch_id}")
async def get_orchestration(orch_id: str):
    from core.store.resources import get_orchestration as _get
    orch = await _get(orch_id)
    if not orch:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return orch


@router.get("/api/orchestrations/{orch_id}/estimate")
async def estimate_orchestration_cost(orch_id: str, sample_size: int = 5):
    """Estimate next-run cost based on the last N runs' usage logs.

    Returns the average cost and average cache hit-rate across recent runs.
    When no history exists, returns zeros — the UI should show this as
    "no prior runs" rather than $0.00.
    """
    from core.usage_tracker import get_usage_logs
    # Pull recent orchestration logs and filter to this orch_id's runs.
    raw = await get_usage_logs(limit=500, source="orchestration")
    by_run: dict[str, dict] = {}
    for r in raw:
        # A nested run's calls are part of the run that started it (F251): it
        # counted as another run of this orchestration, halving the average.
        rid = (r.get("run_id") or "").split("__", 1)[0]
        if not rid.startswith(f"run_{orch_id}_"):
            continue
        b = by_run.setdefault(rid, {
            "cost": 0.0, "requests": 0, "hits": 0,
            "cache_read": 0, "cache_write": 0,
        })
        b["cost"] += float(r.get("estimated_cost") or 0.0)
        b["requests"] += 1
        if r.get("response_cache_hit"):
            b["hits"] += 1
        b["cache_read"] += int(r.get("cache_read_tokens") or 0)
        b["cache_write"] += int(r.get("cache_write_tokens") or 0)

    runs_sorted = sorted(by_run.items(), key=lambda kv: kv[0], reverse=True)[:sample_size]
    if not runs_sorted:
        return {
            "sample_size": 0,
            "average_cost_usd": 0.0,
            "average_cache_hit_rate": 0.0,
            "average_cache_read_tokens": 0,
        }
    avg_cost = sum(b[1]["cost"] for b in runs_sorted) / len(runs_sorted)
    avg_hit = sum((b[1]["hits"] / b[1]["requests"]) for b in runs_sorted) / len(runs_sorted)
    avg_cache_read = sum(b[1]["cache_read"] for b in runs_sorted) / len(runs_sorted)
    return {
        "sample_size": len(runs_sorted),
        "average_cost_usd": round(avg_cost, 6),
        "average_cache_hit_rate": round(avg_hit, 4),
        "average_cache_read_tokens": int(avg_cache_read),
    }


#: Local models cost nothing to run here; the rate card has no rows for them.
_LOCAL_PROVIDERS = frozenset({"ollama", "local_compatible"})


def _parse_utc(value):
    from core.orchestration.step_usage import parse_utc

    return parse_utc(value)


def _since(started, edited) -> bool:
    """A run counts once it started after the last edit; with no edit time, every run does."""
    return started is not None and (edited is None or started >= edited)


def _unpriced(card: dict):
    """Whether a model's calls have no price: unknown is not free (F63), and a local one is free."""
    from core.providers.registry import provider_for
    from core.usage_tracker import _resolve_pricing_entry

    def unpriced(model: str) -> bool:
        if provider_for(model).id in _LOCAL_PROVIDERS:
            return False
        return model.startswith("synapse.") or _resolve_pricing_entry(model, card) is None

    return unpriced

#: How many finished runs an estimate is read from once a workflow has some.
_ESTIMATE_RUNS = 10


@router.post("/api/orchestrations/estimate")
async def estimate_run(request: Request):
    """What a run will cost in models, before it starts (CE1, D261).

    Body: `{definition, orchestration_id?}`. The definition is the one on the
    screen, saved or not, so the editor's figure follows each edit. OSS has no
    credits: this is the model half only, priced from the rate card for the
    workspace's own keys (`core.orchestration.estimate`). A local model costs
    nothing; a model the rate card does not price is named, never shown as $0.

    With `orchestration_id`, finished runs since the workflow's last edit are
    read too: the lowest and highest of the last ten replace the prior, unless a
    step runs on a model the rate card cannot price (their cost would read 0).
    """
    from core.config import load_settings
    from core.orchestration import estimate as est
    from core.orchestration.state import SharedState
    from core.providers.registry import provider_for
    from core.store.resources import get_orchestration as _get, load_agents
    from core.usage_tracker import _ensure_pricing, _resolve_pricing_entry

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=422, detail="Send {definition, orchestration_id?} as JSON.")
    definition = body.get("definition") if isinstance(body, dict) else None
    if not isinstance(definition, dict):
        raise HTTPException(status_code=422, detail="`definition` must be a workflow definition.")

    card = await _ensure_pricing()

    def price_model(model: str) -> est.ModelRate | None:
        if provider_for(model).id in _LOCAL_PROVIDERS:
            return est.ModelRate(est.LOCAL, 0.0, 0.0)
        entry = None if model.startswith("synapse.") else _resolve_pricing_entry(model, card)
        if not entry:
            return None
        return est.ModelRate(est.OWN_KEYS, float(entry.get("input_per_1m") or 0.0),
                             float(entry.get("output_per_1m") or 0.0))

    agents = {a["id"]: a for a in await load_agents() if a.get("id")}
    workspace_model = str(load_settings().get("model") or "")
    priced = est.models(definition, agents=agents, workspace_model=workspace_model, price_model=price_model)
    shape = est.span(definition, lambda step: (0.0, 0.0), agents=agents)

    runs: dict | None = None
    orch_id = body.get("orchestration_id")
    if orch_id and not priced.unpriced:
        saved = await _get(str(orch_id))
        edited = _parse_utc((saved or {}).get("updated_at"))
        recent = await SharedState.list_runs(limit=50, orchestration_ids={str(orch_id)})
        finished = [r for r in recent if r.get("status") == "completed"
                    and _since(_parse_utc(r.get("started_at")), edited)][:_ESTIMATE_RUNS]
        spread = est.runs_span(r.get("total_cost_usd") for r in finished)
        if spread is not None:
            runs = {"count": len(finished), **spread.as_dict()}

    return {
        "models": priced.as_dict(),
        "open": sorted(shape.open),
        "runs": runs,
        "basis": "runs" if runs else "steps",
    }



@router.post("/api/orchestrations")
async def create_or_update_orchestration(orch: OrchestrationIn, request: Request):
    # A single upsert rather than read-list / mutate / write-list, which loses
    # whichever of two concurrent edits finishes first.
    from core.store.resources import get_orchestration as _get
    from core.store.resources import save_orchestration

    # F871: the editor says what it read. A save from a copy someone has since changed is refused with when, and
    # one of a workflow since deleted is refused rather than brought back; a save that says nothing is as before.
    from core.routes.save_check import SAVE_LOCK, if_match, refuse_if_stale

    seen = if_match(request)
    async with SAVE_LOCK:
        existing = await _get(orch.id)
        # A workflow's stamp is its document's: this route and the builder write it (core/routes/save_check.py).
        current = str((existing or {}).get("updated_at") or "") or None
        refuse_if_stale(seen, current, exists=existing is not None, noun="workflow")
        # To the microsecond: two saves in one second are two versions.
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        data = orch.model_dump()
        await _refuse_to_save(data)
        # A step's own model the workspace cannot call is said beside the save (F1762), refused only with that switch
        # on and never one the step already had.
        from core import model_choices
        if (refused := await model_choices.step_refusal(data.get("steps") or [], (existing or {}).get("steps"))):
            raise HTTPException(status_code=422, detail=refused)
        from core.browser.picks import PickRefused
        try:
            await _refuse_step_picks(data, existing)
        except PickRefused as refused:
            return JSONResponse(status_code=422, content=refused.body())
        data["updated_at"] = now
        data["created_at"] = (existing or {}).get("created_at", now)
        await save_orchestration(data)
    return {**data, "model_notes": await _step_model_notes(data)}


async def _step_model_notes(orch: dict) -> list[dict]:
    from core import model_choices

    try:
        return await model_choices.step_notes(orch.get("steps") or [])
    except Exception:  # noqa: BLE001 — a check that cannot run says nothing; the save stands
        from core.log import get_logger

        get_logger(__name__).warning("could not check a workflow's step models", exc_info=True)
        return []


async def _refuse_step_picks(orch: dict, existing: dict | None) -> None:
    """A step's kept sessions (F1140, F1167): one per site, and an id new to the step only if it is the person's own
    or shared with them; ids the step already had stay. A Browser step's recording, and recordings picked for a
    step's agent, exist (F1146). `core.browser.save_checks`, as the builder's step tools check them."""
    from core.browser import save_checks
    try:
        await save_checks.step_browser(orch, existing)
    except save_checks.RecordingGone as gone:
        raise HTTPException(status_code=422, detail=str(gone)) from None


async def _refuse_to_save(orch: dict, extra_agents: dict | None = None) -> None:
    """422 when the engine would refuse to run `orch` as written (F850, F853).

    The builder's tools refused these before saving; the editor's save and an
    import did not. `extra_agents` are agents saved alongside it (an import's).
    """
    from core.orchestration.save_rules import agent_ids, refusal
    from core.store.resources import get_agent

    agents = dict(extra_agents or {})
    for aid in agent_ids(orch) - agents.keys():
        found = await get_agent(aid)
        if found:
            agents[aid] = found
    said = refusal(orch, agents)
    if said:
        raise HTTPException(status_code=422, detail=said)


@router.delete("/api/orchestrations/{orch_id}")
async def delete_orchestration(orch_id: str):
    """Delete a workflow nothing runs (F408).

    Refused while its workflow agent or a schedule runs it — they would go on
    answering "not found" — naming each, and what uses each agent, so the person
    can point them elsewhere or delete them first. A workflow that does not
    exist is a 404; this used to answer `success` for any id.
    """
    from core.orchestration.dependents import refusal, what_runs
    from core.store.resources import delete_orchestration as _delete, get_orchestration

    orch = await get_orchestration(orch_id)
    if orch is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    runners = await what_runs(orch_id)
    if runners:
        raise HTTPException(status_code=409, detail=refusal(orch.get("name") or orch_id, runners))
    await _delete(orch_id)
    from core.browser import recordings as _recordings
    await _recordings.delete_owned(orch_id)  # the recordings made from its Browser steps (F1146)
    return {"status": "success"}


# ── Execution ─────────────────────────────────────────────────────

@router.post("/api/orchestrations/{orch_id}/run")
async def run_orchestration(orch_id: str, request: Request):
    """Start an orchestration run. Returns SSE stream.

    The engine runs in a background task so that it continues executing
    (and logging) even if the SSE client disconnects or is slow to read.
    """
    from core.scale.context import resolve_orchestration
    orch_data = await resolve_orchestration(orch_id)
    if not orch_data or orch_data.get("system"):
        # Synapse AI's own orchestration runs only from its own routes, for their person (F1315).
        raise HTTPException(status_code=404, detail="Workflow not found")

    body = await request.json()
    user_input = body.get("message", "")
    # Kept sessions picked for this run (F1140): its Browser steps start with them, one per site.
    picked = body.get("browser_sessions") or []
    if picked:
        from core.browser.picks import RUN_KEY, PickRefused, one_per_site, usable_new
        try:
            picked = await one_per_site(picked)
            await usable_new(picked)
        except PickRefused as refused:
            return JSONResponse(status_code=422, content=refused.body())
    from core.orchestration.read_shapes import Unreadable, load_to_start
    try:
        orch = load_to_start(orch_data)
    except Unreadable as e:  # said, never a server error (F1235)
        raise HTTPException(status_code=422, detail=str(e))
    run_id = new_run_id(orch_id)
    server_module = request.app.state.server_module

    from core.orchestration.engine import OrchestrationEngine
    engine = OrchestrationEngine(orch, server_module)

    # Engine runs in its own task, independently of the SSE consumer, and is
    # registered for cancellation.
    initial_state = {RUN_KEY: picked} if picked else None
    _task, queue = spawn_engine_run(engine.run(user_input, run_id, initial_state=initial_state), run_id)

    async def event_stream():
        # Heartbeats keep the stream warm during long LLM/compaction steps so a
        # busy-but-alive run is not mistaken for a dropped connection.
        async for chunk in drain_queue_with_heartbeat(queue, SENTINEL):
            yield chunk
        yield "data: {\"type\": \"done\"}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# The engine's own state keys, one list with every door's (F854).
from core.events_public import PRIVATE_STATE_PREFIXES as _PRIVATE_STATE_PREFIXES


def _public_run_view(run) -> dict:
    """The run as the API shows it: engine bookkeeping stripped.

    `step_progress` is up to 200 KB of agent transcript per step and
    `_exec_memory_*` grows with every rerun; nothing outside the engine reads
    either, and the frontend never renders shared_state at all.
    """
    from core.orchestration.run_error import clean_history, failure_reason

    doc = run.model_dump(exclude={"definition"})
    # Why a failed run stopped, read before its engine bookkeeping goes (F257); each step's error as it is read.
    doc["error"] = failure_reason(run.status, run.step_history, run.step_progress)
    doc["step_history"] = clean_history(doc.get("step_history"))
    doc.pop("step_progress", None)
    doc["shared_state"] = {
        k: v for k, v in (doc.get("shared_state") or {}).items()
        if not k.startswith(_PRIVATE_STATE_PREFIXES)
    }
    return doc


async def _step_usage(run) -> tuple[dict, list]:
    """What each step spent, from the run's calls (CE1; `core.orchestration.step_usage`).

    Best-effort, like the scores: a run page that failed to load because its
    usage rows could not be read would lose the run to save a breakdown of it.
    """
    from core.orchestration.run_spend import is_open
    from core.orchestration.step_usage import calls_from_rows, sweep
    from core.usage_tracker import _ensure_pricing, get_usage_logs

    try:
        rows = await get_usage_logs(run_id=run.run_id, limit=100_000)
        if not rows:
            return {}, []
        return sweep(run.step_history or [], calls_from_rows(rows), unpriced=_unpriced(await _ensure_pricing()),
                     run_id=run.run_id, live=is_open(run.status))
    except Exception:
        return {}, []


@router.get("/api/orchestrations/runs/{run_id}")
async def get_run_status(run_id: str, definition: bool = False):
    """Get the current state of a run from its checkpoint.

    `definition` adds the workflow as the run started it (F443), for the run
    page to draw the run on — asked for once, not on every poll: it is a whole
    definition, and the run never changes it. `null` on a run from before it.
    """
    from core.orchestration.state import SharedState
    try:
        restored = await SharedState.restore(run_id)
        body = _public_run_view(restored.run)
        if restored.run.waiting_for_human:
            # The question's object, as its live event carried it and masked the same (F1333): what a client re-reads
            # when the journal shrank that event past its size.
            from core.orchestration.pauses import asked_again, asked_parts

            asked = await asked_again(restored.run.definition, restored.run.shared_state, restored.run.step_history,
                                      restored.run.current_step_id)
            body["human_context_key"] = asked.get("context_key")
            if "context" in asked:
                body["human_context"] = asked["context"]
            # Which words of the question the run filled in (F1828): the app's card shows those as written.
            if parts := await asked_parts(restored.run):
                body["human_prompt_parts"] = parts
        if definition:
            body["definition"] = restored.run.definition
        body["step_usage"], body["entry_usage"] = await _step_usage(restored.run)
        # An open run's totals are what its calls have spent so far, a step still working included; its own are
        # written at its end (F1775).
        from core.orchestration.run_spend import so_far
        await so_far([body])
        await _with_names([body])
        return body
    except FileNotFoundError:
        # Checkpoints are only written at step boundaries, so a run still inside
        # its first long-running step has no checkpoint yet. If it's a live
        # in-process background task, report it as running so a reconnecting
        # client re-attaches instead of seeing "Run not found".
        task = _active_tasks.get(run_id)
        if task is not None and not task.done():
            from core.orchestration.run_spend import so_far
            body = {"run_id": run_id, "status": "running", "step_history": [], "waiting_for_human": False,
                    "total_tokens_used": 0, "total_cost_usd": 0.0}
            return (await so_far([body]))[0]
        raise HTTPException(status_code=404, detail="Run not found")


@router.get("/api/orchestrations/runs/{run_id}/children")
async def list_run_children(run_id: str):
    """The runs nested directly under a run — one per run of a nested step (F251).

    Nested runs are hidden from every run list (their ids carry `__`); this is
    where they are found: under the run that started them.
    """
    from core.orchestration.state_store import list_children
    return await list_children(run_id)


_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


@router.post("/api/orchestrations/runs/{run_id}/resume")
async def resume_failed_run(run_id: str, request: Request):
    """Resume a failed or cancelled orchestration from where it stopped. Returns SSE stream.

    A run a worker ran is replayed by a worker: `resume_failed_job` is queued
    and the stream is bridged from Redis. It used to be resumed in this process
    whatever ran it, beside the fleet and outside its limits and its cancel
    signal (F61).
    """
    from core.orchestration import replay

    try:
        # A nested run is its parent's (F251); a worker's run is replayed by a worker (F61); never two pumps for one
        # run. The one place it is decided (F1260): Synapse AI's resume card comes through the same function.
        resumed = await replay.resume(request.app.state, run_id, request.app.state.server_module)
    except replay.NotResumable as why:
        raise HTTPException(status_code=409, detail=str(why)) from None

    if resumed.on_a_worker:
        from core.scale import event_bridge
        return StreamingResponse(
            event_bridge.stream_run_events(request.app.state.redis, run_id, resumed.bridge_from),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )
    queue = resumed.queue

    async def event_stream():
        # Heartbeats keep the stream warm during long LLM/compaction steps so a
        # busy-but-alive run is not mistaken for a dropped connection.
        async for chunk in drain_queue_with_heartbeat(queue, SENTINEL):
            yield chunk
        yield "data: {\"type\": \"done\"}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post("/api/orchestrations/runs/{run_id}/human-input")
async def submit_human_input(run_id: str, request: Request):
    """Submit human input and resume the orchestration. Returns SSE stream.

    A run a worker ran is resumed by a worker (`resume_orchestration_job`) and
    its stream bridged from Redis; any other run is resumed in this process.
    The same path answers a reply in the step's messaging channel
    (`core/orchestration/answers.py`), and a run no longer waiting — answered
    there first — is refused.
    """
    body = await request.json()
    human_response = body.get("response", {})
    # Which of a team step's questions (TEAM1e): `questions[].question_id` on the pause.
    question_id = body.get("question_id") or None

    from core.orchestration.answers import (
        BadAnswer, EmptyAnswer, QuestionNotAsked, RunAlreadyActive, RunNotWaiting, answer_paused_run,
    )
    try:
        answered = await answer_paused_run(request.app.state, run_id, human_response, question_id=question_id,
                                           door="app")
    except EmptyAnswer as exc:
        # An answer that says nothing, refused at every door (F842).
        raise HTTPException(status_code=422, detail=str(exc))
    except BadAnswer as exc:
        # An email, date, phone or dropdown answer that is not one (F455).
        raise HTTPException(status_code=422, detail=str(exc))
    except QuestionNotAsked as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except RunAlreadyActive:
        raise HTTPException(status_code=409, detail="Run is already active")
    except RunNotWaiting as exc:
        if exc.status is None:
            raise HTTPException(status_code=404, detail="Run not found")
        raise HTTPException(
            status_code=409,
            detail=f"The run is {exc.status} and is not waiting for an answer.",
        )

    if answered.live:
        # A team's question answered while its step works: that member carries on in the run already streaming.
        return JSONResponse({"status": "answered", "run_id": run_id, "delivered": answered.live})
    if answered.on_fleet:
        from core.scale import event_bridge
        return StreamingResponse(
            event_bridge.stream_run_events(request.app.state.redis, run_id, "0"),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )

    async def event_stream():
        # Heartbeats keep the stream warm during long LLM/compaction steps so a
        # busy-but-alive run is not mistaken for a dropped connection.
        async for chunk in drain_queue_with_heartbeat(answered.queue, SENTINEL):
            yield chunk
        yield "data: {\"type\": \"done\"}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


class RunTeamMessage(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


async def _ask_runs_team(request: Request, run_id: str, ask: dict) -> bool:
    """A person's ask for the team working in this run's step (TEAM1e; chat's routes, TEAM1a/TEAM1b): a member's
    Stop or Message, or words to its lead. On the fleet it waits for the run's job to hand it over, in order (TEAM1d's
    asks, by the run's mailbox); here it reaches the team at once. False when no team works for it."""
    from core import team
    from core.orchestration.answers import worker_run_row

    mailbox = team.run_mailbox(run_id)
    try:
        row = await worker_run_row(request.app.state, run_id)
    except Exception:  # noqa: BLE001 — the fleet's store is unreachable: as an in-process run
        row = None
    if row is not None:
        if row.status not in ("running", "pending", "queued"):
            return False
        from core.scale.pubsub import publish_team_ask
        await publish_team_ask(request.app.state.redis, mailbox, ask)
        return True
    working = next((t for t in team.at(mailbox) if not t.ended), None)
    if working is None:
        return False
    if ask["kind"] == "stop":
        return working.stop_member(ask["member_id"])
    if ask["kind"] == "message":
        return working.message_from_person(ask["member_id"], ask["text"])
    return working.message_lead_from_person(ask["text"])


@router.post("/api/orchestrations/runs/{run_id}/members/{member_id}/stop")
async def stop_run_member(run_id: str, member_id: str, request: Request):
    """Stop one member of the team working in this run's step: its line's Stop on the run page (TEAM1e, Q5). The
    rest of the team works on; `stopped` false when nothing was working — it may have just finished."""
    stopped = await _ask_runs_team(request, run_id, {"kind": "stop", "member_id": member_id})
    return {"status": "stopping", "run_id": run_id, "member_id": member_id, "stopped": stopped}


@router.post("/api/orchestrations/runs/{run_id}/members/{member_id}/message")
async def message_run_member(run_id: str, member_id: str, body: RunTeamMessage, request: Request):
    """The person's message to one working member of this run's team (TEAM1e, Q5): read between its steps, as the
    person's own words."""
    delivered = await _ask_runs_team(request, run_id, {"kind": "message", "member_id": member_id, "text": body.text})
    return {"run_id": run_id, "member_id": member_id, "delivered": delivered}


@router.post("/api/orchestrations/runs/{run_id}/lead/message")
async def message_run_lead(run_id: str, body: RunTeamMessage, request: Request):
    """The person's words to the lead of this run's team (TEAM1e; chat's "To: the lead"), read before its next call."""
    delivered = await _ask_runs_team(request, run_id, {"kind": "lead", "text": body.text})
    return {"run_id": run_id, "delivered": delivered}


@router.post("/api/orchestrations/runs/{run_id}/cancel")
async def cancel_run(run_id: str, request: Request):
    """Cancel a running orchestration (works for both V1 in-process and V2 distributed runs).

    One implementation for every caller (`core/orchestration/cancel.py`); a run
    that has already finished keeps the status it finished with.
    """
    from core.orchestration.cancel import cancel_run as _cancel_run

    await _cancel_run(run_id, redis=getattr(request.app.state, "redis", None))

    return {"status": "cancelled", "run_id": run_id}


# ── Logs ───────────────────────────────────────────────────────

@router.get("/api/orchestrations/logs")
async def list_orchestration_logs(limit: int = 20):
    """List recent orchestration run logs (summary only)."""
    from core.orchestration.logger import OrchestrationLogger
    return OrchestrationLogger.list_logs(limit=limit)


@router.get("/api/orchestrations/logs/{run_id}")
async def get_orchestration_log(run_id: str):
    """Get full detailed log for a specific orchestration run (plain text)."""
    from core.orchestration.logger import OrchestrationLogger
    from fastapi.responses import PlainTextResponse
    log = OrchestrationLogger.get_log(run_id)
    if not log:
        raise HTTPException(status_code=404, detail="Log not found")
    return PlainTextResponse(log)


@router.delete("/api/orchestrations/logs/{run_id}")
async def delete_orchestration_log(run_id: str):
    """Delete a specific orchestration log (and its event journal)."""
    from core.orchestration.logger import OrchestrationLogger
    from core.orchestration.journal import FileRunJournal
    from core.orchestration import run_images
    deleted_journal = FileRunJournal.delete(run_id)
    # The images it kept for a Replay go with its log (F395), and its browser's screenshots (F1103).
    await run_images.forget(run_id)
    from core.browser import kept
    kept.forget("run", run_id)
    if OrchestrationLogger.delete_log(run_id) or deleted_journal:
        return {"status": "deleted", "run_id": run_id}
    raise HTTPException(status_code=404, detail="Log not found")


# ── Deploy ─────────────────────────────────────────────────────

@router.post("/api/orchestrations/{orch_id}/deploy")
async def deploy_as_agent(orch_id: str):
    """Create an orchestrator-type agent from this orchestration.

    The AI builder's `deploy_orchestration` makes it the same way (F264).
    """
    from core.orchestration.deploy import deploy_as_agent as _deploy
    result = await _deploy(orch_id)
    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail="Workflow not found")
    return result
