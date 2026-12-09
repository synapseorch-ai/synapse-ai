/*
 * A person's question as the run asks it (F1828): the author's words as Markdown, keeping each line as written (U70),
 * and each value the run filled in as written, character for character. A draft with `**` marks read bold on the
 * approval card while the send sent the marks, so what the person approved was not what went out.
 *
 * `parts` are the server's (`prompt_parts` live, `human_prompt_parts` on a run's read): used only when they spell
 * `text`, else the words are drawn as they always were.
 */
import { Markdown, questionSource } from '@/components/ui';

export function Question({ text, parts, className }: { text: string; parts?: unknown; className?: string }) {
    const filled = questionSource(text, parts);
    return filled
        ? <Markdown breaks values={filled.values} className={className}>{filled.source}</Markdown>
        : <Markdown breaks className={className}>{text}</Markdown>;
}
