"""When a plan uses a board, and what its agents are told about it (F1254; Naveen's picks, 10-30, D339's last section).

None of Naveen's nine runs used a board, and the post generator kept nothing between runs, so it repeated itself. A
board is for work a run cannot hand on any other way: work found mid-run that other steps claim, work that outlives
the run (a later run or a person takes it up), and items tracked over time ("already posted"). A straight hand-off
from one step to the next is the step's output, and a known list is a Loop or a Parallel.

* `GUIDANCE`: what the planner's pack says (its rule 4 says to follow the pack).
* `issues`: the build check, from the plan's own parts, never its words. A board its agents write that nothing reads,
  and a step's results handed to the next through a board, are sent back with what to do instead.
* `with_board_lines`: each new agent with board tools gets a section code writes from those tools, after the
  instructions the writer wrote; it is on the card the person approves, and it is what is saved.
* `with_tools` (F1738): the run gives a board agent the board tools from its workflow's access, whatever its list
  says; where the planner left them out, code names them, so the card and the saved instructions say what it has.
* `settle` and `give_line` (F1736): a plan that names several boards keeps them. Each one already here is the
  person's to give (`yours`): the build makes at most one board itself and gives the rest nothing, and the card says
  which boards to open on the Boards screen and what to add there.
* `left_open` (F1818): a workflow that runs while its board has an open task, and closes none, does the same task
  again at its next check.
"""
from __future__ import annotations

import re

from core.native_builder import objects as O

WRITES = ("board_add", "board_update")
READS = ("board_list", "board_read", "board_claim")

GUIDANCE = (
    "Hand a step's results to the next step through its output ({{ state.<step id> }}), and go through a known list "
    "with a Loop or a Parallel, never through a board. A board is only for: work found mid-run that other steps "
    "claim (board_claim); work that outlives the run, which a later run or a person takes up (name it in boards); "
    "and items tracked over time. A scheduled workflow whose runs must not repeat what an earlier run did keeps a "
    "board of what it did (\"Posted\"), reads it first and adds to it.")


def _board_tools(plan: O.PlanDraft) -> dict[str, set[str]]:
    from core.boards import TOOL_NAMES

    return {a.name: {t for t in a.tools if t in TOOL_NAMES} for a in plan.agents}


def _next_ids(s: O.Step) -> list[str]:
    return [x for x in [s.next, *((s.branches or {}).values())] if x and x != "end"]


def _after(start: str, by_id: dict[str, O.Step]) -> set[str]:
    """The steps a run reaches from `start`, along next and branches."""
    seen: set[str] = set()
    todo = list(_next_ids(by_id[start])) if start in by_id else []
    while todo:
        cur = todo.pop()
        if cur in seen or cur not in by_id:
            continue
        seen.add(cur)
        todo += _next_ids(by_id[cur])
    return seen


def issues(plan: O.PlanDraft) -> list[str]:
    """A board nobody reads, and a hand-off through a board, in this plan's new agents' steps."""
    tools = _board_tools(plan)
    steps = [s for s in plan.steps if s.type == "agent" and tools.get(s.agent or "")]
    if not steps:
        return []
    writers = [s for s in steps if tools[s.agent] & set(WRITES)]
    readers = [s for s in steps if tools[s.agent] & set(READS)]
    named = bool(plan.boards)
    found: list[str] = []
    if writers and not readers and not named:
        who = ", ".join(sorted({s.id for s in writers}))
        found.append(f"boards: step {who} adds to a board that nothing reads. Pass its results on as the step's "
                     f"output ({{{{ state.{writers[0].id} }}}}) and take the board tools out, or name the board in "
                     "boards if the person keeps it. " + GUIDANCE)
    if named or plan.schedule:
        return found  # kept past the run: a person reads it, or a later run does
    by_id = {s.id: s for s in plan.steps}
    in_bodies = {b for s in plan.steps if s.type in ("loop", "parallel") for b in (s.body or [])}
    for w in writers:
        for r in readers:
            if r.id == w.id or r.id in in_bodies or w.id in in_bodies or "board_claim" in tools[r.agent]:
                continue
            if r.id in _after(w.id, by_id):
                found.append(f"step {w.id} hands its results to step {r.id} through the board: pass them on as "
                             f"{w.id}'s output, which {r.id}'s prompt reads as {{{{ state.{w.id} }}}}, and take the "
                             "board tools out. " + GUIDANCE)
    return found


