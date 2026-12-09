"""
Origin-aware context building for orchestration steps.

Provides:
  - TransitionContext   dataclass that describes how a step was invoked
  - build_workflow_graph_markdown()  compact workflow map for system prompt
  - build_execution_trace()       extract structured trace from SSE events
  - store_execution_memory()      persist trace in shared_state
  - get_execution_memory()        retrieve past traces for a step
  - build_transition_context()    determine origin type from run state
  - build_origin_aware_context()  construct the structured prompt + sys-prompt addition
"""
from __future__ import annotations

import datetime
import json
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from core import templating as _templating

if TYPE_CHECKING:
    from core.models_orchestration import StepConfig, OrchestrationRun
    from .engine import OrchestrationEngine


def datetime_context() -> str:
    """Return a markdown block with the current date, time, and timezone.

    Shared by every LLM-involving step so the model has consistent temporal context.
    """
    now = datetime.datetime.now().astimezone()
    tz_name = now.strftime("%Z") or str(now.tzinfo)
    return (
        "### CURRENT DATE & TIME CONTEXT\n"
        f"**Current Date:** {now.strftime('%A, %B %d, %Y')}\n"
        f"**Current Time:** {now.strftime('%I:%M %p')}\n"
        f"**Timezone:** {tz_name}\n"
    )


def _truncate(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n] + "..."


# ---------------------------------------------------------------------------
# TransitionContext
# ---------------------------------------------------------------------------

@dataclass
class TransitionContext:
    """Describes how the current step was invoked."""

    origin_type: str               # "entry" | "linear" | "evaluator" | "loop" | "human_response"
    execution_number: int = 1      # 1 = first time this step runs

    # Who handed control here
    from_step_id: str | None = None
    from_step_name: str | None = None
    from_agent_name: str | None = None

    # Evaluator-specific
    routing_decision: str | None = None    # e.g. "needs_improvement"
    routing_reasoning: str | None = None   # evaluator's explanation

    # Loop-specific
    loop_iteration: int | None = None
    loop_total: int | None = None
    #: A for-each loop (`loop_over`): each iteration is the same task for its own
    #: item, not another pass at the last output (F767).
    loop_for_each: bool = False
    loop_item: Any = None
    #: The state key the loop wrote that item to: a step naming it has chosen what it reads (F1805).
    loop_item_key: str | None = None

    # Human-specific
    human_response_key: str | None = None


def build_transition_context(
    step: "StepConfig",
    run: "OrchestrationRun",
    engine: "OrchestrationEngine",
) -> TransitionContext:
    """
    Derive the TransitionContext for `step` from current run state.
    Called by the engine right before executor.execute().
    """
    from core.models_orchestration import StepType

    # How many times has this step already run?
    exec_count = sum(1 for h in run.step_history if h["step_id"] == step.id)
    execution_number = exec_count + 1  # +1 because we're about to run it

    # Find the most recent completed step (the one that handed us control)
    last_completed = None
    for h in reversed(run.step_history):
        if h.get("status") == "completed":
            last_completed = h
            break

    from_step_id = last_completed["step_id"] if last_completed else None
    from_step_name = last_completed["step_name"] if last_completed else None
    from_agent_name = None

    # Determine origin type
    if from_step_id is None:
        origin_type = "entry"

    else:
        prev_step = engine.step_map.get(from_step_id)

        if prev_step and prev_step.type == StepType.EVALUATOR:
            # Check if the evaluator explicitly routed to this step
            decision_key = f"_routing_decision_{from_step_id}"
            if decision_key in run.shared_state:
                decision = run.shared_state[decision_key]
                target = prev_step.route_map.get(decision)
                if target == step.id:
                    routing_reasoning = run.shared_state.get(f"_routing_reasoning_{from_step_id}")
                    if prev_step.agent_id:
                        from_agent_name = engine.agent_names.get(prev_step.agent_id)
                    return TransitionContext(
                        origin_type="evaluator",
                        execution_number=execution_number,
                        from_step_id=from_step_id,
                        from_step_name=from_step_name,
                        from_agent_name=from_agent_name or from_step_name,
                        routing_decision=decision,
                        routing_reasoning=routing_reasoning,
                    )

        elif prev_step and prev_step.type == StepType.HUMAN:
            # Find the output key that holds the human response
            human_key = prev_step.output_key or "human_response"
            return TransitionContext(
                origin_type="human_response",
                execution_number=execution_number,
                from_step_id=from_step_id,
                from_step_name=from_step_name,
                human_response_key=human_key,
            )

        # NOTE: there is deliberately no `prev_step.type == StepType.LOOP` branch
        # here. A body step's loop context is built by LoopStepExecutor, which is
        # what actually knows the iteration. The only step whose *previous*
        # completed step is the loop node is the one after it on the done path —
        # which is a linear transition, not a loop one. This used to key off that
        # and told the post-loop step it was "inside a loop, iteration None of None".

        # Default: linear flow from previous step
        if prev_step and prev_step.agent_id:
            from_agent_name = engine.agent_names.get(prev_step.agent_id)
        origin_type = "linear"

    return TransitionContext(
        origin_type=origin_type,
        execution_number=execution_number,
        from_step_id=from_step_id,
        from_step_name=from_step_name,
        from_agent_name=from_agent_name,
    )


# ---------------------------------------------------------------------------
# Execution Memory
# ---------------------------------------------------------------------------

def build_execution_trace(events: list[dict]) -> dict:
    """
    Extract a structured trace from the SSE events emitted by run_agent_step().
    Keeps tool names/args/result-previews and the final response — NOT full outputs.

    Reads both spellings: the agent loop's own `tool_execution` + `args` and
    `tool_result` + `preview`, and the `tool_call` + `tool_input` shape the TOOL
    and nested-orchestration steps synthesise. Only the second was read, so
    every agent step's memory held no tool calls (F81).
    """
    tool_calls: list[dict] = []
    tools_used: list[str] = []
    turn_count = 0
    final_output = ""

    for event in events:
        etype = event.get("type", "")

        if etype in ("tool_call", "tool_execution"):
            name = event.get("tool_name") or event.get("tool") or ""
            args = event.get("tool_input") or event.get("arguments") or event.get("args") or {}
            if name and name not in tools_used:
                tools_used.append(name)
            tool_calls.append({"name": name, "args": args})

        elif etype == "tool_result":
            # Attach result preview to the last recorded call for this tool
            result_raw = str(event.get("result") or event.get("output") or event.get("preview") or "")
            preview = result_raw[:300] + ("..." if len(result_raw) > 300 else "")
            if tool_calls:
                tool_calls[-1]["result_preview"] = preview

        elif etype in ("thinking", "agent_thinking"):
            turn_count += 1

        elif etype == "final":
            final_output = event.get("response", "")

    return {
        "tool_calls": tool_calls,
        "tools_used": tools_used,
        "turn_count": turn_count,
        "final_output": final_output,
    }


