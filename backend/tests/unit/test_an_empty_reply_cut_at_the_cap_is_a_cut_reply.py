"""A reply cut at the output limit with nothing left in it is a cut reply, not a model with no answer (F1885).

A model that writes a long tool call can reach the output limit before the call is finished. A gateway that leaves the
unfinished call out then answers with nothing: no words, no call, and a stop reason that says why. The loop asked again
only when some words or thinking came back, so this one failed the turn at once, and the person was told the answer was
"empty, blocked, or only reasoning", none of which was so.

Now it is asked for again like any cut reply, an agent whose definition asks for a shorter retry is asked for a shorter
one, and when it still does not fit the person is told so, without an offer of another model that has the same limit.
"""
from __future__ import annotations

import types

import pytest

import core.llm_providers as llm
from _fakes import seed as S
from _fakes.fake_http import FakeResponse, install_httpx
from core import try_stronger
from core.model_failures import MODEL_FAILURE, failure_sentence
from core.orchestration.run_error import model_failure_of, reason_of

GATEWAY = {"model_gateway_base_url": "http://gateway.test/v1", "model_gateway_key": "k"}
TODAY = ("System: your previous response was cut off at the output limit before it finished. Continue from exactly "
         "where you stopped. If you were writing a tool call, emit the whole call again as valid JSON.")


def _cut(stop="max_tokens"):
    empty = llm.EmptyAnswer("Error: The provider returned an empty response.")
    empty.stop_reason, empty.usage = stop, (10, 4096, 0, 0)
    return empty


def _model(monkeypatch, *replies):
    """A model answering with each reply in turn (text, an LLMResult or an exception); what it was sent is kept."""
    import core.react_engine as engine

    left, sent = list(replies), []

    async def model(*args, **kwargs):
        sent.append(f"{args!r} {kwargs!r}".replace("\\n", " "))
        reply = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, llm.LLMResult) else llm.LLMResult(reply, 10, 10, 0, 0, "end_turn")

    monkeypatch.setattr(engine, "llm_generate_response", model)
    return sent


async def _turn(max_turns=6, **agent_fields):
    from core.react_engine import run_agent_step

    agent = {**S.make_agent(tools=[], skip_default_tools=True), **agent_fields}
    return [e async for e in run_agent_step(
        message="Plan the intake workflow.", agent_id=agent["id"], session_id="s_f1885",
        server_module=types.SimpleNamespace(agent_sessions={}, memory_store=None, tool_router={}),
        agent_override=agent, tools_override=[], max_turns=max_turns)]


class TestTheLoop:
    async def test_it_is_asked_for_again(self, monkeypatch):
        sent = _model(monkeypatch, _cut(), "Here is the plan.")
        events = await _turn()
        assert [e["response"] for e in events if e.get("type") == "final"] == ["Here is the plan."]
        assert [(e["retry"], e["chars"]) for e in events if e.get("type") == "truncated_output"] == [(1, 0)]
        assert len(sent) == 2

    async def test_one_that_never_fits_fails_after_the_same_retries_as_any_cut_reply(self, monkeypatch):
        sent = _model(monkeypatch, _cut())
        with pytest.raises(llm.EmptyAnswer) as raised:
            await _turn()
        assert len(sent) == 3 and raised.value.stop_reason == "max_tokens"

    async def test_words_cut_twice_and_then_nothing_fails_as_cut(self, monkeypatch):
        words = llm.LLMResult("I'll plan the intake workflow now.", 10, 4096, 0, 0, "max_tokens")
        sent = _model(monkeypatch, words, words, _cut())
        with pytest.raises(llm.EmptyAnswer) as raised:
            await _turn()
        assert len(sent) == 3 and "didn't fit" in failure_sentence(raised.value)

    async def test_on_its_last_turn_it_is_not_asked_again(self, monkeypatch):
        sent = _model(monkeypatch, _cut())
        with pytest.raises(llm.EmptyAnswer):
            await _turn(max_turns=1)
        assert len(sent) == 1

    @pytest.mark.parametrize("stop", ["stop", None, "content_filter"])
    async def test_an_empty_reply_that_was_not_cut_still_fails_at_once(self, monkeypatch, stop):
        sent = _model(monkeypatch, _cut(stop))
        with pytest.raises(llm.EmptyAnswer) as raised:
            await _turn()
        assert len(sent) == 1
        assert failure_sentence(raised.value) == MODEL_FAILURE["model_no_answer"]


