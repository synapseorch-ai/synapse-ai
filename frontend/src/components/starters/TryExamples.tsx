'use client';

/*
 * Home's examples, right under the box until a workspace's first run has finished (F1800). One press starts a real run
 * of the Office helper (`examples.ts`) on made-up text and shows it in the list's place: what came in, each step as it
 * finishes, the result, and what it took, all read from the run itself. Nothing here is written ahead of the run.
 * Each product passes how a run is started and read (`ExamplesHost`), and what an example costs there (`note`).
 */
import { Check, Play, X } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';

import { Button, IconButton, sectionClass, Spinner, TextLink } from '@/components/ui';

import { duration, resultOf, runCost, type RunRecord } from '../run/model';
import { OutputValue } from '../run/StepDetail';
import { Took } from '../run/When';
import { EXAMPLES, OFFICE_HELPER, standing, type Example } from './examples';

export type ExamplesHost = {
    /** Starts a run of the workspace's Office helper on `input`, making it first if it has none. A rejection's message is shown. */
    start: (input: string) => Promise<{ runId: string; workflowId: string }>;
    /** The run, as its own page reads it. */
    read: (runId: string) => Promise<RunRecord>;
    runHref: (runId: string) => string;
    workflowHref: (workflowId: string) => string;
};

/** How often a run is read while it goes on, and how many reads in a row may fail before the panel says so. */
const READ_EVERY_MS = 1000;
const READS_MISSED = 5;

/**
 * The first answer `value` gives, kept while the page is open: Home is laid out for a new person or not once, so a run
 * that finishes while they read its result moves nothing around them and opens nothing over it.
 */
export function useFirstSaid<T>(value: T | null): T | null {
    const [said, setSaid] = useState(value);
    if (said === null && value !== null) setSaid(value);
    return said ?? value;
}

type Tried = { example: Example; runId?: string; workflowId?: string; run?: RunRecord; problem?: string };

export function TryExamples({ host, note, needs, onFinished, onHide }: {
    host: ExamplesHost;
    /** What pressing one uses, said before it is pressed. */
    note: string;
    /** What has to be set up before an example can run: said in place of the note, and nothing can be pressed. */
    needs?: { line: string; action: ReactNode };
    /** A run ended, however it ended: the page's own figures have moved. */
    onFinished: () => void;
    onHide: () => void;
}) {
    const [tried, setTried] = useState<Tried | null>(null);
    const panel = useRef<HTMLDivElement>(null);
    const list = useRef<HTMLUListElement>(null);
    const back = useRef<string | null>(null);
    const finished = useRef(onFinished);
    useEffect(() => { finished.current = onFinished; });

    const tryOne = (example: Example) => {
        // A slow start is answered after Back, or after another was pressed: only the press still shown takes its answer.
        const press: Tried = { example };
        const answer = (said: Partial<Tried>) => setTried((cur) => (cur === press ? { ...press, ...said } : cur));
        setTried(press);
        host.start(example.input).then(
            answer,
            (err: unknown) => answer({ problem: err instanceof Error && err.message ? err.message : 'It could not start.' }),
        );
    };

    const runId = tried?.runId;
    const { read } = host;
    useEffect(() => {
        if (!runId) return;
        let live = true;
        let missed = 0;
        let timer: ReturnType<typeof setTimeout> | undefined;
        const again = () => { timer = setTimeout(look, READ_EVERY_MS); };
        const look = () => {
            read(runId).then(
                (run) => {
                    if (!live) return;
                    missed = 0;
                    setTried((cur) => (cur?.runId === runId ? { ...cur, run, problem: undefined } : cur));
                    if (standing(run) === 'running') again();
                    else finished.current();
                },
                () => {
                    if (!live) return;
                    missed += 1;
                    // Still read after it is said: the run goes on whether or not this page can see it.
                    if (missed === READS_MISSED) {
                        setTried((cur) => (cur?.runId === runId ? { ...cur, problem: 'The run is going, but it can’t be read from here just now.' } : cur));
                    }
                    again();
                },
            );
        };
        look();
        return () => { live = false; clearTimeout(timer); };
    }, [runId, read]);

    // The list and the panel take each other's place, so the focus goes with them.
    const showing = tried?.example.id ?? null;
    useEffect(() => {
        if (showing) {
            back.current = showing;
            panel.current?.focus({ preventScroll: true });
        } else if (back.current) {
            list.current?.querySelector<HTMLElement>(`[data-example="${back.current}"]`)?.focus({ preventScroll: true });
        }
    }, [showing]);

    return (
        <section aria-labelledby="home-examples" data-testid="examples" className="grid min-w-0 gap-2.5">
            <div className="flex items-center justify-between gap-3">
                <h2 id="home-examples" className={sectionClass}>See it work</h2>
                <IconButton label="Hide the examples" size="sm" icon={X} onClick={onHide} />
            </div>
            {tried ? (
                <TriedPanel
                    ref={panel}
                    tried={tried}
                    host={host}
                    onAgain={() => tryOne(tried.example)}
                    onBack={() => setTried(null)}
                />
            ) : (
                <>
                    {needs && (
                        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                            <p className="m-0 text-sm text-text">{needs.line}</p>
                            {needs.action}
                        </div>
                    )}
                    <ul ref={list} className="m-0 grid list-none gap-2 p-0 sm:grid-cols-2" aria-label="Examples">
                        {EXAMPLES.map((e) => (
                            <li key={e.id} className="min-w-0">
                                <button
                                    type="button"
                                    data-testid="example"
                                    data-example={e.id}
                                    disabled={Boolean(needs)}
                                    onClick={() => tryOne(e)}
                                    className="group grid w-full min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-3 rounded-xl border border-border bg-surface px-4 py-2.5 text-left transition-colors enabled:hover:border-accent enabled:hover:bg-accent-subtle focus-visible:border-accent disabled:cursor-not-allowed disabled:opacity-60"
                                >
                                    <span className="grid min-w-0">
                                        <span className="text-sm font-medium text-text">{e.title}</span>
                                        <span className="truncate text-[13px] leading-5 text-text-muted">{e.line}</span>
                                    </span>
                                    <Play className="size-4 shrink-0 text-accent" aria-hidden />
                                </button>
                            </li>
                        ))}
                    </ul>
                    {!needs && <p className="m-0 text-xs text-text-muted">{note}</p>}
                </>
            )}
        </section>
    );
}

