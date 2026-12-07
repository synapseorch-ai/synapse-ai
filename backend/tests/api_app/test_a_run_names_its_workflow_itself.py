"""A run says which workflow it ran, whatever else the page has read so far (F1784).

Home, Runs and the Waiting on you drawer took a run's workflow name from the workspace's list of workflows, a second
read. Until that list answered, or when it could not be read, every run on the page was named "Deleted workflow": words
for a workflow that is gone, said of one that is there. In the drawer, the runs past the first few are drawn without
their record, so they were named that for as long as they waited.

These hold:
  - the runs list and a run's own read carry their workflow's name, and `null` once the workflow is deleted;
  - a name the page already has wins (a rename not yet saved, say), then the run's own, and only a run whose workflow
    is gone has none;
  - the drawer names a run it has no record of by its notification, never as deleted.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from core.models_orchestration import OrchestrationRun
from core.orchestration.state import SharedState

FRONTEND = Path(__file__).resolve().parents[3] / "frontend/src"
SUMMARY = FRONTEND / "components/runs/summary.ts"


async def _ran(run_id: str, orchestration_id: str) -> None:
    await SharedState(OrchestrationRun(run_id=run_id, orchestration_id=orchestration_id, status="completed",
                                       shared_state={})).checkpoint()


async def _workflow(client, orch_id: str, name: str) -> None:
    saved = await client.post("/api/orchestrations", json={
        "id": orch_id, "name": name, "entry_step_id": "end",
        "steps": [{"id": "end", "name": "End", "type": "end"}]})
    assert saved.status_code == 200, saved.text


async def _listed(client, run_id: str) -> dict:
    rows = (await client.get("/api/orchestrations/runs", params={"limit": 200})).json()
    return next(r for r in rows if r["run_id"] == run_id)


class TestTheServerNamesIt:
    async def test_the_list_and_the_run_carry_the_name(self, client):
        await _workflow(client, "orch_names_itself", "Harbor order desk")
        await _ran("run_names_itself", "orch_names_itself")
        assert (await _listed(client, "run_names_itself"))["orchestration_name"] == "Harbor order desk"
        own = (await client.get("/api/orchestrations/runs/run_names_itself")).json()
        assert own["orchestration_name"] == "Harbor order desk"

    async def test_a_renamed_workflows_runs_take_its_new_name(self, client):
        await _workflow(client, "orch_renamed_since", "Harbor enquiries")
        await _ran("run_renamed_since", "orch_renamed_since")
        await _workflow(client, "orch_renamed_since", "Pine enquiries")
        assert (await _listed(client, "run_renamed_since"))["orchestration_name"] == "Pine enquiries"

    async def test_a_deleted_workflows_run_has_no_name(self, client):
        await _workflow(client, "orch_deleted_since", "Harbor newsletter")
        await _ran("run_deleted_since", "orch_deleted_since")
        assert (await client.delete("/api/orchestrations/orch_deleted_since")).status_code == 200
        assert (await _listed(client, "run_deleted_since"))["orchestration_name"] is None
        own = (await client.get("/api/orchestrations/runs/run_deleted_since")).json()
        assert own["orchestration_name"] is None


def _name(listed: str, own: str) -> object:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH: the rule is TypeScript")
    run = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e",
                          f"import * as S from {json.dumps(str(SUMMARY))};\n"
                          f"console.log(JSON.stringify(S.workflowNameOf({listed}, {own})));"],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    return json.loads(run.stdout.strip().splitlines()[-1])


class TestTheScreensSayIt:
    @pytest.mark.parametrize("listed, own, want", [
        ("undefined", "{ orchestration_name: 'Harbor order desk' }", "Harbor order desk"),   # the list not read yet
        ("{ name: 'Renamed, not saved' }", "{ orchestration_name: 'Harbor order desk' }", "Renamed, not saved"),
        ("null", "{ orchestration_name: null }", None),                                      # deleted
        ("null", "null", None),
    ])
    def test_the_rule(self, listed, own, want):
        assert _name(listed, own) == want

    def test_every_run_a_screen_draws_is_named_by_the_rule(self):
        host = (FRONTEND / "lib/runHost.tsx").read_text()
        for made in ("export function ossRunRow", "export function ossRunRecord"):
            body = host[host.index(made):]
            body = body[:body.index("\n}\n")]
            assert "workflowName: workflowNameOf(" in body, made
        assert "workflowName: workflowNameOf(" in (FRONTEND / "components/app/Dashboard.tsx").read_text()

    def test_the_drawer_names_a_run_it_has_not_read_by_its_notification(self):
        drawer = (FRONTEND / "components/app/WaitingOnYou.tsx").read_text()
        assert "workflowName: data ? workflowNameOf(workflow, data) : n.title," in drawer
