"""What every door that saves a Python custom tool checks (F1198, BLD1; CAP3's F-a).

The tool editor's save (`POST /api/tools/custom`, and `/bulk`) and the builder's `create_python_tool` ask the same
questions here, so a model can't save what a person couldn't. The editor's save took any document: a tool with no
code, or code that does not parse, was saved and failed every call ("Python tool has no code defined.", a traceback).

Checked on save only. A tool saved before keeps loading and running as it always did.

The host may add its own rule (`set_check`): cloud's plan gate for custom Python tools (`code_execution`), in its
route's words, for the doors that do not pass through that route.
"""
from __future__ import annotations

import ast
import builtins
from functools import lru_cache
from typing import Any

#: The host's rule: async `check(tool) -> reason | None`. None: OSS, none.
_check: Any = None


def set_check(check: Any) -> None:
    """Install the host's rule for saving a Python tool. ``None`` removes it."""
    global _check
    _check = check


def problems(tool: dict) -> list[str]:
    """What is wrong with `tool` as a Python tool, in the editor's words; empty when nothing is."""
    code = tool.get("code")
    if not isinstance(code, str) or not code.strip():
        return ["Python code cannot be empty."]
    out = []
    try:
        ast.parse(code)
    except SyntaxError as err:
        out.append(f"Its code does not parse: line {err.lineno}: {err.msg}.")
    schema = tool.get("inputSchema")
    if schema is not None and not isinstance(schema, dict):
        out.append("Its input schema must be a JSON Schema object.")
    names = tool.get("globals")
    if names is not None and not (isinstance(names, list) and all(isinstance(n, str) for n in names)):
        out.append("The variables it reads are a list of variable names.")
    return out


async def refusal(tool: dict) -> str | None:
    """Why `tool` may not be saved, or None: its problems, then the host's rule."""
    if found := problems(tool):
        return " ".join(found)
    return await _check(tool) if _check is not None else None


# ── A tool that only calculates (F1892) ─────────────────────────────────────────────────────────────────────────────
#
# A Python tool may do anything its code does, so it is declared as reaching outside, and the plan check asked for a
# person before a tool that adds up prices. A builder told so put an approval step in front of a sum. What a tool does
# is in its code, so code says it: a tool whose every part is on the short lists below works on its inputs and prints
# an answer, and has no way to a file, the network, another program or the names Python keeps for itself.
#
# It removes an approval, so it fails closed. The lists say what is known to be safe, never what is known to be
# dangerous: a part, a name, a module or a module's name that is not listed (a class, `open`, `requests`, a new
# Python's new syntax) is not a calculation. It is read from the code each time and never saved, so a changed tool is
# judged by its new code, and no tag or name a model writes can claim it.

#: What a listed module may be asked for. Never a whole module: most hold others they import (`json.codecs.open`), and
#: some a way round this check (`operator.attrgetter`, `string.Formatter`) or to a program (`uuid.getnode`).
_MODULES: dict[str, frozenset[str]] = {name: frozenset(allowed.split()) for name, allowed in {
    "base64": "b64encode b64decode urlsafe_b64encode urlsafe_b64decode",
    "bisect": "bisect bisect_left bisect_right insort insort_left insort_right",
    "calendar": "monthrange isleap leapdays weekday timegm month_name month_abbr day_name day_abbr",
    "collections": "Counter OrderedDict defaultdict deque namedtuple ChainMap",
    "copy": "copy deepcopy",
    "csv": "reader writer DictReader DictWriter QUOTE_ALL QUOTE_MINIMAL QUOTE_NONE QUOTE_NONNUMERIC Error",
    "datetime": "date datetime time timedelta timezone UTC MINYEAR MAXYEAR",
    "decimal": "Decimal getcontext localcontext InvalidOperation DivisionByZero ROUND_CEILING ROUND_DOWN ROUND_FLOOR "
               "ROUND_HALF_DOWN ROUND_HALF_EVEN ROUND_HALF_UP ROUND_UP ROUND_05UP",
    "difflib": "SequenceMatcher get_close_matches unified_diff ndiff",
    "fractions": "Fraction",
    "functools": "partial reduce lru_cache cache cmp_to_key",
    "hashlib": "md5 sha1 sha224 sha256 sha384 sha512",
    "heapq": "heapify heappop heappush heappushpop heapreplace merge nlargest nsmallest",
    "html": "escape unescape",
    "io": "StringIO BytesIO",
    "itertools": "accumulate batched chain combinations combinations_with_replacement compress count cycle dropwhile "
                 "filterfalse groupby islice pairwise permutations product repeat starmap takewhile tee zip_longest",
    "json": "loads dumps JSONDecodeError",
    "math": "acos asin atan atan2 cbrt ceil comb copysign cos degrees dist e exp exp2 expm1 fabs factorial floor fmod "
            "fsum gcd hypot inf isclose isfinite isinf isnan isqrt lcm log log10 log1p log2 modf nan perm pi pow prod "
            "radians remainder sin sqrt sumprod tan tau trunc",
    "operator": "itemgetter add sub mul truediv floordiv mod neg eq ne lt le gt ge and_ or_ not_",
    "random": "choice choices gauss randint random randrange sample seed shuffle uniform",
    "re": "compile escape findall finditer fullmatch match search split sub subn error A ASCII I IGNORECASE M "
          "MULTILINE S DOTALL U UNICODE X VERBOSE",
    "statistics": "fmean geometric_mean harmonic_mean mean median median_high median_low mode multimode pstdev "
                  "pvariance quantiles stdev variance StatisticsError",
    "string": "ascii_letters ascii_lowercase ascii_uppercase digits hexdigits punctuation whitespace capwords",
    "sys": "exit",
    "textwrap": "dedent fill indent shorten wrap",
    "time": "gmtime localtime mktime monotonic perf_counter strftime strptime time",
    "typing": "Any Callable Dict Iterable List Literal Mapping Optional Sequence Set Tuple Union",
    "unicodedata": "category combining name normalize",
    "urllib.parse": "parse_qs parse_qsl quote quote_plus unquote unquote_plus urlencode urljoin urlparse urlsplit",
    "uuid": "UUID uuid3 uuid4 uuid5 NAMESPACE_DNS NAMESPACE_URL",
    "zoneinfo": "ZoneInfo ZoneInfoNotFoundError",
}.items()}

