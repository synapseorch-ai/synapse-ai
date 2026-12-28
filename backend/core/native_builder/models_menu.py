"""Which model each agent gets, picked in code from what this workspace can call (F966, SAI2-P2; D300).

Every new agent got the workspace's default model. Naveen's decisions (10-23, F966-PLAN.md): the planner states what
an agent needs (`simple`, `reasoning`, `vision`), never an id; code picks from a typed menu, with hard filters (tools,
vision, a key or a wallet that pays; a CLI or a local model only when the person asks) and a ceiling on what an
automatic pick may cost, above which Synapse AI only offers a stronger model (`stronger_than`). A person's own wish
("use Claude for the writer") is theirs: resolved without the ceiling, and never guessed at (`resolve_wish`).

The menu is `model_choices.choices()` with what is known of each model. Self-hosted knows it from the provider table
(tools, images), `core.reasoning` and the rate card; a host says its own per model (`set_model_facts`: cloud, its
platform rows and its wallet). Only the facts differ between the two products.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable

from core.log import get_logger

_log = get_logger(__name__)

#: What an automatic pick may cost, in USD per 1M output tokens (Naveen, 10-23): above it, only offered.
AUTO_PICK_CEILING_USD_PER_MTOK_OUT = 15

NEEDS = ("simple", "reasoning", "vision")


@dataclass(frozen=True)
class ModelEntry:
    id: str
    name: str
    provider: str
    #: managed (the platform's own), key (the workspace's own key), cli (a subscription CLI), local (its own machine).
    source: str
    #: native: called with tools; prompt: tools described in its prompt; none: it calls no tools.
    tools: str
    vision: bool
    reasoning: bool
    #: USD per 1M tokens; None when not known (a CLI's subscription, an unlisted model); 0 for a local one.
    price_in: float | None
    price_out: float | None
    #: Whether this workspace can pay for a call now (cloud: its wallet). Self-hosted: always.
    can_pay: bool
    #: Its input window in tokens (`core.providers.window_tokens`, a host's facts over it); None when not known.
    window: int | None = None
    #: A CLI model's place among the CLI models (F1410): the list price, USD per 1M output tokens, of the model it runs
    #: (`cli.claude.claude-sonnet-4-6` ranks as `claude-sonnet-4-6`), for ordering only and never said as its cost;
    #: None for any other model, and for a CLI alias the rate card has no row for.
    rank_out: float | None = None
    #: A CLI model whose CLI is known to be signed out (F1418): how to sign it in, said where it is passed over; such a
    #: model is never picked. None when it is signed in, or that is not known.
    sign_in: str | None = None
    #: What it is (F1598, `core.providers.model_facts`): its family, its provider's tier (higher is stronger) and
    #: generation where the provider orders its own, and whether it is small. None when not known.
    family: str | None = None
    tier: int | None = None
    generation: tuple[int, ...] | None = None
    small: bool | None = None
    #: Whether it builds well: "recommended", "not_for_building", or None, no mark (`model_facts.builder_fit`).
    fit: str | None = None
    #: The measured pass's rank, higher is stronger; None when not measured. It orders only the measured models of one
    #: family's tier among themselves (`ordered`).
    rank: int | None = None
    #: A host's own rank for its model (cloud's staff strength rank, given as `rank` through `with_host_facts`), higher
    #: first; None where the host ranks nothing. A host-ranked model runs first, ahead of every tier (`ordered`).
    host_rank: int | None = None
    #: Whether it thinks, billed as output, where a host says so (F1890): what an estimate counts, and never what a
    #: pick is made from (`reasoning`). None: read from its name.
    thinks: bool | None = None
    #: Its maker is retiring it (F1906): deprecated by its provider for a workspace's own key, or a host's word for its
    #: own. It still answers, so whoever uses it keeps it; it is never picked or offered while another fits.
    retiring: bool = False


@dataclass(frozen=True)
class Picked:
    id: str
    #: Code's reason, said on the card: "a stronger model, for reasoning".
    reason: str


@dataclass(frozen=True)
class NoModel:
    #: Said, never a silent default: "No model this workspace can use calls tools."
    issue: str


@dataclass(frozen=True)
class Ask:
    question: str
    options: list[str]


#: `fn(ids) -> {id: {field: value}}`: what a host knows of each model, over self-hosted's own facts.
Facts = Callable[[list[str]], Awaitable[dict[str, dict[str, Any]]]]
_facts: Facts | None = None


def set_model_facts(fn: Facts | None) -> None:
    global _facts
    _facts = fn


#: F1598's measured rank, by model id: the models measured stronger for building, best first (F1606). Empty until F1598
#: measures, so no model is offered as stronger before a build on a ranking by reasoning and price alone.
_measured: dict[str, list[str]] = {}


def set_measured_stronger(rank: dict[str, list[str]] | None) -> None:
    global _measured
    _measured = {k: list(v) for k, v in (rank or {}).items()}


def measured_stronger(current: str | None, menu: list) -> Any:
    """The model F1598's rank measured stronger than `current` that this workspace can call and pay for, and that
    holds Synapse AI's long prompt (F1591's rule, stronger_than's own test: it calls tools, and its window is
    LONG_WINDOW or more, or one not known), or None."""
    for model_id in _measured.get(current or "", []):
        entry = next((e for e in menu if e.id == model_id and e.can_pay and _fits(e, "simple", True, True)), None)
        if entry is not None:
            return entry
    return None


async def display_name(model_id: str | None, menu: list | None = None) -> str:
    """A model as the person reads it (F1606): the menu's name, else the host's facts for it, else its id as it is."""
    model_id = str(model_id or "")
    entry = next((e for e in menu or [] if e.id == model_id), None)
    if entry is not None and entry.name and entry.name != model_id:
        return entry.name
    if _facts is not None and model_id:
        said = (await _facts([model_id]) or {}).get(model_id) or {}
        if said.get("name"):
            return str(said["name"])
    return model_id


def _source(model_id: str, mode: str) -> str:
    low = model_id.lower()
    if low.startswith("synapse."):
        return "managed"
    if mode == "cli" or low.startswith("cli."):
        return "cli"
    if low.startswith(("ollama.", "locv1.")) or mode == "local":
        return "local"
    return "key"


async def _own(model_id: str, pricing: dict) -> ModelEntry:
    return _entry(model_id, pricing)


def _entry(model_id: str, pricing: dict) -> ModelEntry:
    from core.images import model_can_see_images
    from core.providers import model_facts, window_tokens
    from core.providers.registry import provider_for
    from core.reasoning import supports_native
    from core.usage_tracker import _resolve_pricing_entry

    spec = provider_for(model_id)
    source = _source(model_id, spec.mode)
    priced = _resolve_pricing_entry(model_id, pricing) if source not in ("cli", "local") else None
    ranked = (_resolve_pricing_entry(model_id.split(".", 2)[2], pricing)
              if source == "cli" and model_id.count(".") >= 2 else None)
    row = model_facts.size_of(model_id)
    window = window_tokens(model_id)
    return ModelEntry(
        id=model_id, name=model_id, provider=spec.id, source=source, tools=spec.caps.tools,
        vision=model_can_see_images(model_id), reasoning=supports_native(model_id),
        price_in=0 if source == "local" else (priced or {}).get("input_per_1m"),
        price_out=0 if source == "local" else (priced or {}).get("output_per_1m"),
        can_pay=True, window=window, rank_out=(ranked or {}).get("output_per_1m"),
        family=row.family if row else None, tier=row.tier if row else None,
        generation=row.generation if row else None, small=row.small if row else None,
        fit=model_facts.builder_fit(model_id, window=window, tools=spec.caps.tools),
        rank=(model_facts.measured(model_id) or (None, None))[1],
        retiring=source == "key" and model_facts.deprecated(model_id))


async def with_host_facts(entries: list[ModelEntry]) -> list[ModelEntry]:
    """`entries` with what a host knows of each over self-hosted's own facts (`set_model_facts`), each one's fit read
    again from the window, tools and fit the host says (F1598): the host's fit first, else the facts on its window."""
    if _facts is None or not entries:
        return entries
    from core.providers import model_facts

    said = await _facts([e.id for e in entries]) or {}
    out = []
    for e in entries:
        mine = {k: v for k, v in (said.get(e.id) or {}).items() if k in ModelEntry.__dataclass_fields__ and k != "id"}
        # The host's `rank` is its own decision, never the measured pass's: it puts the model first (`host_rank`).
        if "rank" in mine:
            mine["host_rank"] = mine.pop("rank")
        e = replace(e, **mine)
        out.append(replace(e, fit=model_facts.builder_fit(e.id, window=e.window, tools=e.tools,
                                                          host_fit=mine.get("fit"))))
    return out


