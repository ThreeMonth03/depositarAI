import type { MouseEvent } from "react";
import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import type { Access } from "./api/endpoints";
import { featuresOf } from "./features";
import { helpFor } from "./help/facts";
import { useExamples, useMessages } from "./locale";
import { siteHref } from "./site-chrome";
import { followHere, TabbedPage, tabSteps } from "./tabbed-page";

const helpPath = "/help";
const movedChapters: Record<string, string> = {
  "#privacy": "/privacy",
  "#test-records": "/privacy#test-records",
};

/** Lead old links to chapters that the privacy page has taken over. */
export function followMovedChapter() {
  const address =
    location.pathname === helpPath && movedChapters[location.hash];
  if (!address) return false;
  location.replace(siteHref(address));
  return true;
}

export function useHelpNavigation() {
  const m = useMessages();
  const [showHelp, setShowHelp] = useState(location.pathname === helpPath);
  const searchScroll = useRef(0);
  const helpLink = useRef<HTMLAnchorElement>(null);
  const helpOpener = useRef<HTMLAnchorElement>(null);
  const previousView = useRef(showHelp);
  const pointerNavigation = useRef(false);

  const focusLink = useCallback((target: HTMLElement | null) => {
    const fromPointer = pointerNavigation.current;
    pointerNavigation.current = false;
    if (!target) return;
    // Hiding the old view can drop focus before the browser transfers it.
    if (fromPointer) {
      target.classList.add("pointer-navigation-focus");
      target.addEventListener(
        "blur",
        () => {
          target.classList.remove("pointer-navigation-focus");
        },
        { once: true },
      );
    }
    target.focus({ preventScroll: true });
  }, []);

  useLayoutEffect(() => {
    const syncView = () => {
      if (followMovedChapter()) return;
      const nextView = location.pathname === helpPath;
      if (nextView === previousView.current) return;
      if (nextView) searchScroll.current = window.scrollY;
      // Render at once: the browser restores the scroll position after this.
      flushSync(() => {
        setShowHelp(nextView);
      });
    };
    window.addEventListener("popstate", syncView);
    return () => {
      window.removeEventListener("popstate", syncView);
    };
  }, []);

  useLayoutEffect(() => {
    document.title = showHelp ? `${m.help} | depositar AI` : "depositar AI";
    if (previousView.current && !showHelp) {
      focusLink(helpOpener.current ?? helpLink.current);
      window.scrollTo(0, searchScroll.current);
    }
    previousView.current = showHelp;
  }, [showHelp, focusLink, m.help]);

  function openHelp(event: MouseEvent<HTMLAnchorElement>) {
    if (!followHere(event)) return;
    searchScroll.current = window.scrollY;
    helpOpener.current = event.currentTarget;
    history.pushState({ fromSearch: true }, "", event.currentTarget.href);
    setShowHelp(true);
  }

  function returnToSearch(event: MouseEvent<HTMLAnchorElement>) {
    if (!followHere(event)) return;
    pointerNavigation.current = event.detail > 0;
    const state = history.state as { fromSearch?: boolean } | null;
    if (state?.fromSearch) history.go(-1 - tabSteps());
    else {
      history.replaceState(null, "", event.currentTarget.href);
      setShowHelp(false);
    }
  }

  return { showHelp, helpPath, helpLink, openHelp, returnToSearch };
}

export function SearchHelp({
  clock,
  access,
  hasSearch,
  returnToSearch,
}: {
  clock: string;
  access: Access | null;
  hasSearch: boolean;
  returnToSearch: (event: MouseEvent<HTMLAnchorElement>) => void;
}) {
  const m = useMessages();
  const examples = useExamples();
  return (
    <TabbedPage
      title={m.help}
      hasSearch={hasSearch}
      returnToSearch={returnToSearch}
      groups={helpFor(
        featuresOf(access?.trace_policy),
        m.helpPage({
          example: (examples.at(1) ?? examples.at(0))?.query,
          clock: clock && m.calendarDate(clock),
          allowance: allowance(access),
        }),
      )}
    />
  );
}

function allowance(access: Access | null) {
  if (access?.mode !== "anonymous") return undefined;
  const { turns, window_seconds: seconds } = access.limits;
  return turns === null || seconds === null ? undefined : { turns, seconds };
}
