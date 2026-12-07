"""A web page's readable content as Markdown — for uploaded `.html`, email bodies, EPUB chapters,
and S1's fetched pages (`html_to_markdown`, the function S1 calls).

What is kept is what a reader of the page reads:

* **Never content:** scripts, styles, forms, embeds, the doctype and the
  `<title>` (it is the document's title, kept apart), and the page's own
  navigation, header, footer and sidebars. Inside the content, blocks whose
  class or id says they are chrome (cookie banners, share bars, "related"
  lists, newsletters, ads) go too.
* **Hidden from a reader, so left out and counted** (`hidden_removed`):
  elements with `hidden`, `aria-hidden="true"`, or an inline style of
  `display:none`, `visibility:hidden`, `font-size:0` or `opacity:0` — where a
  prompt hides in a page (EchoLeak's class of attack). The style is read as a
  browser reads it (`inline_css.py`, F1788). `visibility` and `font-size` pass
  down to each element, so a part inside that shows itself again is read and
  the words beside it are not: email builders set `font-size:0` on a cell and a
  size on its text. HTML comments go too, counted apart, and so does
  `<![CDATA[…]]>`, a comment to a browser unless the page is XML.
* **Hidden by the page's own `<style>` sheet, off the screen, in a box cut to
  nothing or in its background's colour** (`page_css.py`, F1794): left out where
  no script runs. On a web page a sheet also hides what a click or a scroll
  shows (an FAQ's answer, a tab), so there only what no page shows later goes.
* **Hiding on the page itself is not hidden text** (F1776): a site may serve
  its `<html>` or `<body>` hidden until its script runs. That hides all of the
  page or none of it, so it is read as shown — except where no script runs (an
  email, a book), and where the page shows only a part of itself again, so a
  reader sees that part and never the words beside it. One hidden wrapper
  inside the page is a hidden part, whatever it holds: with nothing else to
  read, a crawl renders the page (`web.py`) and reads what a reader sees.
* **The content root:** `<main>`, else the one `<article>`, else
  `role="main"`, else the body.
* **Markdown:** headings, paragraphs, lists, tables, code, quotes. Links keep
  their text only (no remote URL is rendered; 16 §3.8); images are dropped.

bs4 with the standard library's parser, ended where HTML lets an end tag be left
out (`optional_tags.py`): no new dependency, no network.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from core.knowledge.parse.formats import ReadContext
from core.knowledge.parse.inline_css import MEDIUM_PX, MIN_PX, InlineStyle, font_tag_size, read_style
from core.knowledge.parse.page_css import drop_styled_away, read_page_css
from core.knowledge.parsed import ParsedDocument, ParserInfo, ParseWarning

PARSER = ParserInfo(name="html", version="2")

_DROP = ("script", "style", "noscript", "template", "iframe", "object", "embed", "svg", "canvas", "form", "button",
         "input", "select", "textarea", "label", "dialog", "img", "picture", "video", "audio", "source", "map")
_CHROME = ("nav", "aside", "header", "footer")
_CHROME_WORDS = frozenset({"cookie", "cookies", "consent", "banner", "share", "sharing", "social", "related",
                           "newsletter", "subscribe", "advert", "advertisement", "ads", "promo", "breadcrumb",
                           "breadcrumbs", "sidebar", "comments", "popup", "modal", "skip", "toc"})
_SPACE = re.compile(r"[ \t\r\f\v]+")
_BLOCK = frozenset({"p", "div", "section", "article", "main", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li",
                    "table", "pre", "blockquote", "dl", "dt", "dd", "figure", "figcaption", "hr", "br", "tr", "td",
                    "th", "address", "details", "summary", "center", "header", "footer", "nav", "aside", "hgroup",
                    "fieldset", "caption"})


@dataclass
class HtmlExtract:
    """`markdown` is the readable content. The rest is the page's own metadata, for a document's
    title and date, and the counts behind its warnings."""

    markdown: str
    title: str | None = None
    language: str | None = None
    published: str | None = None
    canonical_url: str | None = None
    hidden_removed: int = 0
    comments_removed: int = 0
    links: list[str] = field(default_factory=list)  # absolute (when `url` is given), in order, deduplicated


def html_to_markdown(html: str | bytes, *, url: str | None = None, scripts: bool = True,
                     xml: bool = False) -> HtmlExtract:
    """`scripts`: whether what shows this HTML to a reader runs its scripts, as a browser does. A mail client never does
    and a book reader rarely, so there a hidden `<html>` or `<body>` stays hidden for good. `xml`: whether it is shown
    as XHTML, where a `<![CDATA[…]]>` is text and not a comment."""
    from bs4 import BeautifulSoup, Comment
    from bs4.element import CData, Declaration, Doctype, ProcessingInstruction

    from core.knowledge.parse.optional_tags import Page

    soup = (BeautifulSoup if xml else Page)(html, "html.parser")
    comments = soup.find_all(string=lambda s: isinstance(s, Comment if xml else (Comment, CData)))
    for c in comments:
        c.extract()
    for markup in soup.find_all(string=lambda s: isinstance(s, (Doctype, Declaration, ProcessingInstruction))):
        markup.extract()  # markup a reader never sees (the doctype, `<?xml …?>`, Outlook's `<![if …]>`): not its words
    meta = _metadata(soup, url)
    css = read_page_css(soup, scripts=scripts, xml=xml)
    for tag in soup.find_all(_DROP):
        tag.decompose()
    for tag in soup.find_all(_is_page_title):
        tag.decompose()
    page = _page_itself(soup)
    hiding = [tag for tag in page if _hides_the_page(tag)]  # by its own `style`, before its sheets add to it
    hidden = drop_styled_away(soup, page, css, scripts=scripts)
    for tag in soup.find_all(_is_hidden):
        if tag.decomposed or any(tag is p for p in page):
            continue
        if tag.get_text(strip=True):
            hidden += 1
        tag.decompose()
    # After those, so a part that is itself hidden is gone before the page is asked whether it shows a part of itself.
    for tag in page:
        if not tag.decomposed and (any(tag is p for p in hiding) or (not scripts and _is_unseen(tag))) and (
                not scripts or _shows_a_part(tag, page)):
            if tag.get_text(strip=True):
                hidden += 1
            tag.decompose()
    hidden += _drop_unseen_text(soup, [tag for tag in page if not tag.decomposed], scripts)
    root = _content_root(soup)
    for tag in list(root.find_all(_CHROME)):
        if tag.decomposed or (tag.name == "header" and tag.find(["h1", "h2", "h3"]) is not None):
            continue  # an article's own header holds its title
        tag.decompose()
    for tag in list(root.find_all(_is_chrome_block)):
        if not tag.decomposed:
            tag.decompose()
    links = []
    for a in root.find_all("a", href=True):
        href = str(a["href"]).strip()
        if href and not href.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
            absolute = urljoin(url, href) if url else href
            if absolute not in links:
                links.append(absolute)
    lines = _Markdown().render(root)
    return HtmlExtract(markdown=lines, hidden_removed=hidden, comments_removed=len(comments), links=links, **meta)


#: A skip or jump link's own words: an accessibility aid that leads past a page's navigation, never its content.
_SKIP_LINK = re.compile(r"(?:skip|jump)\s+(?:to\s+)?(?:the\s+)?(?:main\s+)?"
                        r"(?:content|navigation|nav|menu|search|footer|main)", re.IGNORECASE)
_MARKDOWN_LINK = re.compile(r"\[(?P<words>[^\]]*)\]\([^)]*\)")
_RULE_ONLY = re.compile(r"[-*_=\s]*")


def has_real_text(markdown: str) -> bool:
    """Whether a page's extract holds any real text once skip and jump links are set aside (F1660).

    A page that renders with JavaScript gives a fetcher little more than its "Skip to main content" link; kept, that
    link became the page's whole indexed content. The measure is what is left, never a count of characters: one short
    line of real text is real text, and a heading that only starts like a skip link ("Skip to content: how skip links
    help") is a heading."""
    for raw in markdown.splitlines():
        line = raw.strip().lstrip("#>*-+ ").strip()
        if _RULE_ONLY.fullmatch(line):
            continue
        link = _MARKDOWN_LINK.fullmatch(line)
        words = (link.group("words") if link else line).strip().rstrip(".")
        if not _SKIP_LINK.fullmatch(words):
            return True
    return False


def read_html(data: bytes, ctx: ReadContext) -> ParsedDocument:
    from core.knowledge.parse import decode

    raw, warnings = decode(data)
    extract = html_to_markdown(raw, url=ctx.source.url, xml=ctx.path.lower().endswith(".xhtml"))
    return markdown_document(extract, ctx.source, PARSER, warnings)


def markdown_document(extract: HtmlExtract, source: Any, parser: ParserInfo, warnings: list[ParseWarning], *,
                      title: str | None = None) -> ParsedDocument:
    """A `ParsedDocument` whose canonical text is `extract.markdown` (as a Markdown file's is its text)."""
    from core.knowledge.parse.sanitize import sanitize_text
    from core.knowledge.parse.text import MAX_TEXT_CHARS, parse_markdown
    from core.knowledge.parsed import ParseStats

    clean, found = sanitize_text(extract.markdown)
    warnings = [*warnings, *found]
    truncated = len(clean) > MAX_TEXT_CHARS
    clean = clean[:MAX_TEXT_CHARS]
    blocks, heading = parse_markdown(clean)
    if extract.hidden_removed:
        warnings.append(ParseWarning(code="hidden_text_removed", count=extract.hidden_removed, message=(
            f"{extract.hidden_removed} hidden element(s) left out: content a reader of the page never sees.")))
    if extract.comments_removed:
        warnings.append(ParseWarning(code="html_comments_removed", count=extract.comments_removed,
                                     message=f"{extract.comments_removed} HTML comment(s) removed: a reader never "
                                             "sees them."))
    if not blocks:
        warnings.append(ParseWarning(code="empty_document", message="The page has no readable text."))
    if truncated:
        warnings.append(ParseWarning(code="truncated_size", message=(
            "The page's text was cut at the per-document limit; the rest is not indexed.")))
    stats = ParseStats(chars=len(clean), tables=sum(1 for b in blocks if b.kind == "table"), truncated=truncated,
                       truncated_reason="truncated_size" if truncated else None)
    return ParsedDocument(source=source, parser=parser, text=clean, blocks=blocks, warnings=warnings, stats=stats,
                          title=title or extract.title or heading["title"], language=extract.language,
                          doc_date=extract.published)


# ── what to drop ───────────────────────────────────────────────────────────────

def _style(tag) -> InlineStyle:
    return read_style(str(tag.get("style") or ""))


def _is_hidden(tag) -> bool:
    """Hidden with all inside it. `aria-hidden` alone hides only from a screen reader."""
    if getattr(tag, "attrs", None) is None:
        return False
    return str(tag.get("aria-hidden", "")).lower() == "true" or _is_unseen(tag)


def _is_unseen(tag) -> bool:
    """Hidden from the eye, and nothing inside can undo it."""
    return tag.has_attr("hidden") or (tag.has_attr("style") and _style(tag).unseen())


def _hides_the_page(tag) -> bool:
    return _is_unseen(tag) or not _style(tag).visible(True) or _style(tag).size() < MIN_PX


def _page_itself(soup) -> list:
    """The document's own `<html>` and `<body>`. One inside the page's content is a part of the page like any other
    element; a `<body>` inside `<head>` is the page's, its `</head>` left out as HTML allows."""
    return [tag for tag in (soup.html, soup.body)
            if tag is not None and all(p.name in ("html", "head", soup.name) for p in tag.parents)]


def _shows_a_part(tag, page: list) -> bool:
    """Whether words inside `tag`, a hidden `<html>` or `<body>`, may show themselves while the rest stays hidden."""
    style = _style(tag)
    hiding = [prop for prop, hides in (("visibility", not style.visible(True)), ("font-size", style.size() < MIN_PX))
              if hides]

    def may_show(part) -> bool:
        return (any(_style(part).may_show(prop) for prop in hiding)
                or ("font-size" in hiding and part.name == "font" and part.has_attr("size")))

    if not hiding:
        return False
    holds_words: set[int] = set()
    for text in tag.find_all(string=lambda s: bool(s.strip())):
        for above in text.parents:
            if id(above) in holds_words:
                break
            holds_words.add(id(above))
    return any(id(part) in holds_words and may_show(part) for part in tag.find_all(True)
               if not any(part is p for p in page))


def _drop_unseen_text(soup, page: list, scripts: bool) -> int:
    """Drop the words whose `visibility` or text size hides them, and count the elements that hide some. Where scripts
    run, what `page`, the document's own `<html>` and `<body>`, says of itself is not hiding: it was judged before."""
    from bs4 import Tag

    shown = {id(soup): (True, MEDIUM_PX)}  # each element's visibility and text size
    root = MEDIUM_PX
    hiders, unseen, holds_seen = {}, [], set()
    for node in soup.descendants:
        visible, size = shown[id(node.parent)]
        seen = visible and size >= MIN_PX
        if not isinstance(node, Tag):
            if not seen:
                unseen.append(node)
            elif node.strip():
                for p in node.parents:
                    if id(p) in holds_seen:
                        break
                    holds_seen.add(id(p))
            continue
        style = _style(node) if node.has_attr("style") else InlineStyle()
        hint = font_tag_size(str(node.get("size", ""))) if node.name == "font" else None
        visible = style.visible(visible)
        size = hint if hint and "font-size" not in style.declared else style.size(size, root)
        if any(node is p for p in page):
            if scripts:
                visible, size = True, size if size >= MIN_PX else MEDIUM_PX
            root = size if node.name == "html" else root
        shown[id(node)] = visible, size
        if not (visible and size >= MIN_PX):
            hiders[id(node)] = node if seen else hiders[id(node.parent)]
    hidden = {id(hiders[id(text.parent)]) for text in unseen if text.strip()}
    for text in unseen:
        if text.strip():  # a gap is kept: it parts the seen words on each side
            text.replace_with(" " if re.search(r"\s", text) else "")
    for tag in soup.find_all(lambda t: id(t) in hiders and id(t) not in holds_seen and t.name not in ("br", "hr")):
        if not tag.decomposed:
            tag.decompose()  # with its links
    return len(hidden)


def _is_page_title(tag) -> bool:
    """A `<title>` no browser draws. Inside a DTBook's text (an EPUB chapter format) it names a cited work or a poem."""
    return tag.name == "title" and (tag.find_parent("dtbook") is None or tag.find_parent("head") is not None)


def _words(tag) -> set[str]:
    classes = tag.get("class") or []
    if isinstance(classes, str):
        classes = classes.split()
    raw = " ".join([*classes, str(tag.get("id") or "")]).lower()
    return set(re.split(r"[^a-z0-9]+", raw)) - {""}


def _is_chrome_block(tag) -> bool:
    return tag.name in ("div", "section", "ul", "ol", "aside", "p") and bool(_words(tag) & _CHROME_WORDS)


def _content_root(soup):
    main = soup.find("main") or soup.find(attrs={"role": "main"})
    if main is not None:
        return main
    articles = soup.find_all("article")
    if len(articles) == 1:
        return articles[0]
    return soup.body or soup


def _metadata(soup, url: str | None) -> dict[str, Any]:
    def meta(*names: str) -> str | None:
        for name in names:
            tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
            if tag is not None and tag.get("content"):
                return str(tag["content"]).strip()
        return None

    title = meta("og:title")
    if title is None and soup.title is not None and soup.title.string:
        title = soup.title.string.strip()
    html = soup.find("html")
    language = str(html.get("lang")).strip() if html is not None and html.get("lang") else None
    published = meta("article:published_time", "datePublished", "date", "dc.date", "DC.date.issued")
    if published is None:
        time_tag = soup.find("time", attrs={"datetime": True})
        published = str(time_tag["datetime"]) if time_tag is not None else None
    canonical = soup.find("link", rel="canonical")
    href = str(canonical["href"]).strip() if canonical is not None and canonical.get("href") else None
    return {"title": title or None, "language": language,
            "published": published[:10] if published and re.match(r"^\d{4}-\d{2}-\d{2}", published) else None,
            "canonical_url": urljoin(url, href) if href and url else href}


# ── to Markdown ────────────────────────────────────────────────────────────────

#: Where a block begins or ends in text read inline, until `_lines` makes it a line break.
_EDGE = "\x1e"


def _lines(text: str) -> str:
    """Text read inline, as lines: each block in it on its own, so two paragraphs never run together (F1792)."""
    parts = (part.strip() for part in text.split(_EDGE))
    return "\n".join(_SPACE.sub(" ", line).strip() for part in parts if part for line in part.split("\n"))


def _has_words(node) -> bool:
    return next(iter(node.stripped_strings), None) is not None


def _inside(node, names: tuple[str, ...], stop: str):
    """The elements of `names` inside `node`, in order, looking inside no `stop`: what is there is that one's."""
    inner = [iter(node.children)]
    while inner:
        child = next(inner[-1], None)
        if child is None:
            inner.pop()
        elif child.name is not None:
            if child.name in names:
                yield child
            if child.name != stop:
                inner.append(iter(child.children))


#: What saying a term again with each of its definitions, and filling short rows up, may add to a page. Past that each
#: term is said once and a row stays short: terms by definitions, or rows by columns, can come to far more than the page.
_SPARE = 500_000


class _Markdown:
    def __init__(self, spare: int = _SPARE) -> None:
        self.blocks: list[str] = []
        self.spare = spare

    def _afford(self, more: int) -> bool:
        if more > self.spare:
            return False
        self.spare -= more
        return True

    def render(self, root) -> str:
        self._children(root)
        return "\n\n".join(b for b in self.blocks if b.strip())

    def _inline(self, node) -> str:
        from bs4 import NavigableString

        if isinstance(node, NavigableString):
            return str(node)
        if node.name == "br":
            return "\n"
        if node.name in ("code", "kbd", "samp") and node.parent is not None and node.parent.name != "pre":
            text = node.get_text()
            return f"`{text}`" if text.strip() else text
        text = "".join(self._inline(c) for c in node.children)
        return f"{_EDGE}{text}{_EDGE}" if node.name in _BLOCK else text

    def _text(self, node) -> str:
        return _lines(self._inline(node)).strip()

    def _children(self, node) -> None:
        self._nodes(node.children)

    def _nodes(self, nodes) -> None:
        from bs4 import NavigableString

        run: list[str] = []

        def flush() -> None:
            text = _lines("".join(run)).strip()
            if text:
                self.blocks.append(text)
            run.clear()

        for child in nodes:
            if isinstance(child, NavigableString):
                run.append(str(child))
            elif child.name in _BLOCK:
                flush()
                self._block(child)
            else:
                run.append(self._inline(child))
        flush()

    def _block(self, node) -> None:
        name = node.name
        if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            text = self._text(node).replace("\n", " ")
            if text:
                self.blocks.append("#" * int(name[1]) + " " + text)
        elif name in ("ul", "ol"):
            self._list(node)
        elif name == "pre":
            code = node.get_text().strip("\n")
            if code.strip():
                self.blocks.append(f"```\n{code}\n```")
        elif name == "blockquote":
            inner = _Markdown(self.spare)
            inner._children(node)
            self.spare = inner.spare
            quoted = "\n\n".join(inner.blocks)
            if quoted.strip():
                self.blocks.append("\n".join("> " + line if line else ">" for line in quoted.split("\n")))
        elif name == "table":
            self._table(node)
        elif name == "dl":
            self._terms(node)
        elif name in ("hr", "br"):
            return
        else:  # p, div, section, article, li, figure, …: their own children decide
            self._nodes(node.children)  # not by way of `_children`: how deep a page is read is counted in calls

    def _list(self, node) -> None:
        """The list's items, and what stands between them (a sub-list, a wrapper, loose words) where it stands (F1796)."""
        items: list[str] = []
        loose: list = []
        count = 0
        for child in [*node.children, None]:
            if child is not None and child.name != "li":
                loose.append(child)
                continue
            if any(_has_words(c) for c in loose):
                self.blocks.append("\n".join(items))
                items = []
                self._nodes(loose)
            loose = []
            if child is not None:
                count += 1
                text = self._text(child).replace("\n", " ")
                if text:
                    items.append(f"{count}. {text}" if node.name == "ol" else f"- {text}")
        self.blocks.append("\n".join(items))

    def _terms(self, node) -> None:
        """A definition list: each definition with its term, or with each of the terms that share it (F1796)."""
        terms: list[str] = []
        defined = True
        parts = [part for child in node.children for part in (child.children if child.name == "div" else [child])]
        for part in [*parts, None]:
            name = part.name if part is not None else "dt"
            if name == "dt":
                if defined:
                    terms, defined = [], False
                if part is None:
                    self.blocks.extend(terms)
                elif text := self._text(part):
                    terms.append(text)
            elif name == "dd":
                value = self._text(part)
                again = sum(len(term) + 2 for term in terms) if defined else 0
                if not self._afford(again + (len(value) + 2) * max(len(terms) - 1, 0)):
                    if not defined:
                        self.blocks.extend(terms)
                    terms, defined = [], True
                if value:
                    self.blocks.extend([f"{term}: {value}" for term in terms] or [value])
                elif not defined:
                    self.blocks.extend(terms)
                defined = True
            elif _has_words(part):
                self._nodes([part])

    def _table(self, node) -> None:
        """The table's own rows: those of a table inside it are that one's (F1792).

        A row that holds another table lays out a page, as an email's do, and is read as what its cells hold. The rows
        between such rows are a table of facts.
        """
        facts: list[list] = []
        for tr in _inside(node, ("tr",), "table"):
            cells = list(_inside(tr, ("th", "td"), "tr"))
            if any(c.find("table") is not None for c in cells):
                self._facts(facts)
                facts = []
                for c in cells:
                    self._children(c)
            else:
                facts.append(cells)
        self._facts(facts)

    def _facts(self, table: list[list]) -> None:
        """Rows with no table inside them, as a Markdown table; a column with no heading cell, as what its cells hold."""
        if all(len(cells) < 2 and all(c.name == "td" for c in cells) for cells in table):
            for cells in table:
                for c in cells:
                    self._children(c)
            return
        rows = [[self._text(c).replace("\n", " ").replace("|", "\\|") for c in cells] for cells in table]
        rows = [cells for cells in rows if any(cells)]
        if not rows:
            return
        width = max(len(r) for r in rows)
        if self._afford(width * len(rows) - sum(len(r) for r in rows)):
            rows = [r + [""] * (width - len(r)) for r in rows]
        lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
        lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
        self.blocks.append("\n".join(lines))
