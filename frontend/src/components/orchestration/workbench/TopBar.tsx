'use client';
/**
 * The open canvas's floating bar (Prototype 4, D204): back, the name, the save
 * state on the left; what to check, Change with AI, Run now or Stop, help and
 * ⋯ on the right. Two floating groups over the canvas, not a header.
 */
import { useLayoutEffect, useRef, useState } from 'react';
import * as RPopover from '@radix-ui/react-popover';
import { AlertTriangle, ArrowLeft, ChevronDown, ClipboardList, Clock, MoreHorizontal, Play, Save, SlidersHorizontal, Square } from 'lucide-react';
import {
    Button, Hint, Mark, Menu, MenuItem, MenuLabel, MenuSeparator, PageHeaderSlot, Spinner, Textarea, buttonStyles,
} from '@/components/ui';
import { cn } from '@/lib/cn';
import type { WorkbenchIssue, WorkbenchMenuItem, WorkbenchRunPhase } from './types';

/** How much wider the row must grow than where the bar was squeezed before its labels come back (F1695). */
const UNSQUEEZE_PX = 160;

/** One floating group: the surface, a hairline and the shadow, as every piece of chrome on the canvas. */
export const FLOAT = 'rounded-[10px] border border-border bg-surface shadow-elevated';

export function TopBar({
    name, onRename, onBack, readOnly = false, switcher,
    dirty, saving, onSave, saveProblem,
    issues, onIssue,
    onChangeWithAI,
    phase, onRun, onStop, blocked, runInput, lastRun,
    menu, onOpenSettings, settingsOpen, board,
    phone, compact, insetRight,
}: {
    name: string;
    onRename: (name: string) => void;
    onBack: () => void;
    /** A viewer: the name is text, and nothing that saves, runs or changes the workflow shows. */
    readOnly?: boolean;
    switcher?: React.ReactNode;
    dirty: boolean;
    saving: boolean;
    onSave: () => void;
    /** A refused save's state, "Changed elsewhere" / "Deleted elsewhere", in place of "Unsaved changes" (F871). */
    saveProblem?: string | null;
    issues: WorkbenchIssue[];
    onIssue: (issue: WorkbenchIssue) => void;
    onChangeWithAI?: () => void;
    phase: WorkbenchRunPhase;
    onRun: () => void;
    onStop: () => void;
    /** Errors that stop a run: Run now looks disabled and says how many. */
    blocked: number;
    /**
     * The run's input, behind Run now's chevron. Run now sends it as it stands; when the workflow reads it
     * (`needed`) and there is none, it opens the box instead (F1888).
     */
    runInput?: { value: string; onChange: (value: string) => void; note?: string; estimate?: React.ReactNode; needed?: boolean };
    /** Last run: show each step's time from the last run on the steps (M3a-2). */
    lastRun?: { shown: boolean; onShow: (shown: boolean) => void; loading?: boolean };
    menu: WorkbenchMenuItem[];
    onOpenSettings: () => void;
    settingsOpen: boolean;
    /** The workflow's board (BOARD1b): its live cards, whether the card shows it, and opening it. */
    board?: { count: number; open: boolean; onOpen: () => void };
    phone: boolean;
    /** Less room: labels give way to icons. */
    compact: boolean;
    insetRight: number;
}) {
    const live = phase === 'running' || phase === 'paused';
    const errors = issues.filter((i) => i.severity === 'error');
    const warnings = issues.filter((i) => i.severity === 'warning');
    const ordered = [...errors, ...warnings];

    // Save is never under the right-hand bar (F1695): with something to check, Board and Last run beside a long
    // name, the right bar took the row and the left bar's name and Save slid beneath it, so a click on Save landed on
    // the other bar. Measured, never guessed from the width: while the left bar's content overflows it, the right bar
    // first shows its icons alone (and the save state its button alone), and if that is still not enough, or on a
    // phone where its labels are already gone, it moves to a line of its own under the left bar. It comes back once
    // the row is well wider than where it was squeezed.
    const rowRef = useRef<HTMLDivElement>(null);
    const leftRef = useRef<HTMLDivElement>(null);
    const squeezedAt = useRef(0);
    const [squeeze, setSqueeze] = useState<0 | 1 | 2>(0);
    const hasBoard = !!board;
    const hasLastRun = !!lastRun;
    useLayoutEffect(() => {
        const row = rowRef.current;
        const left = leftRef.current;
        if (!row || !left) return;
        const check = () => {
            if (squeeze < 2 && left.scrollWidth > left.clientWidth + 1) {
                if (squeeze === 0) squeezedAt.current = row.clientWidth;
                setSqueeze(phone || squeeze === 1 ? 2 : 1);
            } else if (squeeze > 0 && row.clientWidth > squeezedAt.current + UNSQUEEZE_PX) {
                setSqueeze(0);
            }
        };
        check();
        const watch = new ResizeObserver(check);
        watch.observe(row);
        return () => watch.disconnect();
    }, [squeeze, phone, name, dirty, saveProblem, ordered.length, hasBoard, hasLastRun, compact]);
    const squeezed = squeeze > 0;
    const tight = compact || squeezed;

    return (
        <div
            ref={rowRef}
            className={cn(
                'nokey pointer-events-none absolute left-2 top-2 z-10 flex items-start justify-between gap-2 md:left-3 md:top-3',
                squeeze === 2 && 'flex-wrap',
            )}
            style={{ right: (phone ? 8 : 12) + insetRight }}
        >
            {/* Left: back, the name (and the switcher), the save state */}
            <div ref={leftRef} data-canvas-chrome="bar" className={cn(FLOAT, 'pointer-events-auto flex h-10 min-w-0 items-center gap-0.5 p-1 md:h-[42px]')}>
                <button
                    type="button"
                    onClick={onBack}
                    aria-label="Back"
                    title="Back to all workflows and runs"
                    className={buttonStyles({ variant: 'ghost', size: 'sm', iconOnly: true })}
                >
                    <ArrowLeft className="size-4" aria-hidden />
                </button>
                <span className="mx-1 h-5 w-px shrink-0 bg-border" aria-hidden />
                {/* Always a field, as it was: type to rename, and ⌘S inside it saves the name.
                    A viewer reads it as text. */}
                {readOnly ? (
                    <span className="max-w-[min(300px,34vw)] truncate px-2 text-sm font-semibold tracking-[-0.01em] text-text" translate="no">
                        {name || 'Untitled workflow'}
                    </span>
                ) : (
                <input
                    aria-label="Workflow name"
                    data-tour="canvas-name"
                    placeholder="Workflow name"
                    value={name}
                    onChange={(e) => onRename(e.target.value)}
                    spellCheck={false}
                    className={cn(
                        'field-sizing-content h-8 min-w-[6ch] rounded-md border border-transparent bg-transparent px-2 text-sm font-semibold tracking-[-0.01em] text-text outline-none',
                        'max-w-[min(300px,34vw)] truncate hover:border-border focus:border-accent',
                    )}
                    data-no-focus-ring
                />
                )}
                {switcher}
                {!readOnly && <>
                <span className="mx-1 h-5 w-px shrink-0 bg-border" aria-hidden />
                {!phone && !squeezed && (
                    <span className={cn('hidden whitespace-nowrap px-1 text-xs lg:inline', saveProblem ? 'font-medium text-danger' : 'text-text-faint')} aria-live="polite">
                        {saveProblem ?? (dirty ? 'Unsaved changes' : 'Saved')}
                    </span>
                )}
                <Button
                    size="sm"
                    variant={dirty ? 'secondary' : 'ghost'}
                    onClick={onSave}
                    disabled={saving}
                    title={dirty ? 'Unsaved changes (Ctrl+S)' : 'Saved (Ctrl+S)'}
                    iconOnly={phone}
                    aria-label={phone ? 'Save' : undefined}
                    className="shrink-0"
                >
                    {saving ? <Spinner size={16} /> : <Save className="size-3.5" aria-hidden />}
                    {!phone && 'Save'}
                    {dirty && <span className="size-1.5 rounded-full bg-accent" aria-label="Unsaved changes" />}
                </Button>
                </>}
            </div>

            {/* Right: what to check, Change with AI, Run now or Stop, help, ⋯ */}
            <div data-canvas-chrome="bar" className={cn(FLOAT, 'pointer-events-auto flex h-10 shrink-0 items-center gap-1 p-1 md:h-[42px]', squeeze === 2 && 'ml-auto')}>
                {ordered.length > 0 && !live && !readOnly && (
                    <Menu
                        align="end"
                        trigger={
                            <button
                                type="button"
                                aria-label={phone || tight ? `${ordered.length} to check` : undefined}
                                className={cn(buttonStyles({ variant: 'ghost', size: 'sm' }), 'gap-1.5 font-medium text-text')}
                            >
                                <span className="grid size-[18px] place-items-center rounded-full bg-text text-[11px] font-bold leading-none text-bg" aria-hidden>
                                    !
                                </span>
                                {!phone && !tight && <span>{ordered.length} to check</span>}
                            </button>
                        }
                    >
                        <MenuLabel>
                            {ordered.length === 1 ? 'One thing to check' : `${ordered.length} things to check`}
                            {errors.length > 0 ? ' before it can run' : ''}
                        </MenuLabel>
                        {ordered.map((issue, i) => (
                            <MenuItem key={i} icon={AlertTriangle} onSelect={() => onIssue(issue)}>
                                <span className="min-w-0">
                                    <span className="block truncate text-text">
                                        {issue.stepName ? `${issue.stepName}: ` : ''}{issue.message}
                                    </span>
                                    <span className="block text-2xs text-text-faint">
                                        {issue.severity === 'error' ? 'Error' : 'Warning'}
                                        {issue.stepId ? ' · open the step' : ' · open workflow settings'}
                                    </span>
                                </span>
                            </MenuItem>
                        ))}
                    </Menu>
                )}
                {!phone && (
                    <button
                        type="button"
                        onClick={onOpenSettings}
                        aria-pressed={settingsOpen}
                        data-tour="canvas-settings"
                        aria-label={tight ? 'Workflow settings' : undefined}
                        title="Workflow settings"
                        className={cn(
                            buttonStyles({ variant: 'ghost', size: 'sm', iconOnly: tight }),
                            settingsOpen && 'bg-surface-2 text-text',
                        )}
                    >
                        <SlidersHorizontal className="size-3.5" aria-hidden />
                        {!tight && 'Workflow settings'}
                    </button>
                )}
                {board && !phone && (
                    <button
                        type="button"
                        onClick={board.onOpen}
                        aria-pressed={board.open}
                        aria-label={tight ? `Board, ${board.count} open` : undefined}
                        title="This workflow's board"
                        className={cn(
                            buttonStyles({ variant: 'ghost', size: 'sm', iconOnly: tight }),
                            board.open && 'bg-surface-2 text-text',
                        )}
                    >
                        <ClipboardList className="size-3.5" aria-hidden />
                        {!tight && <>Board <span className="tabular-nums text-text-faint">· {board.count}</span></>}
                    </button>
                )}
                {lastRun && !phone && (
                    <button
                        type="button"
                        onClick={() => lastRun.onShow(!lastRun.shown)}
                        aria-pressed={lastRun.shown}
                        aria-busy={lastRun.loading || undefined}
                        aria-label={tight ? 'Last run' : undefined}
                        title="Show each step's time from the last run"
                        className={cn(
                            buttonStyles({ variant: 'ghost', size: 'sm', iconOnly: tight }),
                            lastRun.shown && 'bg-surface-2 text-text',
                        )}
                    >
                        {lastRun.loading ? <Spinner size={14} /> : <Clock className="size-3.5" aria-hidden />}
                        {!tight && 'Last run'}
                    </button>
                )}
                {onChangeWithAI && !phone && !readOnly && (
                    <Button
                        size="sm"
                        variant="ghost"
                        onClick={onChangeWithAI}
                        aria-label={tight ? 'Change with AI' : undefined}
                        data-tour="canvas-change-ai"
                        title={tight ? 'Change with AI' : undefined}
                        className="text-text"
                    >
                        <Mark size={20} compact={false} className="-my-0.5 text-accent" />
                        {!tight && 'Change with AI'}
                    </Button>
                )}
                {readOnly ? null : live ? (
                    <Button size="sm" variant="secondary" onClick={onStop}>
                        <Square className="size-3.5" aria-hidden /> Stop
                    </Button>
                ) : (
                    <RunNow
                        onRun={onRun}
                        blocked={blocked}
                        phone={phone}
                        runInput={runInput}
                    />
                )}
                <PageHeaderSlot />
                <Menu
                    align="end"
                    trigger={
                        <button
                            type="button"
                            aria-label="More actions"
                            title="More actions"
                            className={buttonStyles({ variant: 'ghost', size: 'sm', iconOnly: true })}
                        >
                            <MoreHorizontal className="size-4" aria-hidden />
                        </button>
                    }
                >
                    <MenuItem icon={SlidersHorizontal} onSelect={onOpenSettings}>Workflow settings</MenuItem>
                    {phone && board && <MenuItem icon={ClipboardList} onSelect={board.onOpen}>Board · {board.count}</MenuItem>}
                    {phone && onChangeWithAI && !readOnly && <MenuItem icon={MarkIcon} onSelect={onChangeWithAI}>Change with AI</MenuItem>}
                    {phone && lastRun && (
                        <MenuItem icon={Clock} onSelect={() => lastRun.onShow(!lastRun.shown)}>
                            {lastRun.shown ? 'Hide last run' : 'Show last run'}
                        </MenuItem>
                    )}
                    {menu.map((item) => (
                        <MenuEntry key={item.id} item={item} />
                    ))}
                </Menu>
            </div>
        </div>
    );
}

