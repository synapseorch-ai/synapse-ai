"""The build-time practice run (F1619): a planned workflow run once on made-up answers before the person sees it.

The plan check judges what a step reads against what the steps before it declare (F1621's one read check, F1620's tool
answers, F1549 and F1618's fields). It can't see what code makes: after a Transform runs, nothing knows its output's
shape, so a Loop, a condition or a tool argument over it is unjudged; and a Transform's own code is never run over the
answer it reads, so a wrong path through that answer showed first on the run.

Here the plan runs once, with no model, no tool, no network and nothing stored:
- the run's input and each answer a step declares are made up from their shapes (`output_fields.sample`): a model step
  with `output_fields`, a Human step's form, an Evaluator's labels, a tool's declared answer (F1620's `tool_answers`);
  an answer nothing declares is unknown, and no step that reads it is practised;
- If/Else, Switch, Merge, Extract JSON and Print run through the engine's own executors on an in-memory run; a Loop
  goes through its list as the engine's does (`loop_record`, `promote_loop_results`); a Tool step's set arguments are
  rendered as the engine renders them (`render_tool_arguments`), and the tool is not called;
- a Transform's code runs in the code runner with no network (`Network.NONE`); a runner that can't promise that, or
  the host runtime, runs nothing here, and that step is said as not practised. A Vault file its code reads is the
  value an earlier step of the plan wrote there, or one with the shape (columns, keys and their types) of the file
  the workspace has, rows made up: never its contents;
- a Tool step that reads a Vault file the workspace has (`vault_read`) answers with that file's shape too (F1878);
- each way through an If/Else, a Switch and an Evaluator runs once, to the caps.

What it finds is only a read of what a made-up value lacks: a key or field not there, a list that is not one, a value
of the wrong type to read into. A failure that depends on the value itself (a made-up 0 divided by, a date parsed out
of made-up text) says nothing, as made-up values can't stand in for real ones. Parsing the run's own message as JSON
is not one (F1867): a run starts with its message in words, so that is a guess at its shape unless the person said
the message is JSON, and it goes back. A finding about a value an MCP server's
declaration made is a note, as that declaration may be wrong (F1620's rule).

A read of a column or key a Vault file the workspace has doesn't have is one too (F1878), and is found however the
code meets it: one it stops on, one it catches and goes on from (inside a `try` that passes over the failure, every
row is skipped and the run says nothing), and one made-up rows never reach, behind a check of a value, found in the
code itself. What goes back names the file's real columns or keys: names only, never a row's values.
"""
from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

_log = logging.getLogger(__name__)

#: How far one practice goes: ways through a plan, step runs in all, and Transforms run. Past a cap the rest is not
#: practised, and nothing is said of it: what was practised still holds.
MAX_PATHS = 32
MAX_STEP_RUNS = 300
MAX_TRANSFORMS = 12
#: How long one Transform may run here, at most.
TRANSFORM_SECONDS = 20
#: How often one way through may come back to the same step (a route back to an earlier step).
MAX_VISITS = 2
#: How much of a Vault file the workspace has is read for its shape.
FILE_ROWS = 200
FILE_BYTES = 256 * 1024

#: A JSON parse that failed, as a Transform prints it (F1867).
_JSON_ERROR = re.compile(r"^(?:json\.decoder\.)?JSONDecodeError: ")
#: The run's own message, as a step's code reads it.
_MESSAGE_KEYS = frozenset({"user_input", "user_query"})
#: What goes back when code parses the run's message as JSON nobody said it is (F1867).
MESSAGE_NOT_JSON = ("its code parses the run's message as JSON, but a run starts with its message in words: read the "
                    "facts in it with a model step that answers them as `output_fields`, unless the person said the "
                    "message is JSON")
#: What a read of a value that lacks something raises, by the last line of the traceback a Transform prints.
_SHAPE_ERRORS = re.compile(
    r"^(AttributeError|KeyError|IndexError): |"
    r"^TypeError: (string indices must be integers|list indices must be integers|'[A-Za-z]+' object is not "
    r"(subscriptable|iterable)|'NoneType' object|argument of type)")


@dataclass(frozen=True)
class Finding:
    """A step that read what a made-up value lacks: its id, its name, what it read, and whether the value came from
    an MCP server's declaration (said as a note, never sent back)."""

    step_id: str
    step_name: str
    says: str
    mcp: bool = False


@dataclass
class Practice:
    findings: list[Finding] = field(default_factory=list)
    #: Steps whose code was not run here, each with why (D1: a runner that can't promise no network).
    not_run: list[str] = field(default_factory=list)
    paths: int = 0
    step_runs: int = 0
    transforms: int = 0
    #: Each way's state where it ended and the keys it holds no value for (`{"state", "unknown"}`), kept only when the
    #: practice follows one way (`follow`): what a test holds the engine's own run to.
    ended: list[dict] = field(default_factory=list)


class NotPractised(Exception):
    """A Transform this install can't run with no network: said on the card, the rest practised."""


class _Off(Exception):
    """No code runs here at all (`set_runner(OFF)`): the Transform is left out, nothing said."""


@dataclass
class CodeRun:
    """What a Transform's practice run gave: its result, or the last line of what it raised; and, where the run was
    watched, each `[key]` read of a row or object that lacked the key, with the keys it had (F1878)."""

    result: Any = None
    error: str | None = None
    missed: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)


#: How a watched run says a `[key]` read that found no such key (F1878): one line on its stderr each.
_MISS = "#synapse-practice-miss# "
#: What a watched run runs before the step's code, after the wrapper's own head (`json`, `_SynapseState`): each `[key]`
#: read of a CSV row (`csv.DictReader`), a JSON object (`json.loads`) or a value from `state` that lacks the key is
#: said, with the keys it had, even when the code catches the KeyError; it still raises as it would. Only where a Vault
#: file the workspace has is in the practice: a read code catches is how a guessed column skips every row in silence.
#: A `.get` with its default is not a miss: it says what it does when the key is absent.
_WATCH = (
    "import csv as _practice_csv, sys as _practice_sys\n"
    "_practice_seen = set()\n"
    "def _practice_missing(self, key):\n"
    "    seen = (str(key), tuple(sorted(map(str, self))))\n"
    "    if seen not in _practice_seen and len(_practice_seen) < 50:\n"
    "        _practice_seen.add(seen)\n"
    f"        _practice_sys.stderr.write({_MISS!r} + json.dumps([seen[0], list(seen[1])]) + '\\n')\n"
    "    raise KeyError(key)\n"
    "class _PracticeRow(dict):\n"
    "    __missing__ = _practice_missing\n"
    "_SynapseState.__missing__ = _practice_missing\n"
    "_practice_next = _practice_csv.DictReader.__next__\n"
    "_practice_csv.DictReader.__next__ = lambda self: _PracticeRow(_practice_next(self))\n"
    "_practice_loads = json.loads\n"
    "def _practice_json_loads(s, *args, **kwargs):\n"
    "    if not args and all(kwargs.get(k) is None for k in ('cls', 'object_hook', 'object_pairs_hook')):\n"
    "        kwargs['object_hook'] = _PracticeRow\n"
    "    return _practice_loads(s, *args, **kwargs)\n"
    "json.loads = _practice_json_loads\n"
)


