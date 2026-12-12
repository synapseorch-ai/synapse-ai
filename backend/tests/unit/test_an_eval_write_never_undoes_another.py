"""A rubric, golden set or judge count write touches its own row, and never undoes a write made meanwhile (F1844).

Each of these writes read the whole list, changed its one item and wrote the whole list back, deleting every row the
list it read did not have. So anything another writer did between that read and the write was undone: a rubric
made meanwhile was deleted, one edited was put back, one deleted came back; two scoring changes overlapping both
became version 2 (two different questions claiming one version); the judge's built-in rubric, seeded the first time a
knowledge eval needs it, wrote over a person's edit of it; and a workflow's run count lost another's increment.

The other writer starts just before the act's first write reaches the store, after every read the act makes: the
widest a gap between a read and its write can be. Two kinds: one in this process, through the evals store (which
takes one write at a time, so it may wait for the act and land after it), and one in another process, which writes
rows of its own directly (a second backend on Postgres; on Cloud, its API, whose routes write these rows).
"""
from __future__ import annotations

import asyncio

import pytest

from core.evals import store as evals_store

WRITES = ("save", "put_item", "update_item", "add_item", "delete_item")
BY = ["this-process", "another-process"]


def _rubric(**overrides):
    return {"name": "Harbor & Pine tone", "description": "Is it warm and plain?",
            "criteria": [{"name": "Warm", "guidance": "Greets the customer"}], "scale": {"min": 0, "max": 10},
            **overrides}


def _suite(**overrides):
    return {"name": "Harbor & Pine orders", "orchestration_id": "orch_harbor",
            "cases": [{"input": "Where is order 1001?"}], **overrides}


def _lands_before_the_first_write(monkeypatch, meanwhile) -> list:
    """Starts `meanwhile` just before the act's first write reaches the store, and holds the act until `meanwhile` is
    done or is waiting on the evals store's own lock (it then lands after the act). Its own writes pass straight on.
    `await _finished(landed)` before reading what was stored."""
    from core.store import collections

    landed: list = []
    waiting = asyncio.Event()
    real_lock = getattr(evals_store, "_lock", None)
    if real_lock is not None:

        class NotesAWait:
            """The store's lock, noting when a writer finds it held."""

            async def __aenter__(self):
                lock = real_lock()
                if lock.locked():
                    waiting.set()
                await lock.acquire()

            async def __aexit__(self, *exc):
                real_lock().release()

        monkeypatch.setattr(evals_store, "_lock", NotesAWait)

    for name in WRITES:
        real = getattr(collections, name, None)
        if real is None:
            continue

        async def write(*args, _real=real, **kwargs):
            if not landed:
                landed.append(asyncio.ensure_future(meanwhile()))
                waits = asyncio.ensure_future(waiting.wait())
                await asyncio.wait({landed[0], waits}, return_when=asyncio.FIRST_COMPLETED)
                waits.cancel()
                if landed[0].done():
                    landed[0].result()
            return await _real(*args, **kwargs)

        monkeypatch.setattr(collections, name, write)
    return landed


async def _finished(landed: list):
    assert landed, "the other writer never started: the act wrote nothing"
    return await landed[0]


async def _rubrics() -> dict:
    return {r["id"]: r for r in await evals_store.load_rubrics()}


async def _row_written_elsewhere(collection: str, row: dict) -> None:
    from core.store import collections

    await collections.put_item(collection, row["id"], row)


@pytest.mark.parametrize("by", BY)
async def test_a_rubric_saved_while_the_judge_seeds_its_own_is_kept(monkeypatch, by):
    """The judge's built-in rubric is seeded the first time a knowledge eval with a judge needs it."""
    from core.knowledge import evals_judge
    from core.store import collections

    kept = await evals_store.save_rubric(_rubric())
    made_id = "rub_madeelsewhere" if by == "another-process" else ""

    async def a_person_saves():
        nonlocal made_id
        if by == "this-process":
            made_id = (await evals_store.save_rubric(_rubric(name="Made meanwhile")))["id"]
            await evals_store.save_rubric({**kept, "description": "Edited meanwhile"})
        else:
            await _row_written_elsewhere(evals_store.RUBRICS, {**_rubric(name="Made meanwhile"), "id": made_id,
                                                               "version": 1})
            await collections.put_item(evals_store.RUBRICS, kept["id"], {**kept, "description": "Edited meanwhile"})

    landed = _lands_before_the_first_write(monkeypatch, a_person_saves)
    seeded = await evals_judge.rubric()
    await _finished(landed)

    after = await _rubrics()
    assert seeded["id"] == evals_judge.RUBRIC_ID and evals_judge.RUBRIC_ID in after
    assert made_id in after, "a rubric made while the judge seeded its own was deleted"
    assert after[kept["id"]]["description"] == "Edited meanwhile", "an edit made meanwhile was put back"


