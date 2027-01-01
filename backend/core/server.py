import asyncio
import json
import os
import platform
import shutil
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Optional
from contextlib import asynccontextmanager, AsyncExitStack
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from starlette.middleware.base import BaseHTTPMiddleware
from datetime import timedelta
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# Default timeout for all MCP session requests — prevents any call from hanging
# forever.  Per-request read_timeout_seconds overrides this when supplied.
from core.config import MCP_SESSION_READ_TIMEOUT
_SESSION_READ_TIMEOUT = timedelta(seconds=MCP_SESSION_READ_TIMEOUT)

try:
    from core.memory import MemoryStore
except ImportError:
    print("Warning: MemoryStore dependencies not found. Memory disabled.", file=sys.stderr)
    MemoryStore = None

from core import process_env
from core.mcp_client import MCPClientManager
from core.tool_router import ToolRouter
from core.config import load_settings, get_or_create_jwt_secret
from core.routes.settings import _init_memory_store

# Ensure JWT secret is available before any auth route is used
get_or_create_jwt_secret()

# Route routers
from core.routes.auth import router as auth_router
from core.routes.settings import router as settings_router
from core.routes.agents import router as agents_router
from core.routes.tools import router as tools_router
from core.routes.n8n import router as n8n_router
from core.routes.data import router as data_router
from core.routes.chat import router as chat_router
from core.routes.repos import router as repos_router
from core.routes.db_configs import router as db_configs_router
from core.routes.orchestrations import router as orchestrations_router
from core.routes.logs import router as logs_router
from core.routes.messaging import router as messaging_router
from core.routes.voice import router as voice_router
from core.routes.sessions import router as sessions_router
from core.routes.usage import router as usage_router
from core.routes.profiling import router as profiling_router
from core.routes.schedules import router as schedules_router
from core.routes.import_export import router as import_export_router
from core.routes.vault import router as vault_router
from core.routes.knowledge import router as knowledge_router
from core.routes.boards import router as boards_router
from core.routes.builder import router as builder_router
from core.routes.assistant import router as assistant_router
from core.routes.api_keys import router as api_keys_router
from core.routes.evals import router as evals_router
from core.routes.skills import router as skills_router
from core.routes.widget import router as widget_router, WidgetUpdated, widget_updated_response
from core.routes.agent_memory import router as agent_memory_router
from core.routes.api_v1 import router as api_v1_router
from core.routes.openai_compat import (
    OpenAIError, approvals_router as openai_approvals_router, handle_openai_error,
    router as openai_compat_router,
)
from core.routes.api_v1_knowledge import router as api_v1_knowledge_router
from core.routes.api_v2 import router as api_v2_router
from core.routes.scale import router as scale_router
from core.routes.notifications import router as notifications_router
from core.browser.client import BrowserUnavailable
from core.browser.client import unavailable_response as browser_unavailable_response
from core.routes.browser import router as browser_router
from core.routes.site_sessions import router as site_sessions_router
from core.routes.recordings import router as recordings_router
from core.profiling import TimingMiddleware
from core.internal_auth import InternalTokenMiddleware

# Configuration
OLLAMA_MODEL = "llama3"

# On Windows, npx is a .cmd file and must be invoked as "npx.cmd" for subprocess
_IS_WIN = platform.system() == "Windows"
_NPX_CMD = "npx.cmd" if _IS_WIN else "npx"

# Agent Configuration
TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"
BACKEND_ROOT = Path(__file__).resolve().parent.parent
_PROJECT_ROOT = BACKEND_ROOT.parent

# Settings are deliberately NOT read at import time. There is no store, no
# event loop and no settings provider installed yet at import, so a module-level
# load_settings() would capture the shipped defaults and hold them for the
# process's life — silently discarding anything the user had configured. Every
# reader below calls load_settings() itself, after lifespan has bound them.

# ollama_base_url is NOT copied into os.environ here. Writing one tenant's
# setting into the process environment made it the default for every tenant the
# process later served. llm_providers._ollama_base_url() reads the setting it is
# given and falls back to the OLLAMA_BASE_URL env var as a deployment default.

from core.tools_registry import ALL_NATIVE_TOOLS
TOOLS_LIST = dict(ALL_NATIVE_TOOLS)

def _native_tool_args(name: str) -> list[str]:
    """What a native tool's server is started with beyond its script. The scraper saves screenshots in its own
    folder in the vault and nowhere else (F1066)."""
    if name == "web_scraper":
        from core.vault import _vault_root

        return ["--output-dir", str(_vault_root() / "tool_outputs" / "screenshots")]
    return []


async def _filesystem_server_spec() -> dict:
    """The Filesystem MCP server, rooted where agents may read.

    The roots are `core/file_roots.allowed_roots()` — repositories, the
    tenant's vault, then Settings → "Allowed Directories" — the same list the
    engine's own file tools check against (S5), so the two cannot drift. Read
    fresh, so a restart picks up edits without a backend reboot.
    """
    from core import file_roots

    fs_paths = await file_roots.allowed_roots()
    if not await file_roots.repo_paths():
        print("Warning: No repos configured — starting filesystem MCP server with vault access only.")
    return {
        "name": "Filesystem",
        "command": _NPX_CMD,
        "args": ["-y", "@modelcontextprotocol/server-filesystem"] + fs_paths,
    }


