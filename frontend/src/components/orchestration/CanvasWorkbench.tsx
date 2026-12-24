'use client';
/* eslint-disable @typescript-eslint/no-explicit-any */
/**
 * The open canvas (Prototype 4, D204, M3a): the workflow editor as a surface
 * the graph fills edge to edge, with everything else floating over it.
 *
 * - a bar at the top: back, the name, the save state; what to check, Change
 *   with AI, Run now or Stop, help, ⋯
 * - a setup card at the right that holds a step's whole setup, or the
 *   workflow's settings; a bottom sheet on a phone
 * - a toolbar over the selected step; a dock (Add step, Tidy up, Undo, Redo);
 *   zoom and Fit at the bottom right, with a minimap that is off until asked for
 * - the run strip at the bottom left, opening the run's log above it
 * - the live run on the graph (D211, M3a-2): the working step glows by who does
 *   the work, a step waiting on a person pulses amber, and a signal travels the
 *   connection each step came along (`workbench/signals.ts`, `SignalEdge`)
 *
 * Built once, in the synced folder: OSS's editor uses it now and cloud's in
 * M3b. The workbench owns the layout and the canvas's behaviour; each product
 * supplies what is its own — the step panel with its product props, the
 * settings it has, the run's strip and log, the ⋯ entries. The classic
 * `WorkflowCanvas` is unchanged beside it and shares its graph
 * (`useWorkflowGraph`).
 */
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import {
    Background,
    BackgroundVariant,
    MiniMap,
    NodeToolbar,
    Position,
    ReactFlow,
    ReactFlowProvider,
    useReactFlow,
    type Node,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Copy, Flag, Trash2 } from 'lucide-react';
import { CommandPalette, IconButton, useCanvasMode, usePersisted, useRegisterCommands } from '@/components/ui';
import { cn } from '@/lib/cn';
import { KNOWLEDGE_STEP_TYPES, type Orchestration, type StepConfig, type StepType } from '@/types/orchestration';
import { stepResult, type RunRecord, type StepTime } from '../run/model';
import { canvasFlags } from './canvasFlags';
import { ROLE_FILL, stepRole } from './roles';
import { nodeTypes, useWorkflowGraph, type RunStepStatus } from './useWorkflowGraph';
import { readsRunInput } from './graph';
import { validateOrchestration } from './validate';
import { Dock, ZoomCluster } from './workbench/Controls';
import {
    CARD_DEFAULT, CARD_MAX, CARD_MIN, PHONE_QUERY, fitPadding, freeRect, panToFit, tierOf, type Rect,
} from './workbench/geometry';
import { useElementBox, useMediaQuery, useReducedMotion } from './workbench/hooks';
import { SetupCard } from './workbench/SetupCard';
import { StepResultCard } from './workbench/StepResultCard';
import { signalEdgeTypes, useRunEdges } from './workbench/signals';
import { stepCommandGroups, TRANSFORM_NEEDS_CODE } from './workbench/stepCommands';
import { FLOAT, TopBar } from './workbench/TopBar';
import type { WorkbenchIssue, WorkbenchMenuItem, WorkbenchRunPhase } from './workbench/types';
import { EditorBoundary } from './EditorBoundary';
import type { ShapeNotes } from './readOrchestration';

export type { WorkbenchIssue, WorkbenchMenuItem, WorkbenchRunPhase };

/** The space a fit was made for: the canvas's size, and what a shell panel covers at its right. */
export interface CanvasSpace { width: number; height: number; inset: number }
const sameSpace = (a: CanvasSpace, b: CanvasSpace) => a.width === b.width && a.height === b.height && a.inset === b.inset;

/**
 * Where the canvas stood: its pan and zoom. `fittedIn`, while the view is still the canvas's own fit and not a place
 * the person chose: a tab that comes back to another space is fitted again (F1811).
 */
export interface CanvasViewport { x: number; y: number; zoom: number; fittedIn?: CanvasSpace | null }

