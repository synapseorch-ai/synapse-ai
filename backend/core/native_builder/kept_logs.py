"""A Vault file a workflow reads back as its record of what earlier items and runs did is added to, never written over
(F1880).

A workflow that keeps a log so it never does a thing twice reads the log first, then writes a line to it for each
thing it does. Written with `vault_write` without `"append": true`, each line replaces the whole file: the log holds
one line, the earlier ones are gone, and the next run does again what they recorded. `vault_write` adds at the end
with append, and the planner is told so; this is the check that it did.

The shape, all of it:

* **The write**: a Tool step on `vault_write`, its inputs set, at a path written out, without append.
* **Read back first**: a `vault_read` step of that path, or a Transform whose code calls `read_vault('<path>')`, that
  a run reaches before the write, in the write's own workflow or across the workflows the plan runs.
* **A line, not the file**: its content is made of pieces (text around `{{state.…}}`, or several of them), and none of
  them is the read's own answer. One whole value (`{{state.fetch.price}}`, `{{state.rebuild}}`) is a whole file: the
  latest value, a report, or the file rebuilt from what was read.
* **Many records**: the write runs once per item (in a loop, or in a workflow a loop runs), or more than one such
  write keeps that file.

A plan that reads the last value it wrote and writes the new one over it is right, and is never named: one write a
run, read back on the next. Sent back once a run with `"append": true` to add the line, or to keep it as it is where
the file holds only the latest; kept, the card says it. Never a block.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from core.native_builder import objects as O
from core.orchestration.state_reads import tool_part
from core.templating import STATE_REF

#: On the run: a plan went back once for a log it writes over (`events_public.PRIVATE_STATE_PREFIXES`).
SENT_BACK_KEY = "_log_written_over_sent_back"
WRITE, READ = "vault_write", "vault_read"
_WHOLE = re.compile(r"\s*\{\{\s*state\.[\w][\w.\-]*\s*\}\}\s*")


@dataclass(frozen=True)
class WrittenOver:
    write: O.Step
    read: O.Step
    path: str

    def sendback(self) -> str:
        return (f"step {self.write.id}: it writes {self.path} over each time (no `append`), and step {self.read.id} "
                f"reads {self.path} back before it, so only the last line written stays and the earlier records are "
                f'gone. To keep each line, set `"append": true` in its `config.tool_arguments`: it adds the line at '
                f"the end and makes the file on the first run. If {self.path} holds only the latest, keep it as it is.")

    def card(self) -> str:
        return (f'"{self.write.name}" writes {self.path} over each time instead of adding to it, so only its last line '
                f'stays, though "{self.read.name}" reads it back for what was done before.')


def _path(value: object) -> str | None:
    """A Vault path as the Vault keys it; None when it is not written out (built from the run's values)."""
    if not isinstance(value, str) or not value.strip() or "{{" in value or "{%" in value:
        return None
    return value.strip().removeprefix("./").lstrip("/")


def _arguments(step: O.Step) -> dict:
    args = (step.config or {}).get("tool_arguments")
    return args if isinstance(args, dict) else {}


def _appends(value: object) -> bool:
    return value is True or str(value).strip().lower() == "true"


def _reads(step: O.Step) -> set[str]:
    """The Vault paths a step reads back: a `vault_read` step's, or a Transform's `read_vault` paths."""
    from core.execution.scripts import vault_paths_named

    if step.type == "tool" and tool_part(step.tool or "") == READ:
        return {p} if (p := _path(_arguments(step).get("path"))) else set()
    if step.type == "transform":
        return set(vault_paths_named(str((step.config or {}).get("transform_code") or ""))[0])
    return set()


class _Runs:
    """The plan's workflows as a run goes through them: which steps come after a step, across the workflows it runs
    and the one that runs it, and which steps run once per item."""

    def __init__(self, plan: O.Plan) -> None:
        self.flows: dict[str | None, list[O.Step]] = {None: O.settled(list(plan.steps))}
        self.flows.update({w.title: O.settled(list(w.steps)) for w in plan.inner_workflows})
        self.home = {s.id: key for key, steps in self.flows.items() for s in steps}
        self.by_id = {s.id: s for steps in self.flows.values() for s in steps}
        self.runners = {key: [s.id for steps in self.flows.values() for s in steps
                              if s.type == "workflow" and s.workflow == key] for key in self.flows if key}

    def _inside(self, title: str, seen: set[str]) -> set[str]:
        """Every step a workflow runs, and the workflows it runs, at any depth."""
        if title in seen or title not in self.flows:
            return set()
        seen.add(title)
        out = {s.id for s in self.flows[title]}
        for s in self.flows[title]:
            if s.type == "workflow" and s.workflow:
                out |= self._inside(s.workflow, seen)
        return out

    def after(self, sid: str, seen: set[str] | None = None) -> set[str]:
        """The ids of the steps a run reaches after `sid`: in its workflow, inside the workflows those run, and after
        each step that runs its workflow."""
        from core.native_builder.build_plan import _reached_after

        seen = set() if seen is None else seen
        if sid in seen or sid not in self.home:
            return set()
        seen.add(sid)
        key = self.home[sid]
        reached = _reached_after(self.flows[key], {sid})
        out = set(reached)
        for r in reached:
            if (s := self.by_id.get(r)) is not None and s.type == "workflow" and s.workflow:
                out |= self._inside(s.workflow, set())
        for runner in self.runners.get(key, []) if key else []:
            out |= self.after(runner, seen)
        return out

    def per_item(self, sid: str, seen: set[str] | None = None) -> bool:
        """Whether a run does `sid` once per item: it is in a loop's body (inside a container in one too), or in a
        workflow a step does once per item runs."""
        seen = set() if seen is None else seen
        if sid in seen or sid not in self.home:
            return False
        seen.add(sid)
        key = self.home[sid]
        owner = {b: s for s in self.flows[key] if s.type in ("loop", "parallel") for b in s.body or []}
        at, climbed = sid, set()
        while (c := owner.get(at)) is not None and c.id not in climbed:
            if c.type == "loop":
                return True
            climbed.add(c.id)
            at = c.id
        return any(self.per_item(r, seen) for r in self.runners.get(key, [])) if key else False


def _a_line(content: object, read_answers: set[str]) -> bool:
    """Whether `content` is a line made of pieces, none of them a read's own answer: text around a `{{state.…}}`, or
    several. One whole value is a whole file; one that holds what was read keeps what was there."""
    text = content if isinstance(content, str) else json.dumps(content, default=str) if content is not None else ""
    refs = STATE_REF.findall(text)
    if not refs or _WHOLE.fullmatch(text):
        return False
    return not any(r.split(".")[0] in read_answers for r in refs)


def found_in(plan: O.Plan) -> list[WrittenOver]:
    """Every write of a log the plan reads back that keeps only its last line."""
    runs = _Runs(plan)
    steps = [s for flow in runs.flows.values() for s in flow]
    readers = {s.id: paths for s in steps if (paths := _reads(s))}
    # What a `vault_read` step answers is the file itself: content that holds it keeps what was there.
    answers = {p: {s.id, str((s.config or {}).get("output_key") or s.id)} for s in steps
               if s.type == "tool" and tool_part(s.tool or "") == READ for p in readers.get(s.id, ())}
    lines: dict[str, list[O.Step]] = {}
    for s in steps:
        args = _arguments(s)
        if (s.type != "tool" or tool_part(s.tool or "") != WRITE or _appends(args.get("append"))
                or (path := _path(args.get("path"))) is None):
            continue
        if _a_line(args.get("content"), answers.get(path, set())):
            lines.setdefault(path, []).append(s)
    out: list[WrittenOver] = []
    for path, writes in lines.items():
        for w in writes:
            if len(writes) < 2 and not runs.per_item(w.id):
                continue  # one line a run, over the last: the latest value, read back next run
            first = next((runs.by_id[r] for r, paths in readers.items() if path in paths and r != w.id
                          and w.id in runs.after(r)), None)
            if first is not None:
                out.append(WrittenOver(w, first, path))
    return out


def issues(plan: O.Plan, state: dict, notes: list[str] | None) -> list[str]:
    """Sent back once a run, then said on the card while the plan keeps it: never a block."""
    found = found_in(plan)
    if not found:
        return []
    if not state.get(SENT_BACK_KEY):
        state[SENT_BACK_KEY] = True
        return [f.sendback() for f in found]
    if notes is not None:
        notes += [f.card() for f in found]
    return []
