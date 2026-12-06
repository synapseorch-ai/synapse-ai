"""Home's spend and usage stay as fresh as the runs beside them (F1777).

Home read its "Spend and usage" figures (Total spend, Requests, Tokens, Cache saved) and its Spend by model from
`/api/usage/summary` once, when it opened, while its runs (Active now, Recent runs) were read again every 10 s. Left
open while a run went on spending (a person answering a run in place on Home, say), its runs moved on and its spend
did not: the tile said less than every recorded call added up to.

These hold:
  - whatever re-reads Home's runs (its timer, the page coming back into view, a notification, a run answered in
    place) re-reads the spend too, at the runs' own cadence, with no timer of its own;
  - the spend is read one at a time: a read asked while one is pending joins it, so a stalled backend holds one
    request, and an older answer never lands after a newer one;
  - a read that fails or gives up keeps the figures last read, never "—" or $0 over them.

`keptFresh` runs in node with its module's types stripped, as Home's other reads are tested (F1612).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
READS = ROOT / "frontend/src/components/app/homeReads.ts"
DASHBOARD = ROOT / "frontend/src/components/app/Dashboard.tsx"


def _node(script: str) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH: Home's reads are TypeScript")
    run = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e",
                          f"import * as R from {json.dumps(str(READS))};\n{script}"],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    return json.loads(run.stdout.strip().splitlines()[-1])


#: A read whose answers the test gives out one at a time: `answer(value)` or `fail()` settles the oldest one pending.
READS_BY_HAND = """
let asked = 0;
const waiting = [];
const read = () => { asked += 1; return new Promise((resolve, reject) => waiting.push({ resolve, reject })); };
const answer = (value) => waiting.shift().resolve(value);
const fail = () => waiting.shift().reject(new Error('/api/usage/summary: 500'));
const taken = [];
const tick = () => new Promise((r) => setTimeout(r, 0));
"""


class TestKeptFresh:
    def test_a_read_asked_while_one_is_pending_joins_it(self):
        out = _node(READS_BY_HAND + """
const refresh = R.keptFresh(read, (v) => taken.push(v));
const first = refresh();
const second = refresh();
answer({ total_cost: 0.022 });
await first; await tick();
const third = refresh();
answer({ total_cost: 0.025374 });
await third; await tick();
console.log(JSON.stringify({ joined: first === second, asked, taken }));
""")
        assert out == {"joined": True, "asked": 2, "taken": [{"total_cost": 0.022}, {"total_cost": 0.025374}]}, out

    def test_a_read_that_fails_keeps_the_figures_last_read(self):
        out = _node(READS_BY_HAND + """
const refresh = R.keptFresh(read, (v) => taken.push(v));
const first = refresh();
answer({ total_cost: 0.022 });
await first; await tick();
const second = refresh();
fail();
const settled = await second.then((v) => ({ value: v }), () => ({ rejected: true }));
await tick();
const third = refresh();
answer({ total_cost: 0.025374 });
await third;
console.log(JSON.stringify({ settled, taken, asked }));
""")
        # The failed read is never taken (Home keeps $0.022 on screen), never rejects into Home, and the next one is.
        assert out == {"settled": {"value": None}, "taken": [{"total_cost": 0.022}, {"total_cost": 0.025374}],
                       "asked": 3}, out


def _body(name: str) -> str:
    """The body of `const name = useCallback(() => { … }, [...])` in Dashboard.tsx."""
    source = DASHBOARD.read_text()
    found = re.search(rf"const {name} = useCallback\(\(\) => \{{(.*?)\n    \}}, \[", source, re.S)
    assert found, f"Dashboard has no {name}"
    return found.group(1)


class TestHomeReadsItsSpendWithItsRuns:
    def test_the_spend_is_read_only_through_kept_fresh(self):
        source = DASHBOARD.read_text()
        assert source.count("'/api/usage/summary'") == 1, "Home reads its spend in one place"
        assert re.search(r"keptFresh\(\s*\(\)\s*=>\s*readJson<[^>]*>\('/api/usage/summary'\)", source), \
            "Home's spend is read through keptFresh"

    def test_whatever_rereads_the_runs_rereads_the_spend(self):
        live = _body("refreshLive")
        assert "refreshRuns()" in live and "refreshSpend()" in live, live
        source = DASHBOARD.read_text()
        # The timer, the page coming back into view, a notification and a run answered in place.
        assert "setInterval(refreshLive, 10000)" in source
        assert re.search(r"onVisible = \(\) => \{ if \(document\.visibilityState === 'visible'\) refreshLive\(\); \}",
                         source)
        assert "addEventListener(NOTIFICATION_EVENT, refreshLive)" in source
        assert "onChanged={refreshLive}" in source
        assert "setInterval(refreshRuns" not in source and "addEventListener(NOTIFICATION_EVENT, refreshRuns)" not in source

    def test_no_timer_of_its_own(self):
        source = DASHBOARD.read_text()
        assert source.count("setInterval(") == 1, "the spend rides the runs' timer"

    def test_the_counts_read_joins_the_same_spend_read(self):
        counts = _body("refreshCounts")
        assert "refreshSpend()" in counts and "/api/usage/summary" not in counts, counts
