"""A widget's logo is kept by every save but the logo's own (F1846).

The logo has a door of its own (the screen's upload and remove, a card's `set_widget_logo`); the Widgets tab's save
sends the form, which has no logo. Filled in as blank, every save took the logo off: Save changes after an upload lost
it, and a tab read before another set one blanked it when it saved. A save keeps the logo that is stored, and the
logo's door writes the logo alone, in the same locked step as its read, so it never puts back a field a tab saved in
the meantime.
"""
from __future__ import annotations

import pytest

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6300010000000500010d0a2db40000000049454e44ae426082"
)
SITE = "https://harborpine.example.com"


def _read(version: str | None) -> dict:
    return {"If-Match": f'"{version or "unversioned"}"'}


async def _made(client, seed_agent) -> dict:
    agent = await seed_agent()
    response = await client.post("/api/widgets", json={"name": "Harbor & Pine help", "agent_id": agent["id"],
                                                       "allowed_origins": [SITE]})
    assert response.status_code == 200, response.text
    return response.json()


async def _listed(client, widget_id: str) -> dict:
    rows = (await client.get("/api/widgets")).json()
    return next(w for w in rows if w["id"] == widget_id)


async def _uploaded(client, widget_id: str) -> str:
    response = await client.post(f"/api/widgets/{widget_id}/logo", files={"file": ("logo.png", PNG, "image/png")})
    assert response.status_code == 200, response.text
    assert response.json()["logo"].startswith("data:image/png;base64,")
    return response.json()["logo"]


async def _what_a_visitor_is_shown(client, widget: dict) -> str:
    session = await client.post("/api/widget/session", json={"public_key": widget["public_key"], "origin": SITE})
    assert session.status_code == 200, session.text
    return session.json()["widget"]["logo"]


async def test_save_changes_after_a_logo_keeps_it(client, seed_agent):
    made = await _made(client, seed_agent)
    logo = await _uploaded(client, made["id"])
    page = await _listed(client, made["id"])

    saved = await client.put(f"/api/widgets/{made['id']}", json={**page, "title": "Ask us"},
                             headers=_read(page.get("version")))
    assert saved.status_code == 200, saved.text
    assert saved.json()["logo"] == logo
    after = await _listed(client, made["id"])
    assert after["logo"] == logo and after["title"] == "Ask us"
    assert await _what_a_visitor_is_shown(client, after) == logo


@pytest.mark.parametrize("and_the_form", [False, True], ids=["the-logo-only", "the-logo-and-the-form"])
async def test_a_tab_read_before_another_set_the_logo_never_blanks_it(client, seed_agent, and_the_form):
    """Tab A read the widget with no logo; tab B then set one (and, in the second case, saved the form too). A's save
    is taken or refused as its version says, and the logo is there afterwards either way."""
    made = await _made(client, seed_agent)
    tab_a = await _listed(client, made["id"])

    tab_b = await _listed(client, made["id"])
    if and_the_form:
        b_saved = await client.put(f"/api/widgets/{made['id']}", json={**tab_b, "greeting": "Hello from the harbour"},
                                   headers=_read(tab_b.get("version")))
        assert b_saved.status_code == 200, b_saved.text
    logo = await _uploaded(client, made["id"])

    a_saved = await client.put(f"/api/widgets/{made['id']}", json={**tab_a, "title": "Ask us"},
                               headers=_read(tab_a.get("version")))
    assert a_saved.status_code == (409 if and_the_form else 200), a_saved.text
    after = await _listed(client, made["id"])
    assert after["logo"] == logo
    assert await _what_a_visitor_is_shown(client, after) == logo


@pytest.mark.parametrize("act", ["set", "remove"])
async def test_the_logos_own_door_keeps_what_a_tab_saved_after_its_read(client, seed_agent, monkeypatch, act):
    """A logo written with the whole widget as read before it put back a tab's save that landed in between: a widget
    switched off came back on, with its old sites. The tab's save lands here right after the logo's door reads the
    widget; a door that reads nothing before its write leaves no such gap, and the tab saves after it."""
    from core.chat_widgets import service, store

    made = await _made(client, seed_agent)
    if act == "remove":
        await _uploaded(client, made["id"])
    page = await _listed(client, made["id"])
    read = store.get_widget
    landed: list[int] = []

    async def a_tab_saves() -> None:
        landed.append(1)
        off_with_new_sites = {**page, "enabled": False, "allowed_origins": ["https://shop.harborpine.example.com"]}
        off = await client.put(f"/api/widgets/{made['id']}", json=off_with_new_sites, headers=_read(page.get("version")))
        assert off.status_code == 200, off.text

    async def read_then_a_tab_saves(widget_id: str):
        widget = await read(widget_id)
        if not landed:
            await a_tab_saves()
        return widget

    monkeypatch.setattr(store, "get_widget", read_then_a_tab_saves)
    if act == "set":
        await service.set_logo(made["id"], PNG)
    else:
        await service.remove_logo(made["id"])
    if not landed:
        await a_tab_saves()

    after = await _listed(client, made["id"])
    assert after["enabled"] is False
    assert after["allowed_origins"] == ["https://shop.harborpine.example.com"]
    assert after["logo"].startswith("data:image/png") if act == "set" else after["logo"] == ""


async def test_a_logo_on_a_widget_that_is_gone_is_refused(client, seed_agent):
    from core.chat_widgets import service

    made = await _made(client, seed_agent)
    assert (await client.delete(f"/api/widgets/{made['id']}")).status_code in (200, 204)
    for act in (service.set_logo(made["id"], PNG), service.remove_logo(made["id"])):
        with pytest.raises(service.WidgetRefused) as refused:
            await act
        assert refused.value.status == 404
    assert all(w["id"] != made["id"] for w in (await client.get("/api/widgets")).json())
