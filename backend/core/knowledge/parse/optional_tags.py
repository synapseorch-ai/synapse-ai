"""A page's elements, ended where a browser ends them when the page leaves the end tag out (F1793).

HTML lets `</li>`, `</p>`, `</td>` and their kind be left out, and minifiers do. Python's parser knows none of that: it
put each item inside the one before it, so a list came out as one item, and a paragraph a page had hidden took the seen
ones after it along. `Page` ends them by the HTML standard's rules ("in body" and the table modes), and passes over an
end tag whose element is not open where a browser looks, rather than closing whatever lies between.

Three things are left as they were, because a browser may go on hiding what follows:
  * an open formatting element (`<b>`, `<font>`…): a browser opens it again, hiding and all, in what comes next. Once one
    with attributes was cut off by another element's end tag, nothing more is ended for the page;
  * a `<table>` in a `<p>`: whether it ends the paragraph depends on the doctype;
  * a row or cell outside any table, which a browser passes over: its end tag closes no other element.

For HTML only. XHTML writes every end tag, and a `<div>` in a `<p>` stays there.
"""
from __future__ import annotations

from bs4 import BeautifulSoup

_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_FORMATTING = frozenset({"a", "b", "big", "code", "em", "font", "i", "nobr", "s", "small", "strike", "strong", "tt", "u"})
_ENDS_P = _HEADINGS | {
    "address", "article", "aside", "blockquote", "center", "dd", "details", "dialog", "dir", "div", "dl", "dt", "fieldset",
    "figcaption", "figure", "footer", "form", "header", "hgroup", "hr", "li", "listing", "main", "menu", "nav", "ol", "p",
    "pre", "search", "section", "summary", "ul"}

#: Where a browser stops looking for an open element.
_SCOPE = frozenset({"html", "table", "td", "th", "caption", "template", "marquee", "object", "applet", "svg", "math"})
_P_SCOPE = _SCOPE | {"button"}
_LI_SCOPE = _SCOPE | {"ul", "ol"}
_TABLE_SCOPE = frozenset({"html", "table", "template"})
#: What stops the look for an item or term its next one ends: anything that holds a part of the page, but for these three.
_HOLDS = (_P_SCOPE | _ENDS_P | {"body", "tbody", "thead", "tfoot", "tr", "noscript", "select", "iframe"}) - {"address", "div", "p"}

_CELLS = frozenset({"td", "th", "caption", "colgroup"})
_ROWS = _CELLS | {"tr"}
_SECTIONS = _ROWS | {"thead", "tbody", "tfoot"}
#: What each part of a table ends, up to the table it is in.
_ENDS_IN_TABLE = {"td": _CELLS, "th": _CELLS, "tr": _ROWS,
                  **dict.fromkeys(("thead", "tbody", "tfoot", "caption", "colgroup"), _SECTIONS)}
#: How far out each end tag looks for its element. An inline one looks no further than the part of the page it is in.
_END_SCOPE = {**dict.fromkeys(_ENDS_P | {"button"}, _SCOPE), "p": _P_SCOPE, "li": _LI_SCOPE,
              **dict.fromkeys(_ENDS_IN_TABLE, _TABLE_SCOPE)}
_INLINE_SCOPE = _HOLDS | {"address", "div", "p", "body"}
#: Left to the parser: the page's own, a table's, and formatting elements, whose end a browser works out in its own way.
_ANY_SCOPE = _FORMATTING | {"html", "head", "body", "table", "template"}


class Page(BeautifulSoup):
    """BeautifulSoup over `html.parser`, with the end tags HTML lets a page leave out."""

    def reset(self):
        self._carried = False  # whether a browser carries a formatting element with attributes on from here
        super().reset()

    def handle_starttag(self, name, *args, **kwargs):
        self.endData()  # the words so far are the open element's
        if not self._carried:
            self._end_what_it_ends(name)
        return super().handle_starttag(name, *args, **kwargs)

    def handle_endtag(self, name, *args, **kwargs):
        if not self._carried and self.open_tag_counter.get(name):
            for tag in reversed(self.tagStack):
                if tag.name == name:
                    break
                if tag.name in _FORMATTING and tag.attrs:
                    self._carried = True
                    break
        if name not in _ANY_SCOPE and not self._is_open(name, _END_SCOPE.get(name, _INLINE_SCOPE)):
            self.endData()
            if name == "p":  # a browser puts an empty paragraph there, which keeps the words on each side apart
                super().handle_starttag("p", None, None, {})
                super().handle_endtag("p")
            return
        super().handle_endtag(name, *args, **kwargs)

    def _end_what_it_ends(self, name: str) -> None:
        if name in _ENDS_IN_TABLE:
            if self.open_tag_counter.get("table"):
                self._end(_ENDS_IN_TABLE[name], _TABLE_SCOPE, outermost=True)
            return
        if name == "li":
            self._end({"li"}, _HOLDS)
        elif name in ("dt", "dd"):
            self._end({"dt", "dd"}, _HOLDS)
        if name in _ENDS_P and self.open_tag_counter.get("p"):
            self._end({"p"}, _P_SCOPE)
        if name in _HEADINGS and self.currentTag.name in _HEADINGS \
                and not any(self.open_tag_counter.get(f) for f in _FORMATTING):
            self.popTag()

    def _is_open(self, name: str, scope: frozenset[str]) -> bool:
        if not self.open_tag_counter.get(name):
            return False
        if not self.open_tag_counter.get("table"):  # no table: a row or cell is no part of the page to a browser
            part = name in _SECTIONS
            return next((tag.name == name for tag in reversed(self.tagStack)
                         if tag.name == name or (tag.name not in _SECTIONS and (part or tag.name in scope))), False)
        for tag in reversed(self.tagStack):
            if tag.name == name:
                return True
            if tag.name in scope:
                return False
        return False

    def _end(self, names, scope: frozenset[str], *, outermost: bool = False) -> None:
        """End the nearest open element of `names`, or the outermost, with all inside it, no further out than `scope`."""
        if not any(self.open_tag_counter.get(name) for name in names):
            return
        end = None
        for i in range(len(self.tagStack) - 1, 0, -1):
            tag = self.tagStack[i].name
            if tag in names:
                end = i
                if not outermost:
                    break
            elif tag in _FORMATTING or tag in scope:
                break
        if end is not None:
            while len(self.tagStack) > end:
                self.popTag()