#: A closing verb acting on the card, or a card marked as done. "Finish it" and "complete the task" are how a plan says
#: to do the work, and "the complete card" is a whole one, so those close nothing (F1822).
_CARD = r"(?:cards?|tasks?|tickets?)"
_NAMED = r"(?:(?!(?:with|for|from|in|on|to|of|by|so|that|about|their|both)\b)[\w'’\"“”-]+\s+){0,4}?"
_STATE = r"[\"'“‘]?(?:done|closed|completed?|finished|resolved|failed)\b(?!\s+(?:the|an?|its|their|your)\b)"
_CLOSING = re.compile("|".join((
    rf"\b(?:clos|resolv)(?:e|es|ing)\s+(?:it\b|them\b|{_NAMED}(?:{_CARD}|one)\b(?!['’]))",
    r"\bcomplet(?:e|es|ing)\s+(?:it|them)\b",
    rf"(?<!\bthe )(?<!\ba )(?<!\bits )\b(?:complet(?:e|es|ing)|finish(?:es|ing)?)\s+"
    rf"(?:{_NAMED}(?:cards?|tickets?)|(?:the\s+|its\s+)?(?:claimed|board)\s+tasks?)\b(?!['’])",
    rf"\b(?:{_CARD}|it)\s+(?:is|are|gets|be)\s+(?:\w+\s+)?(?:closed|completed|resolved)\b",
    rf"\b(?:mark|mov|updat|set|chang)\w*\s.*?\b(?:as|to|{_CARD}|it|them|one|status)\s+{_STATE}",
    rf"\bstatus\W+(?:\w+\W+){{0,2}}?{_STATE}",
)), re.I)
#: Before the closing words: told not to, left to something else, or (for work that is waited on) not yet.
_NOT = re.compile(r"\b(?:never|not|cannot|without|nor)\b|n['’]t\b", re.I)
_OTHERS = (r"(?:workflow|system|platform|someone\s+else|"
           r"(?:next|later|last|final|another|separate|other)\s+(?:step|agent))")
_LEFT_TO = re.compile(rf"\b{_OTHERS}\s+(?:\w+\s+){{0,3}}$", re.I)
_BY_ITSELF = re.compile(rf"\bautomatically\b|\bby\s+(?:the|an?)?\s*{_OTHERS}\b", re.I)
_WAITED_ON = re.compile(r"\b(?:once|when|after|until|if|as soon as|while)\b", re.I)
_WORK_VERB = re.compile(r"(?:complet|finish)|(?:cards?|tasks?|tickets?|it)\s+(?:is|are|gets|be)\b", re.I)


def _closing(words: str) -> list[bool]:
    """Each place the words name closing a card: True where they do it, False where they say not to or leave it to
    something else. In a list joined by "or", the "never" it starts with holds to its end."""
    found: list[bool] = []
    for sentence in re.split(r"[.;\n—–]", re.sub(r"\bstatus\s*[:=]\s*", "status ", words, flags=re.I)):
        refused = False
        for c in _clauses(sentence):
            m = _CLOSING.search(c)
            before = c[:m.start()] if m else c
            refused = bool(_NOT.search(before)) or (refused and bool(re.search(r"\bn?or\b", c, re.I)))
            if not m or (_WORK_VERB.match(m.group()) and _WAITED_ON.search(before)):
                continue
            found.append(not (refused or _LEFT_TO.search(before) or _BY_ITSELF.search(c)))
    return found


def on_work(plan: O.PlanDraft) -> bool:
    """Whether the plan's workflow runs only while its board has an open task."""
    return bool(plan.schedule and plan.schedule.run_when == "has_work")