async def route_facts(ids: list[str]) -> dict[str, Any]:
    """What `/api/models` says of each model beside its window (F1598): `builder_fit`, a known fit only; `prices`,
    `{in, out}` in USD per 1M tokens where both are known (never a CLI's subscription or a local model); and `ranked`,
    the models in the engine's one order (`ordered`, as for Synapse AI, which calls tools)."""
    entries = await facts_of(ids)
    if not entries:
        return {"builder_fit": {}, "prices": {}, "ranked": []}
    return {"builder_fit": {e.id: e.fit for e in entries if e.fit},
            "prices": {e.id: {"in": e.price_in, "out": e.price_out} for e in entries
                       if e.source not in ("cli", "local") and e.price_in is not None and e.price_out is not None},
            "ranked": [e.id for e in ordered(entries, has_tools=True)]}


async def facts_of(ids: list[str]) -> list[ModelEntry]:
    """Each of `ids` as the model picker knows it: the engine's window table and rate card, with a host's own facts over
    both (`with_host_facts`). `/api/models` (`route_facts`) and Synapse AI's models topic read the same (F1684)."""
    ids = list(dict.fromkeys(i for i in ids if i))
    if not ids:
        return []
    pricing = await _pricing()
    return await with_host_facts([_entry(i, pricing) for i in ids])


def window_words(tokens: int) -> str:
    """A window as a person says it: 1,000,000 and 1,047,576 → "1M", 1,500,000 → "1.5M", 200,000 → "200K"."""
    if tokens >= 1_000_000:
        return f"{tokens / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    return tokens_short(tokens)


def money(usd: float) -> str:
    """A price in dollars, without the sign: 5 → "5", 5.5 → "5.50", 0.075 → "0.075"."""
    if usd == int(usd):
        return str(int(usd))
    return f"{usd:.2f}" if usd >= 0.1 else f"{usd:.4f}".rstrip("0")


