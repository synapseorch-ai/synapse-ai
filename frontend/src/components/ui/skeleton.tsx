/*
 * The skeleton: the shape of what is on its way, drawn where it will land (F1871).
 *
 * A page's skeleton is worth its name only if the page, arriving, fills it in rather than replacing it: the same
 * header, the same rules between rows, the same control outlines, with bars where words will be. So these are the
 * small parts a screen's skeleton is built from, and the screen's own layout says where they go. Grey boxes in a
 * generic grid read as a different page, and the real one then jumps in over them.
 *
 * One light passes over every bar at once. Each bar's sheen is fixed to the viewport (`background-attachment:
 * fixed`), so the bars of a whole page read as one surface the light crosses, not thirty bars pulsing out of step.
 * The bars sit between the border and the raised surface in strength: a bar in `surface-2` alone on the page measured
 * about 1.1:1 and nobody saw it (F1831). Under reduced motion nothing moves and the bars stay at rest.
 *
 * The styles travel with the component (React hoists one copy of a `<style>` with an `href`), so both products get
 * them from this file alone, as the kit is synced, with no stylesheet of their own to keep in step.
 *
 * No "use client": no hooks, so a server `loading.tsx` renders it as well as a client tree.
 */
import { cn } from "@/lib/cn";

const CSS = `
.synapse-skeleton {
  --sk-base: color-mix(in oklab, var(--border) 62%, var(--surface-2));
  --sk-glow: color-mix(in oklab, var(--sk-base) 86%, var(--text-faint));
  background-color: var(--sk-base);
  background-image: linear-gradient(100deg, transparent 20%, var(--sk-glow) 50%, transparent 80%);
  background-size: 50vw 100vh;
  background-repeat: no-repeat;
  background-attachment: fixed;
  animation: synapse-skeleton-sweep 2s cubic-bezier(0.4, 0, 0.2, 1) infinite;
}
:root[data-theme="light"] .synapse-skeleton {
  --sk-base: color-mix(in oklab, var(--border) 48%, var(--surface-2));
  --sk-glow: color-mix(in oklab, var(--sk-base) 25%, var(--bg));
}
@keyframes synapse-skeleton-sweep {
  0% { background-position: -50vw 0; }
  70%, 100% { background-position: 110vw 0; }
}
@media (prefers-reduced-motion: reduce) {
  .synapse-skeleton { animation: none; background-image: none; }
}
`;

/** The skeleton's styles, once per document however many bars a page draws. */
function SkeletonStyles() {
  return (
    <style href="synapse-skeleton" precedence="default">
      {CSS}
    </style>
  );
}

/**
 * One bar or block where content will land. Size it with the content's own box (`h-4 w-40`, `h-9 w-full`). Its
 * corners follow the radius knob; a line of text wants `rounded-sm`, a card's area `rounded-lg`.
 */
export function Skeleton({ className, style }: { className?: string; style?: React.CSSProperties }) {
  return (
    <>
      <SkeletonStyles />
      <div aria-hidden="true" className={cn("synapse-skeleton rounded-md", className)} style={style} />
    </>
  );
}

/**
 * Lines of text as they will wrap: each full width but the last, which is cut short as a paragraph ends. `height` is
 * the line's box (a 14 px line sits in 20 px), so a block of these is as tall as the text it stands for.
 */
export function SkeletonText({
  lines = 2,
  bar = "h-2.5",
  height = "h-5",
  last = "w-2/3",
  className,
}: {
  lines?: number;
  /** The bar's own height: about the type's x-height, not its line height. */
  bar?: string;
  /** The line's height, as the text's `leading` gives it. */
  height?: string;
  /** How far the last line runs. */
  last?: string;
  className?: string;
}) {
  return (
    <div aria-hidden="true" className={className}>
      {Array.from({ length: lines }, (_, i) => (
        <div key={i} className={cn("flex items-center", height)}>
          <Skeleton className={cn("rounded-sm", bar, i === lines - 1 && lines > 1 ? last : "w-full")} />
        </div>
      ))}
    </div>
  );
}

/**
 * A control's outline with nothing in it yet — a search box, a select — at the control's own size, so the real one
 * lands inside the same edge. A bar stands where its placeholder will read.
 */
export function SkeletonField({ className, text = "w-28", icon = false }: { className?: string; text?: string; icon?: boolean }) {
  return (
    <div aria-hidden="true" className={cn("flex h-9 items-center gap-2.5 rounded-md border border-border-strong bg-surface px-3", className)}>
      {icon && <Skeleton className="size-4 shrink-0 rounded-full" />}
      <Skeleton className={cn("h-2.5 rounded-sm", text)} />
    </div>
  );
}

/**
 * A whole screen's skeleton: busy for assistive technology and named once, last, so its spacing never moves a bar
 * (F1612). `label` is the page's name ("Runs"); a skeleton draws no heading, since it is not the page.
 */
export function SkeletonScreen({
  label,
  className,
  children,
}: {
  label?: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div aria-busy="true" data-skeleton="" className={className}>
      <SkeletonStyles />
      {children}
      <p role="status" className="sr-only">
        {label ? `Loading ${label}…` : "Loading…"}
      </p>
    </div>
  );
}
