/**
 * How self-hosted Home runs an example (F1800): by the routes the workflow editor uses. The Office helper is saved once
 * under its own id, so a second press, or a second browser, runs the one already here as its person left it.
 */
import { OFFICE_HELPER, type ExamplesHost } from '@/components/starters';
import { ossRunRecord } from '@/lib/runHost';

const ONE = `/api/orchestrations/${OFFICE_HELPER.id}`;

/** What a refused request says, or `otherwise` when it says nothing a person can read. */
async function said(res: Response, otherwise: string): Promise<string> {
    const body = await res.json().catch(() => null);
    return typeof body?.detail === 'string' ? body.detail : otherwise;
}

/** The run's id, from the first event of its stream. The rest is read and dropped: the run's own page has it. */
async function startedRun(res: Response): Promise<string> {
    const reader = res.body?.getReader();
    if (!reader) throw new Error('The run did not start.');
    const decoder = new TextDecoder();
    let text = '';
    for (;;) {
        const { done, value } = await reader.read();
        text += decoder.decode(value, { stream: !done });
        for (const line of text.split('\n').slice(0, done ? undefined : -1)) {
            if (!line.startsWith('data: ')) continue;
            const event = JSON.parse(line.slice(6));
            if (!event.run_id) continue;
            void (async () => { while (!(await reader.read()).done); })().catch(() => {});
            return event.run_id;
        }
        if (done) break;
    }
    // The stream's route answers 200 whatever the backend said, so a refusal is its body.
    let detail: unknown;
    try { detail = JSON.parse(text)?.detail; } catch { /* not a refusal either */ }
    throw new Error(typeof detail === 'string' ? detail : 'The run did not start.');
}

export const OSS_EXAMPLES_HOST: ExamplesHost = {
    start: async (input) => {
        const there = await fetch(ONE);
        if (there.status === 404) {
            const made = await fetch('/api/orchestrations', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(OFFICE_HELPER),
            });
            if (!made.ok) throw new Error(await said(made, 'The example’s workflow could not be saved.'));
        } else if (!there.ok) {
            throw new Error(await said(there, 'Synapse did not answer. Try again in a moment.'));
        }
        const res = await fetch(`${ONE}/run`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ message: input }),
        });
        if (!res.ok) throw new Error(await said(res, 'The run did not start.'));
        return { runId: await startedRun(res), workflowId: OFFICE_HELPER.id };
    },
    read: async (runId) => {
        const res = await fetch(`/api/orchestrations/runs/${encodeURIComponent(runId)}`);
        if (!res.ok) throw new Error(`run: ${res.status}`);
        return ossRunRecord(await res.json(), null, []);
    },
    runHref: (runId) => `/runs/${encodeURIComponent(runId)}`,
    workflowHref: (workflowId) => `/workflows?id=${encodeURIComponent(workflowId)}`,
};

/**
 * The same host while the page does not know of a working model: its own check takes seconds on a new install. A press
 * waits for an answer, so a person with no model is told so and not given a run that fails.
 */
export const OSS_EXAMPLES_HOST_UNCHECKED: ExamplesHost = {
    ...OSS_EXAMPLES_HOST,
    start: async (input) => {
        const check = await fetch('/api/onboarding/models').then((res) => (res.ok ? res.json() : null), () => null);
        if (check?.ready === false) throw new Error('Connect a model first, then try again.');
        return OSS_EXAMPLES_HOST.start(input);
    },
};
