"""A short business id after a bare "key" is no credential; a key after any credential label still is (F1766).

The labelled-value shape reads a value after a credential label ("API key is X", "token: X") as a credential when it
mixes letters and digits and runs 8+ characters. "key" is one of its labels, and it is also the everyday word for an
id: "Order key: HP-20511" was refused on a board card and in a team's brief, so the lead's task never reached the board.

Now, after a bare "key" only, a value that is wholly a short business id is let through: 2 to 6 letters, an optional
"-" or "_", 3 to 12 digits, and optionally one more "-" group of 1 to 6 letters or digits. Anything else after "key"
is still a credential, and so is any value after "API key", "secret key", "private key", "signing key", "token",
"secret" or "credential", id-shaped or not. Lookalike dashes and spaces are folded first, as for every shape.

Every key-like value below is assembled at run time: a literal one in a source file trips secret scanners.
"""
from __future__ import annotations

import pytest

from core.secret_scrub import CREDENTIAL_MARK, holds_credential, scrub_credentials
from core.store import boards as store
from tests.unit.test_boards_engine import PERSON, _shared, _store_ready  # noqa: F401 — fixtures

SHORT_SECRET = "Ab3k" + "Q9zx" + "7Lm2"
RANDOM = "8f3k" + "2j9d" + "4h"
OPENAI_LIKE = "sk-" + "proj-" + "Zq8Lk2Vt7Pm4Rx9Wn3Bc6Hd1Jf5Gs0Ty2Ua8Ke4"
ORDER = "HP-20511"


@pytest.mark.parametrize("text", [
    "Order key: HP-20511",
    "key: HP-20511",
    "Key: INV-10477 (the March invoice)",
    "order key = PO-88213-B",
    "card key: ORD_2026",
    "the key is HP-20511",
    "Order key: HP-20511 — chase the courier before the client's 11:00 meeting.",
    "Chase the courier. Order key: HP-20511.",
    "lookup key - INV10477, then the next one",
    "Key: INV1047 (the March invoice)",
    "key: AB-1234",
])
def test_a_short_business_id_after_key_is_let_through(text):
    assert not holds_credential(text), text
    assert scrub_credentials(text) == (text, 0)


@pytest.mark.parametrize("text", [
    "Order key : HP‑20511",
    "order key = PO‑88213‑B",
    "key: HP–20511 (meeting at 11)",
])
def test_an_id_written_with_lookalikes_is_let_through_too(text):
    assert not holds_credential(text), text


@pytest.mark.parametrize("text", [
    f"key: {RANDOM}",
    f"key: {SHORT_SECRET}",
    f"key = {OPENAI_LIKE}",
    "key: HP-20511-" + "x9Fk2" + "LmQp7",
    "key: HP-20511." + "5xQ" + "k9",
    "key: HP-20511/" + "a8Kd",
    "key: HP-20511" + "abc" + "def9",
])
def test_any_other_value_after_key_is_still_a_credential(text):
    assert holds_credential(text), text
    masked, found = scrub_credentials(text)
    assert found >= 1 and CREDENTIAL_MARK in masked


@pytest.mark.parametrize("text", [
    "key: ABCDEFG-12345",       # 7 letters
    "key: ABCDEF-12",           # 2 digits
    "key: HP-2051100000001",    # 13 digits
    "key: PO-88213-ABCDEFG",    # a second dash group of 7
    "key: HP--20511",           # two dashes
])
def test_a_value_one_step_outside_the_id_shape_is_still_a_credential(text):
    assert holds_credential(text), text


@pytest.mark.parametrize("label", [
    "API key:", "api_key =", "secret key:", "Secret-Key =", "private key:", "Private-Key:", "signing key:",
    "Signing Key =", "access key:", "encryption key is", "master key:", "license key:", "token:", "secret:",
    "credential:", "access token:", "client secret =",
])
@pytest.mark.parametrize("value", [ORDER, "PO-88213-B", "INV10477"])
def test_an_id_shaped_value_after_a_credential_label_is_still_a_credential(label, value):
    assert holds_credential(f"{label} {value}"), f"{label} {value}"


@pytest.mark.parametrize("text", [
    "private key: HP-20511",
    "signing key = HP‑20511",
    f"key: {SHORT_SECRET[:4]}​{SHORT_SECRET[4:]}",
    f"key: {RANDOM[:4]}‑{RANDOM[4:]}",
])
def test_lookalikes_never_turn_a_credential_into_an_id(text):
    assert holds_credential(text), text


def test_a_line_with_an_order_id_and_a_real_secret_still_holds_one():
    line = f"Order key: HP-20511, and the courier portal's token: {SHORT_SECRET}"
    assert holds_credential(line)
    masked, found = scrub_credentials(line)
    assert found == 1 and "Order key: HP-20511" in masked and SHORT_SECRET not in masked


class TestOnABoardCard:
    async def test_a_card_naming_its_order_key_is_saved(self):
        board = await _shared("Deliveries")
        card, added = await store.add_card(board.id, title="Chase the courier · Order key: HP-20511",
                                           body="Order key: HP-20511. The client meets us at 11.", key=ORDER,
                                           by=PERSON)
        assert added and card.title.endswith("Order key: HP-20511")

    async def test_a_card_with_the_order_key_and_a_secret_is_refused(self):
        board = await _shared("Deliveries")
        with pytest.raises(store.SecretInCard):
            await store.add_card(board.id, title="Chase the courier",
                                 body=f"Order key: HP-20511. Portal token: {SHORT_SECRET}", by=PERSON)
        assert await store.list_cards([board.id]) == []
