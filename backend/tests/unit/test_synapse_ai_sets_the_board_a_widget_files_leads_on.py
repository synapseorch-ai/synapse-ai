"""Synapse AI's widget cards set "File leads on" by a shared board's name, and say what its visitors may do (F1875).

The card names the board as the person does, saves its id, and says that a visitor's chat may add a lead there and
do nothing else with any board. A name that is no shared board here is said with the ones there are; `none` takes it
off.
"""
from __future__ import annotations

import pytest

from _fakes.knowledge_env import use_saved_settings
from core.chat_widgets import service, store
from core.store import boards as boards_store

from tests.unit.test_synapse_ai_makes_and_changes_website_widgets import (  # noqa: F401 — the cards' fixture
    _choices, _prepare, _press, _row, assistant_run)


@pytest.fixture
async def leads(monkeypatch):
    use_saved_settings(monkeypatch)
    from core.routes.settings import save_settings

    await save_settings({"boards_enabled": True})
    return await boards_store.create_shared_board("Leads")


async def test_a_new_widget_files_leads_on_the_board_it_names(client, seed_agent, leads):
    agent = await seed_agent(name="Front desk")
    _choices({"search_knowledge": "read_only"})
    said, [card] = await _prepare({"action": "widget_create", "name": "Enquiries", "agent": "front desk",
                                   "sites": ["https://harborpine.example.com"], "lead_board": "leads"})
    assert "error" not in said, said
    assert _row(card, "File leads on")["after"] == "Leads"
    assert "may add a lead to “Leads”, and do nothing else with any board" in card["detail"]
    await _press(client, card)
    [widget] = await store.list_widgets()
    assert widget["lead_board"] == leads.id and widget["agent_id"] == agent["id"]


async def test_a_widget_without_one_says_nothing_of_boards(client, seed_agent, leads):
    await seed_agent(name="Front desk")
    _choices({})
    _, [card] = await _prepare({"action": "widget_create", "name": "Enquiries", "agent": "front desk",
                                "sites": ["https://harborpine.example.com"]})
    assert all(r["label"] != "File leads on" for r in card["rows"]) and "board" not in card["detail"]


async def test_a_change_sets_it_and_none_takes_it_off(client, seed_agent, leads):
    agent = await seed_agent(name="Front desk")
    _choices({})
    widget = await service.create({"name": "Enquiries", "agent_id": agent["id"],
                                   "allowed_origins": ["https://harborpine.example.com"]})
    _, [card] = await _prepare({"action": "widget_update", "widget": "Enquiries", "lead_board": "Leads"})
    assert card["rows"] == [{"label": "File leads on", "before": None, "after": "Leads"}]
    await _press(client, card)
    assert (await store.get_widget(widget["id"]))["lead_board"] == leads.id
    _, [card] = await _prepare({"action": "widget_update", "widget": "Enquiries", "lead_board": "none"})
    assert card["rows"] == [{"label": "File leads on", "before": "Leads", "after": None}]
    await _press(client, card)
    assert (await store.get_widget(widget["id"]))["lead_board"] == ""


async def test_a_name_that_is_no_shared_board_is_said_with_the_ones_there_are(client, seed_agent, leads):
    await seed_agent(name="Front desk")
    _choices({})
    said, cards = await _prepare({"action": "widget_create", "name": "Enquiries", "agent": "front desk",
                                  "sites": ["https://harborpine.example.com"], "lead_board": "Sales"})
    assert cards == [] and "no shared board called “Sales”" in said["error"] and "“Leads”" in said["error"]