def left_open(plan: O.PlanDraft) -> list[str]:
    """The steps that take a task in a workflow that runs while there is one, where work goes on after them and no
    step's words close it (F1818): the task is open again when the run ends, and the next check does it again. An
    agent that does the whole job in its own turn closes it there, as its board section says."""
    if not on_work(plan):
        return []
    by_id = {s.id: s for s in plan.steps}
    if any(any(_closing(_step_words(s))) for s in plan.steps if s.type in ("agent", "workflow")):
        return []
    tools = _board_tools(plan)
    goes_on = {s.id for s in plan.steps if s.type in ("human", "tool", "agent", "workflow")}
    container = {b: s for s in plan.steps if s.type in ("loop", "parallel") for b in (s.body or [])}
    found = []
    for s in plan.steps:
        if s.type != "agent" or not tools.get(s.agent or "", set()) & {"board_claim", "board_update"}:
            continue
        after = _after(s.id, by_id)
        if home := container.get(s.id):
            body = list(home.body or [])
            after |= _after(home.id, by_id) | (set(body[body.index(s.id) + 1:]) if home.type == "loop" else set())
        if (after - {s.id}) & goes_on:
            found.append(s.id)
    return found


def board_lines(agent_tools: set[str], board: str, *, on_work: bool = False) -> str:
    """The section a new agent with board tools is given, from its tools and whether its workflow runs while the
    board has an open task. There a card it adds for each thing it did would be open work, and start it again; and
    the card to close is the one it claimed, never one it only added for someone else (F1818)."""
    lines = [f"## Your board\nYou work {board}."]
    if agent_tools & {"board_list", "board_read"}:
        lines.append("Read it first (board_list, then board_read for a card), so nothing already there is done "
                     "again.")
    if "board_claim" in agent_tools:
        lines.append("Claim a card before you work on it (board_claim), so no one else takes it too.")
    if "board_add" in agent_tools:
        lines.append("Add a card only where your work calls for one (board_add): it is open work for whoever takes "
                     "it up." if on_work else "Add a card for each thing you do (board_add).")
    if "board_update" in agent_tools and on_work:
        lines.append("When the work is done, close the card you claimed (board_update), with what came of it, and "
                     "never one you only added.")
    elif "board_update" in agent_tools:
        lines.append("Mark a card done when it is (board_update), with what came of it.")
    return " ".join(lines[:1]) + "\n" + " ".join(lines[1:]) if len(lines) > 1 else lines[0]


def _not_told_to_leave_it(text: str, plan: O.PlanDraft) -> str:
    """An agent's instructions without a line that forbids closing the card it claimed (F1822). The writer knows the
    steps, not the board section that follows, and wrote "Never mark the card as done yourself": the agent kept to that
    and left its task open. A line that says when ("not until the email is sent") is kept, and so is one about a card
    it only adds or a board the schedule does not watch."""
    watched = plan.schedule.says if plan.schedule else ""
    other = [b.name for b in plan.boards if not _names_a_board(watched, b.name)]

    def forbids(sentence: str) -> bool:
        said = _closing(sentence)
        return (bool(said) and not any(said) and not any(_names_a_board(sentence, name) for name in other)
                and not re.search(r"\b(?:until|before|unless|except|add(?:ed|s)?)\b", sentence, re.I))

    lines = []
    for line in text.split("\n"):
        parts = re.split(r"((?<=[.!?])\s+)", line)
        kept = "".join(p + gap for p, gap in zip(parts[::2], [*parts[1::2], ""]) if not forbids(p))
        if kept.strip() or not line.strip():
            lines.append(kept)
    return "\n".join(lines)


def with_board_lines(plan: O.PlanDraft, prompts: dict[str, str]) -> dict[str, str]:
    """Each new agent's instructions, with its board section after them when it has board tools."""
    tools = _board_tools(plan)
    names = [b.name for b in plan.boards]
    board = (f'the shared boards {listed(names)}; each card goes on one of them, naming the board it belongs on'
             if len(names) > 1 else f'the board "{names[0]}"' if names else "this workflow's own board")
    work = on_work(plan)
    if work:
        prompts = {name: _not_told_to_leave_it(text, plan) if "board_update" in tools.get(name, set()) else text
                   for name, text in prompts.items()}
    return {name: (f"{text.rstrip()}\n\n{board_lines(tools[name], board, on_work=work)}" if tools.get(name) else text)
            for name, text in prompts.items()}


