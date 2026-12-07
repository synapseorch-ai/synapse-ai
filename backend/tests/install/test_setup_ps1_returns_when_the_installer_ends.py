"""setup.ps1 ends when the installer does, not when Synapse stops — F1797.

`Start-Process -Wait` waits for the process and for everything it started. The installer ends by starting Synapse in the
background, so on Windows the prompt never came back after an install, and a script that installs Synapse never went on.
setup.ps1 now waits for the installer alone, and still ends with its exit code.

The behavioural test runs the script's own function in Windows PowerShell; it skips elsewhere, since only Windows has the
wait this is about.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = (ROOT / "setup.ps1").read_text(encoding="utf-8")
CODE = "\n".join(line for line in SCRIPT.splitlines() if not line.lstrip().startswith("#"))


def test_nothing_waits_for_what_the_installer_started():
    assert not re.search(r"Start-Process\b.*\s-Wait\b", CODE)
    assert re.search(r"return Invoke-AndWait -FilePath \$uv ", CODE), "the installer's exit code is the script's"


def test_it_returns_with_the_exit_code_while_the_background_program_runs():
    windows = os.name == "nt" or os.environ.get("SYNAPSE_TEST_WINDOWS_POWERSHELL") == "1"
    if not windows or not shutil.which("powershell.exe"):
        pytest.skip("needs Windows PowerShell (from WSL: SYNAPSE_TEST_WINDOWS_POWERSHELL=1)")
    function = re.search(r"^function Invoke-AndWait \{.*?^\}", SCRIPT, re.S | re.M)
    assert function, "setup.ps1 has no Invoke-AndWait function"
    leaves_one_running = "Start-Process ping.exe -ArgumentList '-n','25','127.0.0.1' -WindowStyle Hidden; exit 7"
    program = (f"{function.group(0)}\n$code = Invoke-AndWait -FilePath 'powershell.exe' "
               f"-Arguments @('-NoProfile', '-Command', '\"{leaves_one_running.replace(chr(39), chr(39) * 2)}\"')\n\"code=$code\"")
    began = time.monotonic()
    done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", program],
                          capture_output=True, text=True, timeout=60)
    assert "code=7" in done.stdout, done.stdout + done.stderr
    assert time.monotonic() - began < 20
