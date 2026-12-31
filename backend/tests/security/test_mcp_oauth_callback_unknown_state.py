"""The MCP sign-in page says an app signed in only for a sign-in this app is waiting for (F1912).

Its address is open to anyone, because a provider sends a browser there. For a `state` it had never issued it
answered "Connected to <the first app that wasn't connected>", and told the Apps screen the same, so the screen showed
an app as connected that wasn't.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

import core.mcp_oauth_state as oauth_state
from core.routes.tools import mcp_oauth_callback

SCREEN = Path(__file__).resolve().parents[3] / "frontend/src/components/settings/McpServersScreen.tsx"


@pytest.fixture
def a_disconnected_app(monkeypatch):
    import core.server as server
    monkeypatch.setattr(server, "mcp_manager", SimpleNamespace(
        servers_config=[{"name": "crm", "status": "disconnected"}, {"name": "desk", "status": "oauth_pending"}]))


async def test_a_state_it_never_issued_is_refused_and_names_no_app(a_disconnected_app):
    response = await mcp_oauth_callback(code="anything", state="never-issued", error=None)
    body = response.body.decode()
    assert response.status_code == 400
    assert "success:false" in body and "success:true" not in body
    assert "crm" not in body and "desk" not in body
    assert "connect it again" in body


async def test_a_sign_in_it_is_waiting_for_goes_through_once():
    event = oauth_state.register("waiting", "crm")
    try:
        first = await mcp_oauth_callback(code="the-code", state="waiting", error=None)
        assert event.is_set() and oauth_state.get("waiting")["code"] == "the-code"
    finally:
        oauth_state.pop("waiting")  # what the waiting connection does when it wakes
    assert first.status_code == 200 and "Signed in to crm" in first.body.decode()
    again = await mcp_oauth_callback(code="the-code", state="waiting", error=None)
    assert again.status_code == 400 and "already used" in again.body.decode()


async def test_the_page_never_says_connected_before_the_connection_is_made():
    """The code is only exchanged after this page is sent, and that can fail."""
    oauth_state.register("still-connecting", "crm")
    try:
        body = (await mcp_oauth_callback(code="c", state="still-connecting", error=None)).body.decode()
    finally:
        oauth_state.pop("still-connecting")
    assert "Connected" not in body


async def test_a_waiting_connection_still_gets_its_code():
    """The page answers in the same turn the connection wakes in, so the name is read before the entry goes."""
    event = oauth_state.register("woken", "crm")

    async def _connection():
        await event.wait()
        return oauth_state.pop("woken")["code"]

    waiting = asyncio.create_task(_connection())
    await asyncio.sleep(0)
    response = await mcp_oauth_callback(code="c-1", state="woken", error=None)
    assert await waiting == "c-1" and "Signed in to crm" in response.body.decode()


def test_the_apps_screen_takes_connected_from_the_server_alone():
    source = SCREEN.read_text("utf-8")
    handler = source[source.index("const handleOAuthMessage"):source.index('window.addEventListener("message"')]
    assert "event.source !== current.opened" in handler
    assert 'fetch("/api/mcp/servers")' in handler
    assert "event.data.name" not in handler and 'status: "connected"' not in handler
