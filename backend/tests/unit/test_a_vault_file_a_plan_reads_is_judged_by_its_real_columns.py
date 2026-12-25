"""A plan that reads a Vault file the workspace has is judged by that file's real columns, and the planner is given
them (F1878).

Code that reads a file's rows by columns the file doesn't have fails the read on every row. Inside a
`try … except Exception: continue` that failure stops nothing: every row is passed over and every run quietly does
nothing. The practice run (F1619) couldn't see it when a Tool step read the file (`vault_read`), as it held no value for
that step's answer; and a read the code catches, or one behind a check that made-up values never pass, is never seen
failing at all.

Now:
- a Tool step that reads a Vault file the workspace has answers, in the practice, with the file's own shape (its
  columns or keys, rows made up), as a Transform's `read_vault` already does;
- a read of a column or key the file lacks goes back to the planner naming the file's real columns, whether the code
  stops on it, catches it, or only reaches it on values made-up rows never have;
- the planner is given the real columns of each Vault file the request names, before it plans.
Only names leave the file: never a row's values.

Near misses stay quiet: code that reads only the file's own columns, a `.get` that says its default, a dict the code
builds itself, a key only some of a JSON file's items have, columns the code names itself, a plain text file, and a
file the workspace doesn't have.

Code here runs on this computer for the test (`_Here`); the product runs it only where no network is promised.
"""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from core.native_builder import build_plan, practice_run

INVOICES = ("invoice,client,email,total,issued,status\n"
            "INV-7,Harbor & Pine,billing@example.com,420.00,2031-03-04,open\n"
            "INV-8,Harbor & Pine,billing@example.com,95.50,2031-03-09,paid\n")
CLIENTS = json.dumps([{"name": "Harbor & Pine", "email": "office@example.com"},
                      {"name": "Lantern Bakery", "email": "hello@example.com", "phone": "555-0100"}])
NOTES = "Call the office on Mondays.\nInvoices go out on the 4th.\n"
#: Files whose first row or keys are data, not names: a CSV with no header row, and JSON keyed by its own values.
NO_HEADER = "1001,Ann Lee,ann@example.com,2031-01-02\n1002,Bo Chan,bo@example.com,2031-01-05\n"
PLACES = "Ann Lee,Chennai\nBo Chan,Madurai\n"
PLANS = json.dumps({"ann@example.com": {"plan": "gold"}, "bo@example.com": {"plan": "silver"}})
FILES = {"invoices.csv": INVOICES, "clients.json": CLIENTS, "notes.txt": NOTES, "people.csv": NO_HEADER,
         "places.csv": PLACES, "plans.json": PLANS}
#: What those files hold that is data: never said, never in the code that runs.
DATA = ("1001", "Ann Lee", "ann@example.com", "2031-01-02", "Bo Chan", "bo@example.com", "Chennai", "Madurai",
        "gold", "silver")
#: The rows' own values: what never leaves the file, in what goes back, on the card or in the code that runs.
VALUES = ("INV-7", "INV-8", "Harbor & Pine", "billing@example.com", "420.00", "2031-03-04", "Lantern Bakery",
          "office@example.com", "555-0100", "Mondays")

WS = build_plan.Workspace(tools=[{"name": "vault_read", "does": "Read a file from the vault by its path."},
                                 {"name": "send_note", "does": "Sends a note"}])


def _read(path: str = "invoices.csv") -> dict:
    return {"id": "read_file", "type": "tool", "name": "Read the file", "does": f"Reads {path}",
            "tool": "vault_read", "config": {"tool_arguments": {"path": path}}, "next": "due"}


def _code(code: str, sid: str = "due", nxt: str = "end") -> dict:
    return {"id": sid, "type": "transform", "name": "Find what is due", "does": "Finds the invoices due",
            "config": {"transform_code": code}, "next": nxt}


def _plan(*steps: dict) -> dict:
    return {"kind": "create", "title": "Invoice reminders", "summary": "A reminder for each open invoice.",
            "steps": list(steps)}


#: The Tool step's answer, as the engine holds it: the tool's JSON as text, or parsed where the plan declares it.
ROWS = ("import csv, io, json\n"
        "raw = state.read_file\n"
        "content = (raw if isinstance(raw, dict) else json.loads(raw))['content']\n"
        "rows = list(csv.DictReader(io.StringIO(content)))\n")


class _Here:
    """Runs a practice's code on this computer, as a test may: the product never runs it where no network is
    promised. Keeps each script it was given."""

    def __init__(self):
        self.calls = 0
        self.codes: list[str] = []

    async def run(self, request):
        from core.execution import HostRunner, Network

        self.calls += 1
        self.codes.append(request.code)
        return await HostRunner().run(dataclasses.replace(request, network=Network.INTERNET))


