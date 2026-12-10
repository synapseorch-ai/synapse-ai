"""Synapse AI's eval tools never write over what was saved after they read (F1845).

`save_eval_cases` read a golden set, added its cases to the cases it had read and wrote the whole set back; a
`save_rubric` edit kept every field the call did not name from the rubric as read and wrote them all back. Neither named
the copy it read, so a save that landed between the tool's read and its write was undone: two case saves at once each
said one case added while one of them was lost, a case the screen deleted came back, and a rubric whose criteria the
screen changed got a new scoring version holding the old criteria.

Now a tool's cases are added to the set as stored, in the write's own step, and the most a set holds is checked there.
A rubric edit names the copy it read (its etag): refused because a newer one was saved, the rubric is read again and
the edit made once more over it, so what the newer save changed stays and the fields the call names are set; refused
again, nothing is written and the tool says so.

The other writer lands after every read the tool makes and before its write step starts (`evals_store._write_one`).
"""
from __future__ import annotations

import asyncio

import pytest

from _fakes import seed as S
from core.evals import store as evals_store
from core.product_tools import areas, registry
from core.product_tools.caller import Caller
from core.product_tools.errors import ToolRefusal
from core.product_tools.roles import Role

BUILDER = Caller(role=Role.BUILDER, via="assistant")
WARM = [{"name": "Warm", "weight": 1, "guidance": "Greets the customer"}]
PLAIN = [{"name": "Plain", "weight": 2, "guidance": "No jargon"}]
BRIEF = [{"name": "Brief", "weight": 1, "guidance": "Three sentences at most"}]
RUBRIC_FORM = ("name", "description", "criteria", "scale", "floor", "drop")


@pytest.fixture(autouse=True)
async def flow(client):
    areas.ensure_loaded()
    await S.seed_orchestrations([S.make_orchestration(id="orch_harbor", name="Harbor & Pine orders")])
    yield "orch_harbor"


async def _call(name: str, args: dict) -> dict:
    return await registry.invoke(name, BUILDER, args)


def _before_each_write(monkeypatch, *meanwhile) -> list:
    """`meanwhile[i]()` runs, whole, just before the act's i-th write step starts: after every read the act made. The
    writes `meanwhile` makes itself pass straight on. What each returned, in order."""
    ran: list = []
    inside: list = []
    real = evals_store._write_one

    async def write_one(*args, **kwargs):
        if not inside and len(ran) < len(meanwhile):
            inside.append(True)
            try:
                ran.append(await meanwhile[len(ran)]())
            finally:
                inside.pop()
        return await real(*args, **kwargs)

    monkeypatch.setattr(evals_store, "_write_one", write_one)
    return ran


async def _set_with(*inputs: str) -> dict:
    return (await _call("save_eval_cases", {"workflow": "orch_harbor",
                                            "cases": [{"input": i} for i in inputs]}))["golden_set"]


async def _inputs(set_id: str) -> list[str]:
    return [c["input"] for c in (await evals_store.get_suite(set_id))["cases"]]


async def _screen_saves_set(client, set_id: str, cases) -> None:
    """The Evals screen's Save of a set's editor: the set as listed, its etag as `If-Match`."""
    current = next(s for s in (await client.get("/api/evals/suites")).json() if s["id"] == set_id)
    resp = await client.put(f"/api/evals/suites/{set_id}", headers={"If-Match": f'"{current["etag"]}"'},
                            json={"name": current["name"], "orchestration_id": current["orchestration_id"],
                                  "cases": cases(current["cases"])})
    assert resp.status_code == 200, resp.text


async def _screen_saves_rubric(client, rubric_id: str, criteria: list[dict]) -> dict:
    current = next(r for r in (await client.get("/api/rubrics")).json() if r["id"] == rubric_id)
    resp = await client.put(f"/api/rubrics/{rubric_id}", headers={"If-Match": f'"{current["etag"]}"'},
                            json={**{k: current[k] for k in RUBRIC_FORM}, "criteria": criteria})
    assert resp.status_code == 200, resp.text
    return resp.json()


