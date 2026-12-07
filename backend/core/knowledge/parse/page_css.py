"""Text that a page's own `<style>` sheets hide, or that is drawn where no one sees it (F1794).

`html.py` judges an element by its `style` attribute and what is above it. A prompt is hidden as easily by a class: so
the sheets inside the page are read too, as a browser applies them (layer, specificity, order, `!important`, the
attribute over the sheet), and so are three more ways to hide: text moved far off the screen, text in a box cut to
nothing, and text in its background's own colour. An external sheet is never fetched.

How much that says depends on whether scripts run where the page is shown:

* **No script runs (an email, a book).** The sheet is all there is, so what it hides is hidden.
* **Scripts run (a web page).** `display:none`, `visibility`, `opacity` and a height of zero in a sheet are how a page
  keeps an FAQ's answer, a tab or a block that fades in until its reader asks for it: those are read. Only what no page
  uses to show text later is left out: text under a pixel, far off the screen, in the one-pixel box that screen-reader
  text sits in, or on a solid background of its own colour. It is judged on the element that holds the words itself,
  because a sheet that is not fetched may size or place a child again. A rule for a hover, a screen's width or print
  that would show it keeps it too.

On a web page, words also drawn beside it for the eye alone (`aria-hidden`: a price, a heading split into letters) are
the page's own, and are kept.

A selector, a value or a page that is too much to work out hides nothing. The work is counted, not timed, so a page
reads the same on any machine.
"""
from __future__ import annotations

import colorsys
import html as html_entities
import re
from dataclasses import dataclass, field

from core.knowledge.parse.inline_css import (MEDIUM_PX, MIN_OPACITY, MIN_PX, _amount, _display, _opacity, _size,
                                             _unescape, _visibility, declarations)

#: Further left or up than a menu or a layout reaches.
FAR_PX = 999.0
#: Further than a slider moves the slides it brings back (its script writes `left:-1200px` on each), and further right
#: than any layout is wide. Down is where the rest of the page is, so it is never far.
VERY_FAR_PX = 4999.0
#: A box this small shows none of its words.
TINY_PX = 1.0
#: Two colours this close, of 255, are one to the eye.
SAME_COLOUR = 3

_MAX_SHEET = 1_500_000  # characters
_MAX_RULES = 12_000
_MAX_STEPS = 400_000
_MAX_DEPTH = 12  # blocks inside blocks
_MAX_PARTS = 30  # elements one selector names
_MAX_HEAD = 4000  # characters of one rule's selectors
_MAX_READ = 4 * _MAX_SHEET  # characters of selectors and declarations; a nested block's parent is read again for it
_MAX_LAYERS = 2000
_MAX_LAYER_NAME = 1000
#: A longer value is not worked out: it is read again for each element it is on.
_MAX_VALUE = 1000
#: Declarations weighed and elements looked through, in all.
_MAX_WORK = 1_000_000

_JUDGED = ("display", "opacity", "content-visibility", "visibility", "font-size")
_WIDE = ("inherit", "unset", "revert", "revert-layer", "initial")
_SIDES = ("top", "right", "bottom", "left")
_LENGTHS = frozenset({*_SIDES, "width", "height", "max-width", "max-height", "min-width", "min-height", "text-indent",
                      *(f"{box}-{side}" for box in ("margin", "padding") for side in _SIDES)})
_WORDS = {"position": frozenset({"static", "relative", "absolute", "fixed", "sticky", "-webkit-sticky"}),
          "overflow-x": frozenset({"visible", "hidden", "clip", "scroll", "auto"}),
          "overflow-y": frozenset({"visible", "hidden", "clip", "scroll", "auto"}),
          "float": frozenset({"left", "right", "none"})}
#: Each draws the words in some other colour than `color`.
_REPAINTS = ("text-shadow", "-webkit-text-fill-color", "-webkit-text-stroke", "-webkit-text-stroke-color", "filter",
             "mix-blend-mode", "-webkit-background-clip", "background-clip")
_USED = frozenset({*_JUDGED, *_LENGTHS, *_WORDS, *_REPAINTS, "clip", "clip-path", "color", "background-color",
                   "background-image", "box-shadow"})
_INLINE = frozenset({"a", "abbr", "b", "bdi", "bdo", "big", "br", "cite", "code", "del", "dfn", "em", "font", "i",
                     "ins", "kbd", "mark", "q", "s", "samp", "small", "span", "strike", "strong", "sub", "sup", "time",
                     "tt", "u", "var", "wbr"})
_TABLE = frozenset({"table", "thead", "tbody", "tfoot", "tr", "td", "th"})  # a cell's height is the least it may be


class _TooMuch(Exception):
    """More work than a page is worth."""


# ── the sheets ─────────────────────────────────────────────────────────────────

@dataclass(slots=True)
class _Compound:
    """One element's part of a selector."""

    tag: str = ""
    ids: list[str] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)
    attrs: list[tuple[str, str, str, bool]] = field(default_factory=list)
    tests: list[tuple[str, object]] = field(default_factory=list)  # :not(), :first-child and their kind


