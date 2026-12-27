"""Synapse AI's build route up to the person's yes, on the typed Plan (SAI2-P3, D300; F936, F938).

The planner writes the Plan once, and code decides every fact about it (DESIGN.md, "Principle"):

* `read_plan_context` (E1, before the planner): what the workspace has, by id — its tools (the workspace's own
  catalogue, F866), agents, workflows, knowledge bases — whether Boards are on and code steps run, and on an update
  the workflow as a Plan (`plan_from_workflow`), whose step ids the planner's `edits` name.
* `submit_plan` (the planner's E2 finish): the Plan as `examine` finds it. What the planner can fix goes back for
  E2's retry; what it cannot (a tool nothing here provides) is the lookup's, not the planner's.
* `check_build` (E1, `step_check_plan`): the outcome the route switches on — ask, said, research, redraft, review —
  with the Plan filled in by code (`objects.fill`: each tool's status, its approvals, the plan room), the card's
  text (`render`), the buttons the card offers, and the digest F778's approval covers. The Connect card for an app
  the lookup found goes up here, before the review: an app's or a server's real tool names are only known once it is
  connected (Naveen, 10-23, Q3), and "Build it" waits for it.
* `read_plan_answer` (E1, on F754's no side): a review answer that is not a yes — "build without X", the Connect
  card's "Connected …", or what to change — read in code.

A dry compile with placeholder ids (`MADE`) checks the Plan against every rule the save doors keep, so a build never
first fails at its save; `step_save` (build_save.py) compiles it again with the same placeholders.
"""
from __future__ import annotations

import json
import unicodedata
import re
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from typing import Any

from core.builder_registry import register_builder_tool
from core.log import get_logger
from core import feature_census
from core.native_builder import boards_rule, charts, imitation, objects as O, one_writer, own_api, periods
from core.native_builder import approved_sends, kept_logs, persons_rules, schedule_clock
from core.native_builder.change_tools import _caller, _run
from core.product_tools.approved import PLACEHOLDER

_log = get_logger(__name__)

#: The run-state keys the route reads.
DRAFT_KEY, CHECKED_KEY, FINDINGS_KEY, EXISTING_KEY, ANSWER_KEY, PROMPTS_KEY = (
    "plan_draft", "plan_checked", "plan_findings", "existing_orch", "plan_answer", "agent_prompts")
#: The card a revision is held against: the plan last shown, its draft's digest and its run (F1241, F1245).
PLAN_BEFORE_KEY = "plan_before"
#: Whether this run sent a plan back for a schedule whose words and cron disagree (F1393): once, never a loop.
SCHEDULE_SENT_KEY = "_schedule_clock_sent_back"

#: The prefix of an id a build mints when it saves (Naveen, 10-23, Q1). It never occurs in a real id, so the
#: approval can cover each save call with the placeholders it will be made with (F940).
MADE = PLACEHOLDER

#: Whether the build makes an HTTP tool from the lookup's API spec after the yes (P3b: F944 makes it, F945 connects
#: it, F946 waits for the connection before the save). Off, an API-only provider has no way in here.
MAKES_HTTP_TOOLS = True

#: How many times `submit_plan` sends a Plan back in one planner step before it takes it as it is, issues and all
#: (the card then says them, and offers no Build it).
SENDBACKS = 2
_SENDBACK_KEY = "_plan_sendbacks"

#: How many tools the planner's pack lists by name; the rest are counted.
PACK_TOOLS = 250


def placeholder_mint():
    """compile_plan's `mint`: each id it would mint, as the placeholder the save replaces."""
    n = {"i": 0}

    def mint(prefix: str, length: int = 7) -> str:
        n["i"] += 1
        return f"{MADE}{prefix}:{n['i']}"

    return mint


def _state() -> dict:
    _, run = _run()
    return run.shared_state if run is not None else {}