async def _get_google_oauth_env() -> dict[str, str]:
    """Build workspace-mcp's environment from the stored Google credentials.

    Also materialises the credential directory the subprocess reads, which is
    process scratch rebuilt from the store rather than durable state — see
    services/google.google_credentials_dir.
    """
    from services import google as google_svc

    client = await google_svc.load_client_config()
    if not client:
        return {}

    # Refresh the Google token (if expired-but-refreshable) before launching
    # workspace-mcp so the subprocess inherits valid creds and doesn't emit
    # "ACTION REQUIRED: Google Authentication Needed" on the first tool call.
    try:
        await google_svc.get_google_credentials()
    except Exception as e:
        print(f"Warning: Token refresh at startup failed: {e}")

    try:
        installed = client.get("installed", client.get("web", {}))
        client_id = installed.get("client_id", "")
        client_secret = installed.get("client_secret", "")
        if not (client_id and client_secret):
            return {}

        directory = await google_svc.materialise_mcp_dir()
        if directory is None:
            return {}

        env = {
            "GOOGLE_OAUTH_CLIENT_ID": client_id,
            "GOOGLE_OAUTH_CLIENT_SECRET": client_secret,
            "OAUTHLIB_INSECURE_TRANSPORT": "1",  # allow http:// redirect URIs for localhost
            "GOOGLE_MCP_CREDENTIALS_DIR": str(directory.resolve()),
        }

        # So workspace-mcp can skip the email prompt. One implementation of
        # "which Google account is this" now, rather than the four that had
        # drifted apart — this one read token_data["token"] as a JWT, which it
        # never is, so it never produced an email at all.
        token_data = await google_svc.load_token() or {}
        email = google_svc._email_from_token_data(token_data)
        if email:
            env["USER_GOOGLE_EMAIL"] = email

        return env
    except Exception as e:
        print(f"Warning: Could not read Google OAuth credentials: {e}")
    return {}


def _native_mcp_off() -> bool:
    """`SYNAPSE_NATIVE_MCP=off`: start none of the bundled MCP servers (filesystem, browser,
    Google). For a headless or test instance that must not npm-install them, reach the network or
    launch a browser — the CLI's end-to-end suite starts its scratch backend so (BF11)."""
    return os.environ.get("SYNAPSE_NATIVE_MCP", "").strip().lower() in ("off", "0", "false", "no")


def _register_browser() -> None:
    """Put the browser component where the npx Playwright server used to be.

    Same server name and tool names, so saved agents keep their tools. Nothing
    starts here: the component and each Chromium start on the first browser call.
    """
    if _native_mcp_off() or not load_settings().get("browser_automation_enabled", True):
        return
    from core.browser import client as browser_client
    from core.browser.gate import ALLOWED

    agent_sessions[browser_client.SERVER_NAME] = browser_client.tools
    for name in ALLOWED:
        tool_router.register(browser_client.SERVER_NAME, name)


async def _build_native_mcp_servers() -> list[dict]:
    """
    Build the list of native MCP servers to connect at startup.
    Returns a list of dicts with keys: name, command, args, env (optional).
    None at all under `SYNAPSE_NATIVE_MCP=off` (`_native_mcp_off`).
    """
    if _native_mcp_off():
        return []
    servers = []

    # --- Filesystem MCP Server ---
    servers.append(await _filesystem_server_spec())

    # "Browser Automation" is no longer an npx server here: it is the browser
    # component (core/browser, BRW1), registered by `_register_browser` below —
    # a browser per chat or run inside the product, behind the network gate.

    # --- Google Workspace MCP Server (Gmail, Drive, Calendar) ---
    google_env = await _get_google_oauth_env()
    if google_env:
        servers.append({
            "name": "Google Workspace",
            "command": "uvx",
            "args": ["workspace-mcp", "--single-user", "--tools", "gmail", "drive", "calendar", "docs", "sheets", "slides", "forms", "tasks", "contacts"],
            "env": google_env,
        })
    else:
        print("Warning: No Google OAuth credentials found — skipping Google Workspace MCP server.")


    # The Memory MCP server (@modelcontextprotocol/server-memory) used to be
    # spawned here. The engine's own agent memory replaces it (F226):
    # `remember` / `search_memory` / `read_memory` / `forget` in
    # core/agent_memory.py, per agent, bounded, and in the blob store — so it
    # also works with an S3 bucket, where the server's one shared
    # `memory.jsonl` had nowhere to live (F225). Its graph file, where one
    # exists, is left on disk unread.

    # Sequential Thinking used to be spawned here as an npx server. It is now
    # the native task list (core/task_list.py) — engine-owned, journaled,
    # resume-safe — and the old name survives as a dispatch alias only.

    return servers


async def _connect_filesystem_mcp(label: str = "started") -> None:
    """
    Connect the Filesystem MCP subprocess and register its tools.
    MUST only be called from _filesystem_mcp_manager — anyio cancel scopes
    must be entered and exited by the same task.
    """
    global _filesystem_stack

    fs_cfg = next((c for c in await _build_native_mcp_servers() if c["name"] == "Filesystem"), None)
    if not fs_cfg:
        if _native_mcp_off():
            print("Filesystem MCP server off (SYNAPSE_NATIVE_MCP=off).")
        else:
            print("Warning: Could not build Filesystem MCP config — skipping.")
        return

    cmd = fs_cfg["command"]
    if not shutil.which(cmd):
        print(f"Warning: '{cmd}' not found — cannot start Filesystem MCP server.")
        return

    _filesystem_stack = AsyncExitStack()
    try:
        env = process_env.for_outside_server()  # a package npx fetches, not ours (F1911)
        env.update(fs_cfg.get("env", {}))
        server_params = StdioServerParameters(command=cmd, args=fs_cfg["args"], env=env)
        read, write = await _filesystem_stack.enter_async_context(stdio_client(server_params))
        session = await _filesystem_stack.enter_async_context(
            ClientSession(read, write, read_timeout_seconds=_SESSION_READ_TIMEOUT)
        )
        await session.initialize()
        tools = await session.list_tools()
        # Only register the session after list_tools() succeeds — avoids a dead
        # session entry in agent_sessions that causes repeated "Error listing tools"
        # log spam on every /api/tools/available poll.
        agent_sessions["Filesystem"] = session
        for tool in tools.tools:
            # Beside the vault, never over it (F79): its `read_file` and
            # `search_files` keep their bare names.
            tool_router.register_beside("Filesystem", tool.name)
        print(f"Filesystem MCP server {label} ({len(tools.tools)} tools registered).")
    except Exception as e:
        print(f"Failed to start Filesystem MCP server: {e}")
        # Ensure no stale session entry is left behind
        agent_sessions.pop("Filesystem", None)
        try:
            await _filesystem_stack.aclose()
        except Exception:
            pass
        _filesystem_stack = None


