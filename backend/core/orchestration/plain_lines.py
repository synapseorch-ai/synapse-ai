"""A step's result as a person reads it in a question (F1894): one `Name: value` line for each field, never JSON.

A Human step asks a person who may never have seen JSON to approve what a tool worked out, so an object or a list
filled into the question is laid out in lines. What they approve is still the value: every field is there, in its own
order, and each text and number reads exactly as it is held.

Nothing inside a value can pass for a field of its own. A text with a line break in it has every line set in under its
name, and a name that holds a line break, a colon, a quote or a character that can't be seen is written quoted.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

from core.secret_scrub import scrub_secrets_in
from core.templating import loads_within_depth

#: Nested deeper than this, a value stays JSON: lines set in that far are harder to read than the JSON.
MAX_DEPTH = 8

#: Wide enough to see in the app's own type, where a space is narrow: it is what shows whose line a line is.
_SET_IN = "    "
_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[_-]+[A-Za-z0-9]+)*")
_WORD_BREAK = re.compile(r"[_-]+|(?<=[a-z0-9])(?=[A-Z])")


class _Written(str):
    """A number as its JSON wrote it: `10.50` is never read back as `10.5`."""


class _TooDeep(ValueError):
    pass


def plain_lines(value: Any) -> str | None:
    """`value` in lines, or None when it is to be shown as it was: a text that is no JSON object or list, one that
    names a field twice (two readers could take two values from it), and what nests past `MAX_DEPTH`."""
    if isinstance(value, str):
        value = _parsed(value)
    if not isinstance(value, (dict, list)):
        return None
    try:
        # Masked once read and before it is laid out: a held secret of several lines stands escaped in the JSON, and
        # is broken up once each line is set in.
        return "\n".join(_block(scrub_secrets_in(value), 1))
    except _TooDeep:
        return None


def _parsed(text: str) -> Any:
    if not text.lstrip().startswith(("{", "[")):
        return None

    def once_each(pairs: list[tuple[str, Any]]) -> dict:
        if len({name for name, _ in pairs}) != len(pairs):
            raise ValueError("a name given twice")
        return dict(pairs)

    try:
        loads_within_depth(text)
        return json.loads(text, object_pairs_hook=once_each, parse_float=_Written, parse_int=_Written,
                          parse_constant=_Written)
    except (ValueError, RecursionError):
        return None


def _block(value: dict | list, depth: int) -> list[str]:
    if depth > MAX_DEPTH:
        raise _TooDeep
    if not value:
        return ["(empty)"]
    lines: list[str] = []
    if isinstance(value, dict):
        for name, held in zip(_names(value), value.values()):
            if _lays_out(held):
                lines.append(f"{name}:")
                lines += [_SET_IN + line if line else line for line in _said(held, depth)]
            else:
                lines.append(f"{name}: {_said(held, depth)[0]}")
        return lines
    numbered = any(isinstance(item, (dict, list)) and item for item in value)
    for number, item in enumerate(value, 1):
        mark = f"{number}. " if numbered else "- "
        first, *rest = _said(item, depth)
        lines.append(mark + first)
        lines += [" " * len(mark) + line if line else line for line in rest]
    return lines


def _lays_out(value: Any) -> bool:
    """Whether `value` takes lines of its own under its name."""
    if isinstance(value, (dict, list)):
        return bool(value)
    return isinstance(value, str) and value.splitlines() not in ([], [value])


def _said(value: Any, depth: int) -> list[str]:
    if isinstance(value, (dict, list)):
        return _block(value, depth + 1)
    if value is None:
        return ["(none)"]
    if isinstance(value, bool):
        return ["yes" if value else "no"]
    if isinstance(value, float):
        return [json.dumps(value)]
    return str(value).splitlines() or ["(empty)"]


def _names(value: dict) -> list[str]:
    """Each field's name in words (`order_id` and `orderId` are "Order id"); all as written when two would read the
    same, so no two fields are ever taken for one."""
    said = [_in_words(name) for name in value]
    if max(Counter(name.casefold() for name in said).values()) > 1:
        return [_as_written(name) for name in value]
    return said


def _in_words(name: Any) -> str:
    if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
        return _as_written(name)
    words = [w if len(w) > 1 and w.isupper() else w.lower() for w in _WORD_BREAK.split(name)]
    text = " ".join(words)
    return text[0].upper() + text[1:]


def _as_written(name: Any) -> str:
    name = str(name)
    plain = name and name == name.strip() and name.isprintable() and not set(name) & set(':"')
    return name if plain else json.dumps(name)
