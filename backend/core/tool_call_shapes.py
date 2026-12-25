"""The shapes a tool call written as text comes in — one reader for the engine and the stream.

The engine's own shape is `{"tool": name, "arguments": {...}}`: what its prompt asks a model to write, and what it
turns a provider's native calls into. A model sometimes writes another one (F537): gpt-4.1-mini wrote OpenAI's
parallel-call pseudo-format, which OpenAI's own tool runner uses internally, as plain text —

    {"tool_uses": [{"recipient_name": "functions.lookup_product", "parameters": {"name": "hubspot"}}, …]}

— twice, in 1 of 12 TEAM0 runs. Nothing read it as a call, so it became the agent's answer, and the stream showed it.
`functions.` is OpenAI's namespace, not part of the name; `multi_tool_use.parallel` is the same block wrapped.

`calls_in` is what `react_engine._scan_tool_calls` and `answer_filter` both ask, so a shape one of them reads is a
shape the other holds back. A reply that is only JSON objects names no call (`bare_objects`); the engine decides,
from the tools it offered, whether those are a call's arguments (F551).

The pseudo-format is read only in its own shape (F1745): `recipient_name` and a `parameters` object and nothing else,
its name namespaced (`functions.…`), listed inside `tool_uses`, or one the turn offers. Read loosely, an agent's answer
that names a recipient (`{"welcome_email_body": …, "recipient_name": "Ana", …}`) reads as a call to a tool named
"Ana", and the agent, giving the same answer each time, is stopped for repeating that call.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Container

#: OpenAI's namespace for a function in its pseudo-format.
_NAMESPACE = "functions."
#: The pseudo-format's wrapper for parallel calls.
_PARALLEL = "multi_tool_use.parallel"


def is_engine_call(obj: Any) -> bool:
    """`{"tool": name, …}` with a name: the engine's own shape."""
    return isinstance(obj, dict) and isinstance(obj.get("tool"), str) and bool(obj["tool"].strip())


#: A pseudo-format entry's keys, all of them (F1745): an object with any other key is not one.
_ENTRY = frozenset(("recipient_name", "parameters"))


def _recipient(use: Any, offered: Container[str] | None = None, *, listed: bool = False) -> list[dict] | None:
    """One `{"recipient_name", "parameters"}` entry as engine calls; None when it is not one: any other key, no
    `parameters` object, or a bare name that is neither listed in `tool_uses` nor one of the `offered` tools."""
    if not isinstance(use, dict) or set(use) != _ENTRY:
        return None
    name, params = use.get("recipient_name"), use.get("parameters")
    if not isinstance(name, str) or not name.strip() or not isinstance(params, dict):
        return None
    name = name.strip()
    if name == _PARALLEL:
        return _uses(params.get("tool_uses"), offered)
    if name.startswith(_NAMESPACE):
        name = name[len(_NAMESPACE):]
    elif not listed and not (offered is not None and name in offered):
        return None
    return [{"tool": name, "arguments": params}] if name else None


def _uses(uses: Any, offered: Container[str] | None = None) -> list[dict] | None:
    if not isinstance(uses, list) or not uses:
        return None
    calls: list[dict] = []
    for use in uses:
        got = _recipient(use, offered, listed=True)
        if got is None:
            return None
        calls.extend(got)
    return calls


#: Other names a model gives a call's arguments, read when the call has no `arguments` (F758).
_ARGUMENT_KEYS = ("parameters", "args", "input")


def _with_arguments(call: dict) -> dict:
    """An engine call with its arguments under `arguments` (F758).

    A call with no `arguments` but other keys beside `tool` had them as its
    arguments: Claude Haiku wrote a Team hand-off as `{"tool": "assign",
    "member": …, "task": …}`, read as `assign` with nothing and refused. A lone
    `parameters`/`args`/`input` object is the arguments under another name. A
    call with `arguments`, or with nothing beside `tool`, is left as written.
    """
    if "arguments" in call:
        return call
    rest = {k: v for k, v in call.items() if k != "tool"}
    if not rest:
        return call
    if len(rest) == 1:
        (key, value), = rest.items()
        if key in _ARGUMENT_KEYS and isinstance(value, dict):
            return {"tool": call["tool"], "arguments": value}
    return {"tool": call["tool"], "arguments": rest}


def calls_in(obj: Any, offered: Container[str] | None = None) -> list[dict]:
    """The tool calls `obj` is, in the engine's shape; [] when it is not a call. `offered`, the turn's tool names
    when the caller has them, lets a pseudo-format call with a bare name be one."""
    if is_engine_call(obj):
        return [_with_arguments(obj)]
    if not isinstance(obj, dict):
        return []
    if "tool_uses" in obj:
        return _uses(obj["tool_uses"], offered) or []
    if "recipient_name" in obj:
        return _recipient(obj, offered) or []
    return []