def _obj(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return None
    return raw


def checked_in(state: dict) -> dict:
    raw = _obj(state.get(CHECKED_KEY))
    return raw if isinstance(raw, dict) else {}


# ── what the workspace has ────────────────────────────────────────────────────────────────────────────────────────

@dataclass
class Workspace:
    agents: dict[str, dict] = field(default_factory=dict)
    workflows: dict[str, dict] = field(default_factory=dict)
    tools: list[dict] = field(default_factory=list)
    kbs: dict[str, Any] | None = None
    boards_on: bool = False
    code_steps: bool = True
    #: The workspace's shared boards, by name: a workflow's agents post to its own board, never to one of these
    #: (giving a workflow access to a shared board has no product tool yet: BOARD's lane, B2b).
    shared_boards: list[str] = field(default_factory=list)
    #: What each tool here takes, its input schema by name (F1402): the check's, kept beside `tools`, which the
    #: planner reads.
    takes: dict[str, dict] = field(default_factory=dict)

    def inventory(self) -> O.Inventory:
        return O.Inventory(agents={i: a.get("name") or i for i, a in self.agents.items()},
                           workflows={i: w.get("name") or i for i, w in self.workflows.items()},
                           tools={t["name"] for t in self.tools})


async def tools_here(server_module: Any) -> tuple[list[dict], dict[str, dict]]:
    """The tools this workspace has, as the planner and the checks read them, and what each takes (its input schema,
    by name). Each tool that declares what it answers carries that `outputSchema` and who owns it (`answer_owner`,
    F1620): `custom` for a custom tool, the person's own to edit, however its catalogue entry carries the schema; else
    `mcp`, its server's word. The saved workflow's validator reads the same list (`answers_of`)."""
    from core.builder_tools import _workspace_catalogue

    try:
        catalogue = await _workspace_catalogue(server_module)
    except Exception as exc:  # noqa: BLE001 — a server that cannot list is not a workspace with no tools
        _log.warning("the build's catalogue was not read: %s", exc)
        catalogue = []
    # The tools this host serves only to who names them (F1625): listed, and said so, so a plan's agent that uses one
    # names it (a Tool step with no agent names its own).
    try:
        from core.tools import named_only_offered

        named = await named_only_offered(server_module)
    except Exception as exc:  # noqa: BLE001 — not knowing which need naming is a word not said, never a plan refused
        _log.warning("the build's named-only tools were not read: %s", exc)
        named = frozenset()
    # What a tool here declares it answers (F1394): an MCP tool's `outputSchema`, or a custom tool's, which the
    # catalogue does not carry. Every custom tool is the person's own, with a schema or without (F1620).
    try:
        from core.routes.tools import load_custom_tools

        custom = [c for c in await load_custom_tools() if isinstance(c, dict) and c.get("name")]
    except Exception as exc:  # noqa: BLE001 — a tool's answer not known is a check not made, never a plan refused
        _log.warning("the custom tools' answers were not read: %s", exc)
        custom = []
    declared = {c["name"]: c["outputSchema"] for c in custom if isinstance(c.get("outputSchema"), dict)}
    theirs = {c["name"] for c in custom}
    tools = []
    takes: dict[str, dict] = {}
    for t in catalogue:
        name = getattr(t, "name", None) or (t.get("function", {}).get("name") if isinstance(t, dict) else None)
        if name:
            does = getattr(t, "description", None) or (t.get("function", {}).get("description")
                                                        if isinstance(t, dict) else "")
            out = getattr(t, "outputSchema", None) or declared.get(name)
            said = " ".join(str(does or "").split())[:140]
            if name in named:
                said += " (An agent holds it only by naming it in its tools.)"
            answers = ({"outputSchema": out, "answer_owner": "custom" if name in theirs else "mcp"}
                       if isinstance(out, dict) else {})
            tools.append({"name": name, "does": said, **({"named_only": True} if name in named else {}), **answers})
            took = getattr(t, "inputSchema", None) or (t.get("function", {}).get("parameters")
                                                        if isinstance(t, dict) else None)
            if isinstance(took, dict):
                takes[name] = took
    return tools, takes


def answers_of(tools: list[dict]) -> dict[str, dict]:
    """What each tool in `tools` (`tools_here`) declares it answers, with who owns it (`step_answers.tool_answers`): a
    tool tagged `custom` is the person's own; any other declaration is its server's."""
    from core.orchestration.step_answers import tool_answers

    return tool_answers(tools, {t["name"] for t in tools if t.get("answer_owner") == "custom"})


async def workspace(server_module: Any) -> Workspace:
    """The workspace as the planner and the check read it. System definitions (Synapse AI's own) are never offered."""
    from core.boards.config import boards_enabled
    from core.config import load_settings
    from core.knowledge.config import knowledge_enabled
    from core.routes.agents import load_user_agents
    from core.store.resources import load_orchestrations

    agents = {a["id"]: a for a in await load_user_agents() if a.get("id") and not a.get("system")}
    flows = {o["id"]: o for o in await load_orchestrations()
             if o.get("id") and not o.get("system") and o.get("is_active", True) is not False}
    tools, takes = await tools_here(server_module)
    kbs = None
    if knowledge_enabled():
        from core.knowledge import bases

        kbs = {kb.id: kb for kb in await bases.list_bases()}
    shared: list[str] = []
    if boards_enabled():
        from core.store.boards import list_boards

        try:
            shared = [b.name for b in await list_boards("shared")]
        except Exception as exc:  # noqa: BLE001 — no board table yet is a workspace with no shared boards
            _log.warning("the build's shared boards were not read: %s", exc)
    return Workspace(agents=agents, workflows=flows, tools=tools, kbs=kbs, boards_on=boards_enabled(),
                     code_steps=bool(load_settings().get("code_execution_enabled", True)), shared_boards=shared,
                     takes=takes)


def _existing(state: dict) -> dict:
    """On an update, what `get_orchestration` answered; {} otherwise."""
    existing = _obj(state.get(EXISTING_KEY))
    if isinstance(existing, dict) and isinstance(existing.get("orchestration"), dict):
        existing = existing["orchestration"]
    return existing if state.get("intent") == "update" and isinstance(existing, dict) else {}


def read_workflow(state: dict) -> dict | None:
    """On an update, the workflow this run has read, as it is saved; None before one is read."""
    existing = _existing(state)
    return existing if existing.get("id") else None


def _base(state: dict) -> O.Plan | None:
    """On an update, the workflow as a Plan: what the planner's `edits` apply to."""
    from core.native_builder.compile import plan_from_workflow

    existing = _existing(state)
    if not existing.get("steps"):
        return None
    try:
        return plan_from_workflow(existing)
    except Exception as exc:  # noqa: BLE001 — a workflow the reader cannot take is planned as a new one
        _log.warning("the workflow to update did not read as a Plan: %s", exc)
        return None


async def _menu_lines() -> list[str]:
    """The models a new agent can be on, one short line each: what it can do and what it costs (F966)."""
    from core.native_builder import models_menu as MM

    lines = []
    for e in await MM.menu():
        can = ["calls tools" if e.tools != "none" else "calls no tools"]
        can += ["reasons"] if e.reasoning else []
        can += ["reads images"] if e.vision else []
        can += [f"${e.price_out:g} per 1M output tokens"] if e.price_out is not None else []
        can += [] if e.can_pay else ["can't be paid for now"]
        lines.append(f"{e.name}: {', '.join(can)}")
    return lines[:24]


def narrow(a: O.NewAgent, steps: int) -> bool:
    """A small agent with a narrow goal and little work (Naveen, 10-30): the one job the cheapest model that fits gets
    (F1251). One step at most, a simple need, two tools at most, and none of the editor's switches."""
    return (steps <= 1 and a.type == "agent" and a.needs == "simple" and len(a.tools) <= 2 and not a.long_inputs
            and not (a.memory or a.knowledge or a.browser or a.servers))


#: The person's words that put an agent in front of the public (F1877): a website chat or widget, a site's visitors,
#: live chat, or a bot on a messaging app. "Our website's pages", "chat with me" and "our Slack channel" are not.
_PUBLIC_CHAT = re.compile(
    r"\b(?:web\s?site'?s?\s+(?:chat\w*|visitors?)|site'?s?\s+visitors?|chat\s+widget|website\s+widget|live\s+chat"
    r"|chat(?:\s?bot)?\s+(?:on|for)\s+(?:our|my|their|the|your|its|a)\s+(?:web\s?)?site"
    r"|(?:telegram|whatsapp|slack|discord)\s+bot)\b", re.I)


def faces_the_public(words: str) -> bool:
    """Whether the person's ask puts what it builds on a website chat or a public bot (F1877)."""
    return bool(_PUBLIC_CHAT.search(words or ""))


async def pick_models(plan: O.Plan, stronger: list[str]) -> tuple[dict[str, O.ModelPick], list[str], str]:
    """Each new agent's model, picked in code from the models this workspace can call (F966): from what it needs, or
    from the person's own wish, never from an id the planner wrote. Returns the picks; what no model here can do (said
    on the card, and Build it stays off); and a question when a wish could mean more than one model. `stronger`: the
    agents the person moved to the stronger model the card offered. No menu read: no picks, the workspace's default,
    as before."""
    from core.native_builder import models_menu as MM

    if not plan.agents:
        return {}, [], ""
    menu = await MM.menu()
    if not menu:
        return {}, [], ""
    names = {e.id: e.name for e in menu}
    picks: dict[str, O.ModelPick] = {}
    issues: list[str] = []
    default = MM.workspace_model()
    uses = [s.agent for s in [*plan.steps, *(x for w in plan.inner_workflows for x in w.steps)] if s.agent]
    # An agent the person's own ask puts on a public chat is offered the stronger model whatever the planner marked
    # (F1877): the planner's mark came and went on the same ask. Offered only; the person's press picks it.
    public = faces_the_public(_request_words(_state()))
    for a in plan.agents:
        # A team's lead hands work to its members through a tool call.
        has_tools = bool(a.tools) or a.type == "team"
        wish = (a.model_wish or "").strip()
        got = (MM.resolve_wish(wish, a.needs, has_tools=has_tools, menu=menu) if wish
               else MM.pick(a.needs, has_tools=has_tools, menu=menu, narrow=narrow(a, uses.count(a.name)),
                            long_inputs=a.long_inputs, default=default))
        if got is None:
            continue
        if isinstance(got, MM.Ask):
            return picks, issues, f"For {a.name}: {got.question}"
        if isinstance(got, MM.NoModel):
            issues.append(f"{a.name}: {got.issue}")
            continue
        up = MM.stronger_than(got.id, a.needs, has_tools=has_tools, menu=menu, long_inputs=a.long_inputs)
        if up and a.name in stronger:
            picks[a.name] = O.ModelPick(model=up.id, name=names.get(up.id, up.id),
                                        reason=f"the stronger model you chose, {up.reason}")
        else:
            picks[a.name] = O.ModelPick(model=got.id, name=names.get(got.id, got.id), reason=got.reason,
                                        **({"stronger": up.id, "stronger_price": up.reason}
                                           if up and (a.stronger_helps or (public and a.type in ("agent", "team")))
                                           else {}))
    return picks, issues, ""


def _persons_words(state: dict) -> str:
    """The turn's words that are the person's (F1614): with a pasted export, only what they wrote above the code; the
    code's own words (an Agent's instructions saying "recent") were asked about as theirs."""
    message = str(state.get("user_message") or "")
    if state.get("export_source"):
        from core.native_builder.export import own_words

        return own_words(message)
    return message


def go_ahead_request(state: dict) -> str | None:
    """What a bare go-ahead right after findings asks for (F1064, from P5's res-02 measure): the findings' goal, in
    code's words. "build it" alone has no request of its own, and a planner given only those words asked what to
    build and went on to plan whatever was said next. A go-ahead that says more is a request of its own, and with no
    findings there is no goal to build: both are None, and the person's words stand alone as before.

    Only the previous turn's findings count (`prior_findings`, as F766's override reads them: the newest run's own card,
    so an unrelated turn in between leaves none), never findings this build's own look-up wrote (`plan_findings`
    mid-run): an old goal is never revived by a later "yes" (SAI2's check)."""
    from core.native_builder.read_turn import _GO_ON, _plain
    from core.native_builder.review import is_yes

    said = str(state.get("user_message") or "")
    if not (is_yes(said) or _plain(said) in _GO_ON):
        return None
    found = _obj(state.get("prior_findings"))
    goal = " ".join(str(found.get("goal") or "").split()) if isinstance(found, dict) else ""
    if not goal:
        return None
    return (f"Build this: {goal.rstrip('.')}. Use what the findings say about each provider; a tool no option provides "
            f"is marked missing. (They said only \"{said.strip()}\" after the findings.)")


def _request_words(state: dict) -> str:
    """The person's request in their words, with a bare go-ahead's goal (as `periods` reads it)."""
    return f"{state.get('user_message') or ''} {go_ahead_request(state) or ''}"


#: What the planner sees of a read site (D340 B): the facts, not the fetch's bookkeeping.
_SITE_FIELDS = ("url", "final_url", "title", "what", "kind", "api_spec", "api", "text_chars", "too_long_for_one_read",
                "table", "why_not")


def turn_texts(state: dict) -> list[str]:
    """What the person wrote this turn, as the door kept it: their message, and their reply to what the run last
    asked, typed or a form's answers (F1312a: a reply is read as a message is, chat first)."""
    from core.native_builder.change_tools import reply_of

    said, form = reply_of(state)
    answers = " ".join(str(v) for v in (form or {}).values() if isinstance(v, str) and v.strip())
    return [t for t in (str(state.get("user_message") or ""), said or "", answers) if t.strip()]


def curls(state: dict) -> list[dict]:
    """Every curl the person pasted this turn, read by code (`http_facts.from_curl`), numbered from 1 as `from:
    {curl: n}` names it: the tool's facts, or why it can't be one (F1312a)."""
    from core import http_facts

    found: list[dict] = []
    seen: set[str] = set()
    for text in turn_texts(state):
        for command in http_facts.curls_in(text):
            if command not in seen and len(found) < http_facts.MAX_CURLS:  # a reply that repeats the message
                seen.add(command)
                found.append({"n": len(found) + 1, **http_facts.from_curl(command)})
    return found


async def _named_sites(state: dict) -> list[dict]:
    """The sites the person's message names, and their reply (F1312a), as read (`named_sites.read_named`), each kept
    in the run's state so this conversation never reads it again (D340 D2). A read that fails is a fact in the list,
    and one that raises is none: never a pack that fails."""
    from core.native_builder import named_sites

    kept = state.get(named_sites.PAGES_KEY)
    already = kept if isinstance(kept, dict) else {}
    try:
        pages = await named_sites.read_named("\n".join(turn_texts(state)), already=named_sites.settled(already))
    except Exception as exc:  # noqa: BLE001 — sites unread are a plan without them, as before D340
        _log.warning("the sites the message names were not read: %s", exc)
        return []
    for page in pages.values():
        if isinstance(page, dict) and page.get("api_spec") and not page.get("api"):
            await _spec_of(page, state)
    if pages:
        state[named_sites.PAGES_KEY] = {**already, **pages}
    return [{k: page[k] for k in _SITE_FIELDS if page.get(k)} for page in pages.values() if isinstance(page, dict)]


async def _spec_of(page: dict, state: dict) -> None:
    """A spec a named site has (linked, or at its usual address, F1317), read once as the person's own (F1298's
    carry): the page keeps its tools for the planner, so a later turn reads it again from the conversation, never the
    web. A spec that cannot be used is said on the page."""
    from core.native_builder import own_api

    name = str(page.get("api_title") or urlsplit(str(page.get("final_url") or page.get("url") or "")).hostname or "API")
    try:
        got = await own_api.read(name, str(page["api_spec"]))
    except Exception as exc:  # noqa: BLE001 — a spec unread is a page without its tools, never a pack that fails
        _log.warning("a named site's spec was not read: %s", exc)
        return
    if got["problem"]:
        # Too big to read, with the way on (F1496): the planner never puts it in `apis` to be refused there.
        said = (f"{got['problem']}; {await own_api.way_on(name)}" if got.get("too_large")
                else f"its spec: {got['problem']}")
        page["why_not"] = "; ".join(x for x in (page.get("why_not"), said) if x)
        return
    own_api.keep_read(state, name, str(page["api_spec"]))
    page["api"] = own_api.answer_of(name, got)


async def _named_services(state: dict, server_module: Any) -> dict[str, str]:
    """What code knows of each service the request names (`request.providers`), for the planner before it plans
    (F1495, A1; TRI2's class 2: prod's planner, on Sonnet 4.6, spent 11 of 14 turns looking for a GitHub tool, with
    nothing in front of it on GitHub). No model and no web: a tool server connected here by the service's name, else
    the Apps catalogue's app by its whole name (`catalog_entry`: "Google" is never Google Calendar), else nothing here.
    Each with the build rule, so there is nothing to look for: connected, its tools by name; otherwise its tools named
    for what they do, connected on a card after the yes or looked up after the plan (`step_plan_lookup`)."""
    from core.builder_research import _slug, catalog_entry
    from core.native_builder.lookup import MAX_PROVIDERS

    request = _obj(state.get("request"))
    said = request.get("providers") if isinstance(request, dict) else None
    named = list(dict.fromkeys(p.strip() for p in said or [] if isinstance(p, str) and p.strip()))[:MAX_PROVIDERS]
    if not named:
        return {}
    servers = _servers(server_module)
    try:
        from core.builder_connect import _read_options

        catalog = (await _read_options()).get("catalog") or []
    except Exception as exc:  # noqa: BLE001 — no catalogue read is a pack that says "looked up after the plan"
        _log.warning("the Apps catalogue was not read for the pack: %s", exc)
        catalog = []
    out: dict[str, str] = {}
    for name in named:
        app = catalog_entry(name, catalog)
        slugs = {_slug(name), *((_slug(str(app.get("slug") or "")), _slug(str(app.get("name") or ""))) if app else ())}
        here = next((s for s in sorted(servers) if _slug(s) in slugs - {""}), None)
        rule = f"name its tools in the plan for what they do, with {name} in the step's words"
        if here is not None:
            tools = ", ".join(f"{here}__{t}" for t in servers[here][:12])
            out[name] = (f"connected here: its tools are {tools} (in `tools`): use them by those exact names. Nothing "
                         "to look for here.")
        elif app is not None:
            out[name] = (f"an app in the Apps catalog, not connected yet: {rule}; the person connects it on its card "
                         "after the yes. Nothing to look for here.")
        else:
            out[name] = (f"nothing here provides it yet: {rule}; code looks up who provides it after the plan. Nothing "
                         "to look for here.")
    return out


#: What the planner is told of the Vault files the request names (F1878). Names only, never a row's values.
VAULT_FILES_ARE = ("The Vault files the request names, as they are now, read by code: a CSV's columns, or the keys a "
                   "JSON file's objects have. A step that reads one reads it by these names, exactly as written here, "
                   "never by names guessed from the person's words.")
#: How many of the Vault files a request names are read for the planner, at most.
MAX_VAULT_FILES = 4


async def _named_vault_files(state: dict) -> dict | None:
    """The Vault files the request names that the workspace has, each by its column or key names (F1878), or None
    when it names none: a name found as a chat answer finds it (`answer_pack._which`: a path as given, else the one
    file with that name), read as the practice run reads one (`_vault_shape_text`). A file missing, of another kind
    (plain text), or a name two files share is left out. Never raises: unread, the pack goes on without it."""
    from core.native_builder.answer_pack import _names_in, _which
    from core.native_builder.practice_run import names_of

    files: list[dict] = []
    try:
        for name in _names_in(_request_words(state))[: MAX_VAULT_FILES * 2]:
            if len(files) >= MAX_VAULT_FILES:
                break
            path, _ = await _which(name)
            text = await _vault_shape_text(path) if path else None
            names = names_of(path, text) if path and text is not None else None
            if names and all(f["path"] != path for f in files):
                files.append({"path": path, **names})
    except Exception as exc:  # noqa: BLE001 — a file unread is a plan without its names, as before F1878
        _log.warning("the Vault files the request names were not read: %s", exc)
        return None
    return {"are": VAULT_FILES_ARE, "files": files} if files else None


#: Whose the pack's `tools` are (F1495, D): prod's planner and a Haiku 4.5 run both called `list_tool_servers` from
#: that list first, refused as no tool of theirs.
TOOLS_ARE = ("What this workspace's workflows use, by exact name: a plan's steps and agents name them. You call none "
             "of them: your own tools are the ones you were given.")


async def read_plan_context(args: dict, server_module: Any, events: list[dict]) -> dict:
    from core.builder_help import product_capabilities
    from core.native_builder import features

    ws = await workspace(server_module)
    state = _state()
    base = _base(state)
    # Who owns a tool's declared answer is the checks' to know (F1620), never a word in what the planner reads.
    tools = [{k: v for k, v in t.items() if k != "answer_owner"} for t in ws.tools[:PACK_TOOLS]]
    pack: dict[str, Any] = {
        "kind": "update" if base is not None else "create",
        # Each service the request names, as code knows it (F1495, A1): first, so the planner never looks for one.
        **({"named_services": services} if (services := await _named_services(state, server_module)) else {}),
        "tools_are": TOOLS_ARE,  # F1495, D
        "tools": tools,
        **({"more_tools": len(ws.tools) - len(tools)} if len(ws.tools) > len(tools) else {}),
        "agents": [{"id": i, "name": a.get("name"), "does": " ".join(str(a.get("description") or "").split())[:140],
                    "type": "team" if a.get("type") == "delegate" else "agent"} for i, a in ws.agents.items()],
        "workflows": [{"id": i, "name": w.get("name")} for i, w in ws.workflows.items()],
        "boards": ("On: every agent step in a workflow has board_list, board_read, board_add, board_update and "
                   "board_claim on its workflow's own board; name them in that agent's tools, never as a Tool step. "
                   "It posts there, not to a shared board. When the person asks for a board, put one in the plan's "
                   "boards, named as they said (or for what it holds): it is this workflow's own board under that "
                   "name, where its cards go (F1214). " + boards_rule.GUIDANCE
                   if ws.boards_on else
                   "Off in this workspace. Where the request needs a board, still give that agent its board tools as "
                   "if on, and its board in boards: the review says Boards are off and offers to turn them on "
                   "(F1203). " + boards_rule.GUIDANCE),
        **({"shared_boards": ws.shared_boards} if ws.shared_boards else {}),
        "code_steps": ws.code_steps,
        # What is done on a screen, not from here (F1256): asked for, it is said with the screen, never imitated.
        "not_here": feature_census.not_here(),
        # Each feature the person's message names, looked up before any plan (F1257): what is done there from here or
        # not, what imitating it looks like, and the help and docs on it. None named, no key.
        **({"features": named} if (named := features.features(str(state.get("user_message") or ""))) else {}),
        # How a chart they ask for lands (F1288): a CSV in the Vault, written by `vault_write`. Not asked, no key.
        **({"chart": charts.HOW} if charts.asked(_request_words(state)) else {}),
        # What a new agent's switches may name (F1223): connected MCP servers, and the sites with a kept session.
        "servers": sorted(_servers(server_module)),
        # A schedule's times are on this clock unless the person names another; never ask them for it (F948).
        "person_timezone": state.get("person_timezone") or "UTC",
        "may_make_agents": state.get("can_create_agents") is not False,
        # What this product does and does not, so a `cannot` names the nearest thing that works (SAI2's review, nit).
        "capabilities": (await product_capabilities({}, server_module, []))["capabilities"],
    }
    try:
        from core import site_sessions
        from core.builder_tools import _acting_caller

        if sites := sorted({r["site"] for r in await site_sessions.listed(_acting_caller()) if r.get("usable")}):
            pack["signed_in_sites"] = sites
    except Exception as exc:  # noqa: BLE001 — no kept sessions read is a pack without them
        _log.warning("the build's kept sessions were not read: %s", exc)
    # The sites the message names, read through the guarded read once a conversation (D340 B, D2): typed facts, never
    # the page. Always present, empty when it names none.
    pack["named_sites"] = await _named_sites(state)
    # The Vault files the request names, by their own column or key names (F1878), so the plan reads them by those
    # and never by names guessed from the person's words. None named or none here, no key.
    if vault_files := await _named_vault_files(state):
        pack["vault_files"] = vault_files
    # Each curl the person pasted this turn, as its tool's facts (F1312a): `from: {curl: n}` names one, and code fills
    # the tool's fields from it; its key is never here, only where it goes.
    if found := curls(state):
        pack["curls"] = found
    # A bare "build it" after findings: their goal is the request (F1064); the person's words stay theirs. Always
    # present, empty when there is none, so the planner's template never shows an unfilled reference.
    pack["request"] = go_ahead_request(state) or ""
    if pack["may_make_agents"] and (models := await _menu_lines()):
        # What a new agent's model can be, so the planner says what each needs, or the person's wish (F966).
        pack["models"] = models
    if not evals_reachable():
        # No Evals tools on this host (D3ASM): the planner plans no eval part, which the card would only take out.
        pack["evals"] = "Not available here: plan no `eval`; the card points to the Evals screen."
    if ws.kbs is not None:
        pack["knowledge_bases"] = [{"id": i, "name": kb.name} for i, kb in ws.kbs.items()
                                   if getattr(kb, "status", "active") == "active"]
        pack["new_knowledge"] = ("When the request needs a knowledge base that is not here, put it in the plan's "
                                 "knowledge, with the Vault files the person named; name it, by its name, in its "
                                 "agents' knowledge and its retrieve and ingest steps. It is made with the build "
                                 "(F1224).")
    else:
        pack["knowledge"] = ("Off in this workspace. Where the request needs to search or fill a knowledge base, still "
                             "plan its retrieve or ingest step: the review says Knowledge is off and offers to turn it "
                             "on, and its base is picked once it is (F1203).")
    if base is not None:
        pack["workflow"] = {"id": (_obj(state.get(EXISTING_KEY)) or {}).get("id") or state.get(
            "current_orchestration_id"), "plan": base.model_dump(exclude_none=True, exclude_defaults=True)}
    return pack


# ── the Plan, examined ────────────────────────────────────────────────────────────────────────────────────────────

#: What a compile issue owes the planner, and the hint that says how (P1's findings, DESIGN.md "P1's findings").
_HINTS = (
    ("loop_over", "A loop goes through what an earlier step wrote: name that step's id, e.g. `fetch_emails`, or "
                  "`state.fetch_emails.items` for a list inside it."),
    ("if_condition", "A condition is an expression over what earlier steps wrote, by their step ids, e.g. "
                     "`state.check_weather.wind_kmh > 40`; a judgement in words is an `evaluator` step with branches."),
    ("switch_expression", "A switch's condition is an expression over what an earlier step wrote, by its step id, "
                          "e.g. `state.classify.label`; its branches are that value's cases."),
    ("body contains", "Routing does nothing inside a loop body: keep the body's steps in a line, and branch after "
                      "the loop on what it wrote."),
    ("transform_code", "A transform step needs its Python in `config.transform_code`; to reshape data without "
                       "code, use an `llm` step."),
    ("is not set up", "A Retrieve or Ingest step names its knowledge bases by an id from `knowledge_bases`."),
    # F1553: a read of a field a model step does not declare, in the plan's own words.
    ("does not declare in its output_fields", "A model step's answer has the fields in its `config.output_fields`, "
                                              'e.g. `[{"name": "risky", "type": "boolean", "description": "…"}]`: a '
                                              "yes or no is boolean, one of a few words a choice with `options`, and "
                                              "number, list and text; the run holds the model to them, and a later "
                                              "step reads one as `state.<step id>.<field>`. Never an extract_json step."),
    # F1549: the validator's read of a field no step writing the key writes, in the plan's own words.
    ("never write", "A human step's fields are its `config.human_fields`: a yes or no a later step branches on is "
                    '`[{"name": "approved", "type": "boolean", "label": "Approve?"}]`, read as '
                    "`state.<step id>.approved`. An `evaluator` writes its branch's label, an `if_else` true or false."),
)


def _hinted(issue: str) -> str:
    hint = next((h for key, h in _HINTS if key in issue), "")
    return f"{issue} {hint}".strip()


def _not_the_planners(issue: str) -> bool:
    """An issue about a tool nothing here provides (F489): finding who provides it is the lookup's job."""
    return "nothing here provides" in issue


@dataclass
class Examined:
    plan: O.Plan | None
    errors: list[str]
    missing: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    #: Tools a policy blocks where the plan uses them, with why: the person's to change, never the planner's (F964).
    blocks: dict[str, str] = field(default_factory=dict)
    #: What code changed in the plan and the card says (F944: a tool name already taken, made as `_2`).
    notes: list[str] = field(default_factory=list)
    #: Names nothing provides that code can say what they are instead (F950, F1043): never researched.
    misnamed: list[str] = field(default_factory=list)
    #: Features the plan needs that are off (`features_needed`, F1203): blocks, with a switch on the card.
    features: list[str] = field(default_factory=list)
    #: What its structure should be instead, where code can tell (D340 D3, `structure.issues`): sent back once, then
    #: said on the card; never a block.
    structure: list[str] = field(default_factory=list)
    #: What the practice run on made-up answers found the plan's steps read and don't get (F1619): sent back up to
    #: `SENDBACKS` times by `submit_plan`, and on the card in `notes` always; never a block.
    practice: list[str] = field(default_factory=list)


#: Steps that only make data for later ones (F1426): taken out with the emptied step only they fed. A tool's, a
#: person's, an agent's or a workflow's step does something of its own, and is never taken out as a feeder.
_FEEDERS = ("transform", "extract_json", "llm")
_STATE_READ = re.compile(r"""\bstate(?:\.|\[\s*['"])(\w+)""")


def _reads(s: O.Step) -> set[str]:
    """The step ids whose output `s` reads: `state.x`, `state['x']`, `{{state.x}}`, or the list its loop goes over."""
    said = " ".join([s.prompt or "", s.condition or "", s.loop_over or "", json.dumps(s.config or {}, default=str)])
    return set(_STATE_READ.findall(said)) | ({s.loop_over.strip()} if s.loop_over else set())


def _quoted(names: list[str]) -> str:
    named = [f"“{n}”" for n in names]
    return named[0] if len(named) == 1 else ", ".join(named[:-1]) + " and " + named[-1]


def _dropped(steps: list[O.Step], gone: list[str],
             left_out: list[str] | None = None) -> tuple[list[O.Step], list[str]]:
    """`steps` without the Tool steps that call one of `gone`: settled first, so a step that led to a dropped one by
    list order leads where the dropped one led, and the rest of its branch still runs (SAI2's review, 5). A loop or a
    parallel left with nothing in it goes too, with the steps that only fed it (F1426), and the card says each in the
    person's words."""
    steps = O.settled(steps)
    dropped = {s.id: s for s in steps if s.type == "tool" and s.tool in gone}
    if not dropped:
        return steps, []
    if left_out is not None:  # the steps that did the act, by name, for the steps after them (F1874)
        left_out += [s.name for s in dropped.values()]
    emptied: list[O.Step] = []
    while more := [s for s in steps if s.id not in dropped and s.type in ("loop", "parallel") and s.body
                   and all(b in dropped for b in s.body)]:
        dropped.update({s.id: s for s in more})
        emptied += more
    fed: dict[str, set[str]] = {}
    for c in emptied:
        fed[c.id], frontier = set(), [c]
        while frontier:
            kept = [s for s in steps if s.id not in dropped]
            read = set().union(*(_reads(s) for s in kept))
            wanted = set().union(*(_reads(s) for s in frontier))
            frontier = [s for s in kept if s.type in _FEEDERS and s.id in wanted and s.id not in read]
            dropped.update({s.id: s for s in frontier})
            fed[c.id] |= {s.id for s in frontier}
    inner = {b for c in emptied for b in c.body or []}
    tools = " and ".join(f"`{t}`" for t in gone)
    notes = [f"Without {tools}, “{c.name}” has nothing left to do, so I took it out"
             + (f", with {_quoted([s.name for s in steps if s.id in fed[c.id]])}, which only fed it" if fed[c.id]
                else "") + "."
             for c in emptied if c.id not in inner]  # a container inside another is said with it

    def onward(target: str | None) -> str | None:
        seen = set()
        while target in dropped and target not in seen:
            seen.add(target)
            target = dropped[target].next or "end"
        return target

    out = []
    for s in steps:
        if s.id in dropped:
            continue
        update: dict[str, Any] = {}
        if s.next in dropped:
            update["next"] = onward(s.next)
        if s.branches and any(v in dropped for v in s.branches.values()):
            update["branches"] = {k: onward(v) for k, v in s.branches.items()}
        if s.body and any(b in dropped for b in s.body):
            update["body"] = [b for b in s.body if b not in dropped]
        out.append(s.model_copy(update=update) if update else s)
    return out, notes


def _without(plan: O.Plan, tools: list[str], took_out: list[str] | None = None) -> O.Plan:
    """The Plan with the steps that call `tools` dropped, in it and its inner workflows, and those tools taken from
    its agents ("Build without X"). What it took out beyond them, as the card says it, goes in `took_out` (F1426)."""
    gone = list(dict.fromkeys(tools))
    if not gone:
        return plan
    notes = took_out if took_out is not None else []
    out = plan.model_copy(deep=True)
    left_out: list[str] = []
    out.steps, said = _dropped(out.steps, gone, left_out)
    notes += said
    out.agents = [a.model_copy(update={"tools": [t for t in a.tools if t not in gone]}) for a in out.agents]
    for w in out.inner_workflows:
        w.steps, said = _dropped(w.steps, gone, left_out)
        notes += said
    notes += _told_it_never_runs(plan, out, gone, left_out)
    return out


def _reached_after(steps: list[O.Step], sources: set[str]) -> set[str]:
    """The ids of the steps a run reaches after any of `sources`, by `next`, a branch, a container's body (each step
    of a body after one of them, and the container's own `next` once its body is done)."""
    steps = O.settled(steps)
    by_id = {s.id: s for s in steps}
    owner = {b: s for s in steps if s.type in ("loop", "parallel") for b in s.body or []}

    def onward(s: O.Step) -> list[str]:
        ids = [s.next, *(s.branches or {}).values(), *(s.body or [])]
        if (c := owner.get(s.id)) is not None:
            body = c.body or []
            ids += [*(body[body.index(s.id) + 1:] if c.type == "loop" else []), c.next]
        return [i for i in ids if i and i in by_id]

    seen: set[str] = set()
    todo = [i for src in sources if src in by_id for i in onward(by_id[src])]
    while todo:
        sid = todo.pop()
        if sid in seen:
            continue
        seen.add(sid)
        todo += onward(by_id[sid])
    return seen - sources


def _told_it_never_runs(before: O.Plan, after: O.Plan, gone: list[str], left_out: list[str]) -> list[str]:
    """Each Agent or LLM step a run reaches after a step "Build without X" left out is told, at the end of its own
    words, that the step never runs, and the card says which (F1874). Its words were written for a workflow that did
    it: "The email for this lead was sent. Close its card with result 'Follow-up sent'" closed the card as sent with
    nothing sent. Code cannot reword them, so the step reads what is true beside them. A workflow step that runs an
    inner workflow that lost a step counts as one left out, for the steps after it, at any depth."""
    names = list(dict.fromkeys(left_out))
    if not names:
        return []
    one = len(names) == 1
    tools = " and ".join(f"`{t}`" for t in gone)
    line = (f"Built without {tools}: {_quoted(names)} {'is' if one else 'are'} left out of this build, so what "
            f"{'it' if one else 'they'} would have done has not happened. Where these words say it did, it did not: "
            f"say and record only what this run did.")
    pairs = list(zip(after.inner_workflows, before.inner_workflows))
    lost = {w.title for w, was in pairs if len(w.steps) < len(was.steps)}
    while more := {w.title for w, _ in pairs if w.title not in lost
                   and any(s.type == "workflow" and s.workflow in lost for s in w.steps)}:
        lost |= more
    told: list[str] = []
    for steps, was in [(after.steps, before.steps), *((w.steps, was.steps) for w, was in pairs)]:
        here = {s.id for s in steps}
        sources = ({s.id for s in was if s.id not in here}
                   | {s.id for s in steps if s.type == "workflow" and s.workflow in lost})
        if not sources:
            continue
        # Where each left-out step was is read in the workflow as it was; only the steps still in it are told.
        reached = _reached_after(was, sources) & here
        for i, s in enumerate(steps):
            if s.id in reached and s.type in ("agent", "llm") and (s.prompt or "").strip() and line not in s.prompt:
                steps[i] = s.model_copy(update={"prompt": f"{s.prompt.rstrip()}\n\n{line}"})
                told.append(s.name)
    told = list(dict.fromkeys(told))
    if not told:
        return []
    return [f"Without {tools}, {_quoted(names)} never {'runs' if one else 'run'}: I told {_quoted(told)} so, and "
            f"{'it says' if len(told) == 1 else 'they say'} only what the run did."]


#: Words in an answer field's description that say it may hold nothing (F1667), each whole: "the null hypothesis",
#: "non-null", "if anything" and "optionally" are not among them.
_MAY_BE_ABSENT = re.compile(r"\b(?:or null|if none|if any|if absent|if not present|may be empty|optional)\b", re.I)


def _absent_fields_may_be_empty(plan: O.Plan) -> O.Plan:
    """The Plan with each answer field whose own description says it may be absent marked may be empty (F1667), at
    any depth, in its inner workflows too. Since 2.1 the fields reach a provider as a schema it must answer in (F1618);
    a required field the answer cannot fill makes a schema-enforcing provider invent a value, or the CLI refuse
    (F1665). Repaired here rather than refused; a field already marked, or described otherwise, is left as it is."""

    def marked(fields: Any) -> Any:
        if not isinstance(fields, list):
            return fields
        out = []
        for f in fields:
            if isinstance(f, dict):
                f = dict(f)
                if not f.get("may_be_empty") and _MAY_BE_ABSENT.search(str(f.get("description") or "")):
                    f["may_be_empty"] = True
                if isinstance(f.get("fields"), list):
                    f["fields"] = marked(f["fields"])
                if isinstance(f.get("of"), dict) and isinstance(f["of"].get("fields"), list):
                    f["of"] = {**f["of"], "fields": marked(f["of"]["fields"])}
            out.append(f)
        return out

    def through(steps: list[O.Step]) -> list[O.Step]:
        out = []
        for s in steps:
            fields = (s.config or {}).get("output_fields") if s.type in ("llm", "agent") else None
            if isinstance(fields, list) and fields:
                s = s.model_copy(update={"config": {**s.config, "output_fields": marked(fields)}})
            out.append(s)
        return out

    out = plan.model_copy(deep=True)
    out.steps = through(out.steps)
    for w in out.inner_workflows:
        w.steps = through(w.steps)
    return out


def _loops_through_their_list(plan: O.Plan, notes: list[str]) -> O.Plan:
    """The Plan with each Loop over a whole answer that holds one list going through that list (F1613), said in
    `notes` for the card. A model step that declares its answer's fields answers one object, `{"keywords": [...]}`;
    a Loop over the step itself went through the object and ran zero times. Two lists, or none, are the planner's to
    pick, sent back by the validator's `step_answers.loops_over_an_answer`."""
    from core.orchestration.output_fields import field_type, normalised

    def through(steps: list[O.Step]) -> list[O.Step]:
        by_id = {s.id: s for s in steps}
        out = []
        for s in steps:
            over = (s.loop_over or "").strip()
            head, _, rest = over.removeprefix("state.").partition(".")
            writer = by_id.get(head) if s.type == "loop" else None
            if writer is not None and writer.type in ("llm", "agent") and rest in ("", "output", "result", "results"):
                fields = normalised((writer.config or {}).get("output_fields"))
                lists = [f["name"].strip() for f in fields if field_type(f.get("type")) == "list"]
                if fields and len(lists) == 1:
                    s = s.model_copy(update={"loop_over": f"{head}.{lists[0]}"})
                    notes.append(f"The loop '{s.name}' goes through `{lists[0]}`, the one list in what "
                                 f"'{writer.name}' answers.")
            out.append(s)
        return out

    out = plan.model_copy(deep=True)
    out.steps = through(out.steps)
    for w in out.inner_workflows:
        w.steps = through(w.steps)
    return out


def _reused_for_an_export(plan: O.Plan, ws: "Workspace", state: dict) -> list[str]:
    """Each agent already in the workspace that the plan's steps use, named like a pasted export's Agent, whose
    instructions are not that Agent's (F1615): reusing it keeps its own, as reusing means, and the card says so, so the
    person knows to check. An ordinary build, or one making its agents new, says nothing."""
    from core.native_builder import verbatim

    pasted = verbatim.sources(state)
    if not pasted:
        return []
    new = {verbatim._key(a.name) for a in plan.agents}
    by_key = {verbatim._key(n): n for n in pasted}
    said: list[str] = []
    for ref in dict.fromkeys(s.agent for s in [*plan.steps, *(s for w in plan.inner_workflows for s in w.steps)]
                             if s.agent):
        here = ws.agents.get(ref) or next((a for a in ws.agents.values() if verbatim._key(str(a.get("name") or ""))
                                           == verbatim._key(ref)), None)
        if here is None or verbatim._key(str(here.get("name") or "")) in new:
            continue
        source = by_key.get(verbatim._key(str(here.get("name") or "")))
        if source and str(here.get("system_prompt") or "").strip() != pasted[source].strip():
            said.append(f"“{here.get('name')}” is an agent already here: it keeps its own instructions, not the "
                        f"export's “{source}”.")
    return said


def _instructions_whole(plan: O.Plan, state: dict, notes: list[str]) -> tuple[O.Plan, list[str]]:
    """The Plan with a pasted export's Agents' instructions whole in its steps' prompts (F1550, `verbatim.whole`): a
    reference put there, a retyped copy made whole, said in `notes` for the card; the errors are references to an
    Agent the code does not have. An ordinary build's Plan comes back as it was."""
    from core.native_builder import verbatim

    agents = verbatim.sources(state)
    if not agents:
        return plan, []
    where: dict[str, tuple[int | None, int]] = {}
    texts: dict[str, str] = {}
    for i, s in enumerate(plan.steps):
        if s.prompt:
            where[f"step {s.id}"], texts[f"step {s.id}"] = (None, i), s.prompt
    for w_i, w in enumerate(plan.inner_workflows):
        for i, s in enumerate(w.steps):
            if s.prompt:
                label = f"step {s.id} of “{w.title}”"
                where[label], texts[label] = (w_i, i), s.prompt
    fixed, errors, said = verbatim.whole(texts, agents)
    changed = {k for k in texts if fixed[k] != texts[k]}
    if not changed:
        return plan, errors
    out = plan.model_copy(deep=True)
    for label in changed:
        w_i, i = where[label]
        steps = out.steps if w_i is None else out.inner_workflows[w_i].steps
        steps[i] = steps[i].model_copy(update={"prompt": fixed[label]})
    notes += said
    return out, errors


#: A widget on the person's own site, as a request asks for one (F1668): a site, website or chat widget; a widget, a
#: chat or an embed on their site. Never a widget elsewhere ("a dashboard widget", "a widget on the Boards screen").
_SITE_WIDGET = re.compile(
    r"\b(?:web\s?site|site|web)\s+(?:chat\s+)?widget"
    r"|\bchat\s?widget"
    r"|\bwidget\b[^.?!]{0,30}\b(?:on|for|in|to)\s+(?:my|our|their|the)\s+(?:web\s?)?site"
    r"|\bembed\w*\b[^.?!]{0,60}\b(?:on|in|into)\s+(?:my|our|their|the)\s+(?:web\s?)?site"
    r"|\bchat\w*\s+(?:on|for|in)\s+(?:my|our|their)\s+(?:web\s?)?site", re.I)
#: A plan sent back once for a website widget it leaves unsaid (F1668): then code says it on the card.
WIDGET_SENT_BACK = "_widget_sent_back"


def asks_for_a_website_widget(words: str) -> bool:
    """Whether the request asks for a widget on the person's own site (F1668)."""
    return bool(_SITE_WIDGET.search(words or ""))


def _widget_said(plan: O.Plan) -> bool:
    return any(a.how == "not_done" and "widget" in a.part.lower() for a in plan.asked)


def _widget_left_out(plan: O.Plan, state: dict) -> list[str]:
    """A new workflow asked as a website widget whose plan doesn't say the widget is not made (F1668): a build makes
    the agent; the widget is made on its own card once that agent exists. Sent back once a run, then said on the card
    (`widget_said`)."""
    if (plan.kind != "create" or state.get(WIDGET_SENT_BACK) or _widget_said(plan)
            or not asks_for_a_website_widget(_request_words(state))):
        return []
    state[WIDGET_SENT_BACK] = True
    return ["asked: they asked for a website widget, which a build doesn't make: a widget is made on its own card "
            "once the agent that answers exists. Put it in `asked` as not_done, with why_not saying it is made next, "
            "on its card or under Widgets, so nothing says one is made"]


def widget_said(plan: O.Plan, state: dict) -> None:
    """The website widget they asked for, said under "Not in this plan" with where it is made, when the plan still
    leaves it unsaid after it was sent back (F1668): the card never says a widget is made."""
    if plan.kind != "create" or _widget_said(plan) or not asks_for_a_website_widget(_request_words(state)):
        return
    agent = plan.agents[0].name if plan.agents else "the agent that answers"
    plan.asked.append(O.PlanPart(part="A website widget", how="not_done", why_not=(
        f"a build doesn't make one: once it's built, ask for a website widget for {agent}, or make one under "
        "Widgets")))


#: A plan sent back once for an llm step reading a page, a crawl or a file (F1677): a second plan in the run is built,
#: and its validator says the warning instead, so this is never a loop.
LONG_FETCH_SENT_BACK = "_long_fetch_sent_back"


def _llm_reads_a_long_fetch(plan: O.Plan, state: dict) -> list[str]:
    """An llm step that reads what a Tool step fetches with a page, crawl or file reader, or a Loop over one collects
    (F1677): such a value can be a file only an agent step can read. Sent back once a run, with the fix."""
    from core.orchestration.state_reads import LONG_READERS, tool_part
    from core.templating import STATE_REF, one_form

    if state.get(LONG_FETCH_SENT_BACK):
        return []
    steps = [*plan.steps, *(x for w in plan.inner_workflows for x in w.steps)]
    fetches = {s.id: s for s in steps if s.type == "tool" and s.tool and tool_part(s.tool) in LONG_READERS}
    for s in steps:
        if s.type == "loop" and any(b in fetches for b in (s.body or [])):
            fetches.setdefault(s.id, s)
    errors: list[str] = []
    for s in steps:
        if s.type != "llm":
            continue
        reads = {m.group(1).split(".")[0] for m in STATE_REF.finditer(one_form(s.prompt or ""))}
        reads |= {k for k in ((s.config or {}).get("input_keys") or []) if isinstance(k, str)}
        for key in sorted(reads & fetches.keys()):
            errors.append(f"step '{s.id}' is an llm step and reads '{key}', which '{fetches[key].id}' fetches: a page, "
                          "a crawl or a file can run past the spill line and is then a file, which an llm step can't "
                          f"read. Make '{s.id}' an agent step, which can read the file, or have it read only the part "
                          "it needs")
    if errors:
        state[LONG_FETCH_SENT_BACK] = True
    return errors


#: A plan sent back once for a `scrape_url` of a named page too long for one read (F1691): a second such plan in the
#: run is built, with a line on its card that says the page is cut, so this is never a loop.
CUT_READ_SENT_BACK = "_cut_read_sent_back"


def _page_key(url: str) -> str:
    return url.split("#", 1)[0].rstrip("/")


#: The pages a plan's `scrape_url` steps target that the conversation has not read, read at plan time (F1691): at most
#: this many a plan, each on the plan's web budget.
PLAN_PAGE_READS = 3
#: What reads one of them: `named_sites.read` unless set (`set_plan_page_reader`). The test suite sets an offline one,
#: so no test reaches the web through a plan it checks, as `builder_research.set_api_probe` does for API probes.
_plan_page_reader = None


def set_plan_page_reader(reader) -> None:
    """Read a plan's pages with `reader` (an async `url -> NamedPage`), or with `named_sites.read` again when None."""
    global _plan_page_reader
    _plan_page_reader = reader


async def _read_plan_page(url: str):
    from core.native_builder import named_sites

    return await (_plan_page_reader or named_sites.read)(url)


async def _read_plan_pages(plan: O.Plan, state: dict) -> None:
    """Read, once a conversation, each page a `scrape_url` step of the plan targets that nothing has read yet (F1691):
    a message can name a page in words, and the planner then writes its address, so the read before planning never
    saw it. The same guarded read as a named page's (`named_sites.read`: the egress guard, 8 seconds, 2 MB, the plan's
    web budget), kept beside them; a read that fails is kept as failed and judged as nothing."""
    from core.native_builder import named_sites
    from core.orchestration.state_reads import tool_part

    kept = state.get(named_sites.PAGES_KEY)
    pages = dict(kept) if isinstance(kept, dict) else {}
    seen = {_page_key(str(u)) for key, page in pages.items() if isinstance(page, dict)
            for u in (key, page.get("url"), page.get("final_url")) if u}
    wanted: list[str] = []
    for step in [*plan.steps, *(x for w in plan.inner_workflows for x in w.steps)]:
        if step.type != "tool" or not step.tool or tool_part(step.tool) != "scrape_url":
            continue
        args = (step.config or {}).get("tool_arguments")
        url = str(args.get("url") or "").strip() if isinstance(args, dict) else ""
        if url.startswith(("http://", "https://")) and _page_key(url) not in seen and url not in wanted:
            wanted.append(url)
    for url in wanted[:PLAN_PAGE_READS]:
        try:
            pages[url] = (await _read_plan_page(url)).as_dict()
        except Exception as exc:  # noqa: BLE001 — a page unread is a plan judged without it, never a check that fails
            _log.warning("a page the plan reads was not read: %s", exc)
    if wanted:
        state[named_sites.PAGES_KEY] = pages


async def _cut_page_reads(plan: O.Plan, state: dict) -> tuple[list[str], list[str]]:
    """(errors, card lines) for each Tool step that reads, with `scrape_url`, a page the builder's read found too long
    for one read (F1691): that read keeps only the page's start, so a table or list past it is lost. The first plan in
    a run that does it is sent back with the page's length and its table; a second is built, and its card says the
    page is cut. A page the message named was read before planning; one only the plan names is read here, once."""
    from core.native_builder import named_sites
    from core.orchestration.state_reads import tool_part
    from tools.web_scraper import MAX_MARKDOWN_LEN

    await _read_plan_pages(plan, state)
    pages = state.get(named_sites.PAGES_KEY)
    long_pages: dict[str, dict] = {}
    for key, page in (pages.items() if isinstance(pages, dict) else ()):
        if isinstance(page, dict) and page.get("too_long_for_one_read"):
            for url in (key, page.get("url"), page.get("final_url")):
                if url:
                    long_pages[_page_key(str(url))] = page
    if not long_pages:
        return [], []
    hits: list[tuple[O.Step, str, dict]] = []
    for step in [*plan.steps, *(x for w in plan.inner_workflows for x in w.steps)]:
        if step.type != "tool" or not step.tool or tool_part(step.tool) != "scrape_url":
            continue
        args = (step.config or {}).get("tool_arguments")
        given = str(args.get("url") or "") if isinstance(args, dict) else ""
        said = " ".join(x for x in (step.does, step.prompt, step.name) if x)
        url = given or next((u for u in long_pages if u in said), "")
        if (page := long_pages.get(_page_key(url))) is not None:
            hits.append((step, url, page))
    if not hits:
        return [], []
    if state.get(CUT_READ_SENT_BACK):
        return [], [f"{s.name}: {url} is cut at {MAX_MARKDOWN_LEN:,} of about {int(p.get('text_chars') or 0):,} "
                    "characters; scrape_url reads only the start of the page." for s, url, p in hits]
    state[CUT_READ_SENT_BACK] = True
    errors = []
    for s, url, p in hits:
        table = p.get("table") if isinstance(p.get("table"), dict) else None
        whole = (f"Its table `{table.get('selector')}` has {table.get('rows')} rows: read them whole with "
                 "scrape_structured, a schema on that selector, " if table else "Read it whole with scrape_structured, ")
        errors.append(f"step '{s.id}' reads {url} with scrape_url, which keeps the first {MAX_MARKDOWN_LEN:,} "
                      f"characters of a page; this page is about {int(p.get('text_chars') or 0):,}, so the rest is "
                      f"cut. {whole}or say in the plan that the page is too large for one read")
    return errors, []


#: A plan sent back once for code that goes through a tool's whole object answer (F1704): a second such plan in the run
#: is built, with a line on its card, so this is never a loop.
WALK_SENT_BACK = "_answer_walk_sent_back"


def _whole_answer_walks(plan: O.Plan, state: dict, ws: Workspace | None) -> tuple[list[str], list[str]]:
    """(errors, card lines) for each Transform that goes through a Tool step's whole answer as a list where that answer
    is a known object (F1704): it walks the object's names and none of its rows. Sent back once a run with the field to
    go through; a second such plan is built and its card says it."""
    from core.native_builder.structure import walk_words, whole_answer_walks

    steps = [*plan.steps, *(x for w in plan.inner_workflows for x in w.steps)]
    engine = [{"id": s.id, "name": s.name, "type": s.type, "forced_tool": s.tool, "output_key": s.id,
               "transform_code": (s.config or {}).get("transform_code")} for s in steps]
    hits = whole_answer_walks(engine, list(getattr(ws, "tools", None) or []))
    if not hits:
        return [], []
    if state.get(WALK_SENT_BACK):
        return [], [f"'{h['reader']['name']}' {walk_words(h)}." for h in hits]
    state[WALK_SENT_BACK] = True
    return [f"step '{h['reader']['id']}' {walk_words(h)}" for h in hits], []


def first_reads_kept_empty(plan: O.Plan) -> tuple[O.Plan, list[str]]:
    """Each Tool step that reads a Vault file a later step writes, before any step writes it on some way there (F1692),
    set to read a missing file as empty, with the card's line for it: a workflow's first run has not written the file
    yet, and its read would fail. Judged on the plan as it compiles; a plan that doesn't compile yet is left as it is,
    its own errors said elsewhere."""
    from core.native_builder.compile import compile_plan
    from core.orchestration.vault_reads import first_read_note, first_reads

    try:
        compiled = compile_plan(plan, existing_agents={}, mint=placeholder_mint(), orch_id="orch_first_reads")
    except Exception as exc:  # noqa: BLE001 — nothing marked: the save's own check says the rest
        _log.debug("first reads not judged: %s", exc)
        return plan, []
    docs = [(None, compiled.orchestration), *((i, inner.orchestration) for i, inner in enumerate(compiled.inner))]
    marks = [(w_i, sid, path) for w_i, doc in docs for sid, path in first_reads(doc)]
    if not marks:
        return plan, []
    out = plan.model_copy(deep=True)
    notes: list[str] = []
    for w_i, sid, path in marks:
        steps = out.steps if w_i is None else out.inner_workflows[w_i].steps
        for i, s in enumerate(steps):
            if s.id == sid:
                config = dict(s.config or {})
                config["tool_arguments"] = {**dict(config.get("tool_arguments") or {}), "missing_ok": True}
                steps[i] = s.model_copy(update={"config": config})
                notes.append(first_read_note(s.name, path))
    return out, notes


#: An update with no workflow read (F1806): how to open the one to change. A plan not built yet is no workflow.
NONE_OPEN = ("kind: an update needs the workflow to change, and none is open here. To change a saved workflow's steps, "
             "finish with submit_change instead, one op, edit_steps, naming it: it is then read for you to plan its "
             "update. Something new, or a plan not built yet, is kind create")
#: An update of a workflow that was read and has no steps as a plan: opening it again would change nothing.
NO_STEPS_TO_EDIT = ("kind: the open workflow has no steps that can be edited here, so plan it as a new one (kind "
                    "create)")


async def examine(raw: Any, server_module: Any, *, ws: Workspace | None = None, state: dict | None = None,
                  without: list[str] | None = None, alone: list[str] | None = None) -> Examined:
    """The planner's Plan held to every rule, as data: `errors` the planner can fix, `missing` the tools nothing here
    provides (the lookup's), and the Plan filled in by code."""
    from core.native_builder.compile import apply_edits

    state = _state() if state is None else state
    ws = ws or await workspace(server_module)
    raw = _obj(raw)
    if isinstance(raw, dict) and raw.get("finish") == "submit_plan":
        raw = {k: v for k, v in raw.items() if k != "finish"}
    plan, errors = O.read(raw if isinstance(raw, dict) else {})
    if plan is None:
        return Examined(None, errors)
    # A question the planner wrote anyway (F1253): held to F1093 as before, then asked in the form, never shown open.
    plan.questions = [q.strip() for q in (raw.get("questions") if isinstance(raw, dict) else None) or []
                      if isinstance(q, str) and q.strip()]
    base = _base(state)
    if plan.kind == "update":
        if base is None:
            return Examined(None, [NO_STEPS_TO_EDIT if read_workflow(state) is not None else NONE_OPEN])
        if plan.edits:
            edited, problems = apply_edits(base, plan.edits)
            if problems:
                return Examined(None, problems)
            plan = edited.model_copy(update={
                "kind": "update", "title": plan.title or edited.title, "summary": plan.summary or edited.summary,
                **{k: getattr(plan, k) for k in ("agents", "schedule", "inner_workflows", "caps", "boards", "knowledge",
                                                 "apis", "mcp_servers", "eval", "questions", "not_carried_over",
                                                 "asked")}})
            plan.reuse_agents = list(dict.fromkeys([*edited.reuse_agents, *plan.reuse_agents]))
    took_out: list[str] = []
    plan = _without(plan, without or [], took_out)
    # A pasted export's Agents' instructions, whole (F1550): put where the plan names them, and made whole where it
    # retyped them. Before the key check, which reads what is saved.
    plan, copy_errors = _instructions_whole(plan, state, took_out)
    # A Loop over a step that answers one list field goes through that field, said on the card (F1613).
    plan = _loops_through_their_list(plan, took_out)
    # A field its own description says may be absent may be empty, so a schema never forces a made-up value (F1667).
    plan = _absent_fields_may_be_empty(plan)
    # An agent already here that the plan uses for an export's Agent keeps its own instructions; said (F1615).
    took_out += _reused_for_an_export(plan, ws, state)
    from core.native_builder.change_tools import _holds_a_key
    from core.secret_scrub import holds_credential

    # What the plan writes, never what the workflow already held (SAI2's re-check: an update of a workflow holding a
    # key-like string must still be possible); `not_carried_over` may name where a pasted export's key was.
    written = _written(plan, base)
    if _holds_a_key({k: v for k, v in written.items() if k != "not_carried_over"}) or holds_credential(
            json.dumps(written.get("not_carried_over") or [], ensure_ascii=False)):
        # A key pasted into a prompt, an argument or a schedule's input would be saved with the workflow (P2's rule;
        # SAI2's review, 14).
        return Examined(plan, ["The plan holds a key, a token or a password, or the mark where one was removed: "
                               "take it out. A key reaches a tool only through a Connect card."])
    if MADE in json.dumps(plan.model_dump(), default=str):
        # The save's own mark for an id it has yet to make: in what is saved, it would leave every call uncovered.
        return Examined(plan, [f"The plan holds the text {MADE}, which the save keeps for ids it makes: take it out."])
    plan, asked = _without_secret_asks(plan, base)
    errors, _ = O.check_structure(plan, ws.inventory())
    if base is not None and plan.kind == "update":
        # A step no step leads to in the workflow as it is now is not this change's to fix (SAI2's review, 23).
        before, _ = O.check_structure(base, ws.inventory())
        errors = [e for e in errors if not ("no step leads to it" in e and e in before)]
    # The boards it names, as they are here, before the rules count them (F1736), and the board tools of the agents
    # that work them, before the card says what each agent has (F1738).
    boards_rule.settle(plan, ws.shared_boards)
    boards_rule.with_tools(plan, ws.boards_on)
    answer_notes: list[str] = []
    errors += copy_errors + await _rules(plan, ws, state, answer_notes) + asked
    # A send after an approval sets its inputs from what the approval showed (F1743), a field it reads that starts
    # empty is asked about (F1753), and what it sends is shown by the approval (F1754): each sent back once, then said.
    errors += await approved_sends.issues(plan, ws, state, server_module, answer_notes)
    # A log the plan reads back, written over line by line, keeps only its last line (F1880): sent back once with
    # `"append": true`, then said on the card.
    errors += kept_logs.issues(plan, state, answer_notes)
    # A part of the ask the plan leaves out is said with why, never dropped (F1515, eb's QA B13).
    errors += [f"asked: '{a.part}' is not_done with no why_not: say why this plan does not do it, or plan it"
               for a in plan.asked if a.how == "not_done" and not (a.why_not or "").strip()]
    # A chart they asked for has its route (F1288): something in the plan writes the Vault.
    errors += charts.issues(plan, ws, _request_words(state))
    # A website widget they asked for, which a build doesn't make, is said as not done (F1668).
    errors += _widget_left_out(plan, state)
    # A line of `assumed` saying a thing here is missing (F1763): sent back once with what is true.
    errors += await _said_missing(plan, ws, state)
    # A rule of theirs for what a step writes, reworded or left out (F1887): sent back once, then said on the card.
    errors += persons_rules.issues(plan, state)
    errors += await _knowledge_parts(plan, ws)
    errors += _knowledge_unread(plan, ws)
    # The person's own server first (F1225): a connected one's name is what its agents' `servers` are held to.
    errors += await own_api.server_parts(plan, server_module)
    # And the server the person gave is in it (F1290, cap-03 A2: given in an answer, planned without it).
    errors += await _given_server_left_out(plan, state)
    errors += addresses_as_given(plan, ws, state)
    errors += await _agent_switches(plan, ws, server_module)
    errors += _llm_reads_a_long_fetch(plan, state)
    # A named page too long for one read, read with scrape_url (F1691): sent back once, then said on the card.
    cut_errors, cut_notes = await _cut_page_reads(plan, state)
    errors += cut_errors
    # Code that goes through a tool's whole object answer (F1704): sent back once, then said on the card.
    walk_errors, walk_notes = _whole_answer_walks(plan, state, ws)
    errors += walk_errors
    # A Vault file read before the plan's own first write of it reads as empty on its first run (F1692), on the card.
    plan, first_read_notes = first_reads_kept_empty(plan)
    # Its eval (F1255, D340 F): only where this host offers Evals' tools (cloud withholds them until its own Evals
    # host is in: D3ASM), else left out and said, never a save that fails; then held to the Evals forms' own rules.
    eval_notes = _without_unreachable_eval(plan)
    errors += await _eval_part(plan, base, state)
    # The person's own API (F1225): each operation the plan uses is a tool the build makes, as a read API's is (F944).
    # A spec this conversation read, for a provider the lookup found, wins over the lookup's endpoints (F1298).
    errors += await own_api.from_read_specs(plan, state)
    api_errors, own_tools = await own_api.api_parts(plan)
    errors += api_errors
    if plan.schedule:
        # A schedule runs on its person's clock (F948, Naveen 10-23): the timezone they named, else their own (the
        # browser's, sent with the turn); with neither, UTC.
        from core.models_schedule import _is_timezone

        named = (plan.schedule.timezone or "").strip()
        if named and not _is_timezone(named):
            errors.append(f"schedule.timezone: '{named}' is not a place's timezone; write the place, like "
                          "America/New_York, or leave it out for the person's own")
        elif not named and state.get("person_timezone"):
            plan.schedule = plan.schedule.model_copy(update={"timezone": state["person_timezone"]})
        # Its words and its cron say one time, on its own clock (F1393): once a run, then the cron is what the card
        # says, in code's words.
        if (not errors and plan.schedule.schedule_type == "cron" and not state.get(SCHEDULE_SENT_KEY)
                and (said := schedule_clock.clash(plan.schedule.says, plan.schedule.cron, plan.schedule.timezone))):
            state[SCHEDULE_SENT_KEY] = True
            errors.append(f"schedule: {said}")
    if errors:
        return Examined(plan, errors, notes=took_out)
    # Only the person lets a tool act without asking, by a press on the card (SAI2's review, 11); never the planner.
    plan.approvals = O.Approvals(acts_without_asking=list(alone or []))
    plan, renamed, room_notes = await _make_room(plan, state)
    # Apps first (F1486): what the research found, with an app in the catalogue before any API; the person's own
    # API spec (`own_tools`) is theirs and stays.
    filled = await O.fill(plan, server_module, found={**await _apps_first(_found(plan, state, renamed)), **own_tools},
                          agents=ws.agents)
    # A tool nothing here provides, while a spec this conversation read is in no part of the plan (F1385).
    if filled.missing and (back := await own_api.left_out(filled, state)):
        return Examined(filled, back, missing=list(filled.missing))
    misnamed = _misnamed(filled, server_module, ws, state)
    if misnamed:
        # What it is instead, the planner's to fix, before any lookup or card (F950, F1043).
        return Examined(filled, list(misnamed.values()), missing=list(filled.missing), misnamed=list(misnamed))
    issues = [i for i in await dry_issues(filled, server_module, ws, state) if not _not_the_planners(i)]
    needed = features_needed(filled, ws)
    from core.native_builder import estimate, structure

    asked = _obj(state.get("request"))
    shaped = await structure.issues(filled, ws, asked if isinstance(asked, dict) else None)
    # F1600: a part of the ask done on one arm only, and a check against their own terms nothing gives it; each is
    # said once with the structure findings (`_STRUCTURE_SAID_KEY`), then the plan goes as it is and its card says it.
    shaped += [off_a_path_finding(p, arm) for p, arm in parts_off_a_path(filled)]
    shaped += [own_terms_finding(step, thing) for step, thing in own_terms_unsaid(filled)]
    # F1616: a request for a form, planned without one first, is said with the step it starts with instead.
    shaped += [form_unstarted_finding(first) for first in [form_not_first(filled, state)] if first is not None]
    try:
        filled.run_cost = (await estimate.of(filled, ws)).words()
    except Exception as exc:  # noqa: BLE001 — a cost not worked out is said nowhere, never a plan refused
        _log.warning("run cost not estimated: %s", exc)
    practice, practice_notes = ([], []) if issues else await _practised(filled, ws, state)
    return Examined(filled, [_hinted(i) for i in issues], missing=list(filled.missing), issues=issues,
                    blocks={**blocked(filled, state), **{f: _feature_block(f) for f in needed}},
                    notes=[*took_out, *room_notes, *eval_notes, *answer_notes, *first_read_notes, *cut_notes, *walk_notes,
                           *structure.as_notes(shaped), *practice_notes],
                    features=needed, structure=shaped, practice=practice)


#: How many times a run's plan went back for what its practice run found (F1619), of `SENDBACKS`.
PRACTICE_SENT_BACK = "_practice_sent_back"
#: The practices already run, by the run that asked and what they ran (the workflows and the tools' declared answers),
#: so the planner's own check, `submit_plan` and the route's check of one plan in one run run its code once. Keyed by
#: the run, never shared across runs (a practice can name a column of its workspace's own Vault file), and kept here
#: rather than in the run's state, which the planner's own check never writes. No run, nothing kept.
_PRACTICED: dict[tuple[str, str], tuple[list[str], list[str]]] = {}
#: The person's words saying the run's message is JSON (F1867): only then may code parse it as JSON unasked.
_SAYS_JSON = re.compile(r"\bjson\b", re.I)
_PRACTICED_KEPT = 64


async def _practised(plan: O.Plan, ws: Workspace, state: dict) -> tuple[list[str], list[str]]:
    """(what goes back to the planner, the card's lines) from the plan's practice run on made-up answers (F1619,
    `practice_run`). A finding about a value an MCP server's declaration made is only said on the card, as F1620 says
    such a miss; a Transform this install can't run with no network is said as not practised. Never raises."""
    import hashlib

    from core.native_builder import practice_run
    from core.native_builder.compile import compile_plan

    try:
        compiled = compile_plan(plan, existing_agents=dict(ws.agents), mint=placeholder_mint(),
                                orch_id=_orch_id(plan, state))
        docs, todo = [], [compiled]
        while todo:
            c = todo.pop(0)
            docs.append(c.orchestration)
            todo.extend(c.inner)
        answers = answers_of(ws.tools)
        readers = _changed_steps(plan, state, compiled)
        _, here = _run()
        key = (here.run_id, hashlib.sha256(json.dumps([docs, answers, sorted(readers) if readers is not None else None],
                                                      sort_keys=True, default=str).encode()).hexdigest()) \
            if here is not None and here.run_id else None
        if key is not None and key in _PRACTICED:
            back, card = _PRACTICED[key]
            return list(back), list(card)
        found = await practice_run.practise(docs, answers=answers, readers=readers, vault_text=_vault_shape_text,
                                            message_is_json=bool(_SAYS_JSON.search(_request_words(state))))
    except Exception as exc:  # noqa: BLE001 — a practice that breaks never stops a plan from being shown
        _log.warning("practice run not run: %s", exc, exc_info=True)
        return [], []
    back = [f"step {f.step_id}: {f.says} (a practice run, on made-up answers in each step's declared shape). Read "
            "what the value has, or change the step that makes it" for f in found.findings if not f.mcp]
    card = [f"{f.step_name}: {f.says}" + (", by the tool's own declaration of its answer, which may be wrong: the run "
                                          "reads whatever the tool answers" if f.mcp else "")
            for f in found.findings] + found.not_run
    if key is not None:
        _PRACTICED[key] = (back, card)
        while len(_PRACTICED) > _PRACTICED_KEPT:
            _PRACTICED.pop(next(iter(_PRACTICED)))
    return list(back), list(card)


async def _vault_shape_text(path: str) -> str | None:
    """A Vault file the workspace has, read for the practice run's shape of it (F1619 D3): read here, read-only, as
    `read_vault` reads it. Only its column or key names and their types are kept: the names may be said to the
    planner (F1878), a row's values never leave here."""
    import asyncio

    from core.vault_tools import _get_text

    try:
        text, error = await asyncio.to_thread(_get_text, path)
    except Exception:  # noqa: BLE001 — a file not read is a step not practised
        return None
    return None if error or text is None else text


async def _knowledge_parts(plan: O.Plan, ws: Workspace) -> list[str]:
    """The knowledge bases the plan makes or uses (F1224), as F1214's board: one of that name already here is used,
    never made again; a new one is checked as `create_knowledge_base` checks it; each file it is given is one the
    person has in the Vault, of a kind an upload takes. A file not there is said and left out, never refused."""
    if ws.kbs is None or not plan.knowledge:
        return []  # Knowledge off: the feature's card (`features_needed`)
    import asyncio

    from core.knowledge import ingest
    from core.product_tools import knowledge as K
    from core.product_tools.errors import ToolRefusal
    from core.storage import get_blob_store
    from core.vault import mention_key

    errors: list[str] = []
    here = {kb.name.lower(): kb for kb in ws.kbs.values()}
    seen: set[str] = set()
    for part in plan.knowledge:
        part.name = " ".join(part.name.split())
        if part.name.lower() in seen:
            errors.append(f"knowledge: '{part.name}' is in the plan twice; name each base once")
            continue
        seen.add(part.name.lower())
        kb = here.get(part.name.lower())
        part.existing = kb is not None
        if kb is not None:
            part.name = kb.name
            plan.knowledge_ids[kb.name] = kb.id
        else:
            try:
                await K._new_base({"name": part.name, "description": part.purpose})
            except ToolRefusal as why:
                errors.append(f"knowledge '{part.name}': {why}")
        part.files_missing = []
        for path in dict.fromkeys(p.strip().lstrip("/") for p in part.files if p.strip()):
            key = mention_key(path)
            stat = await asyncio.to_thread(get_blob_store().stat, key) if key else None
            if stat is None:
                part.files_missing.append(path)
                continue
            try:
                ingest.check_file(path, stat.size)
            except ingest.UploadError as why:
                errors.append(f"knowledge '{part.name}': {path}: {why}")
        errors += _pages_issues(part)
    return errors


def _knowledge_unread(plan: O.Plan, ws: Workspace) -> list[str]:
    """Each knowledge base the plan makes or uses that nothing in it reads or fills (F1646), sent back as an inner
    workflow nothing runs is: built from a drawing, a plan made the FAQ base and an Answerer "to answer from the FAQ",
    and gave neither the other. A base is read by a new agent's `knowledge`, by an agent the plan reuses that already
    answers from it, or by a retrieve step; an ingest step that fills it uses it too."""
    if ws.kbs is None or not plan.knowledge:
        return []
    name_of = {str(i): str(getattr(kb, "name", "") or "") for i, kb in ws.kbs.items()}
    named: set[str] = set()

    def add(ref: Any) -> None:
        named.add(name_of.get(str(ref), str(ref)).casefold())

    for agent in plan.agents:
        for ref in agent.knowledge:
            add(ref)
    steps = [*plan.steps, *(s for w in plan.inner_workflows for s in w.steps)]
    for agent_id in {*plan.reuse_agents, *(s.agent for s in steps if s.agent)}:
        for ref in (ws.agents.get(agent_id) or {}).get("knowledge") or []:
            add(ref)
    for step in steps:
        config = step.config if isinstance(step.config, dict) else {}
        retrieve = config.get("retrieve") if isinstance(config.get("retrieve"), dict) else {}
        ingest = config.get("ingest") if isinstance(config.get("ingest"), dict) else {}
        for ref in retrieve.get("kb_ids") or []:
            add(ref)
        if ingest.get("kb_id"):
            add(ingest["kb_id"])
    return [f"knowledge '{part.name}' is never read: no agent's `knowledge` names it and no retrieve or ingest step "
            "does. Name it in the `knowledge` of the agent that answers from it, add a retrieve step that searches "
            "it, or drop it" for part in plan.knowledge if part.name.casefold() not in named]


def _pages_issues(part: O.KnowledgePart) -> list[str]:
    """A base's web pages held to what `add_knowledge_pages` takes (D340 F, one place): its own request
    (`UrlIngestRequest`: http(s), how many in one batch, the kind); a sitemap's or a site's pages capped by Knowledge's
    crawl limit, which the card says."""
    part.pages_cap = 0
    if not part.urls:
        return []
    from pydantic import ValidationError

    from core.knowledge.api_models import UrlIngestRequest

    try:
        UrlIngestRequest(urls=list(part.urls), kind=part.kind)
    except ValidationError as exc:
        return [f"knowledge '{part.name}': those pages can't be added: {exc.errors()[0].get('msg')}"]
    if part.kind != "page":
        if len(part.urls) != 1:
            return [f"knowledge '{part.name}': a {part.kind} is one URL, its start"]
        try:
            from core.config import load_settings
            from core.knowledge.config import knowledge_settings

            part.pages_cap = knowledge_settings(load_settings()).crawl_max_pages
        except Exception:  # noqa: BLE001 — the limit unread: the card says none
            part.pages_cap = 0
    return []


async def _agent_switches(plan: O.Plan, ws: Workspace, server_module: Any) -> list[str]:
    """Each new agent's switches as the agent editor sets them, held to what its save will check (F1223): its
    knowledge bases by name (resolved to ids here, for the save), its MCP servers (given every tool each has now), its
    Browser settings (the sites with no kept session said, never refused). What the planner can fix, as errors."""
    from core import builder_guard
    from core.browser import save_checks
    from core.builder_tools import _acting_caller

    errors: list[str] = []
    by_name = {kb.name.lower(): kb for kb in (ws.kbs or {}).values()}
    servers = _servers(server_module)
    made = {p.name.lower(): p.name for p in plan.knowledge if not p.existing}
    for a in plan.agents:
        kept: list[str] = []
        for name in a.knowledge if ws.kbs is not None else []:
            kb = by_name.get(name.strip().lower()) or ws.kbs.get(name.strip())
            if kb is None and name.strip().lower() in made:
                kept.append(made[name.strip().lower()])  # one this build makes (F1224): its id comes at the save
            elif kb is None:
                errors.append(f"agent {a.name}: knowledge: there is no knowledge base '{name}' here; name one from "
                              "knowledge_bases")
            elif kb.status != "active":
                errors.append(f"agent {a.name}: knowledge: '{kb.name}' is turned off; name an active one")
            else:
                kept.append(kb.name)
                plan.knowledge_ids[kb.name] = kb.id
        if ws.kbs is not None:
            a.knowledge = list(dict.fromkeys(kept))
        for server in a.servers:
            tools = servers.get(server.strip().lower())
            if not tools:
                errors.append(f"agent {a.name}: servers: '{server}' is no MCP server connected here"
                              + (f"; connected: {', '.join(sorted(servers))}" if servers else ""))
                continue
            named = await builder_guard.canonical_names([f"{server.strip().lower()}__{t}" for t in tools],
                                                        server_module)
            a.tools = list(dict.fromkeys([*a.tools, *named]))
        if a.browser is not None and a.type != "browser":
            errors.append(f"agent {a.name}: browser: only a browser agent has browser settings; make it type browser "
                          "or leave them out")
        elif a.browser is not None:
            a.browser.sessions_missing = await save_checks.sessions_missing(a.browser.sessions,
                                                                            caller=_acting_caller())
        errors += await _settings_issues(plan, a)
    return errors


#: How `plan.refs` keys each kind of thing a new agent names (F1259), as `compile` reads them.
_REF_KINDS = {"repos": "repo", "db_configs": "db", "workflow": "workflow", "recordings": "recording"}


async def _settings_issues(plan: O.Plan, a: O.NewAgent) -> list[str]:
    """The rest of a new agent's settings (F1259, `agent_census`), held to what the agent editor lets a person pick:
    each on the kind of agent that has it, and each thing it names one that is here; what it names is kept as ids in
    `plan.refs` for the compile."""
    from core.routes.db_configs import load_db_configs
    from core.routes.repos import load_repos
    from core.store.resources import load_orchestrations

    errors: list[str] = []
    kinds = {"team": ("team",), "repos": ("code",), "db_configs": ("code",), "workflow": ("orchestrator",)}
    for field, allowed in kinds.items():
        if getattr(a, field) and a.type not in allowed:
            errors.append(f"agent {a.name}: {field}: only a {' or '.join(allowed)} agent has it; make it that type or "
                          "leave it out")
    if a.type == "team":
        # Each member is an agent this plan makes or one that is here (TRI1): never a name nothing answers to.
        from core.store.resources import load_agents

        made = {n.name.lower() for n in plan.agents if n.name != a.name}
        here = {str(x.get("name") or "").lower(): x["id"] for x in await load_agents() if not x.get("system")}
        here_ids = set(here.values())
        for member in a.members:
            if member in here_ids or member.lower() in made:
                continue
            if member.lower() in here:
                plan.refs[f"agent:{member}"] = here[member.lower()]
                continue
            errors.append(f"agent {a.name}: members: '{member}' is no agent here and none this plan makes")
    if a.type == "orchestrator" and not a.workflow:
        errors.append(f"agent {a.name}: an orchestrator agent runs one workflow: name it in `workflow`")
    if a.skills:
        from core import skills as library

        have = {skill["name"].lower(): skill["name"] for skill in await library.list_skills()}
        for name in a.skills:
            if name.lower() not in have:
                errors.append(f"agent {a.name}: skills: there is no skill '{name}' here")
        a.skills = [have[n.lower()] for n in a.skills if n.lower() in have]

    async def named(kind: str, wanted: list[str], rows: list[dict], label: str) -> None:
        by = {str(r.get("name") or "").lower(): r["id"] for r in rows if r.get("id")}
        ids = {r["id"] for r in rows if r.get("id")}
        for name in wanted:
            found = name if name in ids else by.get(name.strip().lower())
            if found is None:
                errors.append(f"agent {a.name}: {kind}: there is no {label} '{name}' here"
                              + (f"; there are {', '.join(sorted(r['name'] for r in rows if r.get('name'))[:10])}"
                                 if rows else ""))
            else:
                plan.refs[f"{_REF_KINDS[kind]}:{name}"] = found

    if a.repos:
        await named("repos", a.repos, await load_repos(), "repository")
    if a.db_configs:
        await named("db_configs", a.db_configs, await load_db_configs(), "database")
    if a.workflow:
        await named("workflow", [a.workflow], await load_orchestrations(), "workflow")
    if a.browser is not None and a.browser.recordings:
        from core.browser import recordings

        await named("recordings", a.browser.recordings, await recordings.all_recordings(), "recording")
    return errors


def features_needed(plan: O.Plan, ws: Workspace) -> list[str]:
    """The features this plan needs that are off here: Boards for an agent's board tools, Knowledge for a Retrieve or
    Ingest step (F1203). The planner plans what the request needs; turning a feature on is the person's."""
    from core.boards import TOOL_NAMES

    steps = [*plan.steps, *(s for w in plan.inner_workflows for s in w.steps)]
    out = []
    # A board the plan names counts too (F1214): it is the workflow's own, and Boards must be on for it.
    if not ws.boards_on and (any(t in TOOL_NAMES for t in O.tool_names(plan)) or plan.boards):
        out.append("boards")
    if ws.kbs is None and (any(s.type in ("retrieve", "ingest") for s in steps)
                           or any(a.knowledge for a in plan.agents) or plan.knowledge):
        out.append("knowledge")
    return out


def _feature_block(feature: str) -> str:
    """The card's line for a feature that is off: what, where its switch is, and the other way."""
    from core.features import off_sentence

    without = "the board" if feature == "boards" else "its knowledge steps"
    return off_sentence(feature).rstrip(".") + f", or build without {without}"


def _may_turn_on() -> bool:
    """Whether this build's person may press a feature's switch (the Settings screen's admin)."""
    from core.builder_access import current_caller
    from core.product_tools.roles import Role

    caller = current_caller()
    return caller is None or caller.role.can_act_as(Role.ADMIN)


def _needs(plan: O.Plan, tools: list[str], state: dict) -> list[dict[str, str]]:
    """What each missing tool is for, as the route's lookup reads it (`{{state.plan_checked.needs}}`, SAI2-P5's
    `look_up_providers`): `{tool, does, provider?}`. `does` is the first step's own sentence that calls it, else the
    purpose of the new agent that holds it. `provider` is a service the person named (the request's `providers`), set
    only on the need whose own words name it: the lookup gives a final only to a named provider, so code never
    guesses one, and one named for one tool is never given to another."""
    from core.builder_research import _words

    request = _obj(state.get("request"))
    named = [p.strip() for p in (request.get("providers") if isinstance(request, dict) else None) or []
             if isinstance(p, str) and p.strip()]
    steps = [*plan.steps, *(s for w in plan.inner_workflows for s in w.steps)]
    out: list[dict[str, str]] = []
    for tool in tools:
        step = next((s for s in steps if s.tool == tool), None)
        agent = next((a for a in plan.agents if tool in a.tools), None)
        does = (step.does or step.name) if step else (agent.purpose if agent else "")
        need = {"tool": tool, **({"does": does.strip()[:200]} if does and does.strip() else {})}
        said = set(_words(" ".join([tool.replace("_", " "), does or "",
                                    *((step.name, step.prompt or "") if step else ())])))
        provider = [p for p in named if set(_words(p)) and set(_words(p)) <= said]
        if len(provider) == 1:
            need["provider"] = provider[0][:80]
        out.append(need)
    return out


def blocked(plan: O.Plan, state: dict) -> dict[str, str]:
    """Each tool a policy blocks where this plan uses it, with why, in the person's words: the run could not call it,
    so the plan cannot be built as it is (F964; SAI2's point 1: a block is not an approval). Only the plan's own
    uses block it: its new agents' tools and the Tool steps it writes; on an update, a step it leaves as it is
    never does (SAI2's review, S2). A reused agent's blocked tools are said on the card, as it cannot use them today
    either. The person's to change, not the planner's: never sent back to it (S1)."""
    new = {a.name for a in plan.agents}
    base = _base(state) if plan.kind == "update" else None
    kept = {x.id: x.model_dump() for x in base.steps} if base is not None else {}
    written = {x.id for x in [*plan.steps, *(y for w in plan.inner_workflows for y in w.steps)]
               if kept.get(x.id) != x.model_dump()}
    out: dict[str, str] = {}
    for g in plan.gates:
        if g.decision == "deny" and (g.kind == "step" and g.step in written or g.kind == "agent" and g.who in new):
            out.setdefault(g.tool, f"{_WHOSE[g.set_by].format(who=g.who)} blocks `{g.tool}` for "
                           + (f'the step "{g.who}"' if g.kind == "step" else g.who)
                           + (": change it in Settings, or build without it" if g.set_by != "agent"
                              else ": change it on the agent, or build without it"))
    return out


#: What set a gate, in the card's words.
_WHOSE = {"workspace": "this workspace's tool policy", "agent": "{who}'s own tool policy",
          "build": "this build"}


def _written(plan: O.Plan, base: O.Plan | None) -> dict:
    """What the plan itself writes: the whole plan on a create; on an update, the steps it adds or changes and its
    own parts, never the workflow's steps left as they are."""
    dumped = plan.model_dump()
    if base is None or plan.kind != "update":
        return dumped
    before = {s.id: s.model_dump() for s in base.steps}
    dumped["steps"] = [s for s in dumped["steps"] if before.get(s["id"]) != s]
    return dumped


#: What goes back to the planner for each part of a plan that asked for a secret (F1093).
NEVER_ASK = ("asks the person for a key, a token or a password: never ask for one. A service's tool is planned as "
             "it is, and its key comes through a Connect card after the yes; ask only what the person alone knows")


def _without_secret_asks(plan: O.Plan, base: O.Plan | None) -> tuple[O.Plan, list[str]]:
    """The plan with every part that asks the person for a secret taken out, and what goes back to the planner for
    each (F1093; H45 res-05's open question asked for the Stripe and SendGrid keys). A question naming one is
    dropped; a sentence of prose that asks for one is cut. Code's floor: a plan reviewed after its sendbacks never
    shows one. On an update, only what this plan writes."""
    from core.secret_scrub import asks_for_a_secret, without_secret_asks

    issues: list[str] = []
    questions = [q for q in plan.questions if not asks_for_a_secret(q)]
    if len(questions) != len(plan.questions):
        issues.append(f"questions: an open question {NEVER_ASK}")

    def prose(where: str, text: str | None) -> str | None:
        cut, was = without_secret_asks(text or "", line=None)
        if not was:
            return text
        issues.append(f"{where} {NEVER_ASK}")
        return cut

    kept = {s.id: s.model_dump() for s in base.steps} if base is not None else {}

    def step(s: O.Step) -> O.Step:
        if kept.get(s.id) == s.model_dump():
            return s
        return s.model_copy(update={"name": prose(f"step {s.id}: its name", s.name) or s.name,
                                    "does": prose(f"step {s.id}: what it does", s.does) or ""})

    cleaned = plan.model_copy(update={
        "questions": questions,
        "summary": prose("summary: it", plan.summary) or "",
        "steps": [step(s) for s in plan.steps],
        "agents": [a.model_copy(update={"purpose": prose(f"agent {a.name}: its purpose", a.purpose) or ""})
                   for a in plan.agents],
        "inner_workflows": [w.model_copy(update={"steps": [step(s) for s in w.steps]})
                            for w in plan.inner_workflows],
    })
    return cleaned, issues


def _objects_read_as_text(s: O.Step, plan: O.Plan) -> list[str]:
    """A code step reading an object as text (F1359: cap-05's Transform ran `re.search` on a Human step's answer). Text
    from a person is a field of a Human step (its `human_fields` by name; with none, its answer is the person's words,
    F1549) and an Extract JSON step answers the JSON it pulled out, so text read out of either is a field of it. A Tool
    step's answer is F1358's (parsed for a code step that reads its fields), so it is not held here."""
    from core.native_builder.compile import text_reads
    from core.orchestration.step_answers import human_fields

    steps = [*plan.steps, *(x for w in plan.inner_workflows for x in w.steps)]
    objects = {x.id: x for x in steps if x.type in ("human", "extract_json")}
    out = []
    for key in sorted(text_reads((s.config or {}).get("transform_code") or "", set(objects))):
        if objects[key].type != "human":
            what, then = "the JSON it pulled out, an object or a list", "read a field of it"
            read = f"`state.{key}.feedback`, `state.{key}['name']`"
        elif names := [f["name"] for f in human_fields(objects[key].config or {})]:
            what = f"a person's answer, an object of its `human_fields` by name ({', '.join(f'`{n}`' for n in names)})"
            then, read = "read a field of it", f"`state.{key}.{names[0]}`, `state.{key}['{names[0]}']`"
        else:
            what = "a person's answer, an object only once it has `human_fields`"
            then = ('give it a field in `config.human_fields`, e.g. `{"name": "request", "type": "textarea", '
                    '"label": "The request"}`, and read that')
            read = f"`state.{key}.request`"
        out.append(f"step {s.id}: its code reads `state.{key}` as text, but step {key} is {what}: {then} ({read}). "
                   "The run's own message is `state.user_input`: read it there, never ask a person for it again")
    return out


#: Said once a run (Naveen 11-05, F1394): a field a step reads out of a Tool step's answer that the answer has not.
_ANSWER_FIELDS_SAID = "_answer_fields_said"


#: A field a prompt writes as code (F1705): a dotted path to an answer's field outside a template (`find.humidity`,
#: `state.find.humidity`), or a backticked name (`` `humidity` ``). A plain word is never read as one.
_DOTTED_FIELD = re.compile(r"(?<![\w.{])(?:state\.)?([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b(?!\s*\}\})")
_BACKTICKED = re.compile(r"`([A-Za-z_]\w*)`")
#: Backticked words that are literals, never an answer's field.
_NOT_FIELDS = frozenset({"true", "false", "null", "none", "json", "csv", "yes", "no"})


def _whole_reads(x: O.Step) -> set[str]:
    """The keys an llm or agent step reads whole (F1705): `{{ state.key }}` in its prompt, or its input keys."""
    from core.templating import STATE_REF, one_form

    if x.type not in ("llm", "agent"):
        return set()
    whole = {m.group(1) for m in STATE_REF.finditer(one_form(x.prompt or "")) if "." not in m.group(1)}
    return whole | {k for k in ((x.config or {}).get("input_keys") or []) if isinstance(k, str)}


def _prompt_fields(x: O.Step) -> list[str]:
    """Each field of an answer an llm or agent step reads whole that its prompt writes as code (F1705), as
    `key.field`: a dotted path names its key; a backticked name is a field of each answer it reads whole."""
    from core.templating import STATE_REF, one_form

    whole = _whole_reads(x)
    if not whole:
        return []
    prose = STATE_REF.sub(" ", one_form(x.prompt or ""))
    out = [f"{key}.{field}" for key, field in _DOTTED_FIELD.findall(prose) if key in whole]
    # A backticked name is a field only as a field is written: lower case, never a literal, a step's or a tool's name.
    names = [n for n in _BACKTICKED.findall(prose) if n == n.lower() and n not in _NOT_FIELDS and n not in whole
             and n != (x.tool or "") and n != x.id]
    out += [f"{key}.{name}" for name in names for key in sorted(whole)]
    return list(dict.fromkeys(out))


#: A plan sent back once for a step that reads a tool's whole answer and names none of its fields (F1705).
USES_FIELDS_SENT_BACK = "_uses_fields_sent_back"


def _whole_answers_unnamed(plan: O.Plan, ws: Workspace, state: dict, readers: set[str]) -> tuple[list[str],
                                                                                                    list[str]]:
    """An llm or agent step that reads the whole object answer of a tool step whose tool declares its shape, and names
    none of its fields (F1705): nothing can tell from its words which field it means, so it is sent back once a run to
    name them in `uses_fields`; a plan that still names none is built, and its card says that use isn't checked. A
    page read's own answer, a list answer and a tool that declares no shape are not asked. (errors, notes)"""
    from core.native_builder.structure import ANSWERS, answer_fields

    steps = [*plan.steps, *(x for w in plan.inner_workflows for x in w.steps)]
    declared: dict[str, tuple[O.Step, tuple[str, ...]]] = {}
    for s in steps:
        if s.type == "tool" and s.tool and s.tool not in ANSWERS and (fields := answer_fields(s.tool, ws.tools)):
            declared[str((s.config or {}).get("output_key") or s.id)] = (s, fields)
    unnamed = [(x, key, *declared[key]) for x in steps if x.id in readers
               for key in sorted(_whole_reads(x) & declared.keys())
               if not any(str(u).partition(".")[0] == key for u in [*x.uses_fields, *_prompt_fields(x)])]
    if not unnamed:
        return [], []
    if not state.get(USES_FIELDS_SENT_BACK):
        state[USES_FIELDS_SENT_BACK] = True
        return [f"step {x.id}: reads the whole answer of step {w.id} (`{w.tool}`, an object with "
                f"{', '.join(f'`{f}`' for f in fields)}): name in `uses_fields` the fields of it this step uses, as "
                f"`{key}.<field>`, so each is checked against what the tool answers" for x, key, w, fields in unnamed], []
    return [], [f"Step \"{x.name}\"'s use of \"{w.name}\"'s answer isn't checked: it reads the whole answer and names "
                "none of its fields" for x, key, w, fields in unnamed]


def _answers_read_past(plan: O.Plan, ws: Workspace, readers: set[str]) -> tuple[list[str], list[str]]:
    """A step reading what a Tool step's answer has not (F1394: the Porto plan fetched Open-Meteo with `scrape_url`
    and its Transform read `daily` out of `{success, url, markdown}`, a KeyError on the first run), held by the saved
    workflow validator's own rule (`builder_tools.tool_answer_misses`, F1620): the same reads, to the same depth, in
    a template, a condition, a Loop's body through its item and a Transform's code. Each workflow of the plan is read
    on its own, as it runs; only the steps in `readers` (what this plan writes) are held.

    Said in the plan check's words: a first field the answer lacks as F1394 said it, with the fields it has and the
    two ways on; a read that goes wrong deeper in, with what the declaration has there. Returns (errors, notes): what
    goes back to the planner, and what the card says. A read past an MCP tool's declaration is a note, never sent
    back, as its server's own word can be wrong and the run reads whatever the tool answers."""
    from core.builder_tools import tool_answer_misses
    from core.native_builder.compile import _RESULT_TYPES, _engine_step

    answers = answers_of(ws.tools)
    errors: list[str] = []
    notes: list[str] = []
    for steps in [plan.steps, *(w.steps for w in plan.inner_workflows)]:
        saved = []
        for x in steps:
            step = _engine_step(x, agent_ids={}, workflow_ids={}, end_id=None, issues=[])
            if "output_key" not in step and step["type"] in _RESULT_TYPES:
                step["output_key"] = step["id"]
            # The fields it says it uses, and any its prompt writes as code (F1705): held as reads of the answer.
            if uses := list(dict.fromkeys([*x.uses_fields, *_prompt_fields(x)])):
                step["uses_fields"] = uses
            saved.append(step)
        firsts: dict[tuple[str, str, str], list] = {}
        # Held to the Tool step a run brings to each read, from the plan's first step, as the validator holds them
        # (F1621).
        for m in tool_answer_misses(saved, answers, saved[0]["id"] if saved else None):
            if m.reader not in readers:
                continue
            if m.first:
                firsts.setdefault((m.reader, m.where, m.key), []).append(m)
                continue
            reads = "uses" if m.where == "uses_fields" else f"its {m.where} reads"
            line = (f"step {m.reader}: {reads} `{'.'.join(m.parts)}` from `state.{m.key}`, the answer of "
                    f"step {m.writer}, which calls `{m.tool}`: {m.problem}")
            if m.owner == "mcp":
                line = (f"{line}. `{m.tool}`'s own declaration of its answer does not list it, so it is said here and "
                        "not refused: the run reads whatever the tool answers")
            elif m.owner == "custom":
                line += f", which is `{m.tool}`'s output schema"
            (notes if m.owner == "mcp" else errors).append(line)
        for (reader, where, key), found in firsts.items():
            m = found[0]
            lacks = list(dict.fromkeys(x.parts[0] for x in found))
            page = (" (a page's text is in `markdown`, and so is an API's JSON fetched as a page: parse it there)"
                    if "markdown" in m.has else "")
            reads = "uses" if where == "uses_fields" else f"its {where} reads"
            line = (f"step {reader}: {reads} {', '.join(f'`{f}`' for f in lacks)} from `state.{key}`, an "
                    f"answer with no such field: step {m.writer} calls `{m.tool}`, which answers an object with "
                    f"{', '.join(f'`{f}`' for f in m.has)}")
            if m.owner == "mcp":
                notes.append(f"{line}, by its own declaration, which may be wrong: the run reads whatever the tool "
                             "answers")
            elif where == "uses_fields":
                # A field it assumed the tool answers (F1675): what it has, another tool, or said as not done.
                errors.append(f"{line}. Use a field it has, find a tool that answers it, or say in `asked` that this "
                              "part is not done, with why_not")
            else:
                errors.append(f"{line}. Read a field it has{page}, or call a JSON API with a GET tool, which answers "
                              "its JSON (a tool nothing here provides is looked up, and made after the yes)")
    return list(dict.fromkeys(errors)), list(dict.fromkeys(notes))


#: Said once a run (Naveen 11-05, F1402): a Tool step's argument that writes an object answer as text.
_OBJECT_TEXT_SAID = "_object_text_said"
#: That a plan whose workflow closes none of the tasks it takes went back once (F1818).
TASK_LEFT_OPEN_SAID = "_task_left_open_said"


def _objects_put_as_text(s: O.Step, plan: O.Plan, ws: Workspace) -> list[str]:
    """A Tool step's argument writing a whole object as text (F1402: prod-14's `vault_write` path was
    `summaries/launch_notes_{{ state.fetch_launch_notes }}`, the whole `scrape_url` answer written as its JSON, and the
    run failed with Errno 36). A reference inside text is written as text, an object as its JSON; one alone keeps its
    type (`steps.render_tool_arguments`), so it is text only where the tool declares the argument as text
    (`Workspace.takes`). An object is a known answer (`structure.answer_fields`) or a field of it that is a list or an
    object (`structure.answer_objects`)."""
    from core.native_builder.structure import answer_fields, answer_objects
    from core.templating import STATE_REF

    args = (s.config or {}).get("tool_arguments")
    if s.type != "tool" or not isinstance(args, dict):
        return []
    known = {}
    for x in [*plan.steps, *(x for w in plan.inner_workflows for x in w.steps)]:
        if x.type == "tool" and x.id != s.id and (fields := answer_fields(x.tool, ws.tools)) is not None:
            known[str((x.config or {}).get("output_key") or x.id)] = (x, fields, answer_objects(x.tool, ws.tools))
    if not known:
        return []
    props = (ws.takes.get(s.tool or "") or {}).get("properties") or {}

    def strings(value: Any) -> list[str]:
        if isinstance(value, dict):
            return [t for v in value.values() for t in strings(v)]
        if isinstance(value, list):
            return [t for v in value for t in strings(v)]
        return [value] if isinstance(value, str) else []

    out = []
    for arg, value in args.items():
        for text in strings(value):
            alone = STATE_REF.fullmatch(text.strip())
            if alone and not (value is text and isinstance(props.get(arg), dict) and
                              props[arg].get("type") == "string"):
                continue
            for ref in STATE_REF.findall(text):
                head, _, rest = ref.partition(".")
                if head not in known:
                    continue
                writer, has, objects = known[head]
                if not rest:
                    plain = [f for f in has if f not in objects]
                    meant = "markdown" if "markdown" in has else (plain or has)[0]
                    what = (f"the whole answer of step {writer.id}, the object `{writer.tool}` answers with "
                            f"{', '.join(f'`{f}`' for f in has)}")
                    then = f"put in the field meant, e.g. `{{{{ state.{head}.{meant} }}}}`"
                elif rest in objects:
                    schema = next((t.get("outputSchema") for t in ws.tools if t.get("name") == writer.tool), None)
                    kind = ("an object" if isinstance(schema, dict) and
                            ((schema.get("properties") or {}).get(rest) or {}).get("type") == "object" else "a list")
                    what = f"{kind} in the answer of step {writer.id}"
                    then = "put in the one item's field meant, or have a step write the text first"
                else:
                    continue
                out.append(f"step {s.id}: its argument `{arg}` puts `{{{{ state.{ref} }}}}` into text, but that is "
                           f"{what}, which would be written as its JSON: {then}")
    return out


async def _rules(plan: O.Plan, ws: Workspace, state: dict, notes: list[str] | None = None) -> list[str]:
    """The planner's rules a structure check cannot see (P1's findings, F866b). What only the card says goes into
    `notes`."""
    from core.boards import TOOL_NAMES

    errors = []
    from core.native_builder.change_tools import _ASKS_SECRET, _ASKS_WAY_IN

    # On an update, the workflow's own steps left as they are were not written by this plan: only what it adds or
    # changes is held to these rules (SAI2's check of 80de4238; `_written`'s rule for keys). Inner workflows are new.
    base = _base(state) if plan.kind == "update" else None
    kept = {x.id: x.model_dump() for x in base.steps} if base is not None else {}
    written = [x for x in plan.steps if kept.get(x.id) != x.model_dump()]
    for s in [*written, *(x for w in plan.inner_workflows for x in w.steps)]:
        if s.type == "human":
            # What a run asks its person is kept in the run: never a key, a password or how to connect a service
            # (gpt-oss on dev planned "connect your Xero account by providing the API key" as a step; SAI2, 10-23).
            asked = " / ".join([s.prompt or "", json.dumps((s.config or {}).get("human_fields") or [])])
            if _ASKS_SECRET.search(asked) or _ASKS_WAY_IN.search(asked):
                errors.append(f"step {s.id}: a person is never asked for a key, a password or how to connect a "
                              "service while a workflow runs: a key is added in Settings → Vault or on a Connect "
                              "card. Ask only what the person alone knows.")
        if setup_step(f"{s.name} {s.does}"):
            errors.append(f"step {s.id}: \"{s.name}\" is done once by the person, never by each run: the plan's "
                          "Connect card after the yes covers connecting a service, and a step only does what each run "
                          "does; take it out")
        if s.type == "tool" and s.tool == FORM_TOOL:
            errors.append(f"step {s.id}: {FORM_TOOL_SAID}")
        if s.type == "tool" and s.tool in TOOL_NAMES:
            errors.append(f"step {s.id}: board tools are an agent's, not a Tool step's: give `{s.tool}` to the "
                          "agent of an agent step")
        if s.type == "transform" and not ws.code_steps:
            errors.append(f"step {s.id}: this workspace's plan does not run code, so there are no transform steps: "
                          "use an `llm` step to reshape data")
        elif s.type == "transform" and (reach := reaches_out((s.config or {}).get("transform_code") or "")):
            errors.append(f"step {s.id}: its code does not parse ({reach[1]}): fix it" if reach[0] == "parse" else
                          f"step {s.id}: its code uses `{reach[1]}`, but a step reaches a service through a tool, "
                          "and its key through the Vault, never from code. Plan a tool step for the service (a tool "
                          "nothing here provides is looked up, or built without); code works on the run's own data")
        if s.type == "transform":
            errors += _objects_read_as_text(s, plan)
        if s.type == "extract_json" and s.id not in kept:
            # Retired for new steps (F1553, Naveen 11-12): it found JSON only when the model wrote some, and a miss
            # branched on nothing. A model's answer declares its fields; an existing Extract JSON step still runs.
            errors.append(f"step {s.id}: Extract JSON is retired for new steps: give the step whose answer it reads "
                          "`config.output_fields` (e.g. `[{\"name\": \"risky\", \"type\": \"boolean\"}]`, which the "
                          "run holds its model to) and read `state.<that step's id>.<field>`; take this step out")
    lacks, card = _answers_read_past(plan, ws, {x.id for x in [*written, *(
        x for w in plan.inner_workflows for x in w.steps)]})
    if notes is not None:
        notes += card
    if not state.get(_ANSWER_FIELDS_SAID) and lacks:
        state[_ANSWER_FIELDS_SAID] = True
        errors += lacks
    # A whole answer read with none of its fields named (F1705): sent back once, then said on the card.
    unnamed, unchecked = _whole_answers_unnamed(plan, ws, state, {x.id for x in [*written, *(
        x for w in plan.inner_workflows for x in w.steps)]})
    errors += unnamed
    if notes is not None:
        notes += unchecked
    if not state.get(_OBJECT_TEXT_SAID) and (as_text := [line for s in [*written, *(
            x for w in plan.inner_workflows for x in w.steps)] for line in _objects_put_as_text(s, plan, ws)]):
        state[_OBJECT_TEXT_SAID] = True
        errors += as_text
    # A feature that is off, where the plan needs it, is the person's to turn on, never the planner's to take out
    # (F1203): `features_needed`, a block on the card with its switch. Board tools are still never looked up as a
    # missing tool (F866b's invented "Board" provider; SAI2's review, 7).
    # When a board is the right thing at all (F1254): not for a hand-off, and never one nothing reads.
    errors += boards_rule.issues(plan)
    # A workflow that runs while its board has an open task, and closes none (F1818): sent back once, then said on the
    # card.
    if left := boards_rule.left_open(plan):
        if not state.get(TASK_LEFT_OPEN_SAID):
            state[TASK_LEFT_OPEN_SAID] = True
            errors.append("schedule: it runs while a board has an open task, and no step closes the one "
                          f"step {left[0]} takes, so its next check would do the same task again. Have "
                          f"{left[0]} answer the card's id with its other fields, and end with an agent step, by "
                          "the same agent, that closes that card once the work is done (board_update, with what came "
                          "of it)")
        elif notes is not None:
            notes.append("No step closes the task it takes, so its next check would do the same task again: close it "
                         "on the board yourself, or ask for a step that closes it")
    if len([b for b in plan.boards if not b.yours]) > 1:
        # The build gives or makes one board itself (F1214): two new boards are one too many. Several boards already
        # here are the person's to give, and the card says where (F1736), never a plan refused for them.
        errors.append("boards: a build has one board, the workflow's own; name only the one the person asked for")
    if state.get("intent") == "update" and plan.kind == "create" and _base(state) is not None:
        errors.append("kind: the person asked to change the workflow open here: write kind update, with edits by its "
                      "step ids")
    if plan.kind == "update" and plan.schedule and (open_id := _orch_id(plan, state)):
        from core.store import schedules

        if any(s.get("target_id") == open_id for s in await schedules.load()):
            # Changing when it runs is a change of its own (the change route's ops), not a second schedule.
            errors.append("schedule: this workflow already runs on a schedule; leave schedule out: moving it is a "
                          "change of its own")
    if plan.agents and state.get("can_create_agents") is False:
        errors.append("agents: this conversation uses existing agents only; give each step one of theirs by id")
    errors += _api_names(plan, state)
    # A second of a workflow by the last build's agents (F1292). One by its name, or an agent by its name, is the
    # person's question, which `check_build` asks (F1395): never sent back here, so F1292 is not said beside it.
    if not name_clashes(plan.model_dump(), ws) and not _chose_a_second(state):
        errors += _the_last_build_again(plan, ws, state)
    return errors


# ── a name already here: the person's question, asked by code (F1395) ────────────────────────────────────────────
# A new workflow named like one here was sent back to the planner (F1229), which once answered in words and ended in
# "Say it another way" (BLD1's media dry run, 11-05). Now `check_build` asks the person on F1253's form before any
# plan, for a workflow or a new agent named like one here, and carries out their answer itself.

#: Each name asked about, by `kind:id`: {kind, id, name, new_of, new, label, options, chosen}. `chosen` is "change"
#: or "reuse" (the first option), or "new" (the second), once the person answered.
CLASH_KEY = "name_clashes"
_WORKFLOW_ASKS = "A workflow called “{name}” is already here. Should this change it, or be a new one?"
_AGENT_ASKS = "An agent called “{name}” is already here. Should this use it, or make a new one?"


def _name_key(name: Any) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", str(name or "")).casefold() if c.isalnum())


def name_clashes(draft: dict, ws: Workspace) -> list[dict]:
    """What a draft names like something already here: a new workflow's title (a create only: an update keeps its
    own), and each new agent's name. `{kind, id, name, new_of}`, `new_of` the draft's own name for it."""
    found = []
    if draft.get("kind") == "create" and (want := _name_key(draft.get("title"))):
        found += [{"kind": "workflow", "id": i, "name": str(w.get("name")), "new_of": str(draft.get("title"))}
                  for i, w in ws.workflows.items() if _name_key(w.get("name")) == want][:1]
    for agent in draft.get("agents") or []:
        want = _name_key(agent.get("name")) if isinstance(agent, dict) else ""
        found += [{"kind": "agent", "id": i, "name": str(a.get("name")), "new_of": str(agent.get("name"))}
                  for i, a in ws.agents.items() if want and _name_key(a.get("name")) == want][:1]
    return found


def _free_name(name: str, taken: set[str], words: str, beside: str) -> str:
    """A name for a second of `name`, free among `taken` (keys): with the first proper name the draft's words have
    mid-sentence that the one here doesn't ("the Delft desk" → "… – Delft"), else numbered from 2."""
    here = {_name_key(w) for w in re.findall(r"[^\W\d_]+", beside)}
    own = [w for w in re.findall(r"(?<=[^\W\d_] )[A-Z][^\W\d_]{2,}", words) if _name_key(w) not in here]
    for candidate in [f"{name} – {w}" for w in own[:1]] + [f"{name} {n}" for n in range(2, 100)]:
        if _name_key(candidate) not in taken:
            return candidate
    return f"{name} {len(taken) + 2}"


def _clash_record(clash: dict, draft: dict, ws: Workspace) -> dict:
    name = clash["name"]
    if clash["kind"] == "workflow":
        row = ws.workflows.get(clash["id"]) or {}
        new = _free_name(name, {_name_key(w.get("name")) for w in ws.workflows.values()},
                         f"{draft.get('title') or ''}. {draft.get('summary') or ''}",
                         f"{name} {row.get('description') or ''}")
        return {**clash, "new": new, "label": _WORKFLOW_ASKS.format(name=name),
                "options": [f"Change “{name}” to do this", f"Build a new one named “{new}”"]}
    purpose = next((str(a.get("purpose") or "") for a in draft.get("agents") or []
                    if isinstance(a, dict) and a.get("name") == clash["new_of"]), "")
    row = ws.agents.get(clash["id"]) or {}
    new = _free_name(name, {_name_key(a.get("name")) for a in ws.agents.values()}, purpose,
                     f"{name} {row.get('description') or ''}")
    return {**clash, "new": new, "label": _AGENT_ASKS.format(name=name),
            "options": [f"Use the “{name}” already here", f"Make a new one named “{new}”"]}


def _chosen(answer: Any, record: dict) -> str:
    """The person's answer as code's choice: the first option ("change" a workflow, "reuse" an agent) or the second
    ("new"), by the option's words or, typed in the chat box, by what it says. Anything unclear is a new one: a
    second is undone by deleting it, a change to the one here is not."""
    first = "change" if record["kind"] == "workflow" else "reuse"
    said = _name_key(answer)
    if said == _name_key(record["options"][0]):
        return first
    if said == _name_key(record["options"][1]) or _name_key(record["new"]) in said:
        return "new"
    words = str(answer or "").casefold()
    if re.search(r"\b(new|another|second|separate)\b", words):
        return "new"
    return first if re.search(r"\b(change|update|use|that one|existing)\b", words) else "new"


def _clash_answers(state: dict) -> dict[str, dict]:
    """The names asked about, each with the person's choice once they answered (read through F1226's seam)."""
    from core.native_builder.change_tools import asked_before

    records = state.get(CLASH_KEY) if isinstance(state.get(CLASH_KEY), dict) else {}
    for key, record in records.items():
        if not record.get("chosen") and (was := asked_before(state, "which", key, record["label"])) and (
                was.get("answer") not in (None, "")):
            record["chosen"] = _chosen(was["answer"], record)
    return records


def _chose_a_second(state: dict | None) -> bool:
    return any(r.get("chosen") == "new" for r in _clash_answers(state or {}).values())


def change_it_waits(state: dict) -> dict | None:
    """The workflow the person chose to change on the name question, until the run reads it as the one to change."""
    return next((r for r in _clash_answers(state).values() if r["kind"] == "workflow" and r.get("chosen") == "change"
                 and state.get("current_orchestration_id") != r["id"]), None)


def _as_chosen(draft: dict, records: dict[str, dict]) -> dict:
    """The draft with each answered name carried out: a new workflow's or agent's new name, or the agent here in
    place of a new one of its name (its steps, a team's members and `reuse_agents` name it by id)."""
    draft = json.loads(json.dumps(draft))
    for record in records.values():
        chosen, mine = record.get("chosen"), _name_key(record["new_of"])
        if record["kind"] == "workflow" and chosen == "new" and _name_key(draft.get("title")) == mine:
            draft["title"] = record["new"]
        ours = [a for a in draft.get("agents") or [] if isinstance(a, dict) and _name_key(a.get("name")) == mine]
        if record["kind"] != "agent" or chosen not in ("new", "reuse") or not ours:
            continue
        to, names = (record["new"] if chosen == "new" else record["id"]), {str(a.get("name")) for a in ours}
        if chosen == "new":
            for a in ours:
                a["name"] = to
        else:
            draft["agents"] = [a for a in draft.get("agents") or [] if a not in ours]
            draft["reuse_agents"] = list(dict.fromkeys([*(draft.get("reuse_agents") or []), to]))
        for step in draft.get("steps") or []:
            if isinstance(step, dict) and step.get("agent") in names:
                step["agent"] = to
        for a in draft.get("agents") or []:
            if isinstance(a, dict) and a.get("members"):
                a["members"] = [to if m in names else m for m in a["members"]]
    return draft


def _ask_names(base: dict, draft: dict, ws: Workspace, state: dict) -> tuple[dict | None, dict, list[str]]:
    """The names a draft shares with what is here, asked once on a form (F1253), each one of the request's questions
    (F1226); once the request has asked enough, each is a new one, said on the review. Returns the ask (or None),
    the draft as the person's answers have it, and what the review says."""
    from core.native_builder.change_tools import QUESTIONS, asked_before, form_text, note_question, questions_asked

    records = _clash_answers(state)
    fresh = [c for c in name_clashes(_as_chosen(draft, records), ws) if f"{c['kind']}:{c['id']}" not in records]
    _, run = _run()
    form, said = [], []
    for clash in fresh:
        key, record = f"{clash['kind']}:{clash['id']}", _clash_record(clash, draft, ws)
        records[key] = record
        if questions_asked(state, run) >= QUESTIONS or asked_before(state, "which", key, record["label"]):
            record["chosen"] = "new"
            said.append(f"“{record['name']}” is already here, so this one is named “{record['new']}”.")
            continue
        form.append({"name": f"q{len(form) + 1}", "type": "choice", "label": record["label"],
                     "options": record["options"]})
        note_question(state, "which", key, record["label"], field=form[-1]["name"])
    state[CLASH_KEY] = records
    if form:
        return {**base, "outcome": "ask", "question": form_text("Before I plan it:", form), "form": form}, draft, []
    return None, _as_chosen(draft, records), said


def _the_last_build_again(plan: O.Plan, ws: Workspace, state: dict) -> list[str]:
    """The workflow this conversation built, made again under another name (F1292, CAP3's cap-04 A1): a new
    workflow whose steps use its agents, at least two of them or all of them when it has fewer, is that one again.
    Sent back: a change to it, or, when the person may want two, one question. One shared agent is a workflow of its
    own; F1229's same-name rule is said first."""
    from core.native_builder.target import LAST_BUILT_KEY

    ident = state.get(LAST_BUILT_KEY)
    last = ws.workflows.get(str(ident)) if plan.kind == "create" and ident else None
    if not last:
        return []
    theirs = {str(s.get("agent_id")) for s in last.get("steps") or [] if isinstance(s, dict) and s.get("agent_id")}
    steps = [*plan.steps, *(s for w in plan.inner_workflows for s in w.steps)]
    shared = theirs & {str(s.agent) for s in steps if s.agent}
    if not theirs or len(shared) < min(2, len(theirs)):
        return []
    return [f"title: this is \"{last.get('name')}\", which this conversation built (id {ident}), made again with its "
            "agents. When the person means that one, this is a change to it: plan it as kind update of that one; if "
            "they may want a second, ask once with ask_person, and give it a name of its own"]


def _api_names(plan: O.Plan, state: dict) -> list[str]:
    """A tool that names a provider whose API was read, but none of its calls: the plan calls a read API's endpoint by
    its tool's name, so code makes exactly that call (A7, F944). A tool of an API the plan names in `apis` is that
    spec's, by the spec's own names (F1225, F1298): never held to the web lookup's."""
    from core.builder_research import _words
    from core.native_builder.own_api import prefix_of

    findings = _obj(state.get(FINDINGS_KEY))
    own = tuple(prefix_of(p.name) + "_" for p in plan.apis)
    errors = []
    for option in (findings or {}).get("options") or [] if isinstance(findings, dict) else []:
        spec = option.get("api") if isinstance(option.get("api"), dict) else None
        tools = [e.get("tool") for e in (spec or {}).get("endpoints") or [] if e.get("tool")]
        if not tools:
            continue
        provider = set(_words(str(option.get("provider") or "")))
        for name in O.tool_names(plan):
            if own and name.startswith(own):
                continue
            if name not in tools and provider and provider <= set(_words(name.replace("_", " "))):
                errors.append(f"`{name}`: {option.get('provider')}'s API was read; call it by its tools' names: "
                              + ", ".join(f"`{t}`" for t in tools))
    return errors


#: What a build's code may not import: each reaches a service, runs a program, or builds an import from text (F947).
_REACHES = frozenset({"requests", "httpx", "urllib3", "aiohttp", "socket", "socketserver", "subprocess",
                      "ftplib", "smtplib", "poplib", "imaplib", "nntplib", "telnetlib", "websocket", "websockets",
                      "importlib", "ssl", "ctypes", "multiprocessing", "pty", "xmlrpc", "paramiko", "pycurl"})
#: The parts of `urllib` and `http` that reach something; the rest (`urllib.parse`, `http.HTTPStatus`,
#: `http.cookies`) only reads text (SAI2's re-check, 3).
_REACHING_PARTS = {"urllib": frozenset({"request", "robotparser"}),
                   "http": frozenset({"client", "server", "cookiejar"})}
#: `os`'s names that read its environment or run a program, exactly.
_OS_NAMES = frozenset({"environ", "environb", "getenv", "getenvb", "putenv", "unsetenv", "system", "popen", "fork",
                       "forkpty", "startfile", "execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp",
                       "execvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp",
                       "spawnvpe", "posix_spawn", "posix_spawnp"})
#: The builtins that run text as code.
_RUNS_TEXT = frozenset({"exec", "eval", "compile", "__import__"})
#: Names that open a connection or a process whatever module they come from (`asyncio`'s, chiefly).
_OPENS = frozenset({"open_connection", "start_server", "open_unix_connection", "start_unix_server",
                    "create_subprocess_exec", "create_subprocess_shell"})


def _reaching(module: str, names: set[str] | None = None) -> bool:
    """Whether importing `module` (or `names` from it) reaches something."""
    parts = module.split(".")
    if parts[0] in _REACHES:
        return True
    if parts[0] in _REACHING_PARTS:
        reaching = _REACHING_PARTS[parts[0]]
        if len(parts) > 1:
            return parts[1] in reaching
        # `import urllib` alone could reach `urllib.request`; `import http` and `from http import HTTPStatus` read.
        return parts[0] == "urllib" if names is None else bool(names & reaching)
    return False


def reaches_out(code: str) -> tuple[str, str] | None:
    """`("parse", why)` for code that does not compile as the engine runs it, `("uses", what)` for code that reaches a
    service, runs a program, reads the environment or runs text as code; else None.

    Read with `ast` (an alias is the same import) at module level, as `wrap_transform` runs it (SAI2's review, S6: a
    top-level `return` cannot run; a transform sets `result`). A lint against a model's drift, not a boundary: it
    cannot see a library that fetches for you (`pandas.read_csv(url)`) — the sandbox's network is that (SAI2's row).
    """
    import ast

    try:
        tree = ast.parse(code or "", "<transform>", "exec")
        compile(tree, "<transform>", "exec")
    except SyntaxError as e:
        why = str(e.msg)
        if "return" in why:
            why += "; a transform puts its answer in `result` (result = ...) instead"
        return "parse", why
    os_aliases, imported = {"os"}, set()
    opened = {id(n.args[0]) for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
              and n.func.id == "open" and n.args}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "os":
                    os_aliases.add(alias.asname or "os")
                if _reaching(alias.name):
                    return "uses", alias.name
        elif isinstance(node, ast.ImportFrom):
            module, names = node.module or "", {a.name for a in node.names}
            imported |= {a.asname or a.name for a in node.names}
            if _reaching(module, names):
                return "uses", module
            if module == "os" and (bad := sorted(names & _OS_NAMES)):
                return "uses", f"os.{bad[0]}"
            if "__import__" in names:
                return "uses", "__import__"
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
                and len(node.args) > 1 and isinstance(node.args[1], ast.Constant)):
            # `getattr(os, "environ")` is `os.environ`; `getattr(row, "system")` is the row's (SAI2's re-check, 3).
            obj, name = node.args[0], node.args[1].value
            on_os = isinstance(obj, ast.Name) and obj.id in os_aliases
            if name in (_RUNS_TEXT | _OPENS | {"__builtins__"}) or (on_os and name in _OS_NAMES):
                return "uses", str(name)
        if isinstance(node, ast.Attribute):
            base = node.value.id if isinstance(node.value, ast.Name) else None
            if base in os_aliases and node.attr in _OS_NAMES:
                return "uses", f"os.{node.attr}"
            if base in _REACHING_PARTS and node.attr in _REACHING_PARTS[base]:
                return "uses", f"{base}.{node.attr}"
            if node.attr in ("__import__", "__builtins__") or node.attr in _OPENS:
                return "uses", node.attr
        elif isinstance(node, ast.Name) and node.id not in imported and (
                node.id in _RUNS_TEXT or node.id == "__builtins__"):
            # The builtin only: `from re import compile` is re's (SAI2's re-check, 3).
            return "uses", node.id
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
            if text.startswith("/proc/") and (id(node) in opened or not any(c.isspace() for c in text)):
                return "uses", text
            if text in ("__import__", "__builtins__"):
                return "uses", text
    return None