def _misses_in(stderr: str) -> tuple[str, list[tuple[str, tuple[str, ...]]]]:
    """(stderr without a watched run's miss lines, the misses they said)."""
    kept: list[str] = []
    missed: list[tuple[str, tuple[str, ...]]] = []
    for line in (stderr or "").splitlines(keepends=True):
        if not line.startswith(_MISS):
            kept.append(line)
            continue
        try:
            key, keys = json.loads(line[len(_MISS):])
            missed.append((str(key), tuple(str(k) for k in keys)))
        except (ValueError, TypeError):
            continue  # a line cut short by the runner's cap says nothing
    return "".join(kept), missed


#: The code runner a practice's Transforms run in (a `core.execution` runner), `OFF` for none, or None for the one
#: this install runs code in (`get_runner`).
OFF = "off"
_runner: Any = None


def set_runner(runner: Any) -> None:
    """Run a practice's Transforms in `runner`, in none (`OFF`: each is left out, nothing said), or in this install's
    own again (None). The test suite sets `OFF`, as `render.set_renderer` and `build_plan.set_plan_page_reader` are
    set there, so no test starts Docker through a plan it checks; a test of the practice sets its own."""
    global _runner
    _runner = runner


async def _run_code(code: str, state: dict, files: dict, seconds: int, watch: bool = False) -> CodeRun:
    """Run a Transform's code once, with no network. `watch`: each `[key]` read that finds no such key is said too
    (`_WATCH`, F1878), the step's own lines numbered as without it."""
    import os

    from core.execution import DockerUnavailable, ExecRequest, ExecUnsupported, Network, get_runner, wrap_transform
    from core.execution.scripts import transform_failure, transform_line_offset

    if _runner == OFF:
        raise _Off()
    if _runner is None and os.environ.get("SYNAPSE_TRANSFORM_RUNTIME", "").strip().lower() == "host":
        raise NotPractised("code here runs on this computer, which can't be kept off the network")
    prefix = _WATCH if watch else ""
    try:
        result = await (_runner or get_runner()).run(ExecRequest(
            code=wrap_transform(prefix + code, state, files), network=Network.NONE, timeout_s=seconds,
            vault_path=None, max_stdout=1_000_000, max_stderr=200_000))
    except ExecUnsupported:
        raise NotPractised("this install can't run code with no network") from None
    except DockerUnavailable:
        raise NotPractised("Docker isn't running here") from None
    stderr, missed = _misses_in(result.stderr)
    if result.timed_out:
        return CodeRun(error=None, missed=missed)
    if result.exit_code != 0:
        said = transform_failure(stderr, code, transform_line_offset(state, files) + prefix.count("\n"),
                                 result.exit_code)
        raised = _raised(stderr)
        return CodeRun(error=f"{raised}\n{said}" if raised else said, missed=missed)
    try:
        return CodeRun(result=json.loads(result.stdout).get("result"), missed=missed)
    except (ValueError, AttributeError):
        return CodeRun(result=result.stdout.strip() or None, missed=missed)


def _raised(stderr: str) -> str:
    """The traceback's last line: what the code raised, by its type."""
    lines = [ln for ln in (stderr or "").splitlines() if ln.strip() and not ln[:1].isspace()]
    return lines[-1].strip() if lines else ""


# ── made-up values ────────────────────────────────────────────────────────────────────────────────────────────────

UNKNOWN = object()


def _declared_value(declaration: dict) -> Any:
    """A tool's declared answer made up, or `UNKNOWN`. One known at its first level only is made up when each field
    names its type, its lists empty, as what is in them is not known; else it is unknown."""
    from core.orchestration.output_fields import field_type, sample

    fields = declaration.get("fields") or []
    if not declaration.get("first_level"):
        return sample(fields)
    if not all(f.get("type") for f in fields) or any(field_type(f.get("type")) == "object" for f in fields):
        return UNKNOWN
    made = sample(fields)
    for f in fields:
        if field_type(f.get("type")) == "list":
            made[f["name"].strip()] = []
    return made


@dataclass(frozen=True)
class Made:
    """A step's made-up answer as the run would hold it, or `UNKNOWN`; `mcp` when an MCP server's declaration made it."""

    value: Any
    mcp: bool = False


def made_answer(step: Any, answers: dict[str, dict]) -> Made:
    """The answer a model, Human or Tool step gives in the practice, as the engine would write it to its key: a model
    step's declared fields made up (none declared: unknown, as its words are); a Human step's form answered (no form:
    its words); a tool's declared answer made up, as its text, which the engine keeps (`mcp_text`) and types where
    `state_schema` says. `answers`: `step_answers.tool_answers`. Every other step: unknown."""
    from core.orchestration.output_fields import sample
    from core.orchestration.state_reads import tool_part
    from core.orchestration.step_answers import declared_fields, human_fields

    kind = step.type
    if kind in ("llm", "agent"):
        declared = declared_fields(step.model_dump())
        return Made(sample(declared) if declared else UNKNOWN)
    if kind == "human":
        fields = human_fields(step.model_dump())
        return Made(sample(fields) if fields else "example answer")
    if kind == "tool":
        declaration = answers.get(tool_part(step.forced_tool or ""))
        value = _declared_value(declaration) if declaration is not None else UNKNOWN
        if value is UNKNOWN:
            return Made(UNKNOWN)
        return Made(json.dumps(value), mcp=declaration.get("owner") == "mcp")
    return Made(UNKNOWN)


def _file_shape(path: str, text: str) -> str | None:
    """A Vault file's shape with its values made up (D3): a CSV's columns with two made-up rows, a JSON value's keys
    and types; None for anything else, which leaves the step unpractised. Its own values are never kept: a CSV whose
    first row may be data, not column names, is not read for a shape at all, and an object keyed by its own values
    has its keys made up too (F1878)."""
    from core.orchestration.output_fields import sample

    text = text[:FILE_BYTES]
    if path.lower().endswith(".csv"):
        rows = list(csv.reader(io.StringIO(text)))[: FILE_ROWS + 1]
        if not rows or not _is_header(rows[0]):
            return None
        header, body = rows[0], rows[1:]
        numeric = [bool(body) and all(_is_number(r[i]) for r in body if i < len(r) and r[i].strip())
                   for i in range(len(header))]
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(header)
        for n in (1, 2):
            writer.writerow([str(2 + n) if numeric[i] else f"example {h} {n}" for i, h in enumerate(header)])
        return out.getvalue()
    if path.lower().endswith(".json"):
        try:
            value = json.loads(text)
        except ValueError:
            return None
        return json.dumps(_made_like(value, sample))
    return None


