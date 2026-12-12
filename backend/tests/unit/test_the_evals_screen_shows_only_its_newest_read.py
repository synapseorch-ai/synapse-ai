"""The Evals screen shows only its newest read of a list, and names the copy each save read (F1845), run as code.

The screen re-reads its golden sets every few seconds while one runs, and once more after each save. A poll sent before
a save can answer after the read sent once the save was done; shown, it would put the copy from before the save back in
the list, and an editor opened on it would then save an older copy. `newestReads()` gives each read a ticket, and a
read's answer is shown only if no read started after it has been shown already. Its two tickets (one for the rubrics
and workflows, one for the sets) are kept apart: a set poll never makes a rubric read look late.

`evalsSave.ts` runs here in node, as the screen runs it.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
EVALS_SAVE = ROOT / "frontend/src/components/settings/evalsSave.ts"

#: A relative import without its extension resolves to the `.ts` beside it, as the bundler does.
HOOKS = r"""
import { existsSync } from 'node:fs';
import { dirname, resolve as join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
export async function resolve(specifier, context, next) {
  if (specifier.startsWith('.') && context.parentURL && !/\.[cm]?[jt]sx?$/.test(specifier)) {
    const base = join(dirname(fileURLToPath(context.parentURL)), specifier);
    for (const ext of ['.ts', '.tsx']) if (existsSync(base + ext)) return next(pathToFileURL(base + ext).href, context);
  }
  return next(specifier, context);
}
"""


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    """A program over `evalsSave.ts` (imported as `E`) in one node run: what it prints, as JSON."""
    exe = shutil.which("node")
    if exe is None:
        pytest.skip("node is not on PATH: the screen's reads are TypeScript")
    where = tmp_path_factory.mktemp("node-hooks")
    (where / "hooks.mjs").write_text(HOOKS)
    (where / "register.mjs").write_text(
        "import { register } from 'node:module';\n"
        f"register({json.dumps((where / 'hooks.mjs').as_uri())});\n")

    def go(body: str):
        program = f"import * as E from {json.dumps(EVALS_SAVE.as_uri())};\n{body}"
        done = subprocess.run([exe, "--experimental-strip-types", "--no-warnings", "--import",
                               (where / "register.mjs").as_uri(), "--input-type=module", "-e", program],
                              capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr[-3000:]
        return json.loads(done.stdout)
    return go


def test_a_poll_sent_before_a_save_that_answers_after_the_read_made_since_is_dropped(run):
    assert run("""
        const sets = E.newestReads();
        const poll = sets.start();          // the poll, sent while the set runs
        const afterSave = sets.start();     // the read made once the save was done
        const shown = [sets.keep(afterSave), sets.keep(poll)];
        console.log(JSON.stringify(shown));
    """) == [True, False]


def test_reads_that_answer_in_the_order_they_were_sent_are_all_shown(run):
    assert run("""
        const sets = E.newestReads();
        const shown = [];
        for (let i = 0; i < 3; i++) { const t = sets.start(); shown.push(sets.keep(t)); }
        const a = sets.start(); const b = sets.start();
        shown.push(sets.keep(a), sets.keep(b));
        console.log(JSON.stringify(shown));
    """) == [True, True, True, True, True]


def test_a_late_read_stays_dropped_after_newer_ones_are_shown(run):
    assert run("""
        const sets = E.newestReads();
        const first = sets.start(); const second = sets.start(); const third = sets.start();
        const shown = [sets.keep(second), sets.keep(first), sets.keep(third), sets.keep(first)];
        console.log(JSON.stringify(shown));
    """) == [True, False, True, False]


def test_the_set_poll_never_makes_a_rubric_read_late(run):
    assert run("""
        const lists = E.newestReads(); const sets = E.newestReads();
        const rubrics = lists.start();
        for (let i = 0; i < 5; i++) sets.keep(sets.start());
        console.log(JSON.stringify([lists.keep(rubrics)]));
    """) == [True]


def test_a_save_names_the_copy_it_read_and_a_refusal_is_known_by_its_version(run):
    assert run("""
        console.log(JSON.stringify([
            E.ifMatch('3f9a0c1d2e4b5a6c'), E.ifMatch(undefined), E.ifMatch(''),
            E.isStaleSave(409, { message: 'changed', version: '7b1e' }),
            E.isStaleSave(409, 'Stop the set\\'s run first.'),
            E.isStaleSave(404, { message: 'gone', version: '7b1e' }),
        ]));
    """) == [{"If-Match": '"3f9a0c1d2e4b5a6c"'}, {}, {}, True, False, False]
