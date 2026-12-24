"""An approval is held to what the send after it sends to someone, never to a write inside the workspace (F1881).

F1754 asks once when a send after an approval sends a value the approval never shows, then says it on the card. A
Tool step that writes the workspace's own Vault, a board's cards or an agent's memory sends nothing to anyone, yet it
was held as a send: a log line "Note it as declined" was named as what the person approves without seeing, and the
email after the same approval, whose tool was not connected yet, was named nowhere. Now:

* A Vault, board or memory write after an approval is never the send it is held to, and the walk from the approval
  goes on past it to a send after it.
* A send whose tool is not here yet (an app connected after the yes) is read from its own inputs: held as a send
  where one of them names who it goes to.
* The card line names the approval, what it does not show, and the step that sends it.

Near misses: an approval followed only by a Vault write says nothing; a tool not here whose inputs name no one is not
judged; an approval that shows the draft says nothing.
"""
from __future__ import annotations

import pytest

from core.native_builder import build_plan

MARK = "never shows"
EMAIL = {"type": "object", "required": ["to", "subject", "text"], "properties": {
    "to": {"type": "string", "description": "Who it goes to"}, "subject": {"type": "string"},
    "text": {"type": "string"}}}
VAULT = {"type": "object", "required": ["path", "content"], "properties": {
    "path": {"type": "string"}, "content": {"type": "string"}, "append": {"type": "boolean"}}}
BOARD = {"type": "object", "required": ["title"], "properties": {"title": {"type": "string"},
                                                                 "note": {"type": "string"}}}

DRAFT = {"id": "draft", "type": "llm", "name": "Draft the follow-up", "does": "Drafts the follow-up",
         "prompt": "Draft a follow-up for {{ state.user_input }}.", "next": "check",
         "config": {"output_fields": [{"name": "to", "type": "text"}, {"name": "subject", "type": "text"},
                                      {"name": "body", "type": "text"}, {"name": "quote", "type": "text"}]}}
APPROVED = {"name": "approved", "type": "boolean", "label": "Send it?"}
CHECK = {"id": "check", "type": "human", "name": "Owner approves", "does": "Asks for approval",
         "prompt": "Follow-up for quote {{state.draft.quote}}. Approve or decline.",
         "config": {"human_fields": [APPROVED]}, "next": "gate"}
SHOWN = {**CHECK, "prompt": "To: {{state.draft.to}}\nSubject: {{state.draft.subject}}\n\n{{state.draft.body}}"}
GATE = {"id": "gate", "type": "if_else", "name": "Approved?", "does": "Goes on when approved",
        "condition": "state.check.approved", "branches": {"true": "send", "false": "note_declined"}}
ARGS = {"to": "{{state.draft.to}}", "subject": "{{state.draft.subject}}", "text": "{{state.draft.body}}"}
SEND = {"id": "send", "type": "tool", "name": "Send the follow-up", "does": "Sends it", "tool": "send_email",
        "next": "end", "config": {"tool_arguments": ARGS}}
NOTE = {"id": "note_declined", "type": "tool", "name": "Note it as declined", "does": "Adds a line to the log",
        "tool": "vault_write", "next": "end",
        "config": {"tool_arguments": {"path": "followups_log.csv", "append": True,
                                      "content": "{{state.draft.quote}},declined,{{state.draft.subject}}"}}}
CARD = ('"Owner approves" asks for a yes without showing who it goes to, the subject or the text that '
        '"Send the follow-up" sends after it.')


@pytest.fixture(autouse=True)
async def tools_here():
    from core.routes.tools import _upsert_custom_tools

    await _upsert_custom_tools([{"name": "send_email", "description": "Sends an email", "tool_type": "http",
                                 "method": "POST", "url": "https://api.harborpine.example/send_email",
                                 "inputSchema": EMAIL}])


def _ws(*names: str) -> build_plan.Workspace:
    takes = {"send_email": EMAIL, "vault_write": VAULT, "board_add": BOARD}
    here = names or tuple(takes)
    return build_plan.Workspace(tools=[{"name": n, "does": n} for n in here],
                                takes={n: takes[n] for n in here})


