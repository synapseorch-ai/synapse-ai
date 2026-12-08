"""A built workflow that runs only while its board has an open task closes the task it takes (F1818).

Such a workflow takes a task, drafts an email, asks a person and sends it. If no step then closes the task, it is open
again when the run ends, and the next check does it all a second time: the same customer gets a second welcome. A plan
like that goes back to the planner once, and if the next plan still closes nothing, its card says so. An agent of such
a workflow is told to close the card it claimed, and never one it only added to another board.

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


class TestNearMisses:
    @pytest.mark.parametrize("does", [
        "Closes the Onboarding board card now that the welcome has been sent",
        "Marks the task as done",
        "Mark the Onboarding task complete with what was sent",
        "Completes the claimed card",
        "Updates the card's status to done",
        "Resolves the ticket it claimed",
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

    def test_every_other_workflow_is_told_what_it_was(self):
        told = self._told(None)
        assert "Add a card for each thing you do (board_add)." in told
        assert "Mark a card done when it is (board_update), with what came of it." in told


def test_that_it_was_sent_back_is_never_shown():
    from core import events_public
    import inspect
    assert f'"{build_plan.TASK_LEFT_OPEN_SAID}"' in inspect.getsource(events_public)