async def _make_room(plan: O.Plan, state: dict) -> tuple[O.Plan, dict[str, str], list[str]]:
    """A read API's tool whose name is already taken here (F944; SAI2's addition 1): the same provider's own HTTP tool
    (its URL on one of the provider's own domains) is the one used; anything else is left alone, never adopted or
    overwritten, and this build makes its own as `<name>_2`, which the plan's steps and agents then call. Returns the
    plan, `{new name: the endpoint's}` and the card's notes."""
    from core.builder_research import _host, _registrable_domain
    from core.store.resources import load_tools

    findings = _obj(state.get(FINDINGS_KEY))
    owned: dict[str, set[str]] = {}
    for option in (findings or {}).get("options") or [] if isinstance(findings, dict) else []:
        spec = option.get("api") if isinstance(option.get("api"), dict) else None
        for e in (spec or {}).get("endpoints") or []:
            if e.get("tool"):
                owned[e["tool"]] = {str(d) for d in option.get("own_domains") or []}
    used = set(O.tool_names(plan))
    if not owned or not used & owned.keys():
        return plan, {}, []
    tools = {t.get("name"): t for t in await load_tools()}
    renames: dict[str, str] = {}
    for name in sorted(used & owned.keys()):
        taken = tools.get(name)
        # The same provider's own tool is used, once connected; one still waiting for its card (another build's) is
        # that build's, never adopted (SAI2's review, 5).
        from core.http_tool import _UNCONNECTED

        if taken is None or (taken.get("tool_type") == "http"
                             and not _UNCONNECTED.search(str(taken.get("base_lock") or ""))
                             and _registrable_domain(_host(str(taken.get("url") or ""))) in owned[name]):
            continue
        n = 2
        while f"{name}_{n}" in tools or f"{name}_{n}" in used:
            n += 1
        renames[name] = f"{name}_{n}"
    if not renames:
        return plan, {}, []
    out = plan.model_copy(deep=True)
    for step in [*out.steps, *(x for w in out.inner_workflows for x in w.steps)]:
        if step.tool in renames:
            step.tool = renames[step.tool]
    out.agents = [a.model_copy(update={"tools": [renames.get(t, t) for t in a.tools]}) for a in out.agents]
    notes = [f"`{old}` is already a tool here, from somewhere else, so this build makes its own as `{new}` and leaves "
             "that one as it is." for old, new in renames.items()]
    return out, {new: old for old, new in renames.items()}, notes


