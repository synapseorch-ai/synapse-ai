"""A widget's "File leads on" names one shared board here, and its chat's turns run with it (F1875).

The setting is a shared board's id, or nothing. A workflow's, a schedule's or Synapse AI's own board is another job's
work, so it is refused, and so is a board that is not here. A visitor never sees it, and a widget saved without one
keeps the version a screen read before the setting existed.
"""
from __future__ import annotations

import pytest

from _fakes.knowledge_env import use_saved_settings
from core.chat_widgets import service
from core.store import boards as store

from tests.unit.test_widget_routes import _make_widget


@pytest.fixture
async def boards_on(monkeypatch):
    use_saved_settings(monkeypatch)
    from core.routes.settings import save_settings
    await save_settings({"boards_enabled": True})


@pytest.fixture
async def leads(boards_on):
    return await store.create_shared_board("Leads")


class TestTheSetting:
    async def test_a_shared_board_is_kept_and_never_shown_to_a_visitor(self, client, seed_agent, leads):
        agent = await seed_agent()
        widget = await _make_widget(client, agent["id"], lead_board=leads.id)
        assert widget["lead_board"] == leads.id
        session = await client.post("/api/widget/session",
                                    json={"public_key": widget["public_key"], "origin": "https://acme.com"})
        assert "lead_board" not in session.json()["widget"] and leads.id not in session.text

    async def test_none_by_default(self, client, seed_agent):
        agent = await seed_agent()
        assert (await _make_widget(client, agent["id"]))["lead_board"] == ""

    @pytest.mark.parametrize("which", ["gone", "workflow"])
    async def test_a_board_not_shared_here_is_refused(self, client, seed_agent, boards_on, which):
        board_id = ("board_gone" if which == "gone"
                    else (await store.get_or_create_scoped_board("workflow", "wf_x")).id)
        agent = await seed_agent()
        response = await client.post("/api/widgets", json={"name": "Support", "agent_id": agent["id"],
                                                           "allowed_origins": ["https://acme.com"],
                                                           "lead_board": board_id})
        assert response.status_code == 422 and "File leads on" in response.text, response.text

    async def test_a_cards_change_sets_and_clears_it_and_refuses_another_kind(self, client, seed_agent, leads):
        agent = await seed_agent()
        widget = await _make_widget(client, agent["id"])
        assert (await service.update(widget["id"], {"lead_board": leads.id}))["lead_board"] == leads.id
        assert (await service.update(widget["id"], {"lead_board": ""}))["lead_board"] == ""
        own = await store.get_or_create_scoped_board("schedule", "sch_x")
        with pytest.raises(service.WidgetRefused):
            await service.update(widget["id"], {"lead_board": own.id})

    def test_a_widget_without_one_keeps_its_version(self):
        widget = {"name": "Support", "agent_id": "agent_desk", "visitor_tools": []}
        assert service.version(widget) == service.version({**widget, "lead_board": ""})
        assert service.version(widget) != service.version({**widget, "lead_board": "board_1"})


async def test_the_chat_runs_with_the_widgets_lead_board_and_id(client, seed_agent, leads, monkeypatch):
    from core import visitor
    from core.routes import chat as chat_routes

    seen = []

    async def fake_stream(request, _server, resume_state=None, *, expand_mentions=False):
        seen.append(visitor.current())
        yield 'data: {"type": "final", "response": "ok"}\n\n'

    monkeypatch.setattr(chat_routes, "_event_stream", fake_stream)
    agent = await seed_agent()
    widget = await _make_widget(client, agent["id"], lead_board=leads.id)
    token = (await client.post("/api/widget/session",
                               json={"public_key": widget["public_key"], "origin": "https://acme.com"})).json()["token"]
    response = await client.post("/api/widget/chat", json={"message": "hi"}, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200, response.text
    assert seen == [visitor.VisitorScope("widget", frozenset(), lead_board=leads.id, origin=widget["id"])]