@pytest.fixture
def here(monkeypatch):
    async def file_text(path):
        return FILES.get(path)

    monkeypatch.setattr(build_plan, "_vault_shape_text", file_text)
    runner = _Here()
    practice_run.set_runner(runner)
    yield runner
    practice_run.set_runner(practice_run.OFF)


async def _found(plan: dict):
    return await build_plan.examine(plan, None, ws=WS, state={"user_message": "x"})


def _no_values(found, here: _Here) -> None:
    said = [*found.practice, *found.notes]
    assert not [v for v in VALUES if any(v in line for line in said)], said
    assert not [v for v in VALUES if any(v in code for code in here.codes)]


class TestAGuessedColumnGoesBack:
    async def test_a_tool_step_reading_a_vault_file_is_practised_with_its_real_columns(self, here):
        code = ROWS + "result = [r['invoice_number'] for r in rows if r['status'] == 'open']"
        found = await _found(_plan(_read(), _code(code)))
        assert any(p.startswith("step due:") and "`invoice_number`" in p and "invoices.csv" in p
                   and "`invoice`" in p and "`issued`" in p for p in found.practice), found.practice
        assert not found.errors
        _no_values(found, here)

    async def test_a_guessed_column_read_inside_a_try_that_swallows_the_error_still_goes_back(self, here):
        code = ROWS + ("due = []\n"
                       "for r in rows:\n"
                       "    try:\n"
                       "        due.append({'invoice': r['invoice'], 'sent': r['issued_date']})\n"
                       "    except Exception:\n"
                       "        continue\n"
                       "result = due")
        found = await _found(_plan(_read(), _code(code)))
        assert any(p.startswith("step due:") and "`issued_date`" in p and "`issued`" in p
                   for p in found.practice), found.practice
        _no_values(found, here)

    async def test_a_guessed_column_behind_a_check_made_up_rows_never_pass_still_goes_back(self, here):
        # Made-up rows never say "open", so the read below never runs here: it is found in the code itself.
        code = ROWS + ("due = []\n"
                       "for r in rows:\n"
                       "    try:\n"
                       "        if r['status'].strip().lower() != 'open':\n"
                       "            continue\n"
                       "        due.append({'to': r['client_email'], 'sent': r['issued']})\n"
                       "    except Exception:\n"
                       "        continue\n"
                       "result = due")
        found = await _found(_plan(_read(), _code(code)))
        assert any(p.startswith("step due:") and "`client_email`" in p and "`email`" in p
                   for p in found.practice), found.practice
        assert not any("`status`" in p.split("its columns are")[0] for p in found.practice), found.practice

    async def test_read_vault_code_that_swallows_a_guessed_column_goes_back(self, here):
        code = ("import csv, io\n"
                "due = []\n"
                "for r in csv.DictReader(io.StringIO(read_vault('invoices.csv'))):\n"
                "    try:\n"
                "        due.append(float(r['amount']))\n"
                "    except (KeyError, ValueError):\n"
                "        pass\n"
                "result = due")
        found = await _found(_plan(_code(code)))
        assert any(p.startswith("step due:") and "`amount`" in p and "`total`" in p
                   for p in found.practice), found.practice
        _no_values(found, here)

    async def test_a_json_files_key_read_inside_a_try_goes_back_with_its_keys(self, here):
        code = ("import json\n"
                "out = []\n"
                "for c in json.loads(read_vault('clients.json')):\n"
                "    try:\n"
                "        out.append(c['email_address'])\n"
                "    except KeyError:\n"
                "        continue\n"
                "result = out")
        found = await _found(_plan(_code(code)))
        assert any(p.startswith("step due:") and "`email_address`" in p and "clients.json" in p and "`email`" in p
                   for p in found.practice), found.practice
        _no_values(found, here)

    async def test_a_row_passed_on_to_a_later_step_is_still_judged_by_the_files_columns(self, here):
        each = {"id": "each", "type": "loop", "name": "Each invoice", "does": "Goes through each invoice",
                "loop_over": "state.due", "body": ["one"], "next": "end"}
        one = _code("try:\n    result = state.loop_item['due_on']\nexcept KeyError:\n    result = None",
                    sid="one")
        found = await _found(_plan(_read(), _code(ROWS + "result = rows", nxt="each"), each, one))
        assert any(p.startswith("step one:") and "`due_on`" in p and "`issued`" in p
                   for p in found.practice), found.practice


