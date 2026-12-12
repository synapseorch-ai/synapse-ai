"""F1852: a host's Evals saves from Synapse AI and MCP name the copy the tool read, as self-hosted's do (F1845).

On self-hosted, an edit of a rubric names the copy its tool read: refused because a newer one was saved meanwhile, the
rubric is read again and the edit made once more over it, and refused again nothing is written. Cases go into a set as
it is stored when written. A host (cloud) was handed only the body built from the tool's read, so it could check
neither, and a save landing between the read and the write was undone. Now a host's rubric save is handed the rubric as
read, refuses an older copy the way the service does (`EvalsRefused`, 409) and gets the same read-again and one retry;
and a host with its own `add_cases` is handed only the cases added, never the set written back whole.
"""
from __future__ import annotations

import pytest

from _fakes import seed as S
from core.evals import service
from core.product_tools import areas, evals as E, registry
from core.product_tools.caller import Caller
from core.product_tools.errors import ToolRefusal
from core.product_tools.roles import Role

BUILDER = Caller(role=Role.BUILDER, via="assistant")
CRITERIA = [{"name": "Curiosity", "weight": 2, "guidance": "It makes the reader want to know more."},
            {"name": "Accuracy", "weight": 1}]
OLDER = {"message": "This rubric was changed since you read it, so nothing was saved.", "version": "newer"}


@pytest.fixture(autouse=True)
async def flow(client):
    areas.ensure_loaded()
    await S.seed_orchestrations([S.make_orchestration(id="orch_posts", name="Curiosity post generator")])
    yield "orch_posts"
    E.set_evals_host(None)


async def _call(name, args, caller=BUILDER):
    return await registry.invoke(name, caller, args)


async def _made_rubric() -> dict:
    """A rubric made on self-hosted (no host yet), as the screen would have made it."""
    return (await _call("save_rubric", {"name": "Post quality", "criteria": CRITERIA,
                                        "description": "First words"}))["rubric"]


class TestARubricEditOnAHost:
    async def test_the_host_is_handed_the_rubric_as_the_tool_read_it(self):
        made = await _made_rubric()
        calls = []

        async def save_rubric(caller, body, rubric_id, read):
            calls.append((body, rubric_id, read))
            return {**body, "id": rubric_id}

        E.set_evals_host(E.EvalsHost(save_rubric=save_rubric))
        await _call("save_rubric", {"rubric": "Post quality", "floor": 6})
        [(body, rubric_id, read)] = calls
        assert rubric_id == made["id"]
        assert read == await service.get_rubric(made["id"])
        assert body["floor"] == 6 and body["description"] == "First words"

    async def test_an_older_copy_the_host_refuses_is_read_again_and_tried_once_more(self):
        made = await _made_rubric()
        calls = []

        async def save_rubric(caller, body, rubric_id, read):
            calls.append((body, read))
            if len(calls) == 1:
                # The screen saved a newer copy between the tool's read and this write.
                await service.save_rubric({**service.rubric_body({**read, "description": "Newer words"})}, rubric_id)
                raise service.EvalsRefused(OLDER, 409)
            return {**body, "id": rubric_id}

        E.set_evals_host(E.EvalsHost(save_rubric=save_rubric))
        out = await _call("save_rubric", {"rubric": made["id"], "floor": 6})
        assert len(calls) == 2
        (first, first_read), (second, second_read) = calls
        assert first_read["description"] == "First words" and second_read["description"] == "Newer words"
        assert second["description"] == "Newer words" and second["floor"] == 6
        assert out["rubric"]["description"] == "Newer words"

    async def test_refused_twice_nothing_is_saved_and_it_says_so(self):
        await _made_rubric()
        calls = []

        async def save_rubric(caller, body, rubric_id, read):
            calls.append(rubric_id)
            raise service.EvalsRefused(OLDER, 409)

        E.set_evals_host(E.EvalsHost(save_rubric=save_rubric))
        with pytest.raises(ToolRefusal, match="changed while this edit was being saved, and again"):
            await _call("save_rubric", {"rubric": "Post quality", "floor": 6})
        assert len(calls) == 2

    async def test_a_host_s_other_refusal_is_said_in_its_words_and_not_tried_again(self):
        await _made_rubric()
        calls = []

        async def save_rubric(caller, body, rubric_id, read):
            calls.append(rubric_id)
            raise ToolRefusal("Evals are set up by a member of this workspace.")

        E.set_evals_host(E.EvalsHost(save_rubric=save_rubric))
        with pytest.raises(ToolRefusal, match="set up by a member"):
            await _call("save_rubric", {"rubric": "Post quality", "floor": 6})
        assert len(calls) == 1

    async def test_a_new_rubric_is_handed_no_read(self):
        calls = []

        async def save_rubric(caller, body, rubric_id, read):
            calls.append((body["name"], rubric_id, read))
            return {**body, "id": "rub_new"}

        E.set_evals_host(E.EvalsHost(save_rubric=save_rubric))
        await _call("save_rubric", {"name": "Fresh", "criteria": CRITERIA})
        assert calls == [("Fresh", None, None)]


class TestCasesAddedOnAHost:
    async def _set_with_one_case(self) -> dict:
        return (await _call("save_eval_cases", {"workflow": "orch_posts", "cases": [{"input": "first"}]}))["golden_set"]

    async def test_cases_for_a_set_that_exists_go_to_the_host_s_add_alone(self):
        made = await self._set_with_one_case()
        added, whole = [], []

        async def add_cases(caller, suite_id, cases, name):
            added.append((suite_id, cases, name))
            return {"id": suite_id, "name": "Curiosity post generator golden set", "cases": [{"input": "first"}, *cases]}

        async def save_suite(caller, body, suite_id):
            whole.append(suite_id)
            return {**body, "id": suite_id or "set_new"}

        E.set_evals_host(E.EvalsHost(save_suite=save_suite, add_cases=add_cases))
        out = await _call("save_eval_cases", {"workflow": "orch_posts", "golden_set": made["id"],
                                              "cases": [{"input": "second", "expected": "a key the form drops"},
                                                        {"input": "third", "name": "Third"}]})
        assert added == [(made["id"], [{"id": "", "name": "", "input": "second", "notes": ""},
                                       {"id": "", "name": "Third", "input": "third", "notes": ""}], None)]
        assert whole == [] and out["added"] == 2

    async def test_a_new_set_goes_to_the_host_s_save_whole(self):
        added, whole = [], []

        async def add_cases(caller, suite_id, cases, name):
            added.append(suite_id)
            return {}

        async def save_suite(caller, body, suite_id):
            whole.append((suite_id, [c["input"] for c in body["cases"]]))
            return {**body, "id": "set_new"}

        E.set_evals_host(E.EvalsHost(save_suite=save_suite, add_cases=add_cases))
        await _call("save_eval_cases", {"workflow": "orch_posts", "cases": [{"input": "only"}]})
        assert whole == [(None, ["only"])] and added == []

    async def test_a_host_without_its_own_add_is_handed_the_set_whole_as_before(self):
        made = await self._set_with_one_case()
        whole = []

        async def save_suite(caller, body, suite_id):
            whole.append((suite_id, [c["input"] for c in body["cases"]]))
            return {**body, "id": suite_id}

        E.set_evals_host(E.EvalsHost(save_suite=save_suite))
        await _call("save_eval_cases", {"workflow": "orch_posts", "golden_set": made["id"],
                                        "cases": [{"input": "second"}]})
        assert whole == [(made["id"], ["first", "second"])]
