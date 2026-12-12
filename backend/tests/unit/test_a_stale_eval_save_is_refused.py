"""A rubric or golden-set save from a copy of the Evals screen that is out of date is refused (F1845).

The Evals screen's save sends the whole rubric (its criteria, scale, floor, drop, runs to compare with and judge) or
the whole golden set (its workflow and every case). A second tab, or an editor left open while someone else saved,
holds what was true when it was read, so its save put back every criterion, case or threshold changed since, and
nothing said so.

Each rubric and set is read with an `etag` (a hash of what the save writes, as stored) beside the document, and every
write answers with the new one. The editor sends the etag it read as `If-Match`; one that is not the stored etag is 409
`{"message", "version"}` and writes nothing. A save that sends none (Synapse AI's tools, MCP, a script) is as before.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parents[3] / "frontend" / "src"
SCREEN = FRONTEND / "components" / "settings" / "EvalsScreen.tsx"

KINDS = {
    "rubric": {
        "path": "/api/rubrics",
        "noun": "rubric",
        "body": {"name": "Harbor & Pine answers", "criteria": [{"name": "Grounded", "guidance": "Says where it read it."}]},
        # What the first tab changes: what the second tab's save would put back.
        "change": {"criteria": [{"name": "Grounded", "guidance": "Says where it read it."},
                                {"name": "Polite", "guidance": "Thanks the customer."}]},
        "changed": lambda doc: [c["name"] for c in doc["criteria"]] == ["Grounded", "Polite"],
    },
    "golden-set": {
        "path": "/api/evals/suites",
        "noun": "golden set",
        "body": {"name": "Harbor & Pine orders", "orchestration_id": "orch_harbor",
                 "cases": [{"input": "Where is order 1042?"}]},
        "change": {"cases": [{"input": "Where is order 1042?"}, {"input": "Can I change the delivery address?"}]},
        "changed": lambda doc: [c["input"] for c in doc["cases"]] == [
            "Where is order 1042?", "Can I change the delivery address?"],
    },
}


@pytest.fixture(params=list(KINDS))
def kind(request) -> dict:
    return KINDS[request.param]


def _read(etag: str | None) -> dict:
    """The header the editor sends for the copy it read (a copy read before etags still says it read one)."""
    return {"If-Match": f'"{etag or "unread"}"'}


def _body(doc: dict, **changes) -> dict:
    """What the editor's save sends: the copy it holds, with `changes` over it."""
    return {**doc, **changes}


async def _made(client, kind: dict) -> dict:
    response = await client.post(kind["path"], json=kind["body"])
    assert response.status_code == 200, response.text
    return response.json()


async def _listed(client, kind: dict, doc_id: str) -> dict:
    rows = (await client.get(kind["path"])).json()
    return next(r for r in rows if r["id"] == doc_id)


async def test_a_read_and_every_write_carry_the_etag(client, kind):
    made = await _made(client, kind)
    assert isinstance(made.get("etag"), str) and len(made["etag"]) == 16
    page = await _listed(client, kind, made["id"])
    assert page["etag"] == made["etag"]

    saved = await client.put(f"{kind['path']}/{made['id']}", json=_body(page, **kind["change"]),
                             headers=_read(page.get("etag")))
    assert saved.status_code == 200, saved.text
    assert saved.json()["etag"] != page["etag"]
    assert (await _listed(client, kind, made["id"]))["etag"] == saved.json()["etag"]


async def test_a_stale_save_is_refused_and_what_was_saved_since_stays(client, kind):
    made = await _made(client, kind)
    page = await _listed(client, kind, made["id"])

    # One tab changes the criteria (or the cases).
    first = await client.put(f"{kind['path']}/{made['id']}", json=_body(page, **kind["change"]),
                             headers=_read(page.get("etag")))
    assert first.status_code == 200, first.text

    # The other, read before that, renames it: it would send the old criteria (or cases) back.
    stale = await client.put(f"{kind['path']}/{made['id']}", json=_body(page, name="Renamed in an old tab"),
                             headers=_read(page.get("etag")))
    assert stale.status_code == 409, stale.text
    detail = stale.json()["detail"]
    assert detail["version"] == first.json()["etag"]
    assert detail["message"] == (f"This {kind['noun']} was changed since you read it, so nothing was saved. "
                                 "Read it again, then make your change.")

    now = await _listed(client, kind, made["id"])
    assert kind["changed"](now) and now["name"] == kind["body"]["name"]
    assert now["etag"] == first.json()["etag"]
    if kind["noun"] == "rubric":
        # The scoring version is the first tab's: the refused save minted none.
        assert now["version"] == first.json()["version"] == 2


async def test_a_save_that_names_no_etag_is_as_before(client, kind):
    """Synapse AI's tools, MCP and scripts send no `If-Match`: their saves are written as they always were."""
    made = await _made(client, kind)
    saved = await client.put(f"{kind['path']}/{made['id']}", json=_body(made, name="Renamed by a script"))
    assert saved.status_code == 200, saved.text
    assert (await _listed(client, kind, made["id"]))["name"] == "Renamed by a script"


async def test_a_save_that_changed_nothing_leaves_the_etag_as_it_was(client, kind):
    """The etag is of what the save writes, not of the timestamps or a rubric's scoring version."""
    made = await _made(client, kind)
    again = await client.put(f"{kind['path']}/{made['id']}", json=_body(made), headers=_read(made["etag"]))
    assert again.status_code == 200, again.text
    assert again.json()["etag"] == made["etag"]


