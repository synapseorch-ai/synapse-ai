"""An agent the person's ask puts on a website chat or a public bot is offered a stronger model, decided in code (F1877).

The plan card's "Use <model> for <agent>" came only from the planner's own mark (`stronger_helps`). On the same ask,
one plan marked the shop assistant and the next didn't, so whether a customer-facing agent was offered the stronger
model was chance. Now the person's own words decide it too: an ask that puts the agent on a website chat, a chat
widget, a site's visitors, live chat, or a Telegram, WhatsApp, Slack or Discord bot offers it for each new agent. A
code or browser agent is not offered it this way, and nothing is ever picked without the person's press.
"""
from __future__ import annotations

import pytest

from core import builder_access
from core.models_orchestration import OrchestrationRun
from core.native_builder import build_plan
from core.orchestration.state import SharedState

from tests.unit.test_a_builds_agents_get_a_model_picked_in_code import (  # noqa: F401 — the menu and the check
    _check, _draft, _pick, _writer, workspace)


async def _asked(words: str, *agents):
    run = OrchestrationRun(run_id="builder_public", orchestration_id="orch_native_builder",
                           shared_state={builder_access.CALLER_KEY: {"user_id": "u1"}, "intent": "create",
                                         "user_message": words})
    await SharedState(run).checkpoint()
    _, checked = await _check(_draft(*(agents or (_writer(),))), run)
    return checked


@pytest.mark.parametrize("words", [
    "Make a shop assistant for our website's chat.",
    "Put a chat widget on our site that answers questions about delays.",
    "An agent that answers our website visitors about their deliveries.",
    "Set up live chat for carriers asking about delays.",
    "Make a Telegram bot that warns carriers about delays.",
    "A WhatsApp bot for our customers' delivery questions.",
    "Add a chat on our website for delivery questions.",
    "A website chatbot that answers delivery questions.",
])
async def test_a_public_chat_in_their_words_offers_the_stronger_model(words):
    checked = await _asked(words)
    assert "stronger:Warning writer" in checked["offers"], (words, checked["offers"])
    assert _pick(checked)["model"] != _pick(checked)["stronger"], "offered, never picked without the press"


@pytest.mark.parametrize("words", [
    "Summarise our website's pages every Monday.",
    "Chat with me about last week's delays.",
    "Post the delay warning in our Slack channel.",
    "Warn carriers by email about delays.",
    "Check the website for broken links.",
])
async def test_an_ask_with_no_public_chat_offers_nothing_new(words):
    checked = await _asked(words)
    assert not [o for o in checked["offers"] if o.startswith("stronger:")], (words, checked["offers"])


def test_the_words_are_read_in_code():
    assert build_plan.faces_the_public("Make a shop assistant for our website's chat")
    assert not build_plan.faces_the_public("Post it in our Slack channel")