def _is_number(text: str) -> bool:
    try:
        float(text.replace(",", ""))
    except ValueError:
        return False
    return True


def _made_like(value: Any, sample: Callable) -> Any:
    """A value with `value`'s keys and types, its own values made up; an object keyed by its own values (F1878) has
    its keys made up too, its first two values kept in shape."""
    if isinstance(value, dict):
        if _keyed_by_data(value):
            return {f"example key {n}": _made_like(v, sample) for n, v in enumerate(list(value.values())[:2], 1)}
        return {k: _made_like(v, sample) for k, v in value.items()}
    if isinstance(value, list):
        return [_made_like(value[0], sample)] * 2 if value else []
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return 3
    if value is None:
        return None
    return "example text"


# ── a Vault file the workspace has, by its names (F1878) ─────────────────────────────────────────────────────────

#: How many of a file's names are kept, and said, at most; and how long one name may be.
MAX_NAMES = 60
_NAME_CHARS = 80

# What may leave the practice of a person's file is its names, never a row's values. A CSV's first row is taken for its
# column names, and a JSON object's keys for names, only where they can't be data: one gate (`_is_header`,
# `_keyed_by_data`) for the shape fed to code, for each finding and card line that names them, and for the planner's
# context. In doubt, a file gives no names and is practised as if the workspace didn't have it: a safe miss.

#: A cell or key that looks like data, not a name: an email, a link or domain, three digits or more (an id, a year,
#: a phone, an amount), a number or money, a time, a date, a phone in international form, a month and a day.
_DATA_CELL = re.compile(
    r"@|://|^www\.|^[\w-]+(?:\.[\w-]+)+$|\d{3,}|^[-+(]?[$€£¥₹]?\s*\d+(?:[.,]\d+)*\s*%?\)?$|\d{1,2}:\d{2}"
    r"|\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}|^\+\d|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d",
    re.IGNORECASE)
#: Words a column's name is commonly made of: the evidence that a first row names columns rather than holds a row.
_COLUMN_WORDS = frozenset("""
    id ids no num number code ref reference key uuid sku name names first last full middle title type kind category
    group tag label status state stage step phase priority email mail phone mobile fax tel address street city town
    county region country zip postcode postal location lat lng lon latitude longitude url link website site domain
    date time datetime day week month year created updated modified deleted sent received issued due start end
    opened closed paid price amount total subtotal sum cost fee tax discount balance budget currency rate qty
    quantity count unit units size weight height width length colour color value score rating rank percent
    product item order invoice quote quoted receipt payment method account customer client user owner contact lead
    deal company organisation organization vendor supplier member employee manager team role department
    description desc summary note notes comment comments message subject body text content source channel campaign
    project task ticket issue assignee reviewer approver approved approval follow followup reminder age gender
    """.split())
#: What a JSON file's own objects are also commonly made of. Not evidence for a CSV's first row, whose cells may well
#: be such words as data ("active", "plan").
_FIELD_WORDS = _COLUMN_WORDS | frozenset("""
    plan tier data item list result record row entry detail info setting config option version value field file
    event action active enabled
    """.split())
#: A JSON key that is a name: a word, written as code names things.
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,39}")


def _words(name: str) -> set[str]:
    """The words of a column's name, split on `_`, `-`, spaces and camelCase, a plural's `s` aside."""
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", _bare(name))
    words = {w for w in re.split(r"[^a-z0-9]+", name.lower()) if w}
    return words | {w[:-1] for w in words if len(w) > 3 and w.endswith("s")}


def _is_header(row: list[str]) -> bool:
    """Whether a CSV's first row is its column names: none of it looks like data (`_DATA_CELL`, an empty or repeated
    cell, long text), and more of it than not is made of common column words. "Ann Lee,Chennai" is not; a real header
    of uncommon words is not either, which is the safe miss."""
    cells = [_bare(c).strip() for c in row]
    if not cells or any(not c or len(c) > 40 or len(c.split()) > 5 or _DATA_CELL.search(c) for c in cells):
        return False
    if len({c.lower() for c in cells}) < len(cells):
        return False
    return 2 * sum(1 for c in cells if _words(c) & _COLUMN_WORDS) > len(cells)


def _keyed_by_data(obj: dict) -> bool:
    """Whether an object is a map keyed by its own values (an email, an id, a person's name to their record), whose
    keys are data: any key that looks like data or isn't a word as code writes one, two entries or more whose values
    are all objects with the same keys, or fewer than half its keys made of common field words. A first name is
    written just as a key is ({"Riya": 12}), so names need a sign of being names, as a CSV's header does."""
    if not obj:
        return False
    if any(not _IDENT.fullmatch(str(k)) or _DATA_CELL.search(str(k)) for k in obj):
        return True
    values = list(obj.values())
    if len(values) > 1 and all(isinstance(v, dict) for v in values) and len({frozenset(v) for v in values}) == 1:
        return True
    return 2 * sum(1 for k in obj if _words(str(k)) & _FIELD_WORDS) < len(obj)


@dataclass(frozen=True)
class _Shape:
    """A Vault file the workspace has, as the practice uses it: its text with made-up rows (`_file_shape`), a CSV's
    columns or every key a JSON file's objects have (`names`), and the key sets of the made-up rows or objects code
    meets (`rows`). Names only: never a row's values."""

    path: str
    text: str
    csv: bool
    names: tuple[str, ...]
    rows: frozenset
    #: Whether it holds an object keyed by its own values, whose keys the practice made up.
    maps: bool = False


def _shape_of(path: str, text: str) -> _Shape | None:
    """`path`'s file by its shape, or None for a file the practice doesn't read for one: not a CSV or JSON, or one
    that gives no names (`_is_header`, `_keyed_by_data`), which is then practised as before. Never raises."""
    try:
        made = _file_shape(path, text)
        if made is None:
            return None
        if path.lower().endswith(".csv"):
            header = next(csv.reader(io.StringIO(made)), [])
            return _Shape(path, made, True, tuple(header), frozenset({frozenset(header)})) if header else None
        value = json.loads(text[:FILE_BYTES])
        keys: dict[str, None] = {}
        _keys_in(value, keys)
        sets: set[frozenset] = set()
        _key_sets(json.loads(made), sets)
        return _Shape(path, made, False, tuple(keys), frozenset(sets), _has_map(value)) if keys else None
    except Exception as exc:  # noqa: BLE001 — a file not read for its shape is a step practised as before
        # Its kind only: a parse error's words could quote the file.
        _log.debug("practice: %s not read for its shape: %s", path, type(exc).__name__)
        return None


