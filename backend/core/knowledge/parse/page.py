"""One fetched web page, as a crawl reads it: its links and robots directives, then its readable content.

Anyone can write a page, so the parsing process reads it (`runner.read_page`, F1801) and hands back both as JSON.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from core.knowledge.fetch import PageLinks
    from core.knowledge.parse.html import HtmlExtract


def read(body: bytes, *, content_type: str | None, url: str,
         header_robots: str | None) -> tuple[PageLinks, HtmlExtract]:
    """(links, extract) for an HTML answer: read twice, for the crawl and then for the content."""
    from core.knowledge.fetch import decode_html, page_links
    from core.knowledge.parse.html import html_to_markdown

    text = decode_html(body, content_type)
    return (page_links(text, url, header_robots=header_robots),
            html_to_markdown(text, url=url, xml="xhtml" in (content_type or "").lower()))


def dump(links: PageLinks, extract: HtmlExtract) -> str:
    """ASCII JSON: half of a surrogate pair, which a page can hold and UTF-8 cannot, comes back as it was."""
    return json.dumps({"links": asdict(links), "extract": asdict(extract)})


def load(text: str) -> tuple[PageLinks, HtmlExtract]:
    from core.knowledge.fetch import PageLinks
    from core.knowledge.parse.html import HtmlExtract

    said = json.loads(text)
    return PageLinks(**said["links"]), HtmlExtract(**said["extract"])
