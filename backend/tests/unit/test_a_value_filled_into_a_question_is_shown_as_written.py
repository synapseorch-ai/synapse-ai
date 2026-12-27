"""A value filled into a person's question is shown as written (F1828).

A Human step's question is the author's words with the run's values filled in (`{{ state.x }}`, `{{ global.x }}`). The
app drew the whole of it as Markdown, so a draft a model wrote with `**` marks and a "Subject:" line in it read bold
and clean on the card, while the send that read the same state value sent the marks as they were: what the person
approved was not what went out.

The rule: a text the run filled in is shown character for character, its own marks and line breaks kept, and the
author's own words keep reading as Markdown. The run says which is which. Its live event carries `prompt_parts`, and
the run's read carries `human_prompt_parts`: the author's words and each filled value in order, which joined are the
question exactly (`prompt`, `human_prompt`, which every other door reads as before). The app draws a filled value as a
span of its own text (`markdownValues.questionSource`, `asWritten`), and uses the parts only when they spell the
question it shows. Synapse AI's own questions, written in Markdown on purpose, carry none.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import types
from pathlib import Path

import pytest
from _fakes import seed as S

from tests.unit.test_a_failed_child_fails_its_parent import driver, worker  # noqa: F401 — fixtures
from tests.unit.test_a_root_reads_running_while_its_child_works import _three_levels

ROOT = Path(__file__).resolve().parents[3]
FRONTEND = ROOT / "frontend"
SRC = FRONTEND / "src"

DRAFT = ("**Subject: Your Harbor & Pine weekly update**\n\nThis week we welcomed **1 new office**.\n\n"
         "**Coffee tip of the week:** use filtered water.\n\nWarmly,\nThe Harbor & Pine team")
ASK = "This week's newsletter is ready. **Review** it below:\n\n{{ state.draft }}"
LEAD = "This week's newsletter is ready. **Review** it below:\n\n"


def _server():
    return types.SimpleNamespace(agent_sessions={}, memory_store=None, tool_router={})


def _orch(orch_id: str, prompt: str = ASK) -> dict:
    return S.make_orchestration(id=orch_id, entry_step_id="review", steps=[
        {"id": "review", "name": "Review", "type": "human", "human_prompt": prompt,
         "human_fields": [{"name": "approved", "type": "boolean", "label": "Send it?"}],
         "output_key": "review", "next_step_id": None},
    ])


async def _asked(orch: dict, state: dict | None = None) -> dict:
    """Run `orch` to its question: the live event."""
    from core.models_orchestration import Orchestration
    from core.orchestration.engine import OrchestrationEngine

    await S.seed_orchestrations([orch])
    engine = OrchestrationEngine(Orchestration.model_validate(orch), _server())
    events = [e async for e in engine.run("go", run_id=f"run_{orch['id']}",
                                          initial_state={"draft": DRAFT} if state is None else state)]
    assert events[-1]["type"] == "human_input_required"
    return events[-1]


class TestTheQuestionSaysWhichWordsWereFilledIn:
    def test_the_parts_join_to_the_question_each_value_apart(self):
        from core.orchestration.steps import SECRET_NOT_SHOWN, question_parts, render_state_refs

        text = ("Check **this**:\n\n{{ state.draft }}\n\nTone {{global.tone}}, key {{ global.KEY }}, kept {{ x }}, "
                "gap {{state.nothing}}, card {{ state.card }}.")
        state = {"draft": DRAFT, "card": {"to": "ana@example.com"}}
        variables = {"tone": "warm", "KEY": "not-a-real-key"}
        parts = question_parts(text, state, variables, {"KEY"})
        # An object is the one value read another way: in plain lines, on lines of its own (F1894).
        assert "".join(p["text"] for p in parts) == render_state_refs(text, state, variables, {"KEY"}).replace(
            '{"to": "ana@example.com"}', "\nTo: ana@example.com\n")
        assert [p["text"] for p in parts if p.get("filled")] == [
            DRAFT, "warm", SECRET_NOT_SHOWN, "(no value yet: no step has written state.nothing)",
            "\nTo: ana@example.com\n"]
        said = [p["text"] for p in parts if not p.get("filled")]
        assert said[0] == "Check **this**:\n\n" and any("kept {{ x }}" in s for s in said), \
            "the author's words, a bare reference left as written among them"

    def test_two_values_side_by_side_stay_two(self):
        from core.orchestration.steps import question_parts

        parts = question_parts("{{state.a}}{{state.b}}", {"a": "**one**", "b": "two"})
        assert parts == [{"text": "**one**", "filled": True}, {"text": "two", "filled": True}]

    @pytest.mark.parametrize("text", ["Approve?", "Approve {{ x }}?", "Approve{{ state.empty }}?"])
    def test_a_question_with_nothing_filled_in_has_no_parts(self, text):
        from core.orchestration.steps import question_parts

        assert question_parts(text, {"empty": ""}) is None


class TestTheRunAsksWithItsParts:
    async def test_the_live_event_carries_the_draft_as_one_value(self):
        asked = await _asked(_orch("orch_f1828_event"))
        assert asked["prompt"] == LEAD + DRAFT, "every other door reads the question as before"
        assert asked["prompt_parts"] == [{"text": LEAD}, {"text": DRAFT, "filled": True}]

    async def test_a_question_with_nothing_filled_in_says_no_parts(self):
        asked = await _asked(_orch("orch_f1828_plain", prompt="Send the **draft**?"))
        assert asked["prompt"] == "Send the **draft**?" and "prompt_parts" not in asked

    async def test_synapse_ais_own_question_carries_none(self):
        """Synapse AI writes its own questions in Markdown on purpose (its plan, its change): drawn as they are."""
        from core.native_builder import identity

        async def ids():
            return ["orch_f1828_builder"]

        identity.set_builder_ids(ids)
        try:
            asked = await _asked(_orch("orch_f1828_builder"))
        finally:
            identity.set_builder_ids(None)
        assert asked["prompt"] == LEAD + DRAFT and "prompt_parts" not in asked


class TestAWaitingRunIsReadWithItsParts:
    async def test_a_run_read_later_says_the_same_parts(self):
        from core.orchestration.pauses import asked_parts
        from core.orchestration.state import SharedState

        asked = await _asked(_orch("orch_f1828_read"))
        run = (await SharedState.restore("run_orch_f1828_read")).run
        assert await asked_parts(run) == asked["prompt_parts"]

    async def test_a_question_read_again_differently_has_none(self):
        """A workspace variable changed while the run waits: the question read again is not the one it asked, so the
        page draws the recorded words as before rather than parts of another question."""
        from core.orchestration.pauses import asked_parts
        from core.orchestration.state import SharedState

        await _asked(_orch("orch_f1828_moved"))
        run = (await SharedState.restore("run_orch_f1828_moved")).run
        run.shared_state["draft"] = "Another draft"
        assert await asked_parts(run) is None


class TestANestedQuestionIsReadFromTheRunThatAsked:
    async def test_two_levels_down(self, driver):
        """The root records the question a run nested two levels under it asked; its parts are read from that run,
        in process and on the fleet alike."""
        from core.orchestration.pauses import asked_parts
        from core.orchestration.state import SharedState

        l1 = await _three_levels("orch_f1828n", [
            {"id": "ask", "name": "Review", "type": "human", "human_prompt": "Review **it**:\n\n{{ state.user_input }}",
             "output_key": "review", "next_step_id": None}], "ask")
        assert await driver.start(l1, "run_f1828n") == "paused"
        root = (await SharedState.restore("run_f1828n")).run
        assert root.human_prompt == "Review **it**:\n\ngo"
        assert await asked_parts(root) == [{"text": "Review **it**:\n\n"}, {"text": "go", "filled": True}]


class TestTheJournalKeepsTheQuestion:
    def test_an_oversized_question_lets_go_of_its_parts_first(self):
        from core.orchestration import journal

        big = "word " * 4_000
        event = {"type": "human_input_required", "prompt": big,
                 "prompt_parts": [{"text": big, "filled": True}], "run_id": "run_x"}
        shrunk = journal._shrink(event)
        assert shrunk["prompt"] == big and "prompt_parts" not in shrunk


# ── the app ─────────────────────────────────────────────────────────────────────────────────────────────────────────

VALUES = SRC / "components" / "ui" / "markdownValues.ts"


@pytest.fixture(scope="module")
def drawn():
    """`drawn(text, parts)`: how the app's Markdown draws a question from its parts (`questionSource`, `asWritten`),
    as the hast tree's filled spans, strong words, links and code; None when the parts are not used.

    Drawing needs the app's own Markdown packages (unified, remark), which a backend-only install doesn't have: a
    case that draws is skipped there, saying so, while a case the parts are refused for runs everywhere."""
    exe = shutil.which("node")
    if exe is None:
        pytest.skip("node is not on PATH: the renderer is TypeScript")

    def run(text: str, parts) -> dict | None:
        program = f"""