def answered_human_keys(run: "OrchestrationRun", engine: "OrchestrationEngine") -> set[str]:
    """The keys a person's answer has been written to in this run (F194).

    A human step's output key is in state from the first step whenever the
    schema declares it — a default, not an answer — so presence says nothing.
    The run's history does: an answered question leaves a `completed` entry
    under the human step that asked, and the engine wrote the answer to that
    step's output key and to `human_response`. An entry under any other step
    (a nested run's question, recorded on the step that ran it) is not an
    answer written into this run's state.
    """
    keys: set[str] = set()
    for entry in run.step_history:
        if entry.get("status") != "completed":
            continue
        asker = engine.step_map.get(entry.get("step_id"))
        if asker is None or not asker.type or asker.type.value != "human":
            continue
        keys.add(asker.output_key or "human_response")
        keys.add("human_response")
    return keys


def snapshot_inputs(
    step: "StepConfig",
    run: "OrchestrationRun",
    engine: "OrchestrationEngine",
    max_chars: int = 400,
) -> dict[str, str]:
    """Capture {key: truncated_value} for every input that the prompt builder
    injects into the CONTEXT section — user_input, human-response keys, and
    declared input_keys. Used to record what the agent saw on each turn so
    `include_full_history` can re-render past inputs accurately.
    """
    snap: dict[str, str] = {}

    if "user_input" in run.shared_state:
        snap["user_input"] = _truncate(str(run.shared_state["user_input"]), max_chars)

    # Answered human keys (mirrors logic in build_origin_aware_context)
    for hkey in answered_human_keys(run, engine):
        if hkey in run.shared_state and hkey not in snap:
            snap[hkey] = _truncate(str(run.shared_state[hkey]), max_chars)

    for key in (step.input_keys or []):
        if key in run.shared_state:
            snap[key] = _truncate(str(run.shared_state[key]), max_chars)

    return snap


#: How many past executions of a step are kept. The only reader renders the
#: revision history on a rerun, and a loop or evaluator cycle is bounded well
#: under this; beyond it the entries were ballast in every checkpoint.
EXEC_MEMORY_MAX_ENTRIES = 10

#: The stored final output per execution. The renderer shows at most 800
#: characters of it (`_render_full_history`); the previous output in full is
#: read from shared_state, not from here.
EXEC_MEMORY_MAX_OUTPUT_CHARS = 2000


def store_execution_memory(
    run: "OrchestrationRun",
    step: "StepConfig",
    trace: dict,
    agent_name: str,
    transition: "TransitionContext | None" = None,
    inputs_snapshot: dict[str, str] | None = None,
) -> None:
    """Append execution trace + origin metadata to shared_state under a namespaced key.

    `transition` records what triggered this execution (evaluator decision, loop
    iteration, etc) — used by full-history rendering to show per-turn provenance.
    `inputs_snapshot` records the inputs the agent saw on this turn.

    Bounded: the last `EXEC_MEMORY_MAX_ENTRIES` executions, each with its
    final output capped. This grew without limit — every rerun appended a
    full untruncated output — and every one of those bytes rode along in
    every checkpoint and both terminal events for the rest of the run.
    """
    key = f"_exec_memory_{step.id}"
    history = run.shared_state.get(key)
    if not isinstance(history, list):
        history = []
    # `execution` numbers continue from what was recorded, not from what is
    # kept: a dropped entry is still an execution that happened.
    next_execution = (history[-1].get("execution", len(history)) + 1) if history else 1

    final_output = trace.get("final_output")
    if isinstance(final_output, str) and len(final_output) > EXEC_MEMORY_MAX_OUTPUT_CHARS:
        from .summarizer import smart_truncate
        trace = {**trace, "final_output": smart_truncate(final_output, EXEC_MEMORY_MAX_OUTPUT_CHARS)}

    origin = None
    if transition is not None:
        origin = {
            "type": transition.origin_type,
            "routing_decision": transition.routing_decision,
            "routing_reasoning": transition.routing_reasoning,
            "loop_iteration": transition.loop_iteration,
            "loop_total": transition.loop_total,
            "from_step_name": transition.from_step_name,
        }

    history.append({
        "execution": next_execution,
        "agent": agent_name,
        "origin": origin,
        "inputs": inputs_snapshot or {},
        "trace": trace,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    })
    run.shared_state[key] = history[-EXEC_MEMORY_MAX_ENTRIES:]


def get_execution_memory(run: "OrchestrationRun", step_id: str) -> list[dict]:
    """Return all recorded execution traces for a step (empty list if none)."""
    val = run.shared_state.get(f"_exec_memory_{step_id}")
    return val if isinstance(val, list) else []


# ---------------------------------------------------------------------------
# Workflow graph renderer
# ---------------------------------------------------------------------------

