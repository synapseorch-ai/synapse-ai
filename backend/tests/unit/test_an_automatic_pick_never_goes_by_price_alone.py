"""An automatic pick is a model somebody vouched for, never the one its price speaks for (F1906).

The model an agent gets is picked in code. Across families the order came down to price: "the strongest that fits" was
the dearest under the ceiling, and a narrow job's "lowest-cost" was the cheapest of all. So a two-year-old model at
exactly the ceiling was "the strongest", and a safety classifier the host had marked "not for building" got the narrow
jobs.

Now an automatic pick chooses among, in this order, the first that has any:

1. the models the host ranked (`host_rank`);
2. the models the product knows build well: measured (`rank`), or recommended by their facts (`fit`);
3. the rest that nothing marks as not for building;
4. whatever fits, so a workspace with one odd model still gets it.

Within the ceiling at every step; price orders only the models of one step. A model its maker is retiring is passed
over while anything else fits. The stand-in for a refused model is chosen the same way. What a person names, and their
workspace's own default, are theirs as before.
"""
from __future__ import annotations

import pytest

from core.native_builder import models_menu as M


def e(id, out, **more):
    more = {"tools": "native", "vision": True, "source": "managed", **more}
    return M.ModelEntry(id=f"synapse.{id}", name=id, provider="synapse", reasoning=False,
                        price_in=None if out is None else out / 5, price_out=out, can_pay=True, **more)


OLD = e("old-large", 15.0, vision=False)
SAFETY = e("safety-20b", 0.22, fit="not_for_building")
CHEAP = e("cheap-unknown", 0.66)
PRO = e("known-pro", 3.5, fit="recommended")
GOOD = e("ranked-good", 6.05, host_rank=10)
BEST = e("ranked-best", 18.15, host_rank=20)


def picked(needs, menu, **more):
    return M.pick(needs, has_tools=True, menu=menu, **more).id.removeprefix("synapse.")


class TestAHostThatRanks:
    MENU = [OLD, SAFETY, CHEAP, PRO, GOOD, BEST]

    @pytest.mark.parametrize("needs", ["simple", "reasoning", "vision"])
    @pytest.mark.parametrize("narrow", [False, True])
    def test_the_pick_is_one_it_ranked_within_the_ceiling(self, needs, narrow):
        assert picked(needs, self.MENU, narrow=narrow) == "ranked-good"

    def test_a_narrow_job_gets_the_lowest_cost_of_those(self):
        small = e("ranked-small", 1.1, host_rank=5)
        assert picked("simple", [*self.MENU, small], narrow=True) == "ranked-small"
        assert picked("simple", [*self.MENU, small]) == "ranked-good"

    def test_when_none_it_ranked_fits_it_is_one_the_product_knows(self):
        blind = [M.replace(m, vision=False) if m.host_rank else m for m in self.MENU]
        assert picked("vision", blind) == "known-pro"


class TestNobodyRanked:
    def test_a_known_one_before_a_dearer_unknown(self):
        assert picked("simple", [OLD, SAFETY, CHEAP, PRO]) == "known-pro"
        assert picked("reasoning", [OLD, SAFETY, CHEAP, PRO]) == "known-pro"

    def test_a_known_one_before_a_cheaper_unknown_for_a_narrow_job(self):
        assert picked("simple", [OLD, SAFETY, CHEAP, PRO], narrow=True) == "known-pro"

    def test_a_measured_one_is_known(self):
        assert picked("simple", [OLD, CHEAP, e("measured", 2.0, rank=130)]) == "measured"

    def test_one_marked_not_for_building_is_never_the_narrow_pick_while_another_fits(self):
        assert picked("simple", [SAFETY, CHEAP], narrow=True) == "cheap-unknown"

    def test_with_nothing_else_it_is_still_picked(self):
        assert picked("simple", [SAFETY], narrow=True) == "safety-20b"
        assert picked("simple", [SAFETY, e("safety-120b", 0.6, fit="not_for_building")]) == "safety-120b"

    def test_a_known_one_above_the_ceiling_is_not_spent_on(self):
        """The ceiling is what an automatic pick may cost: above it, a model is only offered."""
        assert picked("simple", [CHEAP, e("known-dear", 18.0, fit="recommended")]) == "cheap-unknown"

    def test_the_workspaces_own_default_is_still_theirs(self):
        assert picked("simple", [OLD, PRO], default="synapse.old-large") == "old-large"


