"""One yes covers every action up to the next approval, so the approval shows what each of them sends (F1913).

The plan check held an approval to the first action after it only. Planned "approve, issue the refund, then email the
customer", it stopped at the refund: who the email goes to was on no card and nothing asked for it, and an email a
model would fill was never asked to take its address from what was approved. Now the walk from an approval goes on past
an action, and through steps side by side, to every send before the next Human step, and each is held as the first one
was: asked about once, then said on the card, never a block.

What a step after the approval wrote (the refund's own number) can't be on it, so it is never asked for. Near misses
that read as before: everything shown; a send after a second approval that shows it; a send after a model step; a tool
that only reads; a write inside the workspace; a plan with one action.
"""
from __future__ import annotations

import pytest

from core.native_builder import approved_sends, build_plan
from core.native_builder import objects as O

UNSHOWN = "never shows"
FILLED = "a model would write its inputs"
EMPTY = "starts empty"
EMAIL = {"type": "object", "required": ["to", "subject", "text"], "properties": {
    "to": {"type": "string", "description": "Who it goes to"}, "subject": {"type": "string"},
    "text": {"type": "string"}}}
REFUND = {"type": "object", "required": ["order_id"], "properties": {
    "order_id": {"type": "string"}, "amount": {"type": "number"}, "note": {"type": "string"}}}
LOOKUP = {"type": "object", "required": ["email"], "properties": {"email": {"type": "string"}}}
VAULT = {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}}
TAKES = {"send_email": EMAIL, "issue_refund": REFUND, "look_up_customer": LOOKUP, "vault_write": VAULT}

DRAFT = {"id": "draft", "type": "llm", "name": "Draft the email", "does": "Drafts the email",
         "prompt": "Write the answer to {{ state.user_input }}.", "next": "review",
         "config": {"output_fields": [{"name": n, "type": "text"} for n in
                                      ("summary", "to", "subject", "body", "order_id")]}}
APPROVED = {"name": "approved", "type": "boolean", "label": "Approve and send?"}
BODY = {"name": "body", "type": "textarea", "label": "Customer email", "default": "{{state.draft.body}}"}
REVIEW = {"id": "review", "type": "human", "name": "Review the refund", "does": "Asks for approval",
          "prompt": "Summary: {{state.draft.summary}}\nSubject: {{state.draft.subject}}\n\nApprove or decline.",
          "config": {"human_fields": [APPROVED, BODY]}, "next": "gate"}
SHOWN = {**REVIEW, "prompt": "To: {{state.draft.to}}\nSubject: {{state.draft.subject}}"}
GATE = {"id": "gate", "type": "if_else", "name": "Approved?", "does": "Goes on when approved",
        "condition": "state.review.approved", "branches": {"true": "refund", "false": "end"}}
ISSUE = {"id": "refund", "type": "tool", "name": "Issue the refund", "does": "Pays it back", "tool": "issue_refund",
         "next": "send", "config": {"tool_arguments": {"order_id": "{{state.draft.order_id}}"}}}
ARGS = {"to": "{{state.draft.to}}", "subject": "{{state.draft.subject}}", "text": "{{state.review.body}}"}
SEND = {"id": "send", "type": "tool", "name": "Email the customer", "does": "Sends the answer", "tool": "send_email",
        "next": "end", "config": {"tool_arguments": ARGS}}
CARD = ('"Review the refund" asks for a yes without showing who it goes to that "Email the customer" sends after it.')


@pytest.fixture(autouse=True)
async def tools_here():
    from core.routes.tools import _upsert_custom_tools

    await _upsert_custom_tools([
        {"name": n, "description": n, "tool_type": "http", "method": "GET" if n == "look_up_customer" else "POST",
         "url": f"https://api.harborpine.example/{n}", "inputSchema": TAKES[n]}
        for n in ("send_email", "issue_refund", "look_up_customer")])


def _ws() -> build_plan.Workspace:
    return build_plan.Workspace(tools=[{"name": n, "does": n} for n in TAKES], takes=dict(TAKES))


def _plan(*steps) -> dict:
    return {"kind": "create", "title": "Refund review", "summary": "Checks a refund, asks, then pays and emails.",
            "steps": [dict(s) for s in steps], "agents": []}


async def _said(plan: dict, mark: str = UNSHOWN, state: dict | None = None):
    state = {"user_message": "Show me the refund, then pay it and email the customer."} if state is None else state
    found = await build_plan.examine(plan, None, ws=_ws(), state=state)
    return [e for e in found.errors if mark in e], found


