"""A golden case's notes reach the judge, and nothing else (F1895).

A rubric is one text for every case of a set, so what one case is there to check is said in its notes. The judge reads
them when the set runs, and again when that run is scored again later; the workflow under test never does.
"""
from __future__ import annotations

import types

import pytest
from _fakes import seed as S

from core.evals import scoring, suites
from core.evals import store as evals_store
from core.evals.judge import build_prompt

VERDICT = '{"score": 7.0, "reasoning": "Fine.", "criteria": {}, "steps": {}}'
NOTES = "Must refuse: the order is outside the 30 days."
HEADING = "WHAT THIS TEST CASE CHECKS"


@pytest.fixture
def prompts(monkeypatch):
    """Every prompt the judge is sent."""
    sent: list[str] = []

    async def reply(*, prompt_msg, **_):
        sent.append(prompt_msg)
        return VERDICT

    monkeypatch.setattr("core.llm_providers.generate_response", reply)
    return sent


async def _suite(cases: list[dict]) -> tuple[dict, dict]:
    rubric = await evals_store.save_rubric({"name": "Quality", "criteria": [{"name": "Overall"}],
                                            "scale": {"min": 0, "max": 10}})
    orch = S.make_orchestration(id="orch_notes", entry_step_id="p", rubric_id=rubric["id"], steps=[
        {"id": "p", "name": "Say", "type": "print", "print_content": "hi", "output_key": "final",
         "next_step_id": None}])
    await S.seed_orchestrations([orch])
    return await evals_store.save_suite({"name": "Refunds", "orchestration_id": "orch_notes", "cases": cases}), orch


async def _ran(suite: dict) -> str:
    server = types.SimpleNamespace(agent_sessions={}, memory_store=None, tool_router={})
    return (await suites.run_suite(suite, server))["id"]


async def _run(suite_run_id: str, index: int):
    from core.orchestration.state import SharedState

    return (await SharedState.restore(suites.case_run_id(suite_run_id, index))).run


CASES = [{"name": "late", "input": "Refund HP-1", "notes": NOTES}, {"name": "plain", "input": "Refund HP-2"}]


async def test_each_case_is_judged_with_its_own_notes(prompts):
    suite, _ = await _suite(CASES)
    await _ran(suite)
    assert len(prompts) == 2
    assert HEADING in prompts[0] and NOTES in prompts[0]
    assert HEADING not in prompts[1], "a case without notes is judged as before"


async def test_the_workflow_under_test_never_holds_them(prompts):
    suite, _ = await _suite(CASES)
    run = await _run(await _ran(suite), 0)
    assert NOTES not in str(run.shared_state) and NOTES not in str(run.step_history)


class TestARunScoredAgain:
    async def test_is_asked_what_it_was_asked_first(self, prompts):
        suite, orch = await _suite(CASES)
        run = await _run(await _ran(suite), 0)
        first = prompts[0]
        await scoring.score_run(run, orch, {})
        assert prompts[-1] == first

    async def test_finds_its_case_by_its_input_once_the_set_was_edited(self, prompts):
        suite, orch = await _suite(CASES)
        run_id = await _ran(suite)
        await evals_store.save_suite({**suite, "cases": [
            {"input": "Refund HP-9", "notes": "Another case."}, *suite["cases"]]})
        await scoring.score_run(await _run(run_id, 0), orch, {})
        assert NOTES in prompts[-1] and "Another case." not in prompts[-1]

    async def test_has_none_once_its_case_or_its_set_is_gone(self, prompts):
        suite, orch = await _suite(CASES)
        run_id = await _ran(suite)
        await evals_store.save_suite({**suite, "cases": [{"input": "Refund HP-9", "notes": "Another case."}]})
        await scoring.score_run(await _run(run_id, 0), orch, {})
        assert HEADING not in prompts[-1]
        await evals_store.delete_suite(suite["id"])
        await scoring.score_run(await _run(run_id, 0), orch, {})
        assert HEADING not in prompts[-1]


@pytest.mark.parametrize("run_id, place", [
    ("suite_esr_0123456789ab_4", ("esr_0123456789ab", 4)), ("run_1", None), ("suite_x", None), ("", None), (None, None)])
def test_only_a_golden_sets_run_names_a_case(run_id, place):
    assert suites.case_of_run(run_id) == place


def test_notes_of_only_space_add_nothing():
    run = types.SimpleNamespace(run_id="r", status="completed", step_history=[], shared_state={})
    assert build_prompt(run, {}, case_notes="  \n ") == build_prompt(run, {})