async def test_the_judges_rubric_never_writes_over_one_already_there(monkeypatch):
    """Two knowledge evals at once both find it missing (two workers). Before the second writes, the first has seeded
    it and a person has edited it (a new criterion: version 2). The second leaves it as it is, and grades by it."""
    from core.knowledge import evals_judge

    edited = evals_store.clean_rubric(dict(evals_judge.RUBRIC))
    edited = {**edited, "criteria": edited["criteria"] + [{"id": "crit_plain", "name": "Plain words", "weight": 1.0,
                                                           "guidance": ""}], "version": 2}

    async def seeded_and_edited_meanwhile():
        await _row_written_elsewhere(evals_store.RUBRICS, edited)

    landed = _lands_before_the_first_write(monkeypatch, seeded_and_edited_meanwhile)
    graded_by = await evals_judge.rubric()
    await _finished(landed)

    stored = (await _rubrics())[evals_judge.RUBRIC_ID]
    assert "Plain words" in [c["name"] for c in stored["criteria"]] and stored["version"] == 2, stored
    assert graded_by["version"] == 2 and graded_by["criteria"] == stored["criteria"]


@pytest.mark.parametrize("by", BY)
@pytest.mark.parametrize("act", ["save", "delete"])
async def test_a_rubric_write_keeps_what_another_did_meanwhile(monkeypatch, act, by):
    """While one rubric is saved (or deleted), another writer makes one rubric and deletes a third."""
    from core.store import collections

    mine = await evals_store.save_rubric(_rubric(name="Mine"))
    doomed = await evals_store.save_rubric(_rubric(name="Deleted meanwhile"))
    made_id = "rub_madeelsewhere" if by == "another-process" else ""

    async def another_writer():
        nonlocal made_id
        if by == "this-process":
            made_id = (await evals_store.save_rubric(_rubric(name="Made meanwhile")))["id"]
            assert await evals_store.delete_rubric(doomed["id"])
        else:
            await _row_written_elsewhere(evals_store.RUBRICS, {**_rubric(name="Made meanwhile"), "id": made_id,
                                                               "version": 1})
            assert await collections.delete_item(evals_store.RUBRICS, doomed["id"])

    landed = _lands_before_the_first_write(monkeypatch, another_writer)
    if act == "save":
        await evals_store.save_rubric({**mine, "name": "Mine, renamed"})
    else:
        assert await evals_store.delete_rubric(mine["id"])
    await _finished(landed)

    after = await _rubrics()
    assert made_id in after, "a rubric made meanwhile was deleted"
    assert doomed["id"] not in after, "a rubric deleted meanwhile came back"
    if act == "save":
        assert after[mine["id"]]["name"] == "Mine, renamed"
    else:
        assert mine["id"] not in after


async def test_two_overlapping_scoring_changes_each_mint_a_version(monkeypatch):
    """A version names one scoring surface. Two criteria changes that overlap end at versions 2 and 3, in either
    order, never both 2: scores taken under either would then claim to answer the same question."""
    first = await evals_store.save_rubric(_rubric())

    async def another_change():
        return await evals_store.save_rubric({**first, "criteria": [{"name": "Accurate"}]})

    landed = _lands_before_the_first_write(monkeypatch, another_change)
    mine = await evals_store.save_rubric({**first, "criteria": [{"name": "Brief"}]})
    theirs = await _finished(landed)

    stored = (await _rubrics())[first["id"]]
    assert {mine["version"], theirs["version"]} == {2, 3}, (mine["version"], theirs["version"])
    assert stored["version"] == 3
    last = mine if mine["version"] == 3 else theirs
    assert stored["criteria"] == last["criteria"]


@pytest.mark.parametrize("by", BY)
@pytest.mark.parametrize("act", ["save", "delete"])
async def test_a_golden_set_write_keeps_what_another_did_meanwhile(monkeypatch, act, by):
    from core.store import collections

    mine = await evals_store.save_suite(_suite(name="Mine"))
    doomed = await evals_store.save_suite(_suite(name="Deleted meanwhile"))
    made_id = "set_madeelsewhere" if by == "another-process" else ""

    async def another_writer():
        nonlocal made_id
        if by == "this-process":
            made_id = (await evals_store.save_suite(_suite(name="Made meanwhile")))["id"]
            assert await evals_store.delete_suite(doomed["id"])
        else:
            await _row_written_elsewhere(evals_store.SUITES, {**evals_store.clean_suite(_suite(name="Made meanwhile")),
                                                              "id": made_id})
            assert await collections.delete_item(evals_store.SUITES, doomed["id"])

    landed = _lands_before_the_first_write(monkeypatch, another_writer)
    if act == "save":
        await evals_store.save_suite({**mine, "name": "Mine, renamed"})
    else:
        assert await evals_store.delete_suite(mine["id"])
    await _finished(landed)

    after = {s["id"]: s for s in await evals_store.load_suites()}
    assert made_id in after, "a golden set made meanwhile was deleted"
    assert doomed["id"] not in after, "a golden set deleted meanwhile came back"
    if act == "save":
        assert after[mine["id"]]["name"] == "Mine, renamed"
    else:
        assert mine["id"] not in after


