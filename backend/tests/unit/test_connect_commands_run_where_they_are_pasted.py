"""The commands Connect to AI tools shows run in the terminal they are pasted into, and ask to sign in once (F1854, F1855).

F1854: `codex mcp add --url …` already opens the browser to sign in when the server has OAuth. The setup then ran
`codex mcp login` as a second line, so a person who had just approved the connection was asked to approve it again.
F1855: the key setups were written for bash only. Claude Code's broke its line with a backslash, which PowerShell and
Command Prompt don't join, and Codex's set the key with `export`, which neither has. Claude Code's is now one line, the
same in every shell; Codex's has a Windows form, picked from the browser and switchable on the page.

`components/connect/` is synced into cloud's web, so these hold for both products.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

CONNECT = Path(__file__).resolve().parents[3] / "frontend" / "src" / "components" / "connect"
URL = "https://synapse.example.com/api/v1/mcp"
KEY = "sk-syn-made-up"


def _call(tmp_path: Path, expression: str):
    """What `clients.ts` returns for `expression`, run by node."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    source = (CONNECT / "clients.ts").read_text("utf-8")
    source = re.sub(r"import \{ DOCS_BASE \} from '[^']+';", "const DOCS_BASE = 'https://docs.example.com';", source)
    module = tmp_path / "clients.mts"
    module.write_text(source, "utf-8")
    script = f"import * as c from {json.dumps(module.as_uri())};\nconsole.log(JSON.stringify({expression}));"
    run = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    return json.loads(run.stdout)


def _keyed(tmp_path: Path, client: str, shell: str) -> str:
    given = {"url": URL, "key": KEY, "desktop": "oauth", "shell": shell}
    return _call(tmp_path, f"c.snippetFor({json.dumps(client)}, {json.dumps(given)})")


def _pasted(snippet: str) -> list[list[str]]:
    """Each `claude`/`codex` call bash makes of the pasted text, as its arguments."""
    stubs = "claude() { printf '%s\\0' claude \"$@\"; printf '\\n'; }\ncodex() { printf '%s\\0' codex \"$@\"; printf '\\n'; }\n"
    run = subprocess.run(["bash", "-c", stubs + snippet], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0 and not run.stderr, run.stderr
    return [line.rstrip("\0").split("\0") for line in run.stdout.splitlines()]


def test_codex_signs_in_once(tmp_path):
    snippet = _call(tmp_path, f"c.signInSnippet('codex', {json.dumps(URL)})")
    assert _pasted(snippet) == [["codex", "mcp", "add", "synapse", "--url", URL]]
    where = _call(tmp_path, "c.signInWhere('codex')")
    # The way on when no browser opened (Codex prints the address and waits), and the way back when it was closed.
    assert "open the link Codex prints" in where and "codex mcp login synapse" in where
    assert "on this computer" in where, "the browser hands the sign-in to Codex on its own computer only"


def test_claude_code_s_key_setup_is_one_line_in_any_shell(tmp_path):
    snippet = _keyed(tmp_path, "claude_code", "windows")
    assert snippet == _keyed(tmp_path, "claude_code", "unix")
    assert "\n" not in snippet and "\\" not in snippet, "PowerShell and Command Prompt don't join a line at a backslash"
    assert _pasted(snippet) == [["claude", "mcp", "add", "--transport", "http", "synapse", URL,
                                 "--header", f"Authorization: Bearer {KEY}"]]


def test_codex_s_key_setup_has_a_windows_form(tmp_path):
    add = ["codex", "mcp", "add", "synapse", "--url", URL, "--bearer-token-env-var", "SYNAPSE_MCP_KEY"]
    unix = _keyed(tmp_path, "codex", "unix")
    assert unix.startswith(f'export SYNAPSE_MCP_KEY="{KEY}"\n') and _pasted(unix) == [add]
    windows = _keyed(tmp_path, "codex", "windows")
    # `setx` is a program, so PowerShell and Command Prompt both run it, and the next terminal still has the key.
    assert windows.splitlines() == [f'setx SYNAPSE_MCP_KEY "{KEY}"', " ".join(add)]
    where = _call(tmp_path, "c.snippetWhere('codex', 'windows')")
    assert "new terminal" in where, "setx leaves this terminal without it"
    assert "restart the editor" in where, "an editor's own terminal has what the editor started with"
    assert "export" in _call(tmp_path, "c.snippetWhere('codex', 'unix')")


def test_codex_s_key_is_not_the_one_our_own_command_reads(tmp_path):
    """`synapse` reads `SYNAPSE_API_KEY` before the key it keeps, and `setx` sets a variable for good: the same name
    would leave `synapse` refused in every new terminal once Codex's key is removed."""
    target = (CONNECT.parents[3] / "synapse" / "client" / "target.py").read_text("utf-8")
    ours = set(re.findall(r'getenv\("(\w+)"\)', target))
    assert "SYNAPSE_API_KEY" in ours
    for shell in ("unix", "windows"):
        assert not ours & set(re.findall(r"\w+", _keyed(tmp_path, "codex", shell)))


def test_the_shell_is_read_from_the_browser(tmp_path):
    for platform, shell in (("Win32", "windows"), ("MacIntel", "unix"), ("Linux x86_64", "unix"), ("", "unix")):
        assert _call(tmp_path, f"c.shellOf({json.dumps(platform)})") == shell, platform


def test_both_screens_use_it_and_the_full_one_lets_you_switch():
    page = (CONNECT / "ConnectAiTools.tsx").read_text("utf-8")
    card = (CONNECT / "ConnectCard.tsx").read_text("utf-8")
    assert "<Segmented" in page and "hasShells(client.id)" in page, "Codex's setup says which terminal it is for"
    assert "WSL" in page, "a Windows browser can belong to someone who works in WSL"
    # The switch drives what is drawn: this browser's shell first, the person's pick over it, and the setup from that.
    assert "useSyncExternalStore<Shell>(neverChanges, browserShell" in page and "const shell = picked ?? here" in page
    assert re.search(r"<Segmented[^>]*value=\{shell\}\s+onChange=\{setPicked\}", page)
    assert re.search(r"snippetFor\(client\.id, \{[^}]*\bshell \}\)", page) and "snippetWhere(client.id, shell)" in page
    clients = (CONNECT / "clients.ts").read_text("utf-8")
    assert "desktop: DesktopRoute; shell: Shell }" in clients, "a page that forgets the shell doesn't compile"
    assert "shell: browserShell()" in card
    assert "snippetWhere(client, browserShell())" in card, "Home's copied setup says what Windows still needs"
