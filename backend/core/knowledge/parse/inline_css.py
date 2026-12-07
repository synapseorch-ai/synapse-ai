"""What an element's own `style` attribute says of whether its text is seen, read as a browser reads it (F1788).

`html.py` leaves out text a reader never sees. Matching the attribute's text for `visibility:hidden` and its kind went
wrong both ways: `backface-visibility:hidden` hides nothing, and `opacity:.0` or `font-size:0 !important` hide all the
same. So the attribute is read as CSS declarations: comments, strings, blocks and escapes as CSS has them, exact
property names, the last declaration winning and `!important` over it, and numbers as numbers, `calc()` included.

Only the element's own attribute is read, never a stylesheet or a variable set on another element. Where it cannot be
read for certain (a variable, a value no browser knows, an escaped one, a string or bracket left open), any sign that it
hides is taken, and it shows nothing a parent hides: a prompt hidden from the reader must not reach a model.
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field

#: A smaller text is not seen: no one reads a letter under a pixel high.
MIN_PX = 1.0
#: A smaller opacity is none. Not 0.001 itself: site builders serve that for a block their script then fades in.
MIN_OPACITY = 0.001
#: A browser's own text size.
MEDIUM_PX = 16.0

_HIDES, _SHOWS, _INHERITS = "hides", "shows", "inherits"
#: CSS's own white space and digits: a no-break space or a full-width digit makes a value no browser takes.
_WS = " \t\r\n\f"
_SPACES = re.compile(f"[{_WS}]+")
_IMPORTANT = re.compile(f"![{_WS}]*important[{_WS}]*$", re.IGNORECASE | re.ASCII)
_ESCAPE = re.compile(rf"\\(?:([0-9a-fA-F]{{1,6}})[{_WS}]?|(.))", re.DOTALL)
_VAR = re.compile(r"var\( ?(--[\w-]+) ?(?:,([^()]*))?\)")
_UNSURE = re.compile(r"\b(?:var|env|attr|if)\(")
_NUMBER = re.compile(r"([+-]?(?:\d+\.\d+|\.\d+|\d+)(?:e[+-]?\d+)?)(%|[a-z]+)?", re.ASCII)
_MATH = re.compile(r"\s*(?:(?P<num>(?:\d+\.\d+|\.\d+|\d+)(?:e[+-]?\d+)?)(?P<unit>%|[a-z]+)?"
                   r"|(?P<fn>[a-z-]*)\(|(?P<op>[-+*/,)]))", re.ASCII)
#: The longest value whose arithmetic is worked out; a longer one is not certain.
_MATH_MAX = 300
#: How much one attribute's variables may come to, in characters: each use of one is its whole value again.
_FILLED_MAX = 200_000

_READ = ("display", "opacity", "content-visibility", "visibility", "font-size")
_NO_BOX = frozenset({"none", "table-column", "table-column-group"})  # a column's own text is never drawn
_BOX = frozenset({
    "block", "inline", "inline-block", "flex", "inline-flex", "grid", "inline-grid", "flow", "flow-root", "contents",
    "list-item", "table", "inline-table", "table-row", "table-cell", "table-row-group", "table-header-group",
    "table-footer-group", "table-caption", "-webkit-box", "-webkit-inline-box", "-webkit-flex"})
_SIZES = {"xx-small": 9.0, "x-small": 10.0, "small": 13.0, "medium": MEDIUM_PX, "large": 18.0, "x-large": 24.0,
          "xx-large": 32.0, "xxx-large": 48.0}
_FONT_TAG = (10.0, 13.0, 16.0, 18.0, 24.0, 32.0, 48.0)  # <font size="1"> to "7"
_PX = {"px": 1.0, "pt": 4 / 3, "pc": 16.0, "in": 96.0, "cm": 96 / 2.54, "mm": 96 / 25.4, "q": 96 / 101.6}
# `lh` follows a line height, which may be zero while the text is not: taken as zero.
_OF_PARENT = {"em": 1.0, "%": 0.01, "ex": 0.5, "ch": 0.5, "cap": 0.7, "ic": 1.0, "lh": 0.0}
_OF_ROOT = {"rem": 1.0, "rex": 0.5, "rch": 0.5, "rcap": 0.7, "ric": 1.0, "rlh": 0.0}
_VIEWPORT = re.compile(r"(?:[sld]?v|cq)(?:w|h|i|b|min|max)")
_VIEWPORT_PX = 4.0  # a hundredth of a phone's width
#: What may stand before the size in a `font`, one of each kind.
_FONT_WORDS = {"italic": "style", "oblique": "style", "small-caps": "variant", "bold": "weight", "bolder": "weight",
               "lighter": "weight", **{str(n): "weight" for n in range(100, 1000, 100)}, "condensed": "stretch",
               "expanded": "stretch", "semi-condensed": "stretch", "semi-expanded": "stretch"}
_NAME = r"-?[a-z_][\w-]*"
_FAMILY = re.compile(rf"(?!(?:inherit|initial|unset|revert|default)\b)(?:{_NAME}(?: {_NAME})*|\"[^\"]*\"|'[^']*')"
                     rf"(?: ?, ?(?:{_NAME}(?: {_NAME})*|\"[^\"]*\"|'[^']*'))*", re.ASCII)
_SYSTEM_FONTS = frozenset({"caption", "icon", "menu", "message-box", "small-caption", "status-bar"})


@dataclass
class InlineStyle:
    """An element's `style` attribute: each property's declared values, in order."""

    declared: dict[str, list[str]] = field(default_factory=dict)
    #: The one that wins, as (value, important): the last, and an `!important` one over any that is not.
    wins: dict[str, tuple[str, bool]] = field(default_factory=dict)
    #: Whether it was all read for certain.
    certain: bool = True
    filled: int = 0

    def unseen(self) -> bool:
        """Whether the element and all inside it are never drawn: nothing inside can undo these."""
        return (self._says("display", _display) == _HIDES or self._says("opacity", _opacity) == _HIDES
                or self._says("content-visibility", lambda v: _HIDES if v == "hidden" else _SHOWS) == _HIDES)

    def visible(self, parent: bool) -> bool:
        """The element's `visibility`, with its parent's."""
        said = self._says("visibility", _visibility)
        return parent if said in (None, _INHERITS) else said == _SHOWS

    def size(self, parent: float = MEDIUM_PX, root: float = MEDIUM_PX) -> float:
        """The element's text size in pixels, with its parent's and the page's."""
        said = self._says("font-size", lambda value: _font_size(value, parent, root))
        if said == _HIDES:
            return 0.0
        return _size(self._winner("font-size"), parent, root) or MEDIUM_PX if said == _SHOWS else parent

    def may_show(self, prop: str) -> bool:
        """Whether it sets `prop`, `visibility` or `font-size`, to anything that could undo a parent's hiding."""
        read = _visibility if prop == "visibility" else lambda value: _font_size(value, MEDIUM_PX, MEDIUM_PX)
        return any(self._one(prop, value, read) not in (_HIDES, _INHERITS) for value in self.declared.get(prop, []))

    def declare(self, prop: str, value: str, important: bool) -> None:
        self.declared.setdefault(prop, []).append(value)
        if important or not self.wins.get(prop, ("", False))[1]:
            self.wins[prop] = value, important

    def _winner(self, prop: str) -> str:
        return self.wins.get(prop, ("", False))[0]

    def _says(self, prop: str, read: Callable[[str], str | None]) -> str | None:
        """What the winning declaration says; None when there is none, or it is not certain and none hides."""
        if prop not in self.declared:
            return None
        said = self._one(prop, self._winner(prop), read)
        if self.certain and said is not None:
            return said
        return _HIDES if any(self._one(prop, value, read) == _HIDES for value in self.declared[prop]) else None

    def _one(self, prop: str, value: str, read: Callable[[str], str | None]) -> str | None:
        if value in ("inherit", "unset", "revert"):
            return _INHERITS if prop in ("visibility", "font-size") else _SHOWS
        if value == "initial":
            return _SHOWS
        if _UNSURE.search(value):  # what it falls back to, or this attribute sets it to, may hide: it never shows
            return _HIDES if read(_VAR.sub(self._variable, value).strip()) == _HIDES else None
        return read(value)

    def _variable(self, found: re.Match) -> str:
        value = self._winner(found[1]) or (found[2] or "").strip()
        self.filled += len(value)
        return value if self.filled <= _FILLED_MAX else "?"


