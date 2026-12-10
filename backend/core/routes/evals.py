"""
Evals — rubrics, judge scores, human feedback and golden sets.

Note the vocabulary, because the product already uses the other word: an
**evaluator** is a routing step inside an orchestration (`StepType.EVALUATOR`)
and has nothing to do with this. What lives here is the **judge** — a model
that scores a finished run against a rubric — and the dashboard over its
verdicts.

Scores are never written by this router on the ordinary path. A run is judged
by the engine at the moment it finishes (`OrchestrationEngine._score_run`), so
the automatic path needs no route at all. What the two scoring endpoints here
do is re-run that judgement on demand: one run, or the last N of an
orchestration. They exist because a rubric written today is worth pointing at
work that already happened.
"""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from core.evals import regression as regression_mod  # noqa: F401 — kept importable here
from core.evals import service
from core.evals import store as evals_store

router = APIRouter()


async def _done(call):
    """A service call, its refusal the route's answer: the same words and status as before (F1255, one place)."""
    try:
        return await call
    except service.EvalsRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None


def _with_etag(document: dict, etag_of) -> dict:
    """A rubric or set as the screen reads it: with the `etag` its editor's save names back as `If-Match` (F1845).
    Beside the document, never in it: the judge reads the stored rubric, and a set's run copies the stored set."""
    return {**document, "etag": etag_of(document)}

#: How many past runs one backfill call will score. A ceiling rather than a
#: setting: each one is a model call the caller pays for, and a backfill that
#: quietly cost fifty of them would be a surprise on the bill.
MAX_BACKFILL = 25


# ── rubrics ──────────────────────────────────────────────────────────────────

class CriterionIn(BaseModel):
    id: str = ""
    name: str = Field(min_length=1, max_length=evals_store.MAX_NAME_CHARS)
    weight: float = 1.0
    guidance: str = Field(default="", max_length=evals_store.MAX_TEXT_CHARS)


class ScaleIn(BaseModel):
    min: float = 0.0
    max: float = 10.0


class RubricIn(BaseModel):
    name: str = Field(min_length=1, max_length=evals_store.MAX_NAME_CHARS)
    description: str = Field(default="", max_length=evals_store.MAX_TEXT_CHARS)
    criteria: list[CriterionIn] = []
    scale: ScaleIn = ScaleIn()
    floor: float | None = None
    drop: float | None = None
    baseline_runs: int = evals_store.DEFAULT_BASELINE_RUNS
    judge_model: str = ""


@router.get("/api/rubrics")
async def list_rubrics():
    return [_with_etag(r, service.rubric_etag) for r in await service.list_rubrics()]


@router.post("/api/rubrics")
async def create_rubric(payload: RubricIn):
    return _with_etag(await _done(service.save_rubric(payload.model_dump())), service.rubric_etag)


@router.put("/api/rubrics/{rubric_id}")
async def update_rubric(rubric_id: str, payload: RubricIn, request: Request):
    """Save an edit. The store, not the caller, decides the version.

    A client that could set `version` could make two different rubrics claim to
    be the same one, and every score taken under either becomes unreadable —
    so the field is not on `RubricIn` at all.

    The screen sends `If-Match: "<etag>"` for the copy it read (F1845): one older than what is stored is 409
    `{"message", "version"}` and nothing is written. A caller that sends none is written as before.
    """
    from core.routes.save_check import if_match

    saved = await _done(service.save_rubric(payload.model_dump(), rubric_id, seen=if_match(request)))
    return _with_etag(saved, service.rubric_etag)


@router.delete("/api/rubrics/{rubric_id}")
async def delete_rubric(rubric_id: str):
    await _done(service.delete_rubric(rubric_id))
    return {"status": "deleted"}


# ── scores ───────────────────────────────────────────────────────────────────

@router.get("/api/evals/runs/{run_id}")
async def run_scores(run_id: str):
    """Every verdict on one run, newest first, with the thumbs beside them."""
    from core.store import evals as store

    return {
        "scores": await store.scores_for_run(run_id),
        "feedback": await store.feedback_for_run(run_id),
    }


@router.get("/api/evals/orchestrations/{orch_id}")
async def orchestration_trend(orch_id: str, limit: int = 200):
    """The trend, the regressions, and how often the judge matched a person.

    Returned together because they are one screen and one question. The
    agreement figure carries its own denominator — a rate computed from four
    runs should be shown with its sample size or not at all.
    """
    return await service.trend(orch_id, limit)


async def _score_one(run_id: str, suite_run_id: str | None = None) -> dict | None:
    """Re-judge a single run through the same path the engine uses."""
    from core.config import load_settings
    from core.evals import scoring
    from core.orchestration.state import SharedState
    from core.store.resources import get_orchestration

    try:
        run = (await SharedState.restore(run_id)).run
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Run not found")

    orch = await get_orchestration(run.orchestration_id)
    if not orch:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return await scoring.score_run(run, orch, load_settings(), suite_run_id=suite_run_id)


@router.post("/api/evals/runs/{run_id}/score")
async def score_run_now(run_id: str):
    record = await _score_one(run_id)
    if record is None:
        raise HTTPException(
            status_code=400,
            detail="Not scored — the workflow has no rubric, the run has "
                   "not finished, or the judge did not return a usable verdict.",
        )
    return record


class BackfillIn(BaseModel):
    limit: int = Field(default=10, ge=1, le=MAX_BACKFILL)


