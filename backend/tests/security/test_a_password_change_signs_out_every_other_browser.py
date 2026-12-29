"""Changing the password signs out every browser signed in with the old one (F1904).

A login session is a signed token that lasts 7 days, and nothing tied it to the password it was made with: a person who
changed the password because someone else had got in left that someone signed in for up to a week. A session now carries
a fingerprint of the password, as the access link's carries one of its token, and opens nothing once the stored
password is another. The browser that made the change signs itself in again with the new password.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json

import jwt
import pytest

from core import user_auth
from core.config import load_settings

SECRET = "a-test-secret-long-enough-for-hs256"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("SYNAPSE_JWT_SECRET", SECRET)
    monkeypatch.delenv("SYNAPSE_ACCESS_TOKEN", raising=False)


async def _set_login(client, *, password: str = "", username: str = "owner", on: bool = True, session: str = ""):
    return await client.post("/api/settings/login", headers={"X-Synapse-Session": session},
                             json={"login_enabled": on, "login_username": username, "login_password": password})


async def _sign_in(client, password: str, username: str = "owner") -> str:
    got = await client.post("/api/auth/login", json={"username": username, "password": password})
    assert got.status_code == 200, got.text
    return got.json()["token"]


async def _signed_in(client, session: str) -> bool:
    status = await client.get("/api/auth/status", headers={"X-Synapse-Session": session})
    return status.json()["authenticated"]


async def test_the_other_browser_is_signed_out_and_the_new_password_signs_in(client):
    assert (await _set_login(client, password="first-password")).status_code == 200
    mine, theirs = await _sign_in(client, "first-password"), await _sign_in(client, "first-password")
    assert await _signed_in(client, mine) and await _signed_in(client, theirs)

    assert (await _set_login(client, password="second-password", session=mine)).status_code == 200
    assert not await _signed_in(client, theirs)
    assert not await _signed_in(client, mine), "the settings page signs this one in again with the new password"
    again = await _sign_in(client, "second-password")
    assert await _signed_in(client, again)


async def test_the_same_password_typed_again_is_a_change_too(client):
    """A person who sets the same one again to throw others out is believed: the stored hash is a new one."""
    await _set_login(client, password="first-password")
    theirs = await _sign_in(client, "first-password")
    await _set_login(client, password="first-password", session=theirs)
    assert not await _signed_in(client, theirs)


async def test_saving_without_a_password_signs_no_one_out(client):
    await _set_login(client, password="first-password")
    session = await _sign_in(client, "first-password")
    assert (await _set_login(client, username="owner2", session=session)).status_code == 200
    assert await _signed_in(client, session)
    # Off and on again with the same password: the stored one never changed.
    await _set_login(client, on=False, session=session)
    await _set_login(client, username="owner", session=session)
    assert await _signed_in(client, session)


async def test_a_session_from_before_this_rule_signs_in_once_more(client):
    """It names no password, so it can't be told from one made with an old password."""
    await _set_login(client, password="first-password")
    old = jwt.encode({"sub": "owner", "iat": 1, "exp": 4102444800, "iss": "synapse"}, SECRET, algorithm="HS256")
    assert user_auth.session_claims(old), "ours and unexpired"
    assert not await _signed_in(client, old)


async def test_the_session_does_not_hold_the_stored_hash(client):
    await _set_login(client, password="first-password")
    session = await _sign_in(client, "first-password")
    body = session.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    stored = load_settings()["login_password_hash"]
    assert stored and stored not in json.dumps(claims)
    assert claims["pwf"] != hashlib.sha256(stored.encode()).hexdigest()[:32], "keyed, not a bare hash"


@pytest.mark.parametrize("stored", ["", None])
def test_no_stored_password_matches_no_session(stored):
    token = user_auth.create_session_token("owner", "a-hash")
    assert user_auth.verify_session_token(token, stored) is None


async def _open_stream(session: str):
    """The live notifications as a browser holds them open: the route, with the settings of the request's start bound."""
    from starlette.requests import Request

    from core import settings_runtime
    from core.routes import notifications

    request = Request({"type": "http", "method": "GET", "path": "/api/notifications/stream", "query_string": b"",
                       "headers": [(b"x-synapse-session", session.encode())]})
    await settings_runtime.bind()
    return (await notifications.stream_notifications(request, after=10**9)).body_iterator


async def test_a_stream_already_open_closes_after_the_change(client, monkeypatch):
    """The session is checked as the live notifications open, and again before anything more is sent on them."""
    from core.routes import notifications

    monkeypatch.setattr(notifications, "_KEEPALIVE_SECONDS", 0.05)
    await _set_login(client, password="first-password")
    mine, theirs = await _sign_in(client, "first-password"), await _sign_in(client, "first-password")
    stream = await _open_stream(theirs)
    assert (await anext(stream)).startswith(": keepalive")
    assert (await anext(stream)).startswith(": keepalive"), "a session that still holds keeps its stream"

    await _set_login(client, password="second-password", session=mine)
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


async def test_nothing_new_is_sent_to_a_browser_signed_out(client):
    from core.notifications import hub

    await _set_login(client, password="first-password")
    mine, theirs = await _sign_in(client, "first-password"), await _sign_in(client, "first-password")
    waiting = asyncio.ensure_future(anext(await _open_stream(theirs)))
    await asyncio.sleep(0.05)
    await _set_login(client, password="second-password", session=mine)
    hub.publish("run_completed", "A run the other browser must not hear of")
    with pytest.raises(StopAsyncIteration):
        await waiting
