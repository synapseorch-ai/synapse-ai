"""What a failed model call is, in a sentence a person can act on (F275, F512).

Our words, never the provider's (D118): a provider's message can carry a key's prefix, an account id or its own
jargon. The one exception is the platform's own gateway, whose refusals (a 4xx: an empty model wallet, a model that
cannot read images) are already a sentence written for a person — `llm_providers` keeps that sentence, after its
`GATEWAY_REFUSED` prefix, and drops the gateway's JSON.
"""
from __future__ import annotations

#: What each kind of model failure means for the person (F275), by `LLMError.code`.
MODEL_FAILURE = {
    "quota_exhausted": "The model provider refused it: its credit or quota is exhausted. Top up or raise "
                       "the limit with the provider; retrying will not help until then.",
    "provider_refused": "The model provider refused it — for example a key it does not accept or a model "
                        "it does not serve. Check the agent's model and the workspace's model settings.",
    "rate_limited": "The model provider is limiting requests right now. Try again shortly.",
    "provider_unavailable": "The model provider could not be reached or failed. Try again shortly.",
    "model_no_answer": "The model answered with nothing usable (empty, blocked, or only reasoning).",
    # F1491: nothing was called. Its own sentence, which names the id it most likely means, is said where it is kept.
    "unknown_model": "No provider's model ids are written this way, so nothing was called. Check the agent's model.",
}

#: A reply cut at the output limit with nothing usable in it (F1885): the same code, `model_no_answer`, but the model did
#: answer, and what to do about it differs. No setting is named: a deployment's own limit can sit under a workspace's.
DID_NOT_FIT = ("The answer didn't fit in one reply from this model, so it was cut off before it could be used. Try asking "
               "for it in smaller parts.")

#: How `llm_providers` begins a refusal the platform's gateway made itself; what follows is its sentence.
GATEWAY_REFUSED = "Model gateway refused the call: "

#: How the gateway says it took a model out of its own catalogue: "Nova Pro is no longer available on Synapse. Pick
#: another model for this agent." A person picks the replacement, so no stand-in answers for it (F1767).
WITHDRAWN = " is no longer available on "


def was_cut(exc: BaseException) -> bool:
    """Whether a model call failed because its reply was cut at the output limit with nothing usable in it."""
    from core.llm_providers import EmptyAnswer

    return isinstance(exc, EmptyAnswer) and exc.stop_reason == "max_tokens"


def failure_sentence(exc: BaseException) -> str:
    """The sentence for one failed model call: the gateway's own, or ours for its kind; never the provider's. An
    unknown model id's is ours too, and names the id it most likely means (`registry.unknown_said`, F1491)."""
    from core.llm_providers import UNKNOWN_MODEL, LLMError
    from core.providers.registry import UNKNOWN_LEAD

    if isinstance(exc, LLMError):
        if exc.said:
            # Our own sentence, where our code worded the failure wholly itself (F1502): never a provider's words.
            return str(exc.said)
        message = str(exc)
        if exc.provider == "gateway" and message.startswith(GATEWAY_REFUSED):
            return message.removeprefix(GATEWAY_REFUSED)
        if exc.code == UNKNOWN_MODEL and message.startswith(UNKNOWN_LEAD):
            return message
        if was_cut(exc):
            return DID_NOT_FIT
        if exc.code in MODEL_FAILURE:
            return MODEL_FAILURE[exc.code]
    return "The model call failed."


def recorded_sentence(reason: str, code: str | None) -> str:
    """`failure_sentence` for a model call that failed in a step (F1483): the step's history entry keeps its reason
    (`run_error.reason_of`, "LLMError: …") and its `model_failure` code, not the exception. The gateway's refusal is
    its own sentence, after `GATEWAY_REFUSED`, which only the gateway writes, wherever the reason holds it; any other
    is ours for its kind; an unknown model id's is its own (F1491), from where the reason holds it."""
    from core.providers.registry import UNKNOWN_LEAD

    at = str(reason or "").find(GATEWAY_REFUSED)
    if at >= 0:
        return str(reason)[at + len(GATEWAY_REFUSED):].strip() or "The model call failed."
    at = str(reason or "").find(UNKNOWN_LEAD)
    if code == "unknown_model" and at >= 0:
        return str(reason)[at:].strip()
    return MODEL_FAILURE.get(code or "", "The model call failed.")