def _keys_in(value: Any, out: dict[str, None], depth: int = 0) -> None:
    """Every key `value`'s objects have, at any depth, in the order met: a key only some items have is one too. An
    object keyed by its own values gives none of its keys; what it holds is still read."""
    if depth > 20 or len(out) >= 500:
        return
    if isinstance(value, dict):
        named = not _keyed_by_data(value)
        for k, v in value.items():
            if named:
                out.setdefault(str(k), None)
            _keys_in(v, out, depth + 1)
    elif isinstance(value, list):
        for v in value:
            _keys_in(v, out, depth + 1)


def _has_map(value: Any, depth: int = 0) -> bool:
    if depth > 20:
        return False
    if isinstance(value, dict):
        return _keyed_by_data(value) or any(_has_map(v, depth + 1) for v in value.values())
    return isinstance(value, list) and any(_has_map(v, depth + 1) for v in value)


def _key_sets(value: Any, out: set[frozenset]) -> None:
    """The key sets of the objects code meets in the made-up value: an object keyed by data is not a row."""
    if isinstance(value, dict):
        if value and not _keyed_by_data(value):
            out.add(frozenset(str(k) for k in value))
        for v in value.values():
            _key_sets(v, out)
    elif isinstance(value, list):
        for v in value:
            _key_sets(v, out)


def names_of(path: str, text: str) -> dict[str, list[str]] | None:
    """A Vault file's names, for the planner before it plans (F1878): a CSV's `columns`, a JSON file's `keys`; None
    for any other file. Names only, never a row's values."""
    shape = _shape_of(path, text)
    if shape is None or not shape.names:
        return None
    return {"columns" if shape.csv else "keys": [_bare(n)[:_NAME_CHARS] for n in shape.names[:MAX_NAMES]]}


def _names_said(names: Any, most: int = MAX_NAMES) -> str:
    names = [" ".join(_bare(str(n)).split())[:_NAME_CHARS] for n in names]
    said = ", ".join(f"`{n}`" for n in names[:most])
    return said + (f" and {len(names) - most} more" if len(names) > most else "")


def _guessed_said(shape: _Shape, keys: list[str]) -> str:
    """What goes back of the columns or keys code reads from `shape`'s file that it doesn't have."""
    fails = "Those reads fail" if len(keys) > 1 else "That read fails"
    then = "the run stops there, or, where the code catches the failure, goes on without a word"
    if shape.csv:
        some = "such columns" if len(keys) > 1 else "such column"
        return (f"its code reads {_names_said(keys, 8)} from the rows of {shape.path}, and the file has no {some}: "
                f"its columns are {_names_said(shape.names)}. {fails} on every row: {then}")
    some = "such keys" if len(keys) > 1 else "such key"
    return (f"its code reads {_names_said(keys, 8)} from {shape.path}, and the file's objects have no {some}: its "
            f"keys are {_names_said(shape.names)}. {fails} every time: {then}")


def _bare(name: str) -> str:
    return name.lstrip("\ufeff")


def _missed(raw: list[tuple[str, tuple[str, ...]]], shapes: dict[str, _Shape]) -> list[tuple[_Shape, str]]:
    """The watched run's misses that are reads of a Vault file's rows or objects (their keys are exactly a made-up
    row's) of a name the file has nowhere: `(its file, the name)`."""
    out: list[tuple[_Shape, str]] = []
    for key, keys in raw:
        have = frozenset(keys)
        for shape in shapes.values():
            if have in shape.rows and _bare(key) not in {_bare(n) for n in shape.names} and (shape, key) not in out:
                out.append((shape, key))
    return out


def _key_error(raised: str) -> str | None:
    """The key a `KeyError: 'name'` names."""
    m = re.match(r"""^KeyError: (['"])(.*)\1$""", raised)
    return m.group(2) if m else None


#: What a CSV row source takes beyond its text that changes its columns: code naming its own, or another dialect.
_RENAMES = frozenset({"fieldnames", "dialect", "restkey", "delimiter", None})
#: Calls that hand back the rows they are given, in some order or part.
_KEEPS_ROWS = frozenset({"list", "sorted", "reversed", "tuple", "iter"})


def _state_read(node: Any) -> str | None:
    """The key a node reads straight out of `state`: `state.k`, `state['k']`, `state.get('k')`."""
    import ast

    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "state":
        return node.attr
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "state" \
            and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
        return node.slice.value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" \
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "state" and node.args \
            and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
        return node.args[0].value
    return None


