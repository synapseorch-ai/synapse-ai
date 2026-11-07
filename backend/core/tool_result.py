"""A built-in tool server's failure, said the MCP way (F1208, CAP3).

The product's own tool servers (`tools/sandbox.py`, `core/vault_tools.py`, `tools/web_scraper.py`) answered a
failure with content only: `{"error": …}` from their `_err`, and `{"exit_code": 1, …}` for a script that failed.
MCP's `isError` stayed false, so a Tool step (which fails on `isError`, F90) reported the call "completed", and its
run with it (CAP3's stage 0: an `execute_python` step whose script died with a traceback).

`failed(text)` is a server's failure: still a list of content, so every caller that reads `result[0].text` keeps
working, and `as_result` turns it into `CallToolResult(isError=True)` where the server answers MCP. An agent is told
a failed call failed, in `failed_line`'s words, never handed it as an answer (F1751).

`built_in_failure` reads the same failure from the content, for a Tool step on a built-in server that predates the
flag. Only for the product's own servers, whose shape is known: a third-party server's JSON may hold an "error" key
as data (a ticket's, a payment's), and only its `isError` says its call failed.
"""
from __future__ import annotations

import json
import re

from mcp.types import CallToolResult, TextContent


class Failed(list):
    """A tool's content that reports a failure."""


def failed(text: str) -> Failed:
    return Failed([TextContent(type="text", text=text)])


def is_failed(content) -> bool:
    return isinstance(content, Failed)


def as_result(content):
    """What a server's `call_tool` returns: a failure as `CallToolResult(isError=True)`, anything else unchanged."""
    if isinstance(content, Failed):
        return CallToolResult(content=list(content), isError=True)
    return content


def built_in_failure(text: str) -> str | None:
    """Why a built-in server's answer is a failure, or None: a truthy top-level "error", or an "exit_code" that is
    not 0. Never for a third-party server's answer (see the module's note)."""
    try:
        data = json.loads(text or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("error"):
        return str(data["error"])[:500]
    code = data.get("exit_code")
    if isinstance(code, int) and not isinstance(code, bool) and code != 0:
        detail = str(data.get("stderr") or data.get("stdout") or "").strip()
        return f"The script exited with code {code}: {detail[-500:] or '(no output)'}"
    return None


def _part_text(part) -> str:
    """One part of a result as text: its own, an embedded resource's, else a line naming what the agent cannot read."""
    if isinstance(text := getattr(part, "text", None), str):
        return text
    resource = getattr(part, "resource", None)
    if isinstance(text := getattr(resource, "text", None), str):
        return text
    source = part if resource is None else resource
    uri, mime = getattr(source, "uri", None), getattr(source, "mimeType", None)
    what = [getattr(part, "type", None) or "part", uri, f"({mime})" if mime else None]
    return f"[{' '.join(str(w) for w in what if w)} not shown]"


def mcp_text(result) -> str:
    """What an MCP tool's result says, as one text, the way every caller reads it (F1344, cap-03): one part its text,
    several the list the tool returned when each part is JSON (MCP sends a list's items as parts of their own), else
    their texts one per line. An embedded text resource reads as its text; a part with no text (an image, a binary
    resource) is named, so the agent knows it was sent. No content is the structured content when there is some (a
    tool typed `-> list[str]` sends its [] as only that), else "". Never an index or attribute error the agent would
    read as an answer."""
    parts = [_part_text(c) for c in (getattr(result, "content", None) or [])]
    if not parts:
        structured = getattr(result, "structuredContent", None)
        return "" if structured is None else json.dumps(structured, ensure_ascii=False, default=str)
    if len(parts) == 1:
        return parts[0]
    try:
        return json.dumps([json.loads(t) for t in parts], ensure_ascii=False)
    except ValueError:
        return "\n".join(parts)


# ── A failed call, as an agent is told it (F1751) ──────────────────────────────────────────────────────────────────
#
# An agent's call that failed used to be written `Tool 'X' returned: <body>`: a 405's HTML page read as an answer, and
# the agent told the person the email was delivered. The Tool step fails on the same results (F90); an agent is told,
# in words it cannot read as a success, and its call is marked failed.

_HIDDEN = re.compile(r"<(script|style|head)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_TITLE = re.compile(r"<title\b[^>]*>(.*?)</title\s*>", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")


def words_of(text: str | None, limit: int = 200) -> str:
    """A response's words, short: an HTML page (one that starts with a tag) as its title and text, never its markup
    or styles; any other body as it is. Whitespace collapsed, cut at `limit`."""
    text = str(text or "").strip()
    if text.startswith("<"):
        title = _TITLE.search(text)
        head = " ".join(title.group(1).split()) if title else ""
        body = " ".join(_TAG.sub(" ", _HIDDEN.sub(" ", text)).split())
        text = body if not head or body.startswith(head) else f"{head} {body}"
    words = " ".join(text.split())
    return words if len(words) <= limit else words[:limit - 1].rstrip() + "…"


def failure_of(status: int, text: str | None) -> str:
    """Why an HTTP call failed: its status and the response's words ("HTTP 405: Example Domain …")."""
    said = words_of(text)
    return f"HTTP {status}: {said}" if said else f"HTTP {status}"


CERTAIN = "It did not do what was asked: tell the person it failed, and never say it was sent or done."
MAYBE = ("It may or may not have gone through: tell the person you couldn't confirm it, and never say it was sent "
         "or done.")


def failed_line(tool: str, why: str, *, maybe_ran: bool = False) -> str:
    """What an agent is told of its call that failed: that it failed and why, and what it may say of it. `maybe_ran`:
    the request reached a tool that is not safe to repeat before it failed (a 5xx, a script's exit), so it may have
    had its effect."""
    return f"Tool '{tool}' FAILED: {why.rstrip('.')}. {MAYBE if maybe_ran else CERTAIN}"