def window_and_price(entry: ModelEntry) -> dict[str, str]:
    """What Synapse AI says of a model's window and price (F1684), only what is known: a CLI's model is its
    subscription, a local one is free, an API model's is its price per 1M tokens in and out."""
    out: dict[str, str] = {}
    if entry.window:
        out["window"] = f"{window_words(entry.window)} tokens"
    if entry.source == "cli":
        out["price"] = "the CLI's own subscription: no price per token here"
    elif entry.source == "local":
        out["price"] = "free: it runs on this machine"
    elif entry.price_in is not None and entry.price_out is not None:
        out["price"] = f"${money(entry.price_in)} in, ${money(entry.price_out)} out per 1M tokens"
    return out


async def _pricing() -> dict:
    """The rate card: the store's rows over the seed it started from."""
    try:
        from core.store.usage import load_pricing

        pricing = await load_pricing() or {}
    except Exception:  # noqa: BLE001 — no rate card: the seeded one, below
        pricing = {}
    from core.model_pricing import DEFAULT_MODEL_PRICING

    return {**DEFAULT_MODEL_PRICING, **pricing}


def _sign_in(provider: str) -> str | None:
    """How to sign in a CLI known to be signed out (F1418), from Settings → Models' last probe; None otherwise."""
    from core.providers import cli_status

    st = cli_status.known(provider)
    return f"{st.label} isn't signed in here: {st.sign_in_hint}" if st and st.signed_in is False else None


async def menu() -> list[ModelEntry]:
    """Every model this workspace can call, with what is known of each; [] when the list cannot be read."""
    from core import model_choices

    try:
        listed = await model_choices.choices()
        if not listed:
            return []
        ids = list(dict.fromkeys(m for models in listed.values() for m in models))
        pricing = await _pricing()
        entries = await with_host_facts([await _own(i, pricing) for i in ids])
        return [replace(e, sign_in=_sign_in(e.provider)) if e.source == "cli" else e for e in entries]
    except Exception:  # noqa: BLE001 — a menu that cannot be read picks nothing: the workspace default, as before
        _log.warning("model menu not read", exc_info=True)
        return []


# ── pick ────────────────────────────────────────────────────────────────────────────────────────────────────────────

#: The input window an agent that reads long inputs needs, in tokens (F1251): a model known to have less is skipped.
LONG_WINDOW = 128_000


# ── Synapse AI's own model (F1592) ──────────────────────────────────────────────────────────────────────────────────

#: The least window Synapse AI runs on (F1592; Naveen 11-14: "128K, same as cloud", F1586): the long-input floor. Its
#: planner's first call alone is about 30,000 tokens, and a build reads more as it goes. A test measures that call as
#: the engine sends it and holds it under this (`test_self_hosted_synapse_ai_runs_only_on_a_model_that_can_hold_it`).
SYNAPSE_AI_MIN_WINDOW = LONG_WINDOW
#: A local model that reads that much, named where Synapse AI refuses a smaller one and in the first-run step's Ollama
#: tip, so a person without one is told one that runs Synapse AI: gpt-oss:20b reads 128K, and is not a dense model of
#: 9B or less, which Synapse AI's picker leaves out (F1598); its download and the memory it runs in are said beside it.
SYNAPSE_AI_LOCAL_MODEL = "gpt-oss:20b"
SYNAPSE_AI_LOCAL_MODEL_SIZE = "about a 14 GB download; it runs in 16 GB of memory"

#: Where to change Synapse AI's model, by what chose it: a pick in its model menu, the Builder model setting, or the
#: everyday model a turn takes when no Builder model is set. Cloud's words are the same (`model_windows.WHERE`).
SYNAPSE_AI_WHERE = {
    "pick": "Pick another model in Synapse AI's model menu, or leave it on Default.",
    "builder_model": "Change Synapse AI's model in Settings → Models (Builder model), or clear it to use the default.",
    "everyday": "Synapse AI is on your Default model because no Builder model is set: set a Builder model in "
                "Settings → Models, or choose a larger Default model.",
}


def tokens_short(tokens: int) -> str:
    """32,768 → "32K", 8,000 → "8K", 128,000 → "128K": a round thousand first (128,000 is also 125 × 1024)."""
    if tokens % 1000 == 0:
        return f"{tokens // 1000}K"
    return f"{tokens // 1024 if tokens % 1024 == 0 else round(tokens / 1000)}K"


async def synapse_ai_window(model: str | None) -> int | None:
    """`model`'s window as Synapse AI's check reads it: an Ollama model's is what Ollama says it reads (`/api/show`,
    F1569), else the engine's (`windows.window_of`, a host's word first). None when not known."""
    from core.providers.windows import window_of

    model = (model or "").strip()
    if not model:
        return None
    if model.startswith("ollama."):
        import httpx

        from core import llm_providers as L
        from core.config import load_settings

        try:
            async with httpx.AsyncClient() as client:
                longest, _ = await L._ollama_model_context(client, L._ollama_base_url(load_settings()),
                                                           model[len("ollama."):])
        except Exception:  # noqa: BLE001 — Ollama not reached: not known, so never refused for it
            longest = None
        if longest:
            return longest
    return await window_of(model)


async def synapse_ai_refusal(model: str | None, *, source: str, floor: int = SYNAPSE_AI_MIN_WINDOW,
                             name: str | None = None) -> str | None:
    """Why Synapse AI cannot run on `model`, in words, or None: only a model known to read less than `floor`.
    `source` (a key of `SYNAPSE_AI_WHERE`) says what chose it; `name` is how the person knows it (else its id)."""
    tokens = await synapse_ai_window(model)
    if tokens is None or tokens >= floor:
        return None
    return (f"{name or model} reads up to {tokens_short(tokens)} tokens at once, and Synapse AI needs a model that "
            f"reads at least {tokens_short(floor)} to read what it builds with, so it would be refused at its first "
            f"step. {SYNAPSE_AI_WHERE[source]} With Ollama, {SYNAPSE_AI_LOCAL_MODEL} reads "
            f"{tokens_short(floor)} ({SYNAPSE_AI_LOCAL_MODEL_SIZE}): ollama pull {SYNAPSE_AI_LOCAL_MODEL}.")

