"""
Persistent store for messaging channels and their agent assignments.

Two collections:

* ``messaging_channels`` — one document per channel: platform, credentials,
  enabled flag, runtime status. Created *standalone*; a channel is a connection
  to a workspace, not a property of an agent.
* ``channel_assignments`` — the many-to-many join between channels and agents.
  One row per (channel, agent): a channel can front several agents and an agent
  can answer on several channels, which is why this is a join and not a column
  on either side.

A human step's channel is deliberately **not** in the join. That binding lives
in the step document (``StepConfig.human_channel_id``), because it belongs to
the orchestration definition: it exports, versions and deletes with the
workflow, and nothing ever asks "which steps use this channel" — an inbound
reply is matched against the *pending question*, which is runtime state, not
configuration.

Compatibility: channels saved before the join carried a single ``agent_id``
scalar. ``save_channel`` mirrors that field into an assignment so old callers
(and the settings UI's single-agent form) keep working, and
``get_channels_for_agent`` still honours the scalar on documents that predate
the join and were never re-saved.
"""
import time
import uuid
from typing import Optional

from core import visitor as _visitor
from core.loop_lock import LoopLock


_COLLECTION = "messaging_channels"
_ASSIGNMENTS = "channel_assignments"

#: WhatsApp Web, the QR sign-in 1.x offered (`whatsapp_mode: "unofficial"`), is removed in 2.0 (F1355): what saving
#: one is told, and what a 1.x channel carried over in that mode says while it is kept switched off.
WHATSAPP_WEB_REMOVED = ("WhatsApp Web (the QR sign-in) was removed in Synapse 2.0. "
                        "Connect WhatsApp through the WhatsApp Cloud API.")
WHATSAPP_WEB_PAUSED = ("WhatsApp Web sign-in was removed in Synapse 2.0; "
                       "reconnect this channel through the WhatsApp Cloud API.")


def is_whatsapp_web(channel: dict) -> bool:
    return channel.get("platform") == "whatsapp" and (channel.get("credentials") or {}).get("whatsapp_mode") == "unofficial"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


#: One write at a time to the channels and their assignments among this process's coroutines (F1847). Each write is
#: of the rows it changes, never the list: a write of the whole list put back every channel and assignment as this
#: writer had read them, so a channel made, changed or deleted meanwhile (a status from the runtime, a screen's
#: save, an agent assigned) was undone. Across processes only Postgres's row lock holds an edit's read and write.
_lock = LoopLock()


async def _load_raw() -> list[dict]:
    from core.store import collections
    return await collections.load(_COLLECTION)


async def _load_assignments() -> list[dict]:
    from core.store import collections
    return await collections.load(_ASSIGNMENTS)


async def _change_assignments(channel_id: str, change):
    """One channel's assignment rows read, and what `change(ours)` decides written, in one transaction under the
    channel's guard (F1847): `change` returns (rows to write, ids to delete, result). The default rule (one per
    channel) is decided from rows read where it is written, so another process changing the channel's agents at once
    waits for this write on Postgres rather than reading what it is about to replace. A reader never sees a channel
    half moved, and no other channel's row is touched."""
    from core.store import collections

    def decide(rows: list[tuple[str, dict]]):
        ours = [a for _key, a in rows if a.get("channel_id") == channel_id]
        put, delete_ids, result = change(ours)
        return {row["id"]: row for row in put}, list(delete_ids), result

    return await collections.change_items(_ASSIGNMENTS, channel_id, decide)


async def _edit_channel(channel_id: str, edit) -> Optional[dict]:
    """`edit(stored)` over one channel, read and written in one step; None (nothing written) when it is gone."""
    from core.store import collections
    async with _lock():
        return await collections.update_item(_COLLECTION, channel_id, edit)


async def set_channel_fields(channel_id: str, fields: dict) -> Optional[dict]:
    """Only `fields`, written over one channel as stored, in one step (F1847): turning it on or off, or pausing it,
    from a copy read before a slow call never puts back a rename or a setting saved meanwhile. None (nothing written,
    never made again) when the channel was deleted meanwhile."""
    now = _now()
    return await _edit_channel(channel_id, lambda c: {**c, **fields, "updated_at": now})


async def set_channel_credential(channel_id: str, key: str, value: str) -> Optional[dict]:
    """One credential (a server-minted one: Telegram's webhook secret), written over the channel as stored and nothing
    else of it (F1847). None when the channel was deleted meanwhile."""
    return await _edit_channel(channel_id, lambda c: {**c, "credentials": {**(c.get("credentials") or {}), key: value}})


# --------------------------------------------------------------------------- #
# Channels
# --------------------------------------------------------------------------- #