def build_workflow_graph_markdown(
    orch: "Orchestration",  # type: ignore[name-defined]
    current_step_id: str,
    exec_counts: dict[str, int] | None = None,
) -> str:
    """
    Build a compact markdown map of the orchestration graph.

    Traverses from entry_step_id, rendering top-level steps as numbered items.
    Branch steps inside parallel/loop blocks appear only as sub-bullets under
    their parent — never as top-level numbered steps.  Cycles are shown as
    "(retry)" references.

    `exec_counts` maps step_id → execution count; steps with count > 1 get
    a "(×N)" suffix so the LLM sees how many times each step has run.

    Example output:
        ### WORKFLOW: Research Mid term stock
        Goal: Analyse and research mid term stocks

        #### Steps
        1. **Parallel Step** [parallel]
           ├─ Branch 1: Stock Analyser Alpha → `analysis_1`
           └─ Branch 2: Stock analyser beta → `analysis_2`   ← YOU ARE HERE
        2. **Merge Step** [merge] → `all_resources`
        3. **Final Verdict** [llm] → `final_result`
    """
    from core.models_orchestration import StepType

    step_map = {s.id: s for s in orch.steps}

    def _type_val(step) -> str:
        """Always return the plain string value (e.g. 'parallel'), never the enum repr."""
        t = step.type
        return t.value if hasattr(t, "value") else str(t)

    # ------------------------------------------------------------------
    # Walk the graph to determine top-level display order.
    # Branch steps (inside parallel/loop) are added to `seen` but NOT to
    # `ordered_ids` so they don't appear as numbered top-level steps.
    # ------------------------------------------------------------------
    ordered_ids: list[str] = []
    seen: set[str] = set()

    def _mark_branch_seen(step_id: str, stop_at: str | None) -> None:
        """Recursively mark branch body steps as seen without numbering them."""
        if not step_id or step_id in seen or step_id == stop_at or step_id not in step_map:
            return
        seen.add(step_id)
        _mark_branch_seen(step_map[step_id].next_step_id or "", stop_at)

    def _walk(step_id: str) -> None:
        if not step_id or step_id in seen or step_id not in step_map:
            return
        seen.add(step_id)
        ordered_ids.append(step_id)
        step = step_map[step_id]
        t = _type_val(step)

        if t == StepType.EVALUATOR.value and step.route_map:
            for target in step.route_map.values():
                if target and target not in seen:
                    _walk(target)

        elif t == StepType.PARALLEL.value and step.parallel_branches:
            # Mark every branch step as seen so they won't become top-level
            for branch in step.parallel_branches:
                for bid in branch:
                    _mark_branch_seen(bid, step.next_step_id)
            _walk(step.next_step_id or "")

        elif t == StepType.LOOP.value and step.loop_step_ids:
            for bid in step.loop_step_ids:
                _mark_branch_seen(bid, step.next_step_id)
            _walk(step.next_step_id or "")

        else:
            _walk(step.next_step_id or "")

    _walk(orch.entry_step_id)

    # Append anything not reachable from entry (shouldn't happen in valid graphs)
    for s in orch.steps:
        if s.id not in seen:
            ordered_ids.append(s.id)

    num: dict[str, int] = {sid: i + 1 for i, sid in enumerate(ordered_ids)}

    # ------------------------------------------------------------------
    # Render
    # ------------------------------------------------------------------
    lines: list[str] = [f"### WORKFLOW: {orch.name}"]
    if orch.description:
        lines.append(f"Goal: {orch.description}")
    lines.append("")
    lines.append("#### Steps")

    counts = exec_counts or {}

    for sid in ordered_ids:
        step = step_map[sid]
        t = _type_val(step)
        here = "   ← YOU ARE HERE" if sid == current_step_id else ""
        out = f" → `{step.output_key}`" if step.output_key else ""
        run_count = counts.get(sid, 0)
        runs = f" (×{run_count})" if run_count > 1 else ""

        if t == StepType.END.value:
            lines.append(f"{num[sid]}. **{step.name}** [END]{runs}{here}")
            continue

        lines.append(f"{num[sid]}. **{step.name}** [{t}]{out}{runs}{here}")

        # Evaluator: named routes with cycle detection
        if t == StepType.EVALUATOR.value and step.route_map:
            items = list(step.route_map.items())
            for idx, (decision, target_id) in enumerate(items):
                connector = "└─" if idx == len(items) - 1 else "├─"
                if target_id is None:
                    lines.append(f'   {connector} "{decision}" → [END]')
                elif target_id in num:
                    target_name = step_map[target_id].name
                    suffix = " (retry)" if num[target_id] <= num[sid] else ""
                    lines.append(f'   {connector} "{decision}" → {target_name}{suffix}')
                else:
                    lines.append(f'   {connector} "{decision}" → {target_id}')

        # Parallel: show each branch step with its output key
        elif t == StepType.PARALLEL.value and step.parallel_branches:
            all_branches = step.parallel_branches
            for b_idx, branch in enumerate(all_branches):
                connector = "└─" if b_idx == len(all_branches) - 1 else "├─"
                branch_parts = []
                for bid in branch:
                    if bid not in step_map:
                        continue
                    bs = step_map[bid]
                    bs_out = f" → `{bs.output_key}`" if bs.output_key else ""
                    bs_here = "   ← YOU ARE HERE" if bid == current_step_id else ""
                    branch_parts.append(f"{bs.name}{bs_out}{bs_here}")
                lines.append(f"   {connector} Branch {b_idx + 1}: {' → '.join(branch_parts)}")

        # Loop: show body with iteration count
        elif t == StepType.LOOP.value and step.loop_step_ids:
            body_names = " → ".join(
                step_map[bid].name for bid in step.loop_step_ids if bid in step_map
            )
            lines.append(f"   └─ body ({step.loop_count}×): {body_names}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Prompt builders
# ---------------------------------------------------------------------------

def _origin_label(origin: dict | None, execution: int) -> str:
    """Human-readable label for what triggered a memorised execution."""
    if not origin:
        return "initial invocation" if execution == 1 else "re-invocation"
    otype = origin.get("type")
    if otype == "entry" or execution == 1:
        return "initial invocation"
    if otype == "evaluator":
        decision = origin.get("routing_decision")
        if decision:
            return f'evaluator routed back: "{decision}"'
        return "evaluator routed back"
    if otype == "loop":
        it = origin.get("loop_iteration")
        total = origin.get("loop_total")
        if it and total:
            return f"loop iteration {it} of {total}"
        if it:
            return f"loop iteration {it}"
        return "loop iteration"
    if otype == "human_response":
        return "after human input"
    if otype == "linear":
        prev = origin.get("from_step_name")
        return f'after "{prev}" (linear)' if prev else "linear re-entry"
    return otype or "re-invocation"


def _render_full_history(memory: list[dict], skip_last_output: bool = False) -> str:
    """Render every recorded turn as inputs -> tools -> output.

    `skip_last_output`: when the caller is also rendering the most recent
    turn's output as a standalone YOUR PREVIOUS OUTPUT section, set this to
    True so the history doesn't duplicate that body. The last turn still
    shows its tools/inputs/label; only the Output: block is replaced with
    a pointer back to the standalone section.
    """
    lines: list[str] = ["## REVISION HISTORY (all prior turns)"]
    last_idx = len(memory) - 1
    for idx, entry in enumerate(memory):
        execution = entry.get("execution", 0)
        origin = entry.get("origin") or {}
        label = _origin_label(origin, execution)
        lines.append(f"\n### Turn {execution} - {label}")

        # Inputs at the time of this turn
        inputs = entry.get("inputs") or {}
        if inputs:
            lines.append("Inputs:")
            for k, v in inputs.items():
                lines.append(f"  - {k}: {v}")

        # Evaluator feedback that triggered this turn (if any)
        reasoning = origin.get("routing_reasoning")
        if reasoning:
            lines.append(f'Evaluator feedback: "{reasoning}"')

        # Tool calls
        trace = entry.get("trace") or {}
        tool_calls = trace.get("tool_calls") or []
        if tool_calls:
            lines.append(f"Tools used ({len(tool_calls)} calls):")
            lines.append(_format_tool_calls(tool_calls))
        else:
            tools_used = trace.get("tools_used") or []
            if tools_used:
                lines.append(f"Tools used: {', '.join(tools_used)}")
            else:
                lines.append("Tools used: (none)")

        # Final output produced on that turn
        final_out = str(trace.get("final_output") or "")
        if final_out:
            if skip_last_output and idx == last_idx:
                lines.append("Output: (see YOUR PREVIOUS OUTPUT section above)")
            else:
                if len(final_out) > 800:
                    from .summarizer import smart_truncate
                    final_out = smart_truncate(final_out, 800)
                lines.append(f"Output:\n{final_out}")

    return "\n".join(lines)


def _render_last_attempt(last: dict) -> str:
    """Render only the most recent turn (legacy behavior when include_full_history is off)."""
    trace = last.get("trace", {})
    lines = ["## YOUR PREVIOUS WORK ON THIS TASK"]
    tool_calls = trace.get("tool_calls", [])
    if tool_calls:
        lines.append(
            f"Tools used ({len(tool_calls)} calls):\n"
            + _format_tool_calls(tool_calls)
        )
    else:
        tools_used = trace.get("tools_used", [])
        if tools_used:
            lines.append(f"Tools used: {', '.join(tools_used)}")
        else:
            lines.append("No tools were used.")
    return "\n".join(lines)


def _format_tool_calls(tool_calls: list[dict]) -> str:
    """Format tool call list into a compact readable block."""
    lines = []
    for tc in tool_calls:
        name = tc.get("name", "?")
        args = tc.get("args", {})
        # Show first arg value or stringify compactly
        if isinstance(args, dict) and args:
            first_key, first_val = next(iter(args.items()))
            arg_str = f'{first_key}="{str(first_val)[:80]}"'
            if len(args) > 1:
                arg_str += f" (+{len(args)-1} more)"
        else:
            arg_str = str(args)[:80]
        preview = tc.get("result_preview", "")
        line = f"  - {name}({arg_str})"
        if preview:
            line += f" → {preview[:120]}"
        lines.append(line)
    return "\n".join(lines)


#: The keys a Loop that ran zero times left, each with why (F1622): its body steps' keys (set to `[]`, the shape
#: they hold after iterations, with none) and its own output. A model's prompt, a step's context and a person's text read
#: such a key as the sentence; a condition, code and set arguments read the data. Private (`_loop_`), never public.
LOOP_RAN_ZERO = "_loop_ran_zero__notes"


def ran_zero(state: dict, key: str) -> str | None:
    """Why `key` holds nothing, when a Loop that ran zero times left it so and nothing has written it since."""
    said = (state.get(LOOP_RAN_ZERO) or {}).get(key) if isinstance(state, dict) else None
    return said if said and state.get(key) in ([], {}) else None


#: What an input key held of a long value before F1678; it never holds less, on a window whose read share is smaller.
INPUT_KEY_MIN = 5_000


def _input_share() -> int:
    """What a step's input key holds of a long value (F1678): its model's read share, which its step set while it
    builds the prompt (`step_refs.reading`) and to which a saved output its prompt references is inlined; the vault's
    read cap otherwise. Never under `INPUT_KEY_MIN`, so a small window's step reads no less than it did."""
    from core.step_refs import read_cap_now
    from core.vault import READ_CAP

    return max(INPUT_KEY_MIN, read_cap_now() or READ_CAP)


def _format_context_value(
    key: str,
    val,
    label: str,
    max_chars: int = 5000,
) -> str:
    """Format a single shared_state value for inclusion in the prompt.

    Format:
        ### <key>
        Source: <producer agent or upstream description>
        <value>

    The bare key (no brackets) is used as the header so the heading cannot be
    visually confused with `{{ state.<key> }}` template placeholders. The Source
    line carries provenance (which agent / step produced this value).
    """
    from core.step_refs import for_prompt, is_ref

    # List values from loop/parallel accumulation
    if isinstance(val, list) and val and isinstance(val[0], dict) and "result" in val[0]:
        parts = []
        for entry in val:
            iteration = entry.get("iteration", entry.get("run", ""))
            agent = entry.get("agent", "")
            result = entry.get("result", "")
            result_str = for_prompt(result, max_chars) if is_ref(result) else str(result)
            if not is_ref(result) and len(result_str) > max_chars:
                from .summarizer import smart_truncate
                result_str = smart_truncate(result_str, max_chars)
            iter_suffix = f" (iteration {iteration})" if iteration else ""
            source = f"{agent} → {key}" if agent else f"loop accumulator → {key}"
            parts.append(f"### {key}{iter_suffix}\nSource: {source}\n{result_str}")
        return "\n\n".join(parts)

    if is_ref(val):
        val_str = for_prompt(val, max_chars)  # a saved output: inline if it fits, else its file (D339 P4)
    else:
        val_str = str(val)
        if len(val_str) > max_chars:
            from .summarizer import smart_truncate
            val_str = smart_truncate(val_str, max_chars)
    source = label if label and label != key else "shared state"
    return f"### {key}\nSource: {source}\n{val_str}"


#: The step prompt's references, `{{ … }}` (`templating.REF`): `{{ state.x }}`, the one form of a reference to state
#: (F1252: an older `{state.x}` is written so as the step is read), and `{{ global.x }}`.
_TASK_REF = _templating.REF


def _fill_task_template(template: str, shared_state: dict, global_variables: dict, *,
                        read_cap: int | None = None, as_values: bool = False,
                        unwritten_in_words: bool = False) -> str:
    """`{{ global.x }}` and `{{ state.x }}`, in one pass: the one path a model's prompt is filled in by (an Agent's,
    an LLM's, a Tool's, a Workflow's input and an Evaluator's prompt and route descriptions, F1536), and a Retrieve's
    query and a Browser step's inputs (`as_values`).

    One pass, because two were a leak (F19): a pass that wrote a state value into the text before `templating.render`
    read it let a crawled page or a model answer holding `{{ global.KEY }}` reach the next step — and the run log —
    as the secret. A `re.sub` never scans what it inserted, so a value is a value: a state value holding
    `{{ global.KEY }}`, or a global value holding a reference, reaches the model as those words. An object renders
    as JSON.

    A model never reads a placeholder (F1536, Naveen 11-11): an unknown `{{ global.x }}`, or a wrong path inside a
    state key that is set, is said in words (`_not_there`), where it was left as written and a model read it as text.
    A bare `{{ x }}`, with no `state.` or `global.`, is left as written: a prompt may show a model a template. A value
    (`as_values`) keeps the reference as written, as before: it is typed into a site or searched for, not read.

    A state key no step has written yet reads empty (U74): this is a model's prompt, and on a feedback loop's first
    pass the writer's `{{ state.feedback }}` reached the model as those words, which it echoed into its draft. A
    declared default already fills the key (`_init_state`). So a field of a key that holds only its empty default
    (`""`, `{}`, `[]`) reads empty too: nothing has written it either (SAI2-P2; the change planner's "what happened on
    the first pass" read as template text on its first). `unwritten_in_words` says so instead, for an Evaluator, which
    judges on what it reads and writes no draft (F1536). A person's text — a Human or a Print step's — says it so too
    (`steps.render_state_refs`, F1556).

    A step output saved to the vault (`core.step_refs`, D339 P4) is inline when it fits `read_cap`, this step's read
    share (`context_budget`; by default the one its step set, `step_refs.reading`), and otherwise the file and how to
    read it; a field of one is its value. `as_values` fills in what a saved output holds, whatever its size: text
    typed into a site or searched for is a value, not a prompt.
    """
    from core.step_refs import for_prompt, is_ref, read_cap_now, resolved
    from core.vault import READ_CAP

    cap = read_cap or read_cap_now() or READ_CAP

    def _ref_text(ref: dict) -> str:
        if as_values:
            value = resolved(ref)
            return value if isinstance(value, str) else _templating._text(value)
        return for_prompt(ref, cap)

    context = {"global": global_variables, "state": shared_state}

    def _sub(match: re.Match) -> str:
        reference = match.group(1)
        parts = reference.split(".")
        if parts[0] == "state" and len(parts) > 1 and not as_values and (said := ran_zero(shared_state, parts[1])):
            return f"(nothing: {said})"
        if parts[0] == "state" and len(parts) > 1:
            top = shared_state.get(parts[1])
            if top is None or (len(parts) > 2 and top in ("", {}, [])):
                return f"(no value yet: no step has written state.{parts[1]})" if unwritten_in_words else ""
        if as_values or parts[0] not in ("state", "global") or len(parts) < 2:
            return _templating.render(match.group(0), context, refs=_ref_text)
        found, value = _templating.lookup(reference, context, keep_ref=True)
        if not found:
            return _not_there(parts, context)
        return _ref_text(value) if is_ref(value) else _templating._text(value)

    return _TASK_REF.sub(_sub, template)


def _not_there(parts: list[str], context: dict) -> str:
    """What a model reads for `{{ state.a.b }}` or `{{ global.x }}` that names nothing (F1536): where the path stops,
    in words, never braces, so it is never read as a reference again and a model never takes it for a template."""
    namespace, path = parts[0], parts[1:]
    depth = len(path)
    for depth in range(1, len(path) + 1):
        found, _ = _templating._walk(context.get(namespace), path[:depth])
        if not found:
            break
    if namespace == "global" and depth == 1:
        return f"(no value: no variable named '{path[0]}')"
    return f"(no value: {'.'.join([namespace, *path[:depth - 1]])} has no '{path[depth - 1]}')"


def build_origin_aware_context(
    step: "StepConfig",
    run: "OrchestrationRun",
    engine: "OrchestrationEngine",
    transition: TransitionContext,
    *,
    prompt_template: str | None = None,
) -> tuple[str, str, str]:
    """
    Build (prompt, system_prompt_extra, system_prompt_prefix) for an
    agent/tool/llm step using the structured, origin-aware format.

    Returns three strings:
      prompt               full user-turn message to send to the LLM
      system_prompt_extra  short orchestration-awareness block APPENDED to
                           the agent's system prompt (can be empty)
      system_prompt_prefix iteration banner PREPENDED to the system prompt
                           on re-runs (execution_number > 1); empty otherwise
    """
    sections: list[str] = []
    is_rerun = transition.execution_number > 1
    # A for-each iteration is its item's task, run afresh: the refine-your-last-
    # output framing below is for loops that go round on their own output. Told
    # "produce the next item … don't silently re-emit", Claude Haiku invented the
    # next order ids instead of the item it was given (F767).
    for_each = transition.origin_type == "loop" and transition.loop_for_each

    # ------------------------------------------------------------------
    # Section: ROLE
    # ------------------------------------------------------------------
    orch_name = engine.orch.name
    step_name = step.name
    output_key = step.output_key or "(no output key set)"

    role_lines = [
        f"## YOUR ROLE IN THIS WORKFLOW",
        f"Workflow: \"{orch_name}\"",
        f"Step: \"{step_name}\"",
        f"Your output will be stored as: \"{output_key}\"",
    ]

    if transition.origin_type == "entry":
        role_lines.append("You are the first step — no prior steps have run.")
    elif transition.origin_type == "linear":
        prev = transition.from_step_name or transition.from_step_id or "previous step"
        agent = transition.from_agent_name
        invoked_by = f"\"{prev}\"" + (f" (agent: {agent})" if agent else "")
        role_lines.append(f"Invoked after: {invoked_by} (linear flow).")
    elif transition.origin_type == "evaluator":
        role_lines.append(
            f"This is execution #{transition.execution_number} of this step."
        )
        role_lines.append(
            f"You were sent back by evaluator \"{transition.from_step_name}\"."
        )
    elif transition.origin_type == "loop":
        iter_str = (
            f"Loop iteration {transition.loop_iteration} of {transition.loop_total}"
            if transition.loop_iteration and transition.loop_total
            else "Loop iteration"
        )
        role_lines.append(f"{iter_str}. Invoked by loop step \"{transition.from_step_name}\".")
    elif transition.origin_type == "human_response":
        role_lines.append(
            f"Invoked after human input step \"{transition.from_step_name}\"."
        )

    sections.append("\n".join(role_lines))

    # ------------------------------------------------------------------
    # Section: MAIN GOAL (always present)
    # The user's original request is the root of every step in this
    # workflow. Keep it at the top of every prompt so re-runs, branching,
    # and deep step chains do not lose sight of what we are ultimately
    # solving for. Sourced from run.shared_state["user_input"] which
    # the engine seeds on the first step.
    # ------------------------------------------------------------------
    main_goal = run.shared_state.get("user_input")
    if main_goal:
        goal_text = str(main_goal).strip()
        if len(goal_text) > 2000:
            from .summarizer import smart_truncate
            goal_text = smart_truncate(goal_text, 2000)
        sections.append(
            "## MAIN GOAL (original user request)\n"
            "Everything this workflow does exists to solve this. "
            "Keep it in mind when deciding what to produce:\n\n"
            f"{goal_text}"
        )

    # ------------------------------------------------------------------
    # Section: CONVERSATION SO FAR (a workflow chatted with as an agent)
    # The turns before this message, from `state.history` (F260). Every
    # message used to start a run that knew nothing of the ones before it, so
    # "what amount did I say?" had no answer. Beside MAIN GOAL, in every model
    # step: the step that answers a follow-up is seldom the first.
    # ------------------------------------------------------------------
    conversation = _conversation_block(run.shared_state.get("history"))
    if conversation:
        sections.append(conversation)

    # ------------------------------------------------------------------
    # Section: THIS ITERATION'S ITEM (a for-each loop's body, every iteration)
    # ------------------------------------------------------------------
    item_block = _loop_item_block(step, engine, transition) if for_each else ""
    if item_block:
        sections.append(item_block)

    # ------------------------------------------------------------------
    # Section: WHY YOU ARE RUNNING AGAIN (any re-run, any origin)
    # ------------------------------------------------------------------
    if is_rerun:
        why_lines = [
            "## WHY YOU ARE RUNNING AGAIN",
            f"This is execution #{transition.execution_number} of this step.",
        ]
        if transition.origin_type == "evaluator":
            if transition.routing_decision:
                why_lines.append(f"Evaluator decision: \"{transition.routing_decision}\"")
            if transition.routing_reasoning:
                why_lines.append(f"Evaluator reasoning: {transition.routing_reasoning}")
            why_lines.append(
                "An evaluator reviewed your previous output and routed you back. "
                "See HOW TO PROCEED below."
            )
        elif for_each:
            why_lines = [
                "## WHY YOU ARE RUNNING AGAIN",
                f"This loop runs this step once for each item of a list "
                f"(iteration {transition.loop_iteration} of {transition.loop_total}). "
                + ("This iteration's item is above." if item_block
                   else f"This iteration's item is: {_item_text(transition.loop_item)[:_ITEM_LINE]}"),
            ]
        elif transition.origin_type == "loop":
            iter_str = (
                f"iteration {transition.loop_iteration} of {transition.loop_total}"
                if transition.loop_iteration and transition.loop_total
                else f"iteration #{transition.execution_number}"
            )
            why_lines.append(
                f"You are inside a loop ({iter_str}). See HOW TO PROCEED below."
            )
        else:
            why_lines.append(
                "The workflow has routed control back to this step. See HOW TO PROCEED below."
            )
        sections.append("\n".join(why_lines))

    # ------------------------------------------------------------------
    # Section: YOUR PREVIOUS OUTPUT (any re-run)
    # ------------------------------------------------------------------
    if is_rerun and not for_each and step.output_key and step.output_key in run.shared_state:
        prev_out = str(run.shared_state[step.output_key])
        if len(prev_out) > 2000:
            from .summarizer import smart_truncate
            prev_out = smart_truncate(prev_out, 2000)
        sections.append(
            "## YOUR PREVIOUS OUTPUT\n"
            "This is what you produced last turn. Read it before responding:\n\n"
            f"{prev_out}"
        )

    # ------------------------------------------------------------------
    # Section: YOUR PREVIOUS WORK / REVISION HISTORY (on any re-invocation)
    # ------------------------------------------------------------------
    if is_rerun and not for_each:
        memory = get_execution_memory(run, step.id)
        if memory:
            use_full = (
                step.include_full_history
                if step.include_full_history is not None
                else True
            )
            # Detect whether the standalone YOUR PREVIOUS OUTPUT section was
            # rendered above (same condition used there). If so, avoid
            # duplicating the most recent turn's body in the history.
            previous_output_rendered = bool(
                step.output_key and step.output_key in run.shared_state
            )
            if use_full:
                # With only one prior turn, the history would just restate
                # YOUR PREVIOUS OUTPUT under a turn label. Skip it then.
                if len(memory) > 1:
                    sections.append(_render_full_history(
                        memory, skip_last_output=previous_output_rendered
                    ))
            else:
                # Last-attempt mode shows only tools/inputs (no output body),
                # so it never duplicates YOUR PREVIOUS OUTPUT.
                sections.append(_render_last_attempt(memory[-1]))

    # ------------------------------------------------------------------
    # Section: HUMAN INPUT (when invoked after a human step)
    # ------------------------------------------------------------------
    if transition.origin_type == "human_response" and transition.human_response_key:
        hkey = transition.human_response_key
        human_val = run.shared_state.get(hkey)
        if human_val:
            sections.append(
                f"## HUMAN INPUT\n"
                f"The user provided the following response:\n{human_val}"
            )

    # ------------------------------------------------------------------
    # Section: PREVIOUS ITERATIONS (loop context)
    # ------------------------------------------------------------------
    if transition.origin_type == "loop" and step.output_key:
        loop_key = f"_loop_{step.output_key}"
        loop_results = run.shared_state.get(loop_key, [])
        if loop_results:
            iter_lines = ["## EARLIER ITEMS (context only)",
                          "What this step produced for the list's earlier items. They are not a "
                          "sequence to continue."] if for_each else ["## PREVIOUS ITERATIONS"]
            for entry in loop_results[-5:]:  # last 5 to keep it manageable
                it = entry.get("iteration", "?")
                res = str(entry.get("result", ""))[:200]
                iter_lines.append(f"Iteration {it}: {res}")
            sections.append("\n".join(iter_lines))

    # ------------------------------------------------------------------
    # Section: CONTEXT FROM PREVIOUS STEPS
    # ------------------------------------------------------------------
    context_parts = []

    # NOTE: user_input is rendered at the top under "## MAIN GOAL" so it is
    # not duplicated here. If a step explicitly lists user_input in its
    # input_keys, the explicit-input loop below will skip it for the same
    # reason.

    # Human response keys: every key a person has answered in this run, unless
    # the step lists it itself. Not one that only holds its schema default —
    # "Source: human response {}" before anyone was asked told the model a
    # person had answered (F194).
    for hkey in sorted(answered_human_keys(run, engine)):
        if (
            hkey in run.shared_state
            and hkey not in (step.input_keys or [])
            and hkey != "user_input"
        ):
            val = str(run.shared_state[hkey])
            if len(val) > 3000:
                from .summarizer import smart_truncate
                val = smart_truncate(val, 3000)
            context_parts.append(f"### {hkey}\nSource: human response\n{val}")

    # Explicitly declared input_keys (skip user_input — shown under MAIN GOAL)
    for key in (step.input_keys or []):
        if key not in run.shared_state or key == "user_input":
            continue
        if said := ran_zero(run.shared_state, key):
            context_parts.append(f"### {key}\nNothing: {said}.")
            continue
        val = run.shared_state[key]
        label = key
        producer = next(
            (s for s in engine.step_map.values() if s.output_key == key), None
        )
        if producer and producer.agent_id and producer.agent_id in engine.agent_names:
            label = f"{engine.agent_names[producer.agent_id]} → {key}"
        # Up to its model's read share, as a saved output its prompt references is (F1678): a fixed 5,000 cut a draft's
        # middle out, and a step revising it wrote placeholders for what it could not see.
        context_parts.append(_format_context_value(key, val, label, max_chars=_input_share()))

    if context_parts:
        sections.append("## CONTEXT FROM PREVIOUS STEPS\n" + "\n\n".join(context_parts))

    # ------------------------------------------------------------------
    # Section: HOW TO PROCEED (any re-run)
    # Loose framing: agent decides between refine / redo / push back. The
    # only firm requirement is that the new output explain the change (or
    # the deliberate non-change) relative to the previous attempt.
    # ------------------------------------------------------------------
    if is_rerun:
        if for_each:
            proceed_block = (
                "## HOW TO PROCEED\n"
                "Do the task below for this iteration's item only. The earlier items are "
                "there for context: do not continue their sequence or repeat their work."
            )
        elif transition.origin_type == "loop":
            proceed_block = (
                "## HOW TO PROCEED\n"
                "This is another iteration of a loop. Your previous iteration's output and "
                "any sibling iterations are shown above.\n\n"
                "Use your judgement: produce the next item, refine, or take a different angle. "
                "Just don't silently re-emit what you produced before.\n\n"
                "At the top of your output, include a brief note (1-3 lines) explaining what "
                "this iteration adds or changes relative to the previous one."
            )
        else:
            proceed_block = (
                "## HOW TO PROCEED\n"
                "You are running this step again. Your previous output and the reason for re-running "
                "are shown above. Read them before responding.\n\n"
                "You decide how to respond — any of these are valid:\n"
                "  - Refine the previous output (small targeted edits).\n"
                "  - Redo it from scratch if it was fundamentally off.\n"
                "  - Push back if you believe the feedback is mistaken: explain why and either "
                "defend the previous output or propose a different correction.\n\n"
                "Whichever path you take, include a brief reasoning note at the top of your output "
                "(1-3 lines) that explains:\n"
                "  - What changed from your previous output (or why you kept it), and\n"
                "  - Why you believe this is the right response to the feedback."
            )
        sections.append(proceed_block)

    # ------------------------------------------------------------------
    # Section: TASK (first run) / ORIGINAL TASK reference (re-run)
    # ------------------------------------------------------------------
    # The step's template — handed in by `build_step_prompt` with its `@[path]`
    # mentions already masked — rendered in one pass (`_fill_task_template`):
    # `{{ state.x }}` and `{{ global.x }}`, the double-brace family
    # shared with tools and system prompts (core/templating.py). A step with no
    # template takes the run's input as typed: the input is a value, not a
    # template (D97, as D95 ruled for `@[path]`), so text that an agent, a
    # channel or a parent run put there is never rendered.
    task_text = _task_text(step, run, engine, prompt_template)

    if is_rerun and not for_each:
        task_header = "## ORIGINAL TASK (reference only)"
        task_suffix = (
            "\n\nThis is the original task statement, included for reference. "
            "Use it together with YOUR PREVIOUS OUTPUT and HOW TO PROCEED above to decide your response."
        )
    else:
        task_header = "## TASK"
        task_suffix = ""
        if transition.origin_type == "human_response":
            task_suffix = "\n\nIncorporate the human's input above."

    sections.append(f"{task_header}\n{task_text}{task_suffix}")

    # ------------------------------------------------------------------
    # Assemble final prompt
    # ------------------------------------------------------------------
    prompt = "\n\n---\n\n".join(sections)

    # ------------------------------------------------------------------
    # System prompt addition — workflow graph + step position
    # (Date/time is injected separately by build_system_prompt for every
    # agent including orchestration steps — do not duplicate it here.)
    # ------------------------------------------------------------------
    # Count completed executions per step for the graph (×N badges).
    exec_counts: dict[str, int] = {}
    for h in run.step_history:
        sid = h.get("step_id")
        if sid:
            exec_counts[sid] = exec_counts.get(sid, 0) + 1
    # Use execution_number for the active step (counts this in-flight run).
    if is_rerun:
        exec_counts[step.id] = transition.execution_number

    graph_md = build_workflow_graph_markdown(engine.orch, step.id, exec_counts)
    sys_lines = [
        graph_md,
        "",
        f"You are currently executing step **\"{step_name}\"** (execution #{transition.execution_number}).",
        f"Your output will be stored as: `{output_key}`",
    ]
    # An Agent step's output is its final answer, nothing else (F1677): one that a later step reads is told so, as a
    # site reader that fetched 160K and answered with a status line left the next step to guess.
    from core.orchestration.state_reads import read_by_another

    if getattr(step.type, "value", step.type) == "agent" and read_by_another(output_key, engine.orch.steps,
                                                                             but=step.id):
        sys_lines.append(f"A later step reads `{output_key}`, and your final answer is all it gets: put what you "
                         "found in the answer itself (or name the file you saved it to), never only a status such as "
                         "\"done\".")
    if transition.origin_type == "evaluator":
        sys_lines.append(
            f"You are revising your previous output based on evaluator feedback "
            f"(\"{transition.routing_decision}\")."
        )
    called_from = _called_from_block(getattr(engine, "caller", None))
    if called_from:
        sys_lines += ["", called_from]
    system_prompt_extra = "\n".join(sys_lines)

    # ------------------------------------------------------------------
    # System prompt PREFIX: iteration banner (re-runs only).
    # Prepended to the system prompt so a long agent role description
    # cannot drown out the iteration signal.
    # ------------------------------------------------------------------
    system_prompt_prefix = ""
    if is_rerun and for_each:
        system_prompt_prefix = (
            "LOOP ITEM - READ BEFORE RESPONDING\n"
            f"This step runs once for each item of a list; this is iteration "
            f"{transition.loop_iteration} of {transition.loop_total}. Do the task in the "
            "user message for this iteration's item."
        )
    elif is_rerun:
        why_short = ""
        if transition.origin_type == "evaluator" and transition.routing_decision:
            why_short = f" (evaluator routed back: \"{transition.routing_decision}\")"
        elif transition.origin_type == "loop" and transition.loop_iteration:
            why_short = f" (loop iteration {transition.loop_iteration})"
        system_prompt_prefix = (
            "ITERATION CONTEXT - READ BEFORE RESPONDING\n"
            f"You are on execution #{transition.execution_number} of step "
            f"\"{step_name}\"{why_short}. This is NOT your first attempt.\n"
            "In the user message below, read YOUR PREVIOUS OUTPUT, WHY YOU ARE RUNNING AGAIN, "
            "and HOW TO PROCEED. Then decide how to respond — refine, redo, or push back on the "
            "feedback if you think it is mistaken. Whichever you choose, start your output with a "
            "brief reasoning note explaining what changed (or why you kept the previous output)."
        )

    return prompt, system_prompt_extra, system_prompt_prefix


#: What a re-run's one line holds of an item the step reads for itself.
_ITEM_LINE = 500


def _item_text(item: Any) -> str:
    """A for-each item as the prompt names it: text as written, anything else as JSON."""
    if isinstance(item, str):
        return item
    try:
        return json.dumps(item, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(item)


def _loop_item_block(step: "StepConfig", engine: "OrchestrationEngine", transition: TransitionContext) -> str:
    """A for-each loop's item for a body step that reads none of it (F1805), on every iteration.

    Such a step has only the run's own input to go on: a Tool step with no prompt had its call written by a model that
    never saw the email it was sending. A step that names the item, or a part of it, has chosen what it reads, so it
    gets no second copy. The item comes whole, up to what an input key holds, as a cut draft would be sent cut. A
    model step that works from another step's answer gets a short copy: a loop over long documents that writes a
    headline from each summary should not pay for each document twice.
    """
    from core.step_refs import for_prompt, is_ref

    from .state_reads import prompt_reads

    kind = getattr(step.type, "value", step.type)
    reads = prompt_reads({"type": kind, "prompt_template": step.prompt_template}) | set(step.input_keys or [])
    if transition.loop_item_key in reads:
        return ""
    answers = {s.output_key for s in engine.step_map.values() if s.output_key}
    cap = _input_share() if kind == "tool" or not reads & answers else INPUT_KEY_MIN
    item = transition.loop_item
    if is_ref(item):
        text = for_prompt(item, cap)
    else:
        text = _item_text(item)
        if len(text) > cap:
            from .summarizer import smart_truncate
            text = smart_truncate(text, cap)
    return f"## THIS ITERATION'S ITEM\n{text}"


#: What "Conversation so far" may cost a prompt: per message, and in all.
_TURN_CHARS = 1000
_CONVERSATION_CHARS = 6000


def _conversation_block(history) -> str:
    """The conversation before this message, newest kept when it must be cut (F260)."""
    if not isinstance(history, list) or not history:
        return ""
    lines: list[str] = []
    used = 0
    for message in reversed(history):
        if not isinstance(message, dict) or not message.get("content"):
            continue
        who = "User" if message.get("role") == "user" else "You (the workflow)"
        text = _truncate(str(message["content"]).strip(), _TURN_CHARS)
        line = f"**{who}:** {text}"
        if used + len(line) > _CONVERSATION_CHARS:
            break
        lines.append(line)
        used += len(line)
    if not lines:
        return ""
    return ("## CONVERSATION SO FAR\n"
            "Earlier messages in this conversation, oldest first. The MAIN GOAL above is the "
            "latest message.\n\n" + "\n\n".join(reversed(lines)))


def _task_text(step, run, engine, prompt_template: str | None = None) -> str:
    """The step's task: its template rendered in one pass, or the run's input as typed."""
    if prompt_template is None:
        prompt_template = step.prompt_template
    if prompt_template:
        return _fill_task_template(
            prompt_template,
            run.shared_state,
            getattr(engine, "global_variables", None) or {},
        )
    return str(run.shared_state.get("user_input") or "")


def _called_from_block(caller: dict | None) -> str:
    """Who called this nested run, for its model steps' system text (F252).

    The parent's own prompt used to be the child's input, so a child knew its
    caller only by carrying the caller's whole meta-prompt as its task. Now the
    task is its own, and this says where it sits: the calling workflow and step,
    and what that workflow is for — context, not instructions.
    """
    if not caller:
        return ""
    lines = [
        "## CALLED FROM",
        f"This workflow is running as step \"{caller.get('step') or '?'}\" of the workflow "
        f"\"{caller.get('workflow') or '?'}\". Your task is the one given to you; this is context.",
    ]
    goal = str(caller.get("goal") or "").strip()
    if goal:
        if len(goal) > 2000:
            from .summarizer import smart_truncate
            goal = smart_truncate(goal, 2000)
        lines.append(f"What that workflow is for:\n{goal}")
    return "\n".join(lines)


async def build_task_text(
    step: "StepConfig",
    run: "OrchestrationRun",
    engine: "OrchestrationEngine",
) -> tuple[str, list]:
    """The step's task alone, with its `@[path]` mentions read — a nested child's input (F252).

    What `build_step_prompt` puts under TASK, and nothing around it: a child
    orchestration is handed this, not the parent step's whole prompt. The same
    three passes, in the same order, for the same reason.
    """
    template = step.prompt_template or ""
    if "@[" not in template:
        return _task_text(step, run, engine), []
    reader = _mention_reader(engine)
    masked, raws = reader.mask(template)
    text, mentions = await reader.fill(_task_text(step, run, engine, masked), raws)
    return text, mentions


async def build_step_prompt(
    step: "StepConfig",
    run: "OrchestrationRun",
    engine: "OrchestrationEngine",
    transition: TransitionContext,
) -> tuple[str, str, str, list]:
    """`build_origin_aware_context`, with the step's `@[path]` mentions resolved.

    Three passes, in this order because the order is the safety: the mentions
    in `step.prompt_template` become placeholders; the sync builder renders
    `{{ … }}` around them; the placeholders are swapped for the
    files. So a file's text never meets the template pass (a file that holds
    `{{ global.KEY }}` reaches the model as those words, not as the secret),
    and a state value or the run's own input that contains `@[x]` is a value,
    not a mention. Only the template a member typed expands.

    Returns the prompt, the system-prompt extra and prefix, and the mentions
    (`core.vault.Mention`) for the run log and for `step_warning`s. The Agent,
    Tool and LLM executors call this; Loop and Parallel run those, so a
    mention inside either is covered.
    """
    template = step.prompt_template or ""
    if "@[" not in template:
        prompt, extra, prefix = build_origin_aware_context(step, run, engine, transition)
        return prompt, extra, prefix, []
    reader = _mention_reader(engine)
    masked, raws = reader.mask(template)
    prompt, extra, prefix = build_origin_aware_context(
        step, run, engine, transition, prompt_template=masked
    )
    prompt, mentions = await reader.fill(prompt, raws)
    return prompt, extra, prefix, mentions


def _mention_reader(engine):
    """The run's reader — one cache per run — or a fresh one for an engine
    stand-in that has none (tests build those)."""
    getter = getattr(engine, "mention_reader", None)
    if callable(getter):
        return getter()
    from core.vault import MentionReader
    return MentionReader()
