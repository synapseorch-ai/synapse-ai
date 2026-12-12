"""A Widgets save from a copy of the screen that is out of date is refused, never written over newer data (F1842).

The Widgets tab's save sends the whole widget: its name, agent, sites, look, daily cap, visitor tools and whether it is
on. A second tab, or a page the browser brought back, holds what was true when it was read, so its save switched a
widget switched off since back on, with the sites it had before, and put back every field changed since.

Each widget is read with a `version` (a hash of what the save writes, as stored), and every write answers with the
new one. The tab sends the version it read as `If-Match`; one that is not the stored version is 409
`{"message", "version"}` and writes nothing. A save that sends none (Synapse AI's cards, MCP, a script) is as before.
The logo and the key have routes of their own that the save never writes, so changing them leaves the version as it
was.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

FRONTEND = Path(__file__).resolve().parents[3] / "frontend" / "src"

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6300010000000500010d0a2db40000000049454e44ae426082"
)


def _body(widget: dict, **changes: Any) -> dict:
    """What the tab's save sends: the widget as it holds it, with `changes` over it."""
    return {**widget, **changes}


def _read(version: str | None) -> dict:
    """The header the tab sends for the copy it read (a copy read before versions were given still says it read one)."""
    return {"If-Match": f'"{version or "unversioned"}"'}


async def _made(client, seed_agent, agent: dict | None = None, **extra) -> dict:
    agent = agent or await seed_agent()
    body = {"name": "Harbor & Pine help", "agent_id": agent["id"], "allowed_origins": ["https://harborpine.example.com"]}
    response = await client.post("/api/widgets", json={**body, **extra})
    assert response.status_code == 200, response.text
    return response.json()


async def _listed(client, widget_id: str) -> dict:
    rows = (await client.get("/api/widgets")).json()
    return next(w for w in rows if w["id"] == widget_id)


async def test_a_read_and_every_write_carry_the_version(client, seed_agent):
    made = await _made(client, seed_agent)
    assert isinstance(made.get("version"), str) and len(made["version"]) == 16
    page = await _listed(client, made["id"])
    assert page["version"] == made["version"]

    saved = await client.put(f"/api/widgets/{made['id']}", json=_body(page, title="Ask us"), headers=_read(page.get("version")))
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] != page["version"]
    assert (await _listed(client, made["id"]))["version"] == saved.json()["version"]


async def test_a_stale_save_is_refused_and_the_widget_stays_off_with_its_new_sites(client, seed_agent):
    made = await _made(client, seed_agent)
    page = await _listed(client, made["id"])

    # Switched off, with its sites changed, from one tab.
    off = await client.put(
        f"/api/widgets/{made['id']}",
        json=_body(page, enabled=False, allowed_origins=["https://shop.harborpine.example.com"]),
        headers=_read(page.get("version")),
    )
    assert off.status_code == 200, off.text

    # The other tab, read before that, renames it: it would send `enabled` and the old sites back.
    stale = await client.put(f"/api/widgets/{made['id']}", json=_body(page, name="Help"), headers=_read(page.get("version")))
    assert stale.status_code == 409, stale.text
    detail = stale.json()["detail"]
    assert detail["version"] == off.json()["version"]
    assert detail["message"].startswith("This widget was changed since you read it, so nothing was saved.")

    now = await _listed(client, made["id"])
    assert now["enabled"] is False
    assert now["allowed_origins"] == ["https://shop.harborpine.example.com"]
    assert now["name"] == page["name"]

    # Read again, the same rename saves, and the widget stays off.
    again = await client.put(f"/api/widgets/{made['id']}", json=_body(now, name="Help"), headers=_read(now.get("version")))
    assert again.status_code == 200, again.text
    assert again.json()["name"] == "Help" and again.json()["enabled"] is False


async def test_a_save_that_names_no_version_is_as_before(client, seed_agent):
    """Synapse AI's cards, MCP and scripts send none: they read what is stored themselves, or own what they send."""
    made = await _made(client, seed_agent)
    page = await _listed(client, made["id"])
    first = await client.put(f"/api/widgets/{made['id']}", json=_body(page, title="One"))
    assert first.status_code == 200, first.text
    second = await client.put(f"/api/widgets/{made['id']}", json=_body(page, title="Two"))
    assert second.status_code == 200, second.text
    assert second.json()["title"] == "Two"


