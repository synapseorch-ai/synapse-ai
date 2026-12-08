"""The canvas fits its workflow again when the space it has changes, until the person moves the view (F1811).

A workflow opened from a build was fitted while Synapse AI's panel covered the right of the window. Nothing fitted it
again when the panel closed, so it stayed small in the top left corner until someone pressed Fit view.

The OSS frontend has no unit runner, so these hold the parts by their source: what a fit remembers, what forgets it,
and what a tab keeps. `scripts/ui-smoke.py --only canvasrefit` holds the same in a browser.
"""
from __future__ import annotations

import re
from pathlib import Path

CANVAS = (Path(__file__).resolve().parents[3] / "frontend/src/components/orchestration/CanvasWorkbench.tsx").read_text()


def _between(start: str, end: str) -> str:
    at = CANVAS.index(start)
    return CANVAS[at:CANVAS.index(end, at)]


def test_a_fit_remembers_the_space_it_was_made_for():
    assert "fittedIn.current = now.space;" in _between("const fit = useCallback(", "}, [")


def test_the_fit_follows_the_window_and_the_panel_but_not_a_steps_card():
    follow = re.search(r"useEffect\(\(\) => \{\n\s+const was = fittedIn\.current;.*?\}, \[(.*?)\]\);", CANVAS, re.S)
    assert follow, "nothing fits the canvas again when its space changes"
    watched = {name.strip() for name in follow.group(1).split(",")}
    assert {"box.width", "box.height", "localInset"} <= watched
    assert not {"cardOpen", "cardSpace", "cardWidth", "selectedStepId"} & watched


def test_what_the_person_moves_is_theirs():
    assert "fittedIn.current = null;" in _between("const movedByHand = useCallback(", "}, [")
    assert re.search(r"onMove=\{\(event[^)]*\) => \{ if \(event\) movedByHand\(\); \}\}", CANVAS), "a pan or the wheel"
    assert re.search(r"change\.type === 'position'\)\) movedByHand\(\);", CANVAS), "a step dragged, or moved by its arrow keys"
    for button in ("zoomIn", "zoomOut", "zoomTo"):
        assert re.search(rf"{button}=\{{\(z?\) => \{{ movedByHand\(\); ", CANVAS), button
    minimap = CANVAS[:CANVAS.index("<MiniMap\n")][-400:]
    assert "onPointerDownCapture={movedByHand}" in minimap and "onWheelCapture={movedByHand}" in minimap


def test_a_tab_keeps_whether_its_view_was_the_canvass_own():
    assert "fittedIn?: CanvasSpace | null" in CANVAS
    stand = _between("const fitOrStand = useCallback(", "}, [")
    assert "fittedIn.current = at.fittedIn ?? null;" in stand
