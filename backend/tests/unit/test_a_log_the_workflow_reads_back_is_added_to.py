"""A Vault file a workflow reads back as its record of what earlier items and runs did is added to, never written over
(F1880).

A follow-up workflow kept a log of the follow-ups it sent, so none went twice: a Transform read the log to find what
was due, and for each quote a `vault_write` wrote a line to it, without `"append": true`. Each write replaced the
whole file, so the log kept one line, a quote's earlier "sent" line was gone, and its follow-up could be drafted
again. Now a `vault_write` without append, of a file the plan reads back before it (a `vault_read` step or a
Transform's `read_vault`), whose content is a line made of pieces and not built from what was read, is sent back once,
naming the write, the read and `"append": true`, where the file holds many records: the write runs once per item (in
a loop, or in a workflow a loop runs), or several steps write it. Kept, the card says it. Never a block.

Near misses say nothing: a file that keeps only the latest value (one write a run, read back next run); a step that
writes the file it rebuilt from what it read, whole; a report each run replaces; a file nothing reads back; a write
with append; a file read only after this run writes it; a path built from the run's values.
"""
from __future__ import annotations

import pytest

from core.native_builder import build_plan

MARK = "over each time"
LOG = "followups_log.csv"
VAULT = {"type": "object", "required": ["path", "content"], "properties": {
    "path": {"type": "string"}, "content": {"type": "string"}, "append": {"type": "boolean"}}}
READ = {"type": "object", "required": ["path"], "properties": {"path": {"type": "string"},
                                                               "missing_ok": {"type": "boolean"}}}
PRICE = {"type": "object", "required": ["product"], "properties": {"product": {"type": "string"}}}

FIND_DUE = {"id": "find_due", "type": "transform", "name": "Find follow-ups due", "does": "Finds the quotes due",
            "next": "each_quote",
            "config": {"transform_code": (
                "import csv, io\n"
                f"sent = {{r['quote'] for r in csv.DictReader(io.StringIO(read_vault('{LOG}')))}}\n"
                "result = [q for q in state.quotes if q['quote'] not in sent]")}}
EACH = {"id": "each_quote", "type": "loop", "name": "For each quote", "does": "Goes through the due quotes",
        "loop_over": "state.find_due", "body": ["follow_up"], "next": "end"}
RUN_INNER = {"id": "follow_up", "type": "workflow", "name": "Follow up one quote", "does": "Follows up one quote",
             "workflow": "Follow up one quote", "prompt": "{{state.loop_item}}"}
DRAFT = {"id": "draft", "type": "llm", "name": "Draft the follow-up", "does": "Drafts it", "next": "check",
         "prompt": "Draft a short follow-up for {{state.user_input}}.",
         "config": {"output_fields": [{"name": "quote", "type": "text"}, {"name": "body", "type": "text"}]}}
CHECK = {"id": "check", "type": "human", "name": "Owner approves", "does": "Asks for approval", "next": "gate",
         "prompt": "Quote {{state.draft.quote}}:\n\n{{state.draft.body}}",
         "config": {"human_fields": [{"name": "approved", "type": "boolean", "label": "Approve?"}]}}
GATE = {"id": "gate", "type": "if_else", "name": "Approved?", "does": "Goes on when approved",
        "condition": "state.check.approved", "branches": {"true": "note_sent", "false": "note_declined"}}


def _note(sid: str, status: str, **args) -> dict:
    return {"id": sid, "type": "tool", "name": f"Note it as {status}", "does": "Keeps a note", "tool": "vault_write",
            "next": "end",
            "config": {"tool_arguments": {"path": LOG, "content": f"{{{{state.draft.quote}}}},{status}", **args}}}


SENT, DECLINED = _note("note_sent", "sent"), _note("note_declined", "declined")
INNER = {"title": "Follow up one quote", "does": "Drafts, asks and notes one follow-up",
         "steps": [DRAFT, CHECK, GATE, SENT, DECLINED]}


def _ws() -> build_plan.Workspace:
    takes = {"vault_write": VAULT, "vault_read": READ, "get_price": PRICE}
    return build_plan.Workspace(tools=[{"name": n, "does": n} for n in takes], takes=takes)


def _plan(*steps, inner: list[dict] | None = None) -> dict:
    return {"kind": "create", "title": "Quote follow-ups", "summary": "Follows up each open quote once.",
            "steps": [dict(s) for s in steps], "agents": [], "inner_workflows": inner or []}


async def _said(plan: dict, state: dict | None = None):
    state = {"user_message": "Follow up each open quote, and keep a note so none is sent twice."} \
        if state is None else state
    found = await build_plan.examine(plan, None, ws=_ws(), state=state)
    return [e for e in found.errors if MARK in e], found


def _read(path: str = LOG, sid: str = "read_log", nxt: str = "each") -> dict:
    return {"id": sid, "type": "tool", "name": "Read the log", "does": "Reads the log", "tool": "vault_read",
            "next": nxt, "config": {"tool_arguments": {"path": path, "missing_ok": True}}}


