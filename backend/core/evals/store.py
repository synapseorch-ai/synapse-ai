"""
Rubrics and golden sets — the documents a person authors.

Both live in `collections`, the substrate skills and widgets use, because both
are fetched by their own id and nothing else. The *evidence* about runs —
scores, thumbs, suite results — is queried and aggregated, so it lives in real
tables; see `core/store/evals.py` and `CollectionDB`'s own docstring for the
rule that splits them.

The one rule worth stating out loud
-----------------------------------
**A rubric's `version` is bumped only when the scoring surface changes**, and
what counts as the scoring surface is `criteria`, `scale` and `description` —
the things that determine what a number means. The description is in it because
the judge reads it, above the criteria, as its guidance for all of them (F1896).
Renaming a rubric or retuning `floor`/`drop` does not bump it, because neither
makes an older score incomparable: the thresholds decide what is *flagged*, not
what is *measured*.

Getting this wrong in either direction is a real cost. Bumping too eagerly
fragments the history into windows too short to have a baseline, and the `drop`
rule goes quiet exactly when someone is iterating. Bumping too rarely lets the
dashboard compare answers to two different questions and call the difference a
regression.
"""
from __future__ import annotations

import copy
import time
import uuid
from collections.abc import Callable
from typing import Optional

from core.loop_lock import LoopLock

RUBRICS = "rubrics"
SUITES = "eval_suites"
#: Each sampled workflow's count of finished runs (D340 F): `{"id": orch_id, "count": n}`.
JUDGE_COUNTS = "eval_judge_counts"

#: The fields that decide what a score *means*. A change to any of them mints a
#: new version — see the module docstring.
SCORING_SURFACE = ("criteria", "scale", "description")

MAX_NAME_CHARS = 200
MAX_TEXT_CHARS = 4_000
MAX_CRITERIA = 20
MAX_CASES = 100

DEFAULT_SCALE = {"min": 0.0, "max": 10.0}

#: How many recent runs a rolling baseline averages, when the rubric does not
#: say. Ten is long enough to absorb one unlucky run and short enough that a
#: genuine improvement becomes the new normal within a working day.
DEFAULT_BASELINE_RUNS = 10

#: Every write here, one at a time among this process's coroutines (one lock per running event loop, F1844). Each
#: rubric, set and count is its own row, read and written in one step (`collections.update_item`): across processes
#: that step is held only on Postgres, by its row lock; SQLite has none, so there only this lock holds it, in one
#: process.
_lock = LoopLock()


async def _write_one(name: str, key: str, edit: Callable[[dict], dict], fresh: dict | None) -> dict | None:
    """`edit(stored)` written over the row under `key`, read and written in one step; `fresh` when there is none, or
    None (nothing written) when `fresh` is None: an edit of a row deleted since it was read is not brought back.

    One row, never the list (F1844): a write of the whole list put every row back as this writer had read it, and
    deleted every row its read did not have, so a rubric, set or count made, changed or deleted by anyone else in the
    meantime was undone.
    """
    from core.store import collections

    async with _lock():
        for _ in range(3):
            written = await collections.update_item(name, key, edit)
            if written is not None:
                return written
            if fresh is None:
                return None
            if await collections.add_item(name, key, fresh):
                return fresh
            # Made by another process between the two steps: this write is an edit of it after all.
    raise RuntimeError(f"{name} {key!r} was made and deleted again while it was being written")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


# ── rubrics ──────────────────────────────────────────────────────────────────

def clean_rubric(rubric: dict) -> dict:
    """Bound every authored field, and normalise the shapes the judge reads.

    Done here rather than in the route so the judge's prompt builder can assume
    them: a criterion with no id or a scale whose max is below its min would
    otherwise surface as a confusing model answer rather than a rejected save.
    """
    out = dict(rubric)
    out["name"] = str(out.get("name") or "Untitled rubric")[:MAX_NAME_CHARS]
    out["description"] = str(out.get("description") or "")[:MAX_TEXT_CHARS]

    criteria = out.get("criteria")
    if not isinstance(criteria, list):
        criteria = []
    cleaned: list[dict] = []
    for item in criteria[:MAX_CRITERIA]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        try:
            weight = float(item.get("weight", 1) or 1)
        except (TypeError, ValueError):
            weight = 1.0
        cleaned.append({
            "id": str(item.get("id") or _new_id("crit")),
            "name": name[:MAX_NAME_CHARS],
            "weight": max(0.0, weight),
            "guidance": str(item.get("guidance") or "")[:MAX_TEXT_CHARS],
        })
    out["criteria"] = cleaned

    scale = out.get("scale") if isinstance(out.get("scale"), dict) else {}
    try:
        lo = float(scale.get("min", DEFAULT_SCALE["min"]))
        hi = float(scale.get("max", DEFAULT_SCALE["max"]))
    except (TypeError, ValueError):
        lo, hi = DEFAULT_SCALE["min"], DEFAULT_SCALE["max"]
    if hi <= lo:
        lo, hi = DEFAULT_SCALE["min"], DEFAULT_SCALE["max"]
    out["scale"] = {"min": lo, "max": hi}

    for key in ("floor", "drop"):
        value = out.get(key)
        if value in (None, ""):
            out[key] = None
            continue
        try:
            out[key] = float(value)
        except (TypeError, ValueError):
            out[key] = None

    try:
        out["baseline_runs"] = max(1, int(out.get("baseline_runs") or DEFAULT_BASELINE_RUNS))
    except (TypeError, ValueError):
        out["baseline_runs"] = DEFAULT_BASELINE_RUNS

    out["judge_model"] = str(out.get("judge_model") or "")
    return out