async def test_a_logo_or_a_new_key_leaves_the_version_as_it_was(client, seed_agent):
    """The save never writes them, so a save made after them on the same screen is not refused."""
    made = await _made(client, seed_agent)
    page = await _listed(client, made["id"])

    logo = await client.post(f"/api/widgets/{made['id']}/logo", files={"file": ("logo.png", PNG, "image/png")})
    assert logo.status_code == 200, logo.text
    rotated = await client.post(f"/api/widgets/{made['id']}/rotate-key")
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["version"] == page["version"]
    assert (await _listed(client, made["id"]))["version"] == page["version"]

    saved = await client.put(f"/api/widgets/{made['id']}", json=_body(page, greeting="Hi", logo=""),
                             headers=_read(page.get("version")))
    assert saved.status_code == 200, saved.text
    assert saved.json()["public_key"] == rotated.json()["public_key"]
    # Not even a save that names a blank logo takes it off: only the logo's own door does (F1846).
    assert saved.json()["logo"] == logo.json()["logo"]
    assert (await _listed(client, made["id"]))["logo"] == logo.json()["logo"]


async def test_two_saves_naming_one_version_at_once_write_one(client, seed_agent):
    """The check and the write are one step: two saves from the same copy can't both pass it."""
    made = await _made(client, seed_agent)
    page = await _listed(client, made["id"])
    first, second = await asyncio.gather(
        client.put(f"/api/widgets/{made['id']}", json=_body(page, title="From one"), headers=_read(page.get("version"))),
        client.put(f"/api/widgets/{made['id']}", json=_body(page, title="From two"), headers=_read(page.get("version"))),
    )
    assert sorted([first.status_code, second.status_code]) == [200, 409], (first.text, second.text)
    won = first if first.status_code == 200 else second
    assert (await _listed(client, made["id"]))["title"] == won.json()["title"]


async def test_a_save_of_a_widget_deleted_since_is_not_brought_back(client, seed_agent):
    made = await _made(client, seed_agent)
    page = await _listed(client, made["id"])
    assert (await client.delete(f"/api/widgets/{made['id']}")).status_code == 200
    gone = await client.put(f"/api/widgets/{made['id']}", json=_body(page, name="Help"), headers=_read(page.get("version")))
    assert gone.status_code == 404, gone.text
    assert all(w["id"] != made["id"] for w in (await client.get("/api/widgets")).json())


async def test_saving_one_widget_never_puts_back_another(client, seed_agent, monkeypatch):
    """Each widget is written on its own: a save of one does not write the others as it last read them.

    The first whole-list write (if the store still makes one) is held until `two` has been switched off, so a save of
    `one` that wrote every widget as it read them would switch `two` back on."""
    agent = await seed_agent()
    one = await _made(client, seed_agent, agent)
    two = await _made(client, seed_agent, agent, name="Harbor & Pine shop")
    from core.chat_widgets import store

    real_save = getattr(store, "_save_raw", None)
    gate, reached = asyncio.Event(), asyncio.Event()

    async def held_save(data):
        if any(w.get("title") == "One's title" for w in data):
            reached.set()
            await gate.wait()
        await real_save(data)

    if real_save is not None:
        monkeypatch.setattr(store, "_save_raw", held_save)
    pending = asyncio.create_task(client.put(f"/api/widgets/{one['id']}", json=_body(one, title="One's title")))
    # `one`'s save is either held at its whole-list write or already done (a store that writes one widget at a time).
    await asyncio.wait({pending, asyncio.create_task(reached.wait())}, timeout=10,
                       return_when=asyncio.FIRST_COMPLETED)
    off = await client.put(f"/api/widgets/{two['id']}", json=_body(two, enabled=False))
    assert off.status_code == 200, off.text
    gate.set()
    done = await pending
    assert done.status_code == 200, done.text
    assert (await _listed(client, two["id"]))["enabled"] is False
    assert (await _listed(client, one["id"]))["title"] == "One's title"


def test_the_version_is_of_every_field_the_save_writes():
    """A field added to the save but not to the version would be put back by a stale save, unrefused."""
    from core.chat_widgets import service
    from core.routes.widget import WidgetBody

    assert set(service.FIELDS) == set(WidgetBody.model_fields)