def leading_objects(text: str) -> tuple[list[dict], str]:
    """The JSON objects `text` opens with, none of them a call, and what follows them; ([], text) otherwise.
    For F558: gpt-4.1-mini opened a reply with one call's arguments and went on to say the call was done."""
    import json

    decoder = json.JSONDecoder()
    rest, found = text.strip(), []
    while rest.startswith("{"):
        try:
            obj, end = decoder.raw_decode(rest)
        except ValueError:
            break
        if not isinstance(obj, dict) or not obj or calls_in(obj):
            return [], text
        found.append(obj)
        rest = rest[end:].lstrip()
    return (found, rest) if found else ([], text)


def bare_objects(text: str) -> list[dict]:
    """The JSON objects `text` is made of, when it is nothing but JSON objects and none of them a call; [] otherwise.
    For F551: gpt-4.1-mini answered with its calls' arguments alone — `{"order":"HP-2041"}` twice. Whether such a
    reply is arguments (not an answer) or a structured answer is the engine's to say, from the tools it offered."""
    found, rest = leading_objects(text)
    return found if not rest else []


def parallel_calls(call: Any) -> list[dict]:
    """The calls an engine-shaped call of OpenAI's `multi_tool_use.parallel` holds — `{"tool":
    "multi_tool_use.parallel", "arguments": {"tool_uses": [...]}}`, as gpt-4.1-mini wrote it (F558); [] for any other
    call. Whether to run them in its place is the engine's to say: an agent may offer a tool by that name."""
    if not is_engine_call(call) or call.get("tool") != _PARALLEL:
        return []
    return calls_in(call.get("arguments"))


def is_pseudo_format(obj: Any) -> bool:
    """Whether `obj` is a call in OpenAI's pseudo-format rather than the engine's own."""
    return not is_engine_call(obj) and bool(calls_in(obj))


# ── Text written in place of a call (F1883) ──────────────────────────────────────────────────────────────────────────
# A model CLI given the agent's tools as text makes a call by writing one `<tool_call>` block of valid JSON. A reply
# with no call the engine could read may still be shaped like one: the engine's markup holding broken JSON, another
# family's call markup, an offered tool's name followed by its arguments, or results and turns the model wrote itself
# as if a call had run. `written_calls` finds those shapes, and only those: prose that names a tool, JSON a person asked
# for, code in a fence or in backticks, and a sample dialogue are not calls.

@dataclass(frozen=True)
class Written:
    """One shape a reply wrote in place of a call: its kind, the words it wrote, and where they start."""

    #: "json" (a call whose JSON does not parse), "markup" (another family's call markup), "named" (an offered tool's
    #: name and its arguments) or "turn" (a turn or a result only Synapse writes).
    kind: str
    wrote: str
    at: int
    #: For "json": where its JSON broke, when it was read at all.
    why: str = ""


_FENCE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
_INLINE = re.compile(r"`[^`\n]+`")
#: The engine's own markup, read wherever the engine reads it (a fence's markers are dropped first, as it drops them).
_TOOL_CALL_BODY = re.compile(r"<tool_call>(.*?)(?:</tool_call>|\Z)", re.IGNORECASE | re.DOTALL)
#: The markup other model families are trained to call tools with: `<function_calls>` and `<invoke …>`, `<tool_use>`,
#: `<function_call>`, `<tool_code>` and `<function=name>`.
_MARKUP = re.compile(r"<(?:function_calls?|invoke|tool_use|tool_code)\b|<function=", re.IGNORECASE)
#: The lines only the engine writes into a transcript (`react_engine._ENGINE_MARKER`), at a line's start, also behind a
#: transcript's role label, as a model continuing it writes them.
_TURN = re.compile(r"^[ \t]*(?:(?:user|human|assistant|system)[ \t]*:[ \t]*)?"
                    r"(\[Turn \d+ [—–-]+ (?:Action|Observation|Partial)\]|<</?BROWSER_(?:HISTORY|STATE)>>)",
                    re.IGNORECASE | re.MULTILINE)
#: Another family's call written as JSON names its arguments under one of these.
_ARGUMENTS_KEY = re.compile(r'"(?:arguments|parameters|args|input)"\s*:')


def _blank(text: str, spans: list[tuple[int, int]]) -> str:
    out = list(text)
    for start, end in spans:
        out[start:end] = " " * (end - start)
    return "".join(out)


