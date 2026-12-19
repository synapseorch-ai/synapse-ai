"""An OpenAPI import reads a spec given by its URL or Vault path, and what was made is held to an import (F1863).

`import_openapi` took the spec's text only. The step that makes one approved new thing has no way to fetch a URL, so
asked to import a spec by its URL it wrote a Python tool that fetches the spec, and the after-check counted any new
tool as the import. Now the import reads `spec` through the build's own reader (its host checked, its size capped),
and a write records what kind of tool it made, so a Python tool is never taken for an approved import.
"""
from __future__ import annotations

import json

from core.builder_tools import execute_builder_tool
from core.native_builder import own_api
from core.orchestration.run_writes import WRITES_KEY, record

SPEC = {
    "openapi": "3.0.0", "info": {"title": "Harbor Shop"}, "servers": [{"url": "https://shop.example.com"}],
    "paths": {"/products": {"get": {"operationId": "search_products"}},
              "/orders": {"post": {"operationId": "create_order"}}},
}
URL = "https://shop.example.com/openapi.json"


class _Server:
    agent_sessions: dict = {}


async def _call(args: dict) -> dict:
    return json.loads(await execute_builder_tool("import_openapi", args, _Server()))


async def test_a_spec_given_by_its_url_is_read_and_imported(monkeypatch):
    asked: list[str] = []

    async def spec_text(spec):
        asked.append(spec)
        return json.dumps(SPEC), ""

    monkeypatch.setattr(own_api, "spec_text", spec_text)
    got = await _call({"spec": URL})
    assert asked == [URL]
    assert got["status"] == "imported" and sorted(got["tool_names"]) == ["create_order", "search_products"], got


async def test_a_spec_that_cannot_be_read_is_said_and_nothing_is_made(monkeypatch):
    async def spec_text(spec):
        return None, "its spec could not be read: the host refused"

    monkeypatch.setattr(own_api, "spec_text", spec_text)
    assert await _call({"spec": URL}) == {"error": "Could not read the spec: its spec could not be read: the host "
                                                   "refused"}


async def test_spec_text_still_comes_first_and_no_spec_at_all_is_said(monkeypatch):
    async def spec_text(spec):
        raise AssertionError("the text was given: nothing is fetched")

    monkeypatch.setattr(own_api, "spec_text", spec_text)
    got = await _call({"spec_text": json.dumps(SPEC), "spec": URL})
    assert got["status"] == "imported", got
    assert await _call({}) == {"error": "Give the spec: its text as spec_text, or its https URL or Vault path as "
                                        "spec."}


def test_a_tool_write_says_whether_it_was_an_import_or_one_tool_of_a_type():
    state: dict = {}
    record(state, {"type": "resource_saved", "kind": "tool", "action": "created", "id": "grp_shop",
                   "name": "Harbor Shop", "resource": {"group": {}, "count": 2, "names": ["a", "b"]}})
    record(state, {"type": "resource_saved", "kind": "tool", "action": "created", "id": "fetch_spec",
                   "name": "fetch_spec", "resource": {"name": "fetch_spec", "tool_type": "python"}})
    assert [(w["name"], w.get("imported"), w.get("tool_type")) for w in state[WRITES_KEY]] == [
        ("Harbor Shop", 2, None), ("fetch_spec", None, "python")]
