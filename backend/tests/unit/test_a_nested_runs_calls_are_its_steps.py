"""What a nested run spends is the step's that started it, even beside another — F1791.

A step that runs another workflow has no call of its own: the calls carry the nested run's stamp. They were given to the
parent's steps by time alone, and two such steps in one Parallel work through the same time, so the first to finish took
the other's calls as well. While such a step worked it said nothing of what it had spent.

A nested run's id names the step that started it, so its calls are that step's. These hold:
  - two steps in one Parallel that each run a workflow have their own runs' calls, at any depth;
  - each pass of a step in a Loop keeps its own run's calls;
  - while the step works, its run's calls are its spend so far, and no finished step beside it takes them;
  - an id of another shape, or of another run, is placed by time as before.
"""
from __future__ import annotations

import pytest

from core import run_ids
from core.orchestration.step_usage import sweep
from core.run_ids import new_child_run_id
from tests.unit.test_a_working_step_says_what_it_has_spent import RUN, call, entry

NORTH, SOUTH = new_child_run_id(RUN, "north", 1), new_child_run_id(RUN, "south", 1)


class TestTheStepANestedRunsIdNames:
    @pytest.mark.parametrize("step_id", ["north", "step_2", "a_d1_b", "ask__twice"])
    def test_it_is_the_step_that_started_it(self, step_id):
        assert run_ids.step_that_started(RUN, new_child_run_id(RUN, step_id, 1)) == step_id

    def test_a_run_nested_deeper_is_under_the_same_step(self):
        assert run_ids.step_that_started(RUN, new_child_run_id(NORTH, "inner", 2)) == "north"
        assert run_ids.step_that_started(NORTH, new_child_run_id(NORTH, "inner", 2)) == "inner"

    @pytest.mark.parametrize("other", [RUN, "run_other", f"{RUN}__child", f"{RUN}__north_d1", "run_other__north_d1_0a1b2c", ""])
    def test_any_other_id_names_none(self, other):
        assert run_ids.step_that_started(RUN, other) is None


class TestWhoseItIs:
    def test_two_in_one_parallel_have_their_own(self):
        calls = [call(1, "inner", 100, run=NORTH), call(2, "inner", 700, run=SOUTH), call(5, "inner", 30, run=SOUTH)]
        by_step, per_entry = sweep([entry("north", 0, 3), entry("south", 0, 6)], calls, run_id=RUN)
        assert (by_step["north"]["tokens"], by_step["south"]["tokens"]) == (100, 730)
        assert [e["tokens"] for e in per_entry] == [100, 730]

    def test_a_run_nested_under_one_of_them_is_that_ones_too(self):
        deep = new_child_run_id(SOUTH, "inner", 2)
        by_step, _ = sweep([entry("north", 0, 3), entry("south", 0, 6)],
                           [call(1, "inner", 100, run=NORTH), call(2, "deeper", 700, run=deep)], run_id=RUN)
        assert (by_step["north"]["tokens"], by_step["south"]["tokens"]) == (100, 700)

    def test_each_pass_of_a_loop_keeps_its_own_runs(self):
        again = new_child_run_id(RUN, "north", 1)
        _, per_entry = sweep([entry("north", 0, 3), entry("north", 4, 8)],
                             [call(1, "inner", 100, run=NORTH), call(6, "inner", 40, run=again)], run_id=RUN)
        assert [e["tokens"] for e in per_entry] == [100, 40]

    def test_while_it_works_it_is_its_spend_so_far(self):
        by_step, per_entry = sweep([entry("north", 0, 3)], [call(1, "inner", 100, run=NORTH), call(2, "inner", 700, run=SOUTH)],
                                   run_id=RUN, live=True)
        assert (by_step["north"]["tokens"], by_step["south"]["tokens"]) == (100, 700)
        assert [e["tokens"] for e in per_entry] == [100]

    def test_an_id_of_another_shape_is_placed_by_time(self):
        by_step, _ = sweep([entry("north", 0, 3)], [call(1, "inner", 100, run=f"{RUN}__child")], run_id=RUN)
        assert by_step["north"]["tokens"] == 100
