/*
 * A run's model cost where a list, a row or a card says it (F1775): `runCost`'s figure, and for a run still open
 * the words "so far", since its own figure is written only at its end. `stacked` puts the words on a line of their
 * own under the figure, for a narrow column of figures (a list's Cost); otherwise they follow it on its line.
 */
import { runCost } from './model';

export function RunCost({ run, stacked = false }: {
    run: { status?: string | null; costUsd?: number | null };
    stacked?: boolean;
}) {
    const { text, soFar } = runCost(run);
    if (!soFar) return <>{text}</>;
    return stacked
        ? <>{text}<span className="block text-[11px] text-text-faint">so far</span></>
        : <>{text} so far</>;
}