def scoring_surface(rubric: dict) -> tuple:
    """The part of a rubric a score's comparability depends on.

    Criterion **ids are excluded deliberately**. They are internal handles, and
    comparing them made every save look like a scoring change: a client that
    does not echo an id back gets a freshly minted one from `clean_rubric`, so
    a pure rename bumped the version and fragmented the history into windows
    too short to have a baseline. What decides comparability is what the judge
    is *asked* — the description, and each criterion's name, weight and guidance —
    and the scale it answers on. Space around the description asks nothing new.
    """
    criteria = tuple(
        (c.get("name"), c.get("weight"), c.get("guidance"))
        for c in (rubric.get("criteria") or [])
    )
    scale = rubric.get("scale") or {}
    return (criteria, scale.get("min"), scale.get("max"), str(rubric.get("description") or "").strip())


def _carry_criterion_ids(incoming: dict, existing: dict) -> None:
    """Keep a criterion's id across an edit that did not send one back.

    Subscores are keyed by criterion id (`eval_scores.per_criterion`), so a
    churning id makes every historical breakdown unreadable even inside one
    rubric version — the row still says 8/10 for `crit_9f3a`, and nothing on
    the screen knows what `crit_9f3a` was. Matching by name is enough: two
    criteria with the same name are the same question however they were typed.
    """
    by_name = {
        c.get("name"): c.get("id")
        for c in (existing.get("criteria") or [])
        if c.get("name") and c.get("id")
    }
    seen: set[str] = set()
    for criterion in incoming.get("criteria") or []:
        carried = by_name.get(criterion.get("name"))
        if carried and carried not in seen:
            criterion["id"] = carried
            seen.add(carried)


async def load_rubrics() -> list[dict]:
    from core.store import collections
    return await collections.load(RUBRICS)


async def get_rubric(rubric_id: str) -> Optional[dict]:
    if not rubric_id:
        return None
    return next((r for r in await load_rubrics() if r.get("id") == rubric_id), None)


async def save_rubric(rubric: dict, *, create: bool = True,
                      check: Callable[[dict], None] | None = None) -> dict | None:
    """Create or update, minting a new version when the scoring surface moved.

    Only this rubric's row is written, and its version is decided from the rubric as stored at the write (F1844): two
    scoring changes that overlap each mint their own. `create=False` is an edit and nothing else: None when the
    rubric is gone (deleted since it was read). Made again, it would be version 1 under its old id with other
    criteria, and the scores already stamped with that id and version would stand for two different questions.

    `check(stored)` sees the rubric as stored in the write's own step and may raise to write nothing (F1845: a save
    from an older copy), so two saves from one copy can't both pass it.
    """
    rubric = clean_rubric(rubric)
    now = _now()
    rubric_id = str(rubric.get("id") or _new_id("rub"))

    def edited(existing: dict) -> dict:
        if check is not None:
            check(existing)
        edit = copy.deepcopy(rubric)
        edit["id"] = rubric_id
        _carry_criterion_ids(edit, existing)
        edit["created_at"] = existing.get("created_at", now)
        edit["updated_at"] = now
        previous = int(existing.get("version") or 1)
        # The version is the store's to decide, never the caller's: a client
        # that could set it could make two different rubrics claim to be the
        # same one, and every score taken under either becomes unreadable.
        edit["version"] = previous + 1 if scoring_surface(edit) != scoring_surface(existing) else previous
        return edit

    fresh = {**rubric, "id": rubric_id, "version": 1, "created_at": now, "updated_at": now} if create else None
    return await _write_one(RUBRICS, rubric_id, edited, fresh)


async def seed_rubric(rubric: dict) -> dict:
    """A built-in rubric (its own fixed `id`), written only when there is none with that id: the rubric as stored.

    Found missing, it may still be made before this writes (another knowledge eval at once) and a person may edit it,
    and nothing a person changed is ever written over (F1844).
    """
    from core.store import collections

    rubric = clean_rubric(rubric)
    now = _now()
    fresh = {**rubric, "version": 1, "created_at": now, "updated_at": now}
    async with _lock():
        if await collections.add_item(RUBRICS, fresh["id"], fresh):
            return fresh
    # Deleted again before it could be read: the built-in as it ships still grades this run.
    return await get_rubric(fresh["id"]) or fresh