async def _filesystem_mcp_manager() -> None:
    """
    Long-running task that exclusively owns the Filesystem MCP subprocess lifecycle.

    anyio requires that cancel scopes are exited by the same task that entered them.
    Previously, restart_filesystem_mcp() called _filesystem_stack.aclose() from an
    HTTP request-handler task (a different task than lifespan), which caused a cancel-
    scope violation that propagated a CancelledError to the lifespan, tearing down
    ALL MCP sessions.  Concentrating every open/close operation here eliminates that.

    Route handlers request a restart by putting an asyncio.Future on
    _filesystem_restart_queue; this task performs the work and resolves the future.
    """
    global _filesystem_stack

    # The lifespan waits on `_filesystem_ready`, so it is set whatever the first
    # attempt did. An exception escaping `_connect_filesystem_mcp` — anything
    # `_build_native_mcp_servers` raises — used to end this task before the
    # event was set, and the backend waited for ever without a word (F177).
    try:
        await _connect_filesystem_mcp(label="started")
    except Exception:
        # Beside the line above it in the log, not on another stream.
        print("Failed to start Filesystem MCP server:")
        traceback.print_exc(file=sys.stdout)
    finally:
        if _filesystem_ready is not None:
            _filesystem_ready.set()

    try:
        while True:
            future: Optional[asyncio.Future] = await _filesystem_restart_queue.get()

            # Clear stale Filesystem tools from shared routing tables
            stale_tools = [k for k, v in tool_router.items() if v[0] == "Filesystem"]
            for t in stale_tools:
                del tool_router[t]
            agent_sessions.pop("Filesystem", None)

            # Close old stack in the task that created it — no cancel-scope violation
            if _filesystem_stack:
                try:
                    await _filesystem_stack.aclose()
                except Exception as e:
                    print(f"Warning: Error closing old filesystem MCP stack: {e}")
                _filesystem_stack = None

            print("Restarting Filesystem MCP server with updated repo paths...")
            await _connect_filesystem_mcp(label="restarted")

            if future is not None and not future.done():
                future.set_result(None)

    except asyncio.CancelledError:
        # Graceful shutdown — clean up the subprocess we own
        if _filesystem_stack:
            try:
                await _filesystem_stack.aclose()
            except Exception as e:
                print(f"Warning: Error closing filesystem MCP stack during shutdown: {e}")
            _filesystem_stack = None


async def restart_filesystem_mcp() -> None:
    """
    Signal the filesystem manager task to restart with the latest repo paths.
    Called from route handlers when repos are added, updated, or deleted.
    Awaits completion so the caller knows the new path list is active.
    """
    if _filesystem_restart_queue is None:
        return
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    await _filesystem_restart_queue.put(future)
    await future


# ---------------------------------------------------------------------------
# Module-level mutable state.
# Accessed by routes via `import core.server as _server; _server.agent_sessions`.
# The react_engine receives this module as a parameter for testability.
# ---------------------------------------------------------------------------
agent_sessions: dict[str, ClientSession] = {}   # client_name -> MCP session
tool_router: ToolRouter = ToolRouter()           # {server}__{tool} -> (session_name, actual_tool_name)

#: What each session advertised, cached after the first successful list_tools().
#: Lives beside the sessions it describes rather than in core/tools.py, because
#: that made it process-global: a worker serving many tenants would have served
#: them all from whichever tenant's server answered first.
_session_tools: dict[str, list] = {}
exit_stack: Optional[AsyncExitStack] = None
_filesystem_stack: Optional[AsyncExitStack] = None          # owned exclusively by _filesystem_mcp_manager
_filesystem_restart_queue: Optional[asyncio.Queue] = None   # route handlers put Futures here to request restarts
_filesystem_manager_task: Optional[asyncio.Task] = None     # the long-running manager task
_filesystem_ready: Optional[asyncio.Event] = None           # set once initial FS MCP connection attempt finishes
memory_store: Any = None
mcp_manager: Optional[MCPClientManager] = None
_mcp_boot_retry_task: Optional[asyncio.Task] = None

#: How long the boot retry below waits for this backend to start listening.
MCP_BOOT_RETRY_WAIT_SECONDS = 30


async def _listening(port: int, seconds: float) -> bool:
    """Whether 127.0.0.1:`port` accepts a connection within `seconds`."""
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while True:
        try:
            _reader, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            if loop.time() >= end:
                return False
            await asyncio.sleep(0.25)
            continue
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True


async def _retry_failed_remote_mcp(manager, register, *, port: Optional[int] = None) -> list[str]:
    """One more try, once this backend listens, for remote MCP servers that failed at boot (F237).

    `connect_all` runs in the lifespan, before uvicorn binds its port, so a
    remote server at this install's own `/api/v1/mcp` was refused on every
    restart and read Disconnected until someone pressed Retry. A server started
    beside this one (a compose file, say) could lose the same race. So each
    remote server left disconnected or waiting for re-auth is tried once more
    after the port accepts connections (or after the wait runs out). A server
    with no token reconnects with its cached OAuth token only; no sign-in flow
    starts from here. Returns the names that connected.
    """
    failed = [
        c["name"] for c in manager.servers_config
        if c.get("server_type") == "remote"
        and c.get("status") in ("disconnected", "reauth_needed")
        and c.get("name") and c["name"] not in manager.sessions
    ]
    if not failed:
        return []
    if port is None:
        port = int(os.getenv("SYNAPSE_BACKEND_PORT", "8765"))
    await _listening(port, MCP_BOOT_RETRY_WAIT_SECONDS)
    connected: list[str] = []
    for name in failed:
        try:
            if await manager.reconnect_server(name):
                await register(name)
                connected.append(name)
        except Exception as exc:
            print(f"  MCP boot retry of '{name}' failed: {exc}")
    if connected:
        print(f"Connected external MCP server(s) on retry: {', '.join(connected)}")
    return connected
