"""A waiting run's read names which words of its question the run filled in (F1828).

The run page, Home's Needs you, the Waiting drawer and Synapse AI's card read a waiting run from
`GET /api/orchestrations/runs/{id}`, and draw a value the run filled into the question as written, the author's words
as Markdown. The read says which is which as `human_prompt_parts`, read again from the run as stored: its definition,
its state and the workspace's variables (`pauses.asked_parts`), so a run that paused before the parts existed is read
with them too. Joined, they are `human_prompt` exactly; when the question read again is not the one the run recorded,
or nothing was filled in, there are none and the page draws `human_prompt` as before. v1's and MCP's reads of a waiting
run keep their shape: they carry the question's words, as every channel and email does.
"""
from __future__ import annotations

from core.models_orchestration import OrchestrationRun
from core.orchestration.state import SharedState

DRAFT = "**Subject: Harbor & Pine weekly**\n\nWe welcomed **1 new office**.\n\nWarmly,\nThe Harbor & Pine team"
LEAD = "Tone: warm. **Review** it:\n\n"
ASK = "Tone: {{ global.tone }}. **Review** it:\n\n{{ state.draft }}"


def _steps(prompt: str = ASK) -> list[dict]:
    return [{"id": "review", "name": "Review", "type": "human", "human_prompt": prompt,
             "human_fields": [{"name": "approved", "type": "boolean", "label": "Send it?"}],
             "output_key": "review", "next_step_id": None}]


async def _waiting(seed_orchestration, orch_id: str, run_id: str) -> dict:
    from core import variables
    from core.models_orchestration import Orchestration
    from core.orchestration.engine import OrchestrationEngine

    await variables.save({"tone": "warm"})
    orch = await seed_orchestration(id=orch_id, entry_step_id="review", state_schema={}, steps=_steps())
    events = [e async for e in OrchestrationEngine(Orchestration.model_validate(orch), None).run(
        initial_input="go", run_id=run_id, initial_state={"draft": DRAFT})]
    assert events[-1]["type"] == "human_input_required"
    return orch


class TestTheReadNamesTheValues:
    async def test_a_waiting_run(self, client, seed_orchestration):
        await _waiting(seed_orchestration, "orch_f1828_route", "run_f1828_route")
        run = (await client.get("/api/orchestrations/runs/run_f1828_route")).json()
        assert run["human_prompt"] == LEAD + DRAFT
        assert run["human_prompt_parts"] == [{"text": "Tone: "}, {"text": "warm", "filled": True},
                                             {"text": ". **Review** it:\n\n"}, {"text": DRAFT, "filled": True}]
        assert "".join(p["text"] for p in run["human_prompt_parts"]) == run["human_prompt"]

    async def test_a_run_that_paused_before_the_parts_existed(self, client, seed_orchestration):
        """Written to the store as an older build wrote it: its definition, its state and its question's words."""
        from core import variables

        await variables.save({"tone": "warm"})
        orch = await seed_orchestration(id="orch_f1828_older", entry_step_id="review", state_schema={},
                                        steps=_steps())
        older = OrchestrationRun(
            run_id="run_f1828_older", orchestration_id=orch["id"], status="paused", waiting_for_human=True,
            human_prompt=LEAD + DRAFT, human_fields=_steps()[0]["human_fields"], current_step_id="review",
            shared_state={"user_input": "go", "draft": DRAFT},
            step_history=[{"step_id": "review", "step_name": "Review", "status": "paused",
                           "started_at": "2026-12-04T16:00:00Z"}])
        older.keep_definition(orch)
        await SharedState(older).checkpoint()
        run = (await client.get("/api/orchestrations/runs/run_f1828_older")).json()
        assert [p["text"] for p in run["human_prompt_parts"] if p.get("filled")] == ["warm", DRAFT]

    async def test_a_question_that_reads_differently_now_has_none(self, client, seed_orchestration):
        from core import variables

        await _waiting(seed_orchestration, "orch_f1828_moved", "run_f1828_moved")
        await variables.save({"tone": "brisk"})
        run = (await client.get("/api/orchestrations/runs/run_f1828_moved")).json()
        assert run["human_prompt"] == LEAD + DRAFT, "the question it asked"
        assert "human_prompt_parts" not in run

    async def test_a_question_with_nothing_filled_in_has_none(self, client, seed_orchestration):
        from core.models_orchestration import Orchestration
        from core.orchestration.engine import OrchestrationEngine

        orch = await seed_orchestration(id="orch_f1828_words", entry_step_id="review", state_schema={},
                                        steps=_steps("Send the **draft**?"))
        [e async for e in OrchestrationEngine(Orchestration.model_validate(orch), None).run(
            initial_input="go", run_id="run_f1828_words")]
        run = (await client.get("/api/orchestrations/runs/run_f1828_words")).json()
        assert run["human_prompt"] == "Send the **draft**?" and "human_prompt_parts" not in run


class TestTheOtherDoorsKeepTheirShape:
    async def test_v1_and_mcp_read_the_question_as_words(self, client, seed_orchestration):
        from core.orchestration.run_view import read_run

        await _waiting(seed_orchestration, "orch_f1828_v1", "run_f1828_v1")
        asked = (await read_run("run_f1828_v1"))["human_input_required"]
        assert set(asked) == {"step_id", "prompt", "fields"} and asked["prompt"] == LEAD + DRAFT
