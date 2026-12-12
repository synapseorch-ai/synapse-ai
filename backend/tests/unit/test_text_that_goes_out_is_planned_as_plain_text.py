"""Text a workflow sends is planned as plain text, and shown for approval in the field the send reads (F1828).

A draft step wrote a newsletter with `**` marks and a "Subject:" line in its body, its approval showed the draft inside
the question, and the send sent the draft as written: the reader got the marks, and a subject line inside an email that
already had one. The planner is told two things. The step that writes text a later step sends asks for plain text, as
the person who gets it reads it, with no Markdown marks and no "Subject:" or "To:" line inside it; a subject or an
address the send needs is a field of its own. And the approval shows that text as a `textarea` field's starting value,
which is what the send reads, so the person sees exactly what goes out and may change it; only short values (who it
goes to, a subject) may stand in the question's words.
"""
from __future__ import annotations


def _passage() -> str:
    from core.native_builder import seed

    return seed.prompt_fragment("plan_steps")


def _human() -> str:
    return next(line for line in _passage().splitlines() if line.startswith("- `human`"))


class TestThePlannerIsTold:
    def test_text_a_later_step_sends_is_asked_for_as_plain_text(self):
        rule = next(line for line in _passage().splitlines() if line.startswith("Text a step writes for a later step"))
        assert "plain text" in rule and "no Markdown marks" in rule
        assert "no `Subject:` or `To:` line" in rule and "`config.output_fields`" in rule

    def test_the_text_that_goes_out_is_a_textarea_fields_starting_value(self):
        human = _human()
        assert "the text that goes out (an email's body, a message, a post) only as a `textarea` field's `default`" \
            in human
        assert "a short one (who it goes to, a subject) in its `prompt`" in human

    def test_what_earlier_checks_hold_is_still_said(self):
        """F1753's and F1754's words stay: the approval shows what goes out, the draft's field starts with it, the
        question never repeats it, the approval keeps its Decline, and a person who asked to see nothing is asked so."""
        human = _human()
        for words in ("shows what goes out", '"default": "{{state.<step id>.<field>}}"', "never repeats",
                      "the person types", "beside the step's approval", "Decline stays",
                      "unless they asked not to see it", "asks as they asked"):
            assert words in human, words