messaging_manager: Any = None  # MessagingManager (set in lifespan if enabled)
schedule_manager: Any = None   # ScheduleManager (set in lifespan)

def _log_security_posture() -> None:
    """Warn loudly when the backend starts with the exact weak-default posture
    that GHSA-3j67-x3j8-r32x exploits: no internal token, login disabled, and
    stdio MCP registration allowed. Docker images auto-generate a token, so this
    normally only fires for a misconfigured bare-metal deployment."""
    try:
        from core.mcp_client import stdio_mcp_allowed
        no_token = not os.getenv("SYNAPSE_INTERNAL_TOKEN", "")
        login_off = not load_settings().get("login_enabled")
        if no_token and login_off and stdio_mcp_allowed():
            print(
                "[SECURITY] No SYNAPSE_INTERNAL_TOKEN set and login is disabled. "
                "Remote /api/* access is refused (loopback-only), but if this backend "
                "is reachable through the frontend without login, stdio MCP registration "
                "can execute local commands. Enable login and/or set allow_stdio_mcp=false "
                "for any network-reachable deployment. See GHSA-3j67-x3j8-r32x."
            )
    except Exception:
        pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    global exit_stack
    print("Starting Multi-Agent Orchestrator...")
    # Where transforms run (F968), said once at start: the operator's host runtime, or a stored "host" from before
    # 2.0 that no longer applies.
    try:
        from core.config import load_settings as _load_settings
        from core.routes.settings import transform_runtime_notice

        _notice = transform_runtime_notice(_load_settings())
        if _notice:
            print(_notice)
    except Exception as e:  # noqa: BLE001 — a notice never stops the server
        print(f"Warning: transform runtime notice skipped: {e}")
    exit_stack = AsyncExitStack()

    # Synapse's own MCP endpoint (D125). Entered first, so it is closed last and
    # answers for as long as anything else is up, a failed startup included.
    try:
        from core.mcp_server.endpoint import default_endpoint
        await exit_stack.enter_async_context(default_endpoint().serve())
    except Exception as e:
        print(f"Warning: MCP endpoint not started: {e}")

    # Bring a pre-store install's JSON files across, once, on first boot after
    # the upgrade. No-ops when the store already holds content, so this is safe
    # on every start. Deliberately not a command the user has to run: an upgrade
    # step that can be missed becomes a support thread for everyone who misses it.
    try:
        from core.store.importer import import_legacy_data_if_present
        await import_legacy_data_if_present()
    except Exception as e:
        print(f"Warning: legacy data import skipped: {e}")

    # And the logs, which live in `backend/logs/` and so were never part of the
    # DATA_DIR import above. Its own call because its triggers are different in
    # both directions: an install that already upgraded has `data.migrated/`,
    # and by the time anyone notices their history is missing the store is not
    # empty. See `core/store/log_importer.py`.
    try:
        from core.store.log_importer import import_legacy_logs_if_present
        await import_legacy_logs_if_present()
    except Exception as e:
        print(f"Warning: legacy log import skipped: {e}")

    # Settings come from the store from here on. Order matters: after the
    # importer, which is what puts an upgrading install's settings.json into the
    # store, and before _build_native_mcp_servers() and _init_memory_store()
    # below, both of which read settings and would otherwise see bare defaults.
    from core import settings_runtime
    settings_runtime.install_provider()
    await settings_runtime.refresh()

    # The blob store, once the settings that can name a bucket are readable and
    # before anything below writes a blob (F57).
    try:
        from core.storage import install_configured_blob_store
        if install_configured_blob_store():
            print("Blob store: S3")
    except Exception as e:
        print(f"Warning: S3 blob store not installed, using the local directory: {e}")

    # The rate card. Adds only the models the table is missing, so an edited
    # price is never reverted by a restart — and loads the snapshot that
    # calculate_cost() reads synchronously on the per-turn path.
    try:
        from core.usage_tracker import seed_pricing_table
        await seed_pricing_table()
    except Exception as e:
        print(f"Warning: model pricing seed skipped: {e}")

    # After the refresh, not before: this reads login_enabled and asks whether
    # stdio MCP is allowed, and both answers are meaningless while settings are
    # still the shipped defaults.
    _log_security_posture()


    if load_settings().get("coding_agent_enabled"):
        try:
            from services.code_indexer import init_cocoindex
            init_cocoindex()
        except Exception as e:
            print(f"Failed to init cocoindex: {e}")

    try:
        for agent_name, script_path in TOOLS_LIST.items():
            print(f"Connecting to {agent_name} agent at {script_path}...")

            # Prepare environment with PYTHONPATH specifically pointing to backend root
            # This is crucial so agents can assume 'services' and 'core' are importable
            env = os.environ.copy()
            env["PYTHONPATH"] = str(BACKEND_ROOT) + os.pathsep + env.get("PYTHONPATH", "")

            server_params = StdioServerParameters(
                command=sys.executable,
                args=[script_path, *_native_tool_args(agent_name)],
                env=env
            )

            inner_stack = AsyncExitStack()
            try:
                read, write = await inner_stack.enter_async_context(stdio_client(server_params))
                session = await inner_stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                await exit_stack.enter_async_context(inner_stack)

                agent_sessions[agent_name] = session

                # Register tools
                tools = await session.list_tools()
                for tool in tools.tools:
                    key = tool_router.register(agent_name, tool.name)
                    print(f"  Registered tool: {key} -> {agent_name}")
            except BaseException as e:
                print(f"  Warning: Failed to connect agent '{agent_name}': {e}")
                try:
                    await inner_stack.aclose()
                except BaseException:
                    pass

        # --- Start Filesystem MCP Manager Task ---
        # The Filesystem MCP is managed by a dedicated asyncio task so that its
        # AsyncExitStack is always opened and closed by the SAME task.  anyio
        # cancel scopes are task-local; calling aclose() from an HTTP request
        # handler (a different task) caused a cancel-scope violation that
        # propagated a CancelledError to the lifespan and tore down ALL sessions.
        global _filesystem_restart_queue, _filesystem_manager_task, _filesystem_ready
        _filesystem_restart_queue = asyncio.Queue()
        _filesystem_ready = asyncio.Event()
        _filesystem_manager_task = asyncio.create_task(_filesystem_mcp_manager())
        await _filesystem_ready.wait()  # wait for initial connection attempt before continuing

        # --- Initialize Native MCP Servers ---
        for mcp_cfg in await _build_native_mcp_servers():
            mcp_name = mcp_cfg["name"]

            if mcp_name == "Filesystem":
                continue  # already handled by _filesystem_mcp_manager task above

            cmd = mcp_cfg["command"]

            # Check that the command binary is available
            if not shutil.which(cmd):
                print(f"Warning: '{cmd}' not found — skipping native MCP server '{mcp_name}'.")
                continue

            print(f"Connecting native MCP server '{mcp_name}'...")
            try:
                env = process_env.for_outside_server()  # a package uvx fetches, not ours (F1911)
                # Don't leak the backend's PYTHONPATH into isolated external MCP processes —
                # it causes their `from main import main` to resolve to backend/main.py instead.
                env.pop("PYTHONPATH", None)
                # Merge any extra env vars from the config (e.g. OAuth credentials)
                env.update(mcp_cfg.get("env", {}))

                server_params = StdioServerParameters(
                    command=cmd,
                    args=mcp_cfg["args"],
                    env=env,
                    cwd=mcp_cfg.get("cwd") or str(Path.home()),
                )
                read, write = await exit_stack.enter_async_context(stdio_client(server_params))
                session = await exit_stack.enter_async_context(
                    ClientSession(read, write, read_timeout_seconds=_SESSION_READ_TIMEOUT)
                )
                await session.initialize()

                agent_sessions[mcp_name] = session

                tools = await session.list_tools()
                for tool in tools.tools:
                    key = tool_router.register(mcp_name, tool.name)
                    print(f"  Registered tool: {key} -> {mcp_name}")
            except Exception as e:
                print(f"  Failed to connect native MCP server '{mcp_name}': {e}")

        _register_browser()

        # --- Initialize External MCP Servers ---
        global mcp_manager
        mcp_manager = MCPClientManager(exit_stack)
        print("Connecting to external MCP servers...")
        external_sessions = await mcp_manager.connect_all()
        
        for name, session in external_sessions.items():
            # Prefix to avoid collision with internal agents
            agent_key = f"ext_mcp_{name}"
            agent_sessions[agent_key] = session
            print(f"Connected external MCP server: {name}")
            
            try:
                tools = await session.list_tools()
                print(f"  MCP Server '{name}' returned {len(tools.tools)} tools.")
                for tool in tools.tools:
                    key = tool_router.register(
                        name, tool.name, session_key=agent_key, alias=False
                    )
                    print(f"  Registered external tool: {key} -> {agent_key}")
            except Exception as e:
                print(f"  Error listing tools for {name}: {e}")
                import traceback
                traceback.print_exc()

        # A remote server that could not be reached while this backend was still
        # starting (its own /api/v1/mcp above all) gets one more try once the
        # port accepts connections (F237). Not awaited: startup does not wait.
        from core.routes.tools import _register_session
        global _mcp_boot_retry_task
        _mcp_boot_retry_task = asyncio.create_task(
            _retry_failed_remote_mcp(mcp_manager, _register_session), name="mcp-boot-retry",
        )

        # Initialize Memory Store
        if MemoryStore:
            print("Initializing Memory Store...")
            global memory_store
            memory_store = _init_memory_store(load_settings())
            # Clear the legacy chat_history ChromaDB collection — chat turns are
            # now persisted as JSON files. The collection may still contain stale
            # data from before this refactor; clear it once at startup.
            if memory_store:
                try:
                    memory_store.clear_memory()
                    print("INFO: Cleared legacy ChromaDB chat_history collection (chat history is now JSON-persisted).")
                except Exception as _clr_err:
                    print(f"WARNING: Could not clear ChromaDB chat_history: {_clr_err}")

        print("All agents connected.")

        # Expose server module on app.state for orchestration routes
        import core.server as _self_module
        app.state.server_module = _self_module

        # --- Seed the native builder orchestration (idempotent) ---
        try:
            from core.native_builder import seed_native_builder
            seed_result = await seed_native_builder()
            if (seed_result["agents_added"] or seed_result["agents_updated"]
                    or seed_result.get("agents_removed")
                    or seed_result["orchestration"] != "unchanged"):
                print(f"Native builder seeded: {seed_result}")
        except Exception as e:
            print(f"Warning: Failed to seed native builder: {e}")

        # --- An untouched old default agent becomes Synapse AI, the assistant (ASSIST1, once) ---
        try:
            from core.default_agent import adopt_the_assistant
            if await adopt_the_assistant():
                print("The default agent is now Synapse AI, the assistant.")
        except Exception as e:
            print(f"Warning: Failed to adopt the assistant as the default agent: {e}")

        # --- An install the installer never ran (Docker, pip) starts with Synapse AI too: once (F1412) ---
        try:
            from core.default_agent import create_the_assistant_once
            if await create_the_assistant_once():
                print("Synapse AI, the assistant, is ready in Chat.")
        except Exception as e:
            print(f"Warning: Failed to create Synapse AI, the default agent: {e}")

        # --- Sweep zombie orchestration runs (stale "running" from prior server crash) ---
        try:
            from core.scale.config import get_scale_config as _sweep_scale_cfg
            from core.scale.heartbeat import sweep_interrupted_runs
            # In scale mode a worker's task may still pump a run with no owner on
            # its row (a workflow agent's turn); its lease says so (F470).
            _lease_redis = None
            if _sweep_scale_cfg().scale_mode:
                from core.scale.pubsub import get_redis_client as _lease_client
                _lease_redis = _lease_client(_sweep_scale_cfg().redis_url)
            try:
                swept = await sweep_interrupted_runs(redis=_lease_redis)
            finally:
                if _lease_redis is not None:
                    await _lease_redis.aclose()
            if swept:
                print(f"Swept {len(swept)} zombie orchestration run(s) (marked failed)")
        except Exception as e:
            print(f"Warning: Zombie run sweep failed: {e}")

        # --- Background helpers a restart cut short: each conversation told (SUB1a) ---
        try:
            from core.helpers import sweep_interrupted as _sweep_helpers
            from core.scale.config import get_scale_config as _helper_scale_cfg
            _helper_redis = None
            if _helper_scale_cfg().scale_mode:
                from core.scale.pubsub import get_redis_client as _helper_client
                _helper_redis = _helper_client(_helper_scale_cfg().redis_url)
            try:
                told = await _sweep_helpers(redis=_helper_redis)
            finally:
                if _helper_redis is not None:
                    await _helper_redis.aclose()
            if told:
                print(f"Told {told} conversation(s) about background helpers the restart ended")
        except Exception as e:
            print(f"Warning: Background helper sweep failed: {e}")

        # --- Notification hub: observe run events + surface missed pauses ---
        try:
            import core.server as _server_mod
            from core.notifications import hub as _notification_hub
            from core.orchestration.runner import event_observers as _event_observers
            _notification_hub.reload()  # built at import, before the blob store
            _notification_hub.configure(_server_mod)
            if _notification_hub.observe_run_event not in _event_observers:
                _event_observers.append(_notification_hub.observe_run_event)
            await _notification_hub.reconstruct_missed()
        except Exception as e:
            print(f"Warning: Notification hub setup failed: {e}")

        # --- Telemetry: off unless a Synapse switch turns it on (core/telemetry) ---
        # Here rather than at import because the Scale tab's saved collector is
        # only readable once the store is up; TelemetryMiddleware (installed
        # below, when the app is built) switches on with it.
        try:
            from core import telemetry as _telemetry
            from core.scale.config import get_scale_config as _get_scale_cfg
            _telemetry.setup("synapse-api", saved_endpoint=_get_scale_cfg().otlp_endpoint)
        except Exception as e:
            print(f"Warning: Telemetry setup failed: {e}")

        # --- Initialize Scale Layer (Redis + Postgres + ARQ) ---
        app.state.redis = None
        app.state.arq_redis = None
        app.state.pg_engine = None
        app.state.pg_session_factory = None
        try:
            from core.scale.config import get_scale_config
            _scale_cfg = get_scale_config()
            if _scale_cfg.scale_mode:
                from arq import create_pool as arq_create_pool
                from arq.connections import RedisSettings as ArqRedisSettings
                from core.scale.db import build_engine, build_session_factory, init_db

                # Redis client for Pub/Sub and Stream reading
                from core.scale.pubsub import get_redis_client
                _redis = get_redis_client(_scale_cfg.redis_url)
                app.state.redis = _redis

                # ARQ Redis pool for enqueueing jobs
                _arq_settings = ArqRedisSettings.from_dsn(
                    _scale_cfg.redis_url.replace("redis+cluster://", "redis://").split(",")[0]
                )
                from core.telemetry import queue as _tqueue
                _arq_redis = await arq_create_pool(
                    _arq_settings, job_serializer=_tqueue.serialize,
                    job_deserializer=_tqueue.deserialize)
                app.state.arq_redis = _arq_redis

                # Postgres engine + session factory
                _pg_engine = build_engine(
                    _scale_cfg.postgres_url,
                    pgbouncer_mode=_scale_cfg.pgbouncer_mode,
                )
                await init_db(_pg_engine)
                _pg_session_factory = build_session_factory(_pg_engine)
                app.state.pg_engine = _pg_engine
                app.state.pg_session_factory = _pg_session_factory

                # A run this server pumps in a task of its own holds a lease, so
                # the sweeps see it alive and its Cancel reaches it (F470).
                import os as _lease_os
                import socket as _lease_socket
                from core.scale import run_lease as _run_lease
                _run_lease.install(_redis, holder=f"api-{_lease_socket.gethostname()}-{_lease_os.getpid()}")

                # Background task: reap workers that crash without sending shutdown,
                # and fail the runs nothing is running any more (F470)
                from core.scale.heartbeat import reap_stale_workers
                _reap_task = asyncio.create_task(
                    reap_stale_workers(_pg_session_factory, redis=_redis),
                    name="reap_stale_workers",
                )
                app.state.reap_task = _reap_task

                # Every API server and worker changes one notification ring in turn, and every API server's
                # bell hears each change (F361).
                from core.notifications import hub as _notification_hub
                _notification_hub.share(_redis, listen=True)

                print(f"Scale mode enabled: Redis={_scale_cfg.redis_url[:30]}... Postgres connected.")
            else:
                print("Scale mode disabled (no redis_url configured). Running in standalone mode.")
        except Exception as e:
            print(f"Warning: Failed to initialize scale layer: {e}")
            app.state.redis = None
            app.state.arq_redis = None
            app.state.pg_engine = None
            app.state.pg_session_factory = None

        # --- Initialize Messaging Manager (if enabled) ---
        if load_settings().get("messaging_enabled", False):
            try:
                from core.messaging.manager import MessagingManager
                global messaging_manager
                messaging_manager = MessagingManager(server_module=_self_module)
                await messaging_manager.start_all()
                app.state.messaging_manager = messaging_manager
                print("Messaging manager started.")
            except Exception as e:
                print(f"Warning: Failed to start messaging manager: {e}")
        else:
            app.state.messaging_manager = None

        # A human step that names a channel asks its question there (F54). The
        # sender reads `messaging_enabled` per send, so it is installed either way.
        try:
            import functools
            from core.messaging.manager import send_human_prompt
            from core.orchestration.human_prompts import set_human_prompt_sender
            set_human_prompt_sender(functools.partial(
                send_human_prompt, manager=getattr(app.state, "messaging_manager", None),
            ))
        except Exception as e:
            print(f"Warning: human-step channel prompts disabled: {e}")

        # --- Initialize Schedule Manager ---
        try:
            from core.scheduler import ScheduleManager
            global schedule_manager
            schedule_manager = ScheduleManager()
            await schedule_manager.start(server_module=_self_module)
            app.state.schedule_manager = schedule_manager
            # In scale mode a task an agent adds on a worker wakes its heartbeat there; the worker says so over Redis,
            # and this scheduler starts it at once (F1769).
            if getattr(app.state, "redis", None) is not None:
                from core.scale import schedule_wake
                app.state.schedule_wake_listener = schedule_wake.listen(app.state.redis, schedule_manager.wake)
            print("Schedule manager started.")
        except Exception as e:
            print(f"Warning: Failed to start schedule manager: {e}")
            app.state.schedule_manager = None

        # --- Knowledge (D157): the Vault hook, and reconcile at startup and every
        # minute. Both do nothing while `knowledge_enabled` is off; the hook reads
        # the switch on every change.
        try:
            from core.knowledge.sync import start as start_knowledge
            app.state.knowledge_task = start_knowledge()
        except Exception as e:
            print(f"Warning: Knowledge's Vault hook not started: {e}")
        # Knowledge's eval (V1, D168): re-run a base's question sets when its index switches, and mark the
        # runs the last process left as interrupted.
        try:
            from core.knowledge.evals_auto import startup as start_knowledge_evals
            await start_knowledge_evals()
        except Exception as e:
            print(f"Warning: Knowledge's eval re-runs not started: {e}")

        yield
        
    except Exception as e:
        print(f"Error starting agents: {e}")
        yield
    finally:
        print("Shutting down agents...")
        if "Browser Automation" in agent_sessions:
            try:
                from core.browser import client as browser_client
                await browser_client.tools.host.stop()
            except Exception as e:
                print(f"Warning: browser shutdown error: {e}")
        if messaging_manager:
            try:
                await messaging_manager.stop_all()
            except Exception as e:
                print(f"Warning: Messaging manager shutdown error: {e}")
        listener = getattr(app.state, "schedule_wake_listener", None)
        if listener is not None:
            listener.cancel()
        if schedule_manager:
            try:
                await schedule_manager.stop()
            except Exception as e:
                print(f"Warning: Schedule manager shutdown error: {e}")
        if _mcp_boot_retry_task and not _mcp_boot_retry_task.done():
            _mcp_boot_retry_task.cancel()
            try:
                await _mcp_boot_retry_task
            except (asyncio.CancelledError, Exception):
                pass
        if _filesystem_manager_task and not _filesystem_manager_task.done():
            _filesystem_manager_task.cancel()
            try:
                await _filesystem_manager_task
            except (asyncio.CancelledError, Exception):
                pass
        _knowledge_task = getattr(app.state, "knowledge_task", None)
        if _knowledge_task and not _knowledge_task.done():
            _knowledge_task.cancel()
            try:
                await _knowledge_task
            except (asyncio.CancelledError, Exception):
                pass
        # Scale layer cleanup
        try:
            _reap = getattr(app.state, "reap_task", None)
            if _reap and not _reap.done():
                _reap.cancel()
                try:
                    await _reap
                except (asyncio.CancelledError, Exception):
                    pass
            from core.notifications import hub as _notification_hub
            await _notification_hub.unshare()
            _arq = getattr(app.state, "arq_redis", None)
            if _arq:
                await _arq.close()
            _redis = getattr(app.state, "redis", None)
            if _redis:
                await _redis.aclose()
            _pg = getattr(app.state, "pg_engine", None)
            if _pg:
                await _pg.dispose()
        except Exception as e:
            print(f"Warning: Scale layer shutdown error: {e}")
        if exit_stack:
            try:
                await exit_stack.aclose()
            except BaseException as e:
                print(f"Warning: Error during shutdown cleanup: {e}")

