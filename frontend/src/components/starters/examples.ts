/*
 * Home's examples for a new person (F1800): one press each runs a real workflow on made-up data.
 *
 * They are one workflow, "Office helper": it decides what came in, then does that job. One and not one each, because a
 * small plan allows few workflows, and trying the examples must not use them up. It calls no tool and no app, so it
 * can send and change nothing; it names no model, so it runs on the workspace's own. It stays in Workflows, and takes
 * a person's own text as it takes these.
 *
 * Self-contained (types only are imported), so a test runs it in node.
 */
import type { Orchestration } from '@/types/orchestration';

export type Example = {
    id: string;
    title: string;
    /** What it does, in one short line. */
    line: string;
    /** The job of the Office helper's it shows. */
    route: string;
    /** The made-up text the run is given. Short: a phone shows it whole above the result. */
    input: string;
};

export const EXAMPLES: Example[] = [
    {
        id: 'reply',
        title: 'Answer a customer',
        line: 'Works out the price and writes the reply',
        route: 'reply',
        input: `Email to Harbor & Pine Catering, from Maya:
Hi! Could you do lunch for 40 people next Thursday? Three of us are vegan. What would it cost with coffee?

Our price list:
Lunch buffet, vegan included: $24 a person
Coffee and tea: $4 a person
Delivery: $35, free for orders over $500`,
    },
    {
        id: 'invoice',
        title: 'Check an invoice',
        line: 'Finds what doesn’t match the order',
        route: 'check',
        input: `Our order to Elm Street Supplies:
10 folding tables at $45
40 chairs at $12

Their invoice:
10 folding tables at $45: $450
44 chairs at $12: $528
Delivery: $30
Total: $1,008`,
    },
    {
        id: 'notes',
        title: 'Turn notes into tasks',
        line: 'Who does what, and by when',
        route: 'tasks',
        input: `Notes from Monday’s meeting:
Website photos are out of date. Priya books the photographer by Wednesday.
New menu is late. Tom finishes it on Friday, then Priya sends it to print.
Two customers asked about their invoices. Nobody has picked this up.
The van needs its service this month. Tom calls the garage.`,
    },
    {
        id: 'feedback',
        title: 'Sum up feedback',
        line: 'What customers said, and what to fix first',
        route: 'sum_up',
        input: `This week’s comments:
“Lovely food, but it came 40 minutes late.”
“Best vegan lunch we’ve had at the office.”
“Late again. We started the meeting without it.”
“Could you label the allergens on each tray?”
“Great coffee, and the driver was very kind.”
“Arrived late and the soup was cold.”
“Allergy labels please, two of us can’t eat nuts.”`,
    },
];

/** Asked of every job: the result is read on a phone, by someone who wants the answer and not a report. */
const PLAINLY = 'Use only what the text says. Plain words, short lines, no heading, no table, no closing remark. '
    + 'Write each list item on its own line, starting with "- ".';

const job = (id: string, name: string, place: number, ask: string) => ({
    id,
    name,
    type: 'llm' as const,
    prompt_template: `${ask}\n${PLAINLY}\n\nThe text:\n{{ state.user_input }}`,
    output_key: 'result',
    position_x: 360,
    position_y: place * 150,
});

/**
 * The workflow every example runs. `example` marks a workspace's copy where the server gives workflows their ids
 * (`helperIn`); where the id is the sender's, the id does.
 */
export const OFFICE_HELPER = {
    id: 'example_office_helper',
    example: 'office-helper',
    name: 'Office helper',
    description: 'Paste in an email, an invoice, meeting notes or comments. It works out which it is and does the job: '
        + 'writes the reply, checks the invoice, lists the tasks, or sums it up. It sends nothing.',
    entry_step_id: 'decide',
    result_key: 'result',
    state_schema: {},
    max_total_turns: 100,
    timeout_minutes: 30,
    trigger: 'manual' as const,
    steps: [
        {
            id: 'decide',
            name: 'Work out what it is',
            type: 'evaluator' as const,
            input_keys: ['user_input'],
            evaluator_prompt: 'Decide which kind of text came in, by what it is, not by what it mentions.',
            route_map: { reply: 'reply', check: 'check', tasks: 'tasks', sum_up: 'sum_up' },
            route_descriptions: {
                reply: 'A message or an email someone wrote to us that needs an answer',
                check: 'An invoice or a bill, alone or beside the order it is for',
                tasks: 'Notes from a meeting or a call, with things people will do',
                sum_up: 'Comments, reviews or survey answers, and any other text',
            },
            fallback_route: 'sum_up',
            position_x: 0,
            position_y: 225,
        },
        job('reply', 'Write the reply', 0,
            'Write the reply to this message, ready to send. Answer every question in it. If there are prices, work '
            + 'out the total and show how in one line. Never promise a date or a thing the text does not confirm: say '
            + 'it will be confirmed. Give the email’s body only, with no subject line, signed with the business’s name '
            + 'if the text gives it.'),
        job('check', 'Check the invoice', 1,
            // Every line is gone through and the verdict comes last: a model that does not think first, asked for the
            // verdict first or only for what is wrong, gave the wrong sum or missed a charge.
            'Check this invoice. Go through it one line at a time, against the order if it is there, with one short list '
            + 'item for each line and for the total, like these: “6 desks at $50: right”, “9 lamps, 7 ordered: 2 × $5 = '
            + '$10 over”, “Setup fee, not ordered: $20 over”, “Total: adds up”, “Total: the lines add up to $300, not '
            + '$340: $40 over”. Then add up what is over and under, and end with one line in bold, in these words and no '
            + 'more: “Don’t pay it yet: it is $X over.” (or under), or “It is right: pay it.”'),
        job('tasks', 'List the tasks', 2,
            'List every task in these notes, one list item each: the person’s name in bold, what they do, and by when. '
            + 'Keep the order things must happen in. Put a task nobody has taken first, with **No one yet** in place of '
            + 'the name.'),
        job('sum_up', 'Sum it up', 3,
            // Praise has no number: what counts as praise is a judgement, and the count came out differently each time.
            'Sum this up. Start with one line in bold: the thing that matters most. Then a list of up to three points, '
            + 'problems only if there are any, the most common first, each with how many said it. If there is praise, one '
            + 'more list item starting “They liked:”, with no number. End with one line starting “Fix first:” if '
            + 'something needs fixing.'),
    ],
};

type Kept = Pick<Orchestration, 'id' | 'name'> & { example?: unknown };

/** The workspace's Office helper, whatever it has been renamed to; never another workflow that shares its name. */
export function helperIn<W extends Kept>(workflows: readonly W[]): W | undefined {
    return workflows.find((w) => w.example === OFFICE_HELPER.example || w.id === OFFICE_HELPER.id);
}

/**
 * Whether a run has ever finished here, from the newest runs: `null` while the list is unread, which is never "none"
 * (F1611). A full page (`page` long) with none finished says nothing of the runs before it, so it counts as finished:
 * a workspace that busy is not a new one.
 */
export function hasFinishedRun(runs: readonly { status?: string | null }[] | null, page: number): boolean | null {
    if (!runs) return null;
    return runs.length >= page || runs.some((r) => r.status === 'completed');
}

/** Where an example's run stands, for its panel. */
export function standing(run: { status?: string | null; waitingForHuman?: boolean } | null): 'running' | 'done' | 'stopped' | 'waiting' {
    if (run?.status === 'completed') return 'done';
    if (run?.status === 'failed' || run?.status === 'cancelled') return 'stopped';
    // Only a copy its person has changed can ask something: the one made here has no Human step.
    if (run?.status === 'paused') return 'waiting';
    return 'running';
}
