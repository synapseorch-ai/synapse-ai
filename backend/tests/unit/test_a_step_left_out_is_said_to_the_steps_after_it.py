"""A step "Build without X" leaves out is said to the model steps a run reaches after it, and the card says which
(F1874).

Their words were written for a workflow that did it. Built without `send_gmail_email`, a follow-up's last step still
said "The email for this lead was sent. Close its card as done, with result 'Follow-up sent'", and the run closed the
lead's card as sent with nothing sent. Code cannot reword a step's words, so each Agent or LLM step after the one left
out reads, at the end of its own words, that it is left out and never ran. A step before it is left as it was.
"""
from __future__ import annotations

from core import builder_tools  # noqa: F401 — loads the builder's modules first, as at boot
from core.native_builder import build_plan, objects as O
from test_building_without_a_tool_takes_out_what_only_it_needed import POST, _without as _checked_without
from test_the_build_route_decides_in_code import CHECK, workspace  # noqa: F401

SEND_TOOL = "send_gmail_email"
FIND = {"id": "find", "type": "llm", "name": "Find the leads", "does": "Lists the open leads",
        "prompt": "List the open leads in {{ state.user_input }}."}
DRAFT = {"id": "draft", "type": "llm", "name": "Draft the follow-up", "does": "Writes the email",
         "prompt": "Write a short follow-up email for {{ state.user_input }}."}
APPROVE = {"id": "approve", "type": "human", "name": "Approve the email", "does": "Asks for a yes",
           "prompt": "Send this email?\n\n{{ state.draft }}"}
SEND = {"id": "send", "type": "tool", "name": "Send the follow-up", "does": "Sends the email", "tool": SEND_TOOL}
CLOSE = {"id": "close", "type": "agent", "name": "Close the card", "does": "Closes the lead's card",
         "agent": "Lead desk",
         "prompt": "The email for this lead was sent. Close its card as done, with result 'Follow-up sent'."}
DESK = {"name": "Lead desk", "purpose": "Keeps the lead cards up to date", "tools": []}
SAID = "“Send the follow-up” is left out of this build, so what it would have done has not happened."


def _plan(steps, **more) -> O.Plan:
    return O.Plan.from_draft({"kind": "create", "title": "Follow up the leads", "summary": "Follows up each lead.",
                              "steps": steps, "agents": [DESK], **more})


def _without(plan: O.Plan, tools=(SEND_TOOL,)) -> tuple[O.Plan, list[str]]:
    notes: list[str] = []
    return build_plan._without(plan, list(tools), notes), notes


def _prompt(steps, sid: str) -> str:
    return next(s.prompt for s in steps if s.id == sid)