#: The pools a pick looks in, in order (Naveen, 10-30): the workspace's own keys, then the platform's models.
POOLS = (("key", "from your own keys"), ("managed", "from the platform's models"))

_REASONS = {"narrow": "the lowest-cost model that fits a narrow job", "reasoning": "a stronger model, for reasoning",
            "default": "your workspace's default model, which fits",
            "best": "the strongest that fits, within the automatic price ceiling"}
_ONLY = "the only model here that fits"
#: Where a pick came from on a workspace with no own-key or platform model at all (F1410).
_NO_POOL = {"cli": "from your CLI models (this workspace has no own key or platform model)",
            "local": "from your local models (this workspace has no own key or platform model)"}


def _fits(e: ModelEntry, needs: str, has_tools: bool, long_inputs: bool = False) -> bool:
    return (e.can_pay and not e.sign_in and (not has_tools or e.tools in ("native", "prompt"))
            and (needs != "vision" or e.vision) and (not long_inputs or e.window is None or e.window >= LONG_WINDOW))


def _signed_out(candidates: list[ModelEntry], needs: str, has_tools: bool,
                long_inputs: bool = False) -> NoModel | None:
    """How to sign in the CLIs that would fit but are signed out (F1418), when that is why nothing here fits."""
    said = sorted({e.sign_in for e in candidates
                   if e.sign_in and _fits(replace(e, sign_in=None), needs, has_tools, long_inputs)})
    return NoModel(" ".join(said)) if said else None


def fit_words(needs: str, *, has_tools: bool, long_inputs: bool = False) -> str:
    """What "fits" asked of the model, in the card's words (F1251): what the job needs, never a guess at more."""
    said = [w for w, on in (("calls tools", has_tools), ("reads images", needs == "vision"),
                            ("reasons carefully", needs == "reasoning"),
                            (f"reads long inputs (a window of {LONG_WINDOW // 1000}k tokens or more, where known)",
                             long_inputs)) if on]
    return "; ".join(said)


def _cheapest_first(e: ModelEntry, has_tools: bool = False) -> tuple:
    # For an agent with tools, native tools before prompt-described ones; then by price, unknown after known.
    return (has_tools and e.tools != "native", e.price_out is None, e.price_out or 0, e.id)


def _strongest_first(e: ModelEntry, has_tools: bool = False) -> tuple:
    return (not e.reasoning, has_tools and e.tools != "native", e.price_out is None, -(e.price_out or 0), e.id)


def _newer_first(generation: tuple[int, ...] | None) -> tuple:
    # (5, 5) before (5,) before (4, 8): padded, so a point release is never read as older than its first.
    return (0, tuple(-g for g in (*generation, 0, 0, 0)[:4])) if generation else (1, ())


def ordered(entries: list[ModelEntry], has_tools: bool = False) -> list[ModelEntry]:
    """The one order models are ranked in (F1598), which the pick, the stronger-model offer, the "strongest" wish and
    `/api/models` all read:
    - today's order: reasoning, native tools for an agent with tools, then the dearer first;
    - with each family's models, where its provider orders its own, run by tier, then the newer generation, then
      today's key, within the places that family holds in it. So Opus 5.5 runs before a dearer Opus 4.6;
    - and a measured rank orders only the measured models of one family's tier among themselves, in the places they
      hold (F1598 D): a few asks are too thin to lift a model past a stronger tier, so an unmeasured Opus stays above
      a measured Haiku, and across families nothing moves.
    A host's own rank (`host_rank`, cloud's staff strength rank) is a deliberate decision: its models run first, the
    higher first, ahead of every tier, and where a model has both, the host's rank wins."""
    hosted = sorted((e for e in entries if e.host_rank is not None),
                    key=lambda e: (-e.host_rank, _strongest_first(e, has_tools)))
    rest = sorted((e for e in entries if e.host_rank is None), key=lambda e: _strongest_first(e, has_tools))
    places: dict[str, list[int]] = {}
    for n, e in enumerate(rest):
        if e.family and e.tier is not None:
            places.setdefault(e.family, []).append(n)
    for held in places.values():
        members = sorted((rest[n] for n in held),
                         key=lambda e: (-e.tier, _newer_first(e.generation), _strongest_first(e, has_tools)))
        for n, e in zip(held, members):
            rest[n] = e
    tiers: dict[tuple[str, int], list[int]] = {}
    for n, e in enumerate(rest):
        if e.rank is not None and e.family and e.tier is not None:
            tiers.setdefault((e.family, e.tier), []).append(n)
    for held in tiers.values():
        for n, e in zip(held, sorted((rest[n] for n in held), key=lambda e: -e.rank)):
            rest[n] = e
    return [*hosted, *rest]


def _not_small(fitting: list[ModelEntry]) -> list[ModelEntry]:
    """An automatic pick never gives the job to a small model when one that is not small fits too (F1598): the 4B
    writer. It only rules models out: with only small models fitting, they are kept, and a model the person names is
    never touched (`resolve_wish`)."""
    return [e for e in fitting if e.small is not True] or fitting