async def test_two_saves_naming_one_etag_at_once_write_one(client, kind):
    """The check and the write are one step: two saves from the same copy can't both pass it."""
    made = await _made(client, kind)
    path = f"{kind['path']}/{made['id']}"
    first, second = await asyncio.gather(
        client.put(path, json=_body(made, name="From one tab"), headers=_read(made["etag"])),
        client.put(path, json=_body(made, name="From another tab"), headers=_read(made["etag"])),
    )
    assert sorted([first.status_code, second.status_code]) == [200, 409], (first.text, second.text)
    won = first if first.status_code == 200 else second
    assert (await _listed(client, kind, made["id"]))["name"] == won.json()["name"]


async def test_a_save_of_one_deleted_since_is_not_made_again(client, kind):
    made = await _made(client, kind)
    assert (await client.delete(f"{kind['path']}/{made['id']}")).status_code == 200
    gone = await client.put(f"{kind['path']}/{made['id']}", json=_body(made, name="Too late"),
                            headers=_read(made["etag"]))
    assert gone.status_code == 404, gone.text
    assert all(r["id"] != made["id"] for r in (await client.get(kind["path"])).json())


async def test_the_etag_rides_beside_the_document_never_in_it(client, kind):
    """The judge reads the stored rubric as its prompt, and a set's run copies the stored set: neither holds the etag,
    not even when a save sends one back in its body."""
    from core.evals import store as evals_store

    made = await _made(client, kind)
    saved = await client.put(f"{kind['path']}/{made['id']}", json=_body(made, name="Sent with its etag"),
                             headers=_read(made["etag"]))
    assert saved.status_code == 200, saved.text
    stored = await (evals_store.get_rubric if kind["noun"] == "rubric" else evals_store.get_suite)(made["id"])
    assert stored is not None and "etag" not in stored


def test_the_etag_is_of_every_field_the_save_writes():
    """A field added to a save but not to its etag would be put back by a stale save, unrefused."""
    from core.evals import service
    from core.routes.evals import RubricIn, SuiteIn

    assert set(service.RUBRIC_SAVED) == set(RubricIn.model_fields)
    assert set(service.SUITE_SAVED) == set(SuiteIn.model_fields)


def test_a_whole_number_reads_the_same_etag_however_it_was_stored():
    """Postgres keeps a JSON number as a number: `1e+23` written comes back as the integer its decimal says, and `1.0`
    as `1.0`. A save hashes what it wrote and a read what is stored, so both must give one etag, or the editor's next
    save is refused for nothing."""
    from core.evals import service

    rubric = {"name": "Harbor & Pine answers", "criteria": [{"name": "Grounded", "weight": 1.0}],
              "scale": {"min": 0.0, "max": 10.0}, "floor": 6.0, "drop": 1.5, "baseline_runs": 10}
    stored = {**rubric, "criteria": [{"name": "Grounded", "weight": 1}], "scale": {"min": 0, "max": 10}, "floor": 6}
    assert service.rubric_etag(rubric) == service.rubric_etag(stored)
    # 1e23's binary value is 99999999999999991611392: the stored number is the decimal that was written.
    assert service.rubric_etag({**rubric, "floor": 1e23}) == service.rubric_etag({**rubric, "floor": 10**23})
    assert service.rubric_etag(rubric) != service.rubric_etag({**rubric, "drop": 2.5})


def test_the_screen_names_the_copy_it_read_and_takes_one_save_at_a_time():
    """Each editor sends the etag it opened on (moved only by its own saves and by Cancel, which makes the draft again
    from the copy shown; never by the set poll's reads) and takes one save at a time. A refusal for being out of date
    keeps the draft on screen; "Load the saved copy" reads again and reopens the editor on what is stored
    (`ui-smoke evalsrefused` holds it in a browser). The screen shows a list read only if no read started after it has
    been shown."""
    src = SCREEN.read_text()
    rubric = src[src.index("async function saveRubric()"):src.index("async function removeRubric()")]
    suite = src[src.index("async function save()"):src.index("async function propose(")]
    for save in (rubric, suite):
        assert "ifMatch(read.current)" in save
        assert re.search(r"if \(saving\.current\) return;\s*saving\.current = true;", save)
        assert re.search(r"finally \{[^}]*saving\.current = false", save)
        assert re.search(r"isStaleSave\(res\.status, detail\)\) \{\s*setRefused\(true\);\s*return;", save)
        assert re.search(r"read\.current = saved\??\.etag;", save)
    # Set only where an editor opens, by its own save and by Cancel with the draft: no list read ever moves it.
    assert len(re.findall(r"read\.current = ", src)) == 4
    assert len(re.findall(r"read\.current = (rubric|suite)\?\.etag;\s*setDraft\(fresh\(\)\);", src)) == 2
    assert len(re.findall(r"const read = useRef\((rubric|suite)\?\.etag\);", src)) == 2
    # Cancel waits while a save is out: made again mid-save, the draft would be the copy from before the save while the
    # editor named the one it made (`ui-smoke evalscancelwaits` holds it in a browser).
    assert len(re.findall(r'<Button variant="ghost" disabled=\{busy\}', src)) == 2
    assert len(re.findall(r"const reopen = \(\) => \{\s*if \(saving\.current\) return;", src)) == 2
    # "Load the saved copy" reopens the open editor on what is stored.
    assert re.search(r"key=\{openRubric \? `\$\{openRubric\.id\}:\$\{openRubric\.version\}:\$\{reseed\}`", src)
    assert re.search(r"key=\{openSuite \? `\$\{openSuite\.id\}:\$\{reseed\}`", src)
    # Every list read goes through the newest-read check.
    assert src.count("Reads.start()") == src.count("Reads.keep(") >= 3