def test_a_whole_number_reads_the_same_version_however_it_was_stored():
    """Postgres keeps a JSON number as numeric and gives 1e16 back as an int: the version must not change with it."""
    from core.chat_widgets import service

    widget = {"name": "Harbor & Pine help", "daily_message_cap": 500, "allowed_origins": [], "visitor_tools": []}
    assert service.version(widget) == service.version({**widget, "daily_message_cap": 500.0})
    assert service.version({**widget, "daily_message_cap": 1e16}) == service.version(
        {**widget, "daily_message_cap": 10_000_000_000_000_000})
    assert service.version(widget) != service.version({**widget, "daily_message_cap": 501})


async def test_a_card_change_in_between_makes_the_copy_stale(client, seed_agent):
    """Synapse AI's card switches the widget off while the tab is open: the tab's copy is then out of date."""
    from core.chat_widgets import service

    made = await _made(client, seed_agent)
    page = await _listed(client, made["id"])
    await service.update(made["id"], {"enabled": False})
    stale = await client.put(f"/api/widgets/{made['id']}", json=_body(page, name="Help"), headers=_read(page.get("version")))
    assert stale.status_code == 409, stale.text
    assert (await _listed(client, made["id"]))["enabled"] is False


def test_the_widgets_tab_names_the_copy_it_read_and_takes_one_save_at_a_time():
    """The tab sends the version it read, says a refusal for being out of date, and sends one save at a time."""
    src = (FRONTEND / "components" / "settings" / "WidgetsTab.tsx").read_text()
    save = src[src.index("const save = async"):src.index("const uploadLogo = async")]
    assert "ifMatchVersion(selected)" in save
    assert "isStaleSave(response.status, detail)" in save and "STALE_WIDGET" in save
    assert re.search(r"if \(!selected \|\| saving\.current\) return;", save)
    assert re.search(r"finally \{[^}]*saving\.current = false", save)
    buttons = re.findall(r"<Button[^>]*onClick=\{\(\) => save\([^)]*\)\}[^>]*>", src)
    assert len(buttons) == 2 and all("disabled={saveBusy}" in b for b in buttons), buttons


def test_the_store_takes_its_writes_one_at_a_time_on_any_event_loop(monkeypatch):
    """An asyncio lock belongs to the event loop that first waits on it, so one lock made at import served the first
    loop and refused every later one ("is bound to a different event loop"): a second `asyncio.run` in a script, a
    worker's loop, the next test's. Two writes wait on each other on each of two loops here, and all four are written."""
    from core.chat_widgets import store
    from core.store import collections

    written: list[str] = []

    async def no_such_row(name, key, mutate):
        await asyncio.sleep(0)  # the other write reaches the lock meanwhile and waits on it
        return None

    async def put(name, key, item):
        await asyncio.sleep(0)
        written.append(item["name"])

    monkeypatch.setattr(collections, "update_item", no_such_row)
    monkeypatch.setattr(collections, "put_item", put)

    async def two_at_once(loop_name: str) -> None:
        await asyncio.gather(*(
            store.save_widget({"id": f"wgt_{loop_name}{n}", "name": f"{loop_name}{n}", "agent_id": "agent_desk"})
            for n in range(2)
        ))

    asyncio.run(two_at_once("first"))
    asyncio.run(two_at_once("second"))
    assert sorted(written) == ["first0", "first1", "second0", "second1"]


async def test_a_card_change_keeps_what_a_tab_saved_after_the_card_read(client, seed_agent, monkeypatch):
    """A card (Synapse AI, MCP) changes the fields it names and keeps the rest as stored. Merged over the widget as read
    before the write, it put back a tab's save that landed in between: a widget switched off came back on, with its old
    sites. The tab's save lands here right after the card's read, as two requests at once can."""
    from core.chat_widgets import service, store

    made = await _made(client, seed_agent)
    page = await _listed(client, made["id"])
    read = store.get_widget
    landed: list[int] = []

    async def read_then_a_tab_saves(widget_id: str):
        widget = await read(widget_id)
        if not landed:
            landed.append(1)
            off = await client.put(
                f"/api/widgets/{widget_id}",
                json=_body(page, enabled=False, allowed_origins=["https://shop.harborpine.example.com"]),
                headers=_read(page.get("version")),
            )
            assert off.status_code == 200, off.text
        return widget

    monkeypatch.setattr(store, "get_widget", read_then_a_tab_saves)
    await service.update(made["id"], {"greeting": "Ask Harbor & Pine anything"})

    after = await _listed(client, made["id"])
    assert landed, "the tab's save never landed between the card's read and its write"
    assert after["enabled"] is False
    assert after["allowed_origins"] == ["https://shop.harborpine.example.com"]
    assert after["greeting"] == "Ask Harbor & Pine anything"