@router.post("/api/evals/orchestrations/{orch_id}/backfill")
async def backfill(orch_id: str, payload: BackfillIn):
    """Score the most recent unscored runs of one orchestration.

    Oldest first, so the baseline each run is measured against is built in the
    order the runs actually happened. Scoring newest-first would measure the
    oldest run against runs that came after it, and every verdict in the batch
    would be against a baseline that never existed.
    """
    from core.orchestration.state import SharedState
    from core.store import evals as store

    runs = await SharedState.list_runs(limit=200, orchestration_ids={orch_id})
    existing = await store.scores_for_runs([r["run_id"] for r in runs])
    pending = [r for r in runs if r["run_id"] not in existing]
    pending = list(reversed(pending))[: payload.limit]

    scored = []
    for run in pending:
        try:
            record = await _score_one(run["run_id"])
        except HTTPException:
            continue
        if record is not None:
            scored.append(record)
    return {"requested": len(pending), "scored": len(scored), "scores": scored}


# ── feedback ─────────────────────────────────────────────────────────────────

class FeedbackIn(BaseModel):
    run_id: str | None = None
    session_id: str | None = None
    turn_index: int | None = None
    verdict: int = Field(ge=-1, le=1)
    comment: str | None = Field(default=None, max_length=2_000)
    user_ref: str = ""


def _target(payload: FeedbackIn) -> dict:
    """Exactly one target, or a 400 naming what was wrong.

    A row with both a run and a chat turn would be counted twice by the
    agreement figure and shown in two places, so the constraint is enforced at
    the door rather than left to whoever reads the table next.
    """
    has_run = bool(payload.run_id)
    has_turn = bool(payload.session_id) and payload.turn_index is not None
    if has_run == has_turn:
        raise HTTPException(
            status_code=400,
            detail="Give either run_id, or session_id with turn_index — not both, not neither.",
        )
    if has_run:
        return {"run_id": payload.run_id}
    return {"session_id": payload.session_id, "turn_index": payload.turn_index}


@router.post("/api/evals/feedback")
async def leave_feedback(payload: FeedbackIn):
    """Thumb a run or a chat turn. `verdict: 0` withdraws it.

    Zero rather than a DELETE because the control is a toggle: clicking the
    thumb you already gave takes it back, and that is one request from the
    same button rather than two endpoints the client has to choose between.
    """
    from core.store import evals as store

    target = _target(payload)
    if payload.verdict == 0:
        removed = await store.clear_feedback(payload.user_ref, **target)
        return {"status": "cleared" if removed else "absent"}
    return await store.set_feedback(
        {**target, "verdict": payload.verdict,
         "comment": payload.comment, "user_ref": payload.user_ref}
    )


@router.get("/api/evals/feedback/sessions/{session_id}")
async def session_feedback(session_id: str):
    from core.store import evals as store
    return await store.feedback_for_session(session_id)


# ── golden sets ──────────────────────────────────────────────────────────────

class CaseIn(BaseModel):
    id: str = ""
    name: str = Field(default="", max_length=evals_store.MAX_NAME_CHARS)
    input: str = Field(min_length=1, max_length=evals_store.MAX_TEXT_CHARS)
    notes: str = Field(default="", max_length=evals_store.MAX_TEXT_CHARS)


class SuiteIn(BaseModel):
    name: str = Field(min_length=1, max_length=evals_store.MAX_NAME_CHARS)
    orchestration_id: str = Field(min_length=1)
    cases: list[CaseIn] = []


class GenerateIn(BaseModel):
    count: int = Field(default=5, ge=1, le=10)
    steer: str = Field(default="", max_length=1_000)


@router.get("/api/evals/suites")
async def list_suites():
    return [_with_etag(s, service.suite_etag) for s in await service.list_suites()]


@router.post("/api/evals/suites")
async def create_suite(payload: SuiteIn):
    return _with_etag(await _done(service.save_suite(payload.model_dump())), service.suite_etag)


@router.put("/api/evals/suites/{suite_id}")
async def update_suite(suite_id: str, payload: SuiteIn, request: Request):
    """Save an edit. `If-Match: "<etag>"` as a rubric's (F1845)."""
    from core.routes.save_check import if_match

    saved = await _done(service.save_suite(payload.model_dump(), suite_id, seen=if_match(request)))
    return _with_etag(saved, service.suite_etag)


@router.delete("/api/evals/suites/{suite_id}")
async def delete_suite(suite_id: str):
    """Delete a golden set; its past runs stay. Never one that is running (F508): the run
    would go on with its own copy of the cases, scoring a set nobody can open any more."""
    await _done(service.delete_suite(suite_id))
    return {"status": "deleted"}


@router.post("/api/evals/suites/{suite_id}/generate")
async def generate_cases(suite_id: str, payload: GenerateIn):
    """Propose cases. **Nothing is saved** — the caller edits and accepts.

    A generator that wrote straight to the set would be putting model-authored
    text into the thing the model is later measured against, which is how a
    golden set quietly starts testing what the model finds easy.
    """
    cases = await _done(service.propose_for_suite(suite_id, count=payload.count, steer=payload.steer))
    return {"cases": cases, "saved": False}


@router.post("/api/evals/suites/{suite_id}/run")
async def run_suite(suite_id: str, request: Request):
    """Start a suite run. Returns as soon as it is under way.

    Detached deliberately: N runs takes minutes, and a request held open for
    them would be a timeout on every deployment that has one. Progress is read
    from the suite-run row, which is written as each case lands.
    """
    return await _done(service.start_suite_run(suite_id, getattr(request.app.state, "server_module", None)))


@router.post("/api/evals/suites/{suite_id}/cancel")
async def cancel_suite(suite_id: str):
    """Stop after the case in flight. Nothing is rolled back.

    The runs that already happened are real runs that really cost money, and
    pretending otherwise by hiding them would make the bill unexplainable.
    """
    return await _done(service.cancel_suite_run(suite_id))


@router.get("/api/evals/suites/{suite_id}/runs")
async def suite_history(suite_id: str, limit: int = 20):
    return await service.suite_history(suite_id, limit)
