"""A new person's first minute is an example that truly runs (F1800).

Before a workspace's first finished run, Home showed a guided tour over the page, then the buttons for developer tools,
and the prompts to start from came on a phone's third screen. Now the examples are right under the box: one press runs
a real workflow on made-up data and shows its result there, and the tour waits until a run has finished.

These hold:
  - every example is one workflow, "Office helper", so trying them all takes one of a small plan's few workflows;
  - the engine accepts that workflow as it stands, and it can send or change nothing: no step but a decision and a
    model call;
  - a list of runs that was not read is never "nothing has finished here", and nor is a full page of failed ones;
  - a run read while it goes on, at its end, and after a failure says which it is.

`examples.ts` runs in node with its types stripped, as Home's reads are tested (F1612).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "frontend/src/components/starters/examples.ts"
DASHBOARD = ROOT / "frontend/src/components/app/Dashboard.tsx"


def _node(script: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH: the examples are TypeScript")
    run = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e",
                          f"import * as E from {json.dumps(str(EXAMPLES))};\n{script}"],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    return json.loads(run.stdout.strip().splitlines()[-1])


class TestTheWorkflow:
    def test_every_example_is_a_job_the_one_workflow_does(self):
        out = _node("console.log(JSON.stringify({ examples: E.EXAMPLES, flow: E.OFFICE_HELPER }))")
        decide = next(s for s in out["flow"]["steps"] if s["type"] == "evaluator")
        assert out["flow"]["entry_step_id"] == decide["id"]
        assert 3 <= len(out["examples"]) <= 4
        assert len({e["id"] for e in out["examples"]}) == len(out["examples"])
        assert {e["route"] for e in out["examples"]} == set(decide["route_map"]), "a job with no example, or the reverse"
        assert decide["fallback_route"] in decide["route_map"]
        for e in out["examples"]:
            assert e["title"] and e["line"] and len(e["input"]) < 700, f"{e['id']}: a phone shows what came in, whole"

    def test_the_engine_takes_it_and_it_can_send_nothing(self):
        from core.models_orchestration import OrchestrationIn
        from core.orchestration.save_rules import agent_ids, refusal

        flow = _node("console.log(JSON.stringify(E.OFFICE_HELPER))")
        read = OrchestrationIn.model_validate(flow)
        assert {s.type.value for s in read.steps} == {"evaluator", "llm"}, "an example calls no tool and no app"
        assert not agent_ids(flow), "a new workspace has no agent for it"
        assert refusal(flow, {}) is None
        assert read.result_key and all(s.output_key == read.result_key for s in read.steps if s.type.value == "llm")
        assert not any(s.model for s in read.steps), "it runs on the workspace's own model"
        places = {(s.position_x, s.position_y) for s in read.steps}
        assert len(places) == len(read.steps), "two steps open on top of each other on the canvas"

    def test_the_sample_data_is_made_up(self):
        for e in _node("console.log(JSON.stringify(E.EXAMPLES))"):
            assert not re.search(r"@(?!example\.com)|https?://|\+?\d{3}[ -]\d{3}", e["input"]), e["id"]

    def test_a_copy_already_here_is_the_one_run(self):
        out = _node("""
const made = { id: 'orch_made', name: 'Renamed by its person', example: E.OFFICE_HELPER.example };
console.log(JSON.stringify({
  found: E.helperIn([{ id: 'other', name: 'Office helper' }, made])?.id ?? null,
  byId: E.helperIn([{ id: E.OFFICE_HELPER.id, name: 'x' }])?.id ?? null,
  none: E.helperIn([{ id: 'other', name: 'Office helper' }]) ?? null,
}))""")
        assert out == {"found": "orch_made", "byId": "example_office_helper", "none": None}


class TestHasARunFinished:
    @pytest.mark.parametrize(("runs", "want"), [
        ("null", None),
        ("[]", False),
        ("[{status: 'failed'}, {status: 'running'}, {status: 'paused'}]", False),
        ("[{status: 'failed'}, {status: 'completed'}]", True),
        ("[{status: 'failed'}, {status: 'failed'}, {status: 'failed'}, {status: 'cancelled'}]", True),
    ])
    def test_only_a_read_list_says_none_has(self, runs, want):
        assert _node(f"console.log(JSON.stringify(E.hasFinishedRun({runs}, 4)))") is want


class TestWhereARunStands:
    @pytest.mark.parametrize(("run", "want"), [
        ("null", "running"),
        ("{status: 'queued'}", "running"),
        ("{status: 'running'}", "running"),
        ("{status: 'completed'}", "done"),
        ("{status: 'failed'}", "stopped"),
        ("{status: 'cancelled'}", "stopped"),
        ("{status: 'paused', waitingForHuman: true}", "waiting"),
    ])
    def test_it_is_one_of_four(self, run, want):
        assert _node(f"console.log(JSON.stringify(E.standing({run})))") == want


def test_home_puts_the_examples_under_the_box_and_the_developer_buttons_after_getting_started():
    """Until a run has finished. Read from the page's source, in the order it draws."""
    src = DASHBOARD.read_text("utf-8")
    body = src[src.index("return (\n        <AppScreen"):]
    assert body.index("<AskLine") < body.index("<TryExamples") < body.index("<GettingStarted")
    assert len(re.findall(r"\{connectCard\}", body)) == 2, "one place until a run has finished, one after"
    assert body.index("{firstMinute && connectCard}") > body.index("<GettingStarted")
    assert re.search(r"useTourHold\([^)]*ran[^)]*,", src), "Home's tour waits for a finished run"
