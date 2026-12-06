"""The editor calls a step's agent missing only once it has read the agents (F1785).

A workflow's editor starts with no agents and reads them as it opens. Until that read answered, every Agent step was
marked "The selected agent no longer exists", its card said "No agent selected", and Run now was off: on a workflow
Synapse AI had just built, the first thing a person saw was an error that was not one. The read can take seconds, since
it also checks whether each agent's model can answer.

`validateOrchestration` already skips the check for a caller with no agent list. These hold that the editor has none
until the read answers, everywhere it checks (the canvas, a step's card, Save and Run now), and that after the read a
missing agent is still an error. The engine refuses such a run either way. `scripts/ui-smoke.py --only agentsunread`
holds the same in a browser.
"""
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend/src/components"
TAB = (SRC / "settings/OrchestrationTab.tsx").read_text()
CHECKERS = {name: (SRC / "orchestration" / name).read_text()
            for name in ("CanvasWorkbench.tsx", "StepConfigPanel.tsx", "useWorkflowGraph.ts")}


def test_only_a_read_that_answered_with_a_list_counts():
    read = TAB[TAB.index("fetch('/api/agents')"):]
    read = read[:read.index(".catch(")]
    assert re.search(r"if \(!Array\.isArray\(data\)\) return;\s+setAgents\(data\);\s+setAgentsRead\(true\);", read), read


def test_save_and_run_now_check_against_the_agents_read():
    assert "const checkedAgents = agentsRead ? agents : undefined;" in TAB
    assert re.findall(r"validateOrchestration\((\w+), (\w+)\)", TAB) == [("saved", "checkedAgents"), ("draft", "checkedAgents")]


def test_the_canvas_and_a_steps_card_are_told():
    assert TAB.count("agentsRead={agentsRead}") == 2
    for name, text in CHECKERS.items():
        assert "agentsRead = true" in text, f"{name}: a host that says nothing has its agents, as before"
        assert "validateOrchestration(orchestration, agentsRead ? agents : undefined)" in text, name


def test_a_step_whose_agent_is_not_read_yet_is_not_said_to_have_none():
    graph = CHECKERS["useWorkflowGraph.ts"]
    assert "agentName: agent?.name ?? (!agentsRead && step.agent_id ? 'Loading agent…' : undefined)," in graph
