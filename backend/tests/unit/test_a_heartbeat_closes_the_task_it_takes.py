"""A built workflow that runs only while its board has an open task closes the task it takes (F1818).

Such a workflow takes a task, drafts an email, asks a person and sends it. If no step then closes the task, it is open
again when the run ends, and the next check does it all a second time: the same customer gets a second welcome. A plan
like that goes back to the planner once, and if the next plan still closes nothing, its card says so. An agent of such
a workflow is told to close the card it claimed, and never one it only added to another board.

Words that only name closing close nothing (F1822): a step told never to close the card, or one that waits for others
to finish. And an agent told to close its card is not also told by its other instructions to leave it.

Near misses: a step that closes the card, in any of the ways plans say it; a workflow whose agent does the whole job in
its own turn, where its instructions already say to close the card; and a workflow that runs at a set time.
"""
from __future__ import annotations

import pytest

from core.native_builder import boards_rule, build_plan
from core.native_builder import objects as O

TOOLS = ["board_list", "board_read", "board_claim", "board_update", "board_add"]
HEARTBEAT = {"schedule_type": "interval", "interval_value": 15, "interval_unit": "minutes", "run_when": "has_work",
             "says": "every 15 minutes while Onboarding has open tasks"}
TAKE = {"id": "welcome", "type": "agent", "name": "Draft the welcome", "agent": "Onboarding lead", "next": "ask",
        "does": "Claims the oldest open task from the Onboarding board and drafts the welcome email",
        "prompt": "Claim the oldest open task on the Onboarding board and draft the welcome email."}
ASK = {"id": "ask", "type": "human", "name": "Approve the welcome", "does": "Asks the owner to approve the email",
       "prompt": "Send this welcome?", "next": "send"}
SEND = {"id": "send", "type": "tool", "name": "Send it", "does": "Sends the welcome email", "tool": "send_email",
        "next": "end"}


def _close(does: str, prompt: str = "") -> dict:
    return {"id": "close", "type": "agent", "name": "Finish", "agent": "Onboarding lead", "does": does,
            "prompt": prompt, "next": "end"}


def _draft(*steps: dict, schedule: dict | None = None) -> dict:
    draft = {"kind": "create", "title": "Onboarding", "summary": "Welcomes new offices.", "steps": list(steps),
             "agents": [{"name": "Onboarding lead", "purpose": "Welcomes new offices", "tools": TOOLS}],
             "boards": [{"name": "Onboarding"}]}
    return draft | ({"schedule": schedule} if schedule else {})


def _open(*steps: dict, schedule: dict | None = HEARTBEAT) -> list[str]:
    return boards_rule.left_open(O.PlanDraft.model_validate(_draft(*steps, schedule=schedule)))


class TestNoStepClosesIt:
    def test_the_step_that_took_it_is_named(self):
        [found] = _open(TAKE, ASK, SEND)
        assert found == "welcome"

    async def test_it_goes_back_once_then_the_card_says_it(self):
        state = {"user_message": "x"}
        ws = build_plan.Workspace(tools=[{"name": "send_email", "does": "Sends an email"}], boards_on=True)

        async def examined():
            return await build_plan.examine(_draft(TAKE, ASK, SEND, schedule=HEARTBEAT), None, ws=ws, state=state)
        first = [e for e in (await examined()).errors if "no step closes" in e]
        assert len(first) == 1 and "step welcome" in first[0] and "board_update" in first[0], first
        second = await examined()
        assert not [e for e in second.errors if "no step closes" in e], "sent back once a run, never a loop"
        assert [n for n in second.notes if "No step closes the task" in n], second.notes

    def test_closing_something_else_is_not_closing_it(self):
        assert _open(TAKE, ASK, SEND | {"next": "close"}, _close("Writes a closing line for the customer"))


class TestWordsThatCloseNothing:
    """A plan's words that name closing without doing it (F1822). Read as a step that closes the card, they let a plan
    through that leaves its task open, and the next check does the whole job a second time."""

    @pytest.mark.parametrize("prompt", [
        "Never mark the Onboarding card as done yourself — the workflow handles what comes next.",
        "Never mark the Onboarding task done yourself — that is handled by the workflow.",
        "Do not close the card.",
        "Don't update, complete or close the card.",
        "Leave the card claimed: the workflow closes it after the send.",
        "Leave it claimed; a later step closes the card.",
        "The card is closed automatically.",
    ])
    def test_a_step_told_not_to_close_it(self, prompt):
        assert _open(TAKE | {"prompt": f"{TAKE['prompt']} {prompt}"}, ASK, SEND) == ["welcome"]

    @pytest.mark.parametrize("prompt", [
        "Once both members finish their tasks, add a card to the Deliveries board.",
        "Once both are done, add the plan as a card on the Deliveries board.",
        "When they complete the task, return the email.",
        "Read the complete card before you draft anything.",
        "Set out the complete order from the card.",
        "Complete the task described on the card.",
        "Finish it with a warm line.",
        "Close the email with a line about the card.",
        "Read the cards closed this week so the tone matches.",
        "Resolve any question on the ticket from the Help centre.",
    ])
    def test_words_about_other_work(self, prompt):
        assert _open(TAKE | {"prompt": f"{TAKE['prompt']} {prompt}"}, ASK, SEND) == ["welcome"]


