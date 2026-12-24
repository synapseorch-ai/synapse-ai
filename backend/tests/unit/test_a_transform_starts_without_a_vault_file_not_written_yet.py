"""A Transform's `read_vault` of a file the Vault doesn't have yet reaches its code as missing (F1879).

The engine reads each path a Transform's code names with `read_vault` before the code runs (F1227). A file that is
not there yet, as a log a later step writes is on a workflow's first run, used to fail the step before the code ran,
so the code's own `try/except` never saw it and the first run always failed. Now such a path reaches the code as
missing: `read_vault(path)` raises FileNotFoundError when the code calls it. Code that catches it starts without the
file; code that doesn't fails on its own line, naming the path.

Every other error still fails the step before the code runs, named, whatever the code catches: the Vault's path rule,
the size limit, a read that breaks. A file that is there reads as before.
"""
from __future__ import annotations

import subprocess
import sys

import pytest

from _fakes import seed as S

from core.execution.scripts import wrap_transform

from tests.unit.test_orchestration_stepcov import _run

LOG = "logs/quotes.csv"

#: A Transform that keeps a log in the Vault: it reads what earlier runs wrote, and starts empty on the first run.
KEEPS_A_LOG = (
    "try:\n"
    f"    log = read_vault('{LOG}')\n"
    "except FileNotFoundError:\n"
    "    log = 'date,quote\\n'\n"
    "result = len(log.splitlines())\n"
)


# ── the script: a path named but not in the Vault raises FileNotFoundError when the code reads it ───────────────────
def _python(code: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=30)


class TestTheScript:
    def test_code_that_catches_it_starts_without_the_file(self):
        out = _python(wrap_transform(KEEPS_A_LOG, {}, {LOG: None}))
        assert out.returncode == 0, out.stderr
        assert '"result": 1' in out.stdout

    def test_code_that_does_not_catch_it_raises_file_not_found_naming_the_path(self):
        out = _python(wrap_transform(f"result = read_vault('{LOG}')", {}, {LOG: None}))
        assert out.returncode != 0
        last = out.stderr.strip().splitlines()[-1]
        assert last.startswith("FileNotFoundError: ") and f"read_vault('{LOG}')" in last and "Not found" in last

    def test_only_the_missing_file_is_missing(self):
        code = ("try:\n    read_vault('a/missing.md')\n    gone = False\nexcept FileNotFoundError:\n    gone = True\n"
                "result = [gone, read_vault('a/there.md')]")
        out = _python(wrap_transform(code, {}, {"a/missing.md": None, "a/there.md": "hello"}))
        assert out.returncode == 0, out.stderr
        assert '"result": [true, "hello"]' in out.stdout


# ── the engine: a Transform step whose file is not there yet ────────────────────────────────────────────────────
@pytest.fixture
def host_runtime(monkeypatch):
    import core.config as config

    monkeypatch.setattr(config, "load_settings", lambda: {"model": "mistral"})
    monkeypatch.setenv("SYNAPSE_TRANSFORM_RUNTIME", "host")


def _step(code: str) -> dict:
    return S.make_orchestration(entry_step_id="t", steps=[
        {"id": "t", "name": "Keep the log", "type": "transform", "transform_code": code, "output_key": "lines",
         "timeout_seconds": 60, "next_step_id": None}])


def _result(events: list[dict]):
    done = [e for e in events if e.get("type") == "transform_result"]
    return done[0]["result"] if done else None


def _said(events: list[dict]) -> str:
    return " ".join(str(e.get("response") or e.get("error") or "") for e in events)


def _status(events: list[dict]) -> str | None:
    done = [e for e in events if e.get("type") == "orchestration_complete"]
    return done[0].get("status") if done else None


class TestTheEngine:
    async def test_the_first_run_starts_without_the_file(self, host_runtime):
        events = await _run(_step(KEEPS_A_LOG))
        assert _status(events) == "completed", _said(events)
        assert _result(events) == "1"

    async def test_a_file_written_since_is_read_on_the_next_run(self, host_runtime):
        from core.storage import get_blob_store

        assert _result(await _run(_step(KEEPS_A_LOG))) == "1"
        get_blob_store().put(f"vault/{LOG}", "date,quote\n2026-01-05,Harbor & Pine\n2026-01-06,Harbor & Pine\n")
        events = await _run(_step(KEEPS_A_LOG))
        assert _status(events) == "completed", _said(events)
        assert _result(events) == "3"

    async def test_code_that_does_not_catch_it_fails_on_its_own_line(self, host_runtime):
        events = await _run(_step("x = 1\nresult = read_vault('cap3/nowhere.csv')"))
        said = _said(events)
        assert _status(events) == "failed"
        assert "on line 2" in said and "FileNotFoundError" in said
        assert "read_vault('cap3/nowhere.csv')" in said and "Not found" in said

    # Near-miss negatives: every other error still fails the step before its code runs, named, whatever it catches.
    @staticmethod
    def _catching(path: str) -> str:
        return f"try:\n    text = read_vault('{path}')\nexcept Exception:\n    text = 'caught'\nresult = text"

    async def test_a_path_out_of_the_vault_still_fails_before_the_code_runs(self, host_runtime):
        events = await _run(_step(self._catching("../../etc/passwd")))
        assert _result(events) is None and _status(events) == "failed"
        assert "read_vault('../../etc/passwd')" in _said(events) and "Not a vault path" in _said(events)

    async def test_a_file_over_the_size_limit_still_fails_before_the_code_runs(self, host_runtime, monkeypatch):
        from core import vault_tools
        from core.storage import get_blob_store

        monkeypatch.setattr(vault_tools, "_MAX_BYTES", 10)
        get_blob_store().put("vault/big/notes.md", "x" * 50)
        events = await _run(_step(self._catching("big/notes.md")))
        assert _result(events) is None and _status(events) == "failed"
        assert "read_vault('big/notes.md')" in _said(events) and "over the 10 limit" in _said(events)

    async def test_a_read_that_breaks_still_fails_before_the_code_runs(self, host_runtime, monkeypatch):
        from core import vault_tools

        class _Broken:
            def get(self, key):
                raise OSError("the disk went away")

        monkeypatch.setattr(vault_tools, "_store", lambda: _Broken())
        events = await _run(_step(self._catching("cap3/sales.csv")))
        assert _result(events) is None and _status(events) == "failed"
        assert "read_vault('cap3/sales.csv')" in _said(events) and "Could not read" in _said(events)

    async def test_a_file_that_is_there_reads_as_before(self, host_runtime):
        from core.storage import get_blob_store

        get_blob_store().put("vault/cap3/sales.csv", "date,region\n2026-10-20,North\n")
        events = await _run(_step("result = read_vault('cap3/sales.csv').splitlines()[1]"))
        assert _result(events) == "2026-10-20,North"