async def list_channels() -> list[dict]:
    """Return all channel configs."""
    return await _load_raw()


async def get_channel(channel_id: str) -> Optional[dict]:
    """Return one channel by id, or None."""
    return next((c for c in await _load_raw() if c["id"] == channel_id), None)


async def get_channels_for_agent(agent_id: str) -> list[dict]:
    """Every channel assigned to this agent.

    The join is authoritative. The legacy ``agent_id`` scalar is honoured only
    for channels that have **no** assignment rows at all — a document written
    before the join existed and never re-saved. A channel with assignments and
    a stale scalar answers from its assignments, so re-binding through the join
    genuinely re-binds.
    """
    assignments = await _load_assignments()
    assigned_channels = {a["channel_id"] for a in assignments}
    mine = {
        a["channel_id"]
        for a in assignments
        if a.get("target_type", "agent") == "agent" and a.get("target_id") == agent_id
    }
    return [
        c
        for c in await _load_raw()
        if c["id"] in mine
        or (c["id"] not in assigned_channels and c.get("agent_id") == agent_id)
    ]


async def save_channel(channel: dict, *, create: bool = False) -> Optional[dict]:
    """Update a channel, or make one (`create`, or a channel with no id yet). Auto-assigns id and timestamps.

    Only a create makes a channel (F1847): an update of one deleted since its copy was read writes nothing and is
    None, never the channel made again. A write of a few fields goes through `set_channel_fields`, never a save of
    the whole channel as read earlier.

    A caller that still hands in ``agent_id`` gets the join maintained for it:
    the assignment for the new agent is ensured, and — because that caller's
    mental model is "the channel's one agent" — a *changed* scalar replaces the
    old agent's assignment rather than accumulating beside it. Assignments made
    through :func:`assign_channel` for other agents are left alone.

    A WhatsApp Web channel is saved only switched off, from any door: one carried over from 1.x is kept, paused,
    and nothing makes or turns on a new one (F1355).
    """
    if is_whatsapp_web(channel) and channel.get("enabled", True):
        raise ValueError(WHATSAPP_WEB_REMOVED)
    from core.store import collections

    now = _now()

    if not channel.get("id"):
        channel["id"] = f"chn_{uuid.uuid4().hex[:8]}"
        channel["created_at"] = now
        create = True

    channel["updated_at"] = now
    # Set defaults
    channel.setdefault("status", "stopped")
    channel.setdefault("last_error", None)
    channel.setdefault("enabled", True)
    channel.setdefault("multi_agent_mode", False)
    # "polling" is what every pre-existing channel was doing; "webhook" is the
    # opt-in for deployments that have a public URL (see the adapters).
    channel.setdefault("mode", "polling")
    # Where proactive messages (schedule results, human-step prompts) go when
    # nothing more specific is known. Learned from traffic for platforms where
    # it cannot be configured up front (a Telegram chat id only exists once
    # somebody has messaged the bot).
    channel.setdefault("default_conversation_id", None)
    # Whether the people messaging this bot are workspace users (F282, Naveen's
    # call). On by default — what every channel did before, so nothing changes
    # on upgrade. Off, a sender is a visitor: only `visitor_tools`, no memory,
    # no answering a run waiting here (`core.visitor`, `base._dispatch`).
    # Only a real `true` (or no value: a channel saved before the setting) is a
    # member channel; the route saves raw JSON, and `"false"` must not read as on.
    channel["senders_are_members"] = channel.get("senders_are_members", True) is True
    if channel.get("platform") == "twilio_voice":
        # A caller is always a visitor: caller ID can be spoofed (VOX1a, V16).
        channel["senders_are_members"] = False
    channel["visitor_tools"] = _visitor.clean_tools(channel.get("visitor_tools"))

    previous_agent_id = None

    def over(existing: dict) -> dict:
        nonlocal previous_agent_id
        # Preserve runtime-only fields from existing record
        channel["created_at"] = existing.get("created_at", now)
        previous_agent_id = existing.get("agent_id")
        # A save is a full replace, so a client that no longer *edits* the
        # legacy scalar would delete it just by renaming the channel — and for
        # a pre-join channel the scalar is the only record of who answers.
        # Omitting a field is not asking to drop it; `set_assignments` is what
        # retires the scalar, deliberately and once.
        if previous_agent_id and "agent_id" not in channel:
            channel["agent_id"] = previous_agent_id
        return channel

    # Only this channel's row (F1847), made only by a create.
    async with _lock():
        written = await collections.change_item(_COLLECTION, channel["id"], over, channel if create else None)
    if written is None:
        return None

    # Mirror the legacy scalar into the join (see docstring).
    agent_id = channel.get("agent_id")
    if agent_id:
        if previous_agent_id and previous_agent_id != agent_id:
            await unassign_channel(channel["id"], previous_agent_id)
        await assign_channel(channel["id"], agent_id)

    return channel


