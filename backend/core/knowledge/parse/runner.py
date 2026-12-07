"""Running a parser in its own process, with a timeout and a memory cap.

A PDF, an Office file or an email is untrusted input to a parser written in C
or in Python: a malformed file can loop, or expand until the machine swaps.
So every format except a small text file parses in a fresh subprocess
(`child.py`), one per document, and so does every page a crawl fetches
(`read_page`, F1801):

* **Timeout** (`limits.parse_timeout_s`): the child is killed.
* **Memory** (`limits.parse_memory_mb`): its resident set, children included
  (LibreOffice), is polled with psutil and the tree is killed past the cap.
  Not `RLIMIT_AS`, which breaks torch's address-space reservations and does
  not exist on Windows.
* **A cut is never silent.** A killed or crashed child that had saved a
  checkpoint gives what it read — `partial`, with `truncated_pages` and the
  cause as warnings. With nothing saved it is `failed` with the cause.
* **Its environment is an allowlist.** The worker's database URL, Redis URL,
  provider keys and cloud credentials never reach the process that opens an
  untrusted file.

The child's directory lives until the caller is done with it: OCR reads the
rendered pages from it (`ChildOutcome.page_png`), so a 2,000-page scan is
never held in memory at once.

**A long parse can be followed** (PG1): a paged reader's count, which the child
writes to `progress.json`, is read about every second and handed to the
document's progress tracker — in memory only, so the polling that enforces the
limits is never held up by a write.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from core.knowledge.parse import UnsupportedFormat, limits
from core.knowledge.parse.limits import ParseRefused, ParserFailed
from core.knowledge.parsed import ParsedDocument, ParseWarning
from core.process_env import WINDOWS_START

if TYPE_CHECKING:  # pragma: no cover
    from core.knowledge.fetch import PageLinks
    from core.knowledge.parse.html import HtmlExtract

POLL_S = 0.2
#: How often the child's page count is read.
PROGRESS_POLL_S = 1.0
BACKEND_ROOT = Path(__file__).resolve().parents[3]
#: What starts the parsing process; its directory is the last argument.
CHILD = [sys.executable, "-m", "core.knowledge.parse.child"]

#: Environment variables the parsing process keeps; everything else is dropped.
ENV_ALLOW = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TEMP", "TMP",
    # Docling's models, offline; thread counts.
    "DOCLING_ARTIFACTS_PATH", "HF_HOME", "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "OMP_NUM_THREADS",
    "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "TORCH_NUM_THREADS",
    "SYNAPSE_SOFFICE", "PYTHONIOENCODING", "PYTHONUTF8",
}) | WINDOWS_START  # Windows needs these to start a process at all (core.process_env, F1533).
ENV_ALLOW_PREFIXES = ("LC_", "SYNAPSE_KNOWLEDGE_")


def child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in ENV_ALLOW or k.startswith(ENV_ALLOW_PREFIXES)}
    env["PYTHONPATH"] = str(BACKEND_ROOT)
    return env


@dataclass
class ChildOutcome:
    parsed: ParsedDocument
    workdir: Path
    peak_rss_mb: float = 0.0
    duration_ms: int = 0
    cut: str | None = None  # parser_timeout | parser_memory | parser_crashed when `parsed` is what was saved
    rendered: list[int] = field(default_factory=list)

    def page_png(self, page: int) -> bytes:
        return (self.workdir / "pages" / f"{page}.png").read_bytes()


@asynccontextmanager
async def run_parse(data: bytes, job: dict, *, timeout_s: float, memory_mb: int,
                    command: list[str] | None = None) -> AsyncIterator[ChildOutcome]:
    """Parse `data` in a subprocess. `job` is `child.py`'s `job.json`; `command` replaces `CHILD` (tests run a
    misbehaving child through it).

    Yields the outcome while its directory exists. Raises `UnsupportedFormat`,
    a `ParseRefused` the reader raised, or `ParserFailed` (timeout, memory, a
    crash) when nothing was read.
    """
    async with _job_dir(data, job) as workdir:
        yield await _run(workdir, timeout_s=timeout_s, memory_mb=memory_mb, command=command or CHILD)


async def read_page(body: bytes, *, content_type: str | None, url: str,
                    header_robots: str | None) -> tuple[PageLinks, HtmlExtract]:
    """A crawled page's links and content (`page.read`), read in a subprocess. Raises `ParserFailed` (timeout, memory,
    a crash): a page is read whole or not at all."""
    timeout_s, memory_mb = limits.page_timeout_s(), limits.parse_memory_mb()
    job = {"page": {"content_type": content_type, "url": url, "header_robots": header_robots}}
    async with _job_dir(body, job) as workdir:
        ended = await _child(workdir, timeout_s=timeout_s, memory_mb=memory_mb, command=CHILD)
        answer = workdir / "page.json"
        if ended.killed is None and answer.exists():
            from core.knowledge.parse import page

            return page.load(answer.read_text("utf-8"))
        cause = ended.killed or "parser_crashed"
        raise ParserFailed(_cause_message(cause, timeout_s=timeout_s, memory_mb=memory_mb, workdir=workdir,
                                          returncode=ended.returncode), reason=cause)


@asynccontextmanager
async def _job_dir(data: bytes, job: dict) -> AsyncIterator[Path]:
    """The child's directory, with its input and its job; gone when the caller is done."""
    workdir = Path(tempfile.mkdtemp(prefix="synapse_parse_"))
    try:
        (workdir / "input.bin").write_bytes(data)
        (workdir / "job.json").write_text(json.dumps(job), "utf-8")
        yield workdir
    finally:
        await asyncio.to_thread(shutil.rmtree, workdir, True)