# One call per process: the engine's runtime modules log through the `core`
# tree (core/log.py). SYNAPSE_LOG_LEVEL=DEBUG turns the step-by-step
# narration back on.
from core.log import configure as _configure_logging
_configure_logging()

# FastAPI's own telemetry off (0.142+ would export on OTEL_* alone): Synapse's
# switch and TelemetryMiddleware below are the only way in (core/telemetry).
from core.telemetry import fastapi_options as _fastapi_telemetry_off

app = FastAPI(lifespan=lifespan, **_fastapi_telemetry_off())

_frontend_port = os.getenv("SYNAPSE_FRONTEND_PORT", "3000")
_backend_port_cors = os.getenv("SYNAPSE_BACKEND_PORT", "8765")
_cors_defaults = {
    f"http://localhost:{_frontend_port}",
    "http://localhost:3000",
    "http://localhost:5173",
    f"http://localhost:{_backend_port_cors}",
}
CORS_ORIGINS = os.getenv("CORS_ORIGINS", ",".join(_cors_defaults)).split(",")

class PrivateNetworkAccessMiddleware(BaseHTTPMiddleware):
    """
    Chrome's Private Network Access (PNA) protection blocks external OAuth
    providers from redirecting back to localhost unless the server explicitly
    opts in via the Access-Control-Allow-Private-Network header.

    This middleware:
    1. Responds to Chrome's PNA preflight (OPTIONS with
       Access-Control-Request-Private-Network: true) with a 200 + the
       Allow-Private-Network header so the real request is permitted.
    2. Injects Access-Control-Allow-Private-Network: true on every response
       so Chrome allows the subsequent navigation.
    """
    async def dispatch(self, request: Request, call_next):
        # PNA preflight: Chrome sends OPTIONS with this header before the real
        # document navigation from a public origin → localhost.
        if (
            request.method == "OPTIONS"
            and request.headers.get("access-control-request-private-network") == "true"
        ):
            return Response(
                status_code=200,
                headers={
                    "Access-Control-Allow-Origin": request.headers.get("origin", "*"),
                    "Access-Control-Allow-Private-Network": "true",
                    "Access-Control-Allow-Methods": "*",
                    "Access-Control-Allow-Headers": "*",
                },
            )
        response = await call_next(request)
        response.headers["Access-Control-Allow-Private-Network"] = "true"
        return response