# ── several boards named (F1736) ────────────────────────────────────────────────────────────────────────────────────
#: The Boards screen's words for a board's access list and its first access (frontend/src/components/boards:
#: AccessList.tsx's heading, board.ts's ACCESS_LABEL), so the card names what the person sees there.
ACCESS_LIST = "Who can use this board"
ACCESS_WORDS = {"add": "Add cards", "work": "Read, claim and update"}


def listed(names: list[str]) -> str:
    """'"A"', '"A" and "B"', '"A", "B" and "C"'."""
    quoted = [f'"{n}"' for n in names]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"


def _named_as_boards(text: str, shared: list[str]) -> list[str]:
    """The shared boards the words name as boards: '"Sales" board', 'Sales board', 'board "Sales"'. A name used as a
    word alone ("the sales follow-up", "a support reply") names no board."""
    quote = "[\"'\u201c\u201d\u2018\u2019]"
    found = []
    for name in shared:
        n = re.escape(name)
        if m := re.search(rf"(?<!\w){quote}?{n}{quote}?\s+board\b|\bboard\s+{quote}{n}{quote}", text, re.I):
            found.append((m.start(), name))
    return [name for _, name in sorted(found)]  # in the order the words name them


def settle(plan: O.PlanDraft, shared: list[str]) -> None:
    """Each board the plan names, as it is here: `existing` with this workspace's name for it, and, where it names
    more than one, each one already here `yours`. A plan with no board that names several shared boards as boards in
    its words names those. Code alone decides both, every time: whatever the planner wrote for them is replaced."""
    here = {b.lower(): b for b in shared}
    if not plan.boards and here:
        text = " ".join([plan.title, plan.summary, *(f"{s.name} {s.does} {s.prompt or ''}" for s in plan.steps)])
        if len(named := _named_as_boards(text, list(here.values()))) > 1:
            plan.boards = [O.BoardPart(name=n) for n in named]
    for b in plan.boards:
        b.existing = b.name.lower() in here
        b.name = here.get(b.name.lower(), b.name)
        b.yours = b.existing and len(plan.boards) > 1


#: The board tools that work a card rather than only add one: an agent holding any of them needs "Read, claim and
#: update".
_WORKING = {"board_list", "board_read", "board_claim", "board_update"}


def board_access(plan: O.PlanDraft) -> dict[str, str]:
    """The access each board the person gives needs (F1746), `ACCESS_WORDS`' key by board: "work" where a step's
    clause naming it works it and its agent holds a working tool ("Claim the Onboarding card"), "add" where the
    clauses naming it only add ("add one to Deliveries"). A board no clause names takes what its agents hold."""
    tools = _board_tools(plan)
    steps = [s for s in plan.steps if s.type == "agent" and s.agent]
    out: dict[str, str] = {}
    for b in [b for b in plan.boards if b.yours]:
        naming = [(c, s.agent) for s in steps for c in _clauses(_step_words(s)) if _names_a_board(c, b.name)]
        if naming:
            works = any(_WORK.search(c) and tools.get(agent, set()) & _WORKING for c, agent in naming)
        else:
            works = bool(set().union(*tools.values()) & _WORKING) if tools else False
        out[b.name] = "work" if works else "add"
    return out


def give_line(plan: O.PlanDraft) -> list[str]:
    """What the card says about the boards the person gives access to: which, where, and with what access, per board
    where they differ (F1746)."""
    yours = [b.name for b in plan.boards if b.yours]
    if not yours:
        return []
    access = board_access(plan)
    one = len(yours) == 1
    if len(set(access.values())) <= 1:
        given = f"\"{ACCESS_WORDS[next(iter(access.values()), 'add')]}\""
    else:
        given = listed_with([f"\"{ACCESS_WORDS[access[n]]}\" on \"{n}\"" for n in yours])
    return [f"It works the shared board{'' if one else 's'} {listed(yours)}, which {'is' if one else 'are'} already "
            f"here. Give it access{'' if one else ' to each'} on the Boards screen: open the board and, under "
            f"\"{ACCESS_LIST}\", add \"{plan.title}\" with {given}. Until then, its agents can't post there."]


def listed_with(parts: list[str]) -> str:
    """'a', 'a and b', 'a, b and c', for parts already quoted."""
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