#: Credentials that are secrets (F207): never served back, never written into a
#: reason or a log line, and kept when a save leaves them blank.
SECRET_CREDENTIALS = frozenset({
    "bot_token", "app_token", "app_password", "access_token", "app_secret", "signing_secret",
    "api_key_secret",  # a Twilio API key's (VOX1a)
})
#: Minted by the server (Telegram webhook mode; a phone number's route token,
#: VOX1a) and never shown, not even as set.
SERVER_ONLY_CREDENTIALS = frozenset({"webhook_secret", "route_token"})


def redact_secrets(text, channel: dict):
    """`text` with this channel's secret credential values blanked out.

    A platform library's own refusal can quote the credential it refused —
    python-telegram-bot's reads "The token `<token>` was rejected by the
    server." — and that text becomes the channel's `last_error` and a log line.
    """
    if not text:
        return text
    text = str(text)
    for key, value in (channel.get("credentials") or {}).items():
        if (key in SECRET_CREDENTIALS or key in SERVER_ONLY_CREDENTIALS) \
                and isinstance(value, str) and len(value) >= 6:
            text = text.replace(value, "[redacted]")
    return text


async def update_channel_status(channel_id: str, status: str, last_error: Optional[str] = None) -> None:
    """Update only the runtime status fields (called by manager), of only this channel (F1847)."""
    await _edit_channel(channel_id, lambda c: {**c, "status": status, "last_error": last_error})


async def set_default_conversation(channel_id: str, conversation_id: str) -> None:
    """Record where proactive sends should go, learned from inbound traffic."""
    channel = await get_channel(channel_id)
    if channel is None or channel.get("default_conversation_id") == conversation_id:
        return
    await _edit_channel(channel_id, lambda c: {**c, "default_conversation_id": conversation_id})


async def delete_channel(channel_id: str) -> bool:
    """Delete a channel and its assignments. Returns True if found and removed. Only its rows (F1847)."""
    from core.store import collections

    async with _lock():
        if not await collections.delete_item(_COLLECTION, channel_id):
            return False
        await _change_assignments(channel_id, lambda ours: ([], [a["id"] for a in ours], None))
    return True


# --------------------------------------------------------------------------- #
# Assignments — the channel ↔ agent join
# --------------------------------------------------------------------------- #

async def list_assignments(channel_id: Optional[str] = None) -> list[dict]:
    """All assignment rows, optionally for one channel."""
    assignments = await _load_assignments()
    if channel_id is not None:
        assignments = [a for a in assignments if a["channel_id"] == channel_id]
    return assignments


async def assign_channel(channel_id: str, agent_id: str, *, is_default: Optional[bool] = None) -> dict:
    """Bind an agent to a channel. Idempotent on the pair.

    The first agent assigned to a channel becomes its default — the one a plain
    message goes to when several agents share the front door. Passing
    ``is_default=True`` moves the flag; there is exactly one default per
    channel because "who answers" must have exactly one answer.

    Only the rows it changes are written (F1847): this pair's, and a default
    moved off another of this channel's.
    """
    async with _lock():
        return await _assign(channel_id, agent_id, is_default)


async def _assign(channel_id: str, agent_id: str, is_default: Optional[bool]) -> dict:
    def change(ours: list[dict]):
        existing = next(
            (a for a in ours if a.get("target_type", "agent") == "agent" and a["target_id"] == agent_id),
            None,
        )

        make_default = is_default if is_default is not None else not ours
        changed: list[dict] = []
        if existing is None:
            existing = {
                "id": f"asg_{uuid.uuid4().hex[:8]}",
                "channel_id": channel_id,
                "target_type": "agent",
                "target_id": agent_id,
                "is_default": bool(make_default),
                "created_at": _now(),
            }
            changed.append(existing)
        elif is_default is not None and bool(existing.get("is_default")) != bool(is_default):
            existing["is_default"] = bool(is_default)
            changed.append(existing)

        if existing.get("is_default"):
            for a in ours:
                if a["id"] != existing["id"] and a.get("is_default"):
                    a["is_default"] = False
                    changed.append(a)
        return changed, [], existing

    return await _change_assignments(channel_id, change)


