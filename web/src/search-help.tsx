import type { MouseEvent } from "react";
import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import type { Access } from "./api/endpoints";
import { helpFor } from "./help/facts";
import { examplesFor, useMessages, usesTaiwan } from "./locale";
import { followHere } from "./plain-click";
import { restoreCard, visibleCard } from "./search-position";
import { siteHref } from "./site-chrome";
import { siteFeaturesOf } from "./site-features";
import { TabbedPage, tabSteps } from "./tabbed-page";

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

type SearchPosition = {
  footer: boolean;
  scroll: number;
  card?: ReturnType<typeof visibleCard>;
};

function searchPosition() {
  const state = history.state as { position?: SearchPosition } | null;
  return state?.position;
}

function restorePosition(position: SearchPosition) {
  if (!restoreCard(position.card)) window.scrollTo(0, position.scroll);
}

export function useHelpNavigation() {
  const m = useMessages();
  const [showHelp, setShowHelp] = useState(location.pathname === helpPath);
  const helpLink = useRef<HTMLAnchorElement>(null);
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
    let frame = 0;
    const syncView = () => {
      cancelAnimationFrame(frame);
      if (followMovedChapter()) return;
      const nextView = location.pathname === helpPath;
      if (nextView !== previousView.current) {
        // Render at once: the browser restores the scroll position after this.
        flushSync(() => {
          setShowHelp(nextView);
        });
      }
      // An answer can move the card while Help is open. Correct the browser's
      // restored scroll position after it has finished the history traversal.
      const position = nextView ? undefined : searchPosition();
      if (position)
        frame = requestAnimationFrame(() => {
          restorePosition(position);
        });
    };
    window.addEventListener("popstate", syncView);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("popstate", syncView);
    };
  }, []);

  useLayoutEffect(() => {
    document.title = showHelp ? `${m.help} | ${m.siteTitle}` : m.siteTitle;
    if (previousView.current && !showHelp) {
      const footer = searchPosition()?.footer
        ? document.querySelector<HTMLAnchorElement>(
            ".site-footer a[href^='/help']",
          )
        : null;
      focusLink(footer ?? helpLink.current);
    }
    previousView.current = showHelp;
  }, [showHelp, focusLink, m.help, m.siteTitle]);

  function openHelp(event: MouseEvent<HTMLAnchorElement>) {
    if (!followHere(event)) return;
    const position: SearchPosition = {
      footer: !!event.currentTarget.closest("footer"),
      scroll: window.scrollY,
      card: visibleCard(),
    };
    history.replaceState({ ...history.state, position }, "");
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
  const features = siteFeaturesOf(access?.trace_policy);
  const examples = examplesFor(m, features.literal_search);
  return (
    <TabbedPage
      title={m.help}
      hasSearch={hasSearch}
      returnToSearch={returnToSearch}
      groups={helpFor(
        features,
        m.helpPage({
          literal: features.literal_search,
          clock: clock && m.calendarDate(clock),
          allowance: allowance(access),
          example: features.literal_search
            ? examples[0]
            : (examples[1] ?? examples[0]),
          usesTaiwan: usesTaiwan(),
          hasSearch,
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
