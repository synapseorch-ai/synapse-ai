/*
 * The role behind the line Chat draws as a workflow's step starts (F1782).
 */
import { roleOf, stepRole, type StepRole } from '@/components/run/model';

/**
 * The role of the step Chat's stream names by `stepId` and `type`, or null when it is not known. `steps` is the
 * workflow the page has read. Only a Tool step's role depends on its config (set arguments call no model), so only a
 * Tool step can be unknown: before the workflow is read, or when it is a nested workflow's step, which comes under its
 * parent step's id with its own type.
 */
export function stepLineRole(
    steps: { id: string; type?: string; tool_arguments?: unknown }[] | null | undefined,
    stepId: string | null | undefined,
    type: string,
): StepRole | null {
    if (type !== 'tool') return roleOf(type);
    const step = steps?.find((s) => s.id === stepId && s.type === type);
    return step ? stepRole(type, step) : null;
}

/**
 * The type of the step whose result is the thread's message `at`, from the newest line above it that names the same
 * step; undefined when none does (F1795). The stream's result carries the step's id and not its type.
 */
export function resultStepType(
    thread: { msgType?: string; orchStepId?: string | null; stepType?: string }[],
    at: number,
): string | undefined {
    const id = thread[at]?.orchStepId;
    if (!id) return undefined;
    for (let i = at - 1; i >= 0; i--) {
        if (thread[i].msgType === 'step_start' && thread[i].orchStepId === id) return thread[i].stepType;
    }
    return undefined;
}