async def unassign_channel(channel_id: str, agent_id: str) -> bool:
    """Remove one (channel, agent) binding. Returns True if it existed.

    If the removed row held the default flag, the oldest remaining assignment
    inherits it — a channel with agents but no default would answer nobody.
    Only the removed row and the heir's are written (F1847).
    """
    async with _lock():
        return await _unassign(channel_id, agent_id)


async def _unassign(channel_id: str, agent_id: str) -> bool:
    def change(ours: list[dict]):
        removed = next((a for a in ours if a.get("target_type", "agent") == "agent" and a["target_id"] == agent_id),
                       None)
        if removed is None:
            return [], [], False
        heirs: list[dict] = []
        if removed.get("is_default"):
            heir = next((a for a in ours if a["id"] != removed["id"]), None)
            if heir is not None:
                heir["is_default"] = True
                heirs.append(heir)
        return heirs, [removed["id"]], True

    return await _change_assignments(channel_id, change)


async def set_assignments(
    channel_id: str,
    agent_ids: list[str],
    *,
    default_agent_id: Optional[str] = None,
) -> list[dict]:
    """Replace a channel's agents with exactly ``agent_ids``, in one transaction.

    The whole-list counterpart of :func:`assign_channel` — what a screen made of
    toggle chips actually does, where the unit of change is the set rather than
    a delta. One save means a half-applied set is not reachable, and membership
    and the default move together instead of in two round trips that can
    disagree in between.

    Rows that survive keep their ``id`` and ``created_at``, so the ordering
    :func:`get_agent_ids_for_channel` sorts on stays put: re-saving a set does
    not reshuffle it.

    The default is resolved in order — ``default_agent_id`` if it is in the new
    set, else the current default if it survived, else the first id given. An
    empty set leaves no rows and therefore no default.

    Only this channel's agent rows are written or deleted (F1847): every other
    channel's, and anything else bound to this one, is left as stored.
    """
    async with _lock():
        return await _set_assignments(channel_id, agent_ids, default_agent_id)


async def _set_assignments(channel_id: str, agent_ids: list[str], default_agent_id: Optional[str]) -> list[dict]:
    from core.store import collections

    wanted: list[str] = []
    for agent_id in agent_ids:
        if agent_id and agent_id not in wanted:
            wanted.append(agent_id)

    def change(assigned: list[dict]):
        ours = {a["target_id"]: a for a in assigned if a.get("target_type", "agent") == "agent"}
        surviving_default = next(
            (aid for aid in wanted if ours.get(aid, {}).get("is_default")), None
        )
        if default_agent_id in wanted:
            chosen = default_agent_id
        elif surviving_default:
            chosen = surviving_default
        else:
            chosen = wanted[0] if wanted else None

        rows: list[dict] = []
        for agent_id in wanted:
            row = ours.get(agent_id) or {
                "id": f"asg_{uuid.uuid4().hex[:8]}",
                "channel_id": channel_id,
                "target_type": "agent",
                "target_id": agent_id,
                "created_at": _now(),
            }
            row["is_default"] = agent_id == chosen
            rows.append(row)

        kept = {row["id"] for row in rows}
        gone = [a["id"] for a in assigned if a.get("target_type", "agent") == "agent" and a["id"] not in kept]
        return rows, gone, rows

    rows = await _change_assignments(channel_id, change)

    # The join has now spoken for this channel, so the legacy scalar must stop
    # answering — permanently, not just while rows exist. Without this, removing
    # the last agent from a pre-join channel drops it back to zero rows, and
    # `get_agent_ids_for_channel`'s fallback resurrects the very agent that was
    # just unassigned.
    channel = await get_channel(channel_id)
    if channel and channel.get("agent_id"):
        await collections.update_item(_COLLECTION, channel_id,
                                      lambda c: {k: v for k, v in c.items() if k != "agent_id"})

    return rows


async def get_agent_ids_for_channel(channel_id: str) -> list[str]:
    """Agents assigned to this channel, the default first.

    Falls back to the legacy scalar for pre-join documents, mirroring
    :func:`get_channels_for_agent`.
    """
    ours = [
        a
        for a in await _load_assignments()
        if a["channel_id"] == channel_id and a.get("target_type", "agent") == "agent"
    ]
    if not ours:
        channel = await get_channel(channel_id)
        legacy = (channel or {}).get("agent_id")
        return [legacy] if legacy else []
    ours.sort(key=lambda a: (not a.get("is_default"), a.get("created_at") or ""))
    return [a["target_id"] for a in ours]


async def get_default_agent_id(channel_id: str) -> Optional[str]:
    """The agent a plain message on this channel goes to, or None."""
    agent_ids = await get_agent_ids_for_channel(channel_id)
    return agent_ids[0] if agent_ids else None