export interface CanvasWorkbenchProps {
    /**
     * Where to stand on open instead of fitting the workflow: a tab coming back keeps its place
     * (TABS1 v2, Naveen). Told where it stood when it closes (`onViewport`).
     */
    viewport?: CanvasViewport | null;
    onViewport?: (viewport: CanvasViewport) => void;
    orchestration: Orchestration;
    /** Every edit: the canvas's, the name's, the toolbar's. The host records it for undo. */
    onChange: (next: Orchestration) => void;
    agents: any[];
    /** Whether the host has read its agents; until it has, no step's agent is called missing (F1785). */
    agentsRead?: boolean;
    /** Workflow id → name, so a Workflow step's card names the workflow it runs (E3). */
    workflowNames?: Record<string, string>;
    /** Retrieve and Ingest are offered only with Knowledge on. */
    knowledgeEnabled?: boolean;
    selectedStepId: string | null;
    onSelectStep: (stepId: string | null) => void;
    /** Whether this workspace's plan runs code (cloud's `features.code_execution`): absent, it does (F882). */
    canRunCode?: boolean;
    /** The step's setup, as the product renders it: `StepConfigPanel frame="card"` with its own props. */
    renderStep: (step: StepConfig) => React.ReactNode;
    /** The workflow's settings, as the product composes them (`WorkflowSettingsPanel` and its sections). */
    renderSettings: (close: () => void) => React.ReactNode;
    /** Open the settings when the workflow opens: a link that came for them (a run's "Raise the cap", CAP1). */
    settingsAtOpen?: boolean;
    /**
     * The workflow's board, while Boards are on (BOARD1b): its live card count for the bar's "Board" button, and
     * the board in the card (`BoardPanel` from `components/boards`). Absent: no button.
     */
    board?: { count: number; render: (close: () => void) => React.ReactNode };
    /** The step toolbar's actions, the same ones the panel and ⌘D use. */
    stepActions: {
        duplicate: (stepId: string) => void;
        setEntry: (stepId: string) => void;
        remove: (stepId: string) => void;
    };
    history: { undo: () => void; redo: () => void; canUndo: boolean; canRedo: boolean };
    save: { dirty: boolean; saving: boolean; onSave: () => void; problem?: string | null };
    onBack: () => void;
    /**
     * A person who may look but not change anything (cloud's viewer): no edits on
     * the graph, no step toolbar, no dock tools, and the bar keeps only what reads
     * (Back, the switcher, Workflow settings, Last run, help, ⋯). The product's
     * `renderStep` and `renderSettings` render their own fields read-only.
     */
    readOnly?: boolean;
    /** What the editor read differently from the stored workflow (`readOrchestration`), by step id: said as warnings
     *  until a save writes it back (F1054). */
    shapeNotes?: ShapeNotes;
    /** Beside the name: switch to another workflow. */
    switcher?: React.ReactNode;
    /** The ⋯ menu's entries after Workflow settings. */
    menu: WorkbenchMenuItem[];
    /** Opens the product's builder on this workflow. */
    onChangeWithAI?: () => void;
    /** How much of the window's right edge a shell panel covers (the builder's), so the chrome keeps clear of it. */
    insetRight?: number;
    run: {
        phase: WorkbenchRunPhase;
        stepStatuses?: Record<string, RunStepStatus>;
        stepErrors?: Record<string, string>;
        onRun: () => void;
        onStop: () => void;
        /**
         * The run's input, behind Run now's chevron; `note`, a line under it (what the text becomes);
         * `estimate`, what the run will cost (CE1: `EstimateLine` from `./estimate`).
         */
        input?: { value: string; onChange: (value: string) => void; note?: string; estimate?: React.ReactNode };
        /** Which run is on the canvas: a new value starts its signals afresh (a new run, a reopened one). */
        runKey?: string | number;
        /**
         * The step ids in the order they started this run, one entry per top-level
         * `step_start` (a paused step picking up again is not a new start). Each start
         * sends a signal down the connection it came along.
         */
        trail?: readonly string[];
        /** A reopened run's journal is still catching up: its history lights in place, nothing travels. */
        replaying?: boolean;
        /**
         * The step a person's answer is waiting on. Its card opens by itself, once
         * per question, where the product's `renderStep` shows the question (M3a-2).
         */
        waitingStepId?: string | null;
        /** Which question is open: a new one opens the card again, even on the same step (a loop asks each time round). */
        questionKey?: string | number;
    };
    /** The run strip's content, at the bottom left. */
    runStrip?: React.ReactNode;
    /** The run's log and recent runs, opened from the strip above it. */
    runDrawer?: { open: boolean; content: React.ReactNode };
    /**
     * Last run (D204's bar, M3a-2): each step's state and time — and cost, where
     * the product prices steps — from the run on the canvas or the workflow's
     * newest, and the bar's toggle that shows them on the steps.
     */
    lastRun?: {
        /** By step id (`stepTimes` in `components/run`); `null` while there is nothing to show. */
        steps: Record<string, StepTime> | null;
        shown: boolean;
        onShow: (shown: boolean) => void;
        /** The product is reading the run to show. */
        loading?: boolean;
        /**
         * The run those come from, as far as it is read: each step's result button opens what it holds of that
         * step (F902). Absent, no step has a button.
         */
        record?: Pick<RunRecord, 'history' | 'sharedState' | 'stepUsage'> | null;
        /** That run's page, for the result's "Open the run". */
        runHref?: string | null;
    };
}