#: Python's own names a calculation uses, with every exception it may raise or catch. `id`, `type`, `dir` and `input`
#: reach nothing outside, and are what a tool often calls its own inputs.
_BUILTINS = frozenset((
    "abs all any ascii bin bool bytearray bytes callable chr complex dict dir divmod enumerate filter float format "
    "frozenset hash hex id input int isinstance issubclass iter len list map max min next oct ord pow print range repr "
    "reversed round set slice sorted str sum tuple type zip NotImplemented Ellipsis").split()) | frozenset(
        name for name, value in vars(builtins).items() if isinstance(value, type) and issubclass(value, BaseException))

#: The parts of code a calculation is written in. No class (its methods are called by names Python keeps), no `match`
#: (a pattern reads any attribute by name), no `async`, and nothing a later Python adds until it is read and listed.
_PARTS = tuple(getattr(ast, name) for name in (
    "Module Expr Assign AugAssign AnnAssign NamedExpr Delete Pass Assert Raise Return Yield YieldFrom Global Nonlocal "
    "If For While Break Continue With withitem Try TryStar ExceptHandler FunctionDef Lambda arguments arg Import "
    "ImportFrom alias Call keyword Starred Name Attribute Subscript Slice Constant JoinedStr FormattedValue List Tuple "
    "Set Dict ListComp SetComp DictComp GeneratorExp comprehension IfExp BoolOp BinOp UnaryOp Compare "
    "expr_context boolop operator unaryop cmpop").split())

#: The starts of the names Python keeps on a value: its own (`__class__`), and a frame's, a generator's, a coroutine's,
#: a traceback's and a code object's, which lead back to every name a program has.
_KEPT = ("_", "f_", "gi_", "cr_", "ag_", "tb_", "co_")


def only_calculates(tool: dict) -> bool:
    """Whether `tool` is a Python tool whose code can only work on its inputs and print an answer (F1892).

    Never one that takes workspace variables (`globals`): a key is taken to be used somewhere."""
    code = tool.get("code")
    return (tool.get("tool_type") == "python" and not tool.get("globals") and isinstance(code, str)
            and bool(code.strip()) and _calculates(code))


@lru_cache(maxsize=256)
def _calculates(code: str) -> bool:
    try:
        nodes = list(ast.walk(ast.parse(code)))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    if not all(isinstance(node, _PARTS) for node in nodes):
        return False

    # What each name stands for. The wrapper the tool runs in imports `json` and sets `_args`
    # (`execution.scripts.wrap_args`). One name for two modules is not followed through scopes: it is refused.
    modules, bound = {"json": "json"}, {"_args"}
    for node in nodes:
        if isinstance(node, ast.Import):
            for a in node.names:
                name = a.asname or a.name
                if a.name not in _MODULES or "." in name or modules.setdefault(name, a.name) != a.name:
                    return False
        elif isinstance(node, ast.ImportFrom):
            allowed = _MODULES.get(node.module or "") if not node.level else None
            if allowed is None or any(a.name not in allowed for a in node.names):
                return False
            bound.update(a.asname or a.name for a in node.names)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bound.add(node.id)
        elif isinstance(node, ast.FunctionDef):
            bound.add(node.name)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
    # A name Python keeps for itself, or one of its own not listed (`open`, `eval`), stays what it is for this check
    # even where the code also sets it: which of the two a line means depends on where it runs.
    if any(name.startswith("__") or (hasattr(builtins, name) and name not in _BUILTINS) or name == "_globals"
           for name in {*bound, *modules}):
        return False

    asked = {id(node.value) for node in nodes if isinstance(node, ast.Attribute)}
    for node in nodes:
        if isinstance(node, ast.Attribute):
            if node.attr.startswith(_KEPT):
                return False
            if isinstance(node.value, ast.Name) and node.value.id in modules and not (
                    isinstance(node.ctx, ast.Load) and node.attr in _MODULES[modules[node.value.id]]):
                return False
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id != "__name__":
            if node.id in modules:
                if id(node) not in asked:
                    return False  # a module handed on whole could be asked for anything under another name
            elif node.id not in bound and node.id not in _BUILTINS:
                return False
    return True
