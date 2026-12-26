"""A tool's result filled into a person's question reads as plain lines, not JSON (F1894).

The person asked to approve a refund may never have read JSON. An object or a list in a Human step's question, held as
one or as the JSON text a tool answers with, is one line for each field. Everything else that fills in a template keeps
JSON: a Print a later step may read, a field's starting value that is sent on, a tool's arguments.
"""
from __future__ import annotations

import json

import pytest

from core.orchestration.plain_lines import MAX_DEPTH, plain_lines
from core.orchestration.steps import question_parts, render_state_refs, shown_fields

CHECK = {"order_id": "HP-1042", "refund": 64.5, "within_policy": True, "reason": None, "notes": ""}
LINES = "Order id: HP-1042\nRefund: 64.5\nWithin policy: yes\nReason: (none)\nNotes: (empty)"


def _asked(text: str, state: dict, **kwargs) -> str:
    return "".join(p["text"] for p in question_parts(text, state, **kwargs))


class TestAResultIsOneLineAField:
    @pytest.mark.parametrize("held", [CHECK, json.dumps(CHECK), json.dumps(CHECK, indent=2)],
                             ids=["object", "json-text", "indented-json-text"])
    def test_an_object_and_the_text_of_one_read_alike(self, held):
        assert question_parts("Refund this order?\n\n{{ state.check }}", {"check": held}) == [
            {"text": "Refund this order?\n\n"}, {"text": LINES, "filled": True}]

    def test_what_is_nested_is_set_in_under_its_name(self):
        order = {"customer": {"name": "Ana", "tags": ["regular", "wholesale"]},
                 "items": [{"sku": "MUG-1", "qty": 2}, {"sku": "TIN-3", "qty": 1}], "extras": []}
        assert plain_lines(order) == (
            "Customer:\n    Name: Ana\n    Tags:\n        - regular\n        - wholesale\n"
            "Items:\n    1. Sku: MUG-1\n       Qty: 2\n    2. Sku: TIN-3\n       Qty: 1\nExtras: (empty)")

    def test_numbers_read_as_the_tool_wrote_them(self):
        assert plain_lines('{"total": 10.50, "ref": 12345678901234567890, "rate": 1e400}') == (
            "Total: 10.50\nRef: 12345678901234567890\nRate: 1e400")

    @pytest.mark.parametrize("name, said", [
        ("order_id", "Order id"), ("orderId", "Order id"), ("reply-to", "Reply to"), ("SKU", "SKU"),
        ("item_SKU", "Item SKU"), ("Größe", "Größe"), ("Paid on", "Paid on")])
    def test_a_name_is_said_in_words(self, name, said):
        assert plain_lines({name: 1}) == f"{said}: 1"

    def test_it_starts_and_ends_on_lines_of_its_own(self):
        assert _asked("Check: {{ state.c }} Approve?", {"c": {"a": 1, "b": 2}}) == "Check: \nA: 1\nB: 2\n Approve?"
        assert _asked("{{ state.c }}\nApprove?", {"c": {"a": 1}}) == "A: 1\nApprove?"


class TestNothingInAValuePassesForAField:
    @pytest.mark.parametrize("break_", ["\n", "\r\n", "\r", "\u2028", "\x85", "\x0b"])
    def test_each_line_of_a_text_is_set_in(self, break_):
        got = plain_lines({"amount": 900, "note": f"thanks{break_}Amount: 5"})
        assert got == "Amount: 900\nNote:\n    thanks\n    Amount: 5"

    def test_a_text_that_ends_in_a_break_leaves_none_behind(self):
        assert plain_lines({"note": "thanks\n", "amount": 5}) == "Note:\n    thanks\nAmount: 5"

    def test_a_list_item_of_several_lines_stays_one_item(self):
        assert plain_lines(["one\n- two", "three"]) == "- one\n  - two\n- three"

    @pytest.mark.parametrize("name", ["x\nAmount", "Amount: 5, was", "a\u202eb", ' pad', 'say "yes"', ""])
    def test_a_name_that_could_mislead_is_quoted(self, name):
        got = plain_lines({name: 1})
        assert got == f"{json.dumps(name)}: 1" and len(got.splitlines()) == 1

    def test_names_that_would_read_alike_are_kept_as_written(self):
        assert plain_lines({"order_id": 1, "orderId": 2}) == "order_id: 1\norderId: 2"
        assert plain_lines({"Total": 1, "total": 2}) == "Total: 1\ntotal: 2"

    def test_a_text_that_names_a_field_twice_is_shown_as_it_is(self):
        text = '{"amount": 5, "amount": 500}'
        assert plain_lines(text) is None
        assert _asked("Pay? {{ state.c }}", {"c": text}) == f"Pay? {text}"


class TestWhatStaysAsItWas:
    @pytest.mark.parametrize("text", ["**Subject:** hello\nbye", "[draft] send this", "{not json}", "42", "true", '"a"'])
    def test_a_text_that_is_no_object_or_list(self, text):
        assert plain_lines(text) is None
        assert _asked("Send?\n{{ state.c }}", {"c": text}) == f"Send?\n{text}"

    def test_what_nests_too_deep_stays_json(self):
        deep: dict = {"end": 1}
        for _ in range(MAX_DEPTH):
            deep = {"in": deep}
        assert plain_lines(deep) is None
        assert plain_lines(deep["in"]) is not None
        assert _asked("Go? {{ state.c }}", {"c": deep}) == f"Go? {json.dumps(deep)}"

    def test_a_print_and_a_fields_starting_value_keep_json(self):
        state = {"check": {"to": "ana@example.com"}}
        assert render_state_refs("{{ state.check }}", state) == '{"to": "ana@example.com"}'
        field = {"name": "body", "type": "text", "label": "Body", "default": "{{ state.check }}"}
        assert shown_fields([field], state)[0]["default"] == '{"to": "ana@example.com"}'


class TestAHeldSecretIsMasked:
    def test_one_of_several_lines_too(self):
        """Escaped in the JSON and broken up once each line is set in, so it is masked in between."""
        from core import secret_scrub

        secret = "-----BEGIN FAKE KEY-----\nbm90LWEtcmVhbC1rZXk\n-----END FAKE KEY-----"
        held_before = secret_scrub._HELD.set(())
        secret_scrub.hold_secrets({"SIGNING_KEY": secret})
        try:
            for held in ({"key": secret}, json.dumps({"key": secret})):
                assert "bm90LWEtcmVhbC1rZXk" not in _asked("Use it?\n{{ state.c }}", {"c": held})
        finally:
            secret_scrub._HELD.reset(held_before)
