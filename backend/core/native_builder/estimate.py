"""What one run of a plan would cost in model calls, said on its card (D340 D3, BLD1; TRI1's spec §3.7, Naveen's
"quality and cost efficient").

The workflow the plan compiles to, priced by the walk the Run box uses (`core.orchestration.estimate`, F1889), at the
model menu's own prices (`models_menu.menu`, the source the effort check reads): so the card says before the build what
the box will say after it. A range, from the cheapest path to the dearest, each step from its own prompt. A plan's inner
workflows are priced too, once for each step that runs one, and its eval adds its judge, on its sample. A rough figure,
said as one: a note on the card, never a reason a plan cannot be built.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from core.native_builder import objects as O
from core.orchestration import estimate as walk

if TYPE_CHECKING:
    from core.native_builder.build_plan import Workspace

#: The one side a card has: whoever pays, the menu's price is what they pay.
_SIDE = "menu"


@dataclass
class Estimate:
    #: Model dollars for one run, cheapest to dearest; None when nothing on it is priced.
    low: float | None = None
    high: float | None = None
    #: A loop runs once per item, and is counted at one.
    per_item: bool = False
    #: Models it uses that the menu has no price for.
    unpriced: list[str] = field(default_factory=list)

    def words(self) -> str:
        if self.low is None or self.high is None:
            return ""
        low, high = _money(self.low), _money(self.high)
        said = f"About {low if low == high else f'{low} to {high}'} a run in model calls"
        if self.per_item:
            said += ", counting one item of each loop: more items cost more"
        said += "; code steps, and Tool steps with their inputs set, call no model"
        if self.unpriced:
            said += f" (not counted, no price here: {', '.join(sorted(set(self.unpriced)))})"
        return said + "."


def _money(dollars: float) -> str:
    return "$0" if dollars == 0 else f"${dollars:.4f}" if dollars < 0.01 else f"${dollars:.2f}"


async def of(plan: O.Plan, ws: Workspace) -> Estimate:
    """One run's model cost (see the module)."""
    from core.native_builder import models_menu as MM
    from core.native_builder.build_plan import JUDGE_TOKENS_IN, JUDGE_TOKENS_OUT, placeholder_mint
    from core.native_builder.compile import compile_plan

    menu = {e.id: e for e in await MM.menu()}

    def price_model(model: str) -> walk.ModelRate | None:
        entry = menu.get(model)
        if entry is None or entry.price_in is None or entry.price_out is None:
            return None
        return walk.ModelRate(_SIDE, entry.price_in, entry.price_out, thinks=entry.thinks)

    built = compile_plan(plan, existing_agents=dict(ws.agents), mint=placeholder_mint(), orch_id="orch_estimate")
    agents = {**ws.agents, **{a["id"]: a for a in built.agents}}
    docs, todo = [], [built]
    while todo:
        one = todo.pop(0)
        docs.append(one.orchestration)
        todo.extend(one.inner)
    steps_text = json.dumps([d.get("steps") for d in docs], default=str)

    out, low, high, priced, calls = Estimate(), 0.0, 0.0, False, False
    for doc in docs:
        got = walk.models(doc, agents=agents, workspace_model=MM.workspace_model(), price_model=price_model)
        out.unpriced += got.unpriced
        calls = calls or bool(got.models)
        if (side := got.sides.get(_SIDE)) is None:
            continue
        # The plan's own workflow runs once; one inside it, once for each step that runs it.
        times = 1 if doc is docs[0] else max(1, steps_text.count(json.dumps(doc["id"])))
        low, high, priced = low + times * side.low, high + times * side.high, True
        out.per_item = out.per_item or walk.PER_ITEM in side.open
    if plan.eval is not None and plan.eval.judge and (rate := price_model(plan.eval.judge)) is not None:
        judged = (rate.input_per_1m * JUDGE_TOKENS_IN + rate.output_per_1m * JUDGE_TOKENS_OUT) / 1_000_000
        low, high, priced = low + judged / max(1, plan.eval.judge_every), high + judged / max(1, plan.eval.judge_every), True
    if priced or not calls:
        out.low, out.high = low, high
    return out
