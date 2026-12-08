"""The website chat's scrollbar follows the chat's own colours (F1824).

The chat is drawn on a customer's site with the light or dark look they chose, but its scrollbar took the colours of the
app's own page behind it, which is dark unless told otherwise: a black strip down the side of a white chat.
"""
from __future__ import annotations

import re
from pathlib import Path

CSS = (Path(__file__).resolve().parents[3] / "frontend/src/app/embed/[key]/embed.module.css").read_text()


def test_the_scrollbar_is_drawn_in_the_chats_colours():
    shell = re.search(r"^\.shell \{(.*?)^\}", CSS, re.S | re.M).group(1)
    assert "scrollbar-color: var(--edge) transparent;" in shell, "Chrome, Edge and Firefox"
    # Safari reads the app's `::-webkit-scrollbar` rules, through these names.
    assert "--sb-track: transparent;" in shell
    assert "--sb-thumb: var(--edge);" in shell and "--sb-thumb-hover: var(--muted);" in shell