@dataclass(slots=True)
class _Selector:
    parts: list[_Compound]
    joins: list[str]  # between the parts: " ", ">", "+" or "~"
    weight: tuple[int, int, int]
    certain: bool = True  # False: it holds something not worked out here, so it may match
    on_screen: bool = True  # False: it waits for the reader (`:hover`, `:checked`)


@dataclass(slots=True)
class _Rule:
    selector: _Selector
    declared: list[tuple[str, str, bool]]
    layer: int
    order: int
    #: "yes", "maybe" (a selector not worked out) or "sometimes" (a hover, a screen's width, print).
    applies: str


_NO_LAYER = 1 << 30
_STRING = r"\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'"
#: The same, where one left open ends with its line, as a browser ends it. It always matches, so none is tried twice.
_OPEN_STRING = r"\"(?:[^\"\\\n]|\\.)*+\"?|'(?:[^'\\\n]|\\.)*+'?"
_SCAN = re.compile(rf"{_OPEN_STRING}|\\.|url\(\s*[^\"'\s)][^)]*\)?|[{{}};()\[\]]", re.DOTALL | re.IGNORECASE)
_COMMENT_OR_STRING = re.compile(rf"{_OPEN_STRING}|/\*.*?(?:\*/|\Z)", re.DOTALL)
_ON_SCREEN = frozenset({"", "all", "screen", "only screen", "only all"})
_IDENT = r"(?>(?:[\w-]|[^\x00-\x7f]|\\[0-9a-fA-F]{1,6}[ \t\r\n\f]?|\\[^0-9a-fA-F\n])+)"  # atomic: never tried twice
_TOKEN = re.compile(rf"(?P<join>\s*[>+~]\s*|\s+)|\#(?P<id>{_IDENT})|\.(?P<cls>{_IDENT})"
                    rf"|\[\s*(?P<attr>{_IDENT})\s*(?:(?P<op>[~|^$*]?=)"
                    rf"\s*(?P<val>{_STRING}|{_IDENT})\s*(?P<ci>[iIsS])?\s*)?\]"
                    rf"|(?P<colons>::?)(?P<pseudo>{_IDENT})(?P<open>\()?|(?P<tag>\*|{_IDENT})", re.ASCII)
#: States a reader or a script brings about.
_STATES = frozenset({"hover", "focus", "focus-within", "focus-visible", "active", "checked", "target", "target-within",
                     "visited", "open", "popover-open", "fullscreen", "modal", "valid", "invalid", "user-valid",
                     "user-invalid", "indeterminate", "placeholder-shown", "autofill", "playing", "current"})
_OLD_ELEMENTS = frozenset({"before", "after", "first-line", "first-letter"})  # with one colon, as they began


class _Sheet:
    def __init__(self) -> None:
        self.rules: dict[str, list[_Rule]] = {}  # by what an element must have: "#id", ".class", "tag" or "*"
        self.layers: dict[str, int] = {}
        self.count = 0
        self.characters = 0

    def read(self, css: str, applies: str) -> None:
        css = css.replace("<!--", " ").replace("-->", " ")  # CSS passes over these two between its rules
        self._rules(_COMMENT_OR_STRING.sub(lambda m: " " if m[0].startswith("/*") else m[0], css), applies, "", "", 0)

    def _rules(self, css: str, applies: str, layer: str, within: str, depth: int) -> str:
        """Read the rules in a block; what is left between them is the block's own declarations."""
        if depth > _MAX_DEPTH:
            return ""
        own, start, at = [], 0, 0
        while (found := _next(css, at, "{;")) is not None:
            i, char = found
            head = css[start:i].strip()
            if char == ";":
                if head.lower().startswith("@layer"):
                    for name in head[6:].split(","):
                        self._layer(f"{layer}.{name.strip()}")
                elif not head.startswith("@"):
                    own.append(head)
                start = at = i + 1
                continue
            end = _next(css, i + 1, "}")
            stop = end[0] if end else len(css)
            self._block(head, css[i + 1:stop], applies, layer, within, depth)
            start = at = stop + 1
        own.append(css[start:])
        return ";".join(own)

    def _layer(self, name: str) -> int:
        if len(name) > _MAX_LAYER_NAME or len(self.layers) > _MAX_LAYERS:
            raise _TooMuch
        return self.layers.setdefault(name, len(self.layers))

    def _block(self, head: str, body: str, applies: str, layer: str, within: str, depth: int) -> None:
        if head.startswith("@"):
            name, _, rest = head[1:].partition(" ")
            name, bracket, more = name.partition("(")
            name, rest = name.lower(), " ".join((bracket + more + " " + rest).lower().split())
            if name == "layer":
                layer = f"{layer}.{rest or self.count}"
                self._layer(layer)
            elif name in ("media", "supports", "container", "scope", "starting-style"):
                if name != "media" or not any(q.strip() in _ON_SCREEN for q in rest.split(",")):
                    applies = "sometimes"
            else:
                return  # a font, an animation's frames, a printed page
            own = self._rules(body, applies, layer, within, depth + 1)
            if within:
                self._add(within, own, applies, layer)
            return
        if len(head) + max(head.count("&"), 1) * (len(within) + 5 if within else 0) > _MAX_HEAD:
            return  # before it is written out: each `&` is the whole of the parent
        if within:
            head = head.replace("&", f":is({within})") if "&" in head else f":is({within}) {head}"
        # The block's own declarations come first; only a nested rule can follow them.
        self._add(head, self._rules(body, applies, layer, head, depth + 1) if "{" in body else body, applies, layer)

    def _add(self, head: str, body: str, applies: str, layer: str) -> None:
        self.characters += len(head) + len(body)
        if self.characters > _MAX_READ:
            raise _TooMuch
        declared, certain = declarations(body)
        declared = [d for prop, value, important in declared for d in _expand(prop, value, important) if d[0] in _USED]
        if not declared:
            return
        for text in _commas(head):
            selector = _selector(text.strip())
            if selector is None:
                continue
            self.count += 1
            if self.count > _MAX_RULES:
                raise _TooMuch
            says = applies if selector.on_screen else "sometimes"
            says = "maybe" if says == "yes" and not (selector.certain and certain) else says
            last = selector.parts[-1]
            key = (f"#{last.ids[0]}" if last.ids else f".{last.classes[0]}" if last.classes else last.tag or "*")
            self.rules.setdefault(key, []).append(
                _Rule(selector, declared, self._layer(layer) if layer else _NO_LAYER, self.count, says))