function MenuEntry({ item }: { item: WorkbenchMenuItem }) {
    return (
        <>
            {item.separatorBefore && <MenuSeparator />}
            <MenuItem icon={item.icon} tone={item.danger ? 'danger' : 'default'} disabled={item.disabled} onSelect={item.onSelect}>
                {item.label}
            </MenuItem>
        </>
    );
}

/** The mark at a menu icon's size; below 20 px it takes its two-dot form, as everywhere (D213). */
function MarkIcon({ className }: { className?: string }) {
    return <Mark size={16} className={cn('text-accent', className)} />;
}

/**
 * Run now, split (Naveen, M3a-1 review): the button runs at once with the input
 * as it stands, and the chevron beside it opens the input, with a Run of its own.
 * None is fine for a workflow that reads none; one that does is asked for it
 * first (F1888), since a run with nothing in it still pays for its model calls. The input sat under the old canvas, on the Run Log tab.
 */
function RunNow({ onRun, blocked, phone, runInput }: {
    onRun: () => void;
    blocked: number;
    phone: boolean;
    runInput?: { value: string; onChange: (value: string) => void; note?: string; estimate?: React.ReactNode; needed?: boolean };
}) {
    const [open, setOpen] = useState(false);
    const text = runInput?.value.trim() ?? '';
    const hint = blocked > 0
        ? `Fix ${blocked} problem${blocked === 1 ? '' : 's'} first`
        : text ? `Runs with “${text.length > 60 ? `${text.slice(0, 60)}…` : text}”` : null;
    const asks = blocked === 0 && !!runInput?.needed && !text;
    const run = () => {
        setOpen(false);
        onRun();
    };
    return (
        // Stretched, so the chevron takes Run now's height: the kit's icon size is 2px shorter.
        <div className="flex items-stretch">
            <Hint content={hint}>
                <Button
                    size="sm"
                    variant="primary"
                    onClick={asks ? () => setOpen(true) : onRun}
                    aria-haspopup={asks ? 'dialog' : undefined}
                    aria-disabled={blocked > 0 || undefined}
                    data-tour="canvas-run"
                    // One name at every width: a phone shows the shorter word.
                    aria-label={phone ? 'Run now' : undefined}
                    className={cn(runInput && 'rounded-r-none', blocked > 0 && 'opacity-50')}
                >
                    <Play className="size-3.5" aria-hidden /> {phone ? 'Run' : 'Run now'}
                </Button>
            </Hint>
            {runInput && (
                <RPopover.Root open={open} onOpenChange={setOpen}>
                    <RPopover.Trigger asChild>
                        <button
                            type="button"
                            aria-label="Run with input"
                            title="Run with input"
                            className={cn(
                                buttonStyles({ variant: 'primary', size: 'sm', iconOnly: true }),
                                'h-auto w-6 rounded-l-none border-l border-accent-fg/25',
                                blocked > 0 && 'opacity-50',
                            )}
                        >
                            <ChevronDown className="size-3.5" aria-hidden />
                        </button>
                    </RPopover.Trigger>
                    <RPopover.Portal>
                        <RPopover.Content
                            align="end"
                            sideOffset={8}
                            collisionPadding={8}
                            className="nokey z-50 w-96 max-w-[calc(100vw-16px)] rounded-lg border border-border-strong bg-surface p-3 shadow-elevated"
                        >
                            <label htmlFor="workbench-run-input" className="mb-1.5 block text-sm font-medium text-text">
                                Input for this run
                            </label>
                            {/* Grows with its lines (Naveen, M3a-1 review), to about eight, then
                                scrolls. Enter runs, as the old input did; Shift+Enter is a new line. */}
                            <Textarea
                                id="workbench-run-input"
                                aria-label="Initial input for this run"
                                size="sm"
                                rows={2}
                                autoFocus
                                value={runInput.value}
                                onChange={(e) => runInput.onChange(e.target.value)}
                                placeholder="Initial input for the workflow..."
                                className="field-sizing-content max-h-48 min-h-[3.25rem] resize-none"
                                onKeyDown={(e) => {
                                    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                                        e.preventDefault();
                                        run();
                                    }
                                }}
                            />
                            {asks && (
                                <p className="mt-2 text-xs leading-relaxed text-text-muted">
                                    This workflow reads its input. Run without any and its steps have nothing to work on.
                                </p>
                            )}
                            {runInput.note && (
                                <p className="mt-2 text-xs leading-relaxed text-text-muted">{runInput.note}</p>
                            )}
                            {runInput.estimate && <div className="mt-2">{runInput.estimate}</div>}
                            <div className="mt-2.5 flex items-center justify-between gap-3">
                                <span className="text-xs text-text-faint">
                                    <kbd className="rounded border border-border px-1 font-mono text-2xs">Enter</kbd> to run,{' '}
                                    <kbd className="rounded border border-border px-1 font-mono text-2xs">Shift Enter</kbd> for a new line
                                </span>
                                <Button size="sm" variant="primary" onClick={run} aria-disabled={blocked > 0 || undefined}>
                                    <Play className="size-3.5" aria-hidden /> Run
                                </Button>
                            </div>
                        </RPopover.Content>
                    </RPopover.Portal>
                </RPopover.Root>
            )}
        </div>
    );
}
