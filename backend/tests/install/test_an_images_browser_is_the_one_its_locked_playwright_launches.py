"""An image's browser is the one its locked Playwright launches (F1869).

A Playwright release launches only the browser build it was made with. An image that ran an unpinned
`pip install playwright` before installing its lockfile got the newest Playwright and that release's browser, and the
lockfile then put Playwright back to its pinned version, which looks for a different build: every browser tool in the
image failed with "Executable doesn't exist". So in every image the browser is installed after the lockfile, by the
Playwright the lockfile pins, and no step installs Playwright outside the lockfile.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
DOCKERFILES = ("Dockerfile", "Dockerfile.backend", "Dockerfile.worker")

#: A `pip install` naming Playwright with no version: `playwright`, never `playwright-stealth` or `playwright==1.2`.
_UNPINNED = re.compile(r"(?<![\w.-])playwright(?![\w.=<>~!-])")


def _run_commands(dockerfile: str) -> list[str]:
    """Each RUN instruction, in order, with its continued lines joined."""
    text = (REPO / dockerfile).read_text(encoding="utf-8").replace("\\\n", " ")
    return [m.group(1) for m in re.finditer(r"^RUN\s+(.*)$", text, re.M)]


def _first(runs: list[str], pattern: str) -> int | None:
    return next((i for i, run in enumerate(runs) if re.search(pattern, run)), None)


def _pip_installs(run: str) -> list[str]:
    """The arguments of each `pip install` in one RUN instruction."""
    return [part.split("install", 1)[1] for part in re.split(r"&&|;|\|\|", run) if re.match(r"\s*pip install\b", part)]


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_no_step_installs_playwright_outside_the_lockfile(dockerfile):
    unpinned = [run for run in _run_commands(dockerfile) if any(_UNPINNED.search(a) for a in _pip_installs(run))]
    assert not unpinned, f"{dockerfile} installs a Playwright its lockfile doesn't pin: {unpinned}"


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_the_browser_is_installed_after_the_lockfile(dockerfile):
    runs = _run_commands(dockerfile)
    browser = _first(runs, r"\bplaywright install\b")
    if browser is None:
        pytest.skip(f"{dockerfile} installs no browser")
    lock = _first(runs, r"\bpip install\b.*-r\s+\S*requirements[\w-]*\.lock\b")
    assert lock is not None and lock < browser, (
        f"{dockerfile} installs its browser before its lockfile, so the Playwright that picks the browser build "
        "isn't the one the image runs")


def test_the_scan_sees_an_unpinned_install_and_a_browser_before_the_lockfile():
    runs = ["pip install playwright && playwright install chromium --with-deps", "pip install -r requirements.lock"]
    assert _UNPINNED.search(_pip_installs(runs[0])[0])
    assert _first(runs, r"\bplaywright install\b") < _first(runs, r"-r\s+\S*requirements[\w-]*\.lock\b")
    assert not any(_UNPINNED.search(a) for a in _pip_installs("pip install playwright-stealth playwright==1.62.0"))