app.add_middleware(PrivateNetworkAccessMiddleware)
app.add_middleware(InternalTokenMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(TimingMiddleware)


# Installed here rather than in lifespan: installing is only setting a function
# pointer — no I/O, no event loop, no store — and doing it at app construction
# means the settings a request reads and the settings a request writes are the
# same store even when the app is driven without its lifespan, as tests do.
# The *refresh* still belongs in lifespan, after the legacy import.
from core import settings_runtime as _settings_runtime

_settings_runtime.install_provider()


@app.middleware("http")
async def bind_settings(request, call_next):
    """Bind the request's settings so `load_settings()` can stay synchronous.

    This is not a read per request: `bind()` only touches the store when the
    cached snapshot has aged past SYNAPSE_SETTINGS_TTL. In a single-process
    install the write path invalidates the cache directly, so the TTL never
    fires anything; it exists for deployments where another replica can write
    the row. Binding per request is also what gives an embedded multi-tenant
    host its per-request isolation for free.
    """
    from core import settings_runtime

    token = await settings_runtime.bind()
    try:
        return await call_next(request)
    finally:
        settings_runtime.reset(token)


# Synapse's own MCP endpoint (D125), outermost: it checks its own API key and
# is not a browser surface, so neither CORS nor the internal token applies.
from core.mcp_server.endpoint import McpDispatch as _McpDispatch

app.add_middleware(_McpDispatch)

# Telemetry, outermost of all: a pass-through until the lifespan's setup()
# turns tracing on, then one span per request named by its route. Outside
# McpDispatch so MCP calls, a refused token and a CORS preflight are traced too.
from core.telemetry.asgi import TelemetryMiddleware as _TelemetryMiddleware

app.add_middleware(_TelemetryMiddleware)


# --- Include Route Routers ---
app.include_router(auth_router)
app.include_router(settings_router)
app.include_router(agents_router)
app.include_router(tools_router)
app.include_router(n8n_router)
app.include_router(data_router)
app.include_router(chat_router)
app.include_router(repos_router)
app.include_router(db_configs_router)
app.include_router(orchestrations_router)
app.include_router(logs_router)
app.include_router(voice_router)  # a phone number's calls (VOX1a); before the generic webhook
app.include_router(messaging_router)
app.include_router(sessions_router)
app.include_router(usage_router)
app.include_router(schedules_router)
app.include_router(profiling_router)
app.include_router(import_export_router)
app.include_router(vault_router)
app.include_router(knowledge_router)
app.include_router(boards_router)  # Boards for people (BOARD1b, D282): 404 while off
app.include_router(builder_router)
app.include_router(assistant_router)  # the assistant's action card, pressed (ASSIST1, D291)
app.include_router(api_keys_router)
app.include_router(skills_router)
app.include_router(evals_router)
app.include_router(widget_router)
app.add_exception_handler(WidgetUpdated, widget_updated_response)
app.include_router(agent_memory_router)
app.include_router(api_v1_router, prefix="/api/v1")
# Every agent behind an OpenAI-compatible endpoint, at /api/v1/openai (OAI1): a
# key's route like the rest of v1, its errors in OpenAI's shape.
app.include_router(openai_compat_router, prefix="/api/v1")
app.add_exception_handler(OpenAIError, handle_openai_error)
app.include_router(openai_approvals_router)
app.include_router(api_v1_knowledge_router)  # paths carry /api/v1 (Knowledge, D176)
app.include_router(api_v2_router, prefix="/api/v2")
app.include_router(scale_router, prefix="/api")
app.include_router(notifications_router)
app.include_router(browser_router)  # the person's view of a browser session (BRW1, D328)
app.include_router(site_sessions_router)  # the Sessions library (F1138; BRW2's Website logins, D330)
app.include_router(recordings_router)  # recorded tasks (F1142)
# A browser that could not start or open is 503 with its own words, never a bare 500 (F1533): every route that opens one.
app.add_exception_handler(BrowserUnavailable, browser_unavailable_response)

if __name__ == "__main__":
    import uvicorn

    from core.bind import backend_host, listening_words
    _port = int(os.getenv("SYNAPSE_BACKEND_PORT", "8765"))
    _host = backend_host()  # this computer only, unless SYNAPSE_BACKEND_HOST says otherwise (F1534)
    print(f"Starting the backend, {listening_words(_host, _port)}...")
    uvicorn.run(app, host=_host, port=_port)
