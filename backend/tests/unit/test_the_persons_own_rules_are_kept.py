"""The person's own rules for what a step writes reach its prompt in their words (F1887).

Asked for a draft that must "never promise delivery", a planner wrote "never promise delivery dates beyond what the
catalogue states": a rule with a way out the person did not give, and the draft took it. Nothing compared the two. Now a
short rule said with never, only or exact is looked for in the prompts, word for word, with nothing after it that
narrows it. One that is missing or reworded is sent back once; if the next plan still lacks it, the card says so.

Near misses ask nothing: a rule about how the thing is built, run or sent, a time, a phrase that only holds the word,
text the person quotes, and a plan in which no model writes.
"""
from __future__ import annotations

import pytest

import core.builder_tools  # noqa: F401 — loads the builder's modules in the product's order
from core.events_public import PRIVATE_STATE_PREFIXES
from core.native_builder import objects as O
from core.native_builder import persons_rules as R

ASK = ("Create a workflow for incoming quote requests. Match by exact SKU only. Draft a reply from the catalogue and "
       "never promise delivery. I approve it before anything goes out. Manual start only, no schedules.")
RULES = ["Match by exact SKU only", "never promise delivery"]


def _plan(prompt: str, *, kind: str = "llm", purpose: str | None = None) -> O.Plan:
    agent = [{"name": "Writer", "purpose": purpose}] if purpose is not None else []
    step = {"id": "draft", "type": kind, "name": "Draft", "does": "Drafts", "prompt": prompt, "next": "end",
            **({"agent": "Writer"} if purpose is not None else {}), **({"tool": "lookup"} if kind == "tool" else {})}
    return O.Plan.from_draft({"kind": "create", "title": "T", "summary": "S", "steps": [step], "agents": agent})


class TestWhatIsARule:
    def test_the_two_in_an_ordinary_ask(self):
        assert R.rules(ASK) == RULES

    @pytest.mark.parametrize("words, rule", [
        ("Write it in exactly three bullet points.", "Write it in exactly three bullet points"),
        ("- Use only facts from the notes\n- Be brief", "Use only facts from the notes"),
        ("Be warm, but never mention a competitor.", "never mention a competitor"),
    ])
    def test_said_other_ways(self, words, rule):
        assert R.rules(words) == [rule]

    @pytest.mark.parametrize("words", [
        "", "Draft a weekly summary of my notes.",
        "Never change my existing workflows.", "Only build one workflow.", "Never send anything without my approval.",
        "Run it only on Mondays.", "Start at exactly 9am.", "Manual only.", "It should only use the Gmail app.",
        "Not only the totals but the trend too.", "It's the only sheet I have.", "Make it a read-only report.",
        "Never mind the last message.", 'When someone writes "never call me", tag it.',
        "Draft a summary for only those customers in the north region who ordered more than twice last quarter.",
    ])
    def test_what_is_not_one(self, words):
        assert R.rules(words) == []

    def test_a_long_paste_is_not_read_as_a_list_of_rules(self):
        assert len(R.rules("\n".join(f"Never say word{i}." for i in range(40)))) <= R.MOST


class TestWhatKeepsIt:
    @pytest.mark.parametrize("prompt", [
        "Match by exact SKU only. Never promise delivery.",
        "Rules:\n- match by **exact SKU** only\n- Never promise delivery\nThen write the reply.",
        "Match by exact SKU only, and never promise delivery, and be brief.",
        # A dash ends the rule as a full stop does (F1902).
        "Match by exact SKU only — it never guesses. Never promise delivery — only say what the catalogue states.",
        "Match by exact SKU only – no guesses. Never promise delivery - a person confirms the dates.",
        "Match by exact SKU only. Never promise delivery—leave the dates to a person.",
    ])
    def test_their_words_as_they_said_them(self, prompt):
        assert R.dropped(_plan(prompt), RULES) == []

    @pytest.mark.parametrize("prompt", [
        "Match by exact SKU only. Never promise delivery dates or availability beyond what the catalogue states.",
        "Match by exact SKU only. Never promise delivery unless the item is in stock.",
        "Match by exact SKU only. Never promise delivery, except for stocked items.",
        "Match by exact SKU only. Never promise delivery or stock beyond the catalogue.",
        "Match by exact SKU only. Never promise delivery — except for stocked items.",
        "Match by exact SKU only. Never promise delivery - unless the item is in stock.",
        "Match by exact SKU only. Never promise delivery—but a stocked item may have a date.",
        "Match by exact SKU only. Never promise delivery — only when the item is in stock.",
        "Match by exact SKU only. Never promise delivery-date changes.",
        "Match by exact SKU only. Avoid promising delivery.",
        "Match by exact SKU only.",
    ])
    def test_a_rule_reworded_narrowed_or_left_out_is_dropped(self, prompt):
        assert R.dropped(_plan(prompt), RULES) == ["never promise delivery"]

    def test_a_new_agents_purpose_may_hold_it(self):
        plan = _plan("Draft the reply.", kind="agent", purpose="Drafts replies. Match by exact SKU only. "
                                                              "Never promise delivery.")
        assert R.dropped(plan, RULES) == []

    def test_a_plan_in_which_no_model_writes_has_nowhere_to_keep_it(self):
        assert R.dropped(_plan("", kind="tool"), RULES) == []


class TestOnceThenSaid:
    def test_it_goes_back_once_naming_the_rule(self):
        state: dict = {"user_message": ASK}
        plan = _plan("Match by exact SKU only. Never promise delivery dates.")
        [issue] = R.issues(plan, state)
        assert '"never promise delivery"' in issue and "word for word" in issue
        assert R.issues(plan, state) == [], "a second plan is built"
        [line] = R.card_lines(plan, state)
        assert '"never promise delivery"' in line

    def test_a_plan_that_keeps_them_says_nothing(self):
        state: dict = {"user_message": ASK}
        plan = _plan("Match by exact SKU only. Never promise delivery.")
        assert R.issues(plan, state) == [] and R.card_lines(plan, state) == []
        assert R.SENT_BACK not in state

    def test_that_it_went_back_is_the_runs_own_business(self):
        assert R.SENT_BACK.startswith(PRIVATE_STATE_PREFIXES)


async def test_the_check_and_the_card_both_use_it(client, monkeypatch):
    """Through the plan's own check, as the builder runs it."""
    from core.models_orchestration import OrchestrationRun
    from core.native_builder import build_plan
    from core.orchestration.engine import live

    class _Server:
        agent_sessions: dict = {}
        tool_router: dict = {}

    def draft(prompt):
        return {"kind": "create", "title": "Quotes", "summary": "Drafts a reply.", "steps": [
            {"id": "draft", "type": "llm", "name": "Draft", "does": "Drafts", "prompt": prompt, "next": "end"}]}

    run = OrchestrationRun(run_id="builder_f1887", orchestration_id="orch_native_builder",
                           shared_state={"intent": "create", "user_message": ASK})
    with live(run):
        first = await build_plan.examine(draft("Draft it from {{state.user_input}}. Match by exact SKU only."),
                                         _Server(), state=run.shared_state)
        kept = await build_plan.examine(
            draft("Draft it from {{state.user_input}}. Match by exact SKU only. Never promise delivery."),
            _Server(), state=run.shared_state)
    assert any("never promise delivery" in e for e in first.errors)
    assert kept.errors == []
