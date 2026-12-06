"""What a run that is still open has spent so far (F1775).

A run's own figures, `total_tokens_used` and `total_cost_usd`, are the sums of its model calls, the runs nested under
it included (F251). They are written once, at its end: by the engine as it finishes, and by a worker's final sync on
the scale host. Until then the record holds 0. So every read of an open run said "$0" over calls already made: a
step still working (its history entry is written when it ends, so even the run page's sweep of its steps had nothing
to give it), a team's lead and its members, and a run waiting on a person after its steps had spent. Home's Active
now and the Runs list read nothing but that column.

Every read of a run that is still open (running, waiting on a person, or queued) now gives it what its calls have
spent so far, from its first call: the same sums its end will write, over the same rows (`usage_logs`, by its id and
its nested runs' ids). That is also what its cap is checked against (`run_cap`, `usage.spent_usd`), so a run's page
and its cap never disagree about what it has spent. The calls are logged as they are made, wherever the run is
worked (in this process or on a worker), so it holds on both hosts.

An open run's own figures, where its record already holds some, are a floor: a read never says less than the
record does. A finished run keeps the figures its end wrote: nothing here reads or changes them. What a cap or a
stop counts is unchanged; this is a read.
"""
from __future__ import annotations

from typing import Any

from core.log import get_logger

_log = get_logger(__name__)

#: A run whose figures are not written yet: it is working, waiting on a person, or waiting for its turn.
OPEN = frozenset({"running", "paused", "queued"})


def is_open(status: Any) -> bool:
    return status in OPEN


async def so_far(rows: list[dict]) -> list[dict]:
    """Put on each open run in `rows` what it has spent so far; every other row is left as it is.

    A row is a run as a read returns it (`run_id`, `status`, `total_cost_usd`, and `total_tokens_used` where the read
    carries tokens). Its cost is set always, its tokens where the row has the key: the runs list carries no tokens,
    and an open run should not gain a figure a finished one in the same list lacks. A row of another tenant (the
    scale screen lists every tenant's) is left alone. Best-effort: a usage read that fails leaves the rows as they
    were rather than failing the read of the runs.
    """
    from core.tenancy import get_tenant

    tenant = get_tenant()
    mine = [r for r in rows if isinstance(r, dict) and r.get("run_id") and is_open(r.get("status"))
            and r.get("tenant_id", tenant) == tenant]
    if not mine:
        return rows
    try:
        from core.store import usage as usage_store

        spent = await usage_store.spent_by_run([str(r["run_id"]) for r in mine])
    except Exception:  # noqa: BLE001 — a figure on a read, never the read itself
        _log.warning("what open runs have spent so far was not read", exc_info=True)
        return rows
    for row in mine:
        figure = spent.get(str(row["run_id"]))
        if figure is None:
            continue  # no call yet: its own figures, 0 for a run that has not ended, are what it has spent
        # Never less than the run's own: a record that already holds figures for a run still open keeps them, so a
        # read never takes back what the record says was spent.
        row["total_cost_usd"] = max(float(row.get("total_cost_usd") or 0.0), float(figure["cost_usd"]))
        if "total_tokens_used" in row:
            row["total_tokens_used"] = max(int(row.get("total_tokens_used") or 0), int(figure["tokens"]))
    return rows