class TestNearMisses:
    @pytest.mark.parametrize("does", [
        "Closes the Onboarding board card now that the welcome has been sent",
        "Marks the task as done",
        "Mark the Onboarding task complete with what was sent",
        "Completes the claimed card",
        "Updates the card's status to done",
        "Resolves the ticket it claimed",
        "Closes the Support board card now that the reply has been sent.",
        "Marks the Support board card as done after the reply email has been sent.",
        "Updates the support card to done on the Support board.",
        "Use board_update to mark the Onboarding card done, with a short result",
        "Mark the Onboarding card as done with board_update, noting that onboarding is complete.",
        "Call board_update with status: done and the card's id",
        "Set the card's status to 'done'",
        "After the email is sent close the card",
        "If they did not approve, close the card and say so in its result",
        "Moves it to Done",
        "Close the card you claimed, never one you only added",
    ])
    def test_a_later_step_closes_it(self, does):
        assert _open(TAKE, ASK, SEND | {"next": "close"}, _close(does)) == []

    def test_the_step_that_took_it_closes_it(self):
        take = TAKE | {"does": "Claims the oldest open card, drafts the welcome and closes it"}
        assert _open(take, ASK, SEND) == []

    def test_an_agent_that_does_the_whole_job_is_told_to_close_it_by_its_instructions(self):
        assert _open(TAKE | {"next": "end"}) == []

    def test_a_workflow_that_runs_at_a_set_time_is_not_asked(self):
        assert _open(TAKE, ASK, SEND, schedule={"cron": "0 9 * * 1", "says": "every Monday at 9"}) == []
        assert _open(TAKE, ASK, SEND, schedule=None) == []


class TestWhatItsAgentIsTold:
    def _told(self, schedule: dict | None) -> str:
        plan = O.PlanDraft.model_validate(_draft(TAKE, ASK, SEND, schedule=schedule))
        return boards_rule.with_board_lines(plan, {"Onboarding lead": "Welcome offices."})["Onboarding lead"]

    def test_it_closes_the_card_it_claimed_and_not_one_it_added(self):
        told = self._told(HEARTBEAT)
        assert "close the card you claimed (board_update)" in told and "never one you only added" in told, told
        # Told to add a card for each thing it does, it would leave its own board open work, and run again for it.
        assert "Add a card for each thing you do" not in told

    def _written(self, text: str, schedule: dict | None = HEARTBEAT, tools: list[str] = TOOLS) -> str:
        """The writer's instructions as they are saved, before the board section."""
        draft = _draft(TAKE, ASK, SEND, schedule=schedule)
        draft["agents"][0]["tools"] = tools
        draft["boards"] = [{"name": "Onboarding", "yours": True}, {"name": "Deliveries", "yours": True}]
        told = boards_rule.with_board_lines(O.PlanDraft.model_validate(draft), {"Onboarding lead": text})
        return told["Onboarding lead"].split("\n\n## Your board")[0]

    @pytest.mark.parametrize("told", [
        "Never mark the Onboarding card as done yourself — the workflow handles what comes next.",
        "Never mark the Onboarding task done yourself — that is handled by the workflow.",
        "Do not close the card.",
    ])
    def test_it_is_not_also_told_to_leave_it_open(self, told):
        """The writer's own line said the opposite of the board section, and the agent followed the writer's (F1822)."""
        assert self._written(f"You run onboarding.\n\n4. Return the email.\n\n{told} Do not send any email.") == (
            "You run onboarding.\n\n4. Return the email.\n\nDo not send any email.")

    @pytest.mark.parametrize("told", [
        "Never mark the Onboarding card done before both team members have finished.",
        "Do not close the card until the email has been sent.",
        "Never close a card you only added.",
        "Never mark the Deliveries card as done.",
        "Mark the Onboarding card as done with board_update.",
        "Never add a Deliveries card before both members have finished.",
    ])
    def test_every_other_line_is_kept(self, told):
        text = f"You run onboarding.\n- Read the card.\n{told}  Keep it short.\n"
        assert self._written(text) == text.rstrip()

    def test_only_where_it_is_told_to_close_one(self):
        text = "You run onboarding. Do not close the card."
        assert self._written(text, schedule=None) == text, "a workflow that runs at a set time"
        assert self._written(text, tools=["board_list", "board_add"]) == text, "an agent that can't close a card"

    def test_every_other_workflow_is_told_what_it_was(self):
        told = self._told(None)
        assert "Add a card for each thing you do (board_add)." in told
        assert "Mark a card done when it is (board_update), with what came of it." in told


def test_that_it_was_sent_back_is_never_shown():
    from core import events_public
    import inspect
    assert f'"{build_plan.TASK_LEFT_OPEN_SAID}"' in inspect.getsource(events_public)