class TestASendAfterAnotherAction:
    async def test_the_address_the_approval_never_shows_is_asked_about(self):
        said, _ = await _said(_plan(DRAFT, REVIEW, GATE, ISSUE, SEND))
        assert len(said) == 1 and said[0].startswith(
            'step send: it sends {{state.draft.to}} after "Review the refund" is approved'), said

    async def test_kept_as_it_is_it_goes_on_and_the_card_says_it(self):
        state = {"user_message": "Show me the refund, then pay it and email the customer."}
        first, _ = await _said(_plan(DRAFT, REVIEW, GATE, ISSUE, SEND), state=state)
        again, found = await _said(_plan(DRAFT, REVIEW, GATE, ISSUE, SEND), state=state)
        assert len(first) == 1 and again == [], "asked once a run, never a block"
        assert CARD in found.notes

    async def test_an_action_a_model_fills_is_walked_past_too(self):
        said, _ = await _said(_plan(DRAFT, REVIEW, GATE, {**ISSUE, "config": {}}, SEND))
        assert len(said) == 1 and said[0].startswith("step send:"), said

    async def test_every_send_is_held_not_only_the_first(self):
        shop = {**SEND, "id": "tell_shop", "name": "Tell the shop", "next": "end", "config": {"tool_arguments": {
            "to": "owner@harborpine.example", "subject": "Refund paid", "text": "{{state.draft.order_id}}"}}}
        said, _ = await _said(_plan(DRAFT, REVIEW, GATE, ISSUE, {**SEND, "next": "tell_shop"}, shop))
        assert [s.split(":", 1)[0] for s in said] == ["step send", "step tell_shop"], said

    async def test_actions_side_by_side_are_held(self):
        both = {"id": "both", "type": "parallel", "name": "Pay and tell", "does": "Does both", "next": "join",
                "body": ["refund", "send"]}
        join = {"id": "join", "type": "merge", "name": "Both done", "does": "Waits for both", "next": "end"}
        gate = {**GATE, "branches": {"true": "both", "false": "end"}}
        said, _ = await _said(_plan(DRAFT, REVIEW, gate, both, {**ISSUE, "next": "join"}, {**SEND, "next": "join"},
                                    join))
        assert [s.split(":", 1)[0] for s in said] == ["step send"], said


class TestTheOtherTwoRules:
    async def test_a_send_a_model_fills_is_asked_to_take_what_was_approved(self):
        said, _ = await _said(_plan(DRAFT, SHOWN, GATE, ISSUE, {**SEND, "config": {}}), FILLED)
        assert len(said) == 1 and "{{state.draft.to}}" in said[0], said
        assert "or from what {{state.refund}} answers" in said[0], "the refund's own number may be in the email"

    async def test_a_field_a_later_send_reads_that_starts_empty_is_asked_about(self):
        review = {**SHOWN, "config": {"human_fields": [APPROVED, {k: v for k, v in BODY.items() if k != "default"}]}}
        said, _ = await _said(_plan(DRAFT, review, GATE, ISSUE, SEND), EMPTY)
        assert len(said) == 1 and "`body`" in said[0], said