def read_style(style: str) -> InlineStyle:
    declared, certain = declarations(style)
    out = InlineStyle(certain=certain)
    for prop, value, important in declared:
        out.declare(prop, value, important)
    return out


def declarations(style: str) -> tuple[list[tuple[str, str, bool]], bool]:
    """Each declaration in order, as (property, value, important), and whether all of it was read for certain."""
    parts, certain = _split(style)
    if not certain:  # where a browser picks up again after a broken part is not certain either: each piece counts
        parts = [*parts, *re.split(r"[;{}]", style)]
    out = []
    for part in parts:
        name, colon, value = part.partition(":")
        if not colon:
            continue
        important = _IMPORTANT.search(value) is not None
        value = _SPACES.sub(" ", _IMPORTANT.sub("", value)).strip(" ").lower()
        for prop, said in _longhands(_unescape(name).strip(_WS).lower(), value):
            if "\\" in said and prop in _READ:  # an escaped digit makes a name, not a size
                certain = False
            out.append((prop, _unescape(said), important))
    return out, certain


def font_tag_size(size: str) -> float | None:
    """`<font size>` in pixels: 1 to 7, or a step from 3. Like a size in a `style`, it does not follow its parent's."""
    found = re.fullmatch(r"\s*([+-]?)(\d{1,3})\s*", size, re.ASCII)
    if found is None:
        return None
    n = int(found[2])
    n = 3 + n if found[1] == "+" else 3 - n if found[1] == "-" else n
    return _FONT_TAG[min(max(n, 1), 7) - 1]


