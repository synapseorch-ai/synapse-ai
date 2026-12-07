"""Every word in a list is kept, in an item or not — F1796.

Only a list's own `<li>`s were read. A sub-list put beside its item rather than inside it, as many editors write it,
items wrapped in a `<div>`, and words beside the items were dropped with nothing said. A definition list kept each term's
first definition only, and read a list inside a definition twice.

These hold:
  - a sub-list, a wrapped item and words outside the items are kept where they stand, and the numbering goes on;
  - each definition of a term is kept with it, and terms that share one each have it;
  - a list inside a definition is read once.

The pages here are made up.
"""
from __future__ import annotations

import pytest

from core.knowledge.parse.html import html_to_markdown


def read(body: str) -> str:
    return html_to_markdown(f"<!doctype html><html><body>{body}</body></html>").markdown


@pytest.mark.parametrize("body, said", [
    ("<ul><li>Oars</li><ul><li>Long</li><li>Short</li></ul><li>Rope</li></ul>", "- Oars\n\n- Long\n- Short\n\n- Rope"),
    ("<ol><li>Cast off</li><p>Mind the step.</p><li>Row</li></ol>", "1. Cast off\n\nMind the step.\n\n2. Row"),
    ("<ul><div><li>Oars</li><li>Rope</li></div></ul>", "Oars\n\nRope"),
    ("<ul>Kit: <b>blue</b><li>Oars</li></ul>", "Kit: blue\n\n- Oars"),
    ("<ul><a href='https://example.com'><li>Oars</li></a><a href='https://example.com/2'><li>Rope</li></a></ul>", "Oars\nRope"),
    ("<ul>\n  <li>Oars</li>\n  <li> </li>\n  <li>Rope</li>\n</ul>", "- Oars\n- Rope"),
    ("<ol><li>Oars</li><li></li><li>Rope</li></ol>", "1. Oars\n3. Rope"),
    ("<ul></ul><p>End</p>", "End"),
])
def test_a_lists_words_are_kept_where_they_stand(body, said):
    assert read(body) == said


@pytest.mark.parametrize("body, said", [
    ("<dl><dt>Opens</dt><dd>9 am</dd><dd>10 am on Sunday</dd><dt>Dock</dt><dd>Four</dd></dl>",
     "Opens: 9 am\n\nOpens: 10 am on Sunday\n\nDock: Four"),
    ("<dl><dt>Heron</dt><dt>Tern</dt><dd>Two seats</dd></dl>", "Heron: Two seats\n\nTern: Two seats"),
    ("<dl><div><dt>Dock</dt><dd>Four</dd></div><div><dt>Opens</dt><dd>9 am</dd></div></dl>", "Dock: Four\n\nOpens: 9 am"),
    ("<dl><dt>Kit</dt><dd><dl><dt>Oars</dt><dd>Two</dd></dl></dd></dl>", "Kit: Oars\nTwo"),
    ("<dl><dt>Dock</dt></dl>", "Dock"),
    ("<dl><dd>Four</dd></dl>", "Four"),
    ("<dl><p>At the yard</p><dt>Dock</dt><dd>Four</dd></dl>", "At the yard\n\nDock: Four"),
    ("<dl><dt>Dock</dt><dd></dd><dt>Opens</dt><dd>9 am</dd></dl>", "Dock\n\nOpens: 9 am"),
])
def test_a_terms_definitions_are_kept_with_it(body, said):
    assert read(body) == said