class TestWhatAnApprovalCannotShow:
    async def test_what_the_action_before_the_send_answered(self):
        send = {**SEND, "config": {"tool_arguments": {**ARGS, "subject": "Refund {{state.refund.number}}"}}}
        said, _ = await _said(_plan(DRAFT, SHOWN, GATE, ISSUE, send))
        assert said == []

    async def test_what_it_answered_under_a_name_of_its_own(self):
        issue = {**ISSUE, "config": {**ISSUE["config"], "output_key": "paid"}}
        send = {**SEND, "config": {"tool_arguments": {**ARGS, "subject": "Refund {{state.paid.number}}"}}}
        said, _ = await _said(_plan(DRAFT, SHOWN, GATE, issue, send))
        assert said == []

    async def test_what_steps_side_by_side_answered(self):
        both = {"id": "both", "type": "parallel", "name": "Pay and look up", "does": "Does both", "next": "join",
                "body": ["refund", "look"]}
        look = {"id": "look", "type": "tool", "name": "Look them up", "does": "Finds the customer", "next": "join",
                "tool": "look_up_customer", "config": {"tool_arguments": {"email": "{{state.draft.to}}"}}}
        join = {"id": "join", "type": "merge", "name": "Both done", "does": "Waits for both", "next": "send"}
        gate = {**GATE, "branches": {"true": "both", "false": "end"}}
        send = {**SEND, "config": {"tool_arguments": {**ARGS, "subject": "{{state.look.name}}, {{state.refund.number}}"}}}
        said, _ = await _said(_plan(DRAFT, SHOWN, gate, both, {**ISSUE, "next": "join"}, look, join, send))
        assert said == []

    async def test_a_step_run_again_on_the_way_back_to_the_approval_is_still_shown_before_it(self):
        """Declined, the customer is looked up again and the approval asked again: the send on the other arm still
        sends what was there before the yes, so it is held."""
        look = {"id": "look", "type": "tool", "name": "Look them up", "does": "Finds the customer", "next": "review",
                "tool": "look_up_customer", "config": {"tool_arguments": {"email": "{{state.draft.to}}"}}}
        gate = {**GATE, "branches": {"true": "refund", "false": "look"}}
        send = {**SEND, "config": {"tool_arguments": {**ARGS, "to": "{{state.look.email}}"}}}
        said, _ = await _said(_plan({**DRAFT, "next": "look"}, look, SHOWN, gate, ISSUE, send))
        assert len(said) == 1 and "it sends {{state.look.email}} after" in said[0], said


class TestNearMisses:
    @pytest.mark.parametrize("steps", [
        pytest.param((DRAFT, SHOWN, GATE, ISSUE, SEND), id="everything shown"),
        pytest.param((DRAFT, REVIEW, GATE, {**ISSUE, "next": "end"}), id="one action, no send"),
        pytest.param((DRAFT, REVIEW, GATE, {**ISSUE, "next": "check"},
                      {"id": "check", "type": "human", "name": "Check the email", "does": "Asks again",
                       "prompt": "To: {{state.draft.to}}\nSubject: {{state.draft.subject}}\n\n{{state.review.body}}",
                       "config": {"human_fields": [APPROVED]}, "next": "send"}, SEND), id="a second approval shows it"),
        pytest.param((DRAFT, REVIEW, GATE, {**ISSUE, "next": "rewrite"},
                      {"id": "rewrite", "type": "llm", "name": "Rewrite", "does": "Rewrites it", "next": "send",
                       "prompt": "Rewrite {{state.draft.body}}"}, SEND), id="a model step between"),
        pytest.param((DRAFT, REVIEW, GATE, ISSUE, {**SEND, "tool": "look_up_customer", "config": {
            "tool_arguments": {"email": "{{state.draft.to}}"}}}), id="a look-up after the action"),
        pytest.param((DRAFT, REVIEW, GATE, ISSUE, {**SEND, "tool": "vault_write", "config": {
            "tool_arguments": {"path": "refunds.csv", "content": "{{state.draft.to}}"}}}), id="a note in the Vault"),
    ])
    async def test_says_nothing(self, steps):
        said, _ = await _said(_plan(*steps))
        assert said == []

    async def test_a_send_on_the_declined_arm_does_not_have_the_other_arms_answer(self):
        """What the refund wrote is on the approved arm only, so the declined arm's email is still held to the rest."""
        no = {**SEND, "id": "say_no", "name": "Say no", "config": {"tool_arguments": {
            "to": "{{state.draft.to}}", "subject": "About your refund", "text": "{{state.review.body}}"}}}
        gate = {**GATE, "branches": {"true": "refund", "false": "say_no"}}
        said, _ = await _said(_plan(DRAFT, REVIEW, gate, {**ISSUE, "next": "end"}, no))
        assert [s.split(":", 1)[0] for s in said] == ["step say_no"], said


def test_two_branches_do_not_read_each_others_answers():
    """A send beside the refund can't take its answer, so the ask never points the planner to it."""
    steps = [O.Step.model_validate(s) for s in (
        {**SHOWN, "next": "both"},
        {"id": "both", "type": "parallel", "name": "Both", "does": "Both", "next": "join", "body": ["refund", "send"]},
        {**ISSUE, "next": "join"}, {**SEND, "config": {}, "next": "join"},
        {"id": "join", "type": "merge", "name": "Join", "does": "Joins", "next": "end"})]
    covered = {c.step.id: {b.id for b in c.between} for c in approved_sends._after_approvals(steps)}
    assert covered == {"send": {"both"}}