def _longhands(name: str, value: str) -> list[tuple[str, str]]:
    if name == "all":
        return [(prop, value) for prop in _READ]
    if name == "font":
        return [("font-size", _font_size_of(value))]
    return [("opacity" if name == "-webkit-opacity" else name, value)]


def _font_size_of(value: str) -> str:
    """The size in a `font` shorthand. A browser drops one that is not well formed: no size, unless it is zero."""
    if value in _SYSTEM_FONTS:
        return "small"
    if value in ("inherit", "unset", "revert", "initial") or _UNSURE.search(value):
        return value
    words = re.sub(" ?/ ?", "/", value).split(" ")
    for k, word in enumerate(words[:-1]):  # a family has to follow
        size, _, line = word.partition("/")
        number = _NUMBER.fullmatch(size)
        if size in _SIZES or size in ("smaller", "larger") or (number and (number[2] or float(number[1]) == 0)):
            before, family = [w for w in words[:k] if w != "normal"], " ".join(words[k + 1:])
            well_formed = (len({_FONT_WORDS.get(w) for w in before} - {None}) == len(before)
                           and (not line or line == "normal" or _NUMBER.fullmatch(line)) and _FAMILY.fullmatch(family))
            return size if well_formed or (number and float(number[1]) == 0) else ""
        if "(" in size:  # `calc()` and its kind hold spaces: the size is up to the bracket that closes it
            rest = " ".join(words[k:])
            return rest[:rest.rfind(")") + 1]
    return ""


def _split(style: str) -> tuple[list[str], bool]:
    """The declarations between top-level semicolons, comments out, and whether every string and bracket closed."""
    parts, now, closers, certain, i = [], [], [], True, 0
    while i < len(style):
        c = style[i]
        if c == "\\":
            now.append(style[i:i + 2])
            i += 2
        elif style.startswith("/*", i):
            end = style.find("*/", i + 2)
            now.append(" ")
            i = len(style) if end < 0 else end + 2
        elif c in "\"'":
            found = re.compile(rf"{c}(?:[^{c}\\\n]|\\.)*{c}", re.DOTALL).match(style, i)
            if found is None:
                return [*parts, "".join(now)], False
            now.append(found[0])
            i = found.end()
        elif style[i:i + 4].lower() == "url(" and (found := re.compile(r"url\(\s*(?![\s\"'])", re.I).match(style, i)):
            end = re.compile(r"(?:[^)\\\"'(\s]|\\.)*\s*\)", re.DOTALL).match(style, found.end())
            if end is None:
                return [*parts, "".join(now)], False
            now.append("url()")
            i = end.end()
        else:
            if c in "([{":
                closers.append({"(": ")", "[": "]", "{": "}"}[c])
            elif c in ")]}":
                if not closers or closers.pop() != c:
                    certain = False
            if c == ";" and not closers:
                parts.append("".join(now))
                now = []
            else:
                now.append(c)
            i += 1
    return [*parts, "".join(now)], certain and not closers


