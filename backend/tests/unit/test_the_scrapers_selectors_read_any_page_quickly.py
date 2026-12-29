"""The web scraper's CSS extraction reads the selectors it always did, and a page built to stall it does not (F1899).

A schema's selectors run over whatever a page holds. Before Soup Sieve 4, a few thousand siblings or a hundred nested
elements kept a plain selector busy for many seconds, and the scraper with it. Version 3 also began refusing a `:has()`
with a combinator in it, which schemas already use: the refused field read as its default, and nothing said why.
"""
import time

import pytest
import soupsieve

from tools.web_scraper import CssExtraction

PAGE = """
<div class="card"><h2><a href="/a">Alder desk</a></h2><i>new</i><b>120</b></div>
<div class="card"><h2>Birch shelf</h2><b>45</b></div>
<div class="note"><p>Delivery takes a week.</p></div>
"""
FAST_FROM = (4, 0)


def _names(base: str, html: str = PAGE, field: str = "h2") -> list[dict]:
    return CssExtraction({"baseSelector": base, "fields": [{"name": "name", "selector": field, "type": "text"}]}
                         ).extract(html)


@pytest.mark.parametrize("base, names", [
    ("div.card", ["Alder desk", "Birch shelf"]),
    ("div.card:has(h2 a)", ["Alder desk"]),
    ("div:has(> h2 > a)", ["Alder desk"]),
    ("div.card:has(i ~ b)", ["Alder desk"]),
    ("div.card:not(:has(a))", ["Birch shelf"]),
])
def test_a_schema_finds_what_it_always_found(base, names):
    assert _names(base) == [{"name": n} for n in names]


def test_a_fields_selector_may_look_inside_too():
    assert _names("div.card", field="h2:has(a), h2:has(b ~ i)") == [{"name": "Alder desk"}]


@pytest.mark.skipif(soupsieve.__version_info__[:2] < FAST_FROM, reason="Python 3.11.0 to 3.11.4 gets an older release")
@pytest.mark.parametrize("base, html", [
    ("div:has(p ~ b)", "<div>" + "<p></p>" * 8000 + "</div>"),
    ("p div div div", "<div>" * 150 + "x" + "</div>" * 150),
], ids=["thousands of siblings", "deeply nested"])
def test_a_page_built_to_stall_a_selector_does_not(base, html):
    began = time.process_time()
    assert _names(base, html) == []
    assert time.process_time() - began < 5