# ── the board tools a board agent has (F1738) ───────────────────────────────────────────────────────────────────────
#: A board in this sense, or a task card: never a board meeting, the board of directors or its members, and never a
#: card of another kind (a customer's card, a thank-you, business or gift card), whose agent has no board work.
_WORKS_BOARD = re.compile(
    r"\bboards?\b(?!\s+(?:meetings?|of\s+directors|members?|room)\b)|\btask\s+cards?\b", re.I)


def _names_a_board(words: str, name: str) -> bool:
    """The board's name as it is written (so a board called Sales is not "the sales follow-up"), or in a board's
    shape: '"Sales"', 'Sales board', 'board "Sales"'."""
    n = re.escape(name)
    quote = "[\"'\u201c\u201d\u2018\u2019]"
    return bool(re.search(rf"(?<!\w){n}(?!\w)", words) or re.search(
        rf"{quote}{n}{quote}|(?<!\w){n}\s+board\b|\bboard\s+{quote}?{n}(?!\w)", words, re.I))


#: A verb that works a card rather than only adding one (F1746), read only in a clause whose object is board work.
_WORK = re.compile(r"\b(?:claim(?:s|ed|ing)?|clos(?:e|es|ed|ing)|updat(?:e|es|ed|ing)|mov(?:e|es|ed|ing)|"
                   r"read(?:s|ing)?|work(?:s|ed|ing)?|finish(?:es|ed|ing)?|complet(?:e|es|ed|ing)|mark(?:s|ed|ing)?|"
                   r"pick(?:s|ed|ing)?\s+up)\b", re.I)
#: Where a step's words split into clauses: "Claim the Onboarding card, close it, and add one to Deliveries".
_CLAUSE = re.compile(r"[.;,:]|\band\b|\bthen\b", re.I)


def _step_words(s: O.Step) -> str:
    """A step's name, what it does and its prompt, each its own sentence: run together, the end of one and the start
    of the next read as one clause ("… add one to Deliveries Claim the Onboarding card")."""
    return ". ".join([s.name, s.does, s.prompt or ""])


def _clauses(words: str) -> list[str]:
    return [c for c in _CLAUSE.split(words) if c.strip()]


def _works_a_board(words: str, boards: list) -> bool:
    """Whether a clause of `words` works a board: a work verb whose clause's object is board work (a board, a task
    card, one of the plan's boards by name). "Reads the enquiry" and "Close the deal" are not."""
    return any(_WORK.search(c) and (_WORKS_BOARD.search(c) or any(_names_a_board(c, b.name) for b in boards))
               for c in _clauses(words))


def with_tools(plan: O.PlanDraft, boards_on: bool) -> bool:
    """Name the board tools in each new agent that works the plan's board and has none in its list, as the run will
    give them: `board_add` where a board is the person's to give (they choose its access, and the card asks for "Add
    cards"), and all five where the build gives or makes it. An agent works it where its step's words say board or
    card in a board's sense or name one of the plan's boards, or where it has the plan's only agent step; one doing
    something else is left as it is. An agent the planner gave a board tool keeps its list as written, and nothing is
    named while Boards are off or the plan names no board. Where a board is the person's to give, an agent whose
    steps work a card (claim, close, update, move, read: `_works_a_board`) gets all five, and one that only adds gets
    `board_add` (F1746). Whether any agent was given them."""
    from core.boards import TOOL_NAMES

    if not boards_on or not plan.boards:
        return False
    persons = any(b.yours for b in plan.boards)
    steps = [s for s in plan.steps if s.type == "agent" and s.agent]
    given = False
    for agent in plan.agents:
        if set(agent.tools) & set(TOOL_NAMES):
            continue
        own = [s for s in steps if s.agent == agent.name]
        if not own:
            continue
        words = [_step_words(s) for s in own]
        if len(steps) == 1 or any(_WORKS_BOARD.search(w) or any(_names_a_board(w, b.name) for b in plan.boards)
                                  for w in words):
            works = not persons or any(_works_a_board(w, plan.boards) for w in words)
            agent.tools = [*agent.tools, *(TOOL_NAMES if works else ("board_add",))]
            given = True
    return given
