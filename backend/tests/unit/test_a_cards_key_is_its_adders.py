"""A card's key is its adder's own: another agent's card about the same order never swallows a new task (F1764).

Two agents added different tasks about one order to a shared board, both keyed by the order number. The second add
answered "Already on the shared board … not added again". The board was add-only for that agent, so it could not read
the card, took the task as done, and told the customer the courier was being chased; nobody chased. A key now matches
only cards the same adder added: an agent by its id (whatever its name, in a chat, a workflow's step, a schedule's
firing or a team), a person by the name their writes carry. A repeat by the same adder is still refused, now saying
it is theirs. The constraint the store keeps on keys is unchanged: the adder's scope is held inside the stored key and
never shown or accepted; every reader gets the key as it was written. Cards keyed before keep stopping their own
adder's repeats; nothing is rewritten, lost or doubled. Synapse AI's own `turn:` keys are as they were.
"""
from __future__ import annotations

import asyncio

import pytest
from _fakes.fake_llm import tool_call

from core.store import boards as store
from tests.unit.test_boards_engine import PERSON, _agent, _observations, _shared, _turn  # noqa: F401
from tests.unit.test_boards_engine import _store_ready, boards_on  # noqa: F401 — fixtures

ORDER = "HP-20511"
ONBOARDING = store.Actor(agent="onboarding", agent_name="Onboarding team", source="schedule")


async def _deliveries():
    return await _shared("Deliveries", ("agent", "onboarding", "work"), ("agent", "support", "add"))


async def _cards(board):
    return await store.list_cards([board.id])


class TestTheScene:
    async def test_two_agents_one_order_two_tasks_both_cards_exist(self, boards_on, fake_llm):
        board = await _deliveries()
        first, added = await store.add_card(board.id, title="First delivery · Tue · Vellamar Studio", key=ORDER,
                                            by=ONBOARDING)
        assert added
        await _turn(fake_llm, [tool_call("board_add", board="Deliveries", key=ORDER,
                                         title="Chase the courier for HP-20511 (client meeting at 11)"), "done"],
                    _agent(id="support"))
        said = _observations(fake_llm, 1)
        assert said.startswith("Added ") or "Added card_" in said, said
        cards = await _cards(board)
        assert sorted(c.title for c in cards) == ["Chase the courier for HP-20511 (client meeting at 11)",
                                                  "First delivery · Tue · Vellamar Studio"]
        assert {c.key for c in cards} == {ORDER}, "each shows its key as written"

    async def test_the_same_agents_reworded_repeat_is_refused_as_its_own(self, boards_on, fake_llm):
        board = await _deliveries()
        await _turn(fake_llm, [tool_call("board_add", board="Deliveries", key=ORDER,
                                         title="Chase the courier for HP-20511 (meeting at 11)"),
                               tool_call("board_add", board="Deliveries", key=ORDER,
                                         title="Chase the courier for HP-20511 (client meeting at 11)"), "done"],
                    _agent(id="support"))
        said = _observations(fake_llm, 2)
        assert "You added this before: it is on the shared board 'Deliveries' as card_" in said, said
        assert "(open). Not added again." in said, said
        assert [c.title for c in await _cards(board)] == ["Chase the courier for HP-20511 (meeting at 11)"]

    async def test_on_a_board_it_works_the_repeat_shows_its_own_card(self, boards_on, fake_llm):
        await _turn(fake_llm, [tool_call("board_add", title="Login times out", key="BUG-12"),
                               tool_call("board_add", title="Login times out again", key="BUG-12"), "done"],
                    _agent(id="intake"), source="orchestration", run_id="run_today",
                    board_scope={"kind": "workflow", "id": "wf_bugs", "holder": "run_today/fix"})
        said = _observations(fake_llm, 2)
        assert "returned:\nYou added this before, not added again:" in said, said
        assert "Read it with board_read." in said


