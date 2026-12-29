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
#: soupsieve's other holes are closed in 4.0, which the test below holds: 2.10 is the last release for Python 3.11.0-4.
PYTHON = {"filelock": "<4.3.0", "pypdf": "<7.2.0", "soupsieve": "<2.10"}
#: cross-spawn: command injection on Windows. minimatch: 3.x is not affected, and is what ESLint itself calls.
NPM = {"cross-spawn": ">=7.0.0,<7.1.1", "minimatch": ">=7.0.0,<11.0.10"}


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


def test_only_a_python_too_old_for_it_gets_a_soupsieve_before_4():
    """4.0 closes the last of its holes and needs Python 3.11.5: every lock gives it to all but 3.11.0 to 3.11.4."""
    pin = re.compile(r"""^\s*"?soupsieve==([^\s;",]+)(?: ; (python_full_version [<>=]+ '[\d.]+'))?""", re.M)
    files = [ROOT / "pyproject.toml", *sorted((ROOT / "backend").glob("requirements*.lock"))]
    pins = {f.name: {when: Version(v) for v, when in pin.findall(f.read_text(encoding="utf-8"))} for f in files}
    named = {name: found for name, found in pins.items() if found}
    assert {"pyproject.toml", "requirements.lock", "requirements-wheel.lock"} <= named.keys()
    for name, found in named.items():
        assert found.keys() == {"python_full_version < '3.11.5'", "python_full_version >= '3.11.5'"}, name
        assert found["python_full_version >= '3.11.5'"] >= Version("4.0"), name
