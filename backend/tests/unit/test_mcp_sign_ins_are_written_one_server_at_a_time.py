"""An MCP server's sign-in tokens are written on its own row, never over another server's (F1847).

Each server's tokens were saved by reading every server's, changing one and writing them all back, deleting every
row the read lacked. Two servers refreshed at once lost one's new tokens (a rotating refresh token is spent once
used, so that server needed signing in again), and a server removed meanwhile came back with its tokens.

The other writer starts just before the act's first write reaches the store, after every read the act makes
(`tests/_fakes/meanwhile.py`): one in this process, through the store's own doors, and one in another process,
writing rows directly (a second backend on Postgres; on Cloud, its API or another worker).
"""
from __future__ import annotations

import pytest

from tests._fakes.meanwhile import BY, finished, lands_before_the_first_write, written_elsewhere

# ── MCP sign-in tokens ───────────────────────────────────────────────────────


def _token(access: str):
    from mcp.shared.auth import OAuthToken

    return OAuthToken(access_token=access, token_type="Bearer", refresh_token=f"{access}-refresh", expires_in=3600)


@pytest.mark.parametrize("by", BY)
async def test_two_servers_refreshed_at_once_both_keep_their_new_tokens(monkeypatch, by):
    from core.mcp_client import StoreTokenStorage

    one, two = StoreTokenStorage("harbor-docs"), StoreTokenStorage("pine-tickets")
    await one.set_tokens(_token("one-old"))
    await two.set_tokens(_token("two-old"))

    async def two_refreshes():
        if by == "this-process":
            await two.set_tokens(_token("two-new"))
        else:
            await written_elsewhere("mcp_tokens", "pine-tickets",
                                    {"id": "pine-tickets", "tokens": _token("two-new").model_dump(mode="json")})

    landed = lands_before_the_first_write(monkeypatch, two_refreshes)
    await one.set_tokens(_token("one-new"))
    await finished(landed)

    assert (await one.get_tokens()).access_token == "one-new"
    assert (await two.get_tokens()).access_token == "two-new"


@pytest.mark.parametrize("by", BY)
async def test_a_server_removed_while_another_refreshes_stays_signed_out(monkeypatch, by):
    from core.mcp_client import StoreTokenStorage

    one, two = StoreTokenStorage("harbor-docs"), StoreTokenStorage("pine-tickets")
    await one.set_tokens(_token("one-old"))
    await two.set_tokens(_token("two-old"))

    async def two_removed():
        if by == "this-process":
            await two.delete_all()
        else:
            await written_elsewhere("mcp_tokens", "pine-tickets", None)

    landed = lands_before_the_first_write(monkeypatch, two_removed)
    await one.set_tokens(_token("one-new"))
    await finished(landed)

    assert (await one.get_tokens()).access_token == "one-new"
    assert await two.get_tokens() is None