def _guessed_columns(code: str, files: dict[str, _Shape], keys: dict[str, _Shape]) -> dict[str, list[str]]:
    """The columns code reads from a Vault CSV's rows that the file doesn't have, found in the code itself (F1878): a
    read made-up rows never reach (behind a check of a value they never have) is judged too. `files`: the CSVs its
    `read_vault` reads, by path; `keys`: the state keys holding a Tool step's read of one.

    Only rows `csv.DictReader` makes of that file's text (its columns as the file has them) count, read as
    `row['name']` with the name written out, by a name bound to nothing but such rows. A field the code sets on a row
    is its own; a row handed to a function of the code's own, or updated whole, is left alone; a header the code
    renames, or reads in another dialect, leaves the step alone. Names are compared with case and spaces aside, as a
    header tidied in its text still reads. Never raises."""
    import ast

    shapes = {p: s for p, s in files.items() if s.csv and len(s.names) > 1}
    by_key = {k: s for k, s in keys.items() if s.csv and len(s.names) > 1}
    if not shapes and not by_key:
        return {}
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return {}
    shapes.update({s.path: s for s in by_key.values()})
    nodes = list(ast.walk(tree))
    if any(isinstance(n, ast.Attribute) and n.attr == "fieldnames" and isinstance(n.ctx, ast.Store) for n in nodes):
        return {}

    text: dict[str, set[str]] = {}

    def text_of(node: Any) -> set[str]:
        """The files whose text a node holds, or is made from."""
        out: set[str] = set()
        for n in ast.walk(node):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "read_vault" and n.args \
                    and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                path = n.args[0].value.strip().lstrip("/")
                if path in shapes:
                    out.add(path)
            elif (key := _state_read(n)) in by_key:
                out.add(by_key[key].path)
            elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                out |= text.get(n.id, set())
        return out

    assigned = [(t.id, n.value) for n in nodes if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None
                for target in (n.targets if isinstance(n, ast.Assign) else [n.target])
                for t in ast.walk(target) if isinstance(t, ast.Name)]
    assigned += [(n.target.id, n.value) for n in nodes if isinstance(n, ast.NamedExpr)]
    for _ in range(len(assigned) + 1):
        grew = False
        for name, value in assigned:
            got = text_of(value) - text.get(name, set())
            if got:
                text.setdefault(name, set()).update(got)
                grew = True
        if not grew:
            break

    lists: dict[str, set[str]] = {}

    def rows_of(node: Any) -> set[str]:
        """The files whose rows an expression yields, as `csv.DictReader` makes them."""
        if isinstance(node, ast.Call):
            fn = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if fn == "DictReader":
                if len(node.args) != 1 or any(kw.arg in _RENAMES and not (
                        kw.arg == "delimiter" and isinstance(kw.value, ast.Constant) and kw.value.value == ",")
                        for kw in node.keywords):
                    return set()
                return text_of(node.args[0])
            if fn in _KEEPS_ROWS and node.args:
                return rows_of(node.args[0])
            if fn == "filter" and len(node.args) == 2:
                return rows_of(node.args[1])
            return set()
        if isinstance(node, ast.Name):
            return lists.get(node.id, set())
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            return rows_of(node.value)
        if isinstance(node, (ast.ListComp, ast.GeneratorExp)) and len(node.generators) == 1:
            gen = node.generators[0]
            if isinstance(node.elt, ast.Name) and isinstance(gen.target, ast.Name) and node.elt.id == gen.target.id:
                return rows_of(gen.iter)
        return set()

    def fill(skip: set[str]) -> None:
        lists.clear()
        for _ in range(len(assigned) + 1):
            grew = False
            for name, value in assigned:
                got = set() if name in skip else rows_of(value) - lists.get(name, set())
                if got:
                    lists.setdefault(name, set()).update(got)
                    grew = True
            if not grew:
                break

    fill(set())
    # A list name also given anything but rows (another list, a list of new dicts) holds more than the file's rows.
    mixed = {name for name, value in assigned if not rows_of(value)}
    mixed |= {n.target.id for n in nodes if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name)}
    fill(mixed)

    rows: dict[str, set[str]] = {}
    row_targets: set[int] = set()
    for n in nodes:
        if not isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
            continue
        target, got = n.target, rows_of(n.iter)
        if not got and isinstance(n.iter, ast.Call) and getattr(n.iter.func, "id", "") == "enumerate" \
                and n.iter.args and isinstance(target, ast.Tuple) and len(target.elts) == 2:
            got, target = rows_of(n.iter.args[0]), target.elts[1]
        if got and isinstance(target, ast.Name):
            rows.setdefault(target.id, set()).update(got)
            row_targets.add(id(target))
    if not rows:
        return {}
    # A name bound to anything else too is not only a row; neither is one a function of the code's own is handed, or
    # one updated whole: what it holds is not the file's columns alone.
    other = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and id(n) not in row_targets}
    other |= {n.arg for n in nodes if isinstance(n, ast.arg)}
    other |= {n.name for n in nodes if isinstance(n, ast.ExceptHandler) and n.name}
    other |= {(a.asname or a.name).split(".")[0] for n in nodes if isinstance(n, (ast.Import, ast.ImportFrom))
              for a in n.names}
    own_functions = {n.name for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for n in nodes:
        if not isinstance(n, ast.Call):
            continue
        if isinstance(n.func, ast.Name) and n.func.id in own_functions:
            other |= {a.id for a in n.args if isinstance(a, ast.Name)}
        if isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and n.func.attr == "update":
            other.add(n.func.value.id)
    rows = {name: got for name, got in rows.items() if name not in other}
    own: dict[str, set[str]] = {}
    for n in nodes:
        if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id in rows \
                and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str) \
                and isinstance(n.ctx, (ast.Store, ast.Del)):
            own.setdefault(n.value.id, set()).add(n.slice.value)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "setdefault" \
                and isinstance(n.func.value, ast.Name) and n.func.value.id in rows and n.args \
                and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
            own.setdefault(n.func.value.id, set()).add(n.args[0].value)

    def bare(name: str) -> str:
        return " ".join(_bare(name).split()).lower()

    out: dict[str, list[str]] = {}
    for n in nodes:
        if not (isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Load) and isinstance(n.value, ast.Name)
                and n.value.id in rows and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str)):
            continue
        key = n.slice.value
        if key in own.get(n.value.id, set()):
            continue
        for path in sorted(rows[n.value.id]):
            if bare(key) not in {bare(c) for c in shapes[path].names} and key not in out.setdefault(path, []):
                out[path].append(key)
    return {p: k for p, k in out.items() if k}


# ── one way through ───────────────────────────────────────────────────────────────────────────────────────────────

@dataclass
class _Way:
    state: dict
    unknown: set[str]
    mcp: set[str]
    files: dict[str, str]
    visits: dict[str, int]
    #: The keys whose value a Transform made here: what only the practice knows the shape of.
    made: set[str] = field(default_factory=set)
    #: The Vault files the workspace has that this way has read, by path (F1878): what a row's keys are judged by.
    shapes: dict[str, _Shape] = field(default_factory=dict)
    #: The keys holding a Tool step's read of one of those files, to its path.
    sources: dict[str, str] = field(default_factory=dict)

    def fork(self) -> "_Way":
        return _Way(copy.deepcopy(self.state), set(self.unknown), set(self.mcp), dict(self.files), dict(self.visits),
                    set(self.made), dict(self.shapes), dict(self.sources))


@dataclass
class _Plan:
    """One workflow of the plan, as the engine holds it."""

    orch: Any
    by_id: dict[str, Any]
    readers: set[str] | None
    answers: dict[str, dict]
    vault_text: Callable[[str], Awaitable[str | None]]


class _Engine:
    """What the engine's pure executors read of their engine: the workflow, its steps by id, agents' names."""

    def __init__(self, orch: Any):
        self.orch = orch
        self.step_map = {s.id: s for s in orch.steps}
        self.agent_names: dict[str, str] = {}
        self.global_variables: dict[str, str] = {}


class _Stop(Exception):
    """A cap reached: the practice ends where it is."""


