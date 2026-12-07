"""Amazon Ergo is a model the product knows: its window, its size, its price and its name (F1772).

Ergo 1.0 (Bedrock's model card, model-card-amazon-ergo-1-0, launched 2026-12-01) is reached only through two
cross-Region inference profiles, `global.amazon.ergo-1.0` and `us.amazon.ergo-1.0`; the base id has no on-demand
throughput. It holds 1M tokens in and up to 128K out, is a mixture of experts with 1.1 trillion parameters of which
55 billion are active for each token, and Bedrock bills it at $1 / $3 per million tokens through the global profile
and 10% more through the US one, with cache reads at $0.03 (US $0.033) and 30-minute cache writes at $1.25
(US $1.375). AWS's own price file says the same for the US profile.

Discovery already lists both profiles. Without these rows a step on Ergo was budgeted at the default window and
compacted early, the builder knew nothing of its size, every call was recorded at $0 so a run's $ stop never saw
it, and "put it on Ergo" asked which model was meant, because the word named two (one per profile).
"""
import pytest

from core.model_pricing import DEFAULT_MODEL_PRICING
from core.native_builder import models_menu as M
from core.providers import model_facts
from core.providers.windows import window_tokens
from core.usage_tracker import _cache_rates, _resolve_pricing_entry

GLOBAL = "bedrock.global.amazon.ergo-1.0"
US = "bedrock.us.amazon.ergo-1.0"


@pytest.mark.parametrize("model", [GLOBAL, US, "synapse.ergo-1.0"])
def test_ergo_is_read_at_its_1m_window(model):
    assert window_tokens(model) == 1_000_000


@pytest.mark.parametrize("model", [GLOBAL, US, "synapse.ergo-1.0"])
def test_ergo_is_a_large_mixture_of_experts_not_a_small_model(model):
    row = model_facts.size_of(model)
    assert row is not None, f"{model} has no facts row"
    assert (row.family, row.total, row.active, row.dense, row.small, row.fit) == ("ergo", 1100.0, 55.0, False, False,
                                                                                  None)
    assert row.source.startswith("https://docs.aws.amazon.com/bedrock/")


@pytest.mark.parametrize("model, rates", [
    (GLOBAL, (1.0, 3.0, 0.03, 1.25)),
    (US, (1.1, 3.3, 0.033, 1.375)),
])
def test_each_profile_is_priced_at_its_own_bedrock_rate(model, rates):
    entry = _resolve_pricing_entry(model, DEFAULT_MODEL_PRICING)
    assert entry is not None, f"{model} is unpriced"
    got = (entry["input_per_1m"], entry["output_per_1m"], *_cache_rates(entry, entry["input_per_1m"]))
    assert got == pytest.approx(rates)


def test_a_call_on_ergo_costs_what_bedrock_bills():
    """A call measured on Bedrock: 4 uncached input tokens, 474 out, 8,086 read from the cache, 35 written."""
    entry = _resolve_pricing_entry(GLOBAL, DEFAULT_MODEL_PRICING)
    read, write = _cache_rates(entry, entry["input_per_1m"])
    usd = (4 * entry["input_per_1m"] + 474 * entry["output_per_1m"] + 8_086 * read + 35 * write) / 1_000_000
    assert usd == pytest.approx(0.00171233, abs=1e-8)


def _ergo(model_id: str) -> M.ModelEntry:
    return M.ModelEntry(id=model_id, name=model_id, provider="bedrock", source="key", tools="prompt", vision=False,
                        reasoning=False, price_in=1.0, price_out=3.0, can_pay=True, window=1_000_000)


def test_asking_for_ergo_by_name_picks_ergo_when_both_profiles_are_listed():
    menu = [_ergo(GLOBAL), _ergo(US),
            M.ModelEntry(id="claude-sonnet-4-6", name="claude-sonnet-4-6", provider="anthropic", source="key",
                         tools="native", vision=True, reasoning=True, price_in=3, price_out=15, can_pay=True)]
    got = M.resolve_wish("put it on Ergo", "simple", has_tools=True, menu=menu)
    assert isinstance(got, M.Picked), got
    assert got.id in (GLOBAL, US)
    assert got.reason == "you asked for Ergo"
