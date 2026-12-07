"""A page written to keep its reader busy costs little time and little memory, and a deep one is still read (F1798).

A crawl reads pages in the server's own process, and anyone can write a page. What a parser does per character, per rule
or per element must not multiply: a page of some hundred kilobytes would hold the server for hours, or fill its memory.
"""
from __future__ import annotations

import sys
import tracemalloc

import pytest

from core.knowledge.parse.html import html_to_markdown

WORDS = "Your boat is ready at Harbor & Pine."
AWAY = "position:absolute;left:-9999px"
PAGE = f"<p class=x id=y>{WORDS}</p>" * 300


def _sheet(css: str, body: str = PAGE) -> str:
    return f"<html><head><style>{css}</style></head><body>{body}</body></html>"


SLOW = {
    "a quote left open, full of escapes": _sheet('"\\' * 45_000),
    "and cut off in one": _sheet('"\\' * 45_000 + "\\"),
    "one rule's declarations, on every element": _sheet("*{" + "top:1px;" * 9_000 + "}", "<b>x</b>" * 9_000),
    "declarations that may apply": _sheet(f"p{{{AWAY}}}p:foo{{" + "top:1px;" * 9_000 + "}"),
    "a long value, on every element": _sheet("p{color:rgb(" + "1," * 150_000 + ")}"),
    "selectors that name nothing, read again in each block": _sheet("::x," * 900 + "a{" + "@media x{top:0}" * 12_000 + "}"),
    "a long attribute, looked through by every rule": _sheet("[title*=b]{top:0}" * 11_000, f"<p title='{'c ' * 120_000}'>x"),
    "many classes, looked through by every rule": _sheet(".a.b{top:0}" * 11_500, f"<p class='a {'c ' * 90_000}'>x"),
    "gaps between elements, walked by every rule": _sheet("p:first-child{top:0}" * 11_500, "<div>" + "a<!---->" * 9_000 + "<p>x"),
    "hidden words inside hidden words": _sheet(f"b{{{AWAY}}}", "<b>a" * 4_000),
    "rows in a table, in a table, in a table": "<table><tr><td>a" * 200 + "<tr><td>b</td></tr>" * 12_000,
    "cells in elements left open": "<table>" + "<span>" * 5_000 + "<td>" * 40_000,
    "end tags in elements left open": "<p><button>" + "<span>" * 5_000 + "</p><i></i>" * 20_000,
    "a hidden page's parts that may show": "<body style=visibility:hidden>" + "<div style=visibility:visible>" * 5_000,
}

BIG = {
    "a nested rule that names its parent many times": _sheet("." + "a" * 3_900 + "{" + "&" * 30_000 + "{top:0}}"),
    "layers inside a layer with a long name": _sheet(
        "@layer " + "a" * 30_000 + "{@layer " + ",".join(f"b{i}" for i in range(5_000)) + ";}"),
    "a variable used many times": f"<p style='--a:{'x' * 40_000};opacity:{'var(--a) ' * 4_000}'>x",
    "and in many declarations": f"<p style='--a:{'x' * 9_000};{'opacity:var(--a);' * 9_000}('>x",
    "terms that share many definitions": f"<dl>{'<dt>a</dt>' * 3_000}{'<dd>b</dd>' * 3_000}</dl>",
    "a long term with many definitions": f"<dl><dt>{'a' * 60_000}</dt>{'<dd>b</dd>' * 3_000}</dl>",
    "one wide row above many short ones": f"<table><tr>{'<td>a</td>' * 4_000}</tr>{'<tr><td>a</td><td>b</td></tr>' * 4_000}</table>",
}


def _read(html: str, scripts: bool = True) -> str:
    try:
        return html_to_markdown(html, scripts=scripts).markdown
    except RecursionError:  # deeper than it reads: said at once, and the crawl goes on
        return ""


class TestAHostilePage:
    @pytest.mark.parametrize("scripts", [True, False])
    @pytest.mark.parametrize("name", SLOW)
    def test_costs_little_time(self, name, scripts, seconds_of):
        took = seconds_of(lambda: _read(SLOW[name], scripts))
        assert took < 8, f"{took:.1f}s"  # two or three, as a rule

    @pytest.mark.parametrize("name", BIG)
    def test_costs_little_memory(self, name):
        tracer = sys.gettrace()
        sys.settrace(None)  # coverage's, which only makes it slow
        tracemalloc.start()
        try:
            _read(BIG[name], scripts=False)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
            sys.settrace(tracer)
        assert peak < 60_000_000, f"{peak / 1e6:.0f} MB"


class TestWhatItSaysIsStillRead:
    @pytest.mark.parametrize("scripts", [True, False])
    def test_a_page_nested_as_deep_as_a_browser_draws_is_read(self, scripts):
        for tag in ("div", "section"):
            assert html_to_markdown(f"<{tag}>" * 440 + f"<p>{WORDS}</p>", scripts=scripts).markdown == WORDS

    def test_a_quote_left_open_ends_with_its_line(self):
        """As a browser reads it: what is on the quote's line is lost, and the rules after it are read."""
        css = f"b{{content:\"a }} p{{{AWAY}}}\n}} q{{{AWAY}}}"
        assert _read(_sheet(css, f"<p>{WORDS}</p><div><q>away</q></div>")) == WORDS

    def test_every_word_of_a_long_definition_list_is_kept(self):
        terms, long = [f"term{i}" for i in range(400)], "long " * 400
        html = "<dl>" + "".join(f"<dt>{t}</dt>" for t in terms) + f"<dd>{long}</dd><dd>two</dd><dt>last</dt><dd>three</dd></dl>"
        assert _read(html).split("\n\n") == [*terms, long.strip(), "two", "last: three"]

    def test_terms_that_share_definitions_are_said_with_each(self):
        assert _read("<dl><dt>Pier</dt><dt>Quay</dt><dd>one</dd><dd>two</dd></dl>").split("\n\n") == [
            "Pier: one", "Quay: one", "Pier: two", "Quay: two"]

    def test_a_wide_tables_words_are_kept(self):
        html = f"<table><tr>{'<td>a</td>' * 900}</tr>{'<tr><td>b</td><td>c</td></tr>' * 900}</table>"
        read = _read(html)
        assert (read.count("a"), read.count("b"), read.count("c")) == (900, 900, 900)

    def test_a_variable_still_hides(self):
        assert _read(f"<p>{WORDS}</p><p style='--a:none;display:var(--a)'>away</p><p style='opacity:var(--b,0)'>away</p>") == WORDS

    def test_a_table_inside_a_cell_keeps_its_rows(self):
        html = ("<table><tr><td>Pier<table><tr><td>4</td><td>open</td></tr></table></td></tr>"
                "<tr><td>Boat</td><td>ready</td></tr></table>")
        assert _read(html) == "Pier\n\n| 4 | open |\n|---|---|\n\n| Boat | ready |\n|---|---|"
