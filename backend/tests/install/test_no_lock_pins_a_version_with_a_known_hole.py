"""No lock pins a version whose published security hole has a fixed release (F1802).

Both locks a checkout installs from are read, offline: the Python ones (uv.lock, the installer's, and the constraints
they give pyproject.toml) and the frontend's. A re-lock that brings an older copy back fails here.
"""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[3]

#: {package: the versions with a hole}, as the advisories give them.
PYTHON = {"filelock": "<4.3.0"}
#: cross-spawn: command injection on Windows. minimatch: 3.x is not affected, and is what ESLint itself calls.
NPM = {"cross-spawn": ">=7.0.0,<7.1.1", "minimatch": ">=7.0.0,<11.0.8"}


def _python_pins(name: str) -> dict[str, str]:
    pin = re.compile(rf'^\s*"?{re.escape(name)}==([^\s;",]+)', re.M)
    files = [ROOT / "pyproject.toml", *sorted((ROOT / "backend").glob("requirements*.lock"))]
    found = {f"{f.name} {v}": v for f in files for v in pin.findall(f.read_text(encoding="utf-8"))}
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    return found | {f"uv.lock {p['version']}": p["version"] for p in lock["package"] if p["name"] == name}


def _npm_pins(name: str) -> dict[str, str]:
    lock = json.loads((ROOT / "frontend" / "package-lock.json").read_text(encoding="utf-8"))
    return {path: p["version"] for path, p in lock["packages"].items() if path.endswith(f"node_modules/{name}")}


@pytest.mark.parametrize("name, holed, pins", [
    *((name, holed, _python_pins) for name, holed in PYTHON.items()),
    *((name, holed, _npm_pins) for name, holed in NPM.items()),
])
def test_every_lock_pins_a_fixed_version(name, holed, pins):
    found = pins(name)
    assert found, f"no lock pins {name}: take it off the list"
    assert not {where: v for where, v in found.items() if Version(v) in SpecifierSet(holed)}