#: A model's own work, written as a tool name (F1043 b): what an agent or an llm step does with words.
_MODEL_WORK = frozenset({
    "summarise", "summarize", "summary", "summaries", "summarising", "summarizing", "summarisation", "summarization",
    "analyse", "analyze", "analysis", "analysing", "analyzing", "classify", "classification", "categorise",
    "categorize", "categorisation", "categorization", "sentiment", "generate", "generation", "write", "draft",
    "compose", "rewrite", "translate", "translation", "reason", "reasoning", "decide", "decision", "judge", "evaluate",
    "evaluation", "interpret", "understand", "compare", "comparison", "nlp", "natural", "language", "processing", "llm",
    "think"})
#: Keeping a step's result, written as a tool name: a step's output is already kept in the run's state.
_KEEP = frozenset({"store", "save", "keep", "remember", "persist", "record"})
#: Words that say nothing of where: a name made only of these and the two sets above names no service.
_FILLER = frozenset({"text", "data", "result", "results", "output", "outputs", "content", "changes", "change", "diff",
                     "info", "information", "report", "the", "a", "an", "of", "to", "and", "for", "with", "from", "it",
                     "this", "that", "new", "model", "step", "what", "changed"})
#: A scraping job's own words (F950), and the built-in scraper's tools that do it.
_SCRAPE_JOB = frozenset({"scrape", "scraper", "scraping", "crawl", "crawler", "crawling", "webpage", "website",
                         "html", "browse", "browser"})
