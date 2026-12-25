"""A website visitor's turn may file a lead on one board its owner named, add-only, and nothing else (F1875).

A visitor's turn has no board (C4): the workspace's shared work is not a stranger's to read or change. A lead desk
needs the chat to save a visitor's details for the team, so a widget may name one shared board, "File leads on".
A visitor's turn on it gets that board alone, at add, with `board_add` the only board tool: no digest, no list, no
read. What it adds is always a task, marked as written from content nobody in the workspace typed (F279) and as a
visitor's, capped at 3 a conversation and 100 a day for the widget. The visitor is told "Saved for the team", never
the board's name or a card's id. The ticked tool list still never grants a board tool.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from _fakes.knowledge_env import use_saved_settings
from core.boards import TOOL_NAMES
from core.boards import resolve, tools
from core.store import boards as store
from core.visitor import VisitorScope

PERSON = store.Actor(person="u1")


@pytest.fixture(autouse=True)
async def _store_ready():
    from core.store import get_store
    await get_store()


@pytest.fixture
async def boards_on(monkeypatch):
    use_saved_settings(monkeypatch)
    from core.routes.settings import save_settings
    await save_settings({"boards_enabled": True})


@pytest.fixture
async def leads(boards_on):
    board = await store.create_shared_board("Leads")
    # The desk agent works the board for the team; a visitor's turn on the same agent must not.
    await store.set_access(board.id, [("agent", "agent_desk", "work")])
    await store.add_card(board.id, title="Call back the Harbor & Pine boiler lead", body="Private notes", by=PERSON)
    return board


def _visitor(board_id: str | None = None, origin: str = "wid_shop") -> VisitorScope:
    return VisitorScope("widget", frozenset({"search_knowledge"}), lead_board=board_id, origin=origin)


async def _turn(visitor: VisitorScope | None, *, session: str = "sess_1") -> resolve.TurnBoards | None:
    return await resolve.turn_boards(
        agent={"id": "agent_desk", "name": "Desk"}, agent_id="agent_desk", source="widget", run_id=None,
        session_id=session, board_scope=None, settings={"boards_enabled": True}, tools_override=None,
        persist_turn=True, visitor=visitor)


async def _add(turn, **args) -> tools.Outcome:
    return await tools.run_tool("board_add", {"title": "Lead: a visitor", **args}, turn, tainted=False)


async def _visitors_cards(board_id: str) -> list[store.Card]:
    return [c for c in await store.list_cards([board_id], statuses=("open", "claimed", "done"))
            if not c.by_person]


class TestTheScope:
    def test_a_lead_board_and_its_origin_ride_the_fleets_dict_both_ways(self):
        back = VisitorScope.from_dict(_visitor("board_1").to_dict())
        assert back.lead_board == "board_1" and back.origin == "wid_shop"

    def test_none_is_written_when_there_is_none(self):
        assert "lead_board" not in VisitorScope("widget").to_dict()

    @pytest.mark.parametrize("value", [5, "", "  ", "x" * 300, ["board_1"], {"id": "board_1"}])
    def test_a_malformed_lead_board_is_no_board(self, value):
        assert VisitorScope.from_dict({"surface": "widget", "lead_board": value}).lead_board is None

    def test_board_add_is_allowed_only_with_a_lead_board(self):
        assert not VisitorScope("widget").allows("board_add")
        assert _visitor("board_1").allows("board_add")
        for name in set(TOOL_NAMES) - {"board_add"}:
            assert not _visitor("board_1").allows(name), name

    def test_a_ticked_board_tool_still_grants_nothing(self):
        scope = VisitorScope.from_dict({"surface": "widget", "tools": ["board_add", "board_list"]})
        assert scope.tools == frozenset() and not scope.allows("board_add")


class TestTheTurn:
    async def test_without_a_lead_board_a_visitor_has_no_board(self, leads):
        assert await _turn(_visitor(None)) is None

    async def test_with_one_it_is_the_only_board_add_only_whatever_the_agent_may_do(self, leads):
        turn = await _turn(_visitor(leads.id))
        assert [(b.board_id, b.access, b.own) for b in turn.boards] == [(leads.id, "add", False)]
        assert [t.name for t in tools.build_tools(turn)] == ["board_add"]

    async def test_a_board_not_here_or_not_shared_is_no_board(self, boards_on):
        own = await store.get_or_create_scoped_board("workflow", "wf_x")
        assert await _turn(_visitor("board_gone")) is None
        assert await _turn(_visitor(own.id)) is None

    async def test_no_digest_shows_the_boards_cards_or_name_only_how_to_save(self, leads):
        turn = await _turn(_visitor(leads.id))
        text = (await tools.digest(turn)).text
        assert "Harbor & Pine" not in text and "Leads" not in text and "board_add" in text, text

    async def test_the_label_never_names_the_board(self, leads):
        turn = await _turn(_visitor(leads.id))
        assert "Leads" not in turn.boards[0].label

    async def test_a_members_turn_is_as_it_was(self, leads):
        turn = await _turn(None)
        assert [(b.board_id, b.access) for b in turn.boards] == [(leads.id, "work")]


class TestTheAdd:
    async def test_it_is_a_task_marked_a_visitors_and_the_visitor_hears_only_saved(self, leads):
        turn = await _turn(_visitor(leads.id))
        out = await _add(turn, kind="note", body="Name: Ana\nEmail: ana@example.com", board="Some other board")
        assert out.observation == "Saved for the team." and "card_" not in out.preview
        [card] = await _visitors_cards(leads.id)
        assert card.kind == "task" and card.tainted, card
        assert card.created_by.get("source") == "visitor:wid_shop" and card.created_by.get("session") == "sess_1"

    async def test_a_list_or_read_is_refused(self, leads):
        turn = await _turn(_visitor(leads.id))
        for name, args in (("board_list", {}), ("board_read", {"card_id": "card_x"})):
            out = await tools.run_tool(name, args, turn, tainted=False)
            assert "Harbor & Pine" not in out.observation and "Private notes" not in out.observation

    async def test_the_same_key_again_is_saved_once_and_said_the_same(self, leads):
        turn = await _turn(_visitor(leads.id))
        assert (await _add(turn, key="lead-ana")).observation == "Saved for the team."
        assert (await _add(turn, key="lead-ana")).observation == "Saved for the team."
        assert len(await _visitors_cards(leads.id)) == 1

    async def test_the_fourth_in_a_conversation_is_refused_plainly(self, leads):
        turn = await _turn(_visitor(leads.id))
        for i in range(3):
            assert (await _add(turn, title=f"Lead {i}")).observation == "Saved for the team."
        out = await _add(turn, title="Lead 3")
        assert "already" in out.observation and "Leads" not in out.observation and "card_" not in out.observation
        assert len(await _visitors_cards(leads.id)) == 3
        other = await _turn(_visitor(leads.id), session="sess_2")
        assert (await _add(other, title="Another visitor")).observation == "Saved for the team."

    async def test_the_101st_in_a_day_for_the_widget_is_refused(self, leads):
        for i in range(100):
            await store.add_card(leads.id, title=f"Lead {i}", tainted=True,
                                 by=store.Actor(agent="agent_desk", session=f"s{i}", source="visitor:wid_shop"))
        out = await _add(await _turn(_visitor(leads.id), session="sess_new"))
        assert "Saved for the team." != out.observation and "card_" not in out.observation
        other_widget = await _turn(_visitor(leads.id, origin="wid_other"), session="sess_new2")
        assert (await _add(other_widget)).observation == "Saved for the team.", "each widget has its own day"

    async def test_a_day_counts_only_the_last_day(self, leads):
        since = store._now() - timedelta(days=1)
        assert await store.visitor_cards_since(leads.id, "visitor:wid_shop", since) == []


class TestTheEngine:
    async def _visitor_turn(self, fake_llm, scope, script):
        import types

        from _fakes import seed as S
        from core import visitor
        from core.react_engine import run_agent_step

        agent = S.make_agent(id="agent_desk", tools=[], skip_default_tools=True, max_turns=4)
        fake_llm.script(script)
        server = types.SimpleNamespace(agent_sessions={}, memory_store=None, tool_router={})
        with visitor.scope(scope):
            return [ev async for ev in run_agent_step(message="Please call me back", agent_id="agent_desk",
                                                      session_id="s_visitor", server_module=server,
                                                      agent_override=agent, max_turns=4)]

    async def test_a_visitors_turn_is_offered_board_add_alone_and_its_call_saves_the_lead(self, leads, fake_llm):
        from _fakes.fake_llm import tool_call

        await self._visitor_turn(fake_llm, _visitor(leads.id), [
            tool_call("board_add", title="Lead: Ana, a boiler service", body="Email: ana@example.com"), "Saved."])
        offered = {t["function"]["name"] for t in (fake_llm.calls[0].get("tools") or [])}
        assert offered & set(TOOL_NAMES) == {"board_add"}, offered
        assert "Leads" not in str(fake_llm.calls[0]["prompt_msg"]) + str(fake_llm.calls[0]["volatile_tail"])
        [card] = await _visitors_cards(leads.id)
        assert card.title == "Lead: Ana, a boiler service" and card.tainted and card.kind == "task"
        assert "Saved for the team." in str(fake_llm.calls[-1]["prompt_msg"])

    async def test_without_a_lead_board_no_board_tool_is_offered_or_run(self, leads, fake_llm):
        from _fakes.fake_llm import tool_call

        await self._visitor_turn(fake_llm, _visitor(None), [tool_call("board_add", title="Lead: Ana"), "Done."])
        offered = {t["function"]["name"] for t in (fake_llm.calls[0].get("tools") or [])}
        assert not offered & set(TOOL_NAMES), offered
        assert await _visitors_cards(leads.id) == []
