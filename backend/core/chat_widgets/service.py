"""What the Widgets screen does, once, for every door that does it (F1262, REACH2; the one-place rule, F1189).

The screen's routes (`core.routes.widget`'s owner surface) and the product tools Synapse AI's cards press
(`core.product_tools.widgets`) call these, so each door says the same thing for the same reason. Plain async functions
over dicts: no request, no response type. A refusal is a `WidgetRefused` with the words the screen has always shown and
the HTTP status its route answers with.

A host whose widgets live elsewhere (cloud: its own table, roles, plan counts, its audit) does each act its own way;
these stay self-hosted's.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from core.chat_widgets import branding as _branding
from core.chat_widgets import store as _store
from core import visitor as _visitor

#: What a person sets on a widget, as the screen's form sends it (`routes.widget.WidgetBody`). The logo is not here:
#: it is bytes, on its own door (`set_logo`).
FIELDS = ("name", "agent_id", "allowed_origins", "enabled", "greeting", "accent", "position", "launcher_label",
          "title", "daily_message_cap", "visitor_tools", "font", "theme", "header_style", "launcher", "lead_board")


class WidgetRefused(Exception):
    """Why the widget was not saved, in the screen's words, with the status its route answers. A save from an older
    copy (`replace` told what it read) says so with the version that is stored: `{"message", "version"}`."""

    def __init__(self, detail: str | dict, status: int = 400):
        super().__init__(detail["message"] if isinstance(detail, dict) else detail)
        self.detail, self.status = detail, status


def _plain(value: Any) -> Any:
    """`value` as a store gives it back: a whole-number float is an int (Postgres keeps a JSON number as numeric and
    reads 1e16 back as 10000000000000000), so a version made on the way in is the version read later."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def version(widget: dict) -> str:
    """The widget's version: what the screen's save writes (`FIELDS`), as stored, as a short hash (F1842).

    Not the logo or the key: they have doors of their own that the save never writes, so changing them leaves the
    version as it was and a save made after them on the same screen is not refused. Nor `updated_at`: a save that
    changed nothing is the same widget, and a stamp to the second can't tell two saves in one second apart.
    """
    # A field added since (F1875's lead board) counts only once set, so a widget without one keeps its version.
    saved = {field: _plain(widget.get(field)) for field in FIELDS if field != "lead_board" or widget.get(field)}
    raw = json.dumps(saved, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def stale_words() -> str:
    return "This widget was changed since you read it, so nothing was saved. Read it again, then make your change."


def body(payload: dict) -> dict:
    """A widget as the screen's form sends it, held to the form's own rules (`WidgetBody`)."""
    from pydantic import ValidationError

    from core.routes.widget import WidgetBody

    try:
        return WidgetBody.model_validate(payload).model_dump()
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc") or ())
        raise WidgetRefused(f"{where}: {first.get('msg') or 'not valid'}" if where else str(exc), 422) from None


async def refuse_an_unpublishable_agent(agent_id: str) -> None:
    """A widget will not bind the AI builder's own agents.

    They create and change the workspace's agents and orchestrations, and are
    nobody's to publish; the agents list already hides them and v1 refuses them
    (`api_v1._is_system_agent`). Measured before this: a widget on
    `agent_native_builder_saver_create` was accepted.

    Checked at bind time, so it fails in front of the owner rather than in front
    of a visitor mid-sentence, and again before every turn.

    This used to refuse an agent whose tool policy would stop and ask a person.
    That refusal pushed owners to `allow` — the one policy under which a visitor
    drove every tool the agent held — and it is no longer needed: a visitor's
    `confirm` is a `deny` (`core.visitor`).
    """
    if not agent_id:
        return
    from core.scale.context import resolve_agent

    try:
        agent = await resolve_agent(agent_id)
    except Exception:  # noqa: BLE001 — a missing agent is the next check's problem
        agent = None
    if agent is None:
        raise WidgetRefused(f"No agent '{agent_id}'.", 404)
    if agent.get("system") or agent.get("type") == "builder":
        raise WidgetRefused(
            "The AI builder's own agents cannot be published on a widget. Choose one of your agents.", 409)


async def visitor_tool_choices(agent_id: str) -> list[dict]:
    """What an owner can let a widget's visitors use: every tool a visitor's turn
    on this agent could reach, each with what it does.

    For an orchestrator agent that is its workflow's — each Agent step's agent's
    tools and each Tool step's tool, through nested workflows — because a
    visitor's turn runs the workflow and the list holds in every step (F280).
    The engine's own tools (the task list, skills) are always a visitor's and
    memory never is, so neither is offered here.

    `asks_first` (F1524): whether the policy the tool runs under asks a person
    before it, which on a widget or a channel nobody can answer, so there the
    call is refused (`core.visitor`). It is the agent's own policy over the
    workspace's floor, as the engine resolves it: an agent's tools by that
    agent's, a workflow's Tool step by its own agent's (`steps.py`). A tool
    reached twice asks first if either asks. `category` stays what the tool
    does, as before.
    """
    import core.server as _server
    from core.config import load_settings
    from core.scale.context import resolve_agent, resolve_custom_tools, resolve_orchestration
    from core.tool_policy import DEFAULT_POLICY, decide, resolve_policy
    from core.tools import aggregate_all_tools, resolve_one_tool

    agent = await resolve_agent(agent_id) if agent_id else None
    if agent is None:
        raise WidgetRefused(f"No agent '{agent_id}'.", 404)
    custom = await resolve_custom_tools()
    settings = load_settings()
    found: dict[str, dict] = {}

    def note(tool, holder: dict | None) -> None:
        name = getattr(tool, "name", "") or ""
        if not name or name in _visitor.ENGINE_TOOLS or name in _visitor.NEVER_FOR_VISITORS:
            return
        asks = decide(tool, resolve_policy(holder or {}, settings))[0] == "confirm"
        if name in found:
            found[name]["asks_first"] = found[name]["asks_first"] or asks
            return
        found[name] = {"name": name, "category": decide(tool, DEFAULT_POLICY)[1], "asks_first": asks}

    async def walk(node: dict, depth: int) -> None:
        if node.get("type") == "orchestrator":
            # Three levels, as the engine nests.
            orch = await resolve_orchestration(node.get("orchestration_id") or "") if depth < 3 else None
            for step in (orch or {}).get("steps") or []:
                if step.get("type") == "tool" and step.get("forced_tool"):
                    tool = await resolve_one_tool(_server, step["forced_tool"], {}, custom)
                    holder = await resolve_agent(step["agent_id"]) if step.get("agent_id") else None
                    note(tool if tool is not None else _named(step["forced_tool"]), holder)
                elif step.get("type") == "agent" and step.get("agent_id"):
                    child = await resolve_agent(step["agent_id"])
                    if child is not None:
                        await walk(child, depth + 1)
            return
        tools, *_ = await aggregate_all_tools(_server, node, custom)
        for tool in tools:
            note(tool, node)
        if "spawn_subtask" in (node.get("tools") or []):
            note(_named("spawn_subtask"), node)
        if node.get("type") == "delegate":
            note(_named("delegate_to_agent"), node)
        # Knowledge's tools, over the agent's bases opened to visitors (D153 #12):
        # with none, a ticked tool would reach nothing.
        from core.knowledge import tools as knowledge_tools

        visitor_bases = await knowledge_tools.agent_bases(node, visitor=True)
        if visitor_bases:
            for tool in knowledge_tools.build_tools(visitor_bases):
                note(tool, node)

    await walk(agent, 0)
    return [found[n] for n in sorted(found)]


#: The words that give visitors every tool the agent has of its own (F1866), as a card's `visitor_tools` names them.
ALL_WORDS = frozenset({"all", "all of its tools", "all its tools", "every tool", "all of them"})


async def _own_tools(agent_id: str) -> tuple[set[str], list[str]]:
    """The tools an agent was given (F1866), and the agents among them that hold every tool (F1870).

    Its own `tools`, a whole group (`group:<id>`, as an OpenAPI import is taken) read as that group's tools, and for an
    orchestrator agent each Tool step's tool and each Agent step's agent's own, three levels down as the engine nests.
    Never the built-in tools that come with every agent. An agent whose list holds `all`, or that has no list (which
    the engine reads as `all`), is named in the second part: every tool in the workspace is not "its tools"."""
    from core.scale.context import resolve_agent, resolve_custom_tools, resolve_orchestration

    in_group: dict[str, set[str]] = {}
    for ct in await resolve_custom_tools() or []:
        if isinstance(ct, dict) and ct.get("group") and ct.get("name"):
            in_group.setdefault(str(ct["group"]), set()).add(str(ct["name"]))
    out: set[str] = set()
    every: list[str] = []

    async def walk(node: dict | None, depth: int) -> None:
        if not node:
            return
        if node.get("type") == "orchestrator":
            # Its visitors reach its steps' tools, never a list of its own (`visitor_tool_choices`).
            if depth < 3:
                orch = await resolve_orchestration(node.get("orchestration_id") or "")
                for step in (orch or {}).get("steps") or []:
                    if step.get("type") == "tool" and step.get("forced_tool"):
                        out.add(str(step["forced_tool"]))
                    elif step.get("type") == "agent" and step.get("agent_id"):
                        await walk(await resolve_agent(step["agent_id"]), depth + 1)
            return
        listed = node.get("tools", ["all"])
        for t in listed if isinstance(listed, list) else ["all"]:
            if not isinstance(t, str):
                continue
            if t == "all":
                every.append(str(node.get("name") or node.get("id") or "This agent"))
            elif t.startswith("group:"):
                out.update(in_group.get(t[len("group:"):], set()))
            else:
                out.add(t)

    await walk(await resolve_agent(agent_id) if agent_id else None, 0)
    return out, list(dict.fromkeys(every))


def _named(name: str):
    """A tool known only by name — it declares nothing, so it reads `undeclared`."""
    from core.tools import VirtualTool

    return VirtualTool(name, "", {}, None)


#: Besides a base's own name, the words that name an agent's knowledge for its visitors to search (F1570).
_KNOWLEDGE_WORDS = frozenset({"knowledge", "knowledge base", "knowledge bases", "its knowledge", "the knowledge base"})
#: Where a base is opened to visitors, in the screen's words.
_OPEN_IT = "Knowledge → its settings → Visitors may search it"
#: A tool's name with something after it: "search_knowledge:Help pages", "read_knowledge(Help pages)" (F1832).
_WRITTEN_WITH = re.compile(r"(?P<tool>[a-z_]+)\s*[:/(](?P<what>[^()]+)\)?")


def _base_written_in(name: str, knowledge_tools: tuple[str, ...]) -> str:
    """The base a knowledge tool's name carries ("search_knowledge:Help pages" → "Help pages"), else `name` as it is
    (F1832). A model writes the base into the tool's name though told to name the base alone; both mean the same
    search. Only Knowledge's own tools are read so: another tool's name with a base beside it stays as written, and is
    refused by it."""
    written = _WRITTEN_WITH.fullmatch(name)
    if written and written["tool"] in knowledge_tools and written["what"].strip():
        return written["what"].strip()
    return name


async def _agent_knowledge(agent_id: str) -> tuple[str, list]:
    """The agent's name and the knowledge bases it answers from (none while Knowledge is off)."""
    from core.knowledge import tools as knowledge_tools
    from core.scale.context import resolve_agent

    agent = await resolve_agent(agent_id) if agent_id else None
    if agent is None:
        return str(agent_id or ""), []
    return str(agent.get("name") or agent_id), await knowledge_tools.agent_bases(agent)


def _names(kbs: list) -> str:
    return ", ".join(f'"{kb.name}"' for kb in kbs)


async def reachable_visitor_tools(agent_id: str, names: list[str], choices: list[dict] | None = None) -> list[dict]:
    """`names`, each with its category, when the agent's visitor turn can reach every one; else the ones it can't, by
    name (TRI1, F1262: a card never lets a visitor hold a tool by a name the agent doesn't have).

    A knowledge base the agent answers from, named by its name or id (or "knowledge"), or written after a knowledge
    tool's name ("search_knowledge:Help pages", F1832), is the two tools a visitor's turn searches it with (F1570:
    "visitors may only search the help pages" made a widget that could read nothing); one not open to visitors is
    refused with where to open it. A name a visitor never holds (memory, boards) is refused by name, never dropped."""
    from core.knowledge.agent_contract import READ_TOOL, SEARCH_TOOL

    choices = choices if choices is not None else await visitor_tool_choices(agent_id)
    known = {c["name"]: c for c in choices}
    asked = [n.strip() for n in names or [] if isinstance(n, str) and n.strip()]
    if any(n.casefold() in ALL_WORDS for n in asked):
        # The person's "all of its tools" (F1866), read here rather than written out by a model (which named a tool the
        # agent doesn't hold, and the whole widget was refused): the agent's own tools its visitors can be given,
        # never the built-in tools every agent has (the file readers), with the rest of what was named.
        own, every = await _own_tools(agent_id)
        if every:
            # An agent that may use every tool in the workspace (F1870): "all of its tools" would be all of them, on a
            # page any stranger can open. Asked, never guessed: the widget is refused with the question.
            names = " and ".join(f'"{n}"' for n in every)
            raise WidgetRefused(f"{names} may use every tool in this workspace, so \"all of its tools\" would put "
                                f"every one of them on your site. Say which tools visitors may use.", 422)

        mine = [n for n in sorted(known) if n in own or n in (SEARCH_TOOL, READ_TOOL)]
        asked = list(dict.fromkeys([*mine, *(n for n in asked if n.casefold() not in ALL_WORDS)]))
    never = [n for n in asked if n in _visitor.NEVER_FOR_VISITORS]
    if never:
        one = len(never) == 1
        raise WidgetRefused(f"{', '.join(never)} {'is' if one else 'are'} never a visitor's: a visitor's turn has no "
                            f"memory, no boards and no writes to the Vault. Leave {'it' if one else 'them'} off.", 422)
    wanted: list[str] = []
    missing: list[str] = []
    bases: list | None = None
    for name in asked:
        if name in known:
            wanted.append(name)
            continue
        if bases is None:
            bases = (await _agent_knowledge(agent_id))[1]
        meant = _base_written_in(name, (SEARCH_TOOL, READ_TOOL))
        folded = meant.casefold()
        named = [kb for kb in bases if str(kb.name).strip().casefold() == folded or str(kb.id) == meant] or \
            (bases if folded in _KNOWLEDGE_WORDS else [])
        searches = [t for t in (SEARCH_TOOL, READ_TOOL) if t in known]
        if named and not any(kb.visitor_access for kb in named):
            one = len(named) == 1
            raise WidgetRefused(f"{_names(named)} {'is' if one else 'are'} not open to visitors, so a visitor can't "
                                f"search {'it' if one else 'them'}: open {'it' if one else 'them'} to visitors first "
                                f"({_OPEN_IT}).", 422)
        if named and searches:
            wanted += searches
            continue
        missing.append(name)
    if missing:
        offered = ", ".join(sorted(known)) or "none"
        hint = f" To let visitors search its knowledge, name the base: {_names(bases)}." if bases else ""
        raise WidgetRefused(f"The agent's visitor turn can't reach {', '.join(missing)}. It can offer: {offered}.{hint}",
                            422)
    wanted = _visitor.clean_tools(wanted)
    # What it does, and whether it asks first and so is refused for a visitor (F1524).
    return [{"name": n, "category": known[n]["category"], "asks_first": bool(known[n].get("asks_first"))}
            for n in wanted]


async def knowledge_out_of_reach(agent_id: str, tools: list[str], where: str) -> str | None:
    """A card's line (F1570) when the agent answers from knowledge that a visitor's turn holding `tools` can't search
    `where` ("on your site", "on this channel"), with what to do; None when there is nothing to say. A visitor's turn
    searches only bases open to visitors, and only through Knowledge's two tools."""
    from core.knowledge.agent_contract import READ_TOOL, SEARCH_TOOL

    name, bases = await _agent_knowledge(agent_id)
    if not bases:
        return None
    closed = [kb for kb in bases if not kb.visitor_access]
    if not {SEARCH_TOOL, READ_TOOL} & set(tools or []):
        if len(closed) == len(bases):
            how = (f"open {'it' if len(bases) == 1 else 'them'} to visitors first ({_OPEN_IT}), then ask for visitors "
                   f"to search {'it' if len(bases) == 1 else 'them'}")
        else:
            how = f"ask for visitors to search {_names([kb for kb in bases if kb.visitor_access])}"
        return (f"{name} answers from its knowledge ({_names(bases)}), but a visitor may use nothing that reads it, so "
                f"{where} it can't search it: {how}.")
    if closed:
        one = len(closed) == 1
        return (f"{_names(closed)} {'is' if one else 'are'} not open to visitors, so {where} {name} can't search "
                f"{'it' if one else 'them'}: open {'it' if one else 'them'} to visitors ({_OPEN_IT}) if "
                f"{'it' if one else 'they'} should be.")
    return None


# ── the owner's acts ─────────────────────────────────────────────────────────

async def list_widgets() -> list[dict]:
    return await _store.list_widgets()


async def get(widget_id: str) -> dict:
    widget = await _store.get_widget(widget_id) if widget_id else None
    if widget is None:
        raise WidgetRefused("No such widget.", 404)
    return widget


#: Why a widget's "File leads on" was refused (F1875).
NOT_A_LEAD_BOARD = ("“File leads on” must be a shared board in this workspace: pick one on the Boards screen, or "
                    "leave it empty.")


async def refuse_a_board_not_shared_here(board_id: str) -> None:
    """A widget's lead board is a shared board here, or none (F1875): never a workflow's, a schedule's or Synapse AI's
    own board, whose cards are another job's."""
    if not board_id:
        return
    from core.store import boards as _boards

    board = await _boards.get_board(board_id)
    if board is None or board.scope != "shared":
        raise WidgetRefused(NOT_A_LEAD_BOARD, 422)


async def create(payload: dict) -> dict:
    """A new widget, as the screen's form makes it."""
    fields = body(payload)
    await refuse_an_unpublishable_agent(fields["agent_id"])
    await refuse_a_board_not_shared_here(fields["lead_board"])
    return await _store.save_widget(fields)


async def replace(widget_id: str, payload: dict, *, seen: str | None = None) -> dict:
    """The screen's save: the whole form, over the widget that is there.

    `seen`: the version the screen read (F1842). A save from a copy that is out of date (a second tab, a page the
    browser brought back) would put back every field changed since, a widget switched off since among them, so it is
    refused (409 `{"message", "version"}`) and nothing is written; checked in the same step as the write, so two
    saves from one copy can't both pass. None (Synapse AI's cards, MCP, a script): written as before."""
    await get(widget_id)
    fields = body(payload)
    await refuse_an_unpublishable_agent(fields["agent_id"])
    await refuse_a_board_not_shared_here(fields["lead_board"])

    def still_what_was_read(stored: dict | None) -> None:
        if stored is None:
            raise WidgetRefused("No such widget.", 404)
        current = version(stored)
        if current != seen:
            raise WidgetRefused({"message": stale_words(), "version": current}, 409)

    return await _store.save_widget({**fields, "id": widget_id}, check=None if seen is None else still_what_was_read)


async def update(widget_id: str, changes: dict) -> dict:
    """Only the fields named, the rest as they are: what a card changes. The logo and the key are kept."""
    widget = await get(widget_id)
    unknown = sorted(set(changes) - set(FIELDS))
    if unknown:
        raise WidgetRefused(f"A widget has no {', '.join(unknown)}.", 422)

    def changed(stored: dict) -> dict:
        return body({**{k: stored.get(k) for k in FIELDS if stored.get(k) is not None}, **changes})

    # Checked on the widget as read here, so a change the form refuses, or an agent a widget may not answer as, is
    # refused before anything is written. The change is merged again in the write's own step (F1842): merged only
    # here, it would put back a tab's save made between this read and the write.
    fields = changed(widget)
    if "agent_id" in changes:
        await refuse_an_unpublishable_agent(fields["agent_id"])
    if "lead_board" in changes:
        await refuse_a_board_not_shared_here(fields["lead_board"])
    written = await _store.change_widget(widget_id, changed)
    if written is None:
        raise WidgetRefused("No such widget.", 404)
    return written


async def delete(widget_id: str) -> None:
    if not await _store.delete_widget(widget_id):
        raise WidgetRefused("No such widget.", 404)


async def rotate_key(widget_id: str) -> dict:
    """Issue a new public key. Every page carrying the old snippet stops working,
    which is the point — this is what an abused key is replaced with."""
    widget = await _store.rotate_public_key(widget_id)
    if widget is None:
        raise WidgetRefused("No such widget.", 404)
    return widget


async def set_logo(widget_id: str, raw: bytes) -> str:
    """Replace this widget's logo.

    Stored as a `data:` URI on the widget and inlined by the embed page, rather
    than served from a route of its own. A visitor is anonymous, so a logo route
    would be a *second* public surface with its own cache and abuse story — for
    an image drawn at 28 pixels.

    The type comes from the magic bytes, never the filename or the browser's
    `Content-Type`: both are attacker-controlled, and this string ends up in a
    `data:` URI the browser will honour.
    """
    import base64

    from core.images import sniff

    # "No such widget" comes before anything about the file, as it always has; the write says it too, for a widget
    # deleted in the meantime.
    await get(widget_id)
    if not raw:
        raise WidgetRefused("That file is empty.", 422)
    if len(raw) > _branding.MAX_LOGO_BYTES:
        raise WidgetRefused(
            f"A logo has to be under {_branding.MAX_LOGO_BYTES // 1024} KB. "
            "It is drawn at 28 pixels, so a small one is not a compromise.", 413)
    mime = sniff(raw)
    if mime is None:
        raise WidgetRefused(
            "That is not a PNG, JPEG, GIF or WebP. Renaming a file does not change what is inside it.", 422)
    logo = f"data:{mime};base64,{base64.b64encode(raw).decode()}"
    if await _store.set_logo(widget_id, logo) is None:
        raise WidgetRefused("No such widget.", 404)
    return logo


async def remove_logo(widget_id: str) -> None:
    if await _store.set_logo(widget_id, "") is None:
        raise WidgetRefused("No such widget.", 404)


async def vault_logo(path: str) -> bytes:
    """An image from the Vault, for a logo a card sets (the screen takes an upload; a card names a file): at most one
    byte over the cap is read, so `set_logo` says it is too big without the whole file in memory."""
    from fastapi import HTTPException

    from core.routes import vault

    try:
        rel = vault._safe_rel(path)
    except HTTPException:
        rel = ""
    if not rel:
        raise WidgetRefused("Say which image: its path in the Vault.", 422)
    import asyncio

    cap = _branding.MAX_LOGO_BYTES + 1
    store = vault._get_storage()

    def read() -> bytes | None:
        if store is not None:
            chunks = store.iter_bytes(vault._s3_key_for(rel))
            if chunks is None:
                return None
            out = b""
            for chunk in chunks:
                out += chunk
                if len(out) >= cap:
                    break
            return out[:cap]
        try:
            p = vault._resolve(rel)
        except HTTPException:
            return None
        if not p.is_file():
            return None
        with p.open("rb") as f:
            return f.read(cap)

    raw = await asyncio.to_thread(read)
    if raw is None:
        raise WidgetRefused(f"There is no file {rel} in the Vault.", 404)
    return raw


def snippet(base: str, public_key: str) -> str:
    """The one tag a site carries (the screen's own, `WidgetsTab.tsx`)."""
    return f'<script src="{base}/embed/v1.js" data-key="{public_key}" async></script>'


def look(widget: dict[str, Any]) -> dict[str, Any]:
    """A widget's settings as a card shows them, defaults filled in as the store fills them."""
    return {**_store.DEFAULTS, **{k: v for k, v in widget.items() if v not in (None, "")}}