class TestNearMissesStayQuiet:
    @pytest.mark.parametrize("code", [
        # Only the file's own columns, a date made-up values can't be read as caught: a value, not a column.
        ROWS + ("import datetime\ndue = []\nfor r in rows:\n    try:\n"
                "        if r['status'] != 'open':\n            continue\n"
                "        due.append((r['invoice'], datetime.date.fromisoformat(r['issued'])))\n"
                "    except Exception:\n        continue\nresult = due"),
        # A read that says what it does when a column is absent.
        ROWS + "result = [r.get('notes', '') for r in rows]",
        # A dict the code builds itself, its keys added as it goes.
        ROWS + ("totals = {}\nfor r in rows:\n    try:\n        totals[r['client']] += 1\n"
                "    except KeyError:\n        totals[r['client']] = 1\nresult = totals"),
        # A field the code adds to each row before reading it.
        ROWS + "for r in rows:\n    r['label'] = r['invoice'].upper()\nresult = [r['label'] for r in rows]",
        # Columns the code names itself.
        ("import csv, io, json\nraw = state.read_file\ncontent = (raw if isinstance(raw, dict) else "
         "json.loads(raw))['content']\nrows = csv.DictReader(io.StringIO(content), fieldnames=['a', 'b', 'c', 'd', "
         "'e', 'f'])\nresult = [r['a'] for r in rows]"),
    ])
    async def test_code_reading_only_what_the_rows_have_says_nothing(self, here, code):
        found = await _found(_plan(_read(), _code(code)))
        assert found.practice == [], found.practice
        assert not [n for n in found.notes if "column" in n], found.notes

    async def test_a_key_only_some_of_a_json_files_items_have_says_nothing(self, here):
        code = ("import json\nphones = []\nfor c in json.loads(read_vault('clients.json')):\n    try:\n"
                "        phones.append(c['phone'])\n    except KeyError:\n        continue\nresult = phones")
        found = await _found(_plan(_code(code)))
        assert found.practice == [], found.practice

    async def test_a_plain_text_file_is_not_judged_by_columns(self, here):
        code = ("import csv, io, json\nraw = state.read_file\ncontent = (raw if isinstance(raw, dict) else "
                "json.loads(raw))['content']\nresult = [r['date'] for r in csv.DictReader(io.StringIO(content))]")
        found = await _found(_plan(_read("notes.txt"), _code(code)))
        assert found.practice == [] and here.calls == 0, found.practice

    async def test_a_file_the_workspace_doesnt_have_is_practised_as_before(self, here):
        found = await _found(_plan(_read("missing.csv"), _code(ROWS + "result = [r['x'] for r in rows]")))
        assert found.practice == [] and here.calls == 0, found.practice