class TestWhatItIsAsked:
    async def test_an_agent_whose_definition_asks_for_it_is_asked_for_a_shorter_call(self, monkeypatch):
        sent = _model(monkeypatch, _cut(), "Done.")
        await _turn(parse_retry="shorter")
        assert "cut off at the output limit" in sent[1] and "shorter" in sent[1]
        assert "Continue from exactly where you stopped" not in sent[1]

    async def test_every_other_agent_gets_todays_words(self, monkeypatch):
        sent = _model(monkeypatch, _cut(), "Done.")
        await _turn()
        assert TODAY in sent[1] and "shorter" not in sent[1]


class TestWhatThePersonIsTold:
    def test_a_cut_reply_is_said_as_one_that_did_not_fit(self):
        said = failure_sentence(_cut())
        assert "didn't fit" in said and "smaller parts" in said
        assert "blocked" not in said

    def test_the_step_keeps_that_it_was_cut(self):
        assert model_failure_of(_cut())["cut"] is True
        assert "cut" not in model_failure_of(_cut("stop"))

    async def test_an_endpoint_with_no_name_of_its_own_reads_as_a_sentence(self, monkeypatch):
        from core import usage_tracker

        async def nothing(**_kwargs):
            return None

        monkeypatch.setattr(usage_tracker, "log_usage", nothing)
        install_httpx(monkeypatch, lambda _url, _kw: FakeResponse({
            "usage": {"prompt_tokens": 20, "completion_tokens": 4096},
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}]}))
        with pytest.raises(llm.EmptyAnswer) as raised:
            await llm.generate_response_ex("q", "sys", "cloud", "synapse.claude-sonnet", GATEWAY)
        assert str(raised.value) == "Error: The provider returned an empty response."
        assert raised.value.stop_reason == "max_tokens"


class TestTheStrongerModelOffer:
    async def _failed_plan(self, run_id, exc):
        from core.models_orchestration import OrchestrationRun
        from core.native_builder import seed
        from core.orchestration.engine import OrchestrationEngine
        from core.orchestration.state import SharedState

        await seed.seed_native_builder()
        entry = {"step_id": "step_plan", "step_name": "Plan It", "step_type": "agent", "status": "failed",
                 "error": reason_of(exc), "model_failure": model_failure_of(exc)}
        await SharedState(OrchestrationRun(
            run_id=run_id, orchestration_id="orch_native_builder", session_id="builder::panel:f1885", status="failed",
            current_step_id="step_plan", step_history=[entry],
            shared_state={OrchestrationEngine.MODEL_OVERRIDE_KEY: "synapse.claude-haiku"})).checkpoint()

    @pytest.fixture(autouse=True)
    def offers(self, monkeypatch):
        async def offer(current, **kwargs):
            return {"type": try_stronger.KIND, "model": "synapse.claude-sonnet", "retry_of": kwargs["retry_of"]}

        monkeypatch.setattr(try_stronger, "offer", offer)

    async def test_a_plan_that_did_not_fit_is_not_offered_another_model(self, client):
        await self._failed_plan("f1885_cut", _cut())
        assert await try_stronger.panel_offer("f1885_cut") is None

    async def test_a_model_that_simply_did_not_answer_still_is(self, client):
        await self._failed_plan("f1885_empty", _cut("stop"))
        assert (await try_stronger.panel_offer("f1885_empty"))["model"] == "synapse.claude-sonnet"

    def test_nor_is_a_chat_turn_that_did_not_fit(self):
        assert try_stronger.chat_failed(None, {"kind": "model"}) is True
        assert try_stronger.chat_failed(None, {"kind": "model", "cut": True}) is False
