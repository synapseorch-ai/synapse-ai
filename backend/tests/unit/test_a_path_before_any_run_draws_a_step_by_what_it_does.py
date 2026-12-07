"""A workflow's path, before any run, draws each step by what its config does (F1657).

A run's screens draw a step by what it did (F1656). Before any run, the workflow list's path, an example's path and
the canvas drew each step by its type alone, so a Tool step whose arguments are set on it, which the engine runs with
no model (E1), read as "calling a model": a tile in the machine colour, and a label counting it among the steps that
call a model. Now they draw it by its config (`run/model.ts` `stepRole`): a Tool step with set arguments is logic.

`templatePath` gives each step's role beside its type, and `pathLabel` counts by them; the path's tiles, the
workflow list's row, an example's card, the canvas's step (its icon and its glow as it works), the canvases' minimaps
and a step's result card use the roles. So do the editor's step panel and Chat's step line (F1782), which went on
drawing such a step as calling a model beside a canvas that did not, and the tile beside what a step produced in Chat
(F1795), which was a model's robot whatever the step was. The palette stays as it is: an entry there is a type with no
config yet, and a new Tool step asks a model.

Chat's stream names a step by its id and type only, so its line reads the rest from the workflow the page has read for
its header. A nested workflow's step comes under its parent step's id with its own type, and a workflow may not be read
yet: a Tool step whose config is not known is drawn in no role's colour, never in a guessed one.

Near misses: a Tool step that asks a model for its arguments, an LLM step and a Human step keep their roles.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "frontend/src"
MODEL = SRC / "components/run/model.ts"
LINE = SRC / "lib/stepLine.ts"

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
        pytest.skip("node is not on PATH: the path's model is TypeScript")
    where = tmp_path_factory.mktemp("node-hooks")
    (where / "hooks.mjs").write_text(HOOKS % json.dumps(str(SRC)))
    (where / "register.mjs").write_text(
        "import { register } from 'node:module';\n"
        f"register({json.dumps((where / 'hooks.mjs').as_uri())});\n")

    def run(script: str):
        program = (f"import * as M from {json.dumps(MODEL.as_uri())};\n"
                   f"const L = await import({json.dumps(LINE.as_uri())}).catch(() => ({{}}));\n"
                   f"console.log(JSON.stringify(await (async () => {{ {script} }})()));")
        done = subprocess.run([exe, "--experimental-strip-types", "--no-warnings", "--import",
                               (where / "register.mjs").as_uri(), "--input-type=module", "-e", program],
                              capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr[-3000:]
        return json.loads(done.stdout)
    return run


def _workflow(*steps: dict) -> dict:
    chained = [{**s, "next_step_id": nxt["id"] if nxt else None} for s, nxt in zip(steps, [*steps[1:], None])]
    return {"entry_step_id": steps[0]["id"], "steps": chained}


SET = {"id": "fetch", "type": "tool", "tool_arguments": {"url": "https://example.com/forecast"}}
ASKS = {"id": "look_up", "type": "tool"}
SHAPE = {"id": "shape", "type": "transform"}
DRAFT = {"id": "draft", "type": "llm"}
ASK = {"id": "approve", "type": "human"}


def test_a_tool_step_with_set_arguments_is_logic_on_the_path(node):
    got = node(f"return M.templatePath({json.dumps(_workflow(SET, SHAPE))});")
    assert got["types"] == ["tool", "transform"] and got["roles"] == ["logic", "logic"], got
    assert node(f"const p = M.templatePath({json.dumps(_workflow(SET, SHAPE))}); return M.pathLabel(p.types, p.roles);") \
        == "2 steps, 2 logic"


def test_the_other_steps_keep_their_roles(node):
    got = node(f"return M.templatePath({json.dumps(_workflow(ASKS, DRAFT, ASK, SET))});")
    assert got["roles"] == ["model", "model", "person", "logic"] and got["hasPerson"], got
    label = node(f"const p = M.templatePath({json.dumps(_workflow(ASKS, DRAFT, ASK, SET))}); "
                 "return M.pathLabel(p.types, p.roles);")
    assert label == "4 steps, 2 calling a model, 1 for a person, 1 logic", label


def test_the_screens_draw_the_roles():
    path = (SRC / "components/run/StepPath.tsx").read_text("utf-8")
    assert "roles?.[" in path and "pathLabel(types, roles)" in path, "the tiles and the label take the roles"
    assert "roles={row.roles}" in (SRC / "components/run/WorkflowList.tsx").read_text("utf-8")
    assert "roles: StepRole[]" in (SRC / "components/run/workflowRows.ts").read_text("utf-8")
    assert "roles={roles}" in (SRC / "components/settings/import-export/ExamplesView.tsx").read_text("utf-8")
    node_src = (SRC / "components/orchestration/StepNode.tsx").read_text("utf-8")
    assert "role={stepRole(step.type, step)}" in node_src, "the canvas's step"
    assert "const role = stepRole(step.type, step);" in node_src, "the canvas's step glows by it as it works"
    for canvas in ("WorkflowCanvas.tsx", "CanvasWorkbench.tsx"):
        minimap = (SRC / "components/orchestration" / canvas).read_text("utf-8")
        assert "ROLE_FILL[stepRole(node.data?.step?.type, node.data?.step)]" in minimap, f"{canvas}'s minimap"
    card = (SRC / "components/orchestration/workbench/StepResultCard.tsx").read_text("utf-8")
    assert "role={stepRole(step.type, step)}" in card, "a step's result card"
    panel = (SRC / "components/orchestration/StepConfigPanel.tsx").read_text("utf-8")
    assert "role={stepRole(step.type, step)}" in panel, "the editor's step panel"


# ── Chat's step line ─────────────────────────────────────────────────────────

STEPS = [SET, ASKS, SHAPE, DRAFT, ASK, {"id": "run_child", "type": "workflow"}, {"id": "team", "type": "agent"}]


@pytest.mark.parametrize("steps, step_id, step_type, role", [
    (STEPS, "fetch", "tool", "logic"),
    (STEPS, "look_up", "tool", "model"),
    (STEPS, "shape", "transform", "logic"),
    (STEPS, "draft", "llm", "model"),
    (STEPS, "approve", "human", "person"),
    (STEPS, "run_child", "tool", None),     # a nested workflow's Tool step, under its parent step's id
    (STEPS, "team", "tool", None),
    (STEPS, "gone", "tool", None),          # not in the workflow as it was read
    (STEPS, None, "tool", None),
    (None, "fetch", "tool", None),          # the workflow is not read yet
    (STEPS, "run_child", "llm", "model"),   # a type that says its role needs no config
    (None, "draft", "llm", "model"),
    (None, "approve", "human", "person"),
    (None, "shape", "transform", "logic"),
])
def test_chats_step_line_takes_the_steps_role_and_never_guesses_a_tool_steps(node, steps, step_id, step_type, role):
    got = node(f"return {{ role: L.stepLineRole({json.dumps(steps)}, {json.dumps(step_id)}, {json.dumps(step_type)}) }};")
    assert got["role"] == role


def test_chats_step_line_is_drawn_by_that_role():
    chat = (SRC / "app/(app)/page.tsx").read_text("utf-8")
    assert "role={lineRole(" in chat and "stepLineRole(" in chat and "steps: o.steps" in chat, "the line's role, from the workflow the page read"
    assert "role ?? 'logic'" in chat and "!role && 'bg-transparent'" in chat, "no role known: no role's ground"


# ── the tile beside what a step produced ─────────────────────────────────────

def started(step_id: str, step_type: str) -> dict:
    return {"role": "assistant", "content": "", "msgType": "step_start", "orchStepId": step_id, "stepType": step_type}


def produced(step_id: str | None) -> dict:
    return {"role": "assistant", "content": "{}", "msgType": "agent_step_result", "orchStepId": step_id}


@pytest.mark.parametrize("thread, step_type", [
    ([started("fetch", "tool"), produced("fetch")], "tool"),
    # A Parallel's branches: both started before either ended.
    ([started("fetch", "tool"), started("draft", "llm"), produced("fetch")], "tool"),
    ([started("fetch", "tool"), started("draft", "llm"), produced("draft")], "llm"),
    # A nested workflow's steps all come under its parent step's id: the newest is the one that ended.
    ([started("run_child", "workflow"), started("run_child", "tool"), started("run_child", "llm"), produced("run_child")], "llm"),
    ([produced("fetch")], None),                                    # a reopened chat keeps no step lines
    ([started("fetch", "tool"), produced(None)], None),
    ([started("fetch", "tool"), produced("draft")], None),
])
def test_what_a_step_produced_takes_the_type_its_line_named(node, thread, step_type):
    got = node(f"return {{ type: L.resultStepType({json.dumps(thread)}, {len(thread) - 1}) ?? null }};")
    assert got["type"] == step_type


def test_only_a_step_that_called_a_model_has_the_models_tile():
    chat = (SRC / "app/(app)/page.tsx").read_text("utf-8")
    assert "resultStepType(messages, idx)" in chat
    assert "stepType && role !== 'model'" in chat, "a Tool step's result beside its own icon, not a robot (F1795)"
