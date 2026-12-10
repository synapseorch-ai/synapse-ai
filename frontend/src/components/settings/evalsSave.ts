/**
 * An Evals save that says which copy it read (F1845).
 *
 * Each rubric and golden set is read with an `etag` (a hash of what its save writes, as stored), and the editor sends
 * the one it opened on back as `If-Match` with its save. The API refuses an etag that is not the stored one (409
 * `{message, version}`, as a widget's, `isStaleSave`) and writes nothing: a second tab, or an editor left open while
 * someone else saved, no longer puts back every criterion, threshold or case changed since. The editor keeps what was
 * typed and says so, with one button that reads again and reopens it on what is stored.
 */
export { isStaleSave } from './widgetSave';

export const STALE_EVAL =
    'This was changed since you opened it, so nothing was saved. What you typed is still here: load the saved copy, then make your change again.';

/** The header a save sends for the copy it read; none for a copy read without an etag (an older server). */
export function ifMatch(etag: string | undefined): Record<string, string> {
    return etag ? { 'If-Match': `"${etag}"` } : {};
}

/**
 * Which of the screen's list reads to show (F1845). The screen re-reads its sets every few seconds while one runs,
 * and once more after each save: a poll sent before a save can answer after the read made once the save was done,
 * and would put the copy from before the save back in the list (an editor opened on it then saves an older copy).
 * A read is shown only if no read started after it has been shown already.
 */
export function newestReads() {
    let started = 0;
    let shown = 0;
    return {
        /** A ticket for a read about to be sent. */
        start: (): number => ++started,
        /** Whether a read's answer may be shown; when it may, it becomes the newest shown. */
        keep: (ticket: number): boolean => {
            if (ticket < shown) return false;
            shown = ticket;
            return true;
        },
    };
}
