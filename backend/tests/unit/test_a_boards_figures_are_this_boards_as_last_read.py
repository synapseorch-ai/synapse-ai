"""A board's figures on a screen are this board's, as it was last read (F1786, F1787).

The canvas's top bar counts the workflow's open and claimed cards beside the panel that shows them, and each read the
board on its own half-minute timer: a card added in the panel showed there at once while the bar kept its old number.
The panel now hands each read of its board to the bar, so the two never disagree (F1786).

An agent's Boards section kept the last agent's shared boards until the next agent's were read, so opening a second
agent showed, for a moment, how many boards the first one uses (F1787). What it read is kept with the agent it was read
for.
"""
from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend/src/components"


def _body(path: str, start: str, end: str) -> str:
    text = (SRC / path).read_text()
    text = text[text.index(start):]
    return text[:text.index(end)]


class TestTheBarCountsWhatThePanelShows:
    def test_every_read_of_the_open_board_is_handed_on(self):
        load = _body("boards/BoardView.tsx", "const load = useCallback(", "}, [api, refKey, q]);")
        assert "const read = await api.open(boardRef, { q });" in load
        assert "setPage(read);" in load and "onReadRef.current?.(read.board);" in load

    def test_the_panel_hands_it_to_the_bar(self):
        assert 'layout="panel" onRead={onRead} />' in (SRC / "boards/BoardPanel.tsx").read_text()
        tab = (SRC / "settings/OrchestrationTab.tsx").read_text()
        assert "onRead={(b) => setBoardRead({ id: boardWorkflowId, count: b.open + b.claimed })}" in tab


class TestAnAgentsBoardsAreItsOwn:
    def test_what_was_read_is_kept_with_the_agent_it_was_read_for(self):
        section = (SRC / "boards/AgentBoards.tsx").read_text()
        assert "const shared = read && read.agentId === agentId ? read.boards : null;" in section
        assert "setRead({ agentId, boards })" in section and "setRead({ agentId, boards: [] })" in section
        assert "setShared" not in section
