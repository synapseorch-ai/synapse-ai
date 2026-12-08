"""Leaving Workflows asks while any tab holds unsaved work, whichever tab is in front (F1821).

The editor takes a menu click and asks before unsaved work is lost. With a run's tab in front there is no editor on the
page, so the menu left at once and another tab's edits were gone. And a link to a run counted as one that opens a tab,
though that is only so inside the page: the same link in the bell or the help panel leaves it.

`scripts/ui-smoke.py --only leavebehind` holds both in a browser.
"""
from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend/src/components"
PAGE = (SRC / "workflows/WorkflowTabs.tsx").read_text()
EDITOR = (SRC / "settings/OrchestrationTab.tsx").read_text()


def test_the_page_asks_while_a_run_is_in_front():
    assert "useLeavingLinks(front?.kind === 'run' && behindDirty, opensTab, setLeaving);" in PAGE
    assert "open={leaving !== null}" in PAGE


def test_the_editor_asks_through_the_same_rule():
    assert "useLeavingLinks(leaveAsks, " in EDITOR
    assert "document.addEventListener('click'" not in EDITOR, "one rule for which clicks leave the page"


def test_a_link_opens_a_tab_only_from_inside_the_page():
    assert "!!shellRef.current?.contains(link) && tabLink(url) !== null" in PAGE