_SCRAPE_WORDS = _SCRAPE_JOB | {"fetch", "web", "page", "pages", "site", "url", "read", "extract"}
_BUILT_IN_SCRAPE = ("scrape_url", "scrape_structured", "crawl_multiple", "search_page", "extract_links")
#: What a request may need beyond a built-in scraper (SAI2's change 3: a code fact, never a model's judgement): each
#: word, when the request says it and no built-in's own description does, lets another service be looked up.
SCRAPE_BEYOND = {"proxy": ("proxy", "proxies"), "javascript": ("javascript", "js"), "rendering": ("rendering",),
                 "thousands": ("thousands", "000")}


#: The person's own setup, done once, written as a step (HOT2's read of the Weekly Twitter Post plan): never a step of
#: each run. Matched on a step's name and what it does; tight, so an act of each run ("create a customer account in
#: Stripe", "connect to the database") is never one.
_SETUP = tuple(re.compile(p, re.I) for p in (
    r"\bsign\s*-?\s*up\b",
    r"\b(?:create|register|open|set\s*up)\b[^.]{0,40}\bdeveloper\s+(?:account|app|portal|access)\b",
    r"\b(?:create|register|open|set\s*up)\s+(?:your|my|our)\b[^.]{0,30}\baccount\b",
    r"\b(?:get|obtain|generate|request|create|copy|fetch)\b[^.]{0,30}\b(?:api\s+key|access\s+token|api\s+token|"
    r"bearer\s+token|credentials?|client\s+secret|secret\s+key)\b",
    r"\b(?:integrate|install|add|plug)\b[^.]{0,30}\b(?:tool|integration|plugin|app|connector)\b[^.]{0,20}"
    r"\b(?:into|to|in)\b[^.]{0,20}\b(?:orchestration|workflow|workspace|synapse)\b",
    r"\binstall\s+(?:the\s+)?\w+\s+(?:app|plugin|integration|connector)\b",
    r"\b(?:connect|link|authori[sz]e|authenticate)\s+(?:your|my|our)\b[^.]{0,30}\b(?:account|app|workspace)\b",
    r"\benable\s+(?:the\s+)?\w+(?:\s+\w+)?\s+(?:api|setting|permission|integration|access)\b",
))


def setup_step(text: str) -> bool:
    """Whether a step's name and what it does say the person's own setup, done once: a developer account, a key or
    a token, installing or integrating a tool, connecting an account, enabling a setting."""
    return any(p.search(text or "") for p in _SETUP)


def model_work(name: str) -> bool:
    """Whether a tool name says only a model's own work, or keeping a result (F1043 b): `store_result`,
    `natural_language_processing`, `summarize_text`; never a name that says where (`save_to_google_sheet`)."""
    words = set(re.findall(r"[a-z]+", name.lower()))
    return bool(words) and words <= (_MODEL_WORK | _KEEP | _FILLER) and bool(words & (_MODEL_WORK | _KEEP))


def imitates_eval(plan: O.Plan, ws: Workspace) -> str | None:
    """Why a plan is Evals made by hand, or None (F1255): the imitation checker's Evals row (F1257 step 3)."""
    return next((f["say"] for f in imitation.findings(plan, ws) if f["screen"] == "evals"), None)


#: The tools a build's eval is saved through (`build_save._eval_calls`): without them here, no eval is offered.
EVAL_TOOLS = ("save_rubric", "attach_rubric")
#: What the card says when this host offers no Evals tools, as the feature census says a feature it cannot reach.
EVALS_ELSEWHERE = ("Its eval is left out: setting a rubric and test cases is not something I can do here yet. Open "
                   "Evals (/evals) to score this workflow's runs.")


def evals_reachable() -> bool:
    """Whether this host offers the tools a build's eval is saved through: a structural check on the registry, never
    words (a host withholds an area it has not wired; cloud's evals until its Evals host)."""
    from core.product_tools import areas, registry

    areas.ensure_loaded()
    return all(registry.get(name) is not None for name in EVAL_TOOLS)


def _without_unreachable_eval(plan: O.Plan) -> list[str]:
    """A plan's eval taken out where this host cannot save it, with the census's words for the card."""
    if plan.eval is None or evals_reachable():
        return []
    plan.eval = None
    return [EVALS_ELSEWHERE]


async def _eval_part(plan: O.Plan, base: O.Plan | None, state: dict) -> list[str]:
    """A plan's eval held to the Evals screen's own rules (`core.evals.service`) and to TRI1's shape (D340 F): a rubric
    with at least one criterion; 3 to 10 cases when the workflow takes an input (every one is on the card), none when
    it takes none (its scores then come from its real runs). An update keeps the rubric its workflow is scored by,
    unless the ask is about how it is judged (`replace_rubric`: its score trend then starts again)."""
    part = plan.eval
    if part is None:
        return []
    from core.evals import service
    from core.native_builder.models_menu import workspace_model

    part.keeps = part.replaces = ""
    existing = (_obj(state.get(EXISTING_KEY)) or {}) if plan.kind == "update" and base is not None else {}
    if existing.get("rubric_id"):
        rubric = await service.evals_store.get_rubric(existing["rubric_id"])
        named = str((rubric or {}).get("name") or existing["rubric_id"])
        if part.replace_rubric:
            part.replaces = named
        else:
            part.keeps = named
    errors = []
    if not part.keeps:
        if not part.criteria:
            errors.append("eval: a rubric needs at least one criterion: what a good result is, from what the workflow "
                          "is for")
        else:
            try:
                service.rubric_body(rubric_of(part))
            except service.EvalsRefused as exc:
                errors.append(f"eval: {exc.detail}")
    if _takes_input(plan):
        if not 3 <= len(part.cases) <= 10:
            errors.append("eval.cases: give 3 to 10 cases (a typical one, an edge case, a hard one); more are added "
                          "later on Evals")
    elif part.cases:
        errors.append("eval.cases: this workflow takes no input, so a case has nothing to start a run with: leave "
                      "cases out; its scores come from its real runs")
    if part.cases and not errors:
        try:
            service.suite_body({"name": "golden set", "orchestration_id": "orch_check",
                                "cases": [c.model_dump() for c in part.cases]}, whole=True)
        except service.EvalsRefused as exc:
            errors.append(f"eval.cases: {exc.detail}")
    if isinstance(part.judge_every, bool) or not 1 <= part.judge_every <= service.MAX_JUDGE_EVERY:
        errors.append(f"eval.judge_every: a whole number from 1 (every run) to {service.MAX_JUDGE_EVERY}")
    try:
        from core.config import load_settings

        part.judge = str(load_settings().get("judge_model") or "").strip() or workspace_model()
    except Exception:  # noqa: BLE001 — no settings read: the card names none
        part.judge = ""
    part.judge_cost = await judge_cost_words(part.judge)
    return errors


#: A judge call's size, roughly (`judge.build_prompt`: the rubric, the run's output, its steps and state, capped;
#: a short JSON verdict back): what one judged run costs is priced from these.
JUDGE_TOKENS_IN, JUDGE_TOKENS_OUT = 4_000, 400


async def judge_cost_words(model: str) -> str:
    """About what one judged run costs on `model`, from the rate card the model menu reads (D340 F); "" unknown."""
    if not model:
        return ""
    from core.native_builder import models_menu as MM

    entry = next((e for e in await MM.menu() if e.id == model), None)
    if entry is None or entry.price_in is None or entry.price_out is None:
        return ""
    dollars = (entry.price_in * JUDGE_TOKENS_IN + entry.price_out * JUDGE_TOKENS_OUT) / 1_000_000
    return f"about ${dollars:.4f}" if dollars < 0.01 else f"about ${dollars:.2f}"


#: How a run's own input is read (F1232: what the person gives when it starts, or its schedule's message).
_RUN_INPUT = re.compile(r"state\.(?:user_input|user_query|input)\b")


def _takes_input(plan: O.Plan) -> bool:
    """Whether the workflow reads what each run starts with: a golden set's case is that."""
    return bool(_RUN_INPUT.search(json.dumps([s.model_dump() for s in [*plan.steps,
                                                                        *(x for w in plan.inner_workflows
                                                                          for x in w.steps)]], default=str)))


def rubric_of(part: O.EvalPart) -> dict:
    """A plan's eval as the rubric the Evals screen saves (`RubricIn`'s fields)."""
    return {"name": part.name, "criteria": [c.model_dump() for c in part.criteria],
            "scale": {"min": 0.0, "max": part.scale_max}, **({"floor": part.floor} if part.floor is not None else {})}


def _servers(server_module: Any) -> dict[str, list[str]]:
    """Each tool server's name and its tools, from the router's `server__tool` keys."""
    router = getattr(server_module, "tool_router", None) or {}
    out: dict[str, list[str]] = {}
    for key in list(dict.keys(router)) if isinstance(router, dict) else []:
        server, sep, tool = str(key).partition("__")
        if sep and tool:
            out.setdefault(server.lower(), []).append(tool)
    return out


def _misnamed(plan: O.Plan, server_module: Any, ws: Workspace, state: dict) -> dict[str, str]:
    """Each name nothing provides that code can say what it is instead, and what to write (F950, F1043): a tool
    server's name, a model's own work, or a job the built-in scraper does under a service the person never named.
    Research runs only for what is left: a named service, or a real gap."""
    servers = _servers(server_module)
    here = {t["name"] for t in ws.tools}
    described = " ".join(t.get("does") or "" for t in ws.tools if t["name"] in _BUILT_IN_SCRAPE).lower()
    said = set(re.findall(r"[a-z0-9]+", " ".join(str(state.get(k) or "") for k in ("user_message", "chat_history"))
                          .lower()))
    out: dict[str, str] = {}
    for t in plan.tools:
        if t.status != "missing":
            continue
        name = t.name
        words = set(re.findall(r"[a-z0-9]+", name.lower()))
        if name.lower() in servers:
            tools = sorted(servers[name.lower()])
            out[name] = (f"`{name}` is a tool server, not a tool; its tools are "
                         + ", ".join(f"`{x}`" for x in tools[:12]) + ": name the one this step uses")
        elif model_work(name):
            out[name] = (f"`{name}` is a model's own work, not a tool: write it as an `agent` or `llm` step; a step's "
                         "output is kept in the run's state, so nothing stores it")
        elif words & _SCRAPE_JOB and (built := [b for b in _BUILT_IN_SCRAPE if b in here]):
            others = words - _SCRAPE_WORDS - _FILLER - _MODEL_WORK - _KEEP
            beyond = [need for need, says in SCRAPE_BEYOND.items()
                      if set(says) & said and not any(w in described for w in says)]
            if not (others & said) and not beyond:
                # Built-in always, unless named (Naveen, 10-24): another service only when the person named it.
                out[name] = (f"`{name}`: this workspace's own `{built[0]}` does that, built in (also "
                             + ", ".join(f"`{b}`" for b in built[1:]) + "); use it. Another service only when the "
                             "person names it") if len(built) > 1 else (
                    f"`{name}`: this workspace's own `{built[0]}` does that, built in; use it. Another service only "
                    "when the person names it")
    return out


#: An API whose only way in is a person's OAuth sign-in (Gmail, Google Calendar): a token pasted on a card expires
#: within the hour, so no tool is made from its spec, however well it reads (F1121). A key it also takes is a way in.
_OAUTH = re.compile(r"\boauth\b|\bconsent screen\b", re.IGNORECASE)
_A_KEY = re.compile(r"\b(?:api[ -]?(?:key|token)s?|personal access tokens?|secret keys?|private app (?:token|key)s?)\b",
                    re.IGNORECASE)


def _signs_in_only(option: dict) -> bool:
    """Whether an option's own words say its API takes an OAuth sign-in and no key (F1121)."""
    said = f"{option.get('needs') or ''}\n{option.get('detail') or ''}"
    return bool(_OAUTH.search(said)) and not _A_KEY.search(said)


async def _apps_first(found: dict[str, O.ToolStatus]) -> dict[str, O.ToolStatus]:
    """Apps first (F1486; Naveen 11-09: "priority is apps.. first we check whether we can just connect the app with the
    cards then only we check for api spec"). A tool the research put on a provider the Apps catalogue holds by its
    whole name (`catalog_entry`: "Google" is never Google Calendar) is that app's, connected on its card after the yes
    as any app is (F949), whatever the research made of the provider's API: a spec, a lead it could make no tool from
    (TRI2's GitHub, its endpoint carrying `?state=open`), or no way in. An MCP server's verdict or an app's stays.
    Self-hosted has no Apps catalogue: nothing changes there."""
    if not any(s.provider and s.via in ("http_tool", "none") for s in found.values()):
        return found
    from core.builder_connect import _read_options
    from core.builder_research import catalog_entry

    catalog = (await _read_options()).get("catalog") or []
    if not catalog:
        return found
    out: dict[str, O.ToolStatus] = {}
    for name, status in found.items():
        app = catalog_entry(status.provider or "", catalog) if status.via in ("http_tool", "none") else None
        out[name] = status if app is None else status.model_copy(update={
            "status": "found", "via": "catalog_app", "provider": str(app.get("name") or status.provider),
            "detail": f"{app.get('name')}, in the Apps catalog", "api": None, "signs_in": False})
    return out


def _found(plan: O.Plan, state: dict, renamed: dict[str, str] | None = None) -> dict[str, O.ToolStatus]:
    """What the lookup found for each tool the Plan names, by the provider's name in the tool's own name or in the
    words of the steps and agents that use it (F763's match, on the Plan's own fields)."""
    from core.builder_research import _words

    findings = _obj(state.get(FINDINGS_KEY))
    options = (findings or {}).get("options") if isinstance(findings, dict) else None
    if not options:
        return {}
    found: dict[str, O.ToolStatus] = {}
    for name in O.tool_names(plan):
        said = " ".join([name, *(f"{s.name} {s.does}" for s in plan.steps if s.tool == name),
                         *(f"{a.name} {a.purpose}" for a in plan.agents if name in a.tools)])
        words = set(_words(said.replace("_", " ")))
        for option in options:
            provider, how = str(option.get("provider") or ""), option.get("how")
            spec = option.get("api") if isinstance(option.get("api"), dict) else None
            signs_in = spec is not None and how == "api" and _signs_in_only(option)
            if signs_in:
                spec = None  # F1121: no tool from a spec whose key is a sign-in; the card says so plainly (F1427)
            # A7: a read API's call is named exactly, by its endpoint's tool; the status carries that one endpoint.
            endpoint = next((e for e in (spec or {}).get("endpoints") or []
                             if e.get("tool") == (renamed or {}).get(name, name)), None)
            if endpoint is None and (not provider or not set(_words(provider)) <= words):
                continue
            # The hand-off's table (P3B-HANDOFF.md, A6): a way in is found; a verdict of none is missing, with why.
            status, via = {"mcp": ("found", "mcp_server"), "catalog_app": ("found", "catalog_app"),
                           "api": ("found", "http_tool" if endpoint else "none")}.get(how, ("missing", "none"))
            api = ({**{k: v for k, v in spec.items() if k != "endpoints"}, "endpoint": endpoint}
                   if spec and endpoint else None)
            detail = str(option.get("detail") or "") or None
            if how == "partner":
                # F1094: the research's own words say only approved partners get in; its line on what the API does
                # would read as a way in, so the card says the gate instead.
                words = ", ".join(str(w) for w in option.get("partner_words") or [] if str(w).strip())
                detail = f"{provider}'s API is for approved partners only" + (f" ({words})" if words else "")
            found[name] = O.ToolStatus(name=name, status=status, provider=provider, via=via, detail=detail, api=api,
                                       signs_in=signs_in)
            break
    return found


async def dry_issues(plan: O.Plan, server_module: Any, ws: Workspace, state: dict) -> list[str]:
    """Every issue a save door would find, before anything is saved: the compiler's own, the workspace's
    (`compile.validate`: F489, E1's arguments, BWA1's decision 4), the engine's save rule (F850/F853), F691's
    cross-workflow loops, knowledge bases by id, the transform gate, and a Browser step's recording, inputs, sends
    and sessions as every builder door checks them (F1189, F1193)."""
    from core.builder_tools import (_knowledge_step_issues, _refuse_browser_steps, _refuse_ungated_transform,
                                    _workflows_called)
    from core.store.resources import get_orchestration
    from core.native_builder.compile import compile_plan, validate
    from core.orchestration import save_rules

    existing = {i: a for i, a in ws.agents.items()}
    compiled = compile_plan(plan, existing_agents=existing, mint=placeholder_mint(), orch_id=_orch_id(plan, state))
    await validate(compiled, plan, server_module, existing, own_steps=_changed_steps(plan, state, compiled))
    issues = compiled.all_issues() + inner_order(compiled)[1]
    agents = existing | {a["id"]: a for a in compiled.agents}
    from core.native_builder.agent_census import editor_problem

    for a in compiled.agents:
        # Each new agent as the agent editor's own model takes it (F1259): what a person couldn't save, a plan can't.
        if (said := editor_problem(a)) is not None:
            issues.append(f"agent {a.get('name')}: {said}")
    for doc in [compiled.orchestration, *(i.orchestration for i in compiled.inner)]:
        if (refused := _refuse_ungated_transform(doc["steps"])) is not None:
            issues.append(refused["error"])
        # Its references are the compiler's validator's to say (`compile._validated`), already in `issues` (F1459).
        if (said := save_rules.refusal(doc, agents, references=False)) is not None:
            issues.append(said)
        if not save_rules.browser_step_problems(doc, agents):  # its own sentences are the save rule's, said above
            before = ((await get_orchestration(doc["id"])) or {}).get("steps") if doc.get("id") else None
            if (refused := await _refuse_browser_steps(doc["steps"], before, wired=True, schema=doc.get("state_schema"),
                                                       agents=agents)) is not None:
                issues.append(refused["error"])
        if ws.kbs is not None:
            # A base this build makes is there by the time its steps are saved (F1224): made first, active.
            from types import SimpleNamespace

            kbs = {**ws.kbs, **{k["id"]: SimpleNamespace(name=k["name"], status="active")
                                for k in compiled.knowledge if not k["existing"]}}
            for s in doc["steps"]:
                if s.get("type") in ("retrieve", "ingest"):
                    issues += _knowledge_step_issues(s, kbs, False)
        reachable = {**doc, "steps": [s for s in doc["steps"] if not str(s.get("workflow_id") or "").startswith(MADE)]}
        issues += (await _workflows_called(reachable, agents))[1]
    return list(dict.fromkeys(issues))


#: What a changed step's line names, by the Plan field that changed.
#: (Keyword arguments, not a literal: `"type": "…"` in code reads as an event type to F854's event census.)
_FIELD_WORDS = dict(type="its type", name="its name", does="what it does", agent="its agent", tool="its tool",
                    prompt="its prompt", next="what follows it", branches="its branches", condition="its condition",
                    loop_over="what it loops over", body="its body", workflow="the workflow it runs",
                    config="its settings")


def changes_of(plan: O.Plan, state: dict) -> list[str]:
    """An update's changes against the workflow as it is, in code's words: what the person approves, step by step
    (SAI2's review, 13). Empty on a create."""
    base = _base(state) if plan.kind == "update" else None
    if base is None:
        return []
    before = {s.id: s for s in O.settled(base.steps)}
    after = {s.id: s for s in O.settled(plan.steps)}
    lines = []
    for sid, s in after.items():
        if sid not in before:
            lines.append(f'Add the step "{s.name}" ({s.type})' + (f": {s.does.strip()}" if s.does.strip() else ""))
            continue
        old = before[sid].model_dump()
        moved = [w for f, w in _FIELD_WORDS.items() if f != "does" and old.get(f) != s.model_dump().get(f)]
        if moved:
            lines.append(f'Change the step "{before[sid].name}": ' + ", ".join(moved))
    lines += [f'Remove the step "{s.name}"' for sid, s in before.items() if sid not in after and s.type != "end"]
    if plan.title != base.title:
        lines.append(f'Rename the workflow "{plan.title}"')
    if (plan.settings or {}) != (base.settings or {}):
        lines.append("Change the workflow's settings: " + ", ".join(sorted(set(plan.settings or {}) ^ set(
            base.settings or {}) | {k for k in (plan.settings or {}) if (plan.settings or {}).get(k) != (
                base.settings or {}).get(k)})))
    return lines


