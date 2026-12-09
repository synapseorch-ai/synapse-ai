"use client";

/*
 * A link that leaves a page holding unsaved work is handed to the page, which asks first (F1821). The App Router
 * cannot stop a navigation once it has started, so the click is taken before it does. One rule for which clicks
 * leave: the editor's and, while a run's tab is in front and no editor is drawn, the page's own.
 */

import * as React from "react";

export function useLeavingLinks(
  on: boolean,
  /** The page opens this link as a tab: following it loses nothing. */
  opensTab: (url: URL, link: Element) => boolean,
  /** Where the link went, for the page to follow once the person says so. */
  take: (href: string) => void,
) {
  const latest = React.useRef({ opensTab, take });
  React.useEffect(() => { latest.current = { opensTab, take }; });
  React.useEffect(() => {
    if (!on) return;
    const onClick = (e: MouseEvent) => {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const link = (e.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      if (!link || link.target === "_blank" || link.hasAttribute("download")) return;
      const url = new URL(link.href, window.location.href);
      if (url.origin !== window.location.origin || url.pathname === window.location.pathname) return;
      if (latest.current.opensTab(url, link)) return;
      e.preventDefault();
      e.stopPropagation();
      latest.current.take(`${url.pathname}${url.search}${url.hash}`);
    };
    document.addEventListener("click", onClick, true);
    return () => document.removeEventListener("click", onClick, true);
  }, [on]);
}
