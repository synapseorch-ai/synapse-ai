"""HTML whose end tags are left out is read as a browser reads it — F1793.

HTML lets a page leave out `</li>`, `</p>`, `</td>` and their kind, and minifiers do. The parser put each such element
inside the one before it: a list of three came out as one item with its words run together, a table's first cell held the
whole row again, and a long list went too deep to read at all.

These hold:
  - an item, paragraph, heading, term, row, cell or table section ends where a browser ends it;
  - a list or table inside an item or cell stays inside it;
  - an end tag whose element a browser has already closed closes nothing else, so a table in a paragraph stays whole;
  - what a browser still hides stays hidden, and text after a hidden element's unwritten end is read;
  - an open `<b>` or its kind, which a browser carries on into the next element with its hiding, is left as it was;
  - a row or cell outside any table ends no other element;
  - XHTML, where every end tag is written, is read as written.

The pages here are made up.
"""
from __future__ import annotations

import time

import pytest

from core.knowledge.parse.html import html_to_markdown


def read(body: str, **kw) -> str:
    return html_to_markdown(f"<!doctype html><html><body>{body}</body></html>", **kw).markdown


@pytest.mark.parametrize("body, said", [
    ("<ul><li>Oars<li>Rope<li>Sail</ul><p>End", "- Oars\n- Rope\n- Sail\n\nEnd"),
    ("<ol><li><p>Oars<li><p>Rope</ol>", "1. Oars\n2. Rope"),
    ("<p>Dear Ada,<p>Your boat is ready.<h2>Hours</h2><p>9 to 5<ul><li>Not Sunday</ul>",
     "Dear Ada,\n\nYour boat is ready.\n\n## Hours\n\n9 to 5\n\n- Not Sunday"),
    ("<p>One<div>Two</div>Three</p>Four", "One\n\nTwo\n\nThree\n\nFour"),
    ("<dl><dt>Dock<dd>Four<dt>Opens<dd>9 am</dl>", "Dock: Four\n\nOpens: 9 am"),
    ("<table><tr><th>Item<th>Price<tr><td>Rope<td>$12<tr><td>Oars<td>$40</table>",
     "| Item | Price |\n|---|---|\n| Rope | $12 |\n| Oars | $40 |"),
    ("<table><caption>Kit<thead><tr><th>Item<th>Price<tbody><tr><td>Rope<td>$12<tfoot><tr><td>All<td>$12</table>",
     "| Item | Price |\n|---|---|\n| Rope | $12 |\n| All | $12 |"),
    ("<h2>Hours<h3>Summer</h3><p>9 to 5", "## Hours\n\n### Summer\n\n9 to 5"),
])
def test_each_ends_where_a_browser_ends_it(body, said):
    assert read(body) == said


@pytest.mark.parametrize("body, said", [
    ("<ul><li>Oars<ul><li>Long<li>Short</ul><li>Rope</ul>", "- Oars Long Short\n- Rope"),
    ("<table><tr><td>Tern<td><table><tr><td>Sail<td>2<tr><td>Oars<td>4</table><tr><td>Heron<td>Oars</table>",
     "Tern\n\n| Sail | 2 |\n|---|---|\n| Oars | 4 |\n\n| Heron | Oars |\n|---|---|"),
])
def test_what_is_inside_one_stays_inside_it(body, said):
    assert read(body) == said


def test_an_end_tag_already_closed_closes_nothing_else():
    # A browser ends the cell's paragraph at the <div>, and passes over the </p> that follows.
    body = "<p>Kit<table><tr><td><p>Rope<div>Blue</div></p><td>$12<tr><td>Oars<td>$40</table>"
    assert read(body) == "Kit\n\n| Rope Blue | $12 |\n|---|---|\n| Oars | $40 |"


@pytest.mark.parametrize("body, said", [
    ("<p hidden>Secret<p>Seen", "Seen"),
    ("<ul><li style='display:none'>Secret<li>Seen</ul>", "- Seen"),
    ("<table><tr hidden><td>Secret<td>Too<tr><td>Seen<td>Also</table>", "| Seen | Also |\n|---|---|"),
    ("<p hidden><button><div>Secret</div></button></p><p>Seen", "Seen"),               # a button holds its paragraph open
    ("<p>Seen<table hidden><tr><td><p>One<div>Two</div></p>Secret</table>", "Seen"),
    ("<div hidden><ul><li>Secret<li>More</ul><p>Last</div>Seen", "Seen"),
    ("<p>Seen<b style='display:none'>Secret<p>Still secret", "Seen"),                   # a browser carries the <b> on
    ("<ul><li>Seen<font style='font-size:0'>Secret<li>Still secret</ul>", "- Seen"),
    ("<p>Seen</p><h3 hidden>Secret<b>more<h2>Still secret</h2></b></h3>", "Seen"),
    ("Seen<dl><dd hidden><dl><dd><b hidden>Secret</dl>Secret<dt>Still secret</dl>", "Seen"),
    ("<p>Seen</p><tr><div hidden>Secret</tr>Still secret</div>", "Seen"),              # no table: no row to end
])
def test_what_a_browser_hides_stays_hidden(body, said):
    assert read(body) == said


def test_xhtml_is_read_as_written():
    body = "<p style='display:none'>Secret<div>Too</div></p><p>Seen</p>"
    assert read(body, xml=True) == "Seen"
    assert read(body) == "Too\n\nSeen"


@pytest.mark.parametrize("one, many", [
    ("<li>Boat", 20_000), ("<p>Boat", 20_000), ("<tr><td>Boat<td>Dock", 10_000), ("<b><div>", 20_000), ("<div><p><span>", 10_000),
])
def test_a_long_one_is_read_and_read_quickly(one, many):
    from core.knowledge.parse.optional_tags import Page

    began = time.process_time()
    soup = Page(f"<table>{one * many}</table>" if one.startswith("<tr") else one * many, "html.parser")
    assert len(soup.find_all(True)) >= many and time.process_time() - began < 10
    if "Boat" in one:
        around = {"<tr": "table", "<li": "ul"}.get(one[:3], "div")
        text = read(f"<{around}>{one * 3000}</{around}>")
        assert text.count("Boat") == 3000