class TestCases:
    async def test_two_case_saves_at_once_each_keep_their_case(self, monkeypatch):
        made = await _set_with("Where is order 1001?")

        async def another_save():
            return await _call("save_eval_cases", {"workflow": "orch_harbor", "golden_set": made["id"],
                                                   "cases": [{"input": "Can I change my address?"}]})

        ran = _before_each_write(monkeypatch, another_save)
        mine = await _call("save_eval_cases", {"workflow": "orch_harbor", "golden_set": made["id"],
                                               "cases": [{"input": "Do you ship to Oslo?"}]})
        assert ran and ran[0]["added"] == 1 and mine["added"] == 1
        both = ["Where is order 1001?", "Can I change my address?", "Do you ship to Oslo?"]
        assert await _inputs(made["id"]) == both
        assert [c["input"] for c in mine["golden_set"]["cases"]] == both, "the tool answers the set as stored"

    async def test_four_case_saves_run_together_keep_all_four(self):
        made = await _set_with("Where is order 1001?")
        asks = [f"Question {n} from Harbor & Pine" for n in range(4)]
        saved = await asyncio.gather(*(
            _call("save_eval_cases", {"workflow": "orch_harbor", "golden_set": made["id"], "cases": [{"input": a}]})
            for a in asks))
        assert [s["added"] for s in saved] == [1, 1, 1, 1]
        assert sorted(await _inputs(made["id"])) == sorted(["Where is order 1001?", *asks])

    async def test_a_case_the_screen_deleted_meanwhile_stays_deleted(self, monkeypatch, client):
        made = await _set_with("Where is order 1001?", "An old question")
        _before_each_write(monkeypatch, lambda: _screen_saves_set(client, made["id"], lambda cases: cases[:1]))
        await _call("save_eval_cases", {"workflow": "orch_harbor", "golden_set": made["id"],
                                        "cases": [{"input": "Do you ship to Oslo?"}]})
        assert await _inputs(made["id"]) == ["Where is order 1001?", "Do you ship to Oslo?"]

    async def test_a_set_filled_meanwhile_refuses_the_cases_that_do_not_fit_and_writes_none(self, monkeypatch):
        made = await _set_with(*[f"Case {n}" for n in range(evals_store.MAX_CASES - 1)])

        async def another_fills_it():
            return await _call("save_eval_cases", {"workflow": "orch_harbor", "golden_set": made["id"],
                                                   "cases": [{"input": "The last one that fits"}]})

        _before_each_write(monkeypatch, another_fills_it)
        with pytest.raises(ToolRefusal, match=f"at most {evals_store.MAX_CASES} cases"):
            await _call("save_eval_cases", {"workflow": "orch_harbor", "golden_set": made["id"],
                                            "cases": [{"input": "One too many"}]})
        held = await _inputs(made["id"])
        assert len(held) == evals_store.MAX_CASES and held[-1] == "The last one that fits"

    async def test_cases_for_a_set_deleted_meanwhile_are_refused_and_it_is_not_made_again(self, monkeypatch):
        made = await _set_with("Where is order 1001?")

        async def deleted():
            return await evals_store.delete_suite(made["id"])

        _before_each_write(monkeypatch, deleted)
        with pytest.raises(ToolRefusal, match="Set not found"):
            await _call("save_eval_cases", {"workflow": "orch_harbor", "golden_set": made["id"],
                                            "cases": [{"input": "Do you ship to Oslo?"}]})
        assert await evals_store.get_suite(made["id"]) is None


class TestARubric:
    async def test_criteria_the_screen_changed_meanwhile_stay_and_the_named_field_is_set(self, monkeypatch, client):
        made = (await _call("save_rubric", {"name": "Harbor & Pine tone", "criteria": WARM}))["rubric"]
        ran = _before_each_write(monkeypatch, lambda: _screen_saves_rubric(client, made["id"], PLAIN))
        out = (await _call("save_rubric", {"rubric": made["id"], "floor": 6}))["rubric"]
        assert ran and ran[0]["version"] == 2
        stored = await evals_store.get_rubric(made["id"])
        assert [c["name"] for c in stored["criteria"]] == ["Plain"], "the screen's criteria were written over"
        assert stored["floor"] == 6
        assert stored["version"] == out["version"] == 2, "a threshold is no scoring change: no version of its own"

    async def test_saved_over_again_on_its_retry_it_is_refused_and_writes_nothing(self, monkeypatch, client):
        made = (await _call("save_rubric", {"name": "Harbor & Pine tone", "criteria": WARM}))["rubric"]
        _before_each_write(monkeypatch, lambda: _screen_saves_rubric(client, made["id"], PLAIN),
                           lambda: _screen_saves_rubric(client, made["id"], BRIEF))
        with pytest.raises(ToolRefusal, match="was changed while this edit was being saved"):
            await _call("save_rubric", {"rubric": made["id"], "floor": 6})
        stored = await evals_store.get_rubric(made["id"])
        assert [c["name"] for c in stored["criteria"]] == ["Brief"]
        assert stored["floor"] is None and stored["version"] == 3

    async def test_an_edit_with_nothing_saved_meanwhile_is_written_once(self, monkeypatch):
        made = (await _call("save_rubric", {"name": "Harbor & Pine tone", "criteria": WARM}))["rubric"]
        writes: list = []
        real = evals_store._write_one

        async def counted(*args, **kwargs):
            writes.append(args[0])
            return await real(*args, **kwargs)

        monkeypatch.setattr(evals_store, "_write_one", counted)
        out = (await _call("save_rubric", {"rubric": made["id"], "criteria": PLAIN}))["rubric"]
        assert writes == [evals_store.RUBRICS] and out["version"] == 2