def _unescape(text: str) -> str:
    def char(found: re.Match) -> str:
        if found[1] is None:
            return found[2]
        code = int(found[1], 16)
        return chr(code) if 0 < code < 0x110000 and not 0xD800 <= code < 0xE000 else "\ufffd"

    return _ESCAPE.sub(char, text) if "\\" in text else text


# ── one property's value: hides, shows, or None when it is not certain ─────────

def _display(value: str) -> str | None:
    if value in _NO_BOX:
        return _HIDES
    return _SHOWS if value and all(word in _BOX for word in value.split(" ")) else None


def _visibility(value: str) -> str | None:
    return _HIDES if value in ("hidden", "collapse") else _SHOWS if value == "visible" else None


def _opacity(value: str) -> str | None:
    number = _amount(value, lambda unit: {"": 1.0, "%": 0.01}.get(unit))
    return None if number is None else _HIDES if number < MIN_OPACITY else _SHOWS


def _font_size(value: str, parent: float, root: float) -> str | None:
    px = _size(value, parent, root)
    if px is None:
        return None
    # Arithmetic with its units mixed up is dropped by a browser, and not checked for here: it hides but never shows.
    return _HIDES if px < MIN_PX else None if "(" in value else _SHOWS


def _size(value: str, parent: float, root: float) -> float | None:
    if value in _SIZES:
        return _SIZES[value]
    if value in ("smaller", "larger"):
        return parent / 1.2 if value == "smaller" else parent * 1.2

    def px(unit: str) -> float | None:
        if unit in _OF_PARENT:
            return _OF_PARENT[unit] * parent
        if unit in _OF_ROOT:
            return _OF_ROOT[unit] * root
        return _VIEWPORT_PX if _VIEWPORT.fullmatch(unit) else 1.0 if not unit and "(" in value else _PX.get(unit)

    plain = _NUMBER.fullmatch(value)
    if plain and float(plain[1]) == 0:
        return 0.0
    size = _amount(value, px)
    return None if size is None or (plain and size < 0) else size


def _amount(value: str, unit_size: Callable[[str], float | None]) -> float | None:
    """A number with its unit, or the arithmetic of `calc()`, `min()`, `max()` and `clamp()`; None for anything else."""
    plain = _NUMBER.fullmatch(value)
    if plain:
        size = unit_size(plain[2] or "")
        return None if size is None else float(plain[1]) * size
    if "(" not in value or len(value) > _MATH_MAX or value.count("(") > 30:
        return None
    try:
        result = _Arithmetic(value, unit_size).result()
        return result if math.isfinite(result) else None
    except (ValueError, ZeroDivisionError, OverflowError):
        return None


class _Arithmetic:
    def __init__(self, text: str, unit_size: Callable[[str], float | None]) -> None:
        self.text, self.at, self.unit_size = text, 0, unit_size
        self.token: re.Match | None = None
        self._next()

    def result(self) -> float:
        value = self._sum()
        if self.token is not None:
            raise ValueError("more after the value")
        return value

    def _next(self) -> None:
        if not self.text[self.at:].strip():
            self.token = None
            return
        self.token = _MATH.match(self.text, self.at)
        if self.token is None:
            raise ValueError("not arithmetic")
        self.at = self.token.end()

    def _op(self, ops: str) -> str | None:
        op = self.token["op"] if self.token is not None else None
        if not op or op not in ops:
            return None
        self._next()
        return op

    def _sum(self) -> float:
        value = self._product()
        while op := self._op("+-"):
            value += self._product() if op == "+" else -self._product()
        return value

    def _product(self) -> float:
        value = self._one()
        while op := self._op("*/"):
            value = value * self._one() if op == "*" else value / self._one()
        return value

    def _one(self) -> float:
        if sign := self._op("+-"):
            return self._one() if sign == "+" else -self._one()
        token = self.token
        if token is None or token["op"]:
            raise ValueError("a value is missing")
        self._next()
        if token["num"]:
            size = self.unit_size(token["unit"] or "")
            if size is None:
                raise ValueError("an unknown unit")
            return float(token["num"]) * size
        values = [self._sum()]
        while self._op(","):
            values.append(self._sum())
        if not self._op(")"):
            raise ValueError("a bracket is open")
        name = token["fn"]
        if name in ("", "calc", "-webkit-calc") and len(values) == 1:
            return values[0]
        if name in ("min", "max"):
            return min(values) if name == "min" else max(values)
        if name == "clamp" and len(values) == 3:
            return max(values[0], min(values[1], values[2]))
        raise ValueError("an unknown function")
