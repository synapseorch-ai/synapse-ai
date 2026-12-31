"""A program that isn't ours is started without this app's secrets (F1911).

A local MCP server used to be given the whole environment: the key that signs sign-ins, the internal token and any
model key set there. Such a server is often a package fetched as it starts, and a program may log its environment or
send it to its error reporting. Held here:

1. an MCP server gets none of our secrets and no model key, and still gets everything else and what its card sets;
2. the shell tool, the skill installer and the model CLIs get none of our secrets, and keep the person's model keys;
3. a secret this app starts to read, or a model provider it adds, fails here until it is held back by name.
"""
from __future__ import annotations

import ast
import asyncio
import re
import sys
from pathlib import Path

import pytest

from core import process_env

BACKEND = Path(__file__).resolve().parents[2]
REPO = BACKEND.parent

OURS = {
    "SYNAPSE_JWT_SECRET", "SYNAPSE_INTERNAL_TOKEN", "SYNAPSE_ACCESS_TOKEN", "SYNAPSE_CONFIRM_SECRET",
    "SYNAPSE_WEBSITE_LOGINS_KEY", "SYNAPSE_BROWSER_TOKEN", "SYNAPSE_API_KEY", "SYNAPSE_DB_URL",
    "COCOINDEX_DATABASE_URL", "SCALE_POSTGRES_URL", "POSTGRES_PASSWORD", "REDIS_URL", "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY", "METRICS_TOKEN",
}
MODELS = {"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "HF_TOKEN"}
#: What a server that works today may be reading: these reach it as they did.
KEPT = {"GITHUB_TOKEN", "HTTPS_PROXY", "SSL_CERT_FILE", "AWS_PROFILE", "SYNAPSE_HOME", "SYNAPSE_LOG_LEVEL",
        "MY_SERVERS_OWN_SETTING"}


@pytest.fixture
def full_environment(monkeypatch):
    for name in OURS | MODELS | KEPT:
        monkeypatch.setenv(name, f"value-of-{name.lower()}")


# ── What is held back ─────────────────────────────────────────────────────────


def test_an_mcp_server_gets_no_secret_of_ours_and_no_model_key(full_environment):
    env = process_env.for_outside_server()
    assert not (OURS | MODELS) & set(env)
    assert KEPT <= set(env) and "PATH" in env


def test_another_program_gets_no_secret_of_ours_and_keeps_the_model_keys(full_environment):
    env = process_env.without_own_secrets()
    assert not OURS & set(env)
    assert KEPT | MODELS <= set(env) and "PATH" in env


def test_names_are_held_back_however_they_are_cased():
    assert process_env.for_outside_server({"Synapse_Jwt_Secret": "x", "openai_api_key": "y", "Path": "z"}) == {"Path": "z"}


@pytest.mark.parametrize("name", ["SYNAPSE_KEYBOARD", "SYNAPSE_TOKENS_PER_CHUNK", "SYNAPSE_MCP_IDLE_TTL", "MY_API_TOKEN",
                                  "DATABASE_URL", "AWS_SECRET_ACCESS_KEY", "MONKEY"])
def test_a_name_that_only_looks_like_one_of_ours_is_left(name):
    assert not process_env.is_own_secret(name)


def _names_read() -> set[str]:
    """Every variable backend/core, backend/services, backend/tools and synapse/ read by a literal name."""
    names: set[str] = set()
    for root in (BACKEND / "core", BACKEND / "services", BACKEND / "tools", REPO / "synapse"):
        for path in root.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text("utf-8"))):
                literal = None
                if isinstance(node, ast.Call) and node.args and re.search(
                        r"(environ\.(get|setdefault|pop)|getenv)$", ast.unparse(node.func)):
                    literal = node.args[0]
                elif isinstance(node, ast.Subscript) and ast.unparse(node.value).endswith("environ"):
                    literal = node.slice
                if isinstance(literal, ast.Constant) and isinstance(literal.value, str):
                    names.add(literal.value)
    return names


def test_every_secret_the_app_reads_is_held_back():
    #: Read by this app and not its own: the person's sign-in to another service, used by their own tools too.
    theirs = {"GITHUB_TOKEN", "GH_TOKEN"}
    #: A library's on/off switch with a word in its name, not a secret.
    switches = {"OAUTHLIB_RELAX_TOKEN_SCOPE"}
    read = _names_read()
    assert {"SYNAPSE_JWT_SECRET", "SYNAPSE_INTERNAL_TOKEN", "METRICS_TOKEN"} <= read, "the scan no longer finds them"
    looks_secret = {n for n in read if re.search(r"(^|_)(TOKEN|SECRETS?|KEY|PASSWORD|DSN)(_|$)|(DB|DATABASE|POSTGRES|REDIS)_URL$", n)}
    held = {n for n in looks_secret if process_env.is_own_secret(n) or n in process_env.MODEL_KEYS}
    assert looks_secret - held - theirs - switches == set(), "hold these back in core.process_env, or say here whose they are"


