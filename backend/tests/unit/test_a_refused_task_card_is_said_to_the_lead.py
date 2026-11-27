"""A task card the store refuses is told to the lead as the assign's answer, and the lead's run goes on (F1765).

A team lead's assign saves its member's task card on the team's board. When the store refused that card (its text
held what looked like a secret, or was past what a card keeps), the refusal was raised out of the assign and failed the
lead's whole run: "stopped this run with an error it didn't expect", none of its steps done. The board tools tell such a
refusal to the model; an assign now does the same: the lead reads "Refused: …" in the store's own words, nothing that
was refused is saved, and it can assign again.
"""
from _fakes.fake_llm import tool_call
from test_team_runtime import _of, _turn, assign, llm, server  # noqa: F401
from test_team_guards import _seed


class TestARefusedTaskCard:
    async def test_the_lead_is_told_and_assigns_again(self, server, llm):
        await _seed()
        too_long = "CHECK A " + "x" * 4000
        llm.on("PLAN IT", [assign("Ana", too_long), assign("Ana", "CHECK A"), tool_call("wait", seconds=10),
                           "done: A is fine"])
        llm.on("CHECK A", ["a"])
        events = await _turn(server)
        assert not _of(events, "error"), _of(events, "error")
        assigns = [e["preview"] for e in _of(events, "tool_result") if e["tool_name"] == "assign"]
        assert assigns[0].startswith("Refused: The body is 4,008 characters, more than the 4,000 a card keeps."), assigns
        assert assigns[1].startswith("Assigned to Ana"), assigns
        tasks = _of(events, "team_tasks")[-1]["tasks"]
        assert [t["member"] for t in tasks] == ["Ana"], "the refused card was never saved"