class TestAFileWhoseNamesMayBeDataSaysNone:
    """A file's first row is its column names only where none of it looks like data and some of it is a common
    column word; an object keyed by its own values gives none of its keys. Where a file gives no names, nothing says
    any, and its Tool step is practised as before: a made-up answer, so it can't send a plan back either."""

    @pytest.mark.parametrize("path,text", [
        ("people.csv", NO_HEADER),
        ("places.csv", PLACES),
        ("colours.csv", "fit,drop,hem\nslim,long,raw\n"),
        ("orders.csv", "Acme,active,Order from Ann\nBolt,closed,Order from Bo\n"),
        ("twice.csv", "name,name,status\na,b,c\n"),
        ("gap.csv", "name,,status\na,b,c\n"),
        ("long.csv", "name,What the customer told us when they first called about the job\na,b\n"),
    ])
    def test_a_first_row_that_may_be_data_gives_no_columns(self, path, text):
        assert practice_run.names_of(path, text) is None

    @pytest.mark.parametrize("text", [PLANS, json.dumps({"ann": {"plan": "gold"}, "bo": {"plan": "silver"}})])
    def test_an_object_keyed_by_its_values_gives_none_of_its_keys_and_its_values_are_still_read(self, text):
        assert practice_run.names_of("plans.json", text) == {"keys": ["plan"]}

    @pytest.mark.parametrize("text, names", [
        ({"Riya": 12, "Bo": 9}, None),
        ({"Riya": {"plan": "gold"}}, {"keys": ["plan"]}),
        ({"Riya": {"plan": "gold", "city": "Madurai"}, "Bo": {"plan": "silver"}}, {"keys": ["plan", "city"]}),
        ([{"Riya": 3}, {"Bo": 4}], None),
    ])
    def test_one_word_keys_with_no_sign_of_being_names_are_data(self, text, names):
        """A person's first name is written just as a key is: only common names of fields are taken for names."""
        made = str(practice_run._file_shape("people.json", json.dumps(text)))
        assert practice_run.names_of("people.json", json.dumps(text)) == names
        assert "Riya" not in made and "Bo" not in made

    @pytest.mark.parametrize("path,text,names", [
        ("quotes.csv", "quote,customer,email,quoted,price,sent,status\nQ-1,A,a@example.com,x,$1,2031-01-01,open\n",
         {"columns": ["quote", "customer", "email", "quoted", "price", "sent", "status"]}),
        ("orders.csv", "Order ID,Customer Name,Total\n7,A,3\n", {"columns": ["Order ID", "Customer Name", "Total"]}),
        ("bom.csv", "\ufeffid,name\n1,A\n", {"columns": ["id", "name"]}),
        ("cities.json", json.dumps([{"id": 1, "city": "x"}]), {"keys": ["id", "city"]}),
        ("items.json", json.dumps({"items": [{"sku": "a", "qty": 2}]}), {"keys": ["items", "sku", "qty"]}),
    ])
    def test_a_real_header_and_real_keys_still_give_their_names(self, path, text, names):
        assert practice_run.names_of(path, text) == names

    @pytest.mark.parametrize("path", ["people.csv", "places.csv"])
    async def test_a_tool_step_reading_a_file_with_no_header_is_practised_as_before(self, here, path):
        found = await _found(_plan(_read(path), _code(ROWS + "result = [r['x'] for r in rows]")))
        assert found.practice == [] and here.calls == 0, found.practice
        said = json.dumps([found.practice, found.notes])
        assert not [d for d in DATA if d in said], said

    async def test_read_vault_of_a_file_with_no_header_puts_none_of_it_in_the_code_or_what_is_said(self, here):
        code = "import csv, io\nresult = [r['x'] for r in csv.DictReader(io.StringIO(read_vault('people.csv')))]"
        found = await _found(_plan(_code(code)))
        said = json.dumps([found.practice, found.notes, here.codes])
        assert not [d for d in DATA if d in said], said

    async def test_values_read_under_data_keys_are_judged_and_the_keys_never_said(self, here):
        code = ("import json\nout = []\nfor who, row in json.loads(read_vault('plans.json')).items():\n    try:\n"
                "        out.append(row['tier'])\n    except KeyError:\n        continue\nresult = out")
        found = await _found(_plan(_code(code)))
        assert any("`tier`" in p and "`plan`" in p for p in found.practice), found.practice
        said = json.dumps([found.practice, found.notes, here.codes])
        assert not [d for d in DATA if d in said], said


# ── the planner, before it plans ──────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def vault(tmp_path):
    from core.storage import LocalBlobStore, get_blob_store, set_blob_store

    before = get_blob_store()
    set_blob_store(LocalBlobStore(tmp_path))
    from core.vault_backend import get_vault

    root = get_vault().root
    root.mkdir(parents=True, exist_ok=True)
    for name, text in FILES.items():
        (Path(root) / name).write_text(text, encoding="utf-8")
    yield root
    set_blob_store(before)


async def _pack(monkeypatch, message: str) -> dict:
    state = {"user_message": message}
    monkeypatch.setattr(build_plan, "_state", lambda: state)
    return await build_plan.read_plan_context({}, type("S", (), {"agent_sessions": {}, "tool_router": {}})(), [])


class TestThePlannerIsGivenTheRealColumns:
    async def test_a_vault_file_the_request_names_reaches_the_planner_by_its_columns(self, vault, monkeypatch):
        pack = await _pack(monkeypatch, "Each weekday, remind each client of the open invoices in invoices.csv, "
                                        "and use clients.json for their emails")
        files = {f["path"]: f for f in pack["vault_files"]["files"]}
        assert files["invoices.csv"]["columns"] == ["invoice", "client", "email", "total", "issued", "status"]
        assert set(files["clients.json"]["keys"]) == {"name", "email", "phone"}
        assert "by these names" in pack["vault_files"]["are"]
        said = json.dumps(pack["vault_files"])
        assert not [v for v in VALUES if v in said], said

    async def test_an_object_keyed_by_data_reaches_the_planner_by_its_values_keys_only(self, vault, monkeypatch):
        pack = await _pack(monkeypatch, "Each month, read plans.json and send each customer their plan")
        assert pack["vault_files"]["files"] == [{"path": "plans.json", "keys": ["plan"]}]

    @pytest.mark.parametrize("message", [
        "Each weekday, remind each client of their open invoices",
        "Each weekday, remind each client of the open invoices in overdue.csv",
        "Each weekday, read notes.txt and send me a note",
        "Each weekday, email each person in people.csv",
        "Each weekday, read places.csv and send me a note",
    ])
    async def test_no_file_named_a_missing_one_or_a_plain_text_one_gives_none(self, vault, monkeypatch, message):
        assert "vault_files" not in await _pack(monkeypatch, message)