import * as M from {json.dumps(VALUES.as_uri())};
const q = M.questionSource({json.dumps(text)}, {json.dumps(parts)});
let out = null;
if (q) {{
  let unified, remarkParse, remarkGfm, remarkRehype;
  try {{
    ({{ unified }} = await import('unified'));
    remarkParse = (await import('remark-parse')).default;
    remarkGfm = (await import('remark-gfm')).default;
    remarkRehype = (await import('remark-rehype')).default;
  }} catch (e) {{
    if (e.code !== 'ERR_MODULE_NOT_FOUND') throw e;
    console.log(JSON.stringify({{ missing: String(e.message).split('\\n')[0] }}));
    process.exit(0);
  }}
  const p = unified().use(remarkParse).use(remarkGfm).use(M.asWritten(q.values)).use(remarkRehype);
  const tree = await p.run(p.parse(q.source));
  out = {{ values: [], strong: [], hrefs: [], code: [] }};
  const text = (n) => n.type === 'text' ? n.value : (n.children || []).map(text).join('');
  const walk = (n) => {{
    if (n.type === 'element') {{
      if (n.properties && 'dataAsWritten' in n.properties) out.values.push({{ text: text(n), cls: n.properties.className }});
      if (n.tagName === 'strong') out.strong.push(text(n));
      if (n.tagName === 'a') out.hrefs.push(n.properties.href);
      if (n.tagName === 'code') out.code.push(text(n));
    }}
    (n.children || []).forEach(walk);
  }};
  walk(tree);
}}
console.log(JSON.stringify(out));
"""
        done = subprocess.run([exe, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e",
                               program], capture_output=True, text=True, timeout=60, cwd=FRONTEND)
        assert done.returncode == 0, done.stderr[-3000:]
        got = json.loads(done.stdout)
        if isinstance(got, dict) and "missing" in got:
            pytest.skip(f"the app's Markdown packages are not installed (npm ci in frontend/): {got['missing']}")
        return got
    return run


PARTS = [{"text": LEAD}, {"text": DRAFT, "filled": True}]


class TestTheAppDrawsAValueAsWritten:
    def test_the_draft_keeps_its_marks_and_the_authors_words_their_markdown(self, drawn):
        got = drawn(LEAD + DRAFT, PARTS)
        assert [v["text"] for v in got["values"]] == [DRAFT], "the value, character for character"
        assert "whitespace-pre-wrap" in got["values"][0]["cls"], "its own line breaks"
        assert got["strong"] == ["Review"], "the author's bold, and none of the value's"

    def test_a_value_inside_the_authors_link_and_code_is_its_text(self, drawn):
        url, name = "https://harborpine.example/news?w=49", "**weekly**"
        text = f"Open [the page]({url}) and check `{name}`."
        parts = [{"text": "Open [the page]("}, {"text": url, "filled": True}, {"text": ") and check `"},
                 {"text": name, "filled": True}, {"text": "`."}]
        got = drawn(text, parts)
        assert got["hrefs"] == [url] and got["code"] == [name] and got["strong"] == []

    @pytest.mark.parametrize("parts", [
        None, [], [{"text": LEAD}, {"text": DRAFT}],
        [{"text": LEAD}, {"text": "an older draft", "filled": True}],
        "not a list", [{"words": LEAD}],
    ], ids=["none", "empty", "nothing-filled", "another-question", "not-a-list", "no-text"])
    def test_parts_that_do_not_spell_the_question_are_not_used(self, drawn, parts):
        assert drawn(LEAD + DRAFT, parts) is None

    def test_words_that_hold_a_marks_own_characters_are_drawn_as_before(self, drawn):
        mark = "\ue000" + "0" + "\ue001"
        assert drawn(LEAD + mark + DRAFT, [{"text": LEAD + mark}, {"text": DRAFT, "filled": True}]) is None


def _source(rel: str) -> str:
    return (SRC / rel).read_text()


class TestEveryPageDrawsTheQuestionFromItsParts:
    def test_the_card(self):
        """`ApprovalCard` is the run page's, Home's Needs you, the Waiting drawer's, Synapse AI's card and the
        editor's setup card."""
        card = _source("components/run/ApprovalCard.tsx")
        assert "<Question text={run.humanPrompt ?? ''} parts={run.humanPromptParts}" in card
        assert "<Markdown breaks>{run.humanPrompt" not in card

    def test_the_cards_context_is_a_value_shown_as_written(self):
        card = _source("components/run/ApprovalCard.tsx")
        assert "<Markdown>{run.humanContext}</Markdown>" not in card
        start = card.index("{run.humanContext && (")
        assert "whitespace-pre-wrap" in card[start:card.index("</figure>", start)]

    def test_the_question_draws_its_values_through_the_kit(self):
        question = _source("components/run/Question.tsx")
        assert "questionSource(text, parts)" in question and "values={filled.values}" in question
        kit = _source("components/ui/markdown.tsx")
        assert "asWritten(values)" in kit
        assert kit.index("asWritten(values)") < kit.index("keepLineBreaks]", kit.index("asWritten(values)")), \
            "a value is put in before line breaks are kept, so its own lines are never split"

    def test_the_runs_read(self):
        assert "humanPromptParts: data.waiting_for_human ? (data.human_prompt_parts ?? null) : null" in \
            _source("lib/runHost.tsx")
        assert "humanPromptParts?:" in _source("components/run/model.ts")

    def test_the_editor_reads_them_live_and_from_the_record(self):
        tab = _source("components/settings/OrchestrationTab.tsx")
        assert "setHumanPromptParts(data.prompt_parts ?? null)" in tab
        assert tab.count("setHumanPromptParts(data.human_prompt_parts ?? null)") == 2
        assert "humanPromptParts," in tab[tab.index("const waitingRecord"):]

    def test_the_chat(self):
        page = _source("app/(app)/page.tsx")
        assert "prompt_parts: data.prompt_parts," in page
        turn = page[page.index("Human Input Required"):]
        assert "<Question text={msg.content} parts={msg.data?.prompt_parts}" in turn[:1500]