def plan_before_of(state: dict, prior: dict) -> dict | None:
    """The plan the person last saw, which a re-plan is held against (F1245): this run's last card, the newest they
    saw; else the one a revision was asked of (`plan_before`: the card on "Change something", or the parked plan
    CAP3's F1241 carries into the next turn). None when there is none: a first plan, or a question in between."""
    if prior.get("outcome") in ("review", "same") and isinstance(prior.get("plan"), dict):
        return prior["plan"]
    before = _obj(state.get(PLAN_BEFORE_KEY))
    if isinstance(before, dict) and isinstance(before.get("plan"), dict):
        return before["plan"]
    return None


def _revising(state: dict) -> dict:
    """Back to the planner with the card it revises kept as `plan_before` (F1245), its draft's digest and its run:
    what the next plan changed from it is said on the next card."""
    checked = checked_in(state)
    if isinstance(checked.get("plan"), dict):
        run_id, _ = _run()
        state[PLAN_BEFORE_KEY] = {"plan": checked["plan"], "draft": checked.get("draft"), "run_id": run_id}
    return {"outcome": "revise"}


def since_last(plan: O.Plan, before: dict | None) -> list[str]:
    """What a re-plan changed from the plan the person last saw, in code's words (F1245: turn 6's re-plan swapped the
    site it scrapes, unseen): a step added or removed, the tool a step calls, an input the step shows
    (`parts_words.shown_inputs`). A step is matched by its id, else by its name. Empty with no plan before."""
    from core.native_builder.parts_words import shown_inputs

    if not isinstance(before, dict) or not before.get("steps"):
        return []
    old = [s for s in before.get("steps") or [] if isinstance(s, dict) and s.get("type") != "end"]
    by_id = {s.get("id"): s for s in old}
    by_name = {str(s.get("name") or "").casefold(): s for s in old}
    lines, matched = [], set()
    for s in (x for x in plan.steps if x.type != "end"):
        was = by_id.get(s.id) or by_name.get(s.name.casefold())
        if was is None:
            lines.append(f'Added the step "{s.name}"')
            continue
        matched.add(id(was))
        if s.type == "tool" and was.get("tool") != s.tool:
            lines.append(f'"{s.name}" now uses `{s.tool}`, not `{was.get("tool")}`')
        then = shown_inputs((was.get("config") or {}).get("tool_arguments"))
        now = shown_inputs((s.config or {}).get("tool_arguments"))
        # Each value as code: a plan card never makes an outside address clickable (8a, 10-30), here the wrong site.
        def code(value: str) -> str:
            return f"`{value.replace('`', '')}`"
        for key in [*then, *(k for k in now if k not in then)]:
            if then.get(key) == now.get(key):
                continue
            moved = (f"{code(then[key])} → {code(now[key])}" if key in then and key in now
                     else f"now {code(now[key])}" if key in now else f"{code(then[key])} is gone")
            lines.append(f'"{s.name}": {key} {moved}')
    lines += [f'Removed the step "{s.get("name")}"' for s in old if id(s) not in matched]
    return lines


def _unasked(doc: dict) -> set[str]:
    """The steps a run of `doc` reaches without passing a Human step (`builder_guard.unapproved`'s reading)."""
    from core.builder_tools import step_successors

    by_id = {s.get("id"): s for s in doc.get("steps") or []}
    seen: set[str] = set()
    todo = [doc.get("entry_step_id")]
    while todo:
        cur = todo.pop()
        if cur in seen or cur not in by_id:
            continue
        seen.add(cur)
        if by_id[cur].get("type") != "human":
            todo += step_successors(by_id[cur], by_id)
    return seen


_ACTION = ("type", "forced_tool", "tool_arguments", "agent_id", "prompt_template")


def _changed_steps(plan: O.Plan, state: dict, compiled: Any) -> set[str] | None:
    """On an update, the steps that are the build's own for BWA1's decision 4: new ones, ones whose action changed,
    and ones the edits left with no person before them where there was one. What runs today as it did is warned
    of, never refused (SAI2's review, 1). None on a create: every step is its own."""
    from core.native_builder.compile import compile_plan

    base = _base(state) if plan.kind == "update" else None
    if base is None:
        return None
    before_doc = compile_plan(base, mint=placeholder_mint(), orch_id=_orch_id(plan, state)).orchestration
    after_doc = compiled.orchestration
    before = {s["id"]: {k: s.get(k) for k in _ACTION} for s in before_doc["steps"]}
    own = {s["id"] for s in after_doc["steps"] if before.get(s["id"]) != {k: s.get(k) for k in _ACTION}}
    return own | (_unasked(after_doc) - _unasked(before_doc))


def inner_order(compiled: Any) -> tuple[list[Any], list[str]]:
    """A build's inner workflows in the order they can be saved — each before any workflow of the build that runs it
    — and an issue for each loop among them (F691's class, for workflows that do not exist yet: SAI2's review, 2)."""
    docs = {c.orchestration["id"]: c for c in compiled.inner}
    calls = {i: {s.get("workflow_id") for s in c.orchestration["steps"] if s.get("workflow_id") in docs}
             for i, c in docs.items()}
    ordered: list[Any] = []
    issues: list[str] = []
    state: dict[str, str] = {}

    def visit(i: str, chain: list[str]) -> None:
        if state.get(i) == "done":
            return
        if state.get(i) == "on":
            names = [docs[x].orchestration["name"] for x in chain[chain.index(i):]] + [docs[i].orchestration["name"]]
            issues.append("These inner workflows run each other in a loop, so every run would call itself again "
                          "without end: " + " → ".join(f"'{n}'" for n in names) + ". Break the loop.")
            return
        state[i] = "on"
        for j in sorted(calls[i]):
            visit(j, [*chain, i])
        state[i] = "done"
        ordered.append(docs[i])

    for i in docs:
        visit(i, [])
    return ordered, list(dict.fromkeys(issues))


def _orch_id(plan: O.Plan, state: dict) -> str | None:
    """An update saves over its workflow's own id; a new workflow gets a placeholder."""
    if plan.kind != "update":
        return None
    existing = _obj(state.get(EXISTING_KEY)) or {}
    return existing.get("id") or state.get("current_orchestration_id") or None


# ── the planner's finish ──────────────────────────────────────────────────────────────────────────────────────────

SUBMIT = {"type": "function", "function": {
    "name": "submit_plan",
    "description": ("Finish with the plan: the workflow to build (kind create) or the changes to the open one (kind "
                    "update, as `edits` by its step ids). Anything to fix comes back to you."),
    "parameters": O.plan_schema(),
}}


#: The structure findings already sent back to the planner in this build (D340 D3): each once per plan, never again
#: after a question round's re-plan (TRI1); after that only the card says it.
_STRUCTURE_SAID_KEY = "_plan_structure_said"
#: The planner's last plan as it went to the check (F1431), engine-private: a change while that plan is checked and
#: not yet shown sends it to its check again (`change_tools._plan_unshown`), never a part of it built alone.
SUBMITTED_KEY = "_plan_submitted"


async def submit_plan(args: dict, server_module: Any, events: list[dict]) -> dict:
    # A plan sent inside one key, as `check_draft` takes it, is the plan (F1441: Haiku sent `{"draft": {...}}`).
    args = O.plan_args(args)
    found = await examine(args, server_module)
    _, here = _run()
    said = list(here.shared_state.get(_STRUCTURE_SAID_KEY) or []) if here is not None else []
    new = [f for f in found.structure if f not in said]
    if not found.errors and new and here is not None:
        here.shared_state[_STRUCTURE_SAID_KEY] = [*said, *new]
        return {"error": "Before this goes to the person, a better shape (said once; send it again as it is to keep "
                         "yours):\n" + "\n".join(f"- {e}" for e in new)}
    if found.errors:
        _, run = _run()
        sent = int((run.shared_state.get(_SENDBACK_KEY) or 0) if run is not None else 0)
        if found.plan is None or sent < SENDBACKS:
            if run is not None:
                run.shared_state[_SENDBACK_KEY] = sent + 1
            # Its fields split between the top and a wrapper are not guessed at: said where they go, first (F1441).
            where = ([f"The plan's fields go at the top level of submit_plan's arguments, not inside `{key}`: send "
                      f"kind, title, summary and steps as its own arguments"]
                     if (key := O.wrapped_in(args)) is not None else [])
            return {"error": "Fix these, then submit the plan again:\n" + "\n".join(f"- {e}" for e in
                                                                                   [*where, *found.errors])}
    # What the practice run found (F1619): sent back up to SENDBACKS times, then the plan goes on and its card says
    # each one. Never a block: a practice on made-up answers can be wrong where the real one is right.
    if found.practice:
        practised = int((here.shared_state.get(PRACTICE_SENT_BACK) or 0) if here is not None else 0)
        if practised < SENDBACKS:
            if here is not None:
                here.shared_state[PRACTICE_SENT_BACK] = practised + 1
            return {"error": "Fix these, then submit the plan again:\n" + "\n".join(f"- {e}" for e in found.practice)}
    _, run = _run()
    if run is not None:
        run.shared_state.pop(_SENDBACK_KEY, None)
    draft = O.PlanDraft.model_validate(_obj(args) or {})
    # A plan carries no question (F1253): one written anyway goes on to the check, which asks it before any plan.
    questions = [q.strip() for q in (_obj(args) or {}).get("questions") or [] if isinstance(q, str) and q.strip()]
    out = {"finish": "submit_plan", **draft.model_dump(exclude_none=True), **({"questions": questions}
                                                                              if questions else {})}
    if run is not None:
        run.shared_state[SUBMITTED_KEY] = out
    return out


register_builder_tool(SUBMIT, submit_plan)


# ── the planner's own check of a draft ────────────────────────────────────────────────────────────────────────────

CHECK_DRAFT = {"type": "function", "function": {
    "name": "check_draft",
    "description": ("Check a draft plan before you submit it: what would come back (errors, names nothing here has, "
                    "what a policy blocks), a better structure where code can tell, a screen the plan rebuilds by "
                    "hand, and what a run would cost. Nothing is saved, asked or shown to the person."),
    "parameters": {"type": "object", "properties": {"draft": O.plan_schema()}, "required": ["draft"]},
}}


async def check_draft(args: dict, server_module: Any, events: list[dict]) -> dict:
    """examine's pure rules on a draft, with the census's imitation findings (GUIDE1's `imitation.findings`) and the
    structure rules (D340 D3): what `submit_plan` and `check_build` would say, in the planner's own turn. It writes
    nothing to the run (no sendback, no checked plan), shows no card, asks nothing and looks nothing up."""
    from core.native_builder import imitation

    args = _obj(args) if isinstance(_obj(args), dict) else {}
    draft = _obj(args.get("draft"))
    if not isinstance(draft, dict) and set(args) & set(O.PlanDraft.model_fields):
        draft = args  # a plan sent where its draft goes, as `submit_plan` takes it (F1441)
    # And a draft wrapped once more, read as `submit_plan` reads one.
    draft = O.plan_args(draft)
    ws = await workspace(server_module)
    found = await examine(draft if isinstance(draft, dict) else {}, server_module, ws=ws)
    if found.plan is None:
        return {"ok": False, "errors": found.errors}
    copied = imitation.findings(found.plan, ws) if found.plan.kind == "create" else []
    return {"ok": not (found.errors or found.blocks or copied or found.practice), "errors": found.errors,
            "missing": found.missing, "misnamed": found.misnamed, "blocks": found.blocks,
            "features_off": found.features, "structure": found.structure,
            **({"practice": found.practice} if found.practice else {}),
            "imitations": [f["say"] for f in copied], "estimate": found.plan.run_cost}


register_builder_tool(CHECK_DRAFT, check_draft)
register_builder_tool({"type": "function", "function": {
    "name": "read_plan_context",
    "description": "Synapse AI's build pack (code): what this workspace has, by id, for the planner.",
    "parameters": {"type": "object", "properties": {}},
}}, read_plan_context)


# ── the check the route switches on ───────────────────────────────────────────────────────────────────────────────

#: The review's lead-in (`step_human_review`), F754's words when the plan can be built; the panel knows a plan by its
#: first words, "Here is the proposed plan" (`plan.ts`'s BUILD_LEAD).
LEAD_BUILD = ("Here is the proposed plan. Reply **approve** (or 'ok' / 'looks good' / 'yes') to build it as-is, or "
              "describe the changes you want and it will be redrafted.")
LEAD_NOT_YET = ("Here is the proposed plan. It can't be built as it is yet: what it needs is below. Tell me what to "
                "change, or build it without what is missing.")


def reviewed_of(checked: dict) -> dict:
    """What a person approves of a build: the Plan as the card showed it, and the new agents' instructions it showed
    with it (what F778's digest covers; Naveen 10-23, Q2 as revised: the yes covers exactly what is saved)."""
    return {"plan": checked.get("plan"), "prompts": checked.get("prompts") or {}}


def agent_fingerprint(agent: dict) -> str:
    """What a new agent's instructions were written for: its name, kind, purpose, tools and members. A plan revised
    so that one of these changes gets the agent's instructions written again."""
    from core.product_tools.approved import digest

    return digest({k: agent.get(k) for k in ("name", "type", "purpose", "tools", "members")})


def prompts_for(plan: O.Plan, state: dict) -> dict[str, str] | None:
    """The prompt writer's instructions for each of `plan`'s new agents, when it wrote them for these very agents;
    None when any is missing or was written for an agent the plan has since changed."""
    raw = _obj(state.get(PROMPTS_KEY))
    if not isinstance(raw, dict):
        return None
    prompts, written_for = raw.get("prompts") or {}, raw.get("for") or {}
    out = {}
    for agent in plan.agents:
        text = prompts.get(agent.name)
        if not text or written_for.get(agent.name) != agent_fingerprint(agent.model_dump()):
            return None
        out[agent.name] = text
    return out


def _app_for(provider: str, catalog: list[dict]) -> dict | None:
    from core.builder_research import _words

    words = set(_words(provider))
    return next((e for e in catalog if words and words <= set(_words(f"{e.get('name')} {e.get('slug')}"))), None)


#: The lead-in when a reply leaves the plan as the card above shows it (F1121).
SAME = "The plan above is the same."


def no_tool_line(provider: str, names: list[str], *, signs_in: bool = False, browser: bool = False) -> str:
    """The one plain line for an API the build can't make a tool for here yet (F1121, SAI2's words). One that needs
    the person's own sign-in says so, and, where there are browser agents, that one can use their signed-in session
    (F1427)."""
    tools = " and ".join(f"`{n}`" for n in names)
    if not signs_in:
        return (f"I can't build {tools} here yet: {provider} has an API, but I can't make a tool for it yet. Add an "
                "MCP server for it on the MCP servers screen and ask again, or say \"build without it\".")
    # An MCP server first: it is the way that works (REACH1, 11-06: x.com answers 403 to any automated browser, and the
    # browser never hides that it is one), so the browser is offered only as what may work.
    return (f"I can't build {tools} here yet: {provider} has an API, but it needs you signed in to your own account, "
            "which a tool can't hold. Add an MCP server for it on the MCP servers screen and ask again, or say \"build "
            "without it\"."
            + (f" If {provider} allows automated browsers, a browser agent can do it with your signed-in session "
               "instead (sign in under Agents › Browser › Sessions); some sites turn automated browsers away."
               if browser else ""))


def browser_agents_on() -> bool:
    """Whether this workspace has browser agents: the switch the server registers the browser on (server.py)."""
    from core.config import load_settings

    return bool(load_settings().get("browser_automation_enabled", True))


#: What a person is told to do about a plan a check fails (F1426).
AGAIN = "Tell me what to change, or ask me to plan it again."
_STEP_NAMED = re.compile(r"\bstep '?([A-Za-z0-9_\-]+)'?", re.IGNORECASE)


_FIELD_PATH = re.compile(r"^\w+(?:\.\w+)+:")


def as_said(errors: list[str], plan: O.Plan | None) -> list[str]:
    """What a check's errors tell the person (F1426), one line each. Told apart by the message, not by which check
    wrote it: one that names a step by its id (`step post_loop: …`) or a field by its path (`steps.0.type: …`) is the
    check's own wording, said as the steps it is about, by their names, with what to do; its raw text stays in the
    result's `issues` for the planner. Any other is already in the person's words (a save rule's "Step 'Send it'
    runs …. Put a Human step before it") and is said as it is. By the ids, not a marker: the checks are written in
    many modules, and an id is what a person can't read."""
    names = {s.id: s.name for s in [*(plan.steps if plan else []),
                                    *(x for w in (plan.inner_workflows if plan else []) for x in w.steps)]}
    named, internal, plain = [], False, []
    for e in errors:
        ids = [i for i in _STEP_NAMED.findall(e) if i in names]
        if ids:
            named += [names[i] for i in ids]
        elif _FIELD_PATH.match(e):
            internal = True
        else:
            plain.append(e)
    named = list(dict.fromkeys(named))
    if len(named) == 1:
        lead = [f"{_quoted(named)} doesn't fit together as it is. {AGAIN}"]
    elif named:
        lead = [f"{_quoted(named)} don't fit together as they are. {AGAIN}"]
    else:
        lead = [f"Part of this plan doesn't fit together as it is. {AGAIN}"] if internal else []
    return lead + plain


def unanswered_line(provider: str, names: list[str], where: str) -> str:
    """The line for an API the research found that did not answer where it said (F1423): its address is asked."""
    tools = " and ".join(f"`{n}`" for n in names)
    return (f"I can't build {tools} yet: {provider}'s API didn't answer at {where}. Give me its address or its "
            "OpenAPI spec's address, or say \"build without it\".")


def not_fixed_line() -> str:
    """What a step's change leaves as it is (F1310): the tool the step calls, and where it is changed."""
    from core import feature_census

    tools = next((s for s in feature_census.current() if s.id == "custom_tools"), None)
    where = feature_census.link(tools) if tools else "the Tools screen"
    return (f"This changes the steps only. It does not fix the tool they call: a tool's address and settings are "
            f"changed on {where}.")


async def check_build(args: dict, server_module: Any, events: list[dict]) -> dict:
    """See the module's docstring. `draft` is the planner's finish (E2's object); everything else is the run's."""
    from core.builder_connect import _read_options, prepare_connection
    from core.native_builder.render import gate_words as render_gate, render
    from core.product_tools.approved import digest

    state = _state()
    state.pop(_SENDBACK_KEY, None)  # each pass of the planner gets its own sendbacks (SAI2's review, nit)
    prior = checked_in(state)
    draft = _obj(args.get("draft"))
    draft = draft if isinstance(draft, dict) else {}
    finish = draft.get("finish")
    # What earlier passes found is carried through a question round, so the lookup and the Connect cards are not
    # repeated, and every question with its answer reaches the planner, not only the last (SAI2's review, 22).
    asked = list(prior.get("asked") or [])
    reply = _obj(state.get("human_response")) or {}
    reply = reply if isinstance(reply, dict) else {}
    filled = reply.get("form") if isinstance(reply.get("form"), dict) else {}
    if prior.get("outcome") == "ask" and prior.get("form") and filled:
        # A form's answers, each with its own question (F1253): what the planner reads, and what is never asked again.
        from core.native_builder.change_tools import form_answer

        asked += [{"question": f.get("label") or "", "answer": form_answer(filled.get(f.get("name")))}
                  for f in prior["form"] if isinstance(f, dict)]
    elif prior.get("outcome") == "ask" and (answered := reply.get("answer")):
        entry = {"question": prior.get("question") or "", "answer": str(answered)}
        if prior.get("asking_periods"):
            # Code's own question (F1210): the answer is a rule each run works out from its own date. It lives in
            # `asked` alone, so whatever carries the questions asked carries it, and it is never asked again.
            entry["means"] = periods.meanings(prior["asking_periods"], str(answered), state.get("person_timezone"))
        asked.append(entry)
    periods_said = [rule for a in asked if isinstance(a, dict) for rule in a.get("means") or []]
    base: dict[str, Any] = {"object": "plan", "plan": None, "review": "", "offers": [], "question": "", "say": "",
                            "issues": [], "checks": int(prior.get("checks") or 0) + 1, "asked": asked,
                            "research": prior.get("research") or [], "offered": prior.get("offered") or [],
                            "periods": periods_said}
    from core.native_builder.change_tools import QUESTIONS, questions_asked

    _, asking_run = _run()
    # Past the request's cap (F1600: two rounds) nothing more is asked, whoever would ask it: what would have been
    # asked is the plan's pick, said under What I assumed.
    at_cap = questions_asked(state, asking_run) >= QUESTIONS
    cap_assumed: list[str] = []
    # Built new beside an open workflow past the cap, without asking (F1605): said as the guess it is.
    from core.native_builder.classify import NEW_BESIDE_KEY, built_new_said

    if NEW_BESIDE_KEY in state:
        cap_assumed.append(built_new_said(str(state.get(NEW_BESIDE_KEY) or "")))
    if finish in ("submit_plan", "ask_person") and not periods_said and not prior.get("asking_periods") and (
            q := periods.question(f"{_persons_words(state)} {go_ahead_request(state) or ''}",
                                  state.get("person_timezone"))):
        # A period the person did not pin down is asked once, before any plan is shown, with its dates on their
        # clock (F1210): a planner picked one of two weeks without saying so.
        if not at_cap:
            return {**base, "outcome": "ask", "question": q.text, "asking_periods": q.dump()}
        cap_assumed += [f'When you said "{p.said}", the plan takes the days as its steps work them out: say which '
                        f'days you mean if it matters.' for p in q.periods]
    if finish == "ask_person" and isinstance(draft.get("form"), list) and draft["form"]:
        from core.native_builder.change_tools import FORM_LEAD, form_text

        return {**base, "outcome": "ask", "question": form_text(draft.get("question") or FORM_LEAD, draft["form"]),
                "form": draft["form"]}
    if finish == "ask_person":
        from core.native_builder.change_tools import asked_text

        return {**base, "outcome": "ask", "question": asked_text(draft.get("question") or "",
                                                                 list(draft.get("options") or []))}
    if finish == "cannot" and draft.get("fallback"):
        # The planner ended in words, not a finish (F958's fallback): the answer step explains what can be built here
        # and offers choices, in its own checked words; never "." (F1600 hardening). No question round is counted.
        return {**base, "outcome": "explain"}
    if finish == "cannot":
        return {**base, "outcome": "said", "say": f"{str(draft.get('why', '')).rstrip('.')}. "
                                                  f"{draft.get('nearest', '')}".strip()}
    if finish != "submit_plan":
        return {**base, "outcome": "said", "say": "I could not work out what to build. Say it again in other words."}
    ws = await workspace(server_module)
    # A name already here is the person's question, before any plan; their answer is carried out here (F1395).
    asking, draft, names_said = _ask_names(base, draft, ws, state)
    if asking is not None:
        return asking
    if draft.get("kind") == "create" and (waits := change_it_waits(state)) is not None:
        # "Change it": read as the workflow to change, as if it were open, then planned as its update (`refetch`).
        state["current_orchestration_id"], state["intent"] = waits["id"], "update"
        return {**base, "outcome": "refetch"}
    if state.get("intent") == "update" and _base(state) is None:
        return {**base, "outcome": "said", "say": "I could not read the workflow to change, so I changed nothing. "
                                                  "Open it and ask again."}

    answer = _obj(state.get(ANSWER_KEY)) or {}
    # "Build without X" is an answer to the plan the card showed: it holds while that draft does, and a new draft
    # from the planner starts with none (SAI2's review, 6: a re-plan after "Connected" dropped X again).
    from core.product_tools.approved import digest

    drafted = digest({k: v for k, v in draft.items() if k != "finish"})
    same = prior.get("draft") == drafted
    without = list(dict.fromkeys([*((prior.get("without") or []) if same else []),
                                  *((answer.get("without") or []) if same and answer.get("outcome") == "without"
                                    else [])]))
    base["draft"] = drafted
    # The person's own "let X act without asking": kept while that tool is in the plan, whatever the planner redraws.
    alone = list(dict.fromkeys([*(prior.get("alone") or []),
                                *((answer.get("alone") or []) if answer.get("outcome") == "alone" else [])]))
    base["alone"] = alone
    # The person's own "use a stronger model for X" (F966): kept while that agent is in the plan.
    stronger = list(dict.fromkeys([*(prior.get("stronger") or []),
                                   *((answer.get("stronger") or []) if answer.get("outcome") == "stronger" else [])]))
    base["stronger"] = stronger
    # The person's pick for a new base that started empty (F1742): held in code, whatever the planner wrote again.
    draft = knowledge_picked(draft, asked, ws)
    # The person's base for a source they named that the plan gave none (F1763): held in code, as F1742's pick is.
    draft = source_picked(draft, asked, ws)
    found = await examine(draft, server_module, ws=ws, state=state, without=without, alone=alone)
    plan = found.plan
    if plan is None:
        # The check's own words stay in `issues`, for the planner; the person is told what to do (F1426).
        return {**base, "outcome": "said", "say": f"I could not make a plan that holds together. {AGAIN}",
                "issues": found.errors}
    base["without"] = without
    if plan.kind == "create" and (copied := imitation.findings(plan, ws)):
        # A screen rebuilt by hand, said from its census row (F1257 step 3): first, Evals (F1255).
        return {**base, "outcome": "said", "say": copied[0]["say"]}
    if not [s for s in plan.steps if s.type != "end"]:
        left = ", ".join(f"`{t}`" for t in without)
        return {**base, "outcome": "said", "say": f"Without {left} there is nothing left to build." if without
                else "That plan has no steps to build."}
    if plan.room:
        return {**base, "outcome": "said", "say": plan.room}
    asking, unsaid_said = await _asked_first(base, draft, plan.questions, ws, state)
    if asking is not None:
        return asking
    plan.questions = []  # each was asked, or answered before: a plan's card carries no open question (F1253)
    if waiting := [m for m in plan.mcp_servers if not m.connected]:
        # The person's own MCP server, by its URL (F1225): its tools are known only once it is connected, so its card
        # comes before any plan, and its "Connected …" plans again on them (Naveen, 10-29; the exception to F949).
        return await _connect_first(base, plan, waiting, events)
    if plan.kind == "update" and (held := one_writer.asked(await one_writer.holds_now(), _orch_id(plan, state) or "",
                                                           events)):
        return {**base, "outcome": "said", "say": held}  # one chat writes a workflow at a time (TABS2, F1063)
    # The board the person asked for is a shared board this workflow is given to work (F1214): the one the plan names,
    # or the one already here its steps name. One already here is not made again; its new agents post there. Of
    # several boards named, the ones already here are the person's to give, and the card says where (F1736).
    boards_rule.settle(plan, ws.shared_boards)
    shared = {b.lower(): b for b in ws.shared_boards}
    text = " ".join([plan.title, plan.summary, *(f"{s.name} {s.does} {s.prompt or ''}" for s in plan.steps)]).lower()
    mentioned = [name for low, name in shared.items() if low in text]
    if not plan.boards and len(mentioned) == 1:
        plan.boards = [O.BoardPart(name=mentioned[0])]
        boards_rule.settle(plan, ws.shared_boards)
    if boards_rule.with_tools(plan, ws.boards_on):
        # A board found only here gives its agents their board tools now: the card's words are said again from them.
        from core.native_builder import parts_words

        try:
            plan.step_words, plan.part_words, plan.off = parts_words.describe(
                plan, titles=await parts_words.tool_titles(server_module), agents=ws.agents,
                kb_names=await parts_words.kb_names())
        except Exception as exc:  # noqa: BLE001 — words it cannot read leave the card as it was (as `O.fill` does)
            _log.warning("the plan's parts were not said again: %s", exc)
    board_notes = [f'Its cards go on the shared board "{b.name}" (on the Boards screen)'
                   + (", which this workflow is given to work" if b.existing else ", made with it, for it to work")
                   + ". Its new agents post there; an agent already here posts there when its instructions name it."
                   for b in plan.boards if not b.yours] + boards_rule.give_line(plan)
    # A new base that still starts empty (F1742: kept, or past the questions' cap) is said, with where to fill it.
    board_notes += [empty_said(n) for n in empty_new_knowledge({
        **plan.model_dump(), "knowledge": [{**k.model_dump(), "files": [f for f in k.files if f not in k.files_missing]}
                                           for k in plan.knowledge if not k.existing]}, ws)]
    findings = _obj(state.get(FINDINGS_KEY))
    looked = isinstance(findings, dict) and bool(findings.get("options"))
    # What code could name instead is the planner's, never research's (F950, F1043).
    to_research = [t for t in plan.missing if t not in found.misnamed]
    if to_research and not looked and not prior.get("research"):
        return {**base, "outcome": "research", "research": to_research, "needs": _needs(plan, to_research, state),
                "plan": plan.model_dump()}

    plan.models, model_issues, model_question = await pick_models(plan, stronger)
    if model_question and not at_cap:
        # A wish that could mean more than one model is asked, with the menu's names; never guessed (F966).
        return {**base, "outcome": "ask", "question": model_question}
    if model_question:
        cap_assumed.append("You named a model that could be more than one: the plan uses the one it names on its "
                           "steps; change it if you meant another.")
    # The check's errors are its own words, said to the person through `as_said`; a model's are the person's already.
    checks = list(found.errors)
    found.errors += model_issues

    catalog = (await _read_options()).get("catalog") or []
    offered = list(prior.get("offered") or [])
    no_way, connect, said, makes, later, after_yes = [], [], [], [], [], []
    from core.builder_research import UNANSWERED

    no_tool: dict[str, list[str]] = {}
    unanswered: dict[str, str] = {}
    signs_in: set[str] = set()
    for t in plan.tools:
        if t.status == "missing" and t.provider:
            # The research's verdict, with why (A6): no way in that it could find.
            no_way.append(t.name)
            said.append(f"`{t.name}`: {t.provider}: {(t.detail or 'no public way in that I could find').rstrip('.')}. "
                        "Connect an app or service that provides it, or build without it.")
        elif t.status == "missing":
            no_way.append(t.name)
            said.append(f"`{t.name}`: nothing in this workspace provides it" + (
                ", and the lookup found nobody who does" if looked else "")
                + ". Connect an app or service that provides it, or build without it.")
        elif t.status == "found" and t.via == "none":
            # An API the research read and could make no tool from: no spec it could use, an OAuth sign-in, a token
            # in the URL's path (F1121, Gmail, Calendar, Telegram's Bot API). Said once, by provider, below.
            no_way.append(t.name)
            no_tool.setdefault(t.provider or t.name, []).append(t.name)
            if (t.detail or "").startswith(UNANSWERED):  # it did not answer where it said (F1423)
                unanswered[t.provider or t.name] = t.detail[len(UNANSWERED):].split(". ", 1)[0]
            if t.signs_in:
                signs_in.add(t.provider or t.name)
        elif t.status == "found" and t.via == "http_tool" and not MAKES_HTTP_TOOLS:
            no_way.append(t.name)
            said.append(f"`{t.name}`: {t.provider} has a public API, but I can't make a tool for it here yet: build "
                        "without it, or connect a server that provides it.")
        elif t.status == "found" and t.via == "http_tool":
            # The build makes it after the yes, on the provider's own host, and asks for its key then (F944).
            makes.append(t)
        elif t.status == "found":
            # Plan first, connect after the yes (F949, Naveen 10-24): the review shows the plan alone, and its Connect
            # card comes after the yes, one per provider, before the save.
            later.append(t.name)
            app = _app_for(t.provider or "", catalog)
            if app is not None:
                t.via = "catalog_app"
                after_yes.append(f"`{t.name}`: after your yes, I'll ask you to connect {app.get('name')} "
                                 "(in the Apps catalog).")
            else:
                after_yes.append(f"`{t.name}`: after your yes, I'll ask you to connect {t.provider}'s own MCP "
                                 "server, under Apps and MCP servers.")
    browser = bool(signs_in) and browser_agents_on()
    # An API that did not answer (F1423) never also signs in: an unanswered option keeps no spec (builder_research),
    # and `signs_in` is set only where there is one (`_found`).
    said += [unanswered_line(provider, names, unanswered[provider]) if provider in unanswered
             else no_tool_line(provider, names, signs_in=provider in signs_in, browser=browser)
             for provider, names in no_tool.items()]
    if checks:
        said.append("It can't be saved as it is: " + " ".join(as_said(checks, plan)[:3]))
    if model_issues:
        said.append("It can't be saved as it is: " + " ".join(model_issues[:3]))
    said += [f"{why}." for why in found.blocks.values()]
    said += found.notes
    said += names_said
    cap_assumed += unsaid_said
    # Every part of the ask (F1515, eb's QA B13): what this plan does not do is said with why, never dropped; one they
    # asked to run once after it is built is a Run card after the save, pressed by them, since a run spends credits.
    widget_said(plan, state)
    # Each reason without its own closing stop, so no line ends ".." (F1903, as the change card's F1670).
    not_done = [f"{' '.join(a.part.split())}: {' '.join((a.why_not or '').split()).rstrip(' .;')}" for a in plan.asked
                if a.how == "not_done" and (a.why_not or "").strip()]
    said += [f"Not in this plan: {n}." for n in not_done]
    if any(a.how == "run_once" for a in plan.asked):
        after_yes.append("Run it once: as soon as it is built, a card to run it comes up. A run uses credits, so it "
                         "runs when you press Run it.")
    # A reused agent's blocked tools, said too (SAI2's nit on point 1): on the card under "Blocked here", and here.
    said += [f"{render_gate(g)}." for g in plan.gates if g.decision == "deny" and g.tool not in found.blocks]
    buildable = not (no_way or connect or found.errors or found.blocks)
    prompts = prompts_for(plan, state) if plan.agents else {}
    if prompts:
        # What code kept whole of an imported Agent's instructions, over what the prompt writer wrote (F1615).
        raw_prompts = _obj(state.get(PROMPTS_KEY))
        said += [n for n in (raw_prompts.get("notes") or []) if isinstance(n, str)] if isinstance(
            raw_prompts, dict) else []
    if prompts:
        # Each board agent is told how to work its board, in code's words the card shows (F1254).
        prompts = boards_rule.with_board_lines(plan, prompts)
    if buildable and prompts is None:
        # The new agents' instructions are written before the review, so the person reads them and the yes covers
        # them (Naveen, 10-23, Q2 as revised). Not for a plan that cannot be built yet: no call is spent on it.
        return {**base, "outcome": "prompts", "plan": plan.model_dump(), "without": without, "offered": offered,
                "research": prior.get("research") or [],
                "for": {a.name: agent_fingerprint(a.model_dump()) for a in plan.agents}}
    offers = ["build"] if buildable else []
    offers += [f"without:{n}" for n in dict.fromkeys([*no_way, *connect, *later, *found.blocks])]
    # Only where a press changes what the run asks (F964, 2): it lifts this build's own confirm, or the Human step a
    # Tool step needs; where only an agent's or the workspace's policy asks, it would change nothing.
    gated = {g.tool for g in plan.gates if g.decision == "confirm"}
    lifts = {g.tool for g in plan.gates if g.decision == "confirm" and g.set_by == "build"}
    offers += [f"alone:{n}" for n in plan.approvals.asks_first if n not in no_way and n not in connect
               and (n in lifts or n not in gated)]
    # A stronger model where the planner said it helps, at its price: the person's choice, never made for them (F966).
    offers += [f"stronger:{n}" for n, p in plan.models.items() if p.stronger]
    # Not for an API the research read and could make no tool from (F1121): another look reads the same pages.
    if no_way and (not looked or any(t.status == "missing" and t.provider for t in plan.tools)):
        offers.append("find")
    # A feature that is off where the plan needs it: its switch, for one who may press it (F1203).
    offers += [f"turn_on:{f}" for f in found.features if _may_turn_on()]
    offers += ["change", "stop"]

    names = {i: a.get("name") or i for i, a in ws.agents.items()}
    # What this plan changed from the one the person last saw (F1245), on the card and the panel alike.
    plan.since_last = since_last(plan, plan_before_of(state, prior))
    # F1600: how a run starts, from the plan; what it assumed, the planner's and code's own; a part done on one arm.
    from core.native_builder.render import start_off, start_words

    plan.starts = start_words(plan)
    # A crawl's cap is code's alone (F1669): an assumption giving another for it says code's.
    plan.assumed = caps_as_code_says(list(dict.fromkeys([
        *plan.assumed, *cap_assumed,
        *(own_terms_assumed(step, thing) for step, thing in own_terms_unsaid(plan))])), plan.knowledge)
    # A line still saying a thing here is missing after it was sent back says what is true instead (F1763).
    plan.assumed = await assumed_as_here(plan, ws)
    plan.off += [off_a_path_words(p, arm) for p, arm in parts_off_a_path(plan)]
    # The start they asked for that it cannot make, said with why (F1645).
    plan.off += [o for o in start_off(plan) if o not in plan.off]
    plan.off += [line for line in persons_rules.card_lines(plan, state) if line not in plan.off]
    review = render(plan, agent_names=names)
    if answer.get("outcome") == "replan" and answer.get("refused"):
        # A save refused after the yes (F1295): why it is asked again, in the save's own words.
        review = (f"Before I saved it, the build needed one change: {answer['refused']}. Here is the plan with it, "
                  "for one more yes.\n\n" + review)
    elif answer.get("outcome") == "replan":
        # The second review after connecting (F949): why it is asked again, before the plan on the real names.
        who = " and ".join(answer.get("connected") or []) or "it"
        review = (f"After connecting {who}, its tools are "
                  + ", ".join(f"`{n}`" for n in (answer.get("tools") or [])[:12])
                  + ": here is the plan on them, for one more yes.\n\n" + review)
    from core.native_builder.change_tools import dont_knows

    if plan.kind == "update" and dont_knows(state):
        # A step's change does not fix the tool it calls (F1310, prod-07): where the person said they don't know,
        # the card says so plainly, with the screen where a tool is changed.
        review += "\n## What this does not fix\n" + not_fixed_line() + "\n"
    changes = changes_of(plan, state)
    if changes:
        review = review.replace("## Steps\n", "## What changes\n" + "\n".join(f"- {c}" for c in changes)
                                + "\n\n## Steps as they will be\n", 1)
    if prompts:
        review += "\n## New agents' instructions\n" + "\n\n".join(
            f"### {name}\n{text.strip()}" for name, text in prompts.items()) + "\n"
    if found.errors:
        review += "\n## Can't be saved yet\n" + "\n".join(
            f"- {e}" for e in [*as_said(checks, plan), *model_issues]) + "\n"
    if board_notes:
        review += "\n## Boards\n" + "\n".join(f"- {n}" for n in board_notes) + "\n"
    if not_done:
        review += "\n## Not in this plan\n" + "\n".join(f"- {n}" for n in not_done) + "\n"
    if periods_said:
        # What each period means, as the person said (F1210): every run works it out from its own date.
        review += "\n## Dates\n" + "\n".join(f"- {p.split('; never write')[0]}." for p in periods_said) + "\n"
    if after_yes:
        # What it asks after the yes, one card per provider (F949): never beside the plan.
        review += "\n## After your yes\n" + "\n".join(f"- {n}" for n in after_yes) + "\n"
    if makes:
        # What the person says yes to: each call, its host and its path, made only from this approved spec (F944).
        review += "\n## The tools it makes\n" + "\n".join(
            f"- `{t.name}`: {t.api['endpoint']['method']} {t.api['endpoint']['path']} on "
            f"{urlsplit(t.api['base_url']).hostname} ({t.provider}). "
            + ("It takes no key." if t.api.get("keyless") else "You give it your key on a card after your yes.")
            + (" It only reads, so it runs without asking you first." if O.only_reads(t) else "")
            for t in makes if t.api) + "\n"
    out = {**base, "outcome": "review", "plan": plan.model_dump(), "prompts": prompts or {}, "review": review,
           "offers": offers, "say": " ".join([*said, *board_notes]), "issues": found.errors, "offered": offered,
           "research": prior.get("research") or [], "changes": changes,
           # Said again after the save (`save_build`): the boards, and what this plan does not do (F1515).
           "notes": [*board_notes, *[f"Not in this plan: {n}." for n in not_done]],
           "after_yes": after_yes,
           # The review's lead-in follows what the card offers: no "approve to build it" where it can't be built.
           "lead": LEAD_BUILD if buildable else LEAD_NOT_YET,
           "no_tool": [n for names in no_tool.values() for n in names],
           "same_say": f"{SAME} {' '.join(said)}".strip()}
    out["digest"] = digest(reviewed_of(out))
    if not buildable and prior.get("outcome") in ("review", "same") and prior.get("digest") == out["digest"]:
        # The same plan as the card above, and still not buildable (F1121): what stands in the way, at its own
        # question, never the plan drawn again (bld-01/02/07 went round until "we went back and forth").
        out["outcome"], out["review"] = "same", out["same_say"]
    await _card(out)
    return out