def _next(css: str, at: int, wanted: str) -> tuple[int, str] | None:
    """The next of `wanted` outside strings, brackets and inner blocks."""
    depth = 0
    for m in _SCAN.finditer(css, at):
        c = m[0]
        if len(c) > 1:
            continue
        if depth == 0 and c in wanted:
            return m.start(), c
        if c in "{([":
            depth += 1
        elif c in "})]" and depth:
            depth -= 1
    return None


def _commas(text: str) -> list[str]:
    out, depth, start = [], 0, 0
    for m in re.finditer(rf"{_OPEN_STRING}|\\.|[(),\[\]]", text, re.DOTALL):
        if m[0] in ("(", "["):
            depth += 1
        elif m[0] in (")", "]"):
            depth -= 1
        elif m[0] == "," and depth == 0:
            out.append(text[start:m.start()])
            start = m.end()
    return [*out, text[start:]]


def _selector(text: str, depth: int = 0) -> _Selector | None:
    """None: it names no element of the page (`::before`), or is not a selector at all."""
    out = _Selector([_Compound()], [], (0, 0, 0))
    ids = classes = tags = at = 0
    empty = True
    while at < len(text):
        m = _TOKEN.match(text, at)
        if m is None:
            return None
        at, part = m.end(), out.parts[-1]
        if m["join"]:
            if empty or at == len(text):
                return None
            out.joins.append(m["join"].strip() or " ")
            out.parts.append(_Compound())
            if len(out.parts) > _MAX_PARTS:
                return None
            empty = True
            continue
        if m["tag"]:
            if not empty:
                return None
            part.tag = "" if m["tag"] == "*" else _unescape(m["tag"]).lower()
            tags += bool(part.tag)
        elif m["id"]:
            part.ids.append(_unescape(m["id"]))
            ids += 1
        elif m["cls"]:
            part.classes.append(_unescape(m["cls"]))
            classes += 1
        elif m["attr"]:
            value = m["val"] or ""
            value = _unescape(value[1:-1] if value[:1] in ("'", '"') else value)
            part.attrs.append((_unescape(m["attr"]).lower(), m["op"] or "", value, (m["ci"] or "").lower() == "i"))
            classes += 1
        else:
            name, arg = m["pseudo"].lower(), None
            if m["open"]:
                end = _closing(text, at)
                if end is None:
                    return None
                arg, at = text[at:end].strip(), end + 1
            if m["colons"] == "::" or name in _OLD_ELEMENTS:
                return None
            if name in _STATES:
                out.on_screen = False
            elif name in ("is", "where", "not", "matches", "-webkit-any") and arg is not None and depth < 3:
                inner = [s for s in (_selector(t.strip(), depth + 1) for t in _commas(arg)) if s is not None]
                if name == "not" and len(inner) < len(_commas(arg)):
                    out.certain = False
                now = [s for s in inner if s.on_screen]
                part.tests.append(("not", now) if name == "not" else ("is", now or inner))
                # `:not(:hover)` holds until the reader comes: it is the state the page starts in.
                out.on_screen &= name == "not" or any(s.on_screen for s in inner)
                out.certain &= all(s.certain for s in inner)
                if name != "where" and inner:
                    most = max(s.weight for s in inner)
                    ids, classes, tags = ids + most[0], classes + most[1], tags + most[2]
            elif name in ("root", "first-child", "last-child", "only-child", "link", "any-link") and arg is None:
                part.tests.append((name, None))
                classes += 1
            elif name == "nth-child" and arg is not None and (nth := _nth(arg.lower())) is not None:
                part.tests.append((name, nth))
                classes += 1
            else:
                out.certain = False
                classes += 1
        empty = False
    if empty:
        return None
    out.weight = ids, classes, tags
    return out