class TestWhoTheAdderIs:
    async def test_a_person_and_an_agent_with_one_key_are_two_cards(self):
        board = await _deliveries()
        _, person_added = await store.add_card(board.id, title="Call Marta", key=ORDER, by=PERSON)
        _, agent_added = await store.add_card(board.id, title="Chase the courier", key=ORDER, by=ONBOARDING)
        assert person_added and agent_added
        again, added = await store.add_card(board.id, title="Call Marta back", key=ORDER, by=PERSON)
        assert not added and again.title == "Call Marta", "the person's own repeat"

    async def test_a_renamed_agent_keeps_its_cards(self):
        board = await _deliveries()
        await store.add_card(board.id, title="Chase the courier", key=ORDER, by=ONBOARDING)
        renamed = store.Actor(agent="onboarding", agent_name="Welcome desk", source="schedule")
        _, added = await store.add_card(board.id, title="Chase the courier", key=ORDER, by=renamed)
        assert not added, "its id, not its name"

    async def test_synapse_ais_turn_keys_are_as_they_were(self):
        from sqlalchemy import select

        from core.store import session
        from core.store.models import BoardCardDB

        board = await store.get_or_create_scoped_board("workflow", "wf_turns")
        actor = store.Actor(agent="agent_native_builder", agent_name="Synapse AI", source="synapse_ai")
        card, _ = await store.add_card(board.id, title="A turn", key="turn:t1", kind="note", by=actor)
        async with session() as s:
            raw = (await s.execute(select(BoardCardDB.key).where(BoardCardDB.id == card.id))).scalar_one()
            found = (await s.execute(select(BoardCardDB.id).where(BoardCardDB.key.like("turn:%")))).scalars().all()
        assert raw == "turn:t1" and card.id in found


class TestCardsKeyedBefore:
    async def test_its_own_repeat_is_refused_and_another_adder_adds(self, monkeypatch):
        board = await _deliveries()
        support = store.Actor(agent="support", agent_name="Support desk", source="schedule")
        with monkeypatch.context() as before:  # written before the adder was kept in the key
            before.setattr(store, "_scope_of", lambda by: None)
            old, _ = await store.add_card(board.id, title="Chase the courier for HP-20511", key=ORDER, by=support)
        again, added = await store.add_card(board.id, title="Chase the courier again", key=ORDER, by=support)
        assert not added and again.id == old.id
        _, other = await store.add_card(board.id, title="First delivery", key=ORDER, by=ONBOARDING)
        assert other
        cards = await _cards(board)
        assert len(cards) == 2 and (await store.get_card(old.id)).key == ORDER


class TestTheKeyAsWritten:
    @pytest.mark.parametrize("key", ["order 12/34 — café ✓", "HP-20511 / chase courier", "x" * 200])
    async def test_an_odd_key_stores_and_reads_back_as_written(self, key):
        board = await _deliveries()
        card, _ = await store.add_card(board.id, title="Chase", key=key, by=ONBOARDING)
        assert card.key == key and (await store.get_card(card.id)).key == key
        assert card.to_dict()["key"] == key

    async def test_a_key_past_the_limit_is_refused_in_words_that_say_it(self):
        board = await _deliveries()
        with pytest.raises(store.BadValue, match="at most 200 characters"):
            await store.add_card(board.id, title="Chase", key="x" * 255, by=ONBOARDING)

    async def test_the_separator_is_refused(self):
        board = await _deliveries()
        with pytest.raises(store.BadValue, match="key"):
            await store.add_card(board.id, title="Chase", key="HP-20511\x1fchase", by=ONBOARDING)

    async def test_search_finds_it_by_what_was_written_and_history_shows_it_so(self):
        board = await _deliveries()
        card, _ = await store.add_card(board.id, title="Chase the courier", key=ORDER, by=ONBOARDING)
        found = await store.list_cards([board.id], query="hp-2051")
        assert [c.id for c in found] == [card.id]
        [created] = [e for e in await store.history(card.id) if e.kind == "created"]
        assert created.after["key"] == ORDER

    async def test_two_adds_at_once_by_one_adder_make_one_card(self):
        board = await _deliveries()
        results = await asyncio.gather(*(store.add_card(board.id, title="Chase", key=ORDER, by=ONBOARDING)
                                         for _ in range(2)))
        assert sorted(added for _, added in results) == [False, True]
        assert len(await _cards(board)) == 1