function TriedPanel({ ref, tried, host, onAgain, onBack }: {
    ref: React.Ref<HTMLDivElement>;
    tried: Tried;
    host: ExamplesHost;
    onAgain: () => void;
    onBack: () => void;
}) {
    const { example, run, problem } = tried;
    const at = problem && !run ? 'stopped' : standing(run ?? null);
    // `result_key`, not the workspace's copy: a copy with another one still has a last answer, which is what is shown.
    const result = at === 'done' && run ? resultOf(run, OFFICE_HELPER) : null;
    const took = run?.startedAt && run.endedAt ? (Date.parse(run.endedAt) - Date.parse(run.startedAt)) / 1000 : null;
    const said = at === 'done' ? 'Done' : at === 'stopped' ? (run ? 'It did not finish' : 'It did not start') : at === 'waiting' ? 'It is waiting for an answer' : 'Running';
    const facts = [
        at === 'done' && took !== null ? `in ${duration(took)}` : null,
        at !== 'running' && run && run.costUsd !== null && run.costUsd !== undefined ? runCost(run).text : null,
        at !== 'running' && run?.creditsCharged ? `${run.creditsCharged} ${run.creditsCharged === 1 ? 'credit' : 'credits'}` : null,
    ].filter(Boolean);
    return (
        <div
            ref={ref}
            tabIndex={-1}
            data-testid="example-run"
            data-no-focus-ring
            aria-label={example.title}
            role="group"
            className="grid min-w-0 gap-3 rounded-xl border border-border bg-surface px-4 py-3.5 outline-none"
        >
            <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                <h3 className="m-0 text-[15px] font-semibold text-text">{example.title}</h3>
                <p className="m-0 flex items-center gap-2 text-[13px] tabular-nums text-text-muted">
                    {at === 'running' && <Spinner size={14} />}
                    <span>
                        <span role="status">{said}</span>
                        {at === 'running' && run?.startedAt && <span aria-hidden> <Took start={run.startedAt} end={null} /></span>}
                        {facts.length > 0 && ` ${facts.join(' · ')}`}
                    </span>
                </p>
            </div>

            {run && run.history.length > 0 && (
                <ol className="m-0 flex list-none flex-wrap gap-x-4 gap-y-1 p-0 text-[13px] text-text-muted" aria-label="Its steps">
                    {run.history.map((h, i) => (
                        <li key={`${h.step_id}-${i}`} className="flex items-center gap-1.5">
                            {h.status === 'failed' ? <X className="size-3.5 text-danger" aria-hidden /> : <Check className="size-3.5 text-success" aria-hidden />}
                            {h.step_name || h.step_id}
                        </li>
                    ))}
                </ol>
            )}

            {result && (
                <div data-testid="example-result" className="min-w-0 text-[15px] leading-relaxed text-text">
                    <OutputValue value={result.value} />
                </div>
            )}
            {at === 'stopped' && <p role="alert" className="m-0 text-sm text-danger">{run?.error || problem || 'The run stopped before it finished.'}</p>}
            {at === 'running' && problem && <p role="alert" className="m-0 text-sm text-text-muted">{problem}</p>}

            <details className="min-w-0 text-[13px] text-text-muted" open={at === 'running'}>
                <summary className="cursor-pointer font-medium text-text-muted hover:text-text">What came in (made up)</summary>
                <p className="m-0 mt-1.5 whitespace-pre-line leading-5">{example.input}</p>
            </details>

            <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-border pt-3 text-[13px]">
                {at === 'stopped' && <Button size="sm" variant="primary" onClick={onAgain}>Try again</Button>}
                <Button size="sm" variant={at === 'done' ? 'primary' : 'secondary'} onClick={onBack}>
                    {at === 'running' ? 'Back' : 'Try another'}
                </Button>
                {tried.workflowId && at !== 'running' && <TextLink href={host.workflowHref(tried.workflowId)}>Open the workflow</TextLink>}
                {tried.runId && <TextLink href={host.runHref(tried.runId)}>See the run</TextLink>}
            </div>
        </div>
    );
}