export function CanvasWorkbench(props: CanvasWorkbenchProps) {
    return (
        <ReactFlowProvider>
            <Workbench {...props} />
        </ReactFlowProvider>
    );
}

const COARSE = '(pointer: coarse)';
function subscribeCoarse(onChange: () => void) {
    const media = window.matchMedia(COARSE);
    media.addEventListener('change', onChange);
    return () => media.removeEventListener('change', onChange);
}

function Workbench({
    orchestration, onChange, agents, agentsRead = true, workflowNames, knowledgeEnabled = false, canRunCode = true, selectedStepId,
    onSelectStep,
    renderStep, renderSettings, settingsAtOpen = false, board, stepActions, history, save, onBack, readOnly = false, switcher, menu, onChangeWithAI,
    insetRight = 0, run, runStrip, runDrawer, lastRun, viewport, onViewport, shapeNotes,
}: CanvasWorkbenchProps) {
    // The canvas is the page: the shell hides the page header and folds the menu (D204).
    useCanvasMode(true);

    const { fitView, getInternalNode, getViewport, setViewport, zoomIn, zoomOut, zoomTo } = useReactFlow();
    const rootRef = useRef<HTMLDivElement>(null);
    const flowRef = useRef<HTMLDivElement>(null);
    const sheetRef = useRef<HTMLDivElement>(null);
    const dockRef = useRef<HTMLDivElement>(null);
    const box = useElementBox(rootRef);
    const phone = useMediaQuery(PHONE_QUERY);
    const reduced = useReducedMotion();
    const coarsePointer = useSyncExternalStore(subscribeCoarse, () => window.matchMedia(COARSE).matches, () => false);
    // A viewer's canvas is still the page: read-only drops every edit, but keeps
    // the wheel, the drag-to-pan, the zoom floor and the steps' focus that a
    // preview inside a scrolling page gives up.
    const flags = useMemo(() => {
        const base = canvasFlags({ readOnly, showPalette: false, coarsePointer });
        return readOnly
            ? { ...base, nodesFocusable: true, zoomOnScroll: true, preventScrolling: true, panOnDrag: true, minZoom: 0.2 }
            : base;
    }, [readOnly, coarsePointer]);

    // ── The card: a step's setup, or the workflow's settings ──────────────
    const selectedStep = orchestration.steps.find((s) => s.id === selectedStepId) ?? null;
    const [settingsOpen, setSettingsOpen] = useState(settingsAtOpen);
    const [boardOpen, setBoardOpen] = useState(false);
    // Selecting a step shows its setup; the settings give way (adjusted while
    // rendering, not in an effect).
    const [seenSelection, setSeenSelection] = useState(selectedStepId);
    if (seenSelection !== selectedStepId) {
        setSeenSelection(selectedStepId);
        if (selectedStepId && settingsOpen) setSettingsOpen(false);
        if (selectedStepId && boardOpen) setBoardOpen(false);
    }
    // A step's result (F902): it opens in the same card, and a step's setup, the settings or the board take its place.
    const [resultFor, setResultFor] = useState<string | null>(null);
    const record = lastRun?.shown ? lastRun.record ?? null : null;
    const shownResult = resultFor && !selectedStep && !settingsOpen && !boardOpen ? stepResult(record, resultFor) : null;
    const resultStep = shownResult ? orchestration.steps.find((s) => s.id === resultFor) ?? null : null;
    const view: 'step' | 'settings' | 'board' | 'result' | null =
        selectedStep ? 'step' : settingsOpen ? 'settings' : boardOpen && board ? 'board'
            : shownResult && resultStep ? 'result' : null;
    // A step picked for its setup closes its result (adjusted while rendering, as the settings are above).
    if (selectedStepId && resultFor) setResultFor(null);
    const openResult = useCallback((stepId: string) => {
        onSelectStep(null);
        setSettingsOpen(false);
        setBoardOpen(false);
        setResultFor(stepId);
    }, [onSelectStep]);
    const cardOpen = view !== null;
    const sheetBox = useElementBox(sheetRef, cardOpen && phone);
    const dockBox = useElementBox(dockRef);

    const [storedWidth, setStoredWidth] = usePersisted<string>(
        'orch-card-width',
        (raw) => {
            const n = parseInt(raw ?? '');
            return Number.isFinite(n) && n >= CARD_MIN && n <= CARD_MAX ? String(n) : String(CARD_DEFAULT);
        },
        String(CARD_DEFAULT),
    );
    const [dragWidth, setDragWidth] = useState<number | null>(null);
    const cardWidth = dragWidth ?? parseInt(storedWidth);

    const [minimapFlag, setMinimapFlag] = usePersisted<'0' | '1'>('orch-minimap', (raw) => (raw === '1' ? '1' : '0'), '0');
    const minimap = minimapFlag === '1';

    // ── Where the graph can be seen ───────────────────────────────────────
    const localInset = Math.max(0, insetRight - box.right);
    const cardSpace = cardOpen && !phone ? cardWidth : 0;
    const sheetSpace = cardOpen && phone ? sheetBox.height : 0;
    const freeWidth = box.width - localInset - (cardSpace ? cardSpace + 24 : 0);
    const tier = tierOf(freeWidth);
    const live = useRef({ card: cardSpace, sheet: sheetSpace, insetRight });
    useEffect(() => {
        live.current = { card: cardSpace, sheet: sheetSpace, insetRight };
    });
    /** The free rectangle now, measured rather than from the last render (a fit can run before the first measure). */
    const freeNow = useCallback((): { rect: Rect; width: number; height: number; space: CanvasSpace } | null => {
        const el = rootRef.current;
        if (!el) return null;
        const r = el.getBoundingClientRect();
        const inset = Math.max(0, live.current.insetRight - Math.round(window.innerWidth - r.right));
        const rect = freeRect({ width: r.width, height: r.height, ...live.current, insetRight: inset });
        return { rect, width: r.width, height: r.height, space: { width: Math.round(r.width), height: Math.round(r.height), inset } };
    }, []);

    // The space the last fit was made for, while the view is still that fit's. Null once the person has panned, zoomed
    // or moved a step: from then on the view is theirs, and only they move it (F1811).
    const fittedIn = useRef<CanvasSpace | null>(null);
    const fit = useCallback((duration?: number) => {
        const now = freeNow();
        if (!now) return;
        fittedIn.current = now.space;
        fitView({ padding: fitPadding(now.rect, now.width, now.height), duration: reduced ? 0 : duration });
    }, [fitView, freeNow, reduced]);
    // The menu folding, Synapse AI's panel opening or closing, and the window's size all change that space, and a
    // workflow fitted beside the panel stayed that small after the panel closed. A step's card is not among them: it
    // slides the view (below). On a phone an open sheet holds the fit, since the keyboard resizes the window as they type.
    useEffect(() => {
        const was = fittedIn.current;
        if (!was || !box.width || sheetSpace) return;
        if (sameSpace(was, { width: box.width, height: box.height, inset: localInset })) return;
        fit(was.inset === localInset ? 0 : 300);
    }, [box.width, box.height, localInset, sheetSpace, fit]);

    const stepResults = useMemo(() => {
        if (!record) return null;
        const has = new Set(orchestration.steps.filter((st) => stepResult(record, st.id)).map((st) => st.id));
        return has.size ? { has, open: openResult } : null;
    }, [record, orchestration.steps, openResult]);

    // A tab coming back stands where it left, once; every later fit (Fit view, Tidy up) fits.
    const standAt = useRef(viewport ?? null);
    const fitOrStand = useCallback((duration?: number) => {
        const at = standAt.current;
        standAt.current = null;
        const now = freeNow();
        // Unless the view was the canvas's own fit, for a space it no longer has.
        if (at && !(at.fittedIn && now && !sameSpace(at.fittedIn, now.space))) {
            fittedIn.current = at.fittedIn ?? null;
            void setViewport({ x: at.x, y: at.y, zoom: at.zoom });
            return;
        }
        fit(duration);
    }, [fit, freeNow, setViewport]);
    // Told after every pan and zoom, not at unmount: a parent's cleanup runs before its child's.
    const onViewportRef = useRef(onViewport);
    useEffect(() => { onViewportRef.current = onViewport; });
    const movedByHand = useCallback(() => {
        if (!fittedIn.current) return;
        fittedIn.current = null;
        // A step that moved leaves the view where it was, so no move of the view would tell the host.
        onViewportRef.current?.(getViewport());
    }, [getViewport]);

    const graph = useWorkflowGraph({
        orchestration,
        agents,
        agentsRead,
        workflowNames,
        selectedStepId,
        onSelectStep,
        onUpdateOrchestration: onChange,
        runStepStatuses: run.stepStatuses,
        runStepErrors: run.stepErrors,
        runDetail: true,
        stepTimes: lastRun?.shown ? lastRun.steps : null,
        stepResults,
        settled: !(run.phase === 'running' || run.phase === 'paused'),
        flags,
        fit: fitOrStand,
        wrapperRef: flowRef,
    });

    // The live run on the connections: lit while the run is going or waiting,
    // signals travelling once it is past any replay and motion is allowed.
    const runLive = run.phase === 'running' || run.phase === 'paused';
    const edges = useRunEdges(graph.edges, {
        trail: run.trail,
        live: runLive,
        travel: runLive && !run.replaying && !reduced,
        runKey: run.runKey,
    });

    // A question opens its step's card by itself, once. Not while the person is
    // working in the card on something else: the run strip's Answer says it, and
    // takes them there when they are ready.
    const waitingStepId = run.waitingStepId ?? null;
    const questionKey = waitingStepId ? `${run.questionKey ?? ''}:${waitingStepId}` : null;
    const openedFor = useRef<string | null>(null);
    useEffect(() => {
        if (!questionKey || !waitingStepId || openedFor.current === questionKey) return;
        openedFor.current = questionKey;
        const card = rootRef.current?.querySelector('[data-canvas-chrome="card"]');
        const busy = !!card && card.contains(document.activeElement) && selectedStepId !== waitingStepId;
        if (!busy && orchestration.steps.some((s) => s.id === waitingStepId)) onSelectStep(waitingStepId);
    }, [questionKey, waitingStepId, selectedStepId, orchestration.steps, onSelectStep]);

    // The selected step slides into view if the card or the bar would cover it.
    useEffect(() => {
        if (!selectedStepId) return;
        const raf = window.requestAnimationFrame(() => {
            const node = getInternalNode(selectedStepId);
            const now = freeNow();
            if (!node || !now) return;
            const vp = getViewport();
            const x = node.internals.positionAbsolute.x * vp.zoom + vp.x;
            const y = node.internals.positionAbsolute.y * vp.zoom + vp.y;
            const w = (node.measured?.width ?? 200) * vp.zoom;
            const h = (node.measured?.height ?? 90) * vp.zoom;
            // Room above the step for its toolbar.
            const roomy = { ...now.rect, top: now.rect.top + 44 };
            const { dx, dy } = panToFit({ left: x, top: y, right: x + w, bottom: y + h }, roomy);
            if (dx || dy) setViewport({ x: vp.x + dx, y: vp.y + dy, zoom: vp.zoom }, { duration: reduced ? 0 : 200 });
        });
        return () => window.cancelAnimationFrame(raf);
    }, [selectedStepId, cardOpen, cardWidth, phone, sheetBox.height, getInternalNode, getViewport, setViewport, freeNow, reduced]);

    const closeCard = useCallback(() => {
        const was = selectedStepId ?? resultFor;
        setSettingsOpen(false);
        setBoardOpen(false);
        setResultFor(null);
        if (was) {
            if (selectedStepId) onSelectStep(null);
            // Back to the step it was about, as a click on the pane would leave it.
            window.requestAnimationFrame(() => {
                const el = rootRef.current?.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(was)}"]`);
                el?.focus();
            });
        }
    }, [selectedStepId, resultFor, onSelectStep]);

    const openSettings = useCallback(() => {
        onSelectStep(null);
        setBoardOpen(false);
        setResultFor(null);
        setSettingsOpen(true);
    }, [onSelectStep]);

    const openBoard = useCallback(() => {
        onSelectStep(null);
        setSettingsOpen(false);
        setResultFor(null);
        setBoardOpen(true);
    }, [onSelectStep]);

    // Esc closes the card: after an open menu, list or dialog has taken its own
    // Esc (they mark it handled), and after a field gives up the focus.
    useEffect(() => {
        if (!cardOpen) return;
        const onKey = (event: KeyboardEvent) => {
            if (event.key !== 'Escape' || event.defaultPrevented) return;
            const target = event.target as HTMLElement | null;
            const root = rootRef.current;
            if (target && target !== document.body && root && !root.contains(target)) return;
            if (target?.closest?.('input, textarea, select, [contenteditable="true"], .cm-editor')) {
                (document.activeElement as HTMLElement | null)?.blur();
                return;
            }
            closeCard();
        };
        document.addEventListener('keydown', onKey);
        return () => document.removeEventListener('keydown', onKey);
    }, [cardOpen, closeCard]);

    // ── Things to check ───────────────────────────────────────────────────
    // Run now asks for the input first when a step reads it (F1888), on every host: read here, never by each one.
    const runInput = useMemo(
        () => run.input && { ...run.input, needed: readsRunInput(orchestration) },
        [run.input, orchestration],
    );
    const validation = useMemo(
        () => validateOrchestration(orchestration, agentsRead ? agents : undefined),
        [orchestration, agents, agentsRead],
    );
    const issues: WorkbenchIssue[] = useMemo(() => [
        ...(shapeNotes?.[''] ?? []).map((message) => ({ severity: 'warning' as const, message, stepId: null })),
        ...validation.global.map((i) => ({ ...i, stepId: null })),
        ...Object.entries(shapeNotes ?? {}).filter(([stepId]) => stepId).flatMap(([stepId, list]) => {
            const step = orchestration.steps.find((s) => s.id === stepId);
            return list.map((message) => ({ severity: 'warning' as const, message, stepId, stepName: step?.name || stepId }));
        }),
        ...Object.entries(validation.byStep).flatMap(([stepId, list]) => {
            const step = orchestration.steps.find((s) => s.id === stepId);
            return list.map((i) => ({ ...i, stepId, stepName: step?.name || stepId }));
        }),
    ], [validation, orchestration.steps, shapeNotes]);
    const onIssue = useCallback((issue: WorkbenchIssue) => {
        if (issue.stepId) onSelectStep(issue.stepId);
        else openSettings();
    }, [onSelectStep, openSettings]);

    // ── Adding steps: the dock's list, and the same items in the app's ⌘K ─
    const hiddenTypes = knowledgeEnabled ? undefined : KNOWLEDGE_STEP_TYPES;
    const [picker, setPicker] = useState(false);
    const addStep = graph.addStep;
    // Where code does not run, Transform is shown and not offered, saying why (F882).
    const disabledTypes = useMemo(
        () => (canRunCode ? undefined : { transform: TRANSFORM_NEEDS_CODE }),
        [canRunCode],
    );
    const pickerGroups = useMemo(
        () => stepCommandGroups({ onAdd: (t: StepType) => { addStep(t); }, hiddenTypes, disabledTypes, grouped: true }),
        [addStep, hiddenTypes, disabledTypes],
    );
    const appGroup = useMemo(
        () => stepCommandGroups({
            onAdd: (t: StepType) => { addStep(t); }, hiddenTypes, disabledTypes, grouped: false,
        })[0],
        [addStep, hiddenTypes, disabledTypes],
    );
    useRegisterCommands('canvas-steps', readOnly ? null : appGroup);

    // ── The step toolbar hides while a step is dragged ────────────────────
    const [dragging, setDragging] = useState(false);
    const isEntry = !!selectedStep && orchestration.entry_step_id === selectedStep.id;

    const changeWithAI = onChangeWithAI
        ? () => {
            closeCard();
            onChangeWithAI();
        }
        : undefined;

    // ── Layout of the bottom row ──────────────────────────────────────────
    const dockCentre = phone ? box.width / 2 : (box.width - localInset - (cardSpace ? cardSpace + 24 : 0)) / 2;
    const zoomRight = 12 + localInset + (cardSpace ? cardSpace + 12 : 0);
    // The strip runs up to the dock, and wraps to a second row rather than under it.
    const stripMax = phone ? undefined : Math.max(240, dockCentre - (dockBox.width || 320) / 2 - 24);
    const drawerWidth = Math.max(280, Math.min(640, freeWidth - 24));
    const [drawerHeight, setDrawerHeight] = useState(320);
    // Clear of the bar above and of a strip that may wrap to two rows below.
    const drawerMax = Math.max(120, Math.min(700, box.height - (phone ? 260 : 200)));
    const resizeDrawer = (event: React.PointerEvent) => {
        event.preventDefault();
        const startY = event.clientY;
        const startH = drawerHeight;
        const onMove = (e: PointerEvent) => setDrawerHeight(Math.max(120, Math.min(drawerMax, startH + (startY - e.clientY))));
        window.addEventListener('pointermove', onMove);
        window.addEventListener('pointerup', () => window.removeEventListener('pointermove', onMove), { once: true });
    };
    const resizeDrawerKey = (event: React.KeyboardEvent) => {
        const step = event.key === 'ArrowUp' ? 16 : event.key === 'ArrowDown' ? -16 : 0;
        if (!step) return;
        event.preventDefault();
        setDrawerHeight((h) => Math.max(120, Math.min(drawerMax, h + step)));
    };

    return (
        <div ref={rootRef} className="relative h-full w-full overflow-hidden bg-bg" data-canvas-workbench="">
            {/* The page's title, for the outline and for anything that looks for one: the bar shows it as a field. */}
            <h1 className="sr-only">{orchestration.name || 'Untitled workflow'}</h1>

            <div
                ref={flowRef}
                className="absolute inset-0"
                onKeyDown={(event) => {
                    graph.onCanvasKeyDown(event);
                    // xyflow blurs a step on Escape: put the focus back on it, where the
                    // keyboard was, now that its card has closed.
                    const node = (event.target as HTMLElement).closest?.('.react-flow__node');
                    // It blurs in a frame of its own, and a focus in that same frame does
                    // not hold, so this waits until just after it.
                    if (event.key === 'Escape' && node === event.target) {
                        window.requestAnimationFrame(() => window.setTimeout(() => (node as HTMLElement).focus(), 30));
                    }
                }}
            >
                <ReactFlow
                    nodes={graph.nodes}
                    edges={edges}
                    onNodesChange={(changes) => {
                        if (changes.some((change) => change.type === 'position')) movedByHand();
                        graph.onNodesChange(changes);
                    }}
                    onEdgesChange={graph.onEdgesChange}
                    onConnect={graph.onConnect}
                    onNodeDragStart={() => setDragging(true)}
                    onNodeDragStop={(event: any, node: Node, nodes: Node[]) => {
                        setDragging(false);
                        graph.onNodeDragStop(event, node, nodes);
                    }}
                    onNodeClick={graph.onNodeClick}
                    onPaneClick={() => {
                        setSettingsOpen(false);
                        setBoardOpen(false);
                        graph.onPaneClick();
                    }}
                    onDelete={graph.onDelete}
                    // A move the canvas makes itself carries no event.
                    onMove={(event) => { if (event) movedByHand(); }}
                    onMoveEnd={(_event: unknown, at: CanvasViewport) => onViewportRef.current?.({ ...at, fittedIn: fittedIn.current })}
                    onDragOver={graph.onDragOver}
                    onDrop={graph.onDrop}
                    nodesDraggable={flags.nodesDraggable}
                    nodesConnectable={flags.nodesConnectable}
                    elementsSelectable={flags.elementsSelectable}
                    nodesFocusable={flags.nodesFocusable}
                    edgesFocusable={flags.edgesFocusable}
                    nodeTypes={nodeTypes}
                    edgeTypes={signalEdgeTypes}
                    zoomOnScroll={flags.zoomOnScroll}
                    preventScrolling={flags.preventScrolling}
                    panOnDrag={flags.panOnDrag}
                    minZoom={flags.minZoom}
                    maxZoom={2}
                    snapToGrid={flags.snapToGrid}
                    snapGrid={[12, 12]}
                    deleteKeyCode={graph.deleteKeyCode}
                    proOptions={{ hideAttribution: true }}
                    defaultEdgeOptions={{ type: 'smoothstep' }}
                >
                    <Background variant={BackgroundVariant.Dots} gap={20} size={1} />
                    {minimap && !phone && tier !== 'tight' && (
                        // Its moves carry no event either, though the person makes them.
                        <div className="contents" onPointerDownCapture={movedByHand} onWheelCapture={movedByHand}>
                            <MiniMap
                                pannable
                                zoomable
                                ariaLabel="Minimap"
                                // By who does the work (D211), as the steps themselves are.
                                nodeColor={(node: any) => ROLE_FILL[stepRole(node.data?.step?.type, node.data?.step)]}
                                maskColor="var(--minimap-mask)"
                                className="!m-0"
                                style={{ right: zoomRight, bottom: 62, width: 204, height: 124 }}
                            />
                        </div>
                    )}
                    <NodeToolbar
                        nodeId={selectedStepId ?? undefined}
                        isVisible={!!selectedStepId && !dragging && !readOnly}
                        position={Position.Top}
                        offset={10}
                        className="nokey nodrag nopan"
                    >
                        {selectedStep && (
                            <div role="toolbar" aria-label="Step actions" className={cn(FLOAT, 'flex items-center gap-0.5 p-0.5')}>
                                <IconButton label="Duplicate (Ctrl+D)" icon={Copy} size="sm" onClick={() => stepActions.duplicate(selectedStep.id)} />
                                <IconButton
                                    label={isEntry ? 'Already the start' : 'Set as start'}
                                    icon={Flag}
                                    size="sm"
                                    onClick={() => stepActions.setEntry(selectedStep.id)}
                                    disabled={isEntry}
                                />
                                <IconButton label="Delete (Del)" icon={Trash2} size="sm" tone="danger" onClick={() => stepActions.remove(selectedStep.id)} />
                            </div>
                        )}
                    </NodeToolbar>
                </ReactFlow>
            </div>

            <TopBar
                name={orchestration.name}
                onRename={(name) => onChange({ ...orchestration, name })}
                onBack={onBack}
                readOnly={readOnly}
                switcher={switcher}
                dirty={save.dirty}
                saving={save.saving}
                onSave={save.onSave}
                saveProblem={save.problem}
                issues={issues}
                onIssue={onIssue}
                onChangeWithAI={changeWithAI}
                phase={run.phase}
                onRun={run.onRun}
                onStop={run.onStop}
                blocked={validation.errorCount}
                runInput={runInput}
                lastRun={lastRun ? { shown: lastRun.shown, onShow: lastRun.onShow, loading: lastRun.loading } : undefined}
                menu={menu}
                onOpenSettings={openSettings}
                settingsOpen={view === 'settings'}
                board={board ? { count: board.count, open: view === 'board', onOpen: openBoard } : undefined}
                phone={phone}
                compact={tier !== 'full'}
                insetRight={localInset}
            />

            {cardOpen && (
                <SetupCard
                    width={cardWidth}
                    onWidth={setDragWidth}
                    onWidthDone={(w) => {
                        setStoredWidth(String(w));
                        setDragWidth(null);
                    }}
                    phone={phone}
                    insetRight={localInset}
                    onClose={closeCard}
                    sheetRef={sheetRef}
                >
                    {view === 'step' && selectedStep ? (
                        <EditorBoundary what={`Step “${selectedStep.name || selectedStep.id}”'s settings`} resetKey={selectedStep}>
                            {renderStep(selectedStep)}
                        </EditorBoundary>
                    )
                        : view === 'board' && board ? board.render(() => setBoardOpen(false))
                            : view === 'result' && shownResult && resultStep ? (
                                <StepResultCard
                                    step={resultStep}
                                    result={shownResult}
                                    time={lastRun?.steps?.[resultStep.id]}
                                    sharedState={record?.sharedState ?? {}}
                                    runHref={lastRun?.runHref}
                                    onClose={closeCard}
                                />
                            )
                                : renderSettings(() => setSettingsOpen(false))}
                </SetupCard>
            )}

            {!readOnly && <Dock
                boxRef={dockRef}
                left={dockCentre}
                phone={phone}
                tier={tier}
                onAddStep={() => setPicker(true)}
                onTidy={graph.tidyUp}
                tidy={flags.tidyUp}
                undo={history.undo}
                redo={history.redo}
                canUndo={history.canUndo}
                canRedo={history.canRedo}
            />}
            {!(phone && cardOpen) && (
                <ZoomCluster
                    right={phone ? 8 : zoomRight}
                    tier={phone ? 'tight' : tier}
                    minimap={minimap}
                    onMinimap={(on) => setMinimapFlag(on ? '1' : '0')}
                    zoomIn={() => { movedByHand(); zoomIn({ duration: reduced ? 0 : 150 }); }}
                    zoomOut={() => { movedByHand(); zoomOut({ duration: reduced ? 0 : 150 }); }}
                    zoomTo={(z) => { movedByHand(); zoomTo(z, { duration: reduced ? 0 : 150 }); }}
                    fit={() => fit(300)}
                />
            )}

            {/* The run strip at the bottom left, and its drawer above it in one column
                that grows upward: the drawer can never sit over the strip, however the
                strip wraps (a measured offset was a frame late when a question arrived). */}
            {(runStrip || runDrawer?.open) && (
                <div
                    className={cn('nokey pointer-events-none absolute z-20 flex flex-col items-start gap-2', phone ? 'inset-x-2 bottom-[56px]' : 'bottom-3 left-3')}
                    style={phone ? undefined : { maxWidth: Math.max(stripMax ?? 0, drawerWidth) }}
                >
                    {runDrawer?.open && (
                        <div
                            data-canvas-chrome="drawer"
                            className={cn(FLOAT, 'pointer-events-auto flex flex-col overflow-hidden rounded-[12px]', phone && 'w-full')}
                            style={{ width: phone ? undefined : drawerWidth, height: Math.min(drawerHeight, drawerMax) }}
                        >
                            <div
                                role="separator"
                                aria-orientation="horizontal"
                                aria-label="Resize the run log"
                                aria-valuemin={120}
                                aria-valuemax={drawerMax}
                                aria-valuenow={drawerHeight}
                                tabIndex={0}
                                onPointerDown={resizeDrawer}
                                onKeyDown={resizeDrawerKey}
                                className="group flex h-2 shrink-0 cursor-ns-resize items-center justify-center outline-none"
                            >
                                <span className="h-[3px] w-9 rounded-full bg-border-strong opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100" aria-hidden />
                            </div>
                            <div className="flex min-h-0 flex-1 flex-col">{runDrawer.content}</div>
                        </div>
                    )}
                    {runStrip && (
                        <div
                            data-canvas-chrome="strip"
                            className={cn('pointer-events-auto', phone && 'w-full')}
                            style={stripMax ? { maxWidth: stripMax } : undefined}
                        >
                            {runStrip}
                        </div>
                    )}
                </div>
            )}

            <CommandPalette
                open={picker}
                onOpenChange={setPicker}
                groups={pickerGroups}
                placeholder="Add a step… (drag one onto the canvas, or pick it)"
                label="Add a step"
            />
        </div>
    );
}