def _no_model(candidates: list[ModelEntry], needs: str, has_tools: bool, *, of: str = "",
              long_inputs: bool = False) -> NoModel:
    """Why nothing here does the job, said by what the candidates lack (SAI2's probe): the wallet first, then tools,
    then images, then the window when long inputs were asked for (F1410: never said when they were not). `of` names the
    family a wish asked for. A CLI that would fit but is signed out is said first, with how to sign it in (F1418)."""
    if out := _signed_out(candidates, needs, has_tools, long_inputs):
        return out
    if candidates and not any(e.can_pay for e in candidates):
        if of:
            return NoModel(f"{', '.join(sorted(e.id for e in candidates))} can't be paid for now (the wallet).")
        return NoModel("No model this workspace can use can be paid for now (the wallet).")
    payable = [e for e in candidates if e.can_pay]
    kind = f"No {of} model here" if of else "No model this workspace can use"
    if has_tools and not any(e.tools in ("native", "prompt") for e in payable):
        lacks = "calls tools and reads images" if needs == "vision" and not any(e.vision for e in payable) else \
            "calls tools"
    elif needs == "vision" and not any(e.vision for e in payable):
        lacks = "reads images"
    elif long_inputs:
        lacks = f"reads long inputs (a window of {LONG_WINDOW // 1000}k tokens or more)"
    else:
        return NoModel("No model here can be picked for this agent automatically: name the one it should use."
                       if not of else f"No {of} model here fits this agent: name the one it should use.")
    return NoModel(f"{kind} {lacks}." if not of else f"{kind} {lacks}, which this agent needs.")


def _within(fitting: list[ModelEntry], ceiling: bool) -> list[ModelEntry]:
    return [e for e in fitting
            if not ceiling or e.price_out is None or e.price_out <= AUTO_PICK_CEILING_USD_PER_MTOK_OUT] or fitting


def _staying(entries: list[ModelEntry]) -> list[ModelEntry]:
    """`entries` without those their makers are retiring (F1906), unless they are all there is."""
    return [e for e in entries if not e.retiring] or entries


def _known(e: ModelEntry) -> bool:
    """Whether anything but its price says it is good: the host's rank, a measure, or its facts."""
    return e.host_rank is not None or e.rank is not None or e.fit == "recommended"


def _vouched(fitting: list[ModelEntry]) -> list[ModelEntry]:
    """What an automatic pick chooses among (F1906): price alone never says a model is good, so it orders only the
    models of one of these, the first that has any within the ceiling: those the host ranked; those the product knows
    build well, measured or by their facts; those nothing marks as not for building; then whatever fits. Without it the
    dearest unknown model was "the strongest", and a safety classifier, the cheapest of all, got the narrow jobs."""
    affordable = [e for e in fitting
                  if e.price_out is None or e.price_out <= AUTO_PICK_CEILING_USD_PER_MTOK_OUT]
    for chosen in ([e for e in affordable if e.host_rank is not None],
                   [e for e in affordable if _known(e)],
                   [e for e in affordable if e.fit != "not_for_building"], affordable):
        if chosen:
            return chosen
    return fitting


def _by_need(fitting: list[ModelEntry], needs: str, *, ceiling: bool, has_tools: bool) -> ModelEntry:
    if needs == "reasoning":
        return ordered(_within(fitting, ceiling), has_tools)[0]
    return sorted(fitting, key=lambda e: _cheapest_first(e, has_tools))[0]


def _best(fitting: list[ModelEntry], needs: str, *, has_tools: bool, narrow: bool,
          default: str | None) -> tuple[ModelEntry, str]:
    """The best fit in one pool (Naveen, 10-30, replacing F966's cheapest-first): the cheapest only for a narrow job;
    the strongest within the ceiling for reasoning; else the workspace's default where it fits, then the strongest
    within the ceiling. Cheapest and strongest of the models somebody vouched for (`_vouched`, F1906)."""
    known = _vouched(_staying(fitting))
    if narrow and needs != "reasoning":
        return _by_need(known, "simple", ceiling=True, has_tools=has_tools), "narrow"
    if needs == "reasoning":
        return _by_need(known, "reasoning", ceiling=True, has_tools=has_tools), "reasoning"
    if default and (mine := next((e for e in fitting if e.id == default), None)):
        return mine, "default"
    return ordered(known, has_tools)[0], "best"


#: The price bands a stand-in keeps to (F1369), USD per 1M output tokens: never in a dearer band than the refused one.
STAND_IN_BANDS = (1.0, 5.0, float(AUTO_PICK_CEILING_USD_PER_MTOK_OUT))


async def stand_in(refused: str, *, has_tools: bool) -> str | None:
    """The model a call its provider refused as gone answers from, once (F1369, cap-04): the cheapest that fits, of
    those somebody vouched for (`_vouched`, F1906), from the **same provider and the same pool** (the workspace's own
    key, or the platform's), never in a dearer price band
    than the refused one's, never above the automatic ceiling. None when there is none, or the refused one's price is
    not known: a person who chose one provider never has a call sent to another because a model retired."""
    gone = await _own(refused, await _pricing())
    if gone.source in ("cli", "local") or gone.price_out is None:
        return None
    bound = next((b for b in STAND_IN_BANDS if gone.price_out <= b), STAND_IN_BANDS[-1])
    fitting = [e for e in await menu() if e.id != refused and e.provider == gone.provider and e.source == gone.source
               and _fits(e, "simple", has_tools) and e.price_out is not None and e.price_out <= bound]
    return sorted(_vouched(_staying(fitting)), key=lambda e: _cheapest_first(e, has_tools))[0].id if fitting else None