class _Run:
    def __init__(self, plans: list[_Plan], follow: bool = False, message_is_json: bool = False):
        self.plans = plans
        self.out = Practice()
        self.follow = follow
        self.message_is_json = message_is_json
        self._code_cache: dict[str, CodeRun | None] = {}
        self._real_cache: dict[str, _Shape | None] = {}

    async def _real(self, plan: _Plan, path: str) -> _Shape | None:
        """The workspace's own Vault file at `path` by its shape, read once a practice; None where it has none, or
        not one the practice reads for a shape (a CSV or JSON file)."""
        if path not in self._real_cache:
            text = await plan.vault_text(path)
            self._real_cache[path] = _shape_of(path, text) if isinstance(text, str) else None
        return self._real_cache[path]

    def _judged(self, plan: _Plan, step: Any) -> bool:
        return plan.readers is None or step.id in plan.readers

    def _find(self, plan: _Plan, step: Any, says: str, way: _Way, read: set[str]) -> None:
        if not self._judged(plan, step):
            return
        finding = Finding(step.id, step.name or step.id, says, mcp=bool(read & way.mcp))
        if finding not in self.out.findings:
            self.out.findings.append(finding)

    async def go(self, plan: _Plan, sid: str | None, way: _Way) -> None:
        """Run `way` from `sid` to its end, forking at each step with several ways on."""
        while sid and sid in plan.by_id:
            step = plan.by_id[sid]
            way.visits[sid] = way.visits.get(sid, 0) + 1
            if way.visits[sid] > MAX_VISITS:
                break
            ways = await self.step(plan, step, way)
            if ways is None:
                break
            if len(ways) > 1:
                for target, branch in ways[1:]:
                    self.out.paths += 1
                    if self.out.paths >= MAX_PATHS:
                        raise _Stop()
                    await self.go(plan, target, branch)
            sid, way = ways[0] if ways else (None, way)
        if self.follow:
            self.out.ended.append({"state": way.state, "unknown": set(way.unknown)})

    async def step(self, plan: _Plan, step: Any, way: _Way) -> list[tuple[str | None, _Way]] | None:
        """Run one step on `way`: the ways on, each with its own state; None where the way ends. Following one way
        (`follow`), a branch goes where its decision went, and an Evaluator takes its first route."""
        self.out.step_runs += 1
        if self.out.step_runs > MAX_STEP_RUNS:
            raise _Stop()
        kind = step.type
        if kind == "end":
            return None
        if kind == "if_else":
            await self._executor(step, way, plan)
            arms = [(step.if_true_step_id or step.next_step_id, way.fork()),
                    (step.if_false_step_id or step.next_step_id, way)]
            if self.follow:
                return [arms[0] if way.state.get(f"_if_decision_{step.id}") == "true" else arms[1]]
            return arms
        if kind == "switch":
            await self._executor(step, way, plan)
            if self.follow:
                matched = way.state.get(f"_switch_decision_{step.id}")
                case = (step.switch_cases or {}).get(matched) if matched is not None else None
                return [(case or step.switch_default_step_id or step.next_step_id, way)]
            targets = [*dict.fromkeys([*(step.switch_cases or {}).values(), step.switch_default_step_id])]
            targets = [t for t in targets if t] or [step.next_step_id]
            return [(t, way.fork() if i + 1 < len(targets) else way) for i, t in enumerate(targets)]
        if kind == "evaluator":
            routes = list((step.route_map or {}).items()) or [("", step.next_step_id)]
            if self.follow:
                routes = routes[:1]
            out = []
            for i, (label, target) in enumerate(routes):
                branch = way.fork() if i + 1 < len(routes) else way
                branch.state[f"_routing_decision_{step.id}"] = label
                if step.output_key:
                    branch.state[step.output_key] = label
                    branch.unknown.discard(step.output_key)
                out.append((target or step.next_step_id, branch))
            return out
        if kind == "loop":
            await self._loop(plan, step, way)
        elif kind == "parallel":
            from core.orchestration.state_reads import branch_chains

            raw = {s.id: s.model_dump() for s in plan.orch.steps}
            for chain in branch_chains(step.model_dump(), raw):
                for sid in chain:
                    if sid in plan.by_id:
                        await self.step(plan, plan.by_id[sid], way)
        else:
            await self.body_step(plan, step, way)
        return [(step.next_step_id, way)]

    async def body_step(self, plan: _Plan, step: Any, way: _Way) -> None:
        """A step that writes its answer and goes on: made up, run, or left unknown."""
        kind, key = step.type, step.output_key
        if kind in ("merge", "extract_json", "print"):
            await self._executor(step, way, plan)
            self._known_if_read_known(step, way)
            return
        if kind == "transform":
            await self._transform(plan, step, way)
            return
        if kind == "tool":
            await self._tool(plan, step, way)
            return
        if kind == "loop":
            await self._loop(plan, step, way)
            return
        if kind in ("llm", "agent", "human"):
            made = made_answer(step, plan.answers)
            self._write(plan, step, way, made.value, typed=True)
            if kind == "human":
                way.state["human_response"] = made.value
                way.unknown.discard("human_response")
            return
        if kind == "ingest":
            self._ingest(plan, step, way)
        if key:
            way.unknown.add(key)
            way.state.pop(key, None)

    # ── each kind ─────────────────────────────────────────────────────────────────────────────────────────────────

    async def _executor(self, step: Any, way: _Way, plan: _Plan) -> None:
        """One of the engine's own pure executors, on an in-memory run holding this way's state."""
        from core.models_orchestration import OrchestrationRun
        from core.orchestration.steps import STEP_EXECUTORS

        run = OrchestrationRun(run_id="practice", orchestration_id="practice", shared_state=way.state)
        try:
            async for _ in STEP_EXECUTORS[step.type].execute(step, run, _Engine(plan.orch)):
                pass
        except Exception as exc:  # noqa: BLE001 — a refused expression is the validator's to say, never the practice's
            _log.debug("practice: %s %s raised %s", step.type, step.id, exc)
        way.state = run.shared_state
        if step.type in ("if_else", "switch"):
            self._condition_reads(plan, step, way)

    def _condition_reads(self, plan: _Plan, step: Any, way: _Way) -> None:
        """A condition that reads a field a known, made-up value lacks: the documented default at run time, the wrong
        branch taken without a word. Only where the value is code's own: a declared one is the read check's (F1621)."""
        expr = step.if_condition if step.type == "if_else" else step.switch_expression
        for m in re.finditer(r"state\.([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)", expr or ""):
            root, *parts = m.group(1).split(".")
            if root not in way.made or root not in way.state:
                continue
            cur, trail = way.state[root], [root]
            for part in parts:
                if not isinstance(cur, dict):
                    break
                if part not in cur:
                    keys = ", ".join(f"`{k}`" for k in list(cur)[:8]) or "nothing"
                    self._find(plan, step, f"its condition reads `{'.'.join([*trail, part])}`, and on made-up answers "
                               f"`{'.'.join(trail)}`, which code makes, has {keys}: the run would take its default "
                               "way", way, {root})
                    break
                cur, trail = cur[part], [*trail, part]

    def _known_if_read_known(self, step: Any, way: _Way) -> None:
        """A step that combines what it reads (Merge, Extract JSON, Print) holds no value the practice knows when any
        of it is unknown: its key is unknown too, and holds nothing here."""
        reads = set(step.input_keys or [])
        if step.output_key and reads & way.unknown:
            way.unknown.add(step.output_key)
            way.state.pop(step.output_key, None)
            way.made.discard(step.output_key)

    def _write(self, plan: _Plan, step: Any, way: _Way, value: Any, *, typed: bool, mcp: bool = False) -> None:
        key = step.output_key
        if not key:
            return
        way.made.discard(key)
        way.sources.pop(key, None)
        if value is UNKNOWN:
            way.state.pop(key, None)
            way.unknown.add(key)
            way.mcp.discard(key)
            return
        before = dict(way.state)
        way.state[key] = value
        way.unknown.discard(key)
        (way.mcp.add if mcp else way.mcp.discard)(key)
        if typed:
            self._typed(plan, step, way, before)

    def _typed(self, plan: _Plan, step: Any, way: _Way, before: dict) -> None:
        """The written key given the type `state_schema` declares, as the engine gives it (`_type_written_state`)."""
        from types import SimpleNamespace

        from core.models_orchestration import OrchestrationRun
        from core.orchestration.engine import OrchestrationEngine

        run = OrchestrationRun(run_id="practice", orchestration_id="practice", shared_state=way.state)
        shim = SimpleNamespace(orch=plan.orch, _type_warning=OrchestrationEngine._type_warning)
        try:
            OrchestrationEngine._type_written_state(shim, run, step, before)
        except Exception as exc:  # noqa: BLE001 — typed as the engine types it, or left as written
            _log.debug("practice: typing %s raised %s", step.id, exc)
        way.state = run.shared_state

    async def _tool(self, plan: _Plan, step: Any, way: _Way) -> None:
        from core.orchestration.state_reads import tool_part
        from core.orchestration.vault_reads import READS as VAULT_READS, _path as vault_read_path
        from core.orchestration.steps import MissingStateRef, render_tool_arguments, tool_argument_refs

        args = step.tool_arguments
        roots = {ref.split(".")[0] for ref in tool_argument_refs(args)} if args else set()
        name = tool_part(step.forced_tool or "")
        rendered = None
        if args and not roots & way.unknown:
            try:
                rendered = render_tool_arguments(args, way.state)
            except MissingStateRef as exc:
                self._find(plan, step, f"its arguments read `{{{{{exc}}}}}`, which isn't there"
                           + _what_is_there(str(exc), way.state), way, roots)
        if name in ("vault_write", "vault_create") and isinstance(rendered, dict) and rendered.get("path"):
            content = rendered.get("content")
            way.files[str(rendered["path"]).lstrip("/")] = (content if isinstance(content, str)
                                                           else json.dumps(content))
        if name in VAULT_READS:
            # A Vault file the workspace has, read by its set path and not written earlier on this way (F1878): the
            # tool's answer as it gives it, `{"path", "content", "size"}`, the content the file's shape, rows made up.
            # Any other file (one this plan writes first, a path from the run's values, one not there, or plain text)
            # is practised as before.
            path = vault_read_path(step.model_dump())
            shape = await self._real(plan, path) if path and path not in way.files else None
            if shape is not None:
                way.shapes[path] = shape
                self._write(plan, step, way, json.dumps({"path": path, "content": shape.text,
                                                         "size": len(shape.text)}), typed=True)
                if step.output_key and step.output_key in way.state:
                    way.sources[step.output_key] = path
                return
        made = made_answer(step, plan.answers)
        self._write(plan, step, way, made.value, typed=True, mcp=made.mcp)

    async def _transform(self, plan: _Plan, step: Any, way: _Way) -> None:
        from core.execution.scripts import vault_paths_named

        code = step.transform_code or ""
        named = set(re.findall(r"[A-Za-z_]\w*", code))
        paths, unnamed = vault_paths_named(code)
        # The workspace's own Vault files this step reads (F1878), by `read_vault` or in a Tool step's read it names:
        # a column read they don't have is found in the code itself first, as made-up rows may never reach it.
        real = {p: shape for p in paths if p not in way.files and (shape := await self._real(plan, p)) is not None}
        read = {k: way.shapes[p] for k, p in way.sources.items() if k in named and p in way.shapes}
        way.shapes.update(real)
        guessed = _guessed_columns(code, real, read)
        ran = await self._ran(plan, step, way, code, named, paths, unnamed, real)
        if ran is not None:
            for shape, key in _missed(ran.missed, way.shapes):
                if key not in guessed.setdefault(shape.path, []):
                    guessed[shape.path].append(key)
            self._after(plan, step, way, ran, named, {k for keys in guessed.values() for k in keys})
        for path, keys in guessed.items():
            if path in way.shapes:
                self._find(plan, step, _guessed_said(way.shapes[path], keys), way, set())

    async def _ran(self, plan: _Plan, step: Any, way: _Way, code: str, named: set[str], paths: list[str],
                   unnamed: list[int], real: dict[str, _Shape]) -> CodeRun | None:
        """The step's code run once on this way's state, or None (its key then unknown) where it isn't run: a value
        it reads that the practice holds none for, a file it names that isn't there, no runner here."""
        if not code or named & way.unknown:
            self._write(plan, step, way, UNKNOWN, typed=False)
            return None
        files: dict[str, str] = {}
        for path in paths:
            text = way.files.get(path)
            if text is None and path in real:
                text = real[path].text
            if text is None:
                self._write(plan, step, way, UNKNOWN, typed=False)
                return None
            files[path] = text
        if unnamed:
            self._write(plan, step, way, UNKNOWN, typed=False)
            return None
        state = {k: v for k, v in way.state.items() if not k.startswith("_")}
        # Watched where a Vault file the workspace has is in the practice (F1878): a read of its rows that code
        # catches is said too.
        watch = bool(way.shapes)
        cache = hashlib.sha256(json.dumps([code, state, files, watch], sort_keys=True, default=str).encode()
                               ).hexdigest()
        if cache not in self._code_cache:
            if self.out.transforms >= MAX_TRANSFORMS:
                raise _Stop()
            self.out.transforms += 1
            seconds = min(int(step.timeout_seconds or TRANSFORM_SECONDS), TRANSFORM_SECONDS)
            try:
                self._code_cache[cache] = await _run_code(code, state, files, seconds, watch=watch)
            except _Off:
                self._code_cache[cache] = None
            except NotPractised as why:
                self._code_cache[cache] = None
                line = f"{step.name or step.id}: its code was not practised, as {why}"
                if self._judged(plan, step) and line not in self.out.not_run:
                    self.out.not_run.append(line)
        ran = self._code_cache[cache]
        if ran is None:
            self._write(plan, step, way, UNKNOWN, typed=False)
        return ran

    def _after(self, plan: _Plan, step: Any, way: _Way, ran: CodeRun, named: set[str], guessed: set[str]) -> None:
        """What the step's code gave, written; what it stopped on, found. A stop on a column the file doesn't have is
        said once, with the file's columns (`guessed`, F1878)."""
        if ran.error is not None:
            raised, _, said = ran.error.partition("\n")
            if _SHAPE_ERRORS.search(raised):
                key = _key_error(raised)
                if key is not None and any(s.maps for s in way.shapes.values()):
                    # A file keyed by its own values has its keys made up here (F1878): a key code names in it is
                    # missing only from the made-up one.
                    _log.debug("practice: %s read a key of a file keyed by its values", step.id)
                elif key not in guessed:
                    self._find(plan, step, f"its code stopped on made-up answers: {said or raised}", way,
                               named & set(way.state))
            elif _JSON_ERROR.search(raised) and named & _MESSAGE_KEYS and not self.message_is_json:
                # A run starts with its message in words (F1867): parsing it as JSON is a guess at its shape, not a
                # value, unless the person said it is JSON. Refund review's first step did, and its first run stopped.
                self._find(plan, step, MESSAGE_NOT_JSON, way, named & _MESSAGE_KEYS)
            else:
                _log.debug("practice: %s failed on a value, not a read: %s", step.id, raised)
            self._write(plan, step, way, UNKNOWN, typed=False)
            return
        self._write(plan, step, way, ran.result, typed=True)
        if step.output_key and step.output_key in way.state:
            way.made.add(step.output_key)

    async def _loop(self, plan: _Plan, step: Any, way: _Way) -> None:
        from core.orchestration.steps import _not_a_list, _route_expr, loop_record, promote_loop_results

        body = [plan.by_id[b] for b in step.loop_step_ids or [] if b in plan.by_id]
        source = (step.loop_over or "").strip()
        roots = set(re.findall(r"state\.([A-Za-z_]\w*)", source)) or set(re.findall(r"[A-Za-z_]\w*", source))
        if not source or roots & way.unknown:
            for s in [*body, step]:
                if s.output_key:
                    way.unknown.add(s.output_key)
                    way.state.pop(s.output_key, None)
            return
        try:
            items, err = _route_expr(step.loop_over, way.state, "The Loop's list (loop_over)")
        except Exception:  # noqa: BLE001 — a refused expression is the validator's to say
            return
        if err or items is None:
            items = []
        if not isinstance(items, (list, tuple)):
            self._find(plan, step, _not_a_list(step, items).replace(" so it has nothing to go through and nothing "
                                                                     "after it ran", " on made-up answers"),
                       way, roots)
            items = []
        for index, item in enumerate(list(items)[: step.loop_max_iterations or 2][:2]):
            way.state[step.loop_item_key or "loop_item"] = item
            way.state[step.loop_index_key or "loop_index"] = index
            for sub in body:
                await self.step(plan, sub, way)
                if sub.output_key and sub.output_key in way.state and sub.output_key not in way.unknown:
                    loop_record(way.state, sub.output_key, index + 1, sub.name)
        promote_loop_results(way.state, body, step.output_key)

    def _ingest(self, plan: _Plan, step: Any, way: _Way) -> None:
        from core.knowledge import workflow_steps as W

        config = getattr(step, "ingest", None)
        if config is None:
            return
        key = W.state_key(config)
        if key in way.unknown:
            return
        try:
            W.records_for(config, way.state.get(key, W._MISSING), step_name=step.name)
        except W.StepFailed as exc:
            self._find(plan, step, f"on made-up answers, {exc}", way, {key})
        except Exception as exc:  # noqa: BLE001 — a shape this reads oddly is the run's to say
            _log.debug("practice: ingest %s raised %s", step.id, exc)