def _closing(text: str, at: int) -> int | None:
    found = _next(text, at, ")")
    return found[0] if found else None


def _nth(text: str) -> tuple[int, int] | None:
    text = {"odd": "2n+1", "even": "2n"}.get(text, text.replace(" ", ""))
    m = re.fullmatch(r"(?:([+-]?\d{0,6})n)?([+-]?\d{1,6})?", text, re.ASCII)
    if m is None or not text:
        return None
    step = 0 if m[1] is None else int(m[1] + "1" if m[1] in ("", "+", "-") else m[1])
    return step, int(m[2] or 0)


class _Matcher:
    """Which rules fit an element. Each answer about an element and a part of a selector is worked out once."""

    def __init__(self, sheet: _Sheet) -> None:
        self.sheet, self.steps = sheet, 0
        self.known: dict[tuple[int, int, int, str], bool] = {}
        self.places: dict[int, int] = {}  # among its parent's elements
        self.classes: dict[int, frozenset[str]] = {}
        self.beside: dict[tuple[int, bool], object] = {}  # the element before it, or after

    def rules(self, tag) -> list[_Rule]:
        keys = [tag.name, "*", *(f".{c}" for c in _classes(tag))]
        if tag.get("id"):
            keys.append(f"#{tag['id']}")
        return [rule for key in dict.fromkeys(keys) for rule in self.sheet.rules.get(key, ())
                if self._fits(tag, rule.selector, len(rule.selector.parts) - 1)]

    def _fits(self, tag, selector: _Selector, k: int) -> bool:
        if not self._alone(tag, selector.parts[k]):
            return False
        if k == 0:
            return True
        join = selector.joins[k - 1]
        if join in "> ":
            parent = tag.parent
            return _is_tag(parent) and (self._fits(parent, selector, k - 1) if join == ">"
                                        else self._any(parent, selector, k - 1, "up"))
        before = self._beside(tag)
        return before is not None and (self._fits(before, selector, k - 1) if join == "+"
                                       else self._any(before, selector, k - 1, "back"))

    def _any(self, tag, selector: _Selector, k: int, way: str) -> bool:
        """Whether `tag`, or an element above it (or before it), fits the selector up to its part `k`."""
        passed, found = [], False
        while _is_tag(tag):
            key = (id(tag), id(selector), k, way)
            if key in self.known:
                found = self.known[key]
                break
            passed.append(key)
            if self._fits(tag, selector, k):
                found = True
                break
            tag = tag.parent if way == "up" else self._beside(tag)
        self.known.update(dict.fromkeys(passed, found))
        return found

    def _beside(self, tag, after: bool = False):
        """The next element, found once: a page may put any number of gaps between two."""
        key = id(tag), after
        if key not in self.beside:
            self.beside[key] = tag.find_next_sibling(True) if after else tag.find_previous_sibling(True)
        return self.beside[key]

    def _alone(self, tag, part: _Compound) -> bool:
        self.steps += 1
        if self.steps > _MAX_STEPS:
            raise _TooMuch
        if part.tag and part.tag != tag.name:
            return False
        if part.ids and any(tag.get("id") != i for i in part.ids):
            return False
        if part.classes:
            if id(tag) not in self.classes:
                self.classes[id(tag)] = frozenset(_classes(tag))
            if any(c not in self.classes[id(tag)] for c in part.classes):
                return False
        # A long attribute is looked through again by each rule that asks, so its length counts.
        self.steps += sum(len(tag.get(a[0]) or "") // 100 for a in part.attrs if a[1])
        return all(_has(tag, a) for a in part.attrs) and all(self._test(tag, t, arg) for t, arg in part.tests)

    def _test(self, tag, test: str, arg) -> bool:
        if test in ("is", "not"):
            return any(self._fits(tag, s, len(s.parts) - 1) for s in arg) is (test == "is")
        if test == "root":
            return tag.name == "html" and not _is_tag(tag.parent)
        if test in ("link", "any-link"):
            return tag.name == "a" and tag.has_attr("href")
        first, last = self._beside(tag) is None, self._beside(tag, after=True) is None
        if test != "nth-child":
            return {"first-child": first, "last-child": last, "only-child": first and last}[test]
        if id(tag) not in self.places:
            self.places.update((id(t), n) for n, t in enumerate(tag.parent.find_all(True, recursive=False), start=1))
        (step, offset), place = arg, self.places[id(tag)]
        return place == offset if step == 0 else (place - offset) % step == 0 and (place - offset) // step >= 0


def _is_tag(node) -> bool:
    return node is not None and getattr(node, "attrs", None) is not None and node.name != "[document]"


def _classes(tag) -> list[str]:
    found = tag.get("class") or []
    return found.split() if isinstance(found, str) else found


def _has(tag, test: tuple[str, str, str, bool]) -> bool:
    name, op, wanted, any_case = test
    if not tag.has_attr(name):
        return False
    if not op:
        return True
    value = tag[name]
    value = " ".join(value) if isinstance(value, list) else str(value or "")
    if any_case:
        value, wanted = value.lower(), wanted.lower()
    if op == "=":
        return value == wanted
    if op == "|=":
        return value == wanted or value.startswith(wanted + "-")
    return bool(wanted) and {"~=": wanted in value.split(), "^=": value.startswith(wanted),
                             "$=": value.endswith(wanted), "*=": wanted in value}[op]


# ── what an element's declarations come to ─────────────────────────────────────

def _expand(prop: str, value: str, important: bool) -> list[tuple[str, str, bool]]:
    """A shorthand as the properties it sets."""
    if prop == "overflow":
        x, _, y = value.partition(" ")
        pairs = [("overflow-x", x), ("overflow-y", y or x)]
    elif prop in ("margin", "padding", "inset"):
        sides = value.split(" ") if "(" not in value else ["?"]
        sides = [sides[0], sides[1 % len(sides)], sides[2 if len(sides) > 2 else 0],
                 sides[3] if len(sides) > 3 else sides[1 % len(sides)]]
        pairs = [(side if prop == "inset" else f"{prop}-{side}", v) for side, v in zip(_SIDES, sides, strict=True)]
    elif prop == "background":
        if value in _WIDE:
            pairs = [("background-color", value), ("background-image", value)]
        else:
            drawn = "(" in re.sub(r"\b(?:rgb|hsl)a?\(", "", value)  # an image, a gradient or a variable
            colours = [w for w in re.findall(r"[a-z#][\w-]*(?:\([^()]*\))?", value) if _colour(w) is not None]
            # A named colour that is not known here is not "no colour": what it is stays open.
            plain = re.fullmatch(r"none|0|0 0|", value) is not None
            pairs = [("background-color", colours[-1] if colours else "transparent" if plain else "?"),
                     ("background-image", "drawn" if drawn else "none")]
    else:
        pairs = [(prop, value)]
    return [(p, v if len(v) <= _MAX_VALUE else "?", important) for p, v in pairs]


def _value(prop: str, value: str):
    """What a declared value comes to: "?" where it is not worked out, None where a browser drops it."""
    if re.search(r"\b(?:var|env|attr|if)\(", value):
        return "?"
    if value == "?":
        return "?"
    if prop in _LENGTHS:
        if value in ("auto", "none", "normal"):
            return value
        if value.endswith("%") or (px := _size(value, MEDIUM_PX, MEDIUM_PX)) is None:
            # `_size` takes no negative: an offset is one as a rule
            px = _amount(value, {"px": 1.0, "em": 16.0, "rem": 16.0, "pt": 4 / 3, "in": 96.0, "vw": 4.0, "vh": 4.0}.get)
        return px if px is not None else "?" if re.search(r"[%(]|[a-z]$", value) else None
    if prop == "display":
        return value if _display(value) else None
    if prop == "visibility":
        return value if _visibility(value) else None
    if prop == "opacity":
        return value if _opacity(value) else "?" if "(" in value else None
    if prop == "font-size":
        px = _size(value, MEDIUM_PX, MEDIUM_PX)
        return px if px is not None else "?" if "(" in value else None
    if prop in _WORDS:
        return value if value in _WORDS[prop] else None
    if prop in ("color", "background-color"):
        return _colour(value) or "?"
    return value or None


def _look(declared: list[tuple[str, str, bool]]) -> dict:
    """The winning value of each property, from declarations in the order they apply."""
    out: dict = {}
    for important in (False, True):
        for prop, value, i in declared:
            if i is not important:
                continue
            if value in _WIDE:
                out.pop(prop, None)
                if prop == "color":
                    out[prop] = (0, 0, 0, 1.0) if value == "initial" else "inherit"
            elif (read := _value(prop, value)) is not None:
                out[prop] = read
    return out


_NAMED = {"white": "ffffff", "black": "000000", "red": "ff0000", "lime": "00ff00", "blue": "0000ff", "yellow": "ffff00",
          "aqua": "00ffff", "cyan": "00ffff", "fuchsia": "ff00ff", "magenta": "ff00ff", "silver": "c0c0c0",
          "gray": "808080", "grey": "808080", "maroon": "800000", "olive": "808000", "green": "008000",
          "purple": "800080", "teal": "008080", "navy": "000080", "orange": "ffa500", "snow": "fffafa",
          "ivory": "fffff0", "whitesmoke": "f5f5f5", "ghostwhite": "f8f8ff", "floralwhite": "fffaf0"}


def _colour(text: str) -> tuple[int, int, int, float] | None:
    """Red, green, blue and how solid it is; None where it is no colour known here."""
    if text == "transparent":
        return 0, 0, 0, 0.0
    digits = _NAMED.get(text) or (text[1:] if text.startswith("#") else "")
    if re.fullmatch(r"[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8}", digits):
        digits = "".join(c * 2 for c in digits) if len(digits) < 6 else digits
        r, g, b, a = (int(f"{digits}ff"[i:i + 2], 16) for i in (0, 2, 4, 6))
        return r, g, b, a / 255
    m = re.fullmatch(r"(rgb|hsl)a?\( ?([^()]+?) ?\)", text)
    parts = re.split(r" ?[,/] ?| ", m[2]) if m else []
    if len(parts) not in (3, 4):
        return None
    try:
        n = [float(p.removesuffix("%").removesuffix("deg")) / (100 if p.endswith("%") else 1) for p in parts]
    except ValueError:
        return None
    if m[1] == "hsl":
        r, g, b = (round(255 * c) for c in colorsys.hls_to_rgb(n[0] % 360 / 360, min(max(n[2], 0), 1),
                                                                min(max(n[1], 0), 1)))
    else:
        r, g, b = (round(min(max(c * 255 if p.endswith("%") else c, 0), 255))
                   for c, p in zip(n[:3], parts[:3], strict=True))
    return r, g, b, n[3] if len(n) > 3 else 1.0


def _same(text, ground) -> bool:
    """Whether words in the one colour, on the other, cannot be told from it."""
    if isinstance(text, str) or isinstance(ground, str) or ground[3] < 0.99:  # inherited, or not known
        return False
    return text[3] <= 0.01 or (text[3] >= 0.99 and all(abs(a - b) <= SAME_COLOUR for a, b in
                                                        zip(text[:3], ground[:3], strict=True)))


def _is(value, least=None, most=None) -> bool:
    return isinstance(value, float) and (least is None or value >= least) and (most is None or value <= most)


def _far(look: dict, places: tuple[str, ...], far: float = FAR_PX) -> bool:
    return look.get("position") in places and (
        any(_is(look.get(side), most=-far) for side in _SIDES)
        or any(_is(look.get(side), least=VERY_FAR_PX) for side in ("left", "right")))


def _cut(look: dict, axis: str) -> bool:
    """Whether the box is cut to nothing down (`y`) or across (`x`). Padding, or a least size, opens it again."""
    size, sides = ("height", ("top", "bottom")) if axis == "y" else ("width", ("left", "right"))
    opened = [look.get(f"min-{size}"), *(look.get(f"padding-{side}") for side in sides)]
    return (look.get(f"overflow-{axis}") in ("hidden", "clip", "scroll", "auto")
            and any(_is(look.get(p), most=TINY_PX) for p in (size, f"max-{size}"))
            and not any(v == "?" or _is(v, least=TINY_PX + .01) for v in opened))


def _clipped(look: dict) -> bool:
    """`clip` to an empty rectangle. It works only on what is taken out of the page's flow."""
    m = re.fullmatch(r"rect\(([^()]*)\)", str(look.get("clip", "")))
    if m is None or look.get("position") not in ("absolute", "fixed"):
        return False
    px = [_value("left", p) for p in re.split(r" ?, ?| ", m[1].strip())]
    return len(px) == 4 and all(_is(v) for v in px) and (px[2] - px[0] <= 0 or px[1] - px[3] <= 0)


def _clipped_path(look: dict) -> bool:
    path = str(look.get("clip-path", ""))
    m = re.fullmatch(r"inset\(([\d.]+)%\)", path, re.ASCII)
    return bool(m and float(m[1]) >= 50) or re.fullmatch(r"circle\(0(?:px|%)?(?: at [^()]*)?\)", path) is not None


# ── dropping it ────────────────────────────────────────────────────────────────

@dataclass
class PageCss:
    """The page's own sheets, read before its `<style>` elements go."""

    sheet: _Sheet
    #: Whether a sheet that is not read styles it too, as a book's does. A mail client takes none but the mail's own.
    more: bool


def read_page_css(soup, *, scripts: bool, xml: bool) -> PageCss | None:
    """None: too much to read. Nothing is judged then, for a background it sets would be missed."""
    sheet, size, more = _Sheet(), 0, False  # `more` matters only to a book: a web page's colours are judged by its own
    try:
        for tag in soup.find_all(["style", "link"]):
            if tag.name == "link":
                more |= xml and "stylesheet" in str(tag.get("rel") or "").lower()
                continue
            if str(tag.get("type") or "text/css").strip().lower() != "text/css" or tag.find_parent("template"):
                continue
            if scripts and tag.find_parent("noscript"):
                continue
            css = "".join(str(s) for s in tag.contents)
            if xml:
                css = html_entities.unescape(css.replace("<![CDATA[", "").replace("]]>", ""))
            more |= xml and "@import" in css
            size += len(css)
            if size > _MAX_SHEET:
                raise _TooMuch
            media = " ".join(str(tag.get("media") or "").lower().split())
            sheet.read(css, "yes" if any(m.strip() in _ON_SCREEN for m in media.split(",")) else "sometimes")
    except Exception:  # noqa: BLE001 — a sheet that cannot be read hides nothing
        return None
    return PageCss(sheet, more)


def drop_styled_away(soup, page: list, css: PageCss | None, *, scripts: bool) -> int:
    """Drop what the page's sheets, and the styles `html.py` does not judge, hide from its reader. How many elements."""
    if css is None:
        return 0
    try:
        return _Judge(soup, page, css, scripts).run()
    except Exception:  # noqa: BLE001 — too much work, or a sheet no one foresaw: the page is read as if it had none
        return 0


class _Judge:
    def __init__(self, soup, page: list, css: PageCss, scripts: bool) -> None:
        self.soup, self.page, self.more, self.scripts = soup, page, css.more, scripts
        self.matcher = _Matcher(css.sheet)
        self.twins: dict[int, set[str]] = {}
        self.work = 0

    def run(self) -> int:
        """All is judged first and dropped last, so a page that turns out to be too much is left as it was."""
        tags = self.soup.find_all(True)
        return self._shown_later(tags) if self.scripts else self._shown_once(tags)

    def _declared(self, tag) -> tuple[list, list, list[_Rule]]:
        """Its sheets' declarations in the order they apply, its own, and the rules that may apply or sometimes do."""
        fits = self.matcher.rules(tag) if self.matcher.sheet.rules else []
        sure = sorted((r for r in fits if r.applies == "yes"), key=lambda r: (r.layer, r.selector.weight, r.order))
        # Between layers, `!important` turns the order round.
        strong = sorted(sure, key=lambda r: (-r.layer, r.selector.weight, r.order))
        sheet = [d for r in sure for d in r.declared if not d[2]] + [d for r in strong for d in r.declared if d[2]]
        own = declarations(str(tag.get("style") or ""))[0] if tag.has_attr("style") else []
        own = [d for prop, value, important in own for d in _expand(prop, value, important) if d[0] in _USED]
        return sheet, own, [r for r in fits if r.applies != "yes"]

    def _spend(self, work: int) -> None:
        self.work += work
        if self.work > _MAX_WORK:
            raise _TooMuch

    def _look(self, declared: list[tuple[str, str, bool]]) -> dict:
        self._spend(len(declared))
        return _look(declared)

    def _letters(self, tag) -> str:
        self._spend(sum(1 for _ in tag.descendants))
        return re.sub(r"[\W_]+", "", tag.get_text()).lower()

    # ── where scripts run ──

    def _shown_later(self, tags: list) -> int:
        gone = []
        holds_block: set[int] = set()
        for tag in tags:
            if tag.name not in _INLINE:
                for above in tag.parents:
                    if id(above) in holds_block:
                        break
                    holds_block.add(id(above))
        for tag in tags:
            if any(tag is p for p in self.page) or not any(_is_words(c) for c in tag.children):
                continue
            sheet, own, others = self._declared(tag)
            if not any(d[0] == "font-size" for d in sheet):  # its own `style` alone is judged in `html.py`
                own = [d for d in own if d[0] != "font-size"]
            declared = sheet + own
            if not declared:
                continue
            far = VERY_FAR_PX if any(d[0] in _SIDES for d in own) else FAR_PX
            how = self._unseen_for_good(self._look(declared), far)
            if how and all(self._unseen_for_good(self._look(declared + [(p, v, True) for p, v, _ in r.declared]), far)
                           for r in others) and not self._drawn_beside(tag):
                gone.append((tag, how))
        count = 0
        for tag, how in gone:
            if tag.decomposed:
                continue
            count += 1
            if how == "box" and id(tag) not in holds_block:
                tag.decompose()  # nothing inside shows again
                continue
            _drop_words(tag)
        return count

    def _drawn_beside(self, tag) -> bool:
        """Whether the same letters and digits are drawn near it for the eye alone, as a price or a split heading is."""
        words, near = self._letters(tag), tag.parent
        for _ in range(2):
            if not words or not _is_tag(near) or near.name in ("body", "html"):
                return False
            if id(near) not in self.twins:
                drawn = []
                for t in near.descendants:
                    self._spend(1)
                    if _is_tag(t) and t.get("aria-hidden") == "true":
                        drawn.append(t)
                        if len(drawn) == 20:
                            break
                self.twins[id(near)] = {self._letters(t) for t in drawn if self._seen(t)}
            if words in self.twins[id(near)]:
                return True
            near = near.parent
        return False

    def _seen(self, tag) -> bool:
        sheet, own, _ = self._declared(tag)
        look = self._look(sheet + own)
        return not (tag.has_attr("hidden") or any(_hides(prop, look.get(prop)) for prop in _JUDGED)
                    or self._unseen_for_good(look, FAR_PX) or self._boxed_away(tag, look))

    @staticmethod
    def _unseen_for_good(look: dict, far: float) -> str:
        if _far(look, ("absolute", "fixed"), far) or _clipped(look) or (
                look.get("position") in ("absolute", "fixed") and _cut(look, "x") and _cut(look, "y")):
            return "box"
        if _is(look.get("font-size")) and look["font-size"] < MIN_PX:
            return "words"
        ground = look.get("background-color")
        if ground and look.get("color") and look.get("background-image", "none") == "none" and not _repainted(look) \
                and _same(look["color"], ground):
            return "words"
        return ""

    # ── where none run ──

    def _shown_once(self, tags: list) -> int:
        gone, styles, within = [], [], set()
        # Each element's text colour and what is behind it: "?" when that is not known.
        paint = {id(self.soup): ((0, 0, 0, 1.0), "?" if self.more else (255, 255, 255, 1.0))}
        faint = []
        for tag in tags:
            if id(tag.parent) in within:
                within.add(id(tag))
                continue
            sheet, own, others = self._declared(tag)
            maybe = [d for r in others if r.applies == "maybe" for d in r.declared]
            sheet += [(p, v, i) for p, v, i in maybe if p in _JUDGED and not _hides(p, _value(p, v))]
            look = self._look(_hints(tag) + sheet + own)
            if sheet:
                styles.append((tag, _as_style(sheet)))
            if self._boxed_away(tag, look) and not any(
                    not self._boxed_away(tag, self._look(sheet + own + [(p, v, True)])) for p, v, _ in maybe):
                gone.append(tag)
                within.add(id(tag))
                continue
            text, ground = paint.get(id(tag.parent), ("?", "?"))
            unsure = {p for p, _, _ in maybe}
            said = look.get("color", (0, 0, 238, 1.0) if tag.name == "a" and tag.has_attr("href") else "inherit")
            text = "?" if "color" in unsure or _repainted(look) else text if said == "inherit" else said
            if (look.get("background-image", "none") != "none" or "inset" in look.get("box-shadow", "")
                    or {"background-color", "background-image"} & unsure):
                ground = "?"
            elif (laid := look.get("background-color")) is not None and (laid == "?" or laid[3] > 0.01):
                ground = laid if laid == "?" or laid[3] >= 0.99 else "?"
            elif look.get("position") in ("absolute", "fixed") or any(
                    _is(look.get(f"margin-{side}"), most=-TINY_PX) for side in _SIDES):
                ground = "?"  # laid over something else
            paint[id(tag)] = text, ground
            if _same(text, ground) and any(_is_words(c) for c in tag.children):
                faint.append(tag)
        for tag, style in styles:
            if style:
                tag["style"] = f"{style};{tag.get('style') or ''}"
        count = 0
        for tag in gone:
            count += bool(tag.get_text(strip=True))
            tag.decompose()
        for tag in faint:
            count += 1
            _drop_words(tag)
        return count

    def _boxed_away(self, tag, look: dict) -> bool:
        if any(tag is p for p in self.page):
            return False
        if _far(look, ("absolute", "fixed", "relative", "sticky")) or _clipped(look) or _clipped_path(look) or any(
                _is(look.get(p), most=-FAR_PX) for p in ("margin-left", "margin-top", "text-indent")):
            return True
        shown_as = look.get("display", "")
        out_of_flow = look.get("position") in ("absolute", "fixed") or look.get("float", "none") != "none"
        sized = (out_of_flow or shown_as not in ("", "inline", "contents") and not shown_as.startswith("table")
                 or not shown_as and tag.name not in _INLINE and tag.name not in _TABLE)
        return sized and (_cut(look, "x") or _cut(look, "y"))


def _is_words(node) -> bool:
    return getattr(node, "attrs", None) is None and bool(node.strip())


def _drop_words(tag) -> None:
    """Drop the words it holds itself. A gap is kept: it parts the seen words on each side."""
    for text in [c for c in tag.children if _is_words(c)]:
        text.replace_with(" " if re.search(r"\s", text) else "")
    if tag.name == "a" and not tag.get_text(strip=True):
        tag.decompose()  # a link no one sees is not one of the page's


def _repainted(look: dict) -> bool:
    return any(look.get(p, "none") not in ("none", "normal", "border-box", "currentcolor") for p in _REPAINTS)


def _hides(prop: str, value) -> bool:
    if prop == "font-size":
        return _is(value) and value < MIN_PX
    if prop == "opacity":
        number = _amount(str(value), {"": 1.0, "%": 0.01}.get)
        return number is not None and number < MIN_OPACITY
    return value in ("none", "hidden", "collapse", "table-column", "table-column-group")


def _as_style(sheet: list[tuple[str, str, bool]]) -> str:
    """The sheets' winning say on what `html.py` judges, to stand before the element's own `style`."""
    wins: dict[tuple[str, bool], str] = {}
    for prop, value, important in sheet:
        read = value if value in _WIDE else _value(prop, value) if prop in _JUDGED else None
        if read == "?":
            wins.pop((prop, important), None)  # not worked out, so it hides nothing, nor does what it overrides
        elif read is not None and prop in _JUDGED:
            # Arithmetic is worked out; a size that follows its parent's stays as it was written.
            wins[prop, important] = f"{read}px" if prop == "font-size" and "(" in value else value
    return ";".join(f"{prop}:{value}{'!important' if important else ''}" for (prop, important), value in wins.items())


def _hints(tag) -> list[tuple[str, str, bool]]:
    """What old attributes say of colour. A sheet or a `style` overrides them."""
    out = []
    if tag.get("bgcolor"):
        out += _expand("background-color", _old_colour(str(tag["bgcolor"])), False)
    if tag.get("background"):
        out.append(("background-image", "drawn", False))
    colour = tag.get("color") if tag.name == "font" else tag.get("text") if tag.name == "body" else None
    return [*out, ("color", _old_colour(str(colour)), False)] if colour else out


def _old_colour(text: str) -> str:
    text = text.strip().lower()
    return f"#{text}" if re.fullmatch(r"[0-9a-f]{6}", text) else text