def _each(*body: str, nxt: str = "end") -> dict:
    return {"id": "each", "type": "loop", "name": "For each quote", "does": "Goes through the quotes",
            "loop_over": "state.quotes", "body": list(body), "next": nxt}


ITEM_NOTE = {"id": "note", "type": "tool", "name": "Note the quote", "does": "Keeps a note", "tool": "vault_write",
             "config": {"tool_arguments": {"path": LOG, "content": "{{state.loop_item.quote}},sent"}}}


class TestALogWrittenOver:
    async def test_lines_a_loop_writes_through_an_inner_workflow_are_sent_back(self):
        said, _ = await _said(_plan(FIND_DUE, EACH, RUN_INNER, inner=[INNER]))
        assert [s.split(":", 1)[0] for s in said] == ["step note_sent", "step note_declined"], said
        assert all('"append": true' in s and "find_due" in s and LOG in s for s in said), said

    async def test_a_line_each_item_writes_in_the_same_workflow(self):
        said, _ = await _said(_plan(_read(), _each("note"), ITEM_NOTE))
        assert [s.split(":", 1)[0] for s in said] == ["step note"], said

    async def test_two_steps_that_write_lines_of_one_log(self):
        read = _read(nxt="draft")
        said, _ = await _said(_plan(read, DRAFT, CHECK, GATE, SENT, DECLINED))
        assert [s.split(":", 1)[0] for s in said] == ["step note_sent", "step note_declined"], said

    async def test_sent_back_once_then_the_card_says_it(self):
        state = {"user_message": "Keep a note of each quote."}
        first, _ = await _said(_plan(_read(), _each("note"), ITEM_NOTE), state)
        again, found = await _said(_plan(_read(), _each("note"), ITEM_NOTE), state)
        assert len(first) == 1 and again == [], "sent back once a run, never a block"
        assert [n for n in found.notes if "Note the quote" in n and LOG in n and "last line" in n], found.notes


class TestNearMisses:
    async def test_a_file_that_keeps_only_the_latest_value(self):
        read = _read("prices/last_price.json", sid="read_last", nxt="fetch")
        fetch = {"id": "fetch", "type": "tool", "name": "Get the price", "does": "Gets the price",
                 "tool": "get_price", "next": "save", "config": {"tool_arguments": {"product": "boiler"}}}
        for content in ("{{state.fetch.price}}", '{"price": "{{state.fetch.price}}", "at": "{{state.fetch.at}}"}'):
            save = {"id": "save", "type": "tool", "name": "Save the price", "does": "Saves the new price",
                    "tool": "vault_write", "next": "end",
                    "config": {"tool_arguments": {"path": "prices/last_price.json", "content": content}}}
            said, _ = await _said(_plan(read, fetch, save))
            assert said == [], content

    async def test_a_file_it_rebuilt_from_what_it_read(self):
        kept = {**ITEM_NOTE, "config": {"tool_arguments": {
            "path": LOG, "content": "{{state.read_log.content}}\n{{state.loop_item.quote}},sent"}}}
        said, _ = await _said(_plan(_read(), _each("note"), kept))
        assert said == []
        rebuild = {"id": "rebuild", "type": "transform", "name": "Add the line", "does": "Adds the line",
                   "next": "note", "config": {"transform_code": f"result = read_vault('{LOG}') + '\\nQ-1,sent'"}}
        whole = {**ITEM_NOTE, "config": {"tool_arguments": {"path": LOG, "content": "{{state.rebuild}}"}}}
        said, _ = await _said(_plan(_read(), _each("rebuild", "note"), rebuild, whole))
        assert said == []

    async def test_a_report_each_run_replaces(self):
        report = {"id": "report", "type": "tool", "name": "Write the report", "does": "Writes this week's report",
                  "tool": "vault_write", "next": "end", "config": {"tool_arguments": {
                      "path": "reports/weekly.csv", "content": "week,total\n{{state.sum.week}},{{state.sum.total}}"}}}
        total = {"id": "sum", "type": "transform", "name": "Add it up", "does": "Adds up the week", "next": "report",
                 "config": {"transform_code": "result = {'week': 1, 'total': 2}"}}
        said, _ = await _said(_plan(total, report))
        assert said == []

    async def test_a_file_nothing_reads_back(self):
        said, _ = await _said(_plan(_each("note"), ITEM_NOTE))
        assert said == []

    async def test_a_write_with_append(self):
        added = {**ITEM_NOTE, "config": {"tool_arguments": {**ITEM_NOTE["config"]["tool_arguments"],
                                                            "append": True}}}
        said, _ = await _said(_plan(_read(), _each("note"), added))
        assert said == []

    async def test_a_file_read_only_after_this_run_writes_it(self):
        said, _ = await _said(_plan(_each("note", nxt="read_log"), ITEM_NOTE, _read(nxt="end")))
        assert said == []

    async def test_a_path_built_from_the_runs_values(self):
        own = {**ITEM_NOTE, "config": {"tool_arguments": {"path": "notes/{{state.loop_item.quote}}.csv",
                                                          "content": "{{state.loop_item.quote}},sent"}}}
        said, _ = await _said(_plan(_read("notes/{{state.loop_item.quote}}.csv"), _each("note"), own))
        assert said == []
