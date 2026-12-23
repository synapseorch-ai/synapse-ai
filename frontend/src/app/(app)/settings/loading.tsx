import { PAGE_GUTTER, Skeleton, SkeletonScreen } from '@/components/ui';
import { cn } from '@/lib/cn';

/*
 * Between two settings tabs: the page frame's geometry (M1a) — the eyebrow, a
 * bar where the title will be, the column and the body — so nothing jumps when
 * the tab lands. Deliberately no <h1>: checks and screen readers wait for the
 * real title, and a placeholder heading would be read as the page's name.
 *
 * The body is a settings tab's own shape (F1871): sections under a rule, each a
 * head and its fields with their edges drawn, in the kit's skeleton bars, so the
 * tab fills it in rather than replacing it.
 */
function Field({ label, hint }: { label: string; hint?: string }) {
    return (
        <div className="space-y-2">
            <div className="flex h-5 items-center"><Skeleton className={cn('h-2.5 rounded-sm', label)} /></div>
            <div className="flex h-[38px] items-center rounded-md border border-border-strong bg-surface px-3.5">
                <Skeleton className="h-2.5 w-2/5 rounded-sm" />
            </div>
            {hint && <div className="flex h-4 items-center"><Skeleton className={cn('h-2 rounded-sm', hint)} /></div>}
        </div>
    );
}

export default function Loading() {
    return (
        <SkeletonScreen label="Settings" className="flex h-full min-h-0 flex-col">
            {/* The frame's own gutter (F897), so the skeleton lands where the page will. */}
            <div className={cn('shrink-0 pt-5 md:pt-8', PAGE_GUTTER)}>
                <div className="mb-1 flex h-5 items-center text-xs font-medium text-text-faint">Settings</div>
                <Skeleton className="h-8 w-48 rounded-md" />
                <Skeleton className="mt-2.5 h-3 w-80 max-w-full rounded-sm" />
            </div>
            <div inert className={cn('min-h-0 flex-1 overflow-y-auto pb-12 pt-6 md:pt-8', PAGE_GUTTER)}>
                <div className="space-y-8 lg:ml-[15.5rem] lg:max-w-5xl">
                    {[0, 1].map((s) => (
                        <div key={s} className="space-y-4 border-t border-border pt-7">
                            <div>
                                <div className="flex h-6 items-center"><Skeleton className={cn('h-3 rounded-sm', s ? 'w-28' : 'w-20')} /></div>
                                <div className="flex h-4 items-center"><Skeleton className={cn('h-2 rounded-sm', s ? 'w-96 max-w-full' : 'w-56')} /></div>
                            </div>
                            <Field label="w-12" />
                            <Field label="w-32" hint="w-80 max-w-full" />
                        </div>
                    ))}
                </div>
            </div>
        </SkeletonScreen>
    );
}