async def delete_rubric(rubric_id: str) -> bool:
    """Forget the rubric. Scores taken under it are deliberately left alone.

    They carry their own `rubric_id` and `rubric_version` and remain a true
    record of what was judged; deleting them would be rewriting history to
    tidy up, which is the thing this feature exists not to do. Only its own row
    goes (F1844).
    """
    from core.store import collections

    if not rubric_id:
        return False
    async with _lock():
        return await collections.delete_item(RUBRICS, rubric_id)


# ── golden sets ──────────────────────────────────────────────────────────────

def clean_suite(suite: dict) -> dict:
    out = dict(suite)
    out["name"] = str(out.get("name") or "Untitled set")[:MAX_NAME_CHARS]
    out["orchestration_id"] = str(out.get("orchestration_id") or "")

    cases = out.get("cases")
    if not isinstance(cases, list):
        cases = []
    cleaned: list[dict] = []
    for item in cases[:MAX_CASES]:
        if not isinstance(item, dict):
            continue
        text = str(item.get("input") or "").strip()
        if not text:
            continue
        cleaned.append({
            "id": str(item.get("id") or _new_id("case")),
            "name": str(item.get("name") or "")[:MAX_NAME_CHARS],
            "input": text[:MAX_TEXT_CHARS],
            "notes": str(item.get("notes") or "")[:MAX_TEXT_CHARS],
        })
    out["cases"] = cleaned
    return out


async def load_suites() -> list[dict]:
    from core.store import collections
    return await collections.load(SUITES)


async def get_suite(suite_id: str) -> Optional[dict]:
    if not suite_id:
        return None
    return next((s for s in await load_suites() if s.get("id") == suite_id), None)


async def save_suite(suite: dict, *, create: bool = True,
                     check: Callable[[dict], None] | None = None) -> dict | None:
    """Create or update one golden set: only its row (F1844). `create=False` is an edit and nothing else: None when
    the set is gone (deleted since it was read), never brought back. `check(stored)` as `save_rubric`'s (F1845)."""
    suite = clean_suite(suite)
    now = _now()
    suite_id = str(suite.get("id") or _new_id("set"))

    def edited(existing: dict) -> dict:
        if check is not None:
            check(existing)
        return {**suite, "id": suite_id, "created_at": existing.get("created_at", now), "updated_at": now}

    fresh = {**suite, "id": suite_id, "created_at": now, "updated_at": now} if create else None
    return await _write_one(SUITES, suite_id, edited, fresh)


class SetFull(ValueError):
    """More cases than a golden set holds (`MAX_CASES`): nothing was written."""


async def add_cases(suite_id: str, cases: list[dict], *, name: str | None = None) -> dict | None:
    """`cases` added after one golden set's cases as stored, in the write's own step (F1845), and its `name` when one
    is given: None when the set is gone (deleted since it was read; never made again), `SetFull` when they would be
    more than it holds. Never the set as read earlier and written back whole: a case added or deleted meanwhile (a
    second save at once, the screen's editor) would be lost or come back."""
    added = clean_suite({"cases": cases})["cases"]
    now = _now()

    def edited(existing: dict) -> dict:
        held = [*(existing.get("cases") or []), *added]
        if len(held) > MAX_CASES:
            raise SetFull(f"A golden set holds at most {MAX_CASES} cases.")
        out = {**existing, "id": suite_id, "cases": held, "updated_at": now}
        if name:
            out["name"] = str(name)[:MAX_NAME_CHARS]
        return out

    return await _write_one(SUITES, suite_id, edited, None)


async def delete_suite(suite_id: str) -> bool:
    from core.store import collections

    if not suite_id:
        return False
    async with _lock():
        return await collections.delete_item(SUITES, suite_id)


async def next_run_number(orch_id: str) -> int:
    """This finished run's number among its workflow's, for a judge sample (D340 F): 1, 2, 3… A count per workflow,
    kept in the store, read and written once: never a listing of its runs, which an hourly workflow has thousands of.
    Each workflow's count is its own row, counted up where it is stored (F1844): two runs finishing at once are 2 and
    3, never both 2, in one process (and across processes on Postgres, whose row lock holds the step)."""
    def counted(existing: dict) -> dict:
        return {**existing, "id": orch_id, "count": int(existing.get("count") or 0) + 1}

    row = await _write_one(JUDGE_COUNTS, orch_id, counted, {"id": orch_id, "count": 1})
    assert row is not None  # a count is always made when it is missing
    return int(row["count"])