#: Said after a pick's reason when the model picked is small (F1598): a fact, never a judgement of it.
SMALL_PICK = "; it is a small model, as no larger one here fits"


def pick(needs: str, *, has_tools: bool, menu: list[ModelEntry], narrow: bool = False, long_inputs: bool = False,
         default: str | None = None) -> Picked | NoModel | None:
    """The model an agent that needs `needs` gets: the best fit among the workspace's own-key models, then among the
    platform's (F1251). `narrow`: a small job with a narrow goal, which gets the cheapest that fits; `default`: the
    workspace's default model. None with no menu (the workspace default, as before); `NoModel` when nothing on it can
    do the job, said rather than defaulted, so nothing runs on a model that cannot do it. A small model is picked only
    when no larger one fits (`_not_small`), and its reason then says it is small (`SMALL_PICK`)."""
    picked = _pick(needs, has_tools=has_tools, menu=menu, narrow=narrow, long_inputs=long_inputs, default=default)
    if isinstance(picked, Picked) and any(e.id == picked.id and e.small is True for e in menu):
        return Picked(picked.id, picked.reason + SMALL_PICK)
    return picked


def _pick(needs: str, *, has_tools: bool, menu: list[ModelEntry], narrow: bool, long_inputs: bool,
          default: str | None) -> Picked | NoModel | None:
    if not menu:
        return None
    usable = [e for e in menu if e.source not in ("cli", "local")]
    asked = fit_words(needs, has_tools=has_tools, long_inputs=long_inputs)
    said = f": one that {asked}" if asked else ""
    every = _not_small([e for e in usable if _fits(e, needs, has_tools, long_inputs)])
    if len(every) == 1:
        return Picked(every[0].id, _ONLY + said)
    for source, where in POOLS:
        fitting = [e for e in every if e.source == source]
        if fitting:
            chosen, why = _best(fitting, needs, has_tools=has_tools, narrow=narrow, default=default)
            return Picked(chosen.id, f"{_REASONS[why]}, {where}{said}")
    if not usable:
        # No own-key or platform model at all (F1410, mirroring the local rule below): the workspace's default where it
        # is a CLI or local model that fits; else a CLI model, ranked as own keys are, by the list price of the model
        # it runs (`rank_out`, never said as its cost); a local one only when no CLI model fits. A CLI known to be
        # signed out never fits (F1418).
        mine = next((e for e in [*menu, *_off_list(default, menu)]
                     if default and e.id == default and _fits(e, needs, has_tools, long_inputs)), None)
        if mine is not None and mine.source in _NO_POOL:
            return Picked(mine.id, f"{_REASONS['default']}, {_NO_POOL[mine.source]}{said}")
        cli = _not_small([replace(e, price_out=e.rank_out) for e in menu
                          if e.source == "cli" and _fits(e, needs, has_tools, long_inputs)])
        if cli:
            chosen, why = _best(cli, needs, has_tools=has_tools, narrow=narrow, default=None)
            return Picked(chosen.id, f"{_REASONS[why]}, {_NO_POOL['cli']}{said}")
    # A local model is offered when it is the only kind there is (Naveen: only when asked, or the only option).
    local = [e for e in menu if e.source == "local" and _fits(e, needs, has_tools, long_inputs)]
    if local and not usable:
        chosen = local[0] if len(local) == 1 else _by_need(local, needs, ceiling=True, has_tools=has_tools)
        return Picked(chosen.id, (_ONLY if len(local) == 1 else _REASONS["narrow" if needs != "reasoning"
                                                                          else "reasoning"]) + said)
    return _no_model(usable or menu, needs, has_tools, long_inputs=long_inputs)


def _off_list(default: str | None, menu: list[ModelEntry]) -> list[ModelEntry]:
    """The workspace's default where it is a CLI model its CLI's list leaves out (F1418: Claude Code 2.1 names no
    `claude-sonnet-4-6`, and runs it): an entry of its own, where that CLI is on the menu, signed in or out as it is."""
    if not default or any(e.id == default for e in menu):
        return []
    own = _entry(default, {})
    kin = next((e for e in menu if e.source == "cli" and e.provider == own.provider), None)
    return [replace(own, can_pay=kin.can_pay, sign_in=kin.sign_in)] if own.source == "cli" and kin else []


def workspace_model() -> str:
    """The workspace's own default model, which a pick prefers where it fits (F1251); "" when none is set."""
    try:
        from core.config import load_settings

        return str(load_settings().get("model") or "").strip()
    except Exception:  # noqa: BLE001 — no settings read: no default to prefer
        return ""


#: Providers whose model ids are the person's to name (an endpoint they run, a model they pulled): its list is what the
#: endpoint answered, which can be empty while the model answers. Set up (an address, a key), any id is theirs.
OPEN_LISTED = frozenset({"openai_compatible", "local_compatible", "ollama", "huggingface"})


async def builder_model_refusal(model: Any, before: Any = None, *, has_tools: bool = False) -> tuple[str | None,
                                                                                                     str | None]:
    """`model_refusal` at a builder door, only when Synapse AI itself sets the model, in its own run (Naveen 10-30:
    builder only). The person's own doors (the CLI, MCP, the app) set what they name, as before (FF14's gate)."""
    from core.builder_tools import _current_run

    if not _current_run.get():
        return None, (str(model).strip() or None) if model is not None else None
    return await model_refusal(model, before, has_tools=has_tools)