#: The form's line when code asks about addresses it was not given (F1253).
UNSAID_LEAD = "Before I show you the plan, check what I filled in that you haven't told me:"
#: What the run was given, by state key: the person's words and answers, what is open, the workspace's own profile,
#: what research read, a pasted export and the recordings. Never a model's own reading of the message (`request`,
#: `turn`), and never the plan or its check, which hold the guess itself.
GIVEN_KEYS = ("user_message", "chat_history", "org_profile", "plan_context", "existing_orch", "plan_findings",
              "plan_research", "plan_lookup", "findings", "prior_findings", "export_source", "knowledge_steps",
              "browser_steps", "current_page", "human_response", "review_feedback", "connect_answer", "plan_answer",
              "change_clarify", "change_heard",
              # What the planner's own research found (D340 D2): an address it read there was given, not guessed.
              "plan_answers")


#: A URL in the person's words, up to the first space, quote or bracket.
_URL = re.compile(r"https?://[^\s\"'<>()\[\]{}`]+")


def persons_texts(state: dict) -> list[str]:
    """The person's own words, as they wrote them (F1341): their message, their earlier turns (never the
    assistant's), and their answers and replies, F1290's set."""
    from core.native_builder.change_tools import _TURN, HEARD_KEY, _with_answers

    history = str(state.get("chat_history") or "")
    theirs = [m.group("said") for m in _TURN.finditer(history) if m.group("role") == "user"]
    words = [state.get("user_message"), *theirs, state.get("plan_answers"), *(state.get(HEARD_KEY) or []),
             *(a.get("answer") for a in _with_answers(state)), *turn_texts(state)]
    return [w if isinstance(w, str) else json.dumps(w, default=str, ensure_ascii=False) for w in words if w]


def addresses_as_given(plan: O.Plan, ws: Workspace, state: dict) -> list[str]:
    """The person's addresses as they gave them, in the plan (F1341: cap-01's http://portal.localhost:9411 opened as
    portal.localhost, its kept session's site, on port 80). Every address the plan writes on a host they gave is at
    the scheme and port they gave it; and a step a browser agent runs on such a host says it, in its prompt or its
    new agent's purpose (an existing agent's own instructions count), since its sites and sessions name hosts."""
    from urllib.parse import urlsplit

    from core.native_builder import addresses

    given = addresses.given_urls(persons_texts(state))
    if not given:
        return []
    out: list[str] = []
    for found in addresses.in_plan(plan.model_dump(mode="json", exclude_none=True), every=True):
        if found.kind == "url" and (theirs := addresses.another_origin(found.value, given)):
            out.append(f"{found.where} opens {addresses.as_given(found.value)}, but the person gave {theirs}: write "
                       "it as the person gave it, its scheme and port with it")
    new = {a.name: a for a in plan.agents}
    for s in (*plan.steps, *(x for w in plan.inner_workflows for x in w.steps)):
        if s.type != "agent" or not s.agent:
            continue
        if (agent := new.get(s.agent)) is not None:
            if agent.type != "browser" or agent.browser is None:
                continue
            sites, own = list(agent.browser.sites), agent.purpose or ""
        else:
            here = next((x for i, x in ws.agents.items() if s.agent in (i, x.get("name"))), {})
            if here.get("type") != "browser":
                continue
            sites, own = list((here.get("browser") or {}).get("sites") or []), str(here.get("system_prompt") or "")
        for url in addresses.missing(f"{s.prompt or ''} {own}", sites, given):
            host = (urlsplit(url).hostname or "").lower()
            out.append(f'step {s.id}: its agent "{s.agent}" opens {host}: put {url} in the step\'s prompt, as the '
                       f"person gave it. browser.sites keeps the host and browser.sessions its kept sign-in ({host}), "
                       "and neither is the address to open")
    return list(dict.fromkeys(out))


async def _given_server_left_out(plan: O.Plan, state: dict) -> list[str]:
    """Each MCP server the person gave that the plan left out (F1290): a URL in their own words (the request, the
    conversation, their answers) whose path is an MCP endpoint's (ends `/mcp` or `/sse`; never a query string's or a
    page about MCP), neither one of the plan's `mcp_servers` nor a server saved here. By its shape, never its
    wording."""
    from urllib.parse import urlsplit

    from core.native_builder.change_tools import _with_answers
    from core.native_builder.own_api import _same_url
    from core.store.resources import load_mcp_servers

    words = [state.get("user_message"), state.get("chat_history"), state.get("plan_answers"),
             *(a.get("answer") for a in _with_answers(state))]
    text = " ".join(w if isinstance(w, str) else json.dumps(w, default=str) for w in words if w)
    given = []
    for url in dict.fromkeys(u.rstrip(".,;:!?") for u in _URL.findall(text)):
        path = urlsplit(url).path.rstrip("/")
        if path.endswith(("/mcp", "/sse")):
            given.append(url)
    if not given:
        return []
    try:
        saved = [s.get("url") for s in await load_mcp_servers() if isinstance(s, dict)]
    except Exception as exc:  # noqa: BLE001 — no servers read: none counted as here
        _log.warning("the build's MCP servers were not read: %s", exc)
        saved = []
    return [f"mcp_servers: the person gave their MCP server at {url}: put it in mcp_servers and give it to the agent "
            "that uses it (in its `servers`)"
            for url in given if not any(_same_url(url, u) for u in [*(p.url for p in plan.mcp_servers), *saved])]


async def _given(state: dict, ws: Workspace, asked: list[dict]) -> list[Any]:
    """Everything the run was given that an address may come from (F1253): its state's (`GIVEN_KEYS`), the answers
    to the request's questions (the seam's, and the check's `asked`), and the workspace (its agents, workflows, tools
    and connected servers' URLs)."""
    from core.native_builder.change_tools import _with_answers
    from core.store.resources import load_mcp_servers

    try:
        servers = [s.get("url") for s in await load_mcp_servers() if isinstance(s, dict) and s.get("url")]
    except Exception as exc:  # noqa: BLE001 — no servers read is no server's host given, never a failed build
        _log.warning("the build's MCP servers were not read: %s", exc)
        servers = []
    answers = [a.get("answer") for a in _with_answers(state) if a.get("answer")]
    answers += [a.get("answer") for a in asked if isinstance(a, dict) and a.get("answer")]
    return [*(state.get(k) for k in GIVEN_KEYS), *answers, list(ws.agents.values()), list(ws.workflows.values()),
            ws.tools, servers]


#: What the person said themselves: their words and their answers. Never the pack, which lists every base by name.
PERSON_KEYS = ("user_message", "chat_history", "human_response", "review_feedback", "plan_answer", "change_clarify",
               "change_heard")


def _knowledge_label(name: str) -> str:
    return f'The plan answers from your knowledge base "{name}", which you didn\'t name. Is it the one you mean?'


def unnamed_knowledge(draft: dict, ws: Workspace, said: list[Any]) -> list[str]:
    """Each knowledge base already here that the plan answers from or fills and the person never named (F1302): asked
    "our help docs" questions, a run answered from "Clinic FAQ" and missed the docs the person meant. A base is named
    when its exact name is in their words (case aside); anything else is a guess, kept or changed on the form. No
    reading of what they meant: whether the name was said, and nothing else."""
    if not ws.kbs:
        return []
    by_id = {str(i): str(getattr(kb, "name", "") or "") for i, kb in ws.kbs.items()}
    names = {n for n in by_id.values() if n}
    used: set[str] = set()
    for agent in draft.get("agents") or []:
        if isinstance(agent, dict):
            used |= {str(n) for n in agent.get("knowledge") or []}
    for part in draft.get("knowledge") or []:
        if isinstance(part, dict) and part.get("name"):
            used.add(str(part["name"]))
    for step in draft.get("steps") or []:
        config = step.get("config") if isinstance(step, dict) and isinstance(step.get("config"), dict) else {}
        retrieve = config.get("retrieve") if isinstance(config.get("retrieve"), dict) else {}
        ingest = config.get("ingest") if isinstance(config.get("ingest"), dict) else {}
        used |= {by_id.get(str(r), str(r)) for r in retrieve.get("kb_ids") or []}
        if ingest.get("kb_id"):
            used.add(by_id.get(str(ingest["kb_id"]), str(ingest["kb_id"])))
    words = json.dumps(said, default=str, ensure_ascii=False).lower()
    return sorted(n for n in used & names if n.lower() not in words)


# ── F1742: a new knowledge base that starts empty, and the bases already here ────────────────────────────────────────
#: The planner sees only bases' names, so asked to answer "from our office plans" it made a new, empty "Office plans"
#: base beside the "Help centre" that held them, and each run said it had no details. Code asks, never guesses.
_EMPTY_LABEL = re.compile(r'^The plan makes a new knowledge base "(.+)", which starts empty, so its agents ')


def _empty_label(name: str) -> str:
    return (f'The plan makes a new knowledge base "{name}", which starts empty, so its agents can\'t answer from it '
            "until documents are added. Answer from one you already have instead?")


def _keep_option(name: str) -> str:
    return f'Keep "{name}" new and add documents to it'


def empty_said(name: str) -> str:
    """The card's line for a new base that starts empty, in the Knowledge screen's words (`render.missing_file_line`)."""
    return (f"\u201c{name}\u201d is new and empty: its agents can't answer from it until you add documents to it on the "
            "Knowledge screen.")


def _bases_here(ws: Workspace) -> list[str]:
    """Every active base here by its name, sorted: each is offered, however many (a pick never hides one)."""
    return sorted({str(kb.name) for kb in (ws.kbs or {}).values()
                   if getattr(kb, "name", "") and getattr(kb, "status", "active") == "active"}, key=str.lower)


def _all_steps_of(draft: dict) -> list[dict]:
    steps = [s for s in draft.get("steps") or [] if isinstance(s, dict)]
    for inner in draft.get("inner_workflows") or []:
        if isinstance(inner, dict):
            steps += [s for s in inner.get("steps") or [] if isinstance(s, dict)]
    return steps


def _step_config(step: dict, key: str) -> dict:
    config = step.get("config") if isinstance(step.get("config"), dict) else {}
    return config.get(key) if isinstance(config.get(key), dict) else {}


def empty_new_knowledge(draft: dict, ws: Workspace) -> list[str]:
    """Each knowledge base the plan makes that starts empty while other bases are here (F1742): new (no base here of
    its name), given no files and no pages, and filled by no ingest step of the plan (one a step fills is meant to
    start empty). None while Knowledge is off (F1203) or with no other base here: as before."""
    if not ws.kbs:
        return []
    here = {str(getattr(kb, "name", "") or "").lower() for kb in ws.kbs.values()}
    filled = {str(_step_config(s, "ingest").get("kb_id") or "").strip().lower() for s in _all_steps_of(draft)}
    out = []
    for part in draft.get("knowledge") or []:
        name = " ".join(str(part.get("name") or "").split()) if isinstance(part, dict) else ""
        if (not name or name.lower() in here or part.get("files") or part.get("urls") or name.lower() in filled
                or not [b for b in _bases_here(ws) if b.lower() != name.lower()]):
            continue
        out.append(name)
    return out


def knowledge_picked(draft: dict, asked: list[Any], ws: Workspace) -> dict:
    """The plan with each new, empty base the person swapped for one here (F1742's question) in that base's place: its
    part, its agents' knowledge, and its retrieve and ingest steps, inner workflows' too. The part then names a base
    here, so the build uses it and makes none. Keep, or an answer naming no base here, leaves the plan as it is."""
    here = {b.lower(): b for b in _bases_here(ws)}
    picks: dict[str, str] = {}
    for a in asked:
        found = _EMPTY_LABEL.match(str(a.get("question") or "")) if isinstance(a, dict) else None
        base = here.get(str(a.get("answer") or "").strip().lower()) if found else None
        if base:
            picks[found.group(1).lower()] = base
    if not picks:
        return draft
    out = json.loads(json.dumps(draft, default=str))

    def swap(name: Any) -> Any:
        return picks.get(str(name).strip().lower(), name) if isinstance(name, str) else name

    parts, seen = [], set()
    for part in out.get("knowledge") or []:
        if isinstance(part, dict):
            part["name"] = swap(part.get("name"))
            if str(part["name"]).lower() in seen:
                continue  # the plan already used that base: named once
            seen.add(str(part["name"]).lower())
        parts.append(part)
    out["knowledge"] = parts
    for agent in out.get("agents") or []:
        if isinstance(agent, dict) and agent.get("knowledge"):
            agent["knowledge"] = list(dict.fromkeys(swap(k) for k in agent["knowledge"]))
    for step in _all_steps_of(out):
        retrieve, ingest = _step_config(step, "retrieve"), _step_config(step, "ingest")
        if retrieve.get("kb_ids"):
            retrieve["kb_ids"] = list(dict.fromkeys(swap(k) for k in retrieve["kb_ids"]))
        if ingest.get("kb_id"):
            ingest["kb_id"] = swap(ingest["kb_id"])
    return out


# ── F1763: a source the person named, and no base for the agent that works from it ──────────────────────────────────
#: Asked to draft replies "from our office plans" with a "Help centre" base here that held them, the planner, which sees
#: only bases' names, gave its agent no base at all, wrote that the plans were "not yet in a knowledge base", and every
#: run drafted with no facts. A source of their own the person names, while the plan gives its agents no base at all and
#: bases are here, goes on F1302's form: every base here by its name, or none. Code never picks one.
_OWN_SOURCE = re.compile(r"\b(?:from|using|based on|according to|in line with|drawing on|out of)\s+(?:our|my)\s+"
                         r"(?:own\s+)?((?:[a-z][\w'&-]*)(?:\s+[a-z][\w'&-]*){0,3})", re.I)
#: The words that end a source's name: "from our office plans and closes the card" names "office plans".
_SOURCE_STOP = frozenset("and or to for then when so but in on with at by of if as the a an that which while".split())
#: A verb that writes or answers from what it reads, in the same sentence before the source.
_WRITES = re.compile(r"\b(?:draft|write|repl(?:y|ies)|answer|respond|quote|compose|prepare|explain|summari[sz]e)\w*\b",
                     re.I)
#: What a run is given, or wires another way, a person or a place, a sender's own details, a manner: never a source a
#: base holds ("from our team", "from our Sales board", "using our brand voice", "from our account").
_NOT_A_SOURCE = frozenset((
    "card cards board boards task tasks ticket tickets lead leads enquiry enquiries inquiry inquiries message messages "
    "email emails mail inbox form forms file files upload uploads attachment attachments sheet sheets spreadsheet "
    "spreadsheets database databases db calendar calendars website websites site sites page pages link links url urls "
    "run runs chat chats conversation conversations crm team teams staff people manager managers colleague colleagues "
    "customer customers client clients user users member members agent agents side end behalf account accounts "
    "address addresses domain number phone tone voice style words perspective view").split())


def _source_name(found: re.Match) -> str:
    words = []
    for w in found.group(1).split():
        if w.lower() in _SOURCE_STOP:
            break
        words.append(w)
    return " ".join(words)


def _drafting_agents(draft: dict) -> list[str]:
    """The plan's new agents a step has write or answer, else every new agent a step uses: the ones a base is for."""
    new = {str(a.get("name") or ""): a for a in draft.get("agents") or [] if isinstance(a, dict) and a.get("name")}
    used = [s for s in _all_steps_of(draft) if s.get("type") == "agent" and str(s.get("agent") or "") in new]
    writing = [str(s["agent"]) for s in used if _WRITES.search(f"{s.get('does') or ''} {s.get('prompt') or ''}")]
    return list(dict.fromkeys(writing or [str(s["agent"]) for s in used]))


def _uses_a_base(draft: dict) -> bool:
    if [k for k in draft.get("knowledge") or [] if isinstance(k, dict) and k.get("name")]:
        return True
    if any(isinstance(a, dict) and a.get("knowledge") for a in draft.get("agents") or []):
        return True
    return any(_step_config(s, "retrieve").get("kb_ids") or _step_config(s, "ingest").get("kb_id")
               for s in _all_steps_of(draft))


def unbased_sources(draft: dict, ws: Workspace, said: list[Any]) -> list[tuple[str, list[str]]]:
    """Each source of their own the person named ("from our office plans") that the plan gives no base for, with the
    agents that work from it (F1763): only while bases are here, the plan uses no base at all (one it makes, one here,
    a retrieve or an ingest step), and a new agent of the plan writes or answers. A run's own input ("from the form",
    "from each card"), a person ("from our team"), a board, tool, agent or workflow here by its name, and a manner
    ("using our brand voice") are never one."""
    if not _bases_here(ws) or _uses_a_base(draft):
        return []
    agents = _drafting_agents(draft)
    if not agents:
        return []
    here = {" ".join(str(n).replace("_", " ").lower().split())
            for n in [*ws.shared_boards, *(t.get("name") or "" for t in ws.tools),
                      *(a.get("name") or "" for a in ws.agents.values()),
                      *(w.get("name") or "" for w in ws.workflows.values())] if n}
    out: list[tuple[str, list[str]]] = []
    for text in (str(t) for t in said if isinstance(t, str) and t.strip()):
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            for found in _OWN_SOURCE.finditer(sentence):
                name = _source_name(found)
                if (not name or name.split()[-1].lower() in _NOT_A_SOURCE or name.lower() in here
                        or not _WRITES.search(sentence[:found.start()])):
                    continue
                phrase = f"{found.group(0)[:found.start(1) - found.start(0)]}{name}".strip()
                if phrase.lower() not in {p.lower() for p, _ in out}:
                    out.append((phrase, agents))
    return out


_SOURCE_LABEL = re.compile(r'^You said "(.+)", but the plan gives (.+) no knowledge base to work from\. ')


def _named(agents: list[str]) -> str:
    quoted = [f'"{a}"' for a in agents]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"


def _source_label(phrase: str, agents: list[str]) -> str:
    return (f'You said "{phrase}", but the plan gives {_named(agents)} no knowledge base to work from. Use one you '
            "already have?")


#: The answer that leaves the plan with no base: what its agents then work from.
NO_BASE = "None: it works only from what each run gives it"


def source_unbased_said(phrase: str, agents: list[str]) -> str:
    """The card's line for a named source the plan still gives no base (past the questions' cap, F1763)."""
    return (f'You said "{phrase}", but {_named(agents)} has no knowledge base to work from: give '
            f'{"it" if len(agents) == 1 else "them"} one before a run, or it works only from what each run gives it.')


def source_picked(draft: dict, asked: list[Any], ws: Workspace) -> dict:
    """The plan with the base the person picked for a source they named (F1763's question) on the agents that work
    from it, as a base here the build uses and never makes; and without the planner's line saying that source is in
    no knowledge base. "None", or an answer naming no base here, leaves the plan as it is."""
    here = {b.lower(): b for b in _bases_here(ws)}
    picks: list[tuple[str, str, list[str]]] = []
    for a in asked:
        found = _SOURCE_LABEL.match(str(a.get("question") or "")) if isinstance(a, dict) else None
        base = here.get(str(a.get("answer") or "").strip().lower()) if found else None
        if base:
            picks.append((found.group(1), base, re.findall(r'"([^"]+)"', found.group(2))))
    if not picks:
        return draft
    out = json.loads(json.dumps(draft, default=str))
    names = {str(k.get("name") or "").lower() for k in out.get("knowledge") or [] if isinstance(k, dict)}
    for phrase, base, agents in picks:
        if base.lower() not in names:
            out.setdefault("knowledge", []).append({"name": base})
            names.add(base.lower())
        for agent in out.get("agents") or []:
            if isinstance(agent, dict) and agent.get("name") in agents:
                agent["knowledge"] = list(dict.fromkeys([*(agent.get("knowledge") or []), base]))
        source = _OWN_SOURCE.match(phrase)
        head = (_source_name(source) if source else phrase).lower()
        out["assumed"] = [line for line in out.get("assumed") or []
                          if not (head in str(line).lower() and "knowledge base" in str(line).lower())]
    return out


