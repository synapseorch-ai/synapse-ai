"""The person's own rules for what a step writes, kept in their words (F1887).

A planner writes each step's prompt from what the person asked, and a rule can come out softer than it went in: "never
promise delivery" became "never promise delivery dates beyond what the catalogue states". Code compares the two, since a
model asked to keep a rule is the one that reworded it.

* **What counts**: a short clause said with never, only or exact(ly), about what is written. Not one about how the thing
  is built, started, sent or approved, which other checks and the steps themselves hold, nor a time, nor quoted text.
  Reading too few is the safe side: a rule missed here is as it was before, one read wrongly costs the build a round.
* **What keeps it**: a model step's prompt, or a new agent's purpose, holding those words in order, with nothing after
  them that narrows them.
* **What happens**: sent back once, naming the rule; a plan that still lacks it is shown, and its card says which.
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from core.native_builder import objects as O

#: On the run: a plan went back once for a rule (`events_public.PRIVATE_STATE_PREFIXES`).
SENT_BACK = "_persons_rules_sent_back"
#: The most rules read from one message: a long paste is not a list of them.
MOST = 6
#: The longest clause that is a rule: with only or exact the whole clause is the rule, so a shorter one.
_NEVER_WORDS, _CLAUSE_WORDS = 14, 8
_WRITES = frozenset({"llm", "agent", "evaluator"})

_QUOTED = re.compile(r"```.*?```|\"[^\"\n]*\"|“[^”\n]*”", re.S)
_CLAUSE = re.compile(r"[.;:!?](?=\s|$)|\n|,\s+|\s+(?:and|but)\s+(?=(?:never|only|use|match|write|draft|keep|be)\b)", re.I)
_LEAD = re.compile(r"^(?:[-*•\s]|\d+[.)]\s|(?:and|but|also|please|then|so)\s)+", re.I)
_NEVER = re.compile(r"\bnever\s+(?!mind\b)\w", re.I)
_ONLY = re.compile(r"(?<![-\w])only\b|\bexact(?:ly)?\b", re.I)
#: "Only" as part of another phrase.
_NOT_A_RULE = re.compile(r"\b(?:not|if|the|my|our|your|his|her|their)\s+only\b|\bonly\s+(?:have|has|need|want)\b", re.I)
#: How the thing is built, runs or reaches someone, and when.
_ABOUT_THE_BUILD = re.compile(
    r"\b(?:workflows?|agents?|steps?|schedul\w*|start\w*|run(?:s|ning)?|trigger\w*|manual(?:ly)?|apps?|integrations?|"
    r"connect\w*|apis?|tools?|plans?|build\w*|creat\w*|approv\w*|review\w*|send\w*|sent|e-?mail\w*|post(?:s|ed|ing)?|"
    r"publish\w*|messag\w*|contact\w*|notif\w*|delet\w*|chang\w*|modif\w*|edit\w*|sav(?:e|es|ing)|existing|browser|"
    r"mondays?|tuesdays?|wednesdays?|thursdays?|fridays?|saturdays?|sundays?|weekdays?|weekends?|daily|weekly|monthly|"
    r"hourly|\d{1,2}(?::\d\d)?\s*(?:am|pm)|\d{1,2}:\d\d)\b", re.I)
_MARKS = re.compile(r"[*_`\"'“”‘’]")
#: What follows a rule and takes part of it back.
_NARROWS = re.compile(r"^,?\s*(?:except|unless|beyond|other than|apart from|without|until|outside)\b")
#: A dash ends a rule as a full stop does (F1902), unless the words after it may take part of the rule back: more words
#: than `_NARROWS` has, since a dash leads into an aside. A hyphen is a dash only with a space on each side.
_DASH_ENDS = re.compile(r"(?:\s*[\u2013\u2014]|\s+--?(?=\s))(?!\s*(?:except|unless|beyond|other than|apart from|without|until|"
                        r"outside|but|though|although|however|if|when|where|only (?:if|when|where|after|for|with))\b)")


def rules(words: str) -> list[str]:
    """The rules in the person's words, as they wrote them."""
    out: list[str] = []
    for clause in _CLAUSE.split(_QUOTED.sub(" ", words or "")):
        clause = " ".join(_LEAD.sub("", clause or "").split())
        if (found := _NEVER.search(clause)) is not None:
            rule, longest = clause[found.start():], _NEVER_WORDS
        elif _ONLY.search(clause) and not _NOT_A_RULE.search(clause):
            rule, longest = clause, _CLAUSE_WORDS
        else:
            continue
        if 3 <= len(rule.split()) <= longest and not _ABOUT_THE_BUILD.search(rule) and rule not in out:
            out.append(rule)
    return out[:MOST]


def _plain(text: str) -> str:
    """Lower case, no emphasis or quote marks, a line's end kept as one."""
    return re.sub(r"\s+", " ", _MARKS.sub("", re.sub(r"\s*\n\s*", " \u00b6 ", text or ""))).casefold().strip()


def _holds(text: str, rule: str) -> bool:
    text, rule = _plain(text), _plain(rule)
    at = -1
    while (at := text.find(rule, at + 1)) >= 0:
        after = text[at + len(rule):]
        ends = re.match(r"$|\s*[.;:!?,)\u00b6]|\s+and\b", after) or _DASH_ENDS.match(after)
        if (at == 0 or not text[at - 1].isalnum()) and ends and not _NARROWS.match(after):
            return True
    return False


def dropped(plan: "O.Plan", said: list[str]) -> list[str]:
    """Which of the person's rules no prompt in the plan holds as they said it; none when no model writes in it."""
    steps = [*plan.steps, *(s for w in plan.inner_workflows for s in w.steps)]
    writing = [s for s in steps if s.type in _WRITES]
    if not writing:
        return []
    texts = [*(s.prompt or "" for s in writing), *(a.purpose or "" for a in plan.agents)]
    return [r for r in said if not any(_holds(t, r) for t in texts)]


def _missing(plan: "O.Plan", state: dict[str, Any]) -> list[str]:
    from core.native_builder.build_plan import _persons_words

    return dropped(plan, rules(_persons_words(state)))


def issues(plan: "O.Plan", state: dict[str, Any]) -> list[str]:
    """What sends the plan back, once a run."""
    if state.get(SENT_BACK) or not (missing := _missing(plan, state)):
        return []
    state[SENT_BACK] = True
    return [f'the person\'s rule "{r}" is in no step\'s prompt in those words: put it in the prompt of the step that '
            "writes what it is about, word for word, as a sentence of its own, with nothing added that narrows it"
            for r in missing]


def card_lines(plan: "O.Plan", state: dict[str, Any]) -> list[str]:
    """What the card says of a rule still not there."""
    return [f'You said "{r}", but no step\'s prompt says it in those words: check the wording before you build.'
            for r in _missing(plan, state)]