@dataclass
class _Ended:
    """How the child ended: `killed` is the limit it passed, if it was stopped for one."""

    killed: str | None
    returncode: int | None
    peak_mb: float
    duration_ms: int


async def _child(workdir: Path, *, timeout_s: float, memory_mb: int, command: list[str]) -> _Ended:
    """Start the child on `workdir` and wait for it, killing it past either limit."""
    import psutil

    clock = time.monotonic()
    with open(workdir / "stderr.txt", "wb") as stderr:
        proc = await asyncio.create_subprocess_exec(
            *command, str(workdir),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=stderr,
            env=child_env(), cwd=str(BACKEND_ROOT))
    try:
        ps = psutil.Process(proc.pid)
    except psutil.Error:
        ps = None
    peak, killed = 0, None
    pages = _PagesRead(workdir)
    try:
        while True:
            try:
                await asyncio.wait_for(proc.wait(), timeout=POLL_S)
                break
            except asyncio.TimeoutError:
                pass
            pages.tell()
            rss = _tree_rss(ps)
            peak = max(peak, rss)
            if rss > memory_mb * 1024 * 1024:
                killed = "parser_memory"
            elif time.monotonic() - clock > timeout_s:
                killed = "parser_timeout"
            if killed:
                await _kill_tree(proc, ps)
                break
    except BaseException:
        await _kill_tree(proc, ps)  # cancelled from outside: never leave a parser running
        raise
    return _Ended(killed=killed, returncode=proc.returncode, peak_mb=round(peak / 2**20, 1),
                  duration_ms=int((time.monotonic() - clock) * 1000))