@pytest.mark.parametrize("meanwhile_workflow", ["orch_pine", "orch_harbor"], ids=["another-workflow", "the-same-one"])
async def test_a_finished_runs_count_is_never_lost(monkeypatch, meanwhile_workflow):
    """The judge samples a workflow's first finished run, then one in N, by this count: a lost count moves the sample,
    and one workflow's count rewritten from another's read goes back to what it was, or goes."""
    from core.store import collections

    assert await evals_store.next_run_number("orch_harbor") == 1

    async def another_run_finishes():
        return await evals_store.next_run_number(meanwhile_workflow)

    landed = _lands_before_the_first_write(monkeypatch, another_run_finishes)
    mine = await evals_store.next_run_number("orch_harbor")
    theirs = await _finished(landed)

    counts = {r["id"]: r["count"] for r in await collections.load(evals_store.JUDGE_COUNTS)}
    if meanwhile_workflow == "orch_pine":
        assert (mine, theirs) == (2, 1) and counts == {"orch_harbor": 2, "orch_pine": 1}, counts
    else:
        assert {mine, theirs} == {2, 3} and counts == {"orch_harbor": 3}, (mine, theirs, counts)


async def test_a_write_of_one_reaches_no_other_row():
    """The store's own promise, without any race: a rubric's save and delete write their own row and nothing else."""
    from core.store import collections

    one = await evals_store.save_rubric(_rubric(name="One"))
    two = await evals_store.save_rubric(_rubric(name="Two"))
    touched: list[tuple] = []
    real = {name: getattr(collections, name) for name in WRITES if hasattr(collections, name)}

    def recorder(name):
        async def write(*args, **kwargs):
            touched.append((name, args[0], args[1] if name != "save" else [i.get("id") for i in args[1]]))
            return await real[name](*args, **kwargs)
        return write

    for name in real:
        setattr(collections, name, recorder(name))
    try:
        await evals_store.save_rubric({**one, "name": "One, renamed"})
        await evals_store.delete_rubric(two["id"])
    finally:
        for name, fn in real.items():
            setattr(collections, name, fn)
    assert touched and all(name != "save" for name, _, _ in touched), f"a whole-list write: {touched}"
    assert {key for _, _, key in touched} == {one["id"], two["id"]}, touched


@pytest.mark.parametrize("kind", ["rubric", "golden-set"])
async def test_an_edit_of_one_deleted_meanwhile_is_refused_not_made_again(monkeypatch, kind):
    """A save of an edit checks the rubric is there, then writes. Deleted in between (another tab, Synapse AI), it came
    back at version 1 under its old id with the edit's criteria, so scores already stamped with that id and version
    stood for two different questions. It is refused (404, the words a missing one has always had) and stays gone."""
    from core.evals import service

    if kind == "rubric":
        made = await evals_store.save_rubric(_rubric())
        check, delete, save, listed = "get_rubric", evals_store.delete_rubric, service.save_rubric, evals_store.load_rubrics
        edit = {**_rubric(), "criteria": [{"name": "Accurate"}]}
    else:
        made = await evals_store.save_suite(_suite())
        check, delete, save, listed = "get_suite", evals_store.delete_suite, service.save_suite, evals_store.load_suites
        edit = {**_suite(), "cases": [{"input": "Where is order 2002?"}]}
    real = getattr(evals_store, check)

    async def there_then_deleted(item_id: str):
        found = await real(item_id)
        if found is not None:
            assert await delete(item_id)
        return found

    # Only the check is put back after the save: the test's own store stays, so the read below is of it (F1850).
    with monkeypatch.context() as patched:
        patched.setattr(evals_store, check, there_then_deleted)
        with pytest.raises(service.EvalsRefused) as refused:
            await save(edit, made["id"])

    assert refused.value.status == 404
    assert made["id"] not in {item["id"] for item in await listed()}, "the deleted one was made again by the edit"