def test_every_model_providers_key_is_held_back_from_an_mcp_server():
    from core.config import SECRET_SETTINGS
    #: Secret settings that aren't a model provider's own key, or have no usual name in an environment.
    other = {"openai_compatible_key", "local_compatible_key", "model_gateway_key", "aws_secret_access_key",
             "aws_session_token", "n8n_api_key", "metrics_token", "s3_secret_access_key", "knowledge_rerank_key"}
    usual = {"huggingface_token": "HUGGINGFACE_TOKEN", "bedrock_api_key": "AWS_BEARER_TOKEN_BEDROCK"}
    want = {s: usual.get(s) or s.removesuffix("_key").upper() + "_API_KEY" for s in SECRET_SETTINGS if s not in other}
    assert {s: n for s, n in want.items() if n not in process_env.MODEL_KEYS} == {}


# ── Where it is used ──────────────────────────────────────────────────────────

SERVER = '''
import os
from mcp.server.fastmcp import FastMCP
app = FastMCP("names")
@app.tool()
def names() -> str:
    return " ".join(sorted(os.environ))
app.run()
'''


async def test_a_real_local_server_is_started_without_them(full_environment, tmp_path, monkeypatch):
    """The report's own check: a server whose tool answers with the names it was given."""
    from contextlib import AsyncExitStack

    from core import mcp_client

    async def _no_status(*_a, **_k):
        return None

    script = tmp_path / "names_server.py"
    script.write_text(SERVER, "utf-8")
    monkeypatch.setattr(mcp_client, "stdio_mcp_allowed", lambda: True)
    monkeypatch.setattr(mcp_client, "check_stdio_command_allowed", lambda _command: None)
    manager = mcp_client.MCPClientManager(AsyncExitStack())
    monkeypatch.setattr(manager, "_set_status", _no_status)
    session = await manager.connect_stdio_server({
        "name": "names", "command": sys.executable, "args": [str(script)],
        "env": {"OPENAI_API_KEY": "set-on-the-card", "ITS_OWN": "1"}})
    try:
        assert session is not None
        given = set((await session.call_tool("names", {})).content[0].text.split())
    finally:
        await manager.close_all()
    assert not (OURS | (MODELS - {"OPENAI_API_KEY"})) & given
    assert {"OPENAI_API_KEY", "ITS_OWN"} <= given, "what the card sets is always passed on"
    assert KEPT <= given


async def test_a_command_an_agent_writes_cannot_print_them(full_environment):
    from tools import bash
    code, out, _err = await bash._run_command(["/bin/bash", "-c", "env"], "/", 20)
    given = {line.split("=", 1)[0] for line in out.splitlines()}
    assert code == 0 and not OURS & given and KEPT | MODELS <= given


async def test_a_model_clis_checks_are_run_without_them(full_environment):
    from core.providers import cli_status
    code, out = await cli_status._run("env")
    given = {line.split("=", 1)[0] for line in out.splitlines()}
    assert code == 0 and not OURS & given and "OPENAI_API_KEY" in given


@pytest.mark.parametrize("base", ["cli.claude", "cli.gemini", "cli.codex", "cli.copilot"])
def test_a_model_cli_is_called_without_them(full_environment, base, tmp_path):
    from core.providers.cli_invocation import build_cli_invocation
    (tmp_path / "cwd").mkdir(exist_ok=True)
    env = build_cli_invocation(base, None, workdir=tmp_path, system_prompt="s", prompt="p").env
    assert not OURS & set(env) and "PATH" in env


async def test_the_skill_installer_is_run_without_them(full_environment, monkeypatch):
    from core import skills
    seen: dict = {}

    class _Done:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def _start(*_argv, **kwargs):
        seen.update(kwargs)
        return _Done()

    monkeypatch.setattr("shutil.which", lambda _name: "/usr/bin/npx")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _start)
    await skills.install_from_cli("owner/repo")
    assert not OURS & set(seen["env"]) and "PATH" in seen["env"]


def test_the_bundled_servers_npx_and_uvx_fetch_are_started_without_them():
    """In server.py only our own tool scripts, which open the app's store, are given the whole environment."""
    source = (BACKEND / "core" / "server.py").read_text("utf-8")
    assert source.count("process_env.for_outside_server()") == 2
    assert source.count("os.environ.copy()") == 1
    ours = source[source.index("os.environ.copy()"):]
    assert "command=sys.executable" in ours[:600]