async def _run(workdir: Path, *, timeout_s: float, memory_mb: int, command: list[str]) -> ChildOutcome:
    ended = await _child(workdir, timeout_s=timeout_s, memory_mb=memory_mb, command=command)
    killed, peak_mb, duration_ms = ended.killed, ended.peak_mb, ended.duration_ms

    error = workdir / "error.json"
    if killed is None and error.exists():
        answer = json.loads(error.read_text("utf-8"))
        if answer["kind"] == "unsupported":
            raise UnsupportedFormat(answer["message"])
        refused = ParseRefused(answer["message"], reason=answer["reason"])
        refused.status = answer["status"]
        raise refused
    result = workdir / "result.json"
    if killed is None and result.exists():
        parsed = ParsedDocument.model_validate_json(result.read_text("utf-8"))
        return ChildOutcome(parsed=parsed, workdir=workdir, peak_rss_mb=peak_mb, duration_ms=duration_ms,
                            rendered=_rendered(workdir))

    cause = killed or "parser_crashed"
    message = _cause_message(cause, timeout_s=timeout_s, memory_mb=memory_mb, workdir=workdir,
                             returncode=ended.returncode)
    partial = workdir / "partial.json"
    if partial.exists():
        parsed = ParsedDocument.model_validate_json(partial.read_text("utf-8"))
        parsed = parsed.model_copy(update={"warnings": [*parsed.warnings, ParseWarning(code=cause, message=message)]})
        return ChildOutcome(parsed=parsed, workdir=workdir, peak_rss_mb=peak_mb, duration_ms=duration_ms,
                            cut=cause, rendered=_rendered(workdir))
    raise ParserFailed(message, reason=cause)


class _PagesRead:
    """The child's page count, read at most every `PROGRESS_POLL_S` and told to the work's progress tracker."""

    def __init__(self, workdir: Path):
        from core.knowledge import progress

        self._file = workdir / "progress.json"
        self._tracker = progress.current()
        self._at = 0.0
        self._told: tuple[int, int] | None = None

    def tell(self) -> None:
        if self._tracker is None or time.monotonic() - self._at < PROGRESS_POLL_S:
            return
        self._at = time.monotonic()
        counted = read_pages(self._file)
        if counted is None or counted == self._told:
            return
        done, total = counted
        if self._told is None or self._tracker.stage_name != "parse":
            self._tracker.stage("parse", total=total, unit="pages", done=done)  # the pace counts from the first
        else:
            self._tracker.advance(done=done)
        self._told = counted


def read_pages(file: Path) -> tuple[int, int] | None:
    """(pages read, pages there are) from the child's `progress.json`, or None: absent, being replaced, torn,
    or not a count."""
    try:
        data = json.loads(file.read_text("utf-8"))
        done, total = int(data["done"]), int(data["total"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if total <= 0 or not 0 <= done <= total:
        return None
    return done, total


def _rendered(workdir: Path) -> list[int]:
    pages = workdir / "pages"
    if not pages.is_dir():
        return []
    return sorted(int(p.stem) for p in pages.glob("*.png") if p.stem.isdigit())


def _cause_message(cause: str, *, timeout_s: float, memory_mb: int, workdir: Path, returncode: int | None) -> str:
    if cause == "parser_timeout":
        return f"Parsing took longer than {int(timeout_s)} s and was stopped."
    if cause == "parser_memory":
        return f"Parsing needed more than {memory_mb} MB of memory and was stopped."
    try:
        tail = (workdir / "stderr.txt").read_text("utf-8", errors="replace").strip()[-600:]
    except OSError:
        tail = ""
    lines = [line for line in tail.splitlines() if line.strip()]
    return f"The parser stopped unexpectedly (exit {returncode})" + (f": {lines[-1][:300]}" if lines else ".")


def _tree_rss(ps) -> int:
    if ps is None:
        return 0
    import psutil

    total = 0
    try:
        procs = [ps, *ps.children(recursive=True)]
    except psutil.Error:
        return 0
    for p in procs:
        try:
            total += p.memory_info().rss
        except psutil.Error:
            pass
    return total


async def _kill_tree(proc: asyncio.subprocess.Process, ps) -> None:
    """SIGKILL the child and whatever it started (LibreOffice), then reap it."""
    if proc.returncode is not None:
        return
    import psutil

    children = []
    if ps is not None:
        try:
            children = ps.children(recursive=True)
        except psutil.Error:
            children = []
    for p in children:
        try:
            p.kill()
        except psutil.Error:
            pass
    try:
        proc.kill()
    except ProcessLookupError:
        return
    try:
        await asyncio.shield(proc.wait())
    except Exception:  # noqa: BLE001 — it is dead; reaping is best-effort
        pass