# ── F1763: "What I assumed" never says a thing is missing that the workspace has ────────────────────────────────────
#: A line saying something is not connected, set up, available or here; "there is no …"; "… doesn't exist yet".
_SAYS_MISSING = re.compile(
    r"\b(?:is|are)(?:\s+not|n't)\s+(?:yet\s+)?(?:connected|set\s+up|available|added|configured|here|in\s+(?:a|any|your)\s+"
    r"knowledge\s+base)\b|\bnot\s+yet\s+(?:connected|set\s+up|available|added)\b|\bthere(?:\s+is|'s)\s+no\b"
    r"|\bdo(?:es)?(?:\s+not|n't)\s+(?:yet\s+)?exist\b", re.I)
#: A plan sent back once for a line of `assumed` saying a thing here is missing (F1763): then code says what is true.
MISSING_SENT_BACK = "_said_missing_sent_back"


async def things_here(plan: O.Plan, ws: Workspace) -> list[tuple[re.Pattern, str]]:
    """What is here by every name a line may give it, each with the words that say it is here, as its screen names
    it: a tool a run can call now (by its id in words, and a custom tool by its own name), a knowledge base, a shared
    board. Never a tool whose app is set up but not connected now, and never one the plan makes."""
    try:
        from core.routes.tools import load_custom_tools

        own = {c["name"]: str(c.get("generalName") or "").strip() for c in await load_custom_tools()
               if isinstance(c, dict) and c.get("name")}
    except Exception as exc:  # noqa: BLE001 — a tool's own name not read: it is found by its id alone
        _log.warning("the custom tools' names were not read: %s", exc)
        own = {}
    away = {t.name for t in plan.tools if t.status != "present" or (t.detail or "").strip()}
    out: list[tuple[re.Pattern, str]] = []
    for t in ws.tools:
        name = str(t.get("name") or "")
        if not name or name in away:
            continue
        shown = own.get(name) or name.replace("_", " ")
        words = {name, name.replace("_", " "), *([own[name]] if own.get(name) else [])}
        out.append((_any_of(words), f"{shown[:1].upper()}{shown[1:]} is a tool here already."))
    for b in _bases_here(ws):
        out.append((_any_of({b}), f"“{b}” is a knowledge base here already."))
    for b in ws.shared_boards:
        out.append((_any_of({b}), f'The board "{b}" is here already.'))
    return out


def _any_of(words: set[str]) -> re.Pattern:
    return re.compile("|".join(rf"(?<![\w]){re.escape(w)}(?![\w])" for w in sorted(words, key=len, reverse=True)), re.I)


def _missing_but_here(lines: list[str], here: list[tuple[re.Pattern, str]]) -> list[tuple[str, str]]:
    """Each line of `assumed` that says a thing is missing which is here, with code's line saying what is true. The
    thing is what the clause says is missing: named before "is not connected" (and its kin), after "there is no";
    "there is no card on the Sales board" says nothing of the board."""
    out = []
    for line in lines:
        text = str(line)
        hit = None
        for clause in re.split(r"[.;:\u2014\u2013]|\s-\s|,\s+(?:so|but|and)\s", text):
            for said in _SAYS_MISSING.finditer(clause):
                after = said.group(0).lower().startswith("there")
                # "there is no Send email tool yet": the thing is the next words, never one further on.
                span = " ".join(clause[said.end():].split()[:3]) if after else clause[:said.start()]
                hit = next((true for named, true in here if named.search(span)), None)
                if hit:
                    break
            if hit:
                break
        if hit:
            out.append((text, hit))
    return out


async def _said_missing(plan: O.Plan, ws: Workspace, state: dict) -> list[str]:
    """A plan whose `assumed` says a thing here is missing, sent back once with what is true (F1763); a second plan
    in the run is built, and code says what is true in that line's place (`assumed_as_here`)."""
    if state.get(MISSING_SENT_BACK):
        return []
    wrong = _missing_but_here(plan.assumed, await things_here(plan, ws))
    if not wrong:
        return []
    state[MISSING_SENT_BACK] = True
    return [f'assumed: "{line}" says something is missing that is here: {true} Say what is true, or use it.'
            for line, true in wrong]


async def assumed_as_here(plan: O.Plan, ws: Workspace) -> list[str]:
    """`plan.assumed` with each line saying a thing here is missing replaced by code's line saying it is here."""
    wrong = dict(_missing_but_here(plan.assumed, await things_here(plan, ws)))
    return list(dict.fromkeys(wrong.get(str(line), line) for line in plan.assumed))


# ── F1600: every part of the ask on every path; their own terms never assumed silently ──────────────────────────────
_END = "\x00end"
#: A check against something of the person's own, by what it is called (F1600: a tester's "our terms").
_OWN_THING = re.compile(r"\b(?:our|my|your|their)\s+(?:own\s+)?(?:[a-z]+\s+)?"
                        r"(terms|polic(?:y|ies)|rules|guidelines|price list|pricing)\b", re.I)
_THING_WORDS = re.compile(r"\b(terms|polic(?:y|ies)|rules|guidelines|price list|pricing)\b", re.I)


def _flow(plan: O.Plan) -> tuple[str | None, dict[str, list[str]], dict[str, str]]:
    """The plan's steps as a graph: its first step, each step's next ones (an if_else or switch has one per arm), and
    the step each loop or parallel body step runs inside."""
    ids = {s.id for s in plan.steps if s.type != "end"}
    inside = {b: s.id for s in plan.steps for b in (s.body or []) if b in ids}
    edges: dict[str, list[str]] = {}
    for st in plan.steps:
        if st.id not in ids:
            continue
        out = [*(st.branches or {}).values(), *([st.next] if st.next else [])]
        edges[st.id] = [t if t in ids else _END for t in out] or [_END]
    first = next((s.id for s in plan.steps if s.id in ids and s.id not in inside), None)
    return first, edges, inside


def _reaches_end(start: str, edges: dict[str, list[str]], avoid: set[str]) -> bool:
    seen, todo = set(), [start]
    while todo:
        at = todo.pop()
        if at == _END:
            return True
        if at in seen or at in avoid:
            continue
        seen.add(at)
        todo += edges.get(at, [_END])
    return False


def parts_off_a_path(plan: O.Plan) -> list[tuple[O.PlanPart, str]]:
    """Each part the plan does, by the steps it names, that a run can finish without (F1600), with the if_else or
    switch whose arm it sits on. A part that says `when`, names no steps (a plan from before), or is run_once or
    not_done is never one."""
    first, edges, inside = _flow(plan)
    if first is None:
        return []
    names = {s.id: s.name for s in plan.steps}
    forks = [s.id for s in plan.steps if s.branches and s.id in edges]
    out = []
    for part in plan.asked:
        if part.how != "plan" or (part.when or "").strip() or not part.steps:
            continue
        doing = {inside.get(i, i) for i in part.steps if i in edges or i in inside}
        if not doing or not _reaches_end(first, edges, doing):
            continue
        arm = _deciding_fork(first, edges, forks, doing)
        if arm is not None:
            out.append((part, names.get(arm, arm)))
    return out


def _reach(start: str, edges: dict[str, list[str]], avoid: set[str] = frozenset()) -> set[str]:
    """The steps a run can reach from `start` (itself included), never through `avoid`."""
    seen, todo = set(), [start]
    while todo:
        at = todo.pop()
        if at == _END or at in seen or at in avoid:
            continue
        seen.add(at)
        todo += edges.get(at, [])
    return seen


def _steps_to(start: str, edges: dict[str, list[str]], doing: set[str]) -> int:
    """How many steps from `start` to the nearest of `doing` (a large number when none is reached)."""
    depth, level, seen = 0, [start], set()
    while level:
        if any(at in doing for at in level):
            return depth
        seen |= set(level)
        level = [n for at in level for n in edges.get(at, []) if n != _END and n not in seen]
        depth += 1
    return 10 ** 6


def _deciding_fork(first: str, edges: dict[str, list[str]], forks: list[str], doing: set[str]) -> str | None:
    """The if_else or switch that decides whether a run does `doing`: one of its arms never reaches it
    while another does. Of several, the one nearest it on the path; never simply the plan's first fork. Failing that,
    a fork with an arm that finishes avoiding it and an arm that reaches it, again the nearest."""
    on_path = _reach(first, edges, doing)

    def reaches(arm: str) -> bool:
        return arm != _END and bool(_reach(arm, edges) & doing)

    def arms(f: str) -> list[str]:
        return edges.get(f, [])

    deciding = [f for f in forks if f in on_path and f not in doing
                and any(reaches(a) for a in arms(f)) and any(not reaches(a) for a in arms(f))]
    deciding = deciding or [f for f in forks if f in on_path and f not in doing
                            and any(reaches(a) for a in arms(f))
                            and any(a == _END or _reaches_end(a, edges, doing) for a in arms(f))]
    return min(deciding, key=lambda f: _steps_to(f, edges, doing)) if deciding else None


def off_a_path_finding(part: O.PlanPart, arm: str) -> str:
    return (f'The part "{" ".join(part.part.split())}" is done only on one arm of **{arm}** (its steps: '
            f'{", ".join(part.steps)}): a run that takes the other arm skips it. Put its step where every run passes, '
            f"or say in the part's `when` when it applies.")


def off_a_path_words(part: O.PlanPart, arm: str) -> str:
    return (f'"{" ".join(part.part.split())}" is done only on one arm of "{arm}": a run that takes the other arm '
            f"skips it")


#: An agent's way to ask for fields inside a chat (`tools/collect_data.py`), never a workflow's Tool step (F1616).
FORM_TOOL = "collect_data"
FORM_TOOL_SAID = (f"`{FORM_TOOL}` is an agent's way to ask for fields in a chat, never a Tool step: a run's Tool step "
                  "gets the form it would show, never the answers. A form a person fills in is a `human` step with "
                  "`human_fields` for what it asks, first in the workflow; the card then says the workflow starts when "
                  "someone fills it in")
#: A request for a form: "on a form", "fills in a form", "a form where…" — never "in the form of".
_FORM_ASKED = re.compile(r"\bforms?\b(?!\s+of\b)", re.I)
#: A form that lives somewhere else, by the words around it (F1737): told to start from a form there, a planner that
#: complies puts a person's form in front of a workflow items arrive at, and every run waits for someone to fill it
#: in. Right before the word, with nothing between, where it is: a contact, website or Google form, "the website's
#: form", "our X form", "their form", tax or PDF forms. Only adjacent: "give our new hires a form" still asks for one.
_FORM_ELSEWHERE_BEFORE = re.compile(
    r"(?:\b(?:contact|website|web|site|google|microsoft|ms|their|tax|pdf)(?:['\u2019]s)?|\bour\s+\w+)[\s-]+$", re.I)
#: After it, what arrives from it (enquiries, submissions, responses, entries, data), the form as the one that acts
#: ("the form sends…"), a document someone gives ("forms I upload"), and a form letter.
_FORM_ELSEWHERE_AFTER = re.compile(
    r"^(?:[\s-]+(?:enquir(?:y|ies)|inquir(?:y|ies)|submissions?|responses?|entries|data|letters?)\b"
    r"|\s+(?:sends?|posts?|emails?)\b|\s+(?:that\s+)?(?:i|we)\s+(?:upload|attach|send)\b)", re.I)


def form_asked(words: str) -> bool:
    """Whether the request asks for a form this workflow shows: the word, as F1616 reads it, at least once where the
    words around it don't say the form is somewhere else (F1737). A missed nudge costs little; a wrong one can put a
    person's form in front of a workflow that never needed one."""
    return any(not (_FORM_ELSEWHERE_BEFORE.search(words[:m.start()])
                    or _FORM_ELSEWHERE_AFTER.match(words[m.end():]))
               for m in _FORM_ASKED.finditer(words))


def form_not_first(plan: O.Plan, state: dict) -> O.Step | None:
    """The step a new workflow starts with when the person asked for a form and that step is no form (F1616): a
    `human` step first is the form the card says it starts from (`render.start_words`). None otherwise, and none
    where the plan has said it cannot start the way they asked, and why (F1645): its card says that instead."""
    if plan.kind != "create" or plan.schedule is not None or not form_asked(_request_words(state)):
        return None
    started = getattr(plan, "asked_start", None)
    if started is not None and started.made == "cannot" and (started.why_not or "").strip():
        return None
    first = next((s for s in plan.steps if s.type != "end"), None)
    return first if first is not None and first.type != "human" else None


def form_unstarted_finding(first: O.Step) -> str:
    return (f"They asked for a form, but the workflow starts with **{first.name}**, which is no form: make its first "
            "step a `human` step with `human_fields` for what the form asks, so a run starts when someone fills it "
            "in, and the card says so.")


def own_terms_unsaid(plan: O.Plan) -> list[tuple[O.Step, str]]:
    """Each step that checks against the person's own terms, policy or rules while nothing in the plan gives them
    (F1600): no knowledge base, no form step asking for them, no line of `assumed` about them."""
    if plan.knowledge:
        return []
    given = " ".join([*(s.prompt or "" for s in plan.steps if s.type == "human"), *plan.assumed])
    out = []
    for st in plan.steps:
        if st.type not in ("agent", "llm"):
            continue
        m = _OWN_THING.search(f"{st.does} {st.prompt or ''}")
        if m and not re.search(rf"\b{re.escape(m.group(1)[:5])}", given, re.I):
            out.append((st, m.group(1).lower()))
    return out


def own_terms_finding(step: O.Step, thing: str) -> str:
    return (f"**{step.name}** checks against their own {thing}, but nothing in the plan gives them: ask for the "
            f"document in a form step, use a knowledge base of it, or write in `assumed` that it uses general {thing}.")


#: A page count in words: "50 pages", "up to 1,000 pages" (F1669).
_PAGE_COUNT = re.compile(r"\b(\d[\d,]*)(\s+pages?)\b", re.I)


def caps_as_code_says(assumed: list[str], bases: list[O.KnowledgePart]) -> list[str]:
    """What the plan assumed, with any page count it gives for a base's crawl saying the cap that crawl is held to
    (F1669): the step's line says code's figure (`pages_cap`, Knowledge's crawl limit), and a card gives one. A line
    names the base by its name or its start address; a base of given pages has no cap, and any other line is kept."""
    capped = [b for b in bases if b.pages_cap and b.urls and b.kind != "page"]
    out: list[str] = []
    for line in assumed:
        low = line.lower()
        base = next((b for b in capped if b.name.lower() in low or b.urls[0].lower().rstrip("/") in low), None)
        if base is not None:
            cap = base.pages_cap
            line = _PAGE_COUNT.sub(lambda m: m.group(0) if int(m.group(1).replace(",", "")) == cap
                                   else f"{cap:,}{m.group(2)}", line)
        out.append(line)
    return out


def own_terms_assumed(step: O.Step, thing: str) -> str:
    return (f'"{step.name}" checks against general {thing}, not yours: nothing gives it yours. Add your document '
            f"as a knowledge base, or ask for it in the form.")


async def _asked_first(base: dict, draft: dict, carried: list[str], ws: Workspace,
                        state: dict) -> tuple[dict | None, list[str]]:
    """What only the person can say, asked before any plan, research or Connect card (F1253), in one form, one round
    of the request's seam (F1226): each address the plan uses that the run was never given, the planner's value
    filled in, and a question the plan carries anyway (`carried`, as `examine` kept it). Returns the ask, or None and, once the request has asked
    enough, the review's words for each address it goes on with."""
    from core.native_builder import addresses
    from core.native_builder.change_tools import (_ASKS_WAY_IN, FORM_LEAD, FORM_MAX, QUESTIONS, asked_before,
                                                  form_text, note_question, questions_asked)

    _, run = _run()
    unsaid = [a for a in addresses.unsaid(draft, await _given(state, ws, base.get("asked") or []))
              if asked_before(state, "what", a.subject, a.label()) is None]
    # The plan's own questions as `examine` kept them: one that asked for a key was cut there (F1093).
    # How a service is reached is looked up, never asked, as `ask_person` refuses it.
    questions = [q for q in carried if isinstance(q, str) and q.strip() and not _ASKS_WAY_IN.search(q)
                 and asked_before(state, "what", "", q) is None]
    # An existing knowledge base the person never named (F1302): the planner's pick, kept or changed on the same form.
    said = [state.get(k) for k in PERSON_KEYS] + [a.get("answer") for a in base.get("asked") or []
                                                  if isinstance(a, dict)]
    kbs = [n for n in unnamed_knowledge(draft, ws, said)
           if asked_before(state, "which", f"knowledge base {n}", _knowledge_label(n)) is None]
    # A new base that starts empty while others are here (F1742): every base here, or keep it, on the same form.
    empties = [n for n in empty_new_knowledge(draft, ws)
               if asked_before(state, "which", f"empty knowledge base {n}", _empty_label(n)) is None]
    # A source of their own they named that the plan gives no base (F1763): every base here, or none.
    sources = [(p, a) for p, a in unbased_sources(draft, ws, said)
               if asked_before(state, "which", f"source {p.lower()}", _source_label(p, a)) is None]
    if not (unsaid or questions or kbs or empties or sources):
        return None, []
    if questions_asked(state, run) >= QUESTIONS:
        return None, [a.said() for a in unsaid] + [
            f'The plan answers from "{n}", which you didn\'t name: check it before you build.' for n in kbs] + [
            source_unbased_said(p, a) for p, a in sources]
    form = []
    for a in unsaid[:FORM_MAX]:
        form.append({"name": f"q{len(form) + 1}", "type": addresses.FIELD_TYPE[a.kind], "label": a.label(),
                     "value": a.value})
        note_question(state, "what", a.subject, a.label(), field=form[-1]["name"])
    for n in kbs[:max(0, FORM_MAX - len(form))]:
        form.append({"name": f"q{len(form) + 1}", "type": "string", "label": _knowledge_label(n), "value": n})
        note_question(state, "which", f"knowledge base {n}", _knowledge_label(n), field=form[-1]["name"])
    for n in empties[:max(0, FORM_MAX - len(form))]:
        options = [*(b for b in _bases_here(ws) if b.lower() != n.lower()), _keep_option(n)]
        form.append({"name": f"q{len(form) + 1}", "type": "choice", "label": _empty_label(n), "options": options})
        note_question(state, "which", f"empty knowledge base {n}", _empty_label(n), field=form[-1]["name"])
    for p, a in sources[:max(0, FORM_MAX - len(form))]:
        form.append({"name": f"q{len(form) + 1}", "type": "choice", "label": _source_label(p, a),
                     "options": [*_bases_here(ws), NO_BASE]})
        note_question(state, "which", f"source {p.lower()}", _source_label(p, a), field=form[-1]["name"])
    for q in questions[:max(0, FORM_MAX - len(form))]:
        form.append({"name": f"q{len(form) + 1}", "type": "string", "label": q.strip()})
        note_question(state, "what", "", q.strip(), field=form[-1]["name"])
    lead = UNSAID_LEAD if unsaid or kbs or empties or sources else FORM_LEAD
    return {**base, "outcome": "ask", "question": form_text(lead, form), "form": form}, []


async def _connect_first(base: dict, plan: O.Plan, waiting: list[O.McpServerPart], events: list[dict]) -> dict:
    """Each of the person's own MCP servers not connected yet, on its Connect card, and no plan beside it: what a
    plan does with its tools is drawn once they are known (F1225). Nothing is offered to build."""
    from core.builder_connect import prepare_connection
    from core.native_builder.render import connect_first_lead, connect_first_text
    from core.product_tools.approved import digest

    for m in waiting:
        await prepare_connection({"kind": "mcp_server", "url": m.url, "server_name": m.name,
                                  "title": f"Connect {m.name}",
                                  "why": f"This build uses {m.name}'s tools: I plan it on them once it is connected."},
                                 None, events)
    out = {**base, "outcome": "review", "plan": plan.model_dump(), "review": connect_first_text(waiting),
           "offers": ["change", "stop"], "say": "", "lead": connect_first_lead(waiting), "connect_first": [m.name for m in waiting],
           "same_say": connect_first_text(waiting)}
    out["digest"] = digest(reviewed_of(out))
    await _card(out)
    return out


#: What the review says when its build's card could not be kept on the person's board (F1750).
NOT_KEPT = "This build's record on your board couldn't be saved; the build itself is unaffected."


async def _card(checked: dict) -> None:
    """Keep this build on Synapse AI's board, as its person's card (F776), waiting for them; a failure to write it
    never stops the build itself."""
    from core.boards import assistant

    run_id, _ = _run()
    if not run_id:
        return
    plan = checked.get("plan") or {}
    stage = "needs_connection" if any(o.startswith("without:") for o in checked.get("offers") or []) else "waiting"
    try:
        await assistant.put(run_id, title=(plan.get("title") or "A build")[:200], stage=stage,
                            owner_id=_caller().user_id, body=checked.get("review") or "",
                            data={"plan": {k: v for k, v in checked.items() if k != "review"}}, run_id=run_id)
    except Exception as exc:  # noqa: BLE001 — the board is the record, not the build
        _log.warning("build card for run %s not written: %s", run_id, exc)
        # Said to the person too (F1750), never stopping the build: a record lost without a word is lost twice.
        checked["say"] = " ".join(p for p in (checked.get("say") or "", NOT_KEPT) if p)


# ── a review answer that is not a yes ─────────────────────────────────────────────────────────────────────────────

#: A short lead-in before it ("ok, build without them", "please build without Telegram") is still the answer (F1121).
_WITHOUT = re.compile(r"^\s*(?:(?:ok|okay|yes|yeah|sure|fine|alright|then|please|just)[,.!]?\s+)*"
                      r"build\s+(?:it\s+)?without\s+(?P<what>.+?)\s*[.!]?\s*$", re.I)
#: The card's "Let it act without asking" (`plan.ts` `aloneWords`): the person's own act, never the planner's.
_ALONE = re.compile(r"^\s*let\s+(?P<what>.+?)\s+act\s+without\s+asking\s*[.!]?\s*$", re.I)
#: The card's "Let all N act without asking" (`plan.ts` `aloneAllWords`, F1864): every tool it offered, in one press.
_ALONE_ALL = re.compile(r"^(?:all(?:\s+\d+)?(?:\s+of\s+them)?|them\s+all|every\s+one(?:\s+of\s+them)?)$", re.I)
#: The Connect card's own words when it is done (`onConnected`, both panels): "Connected X.", "Saved the H for T.",
#: and an app's own sign-in, "Signed in to X." (SAI2's review, 8).
#: The card's "Use a stronger model for X" (`plan.ts` `strongerWords`, F966): the person's own act.
_STRONGER = re.compile(r"^\s*use\s+a\s+stronger\s+model\s+for\s+(?P<who>.+?)\s*[.!]?\s*$", re.I)
_CONNECTED = re.compile(r"^\s*(?:connected\b|saved the\b|signed in to\b)", re.I)
#: The card's "Turn on Boards" (`plan.ts` `turnOnWords`, F1203): the person's own press, only for what it offered.
_TURN_ON = re.compile(r"^\s*turn\s+on\s+(?P<what>boards|knowledge)\s*[.!]?\s*$", re.I)


async def read_plan_answer(args: dict, server_module: Any, events: list[dict]) -> dict:
    """What a review answer that is not F754's yes asks for: `without` (the tools to leave out, by a tool's name or
    its provider's), `connected`, `alone` and `stronger` (the card's own presses, only for what it offered), or `revise`
    (anything else, which goes back to the planner)."""
    state = _state()
    answer = str((_obj(state.get("review_feedback")) or {}).get("feedback") or "")
    if _CONNECTED.match(answer):
        return {"outcome": "connected"}
    on = _TURN_ON.match(answer)
    if on and f"turn_on:{on.group('what').lower()}" in (checked_in(state).get("offers") or []):
        # Turned on as its switch in Settings does, for this person (an admin's), then planned again on it, as after a
        # connection (F1203).
        from core.builder_access import acting_caller
        from core.product_tools import areas, registry
        from core.product_tools.errors import ToolRefusal

        areas.ensure_loaded()
        try:
            await registry.invoke("turn_on_feature", acting_caller(),
                                  {"feature": on.group("what").lower()})
        except ToolRefusal:
            return _revising(state)
        return {"outcome": "connected", "turned_on": on.group("what").lower()}
    let = _ALONE.match(answer)
    if let:
        # One tool, several by name ("a, b and c"), or every one the card offered (F1864): each press goes round the
        # review once, and the review's rounds are capped, so many tools are let go in one press, never one each.
        named = let.group("what").strip(" `'\"").lower()
        checked = checked_in(state)
        asks = ((checked.get("plan") or {}).get("approvals") or {}).get("asks_first") or []
        offered = [t for t in asks if f"alone:{t}" in (checked.get("offers") or [])]
        wanted = {n.strip(" `'\"") for n in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", named) if n.strip(" `'\"")}
        picked = offered if _ALONE_ALL.match(named) else [t for t in offered if t.lower() in wanted]
        if picked and (_ALONE_ALL.match(named) or len(picked) == len(wanted)):
            return {"outcome": "alone", "alone": picked}
    up = _STRONGER.match(answer)
    if up:
        named = up.group("who").strip(" `'\"").lower()
        offered = checked_in(state).get("offers") or []
        picked = [o.split(":", 1)[1] for o in offered
                  if o.startswith("stronger:") and o.split(":", 1)[1].lower() == named]
        if picked:
            return {"outcome": "stronger", "stronger": picked}
    checked = checked_in(state)
    no_tool = [str(n) for n in checked.get("no_tool") or []]
    from core.native_builder.review import is_yes

    if no_tool and "build" not in (checked.get("offers") or []) and is_yes(answer):
        # A yes to a plan that can't be built: what stands in the way, again (F1121). It never reaches the approval
        # from here: `step_plan_same` answers into this step, past no check of the plan (F778's binding).
        return await _no_tool_unless_here(no_tool, checked, server_module)
    m = _WITHOUT.match(answer)
    if m:
        tools = (checked.get("plan") or {}).get("tools") or []
        asked = [w.strip(" `'\".").lower() for w in re.split(r",|\s+and\s+", m.group("what")) if w.strip(" `'\".")]
        if no_tool and set(asked) <= _THOSE:
            # "Build without it", as the line about what the build can't make says it (F1121).
            return {"outcome": "without", "without": no_tool}
        offered = checked_in(state).get("offers") or []
        # A tool with no way in, or one a policy blocks (offered as "Build without X", F964).
        picked = [t["name"] for t in tools if (t.get("status") != "present" or f"without:{t['name']}" in offered)
                  and (t["name"].lower() in asked or str(t.get("provider") or "").lower() in asked)]
        if picked:
            return {"outcome": "without", "without": picked}
    if no_tool and _ADD_IT.search(answer) and _names_one(answer, no_tool, checked):
        # Asked to add an integration the build can't make (bld-01/02/07's every round): the line again, at its own
        # question, with no planner call and no plan drawn again (F1121, P5's read).
        return await _no_tool_unless_here(no_tool, checked, server_module)
    return _revising(state)


async def _no_tool_unless_here(no_tool: list[str], checked: dict, server_module: Any) -> dict:
    """The line again, unless one of those providers is here now (SAI2's review of F1121): the line says to add an MCP
    server and ask again, so what the workspace provides is read again first (a server named for the provider, or
    tools named for it), and one now here is a re-plan on its real tools, as the Connect card's "Connected …" is."""
    from core.native_builder.build_save import _provider_tools, _servers_of
    from core.store.resources import load_tools

    tools = {t["name"]: t for t in (checked.get("plan") or {}).get("tools") or [] if isinstance(t, dict)}
    servers = _servers_of(server_module)
    current = {t.get("name"): t for t in await load_tools()}
    for name in no_tool:
        provider = str((tools.get(name) or {}).get("provider") or name)
        if _provider_tools(provider, servers, current):
            return {"outcome": "connected"}
    return {"outcome": "no_tool"}


#: What "build without it" names: the tools the line about what can't be made named (F1121).
_THOSE = frozenset({"it", "them", "that", "those", "this", "these", "that one", "those ones"})
#: An ask to add, connect or set up an integration (bld-07: "I'll need the Telegram bot token … can be configured").
_ADD_IT = re.compile(r"\b(?:add|connect|set ?up|install|enable|integrate|hook (?:it )?up|configur\w*|link)\b",
                     re.IGNORECASE)


def _names_one(answer: str, no_tool: list[str], checked: dict) -> bool:
    """Whether `answer` names one of the tools the build can't make, or its provider."""
    from core.builder_research import _words

    said = set(_words(answer.replace("_", " ")))
    tools = {t["name"]: t for t in (checked.get("plan") or {}).get("tools") or [] if isinstance(t, dict)}
    for name in no_tool:
        provider = str((tools.get(name) or {}).get("provider") or "")
        if set(_words(name.replace("_", " "))) <= said or (provider and set(_words(provider)) <= said):
            return True
    return False


register_builder_tool({"type": "function", "function": {
    "name": "check_build",
    "description": "Synapse AI's build check (code): the Plan's facts, its card, what the card offers.",
    "parameters": {"type": "object", "properties": {"draft": {"type": "object"}}, "required": ["draft"]},
}}, check_build)
register_builder_tool({"type": "function", "function": {
    "name": "read_plan_answer",
    "description": "Synapse AI's reading of a plan review's answer that is not a yes (code).",
    "parameters": {"type": "object", "properties": {}},
}}, read_plan_answer)