async def model_refusal(model: Any, before: Any = None, *, has_tools: bool = False,
                        default_ok: bool = True) -> tuple[str | None, str | None]:
    """Why `model` cannot be an agent's model here, in words, or None; and the model to save (F1250). One check at
    every door Synapse AI sets one through: what the agent editor's picker lists (`model_choices`; a provider with no
    key lists nothing), a model said by its own id being that one (F959), the workspace's own default, a set-up
    provider whose ids are the person's (`OPEN_LISTED`), and its best fit here named (F1251). A model the agent had
    already is never asked about again, so an agent saved before still saves. No list read refuses nothing."""
    from core import model_choices

    said = str(model or "").strip()
    if not said:
        return None, None
    if said == str(before or "").strip() or said == workspace_model():
        return None, said
    found = await model_choices.choices()
    if model_choices.offers(found, said):
        return None, said
    if (named := model_choices.named(found, said)) is not None:
        return None, named
    if await _open_listed_ready(said):
        return None, said
    listed = "; ".join(f"{p}: {', '.join(m[:6])}" for p, m in (found or {}).items())
    best = pick("simple", has_tools=has_tools, menu=await menu(), default=workspace_model())
    fit = f" Its best fit here is {best.id} ({best.reason})." if isinstance(best, Picked) else ""
    tail = " Or leave the model out for the workspace's default." if default_ok else ""
    return f'"{said}" is not a model this workspace can use.{fit} It can use: {listed}.{tail}', None


async def _open_listed_ready(model: str) -> bool:
    """Whether `model` is on a provider whose ids are the person's, set up here (its address or key saved; Ollama's
    own list read), as a run would call it (`model_readiness`)."""
    from core.model_readiness import detect_provider_from_model, model_problem

    if detect_provider_from_model(model) not in OPEN_LISTED:
        return False
    try:
        from core.config import load_settings

        return await model_problem(dict(load_settings()), model) is None
    except Exception:  # noqa: BLE001 — not read: not known to answer, so the list decides
        return False


def stronger_than(current: str, needs: str, *, has_tools: bool, menu: list[ModelEntry],
                  long_inputs: bool = False) -> Picked | None:
    """The next real step up from `current`, with its price, for Synapse AI to offer (F1018). Below the ceiling, the
    strongest within it; only from a model at or above the ceiling, the strongest above it (SAI2's probe: from Nova
    Pro, Sonnet, not Opus). Never an unpriced one: an offer says what it costs. None when nothing is stronger.
    Where nothing within the ceiling is stronger, it is the nearest one above it (F1906): the best model within the
    ceiling had no step up at all, though an offer spends nothing by itself. Never one its maker is retiring.
    `long_inputs`: the job reads long inputs (Synapse AI itself; an agent planned for them), so a model known to hold
    less than `LONG_WINDOW` is no step up (F1591), as `pick` passes it over."""
    now = next((e for e in menu if e.id == current), None)
    fitting = [e for e in menu if e.source not in ("cli", "local") and _fits(e, needs, has_tools, long_inputs)
               and e.price_out is not None and e.id != current and not e.retiring]
    # Stronger is ahead of it in the one order (F1598), which the pick reads too.
    order = ordered([*fitting, *([now] if now is not None else [])], has_tools)
    priced = order[:next(n for n, e in enumerate(order) if e is now)] if now is not None else order
    if now is not None and _known(now):
        priced = [e for e in priced if _known(e)]  # dearer is not stronger (F1906)
    at_ceiling = now is not None and (now.price_out or 0) >= AUTO_PICK_CEILING_USD_PER_MTOK_OUT
    within = [e for e in priced if e.price_out <= AUTO_PICK_CEILING_USD_PER_MTOK_OUT]
    above = [e for e in priced if e.price_out > AUTO_PICK_CEILING_USD_PER_MTOK_OUT]
    pool = above if at_ceiling else within
    if not pool and now is not None and above:
        pool = [ordered(above, has_tools)[-1]]
    if not pool:
        return None
    best = ordered(pool, has_tools)[0]
    return Picked(best.id, f"about ${best.price_out:g} per 1M output tokens")


# ── a person's wish ─────────────────────────────────────────────────────────────────────────────────────────────────

#: A word a person uses for a family of models: what its ids hold, and the providers that serve it.
FAMILIES: dict[str, tuple[str, frozenset[str]]] = {
    "claude": ("claude", frozenset({"anthropic", "anthropic_cli"})),
    "gpt": ("gpt", frozenset({"openai", "codex_cli"})),
    "gemini": ("gemini", frozenset({"gemini", "gemini_cli"})), "nova": ("nova", frozenset()),
    "llama": ("llama", frozenset()), "mistral": ("mistral", frozenset({"mistral"})),
    "grok": ("grok", frozenset({"grok"})), "deepseek": ("deepseek", frozenset({"deepseek"})),
    "qwen": ("qwen", frozenset({"qwen"})), "kimi": ("kimi", frozenset({"moonshot"})),
    # Bedrock serves Ergo through two profiles, so its name alone names two models (F1772).
    "ergo": ("ergo", frozenset()),
}
#: Other words for a family.
_SAME = {"anthropic": "claude", "openai": "gpt", "chatgpt": "gpt", "google": "gemini"}
_CHEAPEST = {"cheapest", "cheaper", "cheap", "fastest", "faster", "smallest"}
_STRONGEST = {"strongest", "stronger", "best", "smartest", "biggest"}


