"""A workflow step inside a for-each loop is handed the loop's item, and a plan whose prompt reads a key nothing writes
is sent back before it is shown (F1872).

A plan looped over a board's leads and handed each one to an inner workflow with `{{ state.item }}`. The engine writes
a for-each loop's item to `loop_item`, so the inner run got an empty input, its first step's search had no query, and
the run failed. No check saw it:

* a workflow step's text, which becomes the inner run's input, was not counted as a read, so neither the "reads empty"
  warning (U74) nor F767's item-first rule looked at it;
* a prompt's read of a key no step writes is only a warning, which is right for a workflow a run's caller may seed
  through the API's `initial_state` (F434), and wrong for a plan Synapse AI writes itself, where nothing seeds it.

Now a workflow step's text is a read, a for-each loop's workflow step leads with its item as a model step does, and a
plan's prompt that reads a key no step writes and the state schema does not declare is sent back, naming the loop's
item when the step runs in one. A saved workflow keeps the warning, and a declared key is never sent back.
"""
from __future__ import annotations

from core.builder_tools import _validate_orchestration
from core.native_builder import objects as O
from core.native_builder.compile import compile_plan
from core.orchestration.branch_keys import never_written_reads
from core.orchestration.state_reads import prompt_reads

LEADS = {"id": "list_leads", "type": "llm", "name": "List leads", "does": "Lists the open leads",
         "prompt": "List the leads in {{ state.user_input }}.",
         "config": {"output_fields": [{"name": "leads", "type": "list", "description": "The open leads"}]},
         "next": "each"}
INNER = {"title": "Follow up one lead", "does": "Drafts one lead's follow-up",
         "steps": [{"id": "draft", "type": "llm", "name": "Draft", "does": "Drafts the follow-up",
                    "prompt": "Draft a follow-up email for this lead: {{ state.user_input }}"}]}


def _each(body: dict) -> list[dict]:
    loop = {"id": "each", "type": "loop", "name": "For each lead", "does": "Follows up each lead",
            "loop_over": "list_leads.leads", "body": [body["id"]], "next": "end"}
    return [LEADS, loop, body]


def _follow_up(prompt: str) -> dict:
    return {"id": "follow_up", "type": "workflow", "name": "Follow up one lead", "does": "Runs the inner workflow",
            "workflow": "Follow up one lead", "prompt": prompt}


def _plan(steps: list[dict], **extra) -> O.Plan:
    return O.Plan.from_draft({"kind": "create", "title": "Lead follow-up", "summary": "Follows up each open lead.",
                              "steps": steps, "inner_workflows": [INNER], **extra})


def _mint():
    n = {"i": 0}

    def mint(prefix, length=7):
        n["i"] += 1
        return f"{prefix}_{n['i']:03d}"

    return mint


def _said(lines: list[str], key: str) -> list[str]:
    return [line for line in lines if f"state.{key}" in line and "no step writes" in line]


class TestAWorkflowStepsTextIsARead:
    def test_its_template_keys_are_read(self):
        assert prompt_reads({"type": "workflow", "prompt_template": "{{ state.item }} for {{ state.user_input }}"}) \
            == {"item", "user_input"}

    def test_a_saved_workflow_is_warned_never_refused(self):
        """A run's caller may seed a key through `initial_state` (F434): on a saved workflow it stays a warning."""
        orch = {"id": "orch_f1872", "name": "Lead follow-up", "entry_step_id": "each", "steps": [
            {"id": "each", "name": "For each lead", "type": "loop", "loop_over": "state.user_input",
             "loop_step_ids": ["follow_up"]},
            {"id": "follow_up", "name": "Follow up one lead", "type": "workflow", "workflow_id": "orch_inner",
             "prompt_template": "{{ state.item }}", "output_key": "follow_up"}]}
        verdict = _validate_orchestration(orch, allow_dead_ends=True)
        assert _said(verdict["warnings"], "item"), verdict["warnings"]
        assert not _said(verdict["issues"], "item"), verdict["issues"]


class TestAPlan:
    def test_a_workflow_step_that_hands_on_an_unwritten_key_is_sent_back_naming_the_item(self):
        compiled = compile_plan(_plan(_each(_follow_up("{{ state.item }}"))), mint=_mint())
        said = _said(compiled.issues, "item")
        assert len(said) == 1, compiled.issues
        assert "follow_up" in said[0] and "state.loop_item" in said[0] and "each" in said[0], said[0]

    def test_a_model_step_in_a_loop_is_told_the_item_too(self):
        draft = {"id": "follow_up", "type": "llm", "name": "Draft", "does": "Drafts one follow-up",
                 "prompt": "Draft a follow-up for {{ state.lead }}."}
        said = _said(compile_plan(_plan(_each(draft)), mint=_mint()).issues, "lead")
        assert len(said) == 1 and "state.loop_item" in said[0], said

    def test_the_loop_item_compiles_clean(self):
        compiled = compile_plan(_plan(_each(_follow_up("{{ state.loop_item }}"))), mint=_mint())
        assert not [i for i in compiled.issues if "no step writes" in i], compiled.issues
        step = next(s for s in compiled.orchestration["steps"] if s["id"] == "follow_up")
        assert "state.loop_item" in step["prompt_template"], step

    def test_a_workflow_step_that_does_not_lead_with_the_item_is_given_it_first(self):
        """F767's rule, now for a workflow step: the inner run's input starts with the item it works on."""
        compiled = compile_plan(_plan(_each(_follow_up("Follow up the lead."))), mint=_mint())
        step = next(s for s in compiled.orchestration["steps"] if s["id"] == "follow_up")
        assert step["prompt_template"].startswith("This item: {{ state.loop_item }}"), step["prompt_template"]

    def test_a_read_outside_a_loop_is_sent_back_without_a_loop_hint(self):
        draft = {"id": "draft", "type": "llm", "name": "Draft", "does": "Drafts", "prompt": "Use {{ state.notes }}.",
                 "next": "end"}
        said = _said(compile_plan(_plan([draft]), mint=_mint()).issues, "notes")
        assert len(said) == 1 and "loop_item" not in said[0], said


class TestNeverWrittenReads:
    def _orch(self, prompt: str, **extra) -> dict:
        return {"id": "orch_x", "name": "X", "entry_step_id": "a", "steps": [
            {"id": "a", "name": "A", "type": "llm", "prompt_template": prompt, "output_key": "a"}], **extra}

    def test_a_declared_key_is_not_sent_back(self):
        assert never_written_reads(self._orch("Use {{ state.notes }}.", state_schema={"notes": {"type": "str"}})) == []

    def test_the_engines_own_keys_and_a_written_key_are_not_sent_back(self):
        assert never_written_reads(self._orch("{{ state.user_input }} {{ state.user_query }} {{ state.a }}")) == []

    def test_the_engines_underscore_keys_are_not_sent_back(self):
        """A loop's `_loop_total` and `_loop_current_iteration` are written by the engine, not by a step."""
        assert never_written_reads(self._orch("{{ state._loop_total }} {{ state._loop_current_iteration }}")) == []

    def test_a_key_nothing_writes_is_sent_back(self):
        said = never_written_reads(self._orch("Use {{ state.notes }}."))
        assert len(said) == 1 and "state.notes" in said[0], said