class TestOneWorkflow:
    def test_a_step_after_the_one_left_out_is_told_it_never_ran(self):
        out, _ = _without(_plan([DRAFT, APPROVE, SEND, CLOSE]))
        close = _prompt(out.steps, "close")
        assert close.startswith(CLOSE["prompt"]), "its own words stay as they were written"
        assert SAID in close and close.endswith("say and record only what this run did."), close
        assert "`send_gmail_email`" in close

    def test_a_step_before_it_and_a_persons_step_are_left_as_they_were(self):
        out, _ = _without(_plan([DRAFT, APPROVE, SEND, CLOSE]))
        assert _prompt(out.steps, "draft") == DRAFT["prompt"]
        assert _prompt(out.steps, "approve") == APPROVE["prompt"]

    def test_the_card_says_which_steps_were_told(self):
        _, notes = _without(_plan([DRAFT, APPROVE, SEND, CLOSE]))
        assert notes == ["Without `send_gmail_email`, “Send the follow-up” never runs: I told “Close the card” so, "
                         "and it says only what the run did."], notes

    def test_nothing_left_out_changes_nothing(self):
        plan = _plan([DRAFT, APPROVE, SEND, CLOSE])
        out, notes = _without(plan, tools=("some_other_tool",))
        assert [s.prompt for s in out.steps] == [s.prompt for s in plan.steps] and notes == []

    def test_on_an_arm_only_the_steps_after_it_are_told(self):
        ask = {**APPROVE, "next": "ok"}
        ok = {"id": "ok", "type": "if_else", "name": "Approved?", "does": "Sends if approved",
              "condition": "state.approve.approved == True", "branches": {"true": "send", "false": "decline"}}
        decline = {"id": "decline", "type": "llm", "name": "Note the decline", "does": "Notes it",
                   "prompt": "Say the lead was declined.", "next": "end"}
        out, _ = _without(_plan([DRAFT, ask, ok, {**SEND, "next": "close"}, {**CLOSE, "next": "end"}, decline]))
        assert SAID in _prompt(out.steps, "close")
        assert _prompt(out.steps, "decline") == decline["prompt"], "the other arm never ran it either way"

    def test_in_a_loop_the_body_steps_after_it_and_the_steps_after_the_loop_are_told(self):
        each = {"id": "each", "type": "loop", "name": "Each lead", "does": "Follows up each lead",
                "loop_over": "find", "body": ["send", "close"]}
        report = {"id": "report", "type": "llm", "name": "Report", "does": "Says what was done",
                  "prompt": "Say how many follow-ups were sent."}
        out, notes = _without(_plan([FIND, each, SEND, CLOSE, report]))
        assert SAID in _prompt(out.steps, "close") and SAID in _prompt(out.steps, "report")
        assert _prompt(out.steps, "find") == FIND["prompt"]
        assert "I told “Close the card” and “Report” so, and they say only what the run did." in notes[-1], notes

    def test_it_is_said_once_however_often_the_plan_is_checked(self):
        once, _ = _without(_plan([DRAFT, APPROVE, SEND, CLOSE]))
        again, _ = _without(once)
        assert _prompt(again.steps, "close").count(SAID) == 1


class TestInnerWorkflows:
    def test_a_step_after_a_workflow_that_lost_one_is_told_too(self):
        inner = {"title": "Follow up one lead", "does": "Drafts, sends and closes one lead",
                 "steps": [DRAFT, APPROVE, SEND, CLOSE]}
        run = {"id": "follow", "type": "workflow", "name": "Follow up", "does": "Runs the inner one",
               "workflow": "Follow up one lead"}
        report = {"id": "report", "type": "llm", "name": "Report", "does": "Says what was done",
                  "prompt": "Say which leads were followed up."}
        out, _ = _without(_plan([FIND, run, report], inner_workflows=[inner]))
        [lead] = out.inner_workflows
        assert SAID in _prompt(lead.steps, "close") and _prompt(lead.steps, "draft") == DRAFT["prompt"]
        assert SAID in _prompt(out.steps, "report"), "what the inner run did is read after it"
        assert _prompt(out.steps, "find") == FIND["prompt"]


async def test_the_review_card_says_it_after_build_without(client):
    """Through the check, as "Build without X" reaches it from the card."""
    draft = {"id": "draft_tweets", "type": "llm", "name": "Draft Tweets", "does": "Writes 5 tweets",
             "prompt": "Write 5 tweets about the shop from {{state.check}}."}
    tweet = {"id": "post_tweet", "type": "tool", "name": "Post Tweet", "does": "Posts the tweets", "tool": POST}
    thank = {"id": "thank", "type": "llm", "name": "Say it is done", "does": "Says the tweets are out",
             "prompt": "Say the tweets were posted."}
    out = await _checked_without(CHECK, draft, tweet, thank)
    assert out["outcome"] in ("review", "prompts") and not out.get("issues"), out
    assert "I told “Say it is done” so" in out["say"], out["say"]
    thank_now = next(s for s in out["plan"]["steps"] if s["id"] == "thank")
    assert "“Post Tweet” is left out of this build" in thank_now["prompt"], thank_now
