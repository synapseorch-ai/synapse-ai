"""An open run says what it has spent so far, on every screen that states its cost — F1775.

A run's own tokens and model cost are summed once, at its end. A run still open (running, waiting on a person, or
queued) carried 0 until then, and the screens said a bare "$0" over model calls already made:
  - the run page's header read "0 tokens · $0 model cost" while an agent step was working and had called its model,
    and while a team step's lead and members were working: a step still working has no history entry, so the page's
    sum of its steps' spend (F961) had nothing, and it fell back to the run's own 0 without saying "so far";
  - Home's Active now said "$0" for a run waiting at a Human step after its team step had spent.

The reads now give an open run what its calls have spent so far (the routes' half is
`tests/api_app/test_an_open_run_says_what_it_has_spent_routes.py`). These hold the screens' half:
  - the run page's header says an open run's figures "so far", with or without its steps' spend;
  - one rule says a run's cost on a list, a row or a card: an open run's figure is marked "so far", a finished
    run's is said as its end wrote it, and a figure nobody knows or prices is never "so far";
  - every screen that states a run's cost says it through that rule (Home's Active now and Recent runs, the Runs
    list, a workflow's last run, the Logs tab, a run's nested runs, the timeline's nested row, the Scale screen);
  - the CLI's run list says the same.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend/src"
MODEL = SRC / "components/run/model.ts"

#: Node resolves the app's `@/` imports to `frontend/src`, and a relative import without its extension to the `.ts`
#: beside it, as the bundler does: what the module imports at run time is what is tested.
HOOKS = r"""
import { existsSync } from 'node:fs';
import { dirname, resolve as join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
const SRC = %s;
export async function resolve(specifier, context, next) {
  let base = null;
  if (specifier.startsWith('@/')) base = join(SRC, specifier.slice(2));
  else if (specifier.startsWith('.') && context.parentURL && !/\.[cm]?[jt]sx?$/.test(specifier))
    base = join(dirname(fileURLToPath(context.parentURL)), specifier);
  if (base) for (const ext of ['.ts', '.tsx', '/index.ts']) {
    if (existsSync(base + ext)) return next(pathToFileURL(base + ext).href, context);
  }
  return next(specifier, context);
}
"""


@pytest.fixture(scope="module")
def node(tmp_path_factory):
    exe = shutil.which("node")
    if exe is None:
        pytest.skip("node is not on PATH: the run screens' model is TypeScript")
    where = tmp_path_factory.mktemp("node-hooks")
    (where / "hooks.mjs").write_text(HOOKS % json.dumps(str(SRC)))
    (where / "register.mjs").write_text(
        "import { register } from 'node:module';\n"
        f"register({json.dumps((where / 'hooks.mjs').as_uri())});\n")

    def run(script: str):
        program = (f"import * as M from {json.dumps(MODEL.as_uri())};\n"
                   f"console.log(JSON.stringify(await (async () => {{ {script} }})()));")
        done = subprocess.run([exe, "--experimental-strip-types", "--no-warnings", "--import",
                               (where / "register.mjs").as_uri(), "--input-type=module", "-e", program],
                              capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr[-3000:]
        return json.loads(done.stdout)
    return run


def totals(node, run: dict) -> dict:
    return node(f"return M.runTotals({json.dumps(run)});")


# ── the run page's header ────────────────────────────────────────────────────

class TestTheRunPagesHeader:
    def test_a_step_still_working_is_said_so_far_from_the_runs_own_figures(self, node):
        # The sales desk's first step is working and has called its model twice; it has no history entry yet,
        # so the record carries no step spend, only the run's figures as the read gives them.
        run = {"status": "running", "tokens": 4210, "costUsd": 0.0031, "stepUsage": {}}
        assert totals(node, run) == {"tokens": 4210, "costUsd": 0.0031, "soFar": True}

    def test_a_run_waiting_on_a_person_says_its_spend_so_far(self, node):
        run = {"status": "paused", "tokens": 98450, "costUsd": 0.00624}
        assert totals(node, run) == {"tokens": 98450, "costUsd": 0.00624, "soFar": True}

    def test_a_queued_run_that_has_called_nothing_says_nothing_spent_so_far(self, node):
        assert totals(node, {"status": "queued", "tokens": 0, "costUsd": 0}) == {"tokens": 0, "costUsd": 0, "soFar": True}

    def test_its_steps_spend_and_its_own_are_never_less_than_either(self, node):
        run = {"status": "running", "tokens": 900, "costUsd": 0.002,
               "stepUsage": {"triage": {"turns": 1, "models": [], "tools": [], "tokens": 600, "cost_usd": 0.001,
                                        "context_peak_chars": 0, "latency_seconds": 0}}}
        assert totals(node, run) == {"tokens": 900, "costUsd": 0.002, "soFar": True}

    @pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
    def test_a_finished_run_says_what_its_end_wrote(self, node, status):
        run = {"status": status, "tokens": 57194, "costUsd": 0.00290091,
               "stepUsage": {"draft": {"turns": 7, "models": [], "tools": [], "tokens": 57194, "cost_usd": 0.002901,
                                       "context_peak_chars": 0, "latency_seconds": 0}}}
        assert totals(node, run) == {"tokens": 57194, "costUsd": 0.00290091, "soFar": False}

    def test_a_record_with_no_figure_is_not_said_so_far(self, node):
        assert totals(node, {"status": "running", "tokens": None, "costUsd": None})["soFar"] is False

    def test_the_header_says_so_far_after_both_figures(self):
        detail = (SRC / "components/run/RunDetail.tsx").read_text()
        assert "tokens{totals.soFar ? ' so far' : ''}" in detail
        assert "model cost{totals.soFar ? ' so far' : ''}" in detail


# ── one rule for a run's cost on a list, a row or a card ─────────────────────

class TestOneRuleSaysARunsCost:
    @pytest.mark.parametrize("status", ["running", "paused", "queued"])
    def test_an_open_runs_figure_is_marked_so_far(self, node, status):
        assert node(f"return M.runCost({{ status: {json.dumps(status)}, costUsd: 0.00624 }});") == \
            {"text": "$0.0062", "soFar": True}

    def test_an_open_run_that_has_called_nothing_is_nothing_so_far(self, node):
        assert node("return M.runCost({ status: 'running', costUsd: 0 });") == {"text": "$0", "soFar": True}

    @pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
    def test_a_finished_runs_figure_is_said_as_its_end_wrote_it(self, node, status):
        assert node(f"return M.runCost({{ status: {json.dumps(status)}, costUsd: 0.0029 }});") == \
            {"text": "$0.0029", "soFar": False}

    @pytest.mark.parametrize("cost", ["null", "undefined"])
    def test_a_figure_nobody_knows_or_prices_is_never_so_far(self, node, cost):
        assert node(f"return M.runCost({{ status: 'running', costUsd: {cost} }});") == {"text": "—", "soFar": False}

    def test_the_mark_reads_so_far_beside_or_under_the_figure(self):
        shown = (SRC / "components/run/RunCost.tsx").read_text()
        assert "runCost(run)" in shown
        assert ">so far</span>" in shown and "{text} so far" in shown


#: Every screen that states a run's cost, and the file it is in.
SURFACES = {
    "Home's Active now and Recent runs": "components/run/RecentRuns.tsx",
    "the Runs list": "components/run/RunList.tsx",
    "a workflow's last run": "components/run/WorkflowList.tsx",
    "the Logs tab": "components/run/LogList.tsx",
    "a run's nested runs": "components/run/NestedRuns.tsx",
    "the timeline's nested row": "components/run/RunTimeline.tsx",
}

#: A run's cost said as a bare figure: `money(row.costUsd)`, `usd(run.total_cost_usd)`, … The run page's header says
#: its own through `runTotals` (`totals.costUsd`), which marks it.
BARE = re.compile(r"\b(?:money|usd)\(\s*(?!totals\b)[\w.?]*?\.(?:costUsd|total_cost_usd)\b[^)]*\)")


class TestEveryScreenSaysItSo:
    @pytest.mark.parametrize("where", list(SURFACES))
    def test_the_screen_says_a_runs_cost_through_the_rule(self, where):
        text = (SRC / SURFACES[where]).read_text()
        assert "<RunCost" in text, f"{where} says a run's cost without the rule"

    def test_no_screen_says_a_runs_cost_as_a_bare_figure(self):
        bare = []
        for path in sorted(SRC.rglob("*.tsx")):
            text = path.read_text()
            for m in BARE.finditer(text):
                # The Scale screen's figures are followed by their mark.
                if text[m.end():m.end() + 24].lstrip("}{ ").startswith("soFar("):
                    continue
                bare.append(f"{path.relative_to(SRC)}: {m.group(0)}")
        assert bare == [], bare

    def test_the_scale_screen_marks_an_open_runs_figures(self):
        scale = (SRC / "components/settings/ScaleTab.tsx").read_text()
        said = re.findall(r"usd\((?:run|searchRunDetail)\.total_cost_usd\)\}?\{?soFar\(", scale)
        assert len(said) == 3, said
        assert "isLive(run.status) ? ' so far' : ''" in scale


# ── the CLI ──────────────────────────────────────────────────────────────────

class TestTheCliSaysItSo:
    @pytest.mark.parametrize("status", ["running", "paused", "queued"])
    def test_an_open_runs_cost_is_said_so_far(self, status):
        from synapse.client.commands import _run_cost
        assert _run_cost({"status": status, "total_cost_usd": 0.00624}) == "$0.0062 so far"

    def test_a_finished_runs_cost_is_said_as_written(self):
        from synapse.client.commands import _run_cost
        assert _run_cost({"status": "completed", "total_cost_usd": 0.0029}) == "$0.0029"
        assert _run_cost({"status": "running", "total_cost_usd": None}) == ""