def _what_is_there(path: str, state: dict) -> str:
    """What the value one step short of `path` has: its keys, at most eight."""
    parts = path.removeprefix("state.").split(".")
    cur: Any = state
    for part in parts[:-1]:
        if isinstance(cur, str):
            try:
                cur = json.loads(cur)
            except ValueError:
                return ""
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return ""
    if isinstance(cur, str):
        try:
            cur = json.loads(cur)
        except ValueError:
            return ""
    if isinstance(cur, dict) and cur:
        keys = list(cur)[:8]
        return f": `{'.'.join(parts[:-1])}` has {', '.join(f'`{k}`' for k in keys)}"
    return ""


# ── the plan ──────────────────────────────────────────────────────────────────────────────────────────────────────

def made_up_inputs(orch: Any) -> dict[str, Any]:
    """The run's input made up: its message, and each described `state_schema` key no step writes (the inputs a run
    is given, as an MCP client is asked for them), a value of its type."""
    from core.orchestration.state_reads import writable

    state: dict[str, Any] = {"user_input": "example request", "user_query": "example request"}
    written = writable([s.model_dump() for s in orch.steps])
    for key, entry in (orch.state_schema or {}).items():
        entry = entry if isinstance(entry, dict) else {}
        if key.startswith("_") or key in written:
            if "default" in entry and not key.startswith("_"):
                state.setdefault(key, entry["default"])
            continue
        kind = str(entry.get("type") or "").lower()
        state[key] = {"int": 3, "integer": 3, "float": 3.0, "number": 3, "bool": True, "boolean": True,
                      "list": [], "array": [], "dict": {}, "object": {}}.get(kind, f"example {key}")
        if entry.get("default") is not None:
            state[key] = entry["default"]
    return state