def _plain(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


def _named(menu: list[ModelEntry], wish: str, words: set[str]) -> tuple[list[ModelEntry], str]:
    """Models the person named outright, and the words they named it by: the whole wish is an id or its part after a
    prefix ("nova pro", "claude-opus-4-1"), else one of their words is a part of exactly one model's id that no family
    word is ("Opus" in "put it on Opus")."""
    whole = _plain(wish)
    exact = [e for e in menu if whole and whole in {_plain(e.id)} | {_plain(e.id[i + 1:])
                                                                       for i, c in enumerate(e.id) if c in "./"}]
    if exact:
        return exact, wish.strip()
    generic = set(FAMILIES) | set(_SAME) | _CHEAPEST | _STRONGEST | {"cli", "local", "ollama", "model", "use", "the"}
    for word in sorted(words - generic, key=len, reverse=True):
        if len(word) < 4:
            continue
        hits = [e for e in menu if word in re.split(r"[-._/:]", e.id.casefold())]
        if len(hits) == 1:
            said = re.search(rf"\b{re.escape(word)}\b", wish, re.I)
            return hits, said.group(0) if said else word
    return [], ""


def resolve_wish(wish: str, needs: str, *, has_tools: bool, menu: list[ModelEntry]) -> Picked | NoModel | Ask:
    """The model a person asked for, in their words (Naveen; SAI2's probe):
    - a model they name outright ("nova pro", "Opus", its id) is theirs, even above the ceiling: its price is shown;
    - a family ("Claude", "gpt") is a kind of model: its best for the need within the ceiling, matched by name or by
      provider, and the card offers a stronger one (`stronger_than`);
    - a rule ("the cheapest", "the strongest"); a CLI or a local model when they say so, or when what they named is
      only there;
    - two families, or nothing it could mean, is a question with the menu's names. Never a guess. A model that can't
      do the job is said, with the real reason."""
    words = set(re.findall(r"[a-z0-9]+", wish.casefold()))
    names = sorted(e.id for e in menu)
    asked_kind = "cli" if "cli" in words else ("local" if words & {"local", "ollama"} else None)
    ordinary = [e for e in menu if e.source not in ("cli", "local")]
    if not ordinary:
        # No own-key or platform model at all (F1410): a wish is read among the CLI models, else the local ones.
        ordinary = [e for e in menu if e.source == "cli"] or [e for e in menu if e.source == "local"]
    kind_pool = [e for e in menu if e.source == asked_kind] if asked_kind else ordinary
    # A CLI model ranks by the list price of the model it runs (F1410, `rank_out`), never said as its cost.
    kind_pool = [replace(e, price_out=e.rank_out) if e.source == "cli" else e for e in kind_pool]

    named, named_as = _named(kind_pool, wish, words)
    if not named and not asked_kind:
        named, named_as = _named(menu, wish, words)
    if len(named) == 1:
        e = named[0]
        if not _fits(e, needs, has_tools):
            if out := _signed_out([e], needs, has_tools):
                return out
            return _no_model([e], needs, has_tools, of=e.id) if not e.can_pay else NoModel(
                f"{e.id} can't {'call tools' if has_tools and e.tools == 'none' else 'read images'}, which this agent "
                "needs.")
        return Picked(e.id, f"you asked for {named_as}")

    families = {_SAME.get(w, w) for w in words if _SAME.get(w, w) in FAMILIES}
    if len(families) > 1:
        return Ask("Which model do you mean? This workspace can use: " + ", ".join(names) + ".", names)
    if families:
        family = families.pop()
        part, providers = FAMILIES[family]
        said = next((m.group(0) for w in [family, *[k for k, v in _SAME.items() if v == family]]
                     for m in [re.search(rf"\b{w}\b", wish, re.I)] if m), family)

        def member(e: ModelEntry) -> bool:
            return part in e.id.casefold() or e.provider in providers

        members = [e for e in kind_pool if member(e)] or ([e for e in menu if member(e)] if not asked_kind else [])
        if not members:
            return Ask(f"No {said} model is available here. This workspace can use: " + ", ".join(names) + ".", names)
        fitting = [e for e in members if _fits(e, needs, has_tools)]
        if not fitting:
            return _no_model(members, needs, has_tools, of=said)
        return Picked(_by_need(fitting, needs, ceiling=True, has_tools=has_tools).id, f"you asked for {said}")

    fitting = [e for e in kind_pool if _fits(e, needs, has_tools)]
    if asked_kind:
        if not fitting:
            return _signed_out(kind_pool, needs, has_tools) or Ask(
                f"No {'CLI' if asked_kind == 'cli' else 'local'} model here can do this. This workspace can use: "
                + ", ".join(names) + ".", names)
        return Picked(_by_need(fitting, needs, ceiling=False, has_tools=has_tools).id,
                      f"you asked for {'a CLI' if asked_kind == 'cli' else 'a local'} model")
    if words & _CHEAPEST and fitting:
        return Picked(sorted(fitting, key=lambda e: _cheapest_first(e, has_tools))[0].id,
                      "you asked for the lowest-cost model")
    strongest = words & _STRONGEST or "most capable" in " ".join(re.findall(r"[a-z0-9]+", wish.casefold()))
    if strongest and fitting:
        return Picked(ordered(fitting, has_tools)[0].id, "you asked for the strongest model")
    if (words & _CHEAPEST or strongest) and (out := _signed_out(kind_pool, needs, has_tools)):
        return out  # a rule, and every model it could pick is a signed-out CLI (F1418)
    return Ask(f"I don't know which model \"{wish.strip()}\" is. This workspace can use: " + ", ".join(names) + ".",
               names)
