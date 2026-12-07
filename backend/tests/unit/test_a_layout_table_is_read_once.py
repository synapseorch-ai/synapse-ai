"""A table inside a table is read once, and one that only lays out a page is read as its content — F1792.

Emails are laid out in tables, often six or seven deep. A table's rows were found at any depth under it, so each table
inside another was read again as rows of every one around it: seven deep, each sentence was stored 28 times. Paragraphs
in one cell were joined with nothing between them ("Dear Ada,Your boat is ready.").

These hold:
  - words are kept once, however deep the tables around them go, in the order a reader meets them;
  - a row that holds another table, and a table of one column with no heading cell, are read as their content, so the
    paragraphs, headings and lists inside keep their shape;
  - a table of facts stays a table, its rows side by side, inside a layout or not;
  - blocks in one cell, list item or heading have a space between them, and words that run on inline do not.

The messages here are made up.
"""
from __future__ import annotations

import pytest

from core.knowledge.parse.html import html_to_markdown

LETTER = "<h2>Harbor &amp; Pine</h2><p>Dear Ada,</p><p>Your boat is ready.</p><ul><li>Oars</li><li>Rope</li></ul>"
FACTS = "<table><tr><th>Item</th><th>Price</th></tr><tr><td>Rope</td><td>$12</td></tr><tr><td>Oars</td><td>$40</td></tr></table>"
FACTS_READ = "| Item | Price |\n|---|---|\n| Rope | $12 |\n| Oars | $40 |"


def read(body: str) -> str:
    return html_to_markdown(f"<html><body>{body}</body></html>", scripts=False).markdown


def around(inner: str, times: int) -> str:
    for _ in range(times):
        inner = f'<table role="presentation"><tbody><tr><td align="center">{inner}</td></tr></tbody></table>'
    return inner


@pytest.mark.parametrize("deep", [1, 2, 7, 40])
def test_words_are_kept_once_however_deep(deep):
    assert read(around(LETTER, deep)) == "## Harbor & Pine\n\nDear Ada,\n\nYour boat is ready.\n\n- Oars\n- Rope"


@pytest.mark.parametrize("deep", [0, 1, 5])
def test_a_table_of_facts_stays_one(deep):
    assert read(around(f"<p>Your order</p>{FACTS}", deep)) == f"Your order\n\n{FACTS_READ}"


def test_two_columns_laid_out_as_tables_are_read_one_after_the_other():
    row = f"<table><tr><td>{around('<p>Pick up</p><p>Dock 4</p>', 1)}</td><td>{around('<p>Opens</p><p>9 am</p>', 1)}</td></tr></table>"
    assert read(row) == "Pick up\n\nDock 4\n\nOpens\n\n9 am"


def test_a_column_of_rows_with_no_heading_cell_is_read_as_its_rows():
    assert read("<table><tr><td><h3>Hours</h3></td></tr><tr><td></td></tr><tr><td>9 am to 5 pm</td></tr></table>") == \
        "### Hours\n\n9 am to 5 pm"


def test_a_column_with_a_heading_cell_stays_a_table():
    assert read("<table><tr><th>Boats</th></tr><tr><td>Heron</td></tr></table>") == "| Boats |\n|---|\n| Heron |"


def test_rows_of_facts_around_a_row_that_holds_a_table_stay_rows():
    body = ("<table><tr><th>Boat</th><th>Kit</th></tr><tr><td>Heron</td><td>Oars</td></tr>"
            "<tr><td>Tern</td><td><table><tr><td>Sail</td><td>2</td></tr></table></td></tr></table>")
    assert read(body) == "| Boat | Kit |\n|---|---|\n| Heron | Oars |\n\nTern\n\n| Sail | 2 |\n|---|---|"


@pytest.mark.parametrize("body,said", [
    ("<table><tr><td><p>Dear Ada,</p><p>Ready.</p></td><td>Dock 4</td></tr></table>", "| Dear Ada, Ready. | Dock 4 |\n|---|---|"),
    ("<ul><li><p>Oars</p><p>Two</p></li></ul>", "- Oars Two"),
    ("<ul><li>Oars<ul><li>Long</li><li>Short</li></ul></li></ul>", "- Oars Long Short"),
    ("<h2><div>Harbor</div><div>Hours</div></h2>", "## Harbor Hours"),
    ("<a href='https://example.com'><div>Heron</div><div>$40</div></a>", "Heron\n$40"),
    ("<ul><li>O<b>ar</b>s<i>,</i> two</li></ul>", "- Oars, two"),
    ("<p>One<br><br>Two</p>", "One\n\nTwo"),
])
def test_blocks_have_a_space_between_them_and_inline_words_do_not(body, said):
    assert read(body) == said


def test_a_long_run_of_layout_rows_is_read_quickly():
    import time

    rows = "".join(f"<tr><td>{around(f'<p>Boat {n}</p>', 4)}</td></tr>" for n in range(2000))
    began = time.process_time()
    text = read(f"<table>{rows}</table>")
    assert text.count("Boat ") == 2000 and time.process_time() - began < 10