async def practise(docs: list[dict], *, answers: dict[str, dict], readers: set[str] | None = None,
                   vault_text: Callable[[str], Awaitable[str | None]] | None = None,
                   follow: bool = False, message_is_json: bool = False) -> Practice:
    """Run each workflow document once on made-up answers (`docs`: the plan as it compiles, the outer one first).
    `answers`: what each tool here declares it answers (`step_answers.tool_answers`). `readers`: the steps the plan
    writes, the only ones a finding names (None: all). `follow`: one way only, as a run goes, each way's last state
    kept (a test's, holding the practice to the engine). Never raises: a practice that breaks says nothing."""
    from core.models_orchestration import Orchestration

    async def none(path: str) -> str | None:
        return None

    plans: list[_Plan] = []
    for doc in docs:
        try:
            orch = Orchestration.model_validate(doc)
        except Exception as exc:  # noqa: BLE001 — a document the engine can't read is the validator's to say
            _log.debug("practice: workflow not read: %s", exc)
            continue
        plans.append(_Plan(orch, {s.id: s for s in orch.steps}, readers, answers, vault_text or none))
    run = _Run(plans, follow=follow, message_is_json=message_is_json)
    for plan in plans:
        entry = plan.orch.entry_step_id or (plan.orch.steps[0].id if plan.orch.steps else None)
        way = _Way(made_up_inputs(plan.orch), set(), set(), {}, {})
        try:
            run.out.paths += 1
            await run.go(plan, entry, way)
        except _Stop:
            _log.info("practice: stopped at its caps (%s paths, %s step runs, %s transforms)", run.out.paths,
                      run.out.step_runs, run.out.transforms)
            break
        except Exception as exc:  # noqa: BLE001 — the practice never stops a plan from being shown
            _log.warning("practice: %s", exc, exc_info=True)
    return run.out