def _plan(*steps) -> dict:
    return {"kind": "create", "title": "Quote follow-ups", "summary": "Drafts each follow-up, asks, then sends it.",
            "steps": [dict(s) for s in steps], "agents": []}


async def _said(plan: dict, ws: build_plan.Workspace | None = None, state: dict | None = None):
    state = {"user_message": "Draft each follow-up, let me approve it, then send it."} if state is None else state
    found = await build_plan.examine(plan, None, ws=ws or _ws(), state=state)
    return [e for e in found.errors if MARK in e], found


class TestAWriteInsideTheWorkspaceIsNotASend:
    async def test_a_vault_write_after_the_approval_is_never_named(self):
        said, _ = await _said(_plan(DRAFT, CHECK, GATE, SEND, NOTE))
        assert [s.split(":", 1)[0] for s in said] == ["step send"], said

    async def test_a_board_write_after_the_approval_is_never_named(self):
        card = {**NOTE, "tool": "board_add", "name": "Put it on the board",
                "config": {"tool_arguments": {"title": "{{state.draft.quote}}", "note": "{{state.draft.body}}"}}}
        said, _ = await _said(_plan(DRAFT, CHECK, GATE, SEND, card))
        assert [s.split(":", 1)[0] for s in said] == ["step send"], said

    async def test_the_walk_goes_on_past_a_vault_write_to_the_send_after_it(self):
        note = {**NOTE, "id": "note_sent", "name": "Note it as approved", "next": "send"}
        gate = {**GATE, "branches": {"true": "note_sent", "false": "end"}}
        said, _ = await _said(_plan(DRAFT, CHECK, gate, note, SEND))
        assert [s.split(":", 1)[0] for s in said] == ["step send"], said


class TestASendWhoseToolIsNotHereYet:
    async def test_it_is_read_from_its_own_inputs_and_named(self):
        gmail = {**SEND, "tool": "send_gmail_email", "name": "Send from Gmail",
                 "config": {"tool_arguments": {"to": "{{state.draft.to}}", "subject": "{{state.draft.subject}}",
                                               "body": "{{state.draft.body}}"}}}
        said, _ = await _said(_plan(DRAFT, CHECK, GATE, gmail, NOTE), ws=_ws("vault_write"))
        assert len(said) == 1 and said[0].startswith(
            "step send: it sends {{state.draft.to}}, {{state.draft.subject}}, {{state.draft.body}} after"), said


class TestTheCardLine:
    async def test_it_names_the_approval_what_it_does_not_show_and_the_send(self):
        state = {"user_message": "Draft each follow-up, let me approve it, then send it."}
        await _said(_plan(DRAFT, CHECK, GATE, SEND, NOTE), state=state)
        _, found = await _said(_plan(DRAFT, CHECK, GATE, SEND, NOTE), state=state)
        assert found.notes.count(CARD) == 1, found.notes
        assert not [n for n in found.notes if "Note it as declined" in n], found.notes


class TestNearMisses:
    async def test_an_approval_followed_only_by_a_vault_write(self):
        gate = {**GATE, "branches": {"true": "note_declined", "false": "end"}}
        said, _ = await _said(_plan(DRAFT, CHECK, gate, NOTE))
        assert said == []

    async def test_a_tool_not_here_whose_inputs_name_no_one(self):
        post = {**SEND, "tool": "post_to_channel", "name": "Post it",
                "config": {"tool_arguments": {"channel": "sales", "text": "{{state.draft.body}}"}}}
        gate = {**GATE, "branches": {"true": "send", "false": "end"}}
        said, _ = await _said(_plan(DRAFT, CHECK, gate, post), ws=_ws("vault_write"))
        assert said == []

    async def test_an_approval_that_shows_the_draft(self):
        said, _ = await _said(_plan(DRAFT, SHOWN, GATE, SEND, NOTE))
        assert said == []
