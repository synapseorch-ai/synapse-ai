"""Nothing undoes the per-test isolation before pytest does (F1850).

Each test runs on a store, blob, scratch and state directory of its own: the autouse fixture in `tests/conftest.py`
points them at the test's `tmp_path` through pytest's `monkeypatch`, the same `monkeypatch` a test and its other
fixtures ask for. `monkeypatch.undo()` undoes all of it at once. In a test's body, whatever the test reads or writes
after it goes to the real store in the working tree (`backend/var/synapse.db`), where it is also checked against the
wrong database; in a fixture's teardown, the fixtures set up before it tear down without their store. pytest undoes the
monkeypatch itself once every fixture has torn down, so nothing else needs to: a patch for part of a test or a fixture
goes in `with monkeypatch.context() as patched:`, which undoes only what was patched inside it.

This reads the source, so it finds `monkeypatch.undo` however it is used (called, or kept to call later), not an undo
reached through another name.
"""
from __future__ import annotations

import ast
import pathlib
import textwrap

TESTS = pathlib.Path(__file__).resolve().parents[1]


def _undo(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "undo"
        and isinstance(node.value, ast.Name)
        and node.value.id == "monkeypatch"
    )


def undoes_the_shared_monkeypatch(source: str, path: str = "<source>") -> list[str]:
    """Each use of `monkeypatch.undo`, as `path:line`, in line order."""
    return [f"{path}:{line}" for line in sorted(node.lineno for node in ast.walk(ast.parse(source)) if _undo(node))]


def _files() -> list[pathlib.Path]:
    return sorted(p for p in TESTS.rglob("*.py") if "__pycache__" not in p.parts)


def test_nothing_undoes_the_isolation_before_pytest_does():
    found = [
        hit for path in _files() for hit in undoes_the_shared_monkeypatch(path.read_text(), str(path.relative_to(TESTS)))
    ]
    assert not found, (
        "monkeypatch.undo() undoes every test's own store too; patch inside "
        f"`with monkeypatch.context() as patched:` instead: {found}"
    )


def test_the_walker_reads_every_test_file():
    files = _files()
    assert len(files) > 1000
    assert pathlib.Path(__file__).resolve() in files
    assert TESTS / "conftest.py" in files


def test_it_finds_an_undo_in_a_test_a_helper_a_class_a_fixture_or_kept_for_later():
    source = textwrap.dedent('''
        import pytest

        async def test_one(monkeypatch):
            monkeypatch.undo()

        def test_two(monkeypatch):
            def later():
                monkeypatch.undo()
            later()

        def _restore(monkeypatch):
            monkeypatch.undo()

        class TestThree:
            def test_four(self, monkeypatch):
                monkeypatch.undo()

        @pytest.fixture
        def in_new_york(monkeypatch):
            monkeypatch.setenv("TZ", "America/New_York")
            yield
            monkeypatch.undo()

        def test_five(monkeypatch):
            undo = monkeypatch.undo
            undo()
    ''')
    assert undoes_the_shared_monkeypatch(source) == [
        "<source>:5", "<source>:9", "<source>:13", "<source>:17", "<source>:23", "<source>:26",
    ]


def test_it_leaves_a_contexts_own_undo_and_other_undos_alone():
    source = textwrap.dedent('''
        import pytest

        @pytest.fixture
        def in_new_york(monkeypatch):
            with monkeypatch.context() as patched:
                patched.setenv("TZ", "America/New_York")
                yield

        def test_one(monkeypatch, history):
            """monkeypatch.undo() is named here only in words."""
            with monkeypatch.context() as patched:
                patched.setattr("os.sep", "|")
                patched.undo()
            history.undo()
            monkeypatch.setenv("A", "b")
    ''')
    assert undoes_the_shared_monkeypatch(source) == []
