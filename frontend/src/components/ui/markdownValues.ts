/**
 * Values shown as written inside Markdown (F1828).
 *
 * A person's question is its author's words with values a run filled in. The words are Markdown and stay so; a
 * value is shown character for character, its own marks and line breaks kept. A draft a model wrote with `**`
 * marks read bold on the approval card while the send sent the marks, so what the person approved was not what went
 * out. The server says which words are which (`prompt_parts`, `human_prompt_parts`): `questionSource` puts a mark
 * where each value stands, the Markdown is read around the marks, and `asWritten` swaps each mark for its value as
 * text. The value never passes through the Markdown reader, so nothing in it is read as Markdown.
 *
 * No JSX and no imports: the backend's tests run this file in node, and cloud's Vitest can too.
 */

/** One part of a question: the author's words, or a value the run filled in (`filled`). */
export type QuestionPart = { text: string; filled?: boolean };

/** A value's place in the Markdown: its index between two private-use characters, which no Markdown rule reads. */
const OPEN = '\uE000';
const CLOSE = '\uE001';
const MARK = /\uE000(\d+)\uE001/g;

function markOf(index: number): string {
    return `${OPEN}${index}${CLOSE}`;
}

/**
 * The question `text` as Markdown with a mark where each filled value stands, and the values in order; null unless
 * `parts` is a list of parts that spells `text` exactly and fills in at least one value. Parts read for another
 * question (a page that kept them while its run moved on) are never used: the page draws `text` as it did.
 */
export function questionSource(text: string, parts: unknown): { source: string; values: string[] } | null {
    if (!Array.isArray(parts) || parts.length === 0) return null;
    let source = '';
    let joined = '';
    const values: string[] = [];
    for (const part of parts) {
        if (!part || typeof part !== 'object' || typeof (part as QuestionPart).text !== 'string') return null;
        const { text: piece, filled } = part as QuestionPart;
        joined += piece;
        if (filled === true) {
            source += markOf(values.length);
            values.push(piece);
        } else if (piece.includes(OPEN) || piece.includes(CLOSE)) {
            return null; // words that hold a mark's own characters could not be told from a mark
        } else {
            source += piece;
        }
    }
    return values.length > 0 && joined === text ? { source, values } : null;
}

type Node = {
    type: string;
    value?: string;
    url?: string;
    title?: string | null;
    alt?: string | null;
    children?: Node[];
    data?: Record<string, unknown>;
};

/**
 * A remark plugin: each mark in the Markdown read from `questionSource` becomes its value, as written. In text, a
 * `span` of the value's own text whose lines are kept (`whitespace-pre-wrap`), marked `data-as-written`; in code, a
 * link's address or an image's words, the value's text in place. It runs before `keepLineBreaks`, which then never
 * splits a value: a value is no text node of the tree.
 */
export function asWritten(values: string[]) {
    const put = (s: string) => s.replace(MARK, (_, i: string) => values[Number(i)] ?? '');
    const walk = (node: Node) => {
        for (const key of ['url', 'title', 'alt'] as const) {
            const said = node[key];
            if (typeof said === 'string' && said.includes(OPEN)) node[key] = put(said);
        }
        if (node.type !== 'text' && typeof node.value === 'string' && node.value.includes(OPEN)) {
            node.value = put(node.value);
        }
        if (!node.children) return;
        node.children = node.children.flatMap((child): Node[] => {
            if (child.type !== 'text' || !child.value?.includes(OPEN)) {
                walk(child);
                return [child];
            }
            const out: Node[] = [];
            let at = 0;
            for (const found of child.value.matchAll(MARK)) {
                const start = found.index ?? 0;
                if (start > at) out.push({ type: 'text', value: child.value.slice(at, start) });
                out.push({
                    type: 'asWritten',
                    data: {
                        hName: 'span',
                        hProperties: { className: ['whitespace-pre-wrap'], dataAsWritten: '' },
                        hChildren: [{ type: 'text', value: values[Number(found[1])] ?? '' }],
                    },
                });
                at = start + found[0].length;
            }
            if (at < child.value.length) out.push({ type: 'text', value: child.value.slice(at) });
            return out;
        });
    };
    return () => (tree: Node) => walk(tree);
}