def _outside_code(text: str) -> tuple[str, list[tuple[int, int]]]:
    """`text` with its fenced and inline code blanked (positions kept), and where that code is."""
    fenced = [m.span() for m in _FENCE.finditer(text)]
    rest = _blank(text, fenced)
    inline = [m.span() for m in _INLINE.finditer(rest)]
    return _blank(rest, inline), fenced + inline


def _json_written(text: str, names: list[str]) -> Written | None:
    for m in _TOOL_CALL_BODY.finditer(text):
        body = m.group(1).replace("```json", "").replace("```", "").strip()
        try:
            value = json.loads(body)
        except ValueError as exc:
            msg, pos = getattr(exc, "msg", str(exc)), getattr(exc, "pos", None)
            if not isinstance(pos, int):
                return Written("json", "<tool_call>", m.start(), msg)
            # Where it broke, in its own words: a model cannot count to a character, but it can find these.
            near = " ".join(body[max(0, pos - 30):pos + 10].replace("`", "'").split())
            return Written("json", "<tool_call>", m.start(), f"{msg} at character {pos}, near `{near}`")
        if not calls_in(value):
            return Written("json", "<tool_call>", m.start(), "it names no tool")
    if names:
        alt = "|".join(re.escape(n) for n in names)
        m = re.search(rf'"tool"\s*:\s*"({alt})"', text)
        if m is None and _ARGUMENTS_KEY.search(text):
            m = re.search(rf'"(?:name|function|tool_name)"\s*:\s*"({alt})"', text)
        if m is not None:
            return Written("json", m.group(0), m.start())
    return None


def _named_written(text: str, code: list[tuple[int, int]], names: list[str]) -> Written | None:
    if not names:
        return None
    alt = "|".join(re.escape(n) for n in names)
    patterns = (
        # `name(`, `name:` or `name` and then a JSON object, at once or in a fence opened right after the name.
        re.compile(rf"(?<![\w.\-/\"'`])(?:functions\.|default_api[.:])?({alt})(?![\w\-])"
                    rf"\s*(?:\(\s*|:\s*)?(?:```[\w-]*[ \t]*\n\s*)?\{{\s*[\"}}]"),
        # The ReAct form: `Action: name` and, on the next line, `Action Input:`.
        re.compile(rf"^[ \t]*Action[ \t]*:[ \t]*`?({alt})`?[ \t]*\n[ \t]*Action[ \t]*Input[ \t]*:",
                    re.IGNORECASE | re.MULTILINE),
    )
    found = [m for p in patterns for m in p.finditer(text)
             if not any(start <= m.start(1) < end for start, end in code)]
    if not found:
        return None
    first = min(found, key=lambda m: m.start())
    return Written("named", first.group(1), first.start())


def _turn_written(prose: str, names: list[str]) -> Written | None:
    found: list[Written] = [Written("turn", m.group(1).strip("[]<>/"), m.start()) for m in _TURN.finditer(prose)]
    if names:
        alt = "|".join(re.escape(n) for n in names)
        # The engine's words for what a tool returned (`Tool 'name' returned:`), written by the model itself.
        found += [Written("turn", m.group(0), m.start())
                  for m in re.finditer(rf"\bTool ['\"]({alt})['\"] returned\b", prose)]
        # The ReAct form's result, on a line after an `Action:` line naming an offered tool.
        action = re.search(rf"^[ \t]*Action[ \t]*:[ \t]*`?(?:{alt})\b", prose, re.IGNORECASE | re.MULTILINE)
        if action is not None:
            seen = re.compile(r"^[ \t]*Observation[ \t]*:", re.IGNORECASE | re.MULTILINE).search(prose, action.end())
            if seen is not None:
                found.append(Written("turn", "Observation:", seen.start()))
    return min(found, key=lambda w: w.at) if found else None


def written_calls(text: str, offered) -> list[Written]:
    """What `text`, a reply in which no call was read, wrote in place of a call: one `Written` per kind found, in the
    order of the kinds above; [] when it wrote none. `offered` is the names of the tools the reply was offered: only
    those name a call written as a name and its arguments, or a result in the engine's words."""
    text = text or ""
    names = sorted({str(n) for n in (offered or ()) if n}, key=len, reverse=True)
    prose, code = _outside_code(text)
    found = [
        _json_written(text, names),
        (Written("markup", m.group(0), m.start()) if (m := _MARKUP.search(prose)) else None),
        _named_written(text, code, names),
        _turn_written(prose, names),
    ]
    return [w for w in found if w is not None]