class TestAModelItsMakerIsRetiring:
    LEAVING = e("ranked-leaving", 7.0, host_rank=30, retiring=True)

    def test_it_is_passed_over_while_another_fits(self):
        assert picked("simple", [self.LEAVING, GOOD]) == "ranked-good"
        assert picked("simple", [self.LEAVING, CHEAP]) == "cheap-unknown"

    def test_alone_it_is_still_picked(self):
        assert picked("simple", [self.LEAVING]) == "ranked-leaving"

    def test_it_is_never_offered_as_the_stronger_model(self):
        dear = e("leaving-dear", 27.5, host_rank=40, retiring=True)
        assert M.stronger_than("synapse.ranked-good", "reasoning", has_tools=True, menu=[dear, BEST, GOOD]).id \
            == "synapse.ranked-best"

    def test_one_a_person_names_is_theirs(self):
        got = M.resolve_wish("ranked-leaving", "simple", has_tools=True, menu=[self.LEAVING, GOOD])
        assert got.id == "synapse.ranked-leaving"

    async def test_a_model_deprecated_for_a_workspaces_own_key_is_one(self):
        gone, kept = await M._own("gpt-4.1-mini", {}), await M._own("gpt-6-mini", {})
        assert (gone.retiring, kept.retiring) == (True, False)
        assert (await M._own("synapse.mistral-large-2402", {})).retiring is False, "a platform's own is its host's word"


class TestTheStrongerOffer:
    def test_from_the_best_within_the_ceiling_it_is_the_next_one_up(self):
        """Nothing within the ceiling is stronger, so the next real step up is said, with its price. An offer spends
        nothing by itself."""
        got = M.stronger_than("synapse.ranked-good", "simple", has_tools=True,
                              menu=[OLD, CHEAP, GOOD, BEST, e("ranked-top", 30.25, host_rank=30)])
        assert got.id == "synapse.ranked-best" and "18.15" in got.reason

    def test_a_dearer_model_nobody_ranked_is_no_step_up_from_a_ranked_one(self):
        assert M.stronger_than("synapse.ranked-good", "simple", has_tools=True, menu=[OLD, GOOD]) is None


    @pytest.mark.parametrize("dearer", [e("unknown-dear", 12.0), e("unknown-dearest", 40.0)])
    def test_nor_from_one_the_product_knows(self, dearer):
        assert M.stronger_than(PRO.id, "simple", has_tools=True, menu=[PRO, dearer]) is None


class TestTheStandIn:
    @pytest.fixture
    def menu(self, monkeypatch):
        def use(*entries):
            async def listed():
                return list(entries)

            async def own(model_id, _pricing):
                return OLD if model_id == OLD.id else CHEAP

            monkeypatch.setattr(M, "menu", listed)
            monkeypatch.setattr(M, "_own", own)
        return use

    async def test_it_is_one_the_host_ranked_never_the_cheapest_of_all(self, menu):
        menu(SAFETY, CHEAP, PRO, GOOD, BEST)
        assert await M.stand_in(OLD.id, has_tools=True) == GOOD.id

    async def test_it_stays_within_the_refused_ones_price_band(self, menu):
        menu(SAFETY, e("other-cheap", 0.7), PRO, GOOD)
        assert await M.stand_in(CHEAP.id, has_tools=True) == "synapse.other-cheap"


async def test_a_host_says_which_models_are_leaving():
    async def facts(ids):
        return {i: {"retiring": True} for i in ids if i.endswith("leaving")}

    M.set_model_facts(facts)
    try:
        said = await M.with_host_facts([M._entry("synapse.leaving", {}), M._entry("synapse.staying", {})])
    finally:
        M.set_model_facts(None)
    assert [m.retiring for m in said] == [True, False]
