/**
 * A Widgets save that says which copy it read (F1842).
 *
 * Each widget is read with a `version` (a hash of what the save writes), and the tab sends it back as `If-Match` with
 * its save. The API refuses a version that is not the stored one (409 `{message, version}`) and writes nothing: a
 * second tab, or a page the browser brought back, no longer switches a widget back on or puts back the sites it had.
 * The tab reads the widgets again at once, so the words say what to do next.
 */
export const STALE_WIDGET =
    'This page was out of date, so nothing was saved. It now shows the latest: make your change again, then save.';

/** The header a save sends for the copy it read; none for a widget read without a version (an older server). */
export function ifMatchVersion(widget: { version?: string | null } | null | undefined): Record<string, string> {
    const version = widget?.version;
    return version ? { 'If-Match': `"${version}"` } : {};
}

/** Whether a save was refused for being made from an older copy, rather than for anything in it. */
export function isStaleSave(status: number, detail: unknown): boolean {
    return status === 409 && !!detail && typeof detail === 'object'
        && typeof (detail as { version?: unknown }).version === 'string';
}

/** A refusal's words: the server's own when it gave text, else `fallback`. */
export function refusalWords(detail: unknown, fallback: string): string {
    if (typeof detail === 'string' && detail) return detail;
    const message = detail && typeof detail === 'object' ? (detail as { message?: unknown }).message : undefined;
    return typeof message === 'string' && message ? message : fallback;
}
